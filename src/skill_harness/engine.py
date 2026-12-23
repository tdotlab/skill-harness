"""Core evaluation engine: concurrent execution, caching, retries, flake detection, A/B mode."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

from skill_harness.differ import diff_runs
from skill_harness.graders.deterministic import grade_deterministic
from skill_harness.graders.llm_judge import LLMJudgeGrader
from skill_harness.loader import load_eval_suite, parse_skill_md, sha256_text
from skill_harness.models import (
    ABLiftReport,
    DiffStatus,
    GoldenPrompt,
    PromptResult,
    RubricResult,
    RunMetadata,
    RunMode,
    RunRecord,
    RunnerConfig,
    RunnerOutput,
    SingleAttemptResult,
)
from skill_harness.runners.base import (
    BaseRunner,
    RunnerConfigError,
    RunnerError,
    RunnerRequestError,
    build_system_prompt,
    build_user_prompt,
)
from skill_harness.storage import RunStorage, compute_cache_key, generate_run_id

_T = TypeVar("_T")

# Raise when grading changes, so results graded by older code are not reused.
_CACHE_VERSION = 2


class EvalEngine:
    """Orchestrates skill evaluation runs and A/B skill lift experiments."""

    def __init__(
        self,
        runner: BaseRunner,
        storage: RunStorage,
        judge_runner: BaseRunner | None = None,
        retry_delay_seconds: float = 1.0,
    ) -> None:
        self.runner = runner
        self.storage = storage
        self.judge_runner = judge_runner
        self.retry_delay_seconds = retry_delay_seconds

    def _with_retries(self, call: Callable[[], _T], max_retries: int) -> _T:
        """Repeat a call that may succeed later, waiting a little longer each time."""
        for attempt in range(max(0, max_retries) + 1):
            try:
                return call()
            except (RunnerConfigError, RunnerRequestError):
                raise
            except Exception:
                if attempt >= max_retries:
                    raise
                time.sleep(min(self.retry_delay_seconds * 2**attempt, 30.0))
        raise AssertionError("unreachable")

    def _execute_attempt(
        self,
        *,
        skill_sha256: str,
        refs_sha256: str,
        system_prompt: str,
        prompt: GoldenPrompt,
        user_prompt: str,
        timeout_seconds: int,
        judge_threshold: float,
        mode: RunMode,
        model: str | None,
        run_index: int,
        include_refs: bool,
        enable_judge: bool,
        judge_model: str | None,
        use_cache: bool,
        max_retries: int,
    ) -> SingleAttemptResult:
        extra = {
            "prompt_id": prompt.id,
            "category": prompt.category.value,
            "run_index": run_index,
            "mode": mode.value,
        }
        config = RunnerConfig(
            model=model, timeout_seconds=timeout_seconds, temperature=0.0, extra=extra
        )
        judge = enable_judge and bool(prompt.rubric)
        judge_runner = self.judge_runner or self.runner
        context: dict[str, Any] = {
            "harness": _CACHE_VERSION,
            "system_prompt": sha256_text(system_prompt),
            "user_prompt": sha256_text(user_prompt),
            "runner": self.runner.cache_identity(config),
        }
        if judge:
            context["judge"] = {
                "runner": judge_runner.name,
                "settings": judge_runner.cache_identity(
                    config.model_copy(update={"model": judge_model or model})
                ),
                "threshold": judge_threshold,
            }
        cache_key = compute_cache_key(
            skill_sha256=skill_sha256,
            prompt=prompt,
            runner_id=self.runner.name,
            model=model,
            mode=mode,
            run_index=run_index,
            include_refs=include_refs,
            refs_sha256=refs_sha256,
            context=context,
        )
        if use_cache:
            cached = self.storage.get_cached_attempt(cache_key)
            if cached is not None:
                return cached

        try:
            output = self._with_retries(
                lambda: self.runner.run(system_prompt, user_prompt, config), max_retries
            )
        except RunnerConfigError:
            raise
        except Exception as exc:
            # One lost call must not throw away the answers already paid for.
            return SingleAttemptResult(
                run_index=run_index,
                passed=False,
                deterministic_passed=False,
                output=RunnerOutput(text="", model=model),
                cache_key=cache_key,
                error=str(exc) or type(exc).__name__,
            )

        det_passed, assertion_results, trigger_passed = grade_deterministic(output, prompt)

        rubric_result: RubricResult | None = None
        rubric_passed = True
        judge_error: str | None = None
        if judge:
            grader = LLMJudgeGrader(runner=judge_runner, model=judge_model or model)
            try:
                rubric_result = self._with_retries(
                    lambda: grader.grade(prompt, output, threshold=judge_threshold), max_retries
                )
                judge_error = rubric_result.error
                rubric_passed = rubric_result.passed
            except RunnerConfigError:
                raise
            except Exception as exc:
                judge_error = str(exc) or type(exc).__name__
                rubric_passed = False

        attempt = SingleAttemptResult(
            run_index=run_index,
            passed=det_passed and rubric_passed,
            deterministic_passed=det_passed,
            trigger_passed=trigger_passed,
            assertion_results=assertion_results,
            rubric_result=rubric_result,
            output=output,
            cached=False,
            cache_key=cache_key,
            # A prompt that fails its assertions has failed, whatever the judge would say.
            error=f"Judge gave no verdict: {judge_error}" if judge_error and det_passed else None,
        )
        if use_cache and judge_error is None:
            self.storage.save_cached_attempt(cache_key, attempt)
        return attempt

    def run_suite(
        self,
        skill_dir: Path | str,
        suite_path: Path | str | None = None,
        mode: RunMode = RunMode.with_skill,
        model: str | None = None,
        runs: int = 1,
        concurrency: int = 4,
        include_refs: bool = False,
        enable_judge: bool = False,
        judge_model: str | None = None,
        use_cache: bool = True,
        prompt_ids: list[str] | None = None,
        max_retries: int = 2,
    ) -> RunRecord:
        """Execute an evaluation suite and persist an immutable snapshot."""
        if mode == RunMode.ab:
            raise ValueError("Use run_ab() for RunMode.ab")
        if runs < 1:
            raise ValueError("runs must be >= 1")

        skill_path = Path(skill_dir)
        if skill_path.is_file():
            skill_path = skill_path.parent
        skill = parse_skill_md(skill_path, include_refs=include_refs)
        suite = load_eval_suite(skill_path, suite_path)

        selected_prompts = suite.prompts
        if prompt_ids is not None:
            wanted = set(prompt_ids)
            selected_prompts = [p for p in suite.prompts if p.id in wanted]
            missing = wanted - {p.id for p in selected_prompts}
            if missing:
                raise ValueError(f"Unknown prompt_ids requested: {sorted(missing)}")

        system_prompt = build_system_prompt(
            None if mode == RunMode.without_skill else skill,
            include_refs=include_refs,
        )
        refs_sha = (
            sha256_text(json.dumps(skill.referenced_files, sort_keys=True))
            if (include_refs and skill.referenced_files)
            else ""
        )

        # Read every context file first: a missing one should stop the run before it costs anything.
        user_prompts = [build_user_prompt(p, skill_path) for p in selected_prompts]

        tasks: list[tuple[int, int, GoldenPrompt]] = []
        for p_idx, prompt in enumerate(selected_prompts):
            for r_idx in range(runs):
                tasks.append((p_idx, r_idx, prompt))

        attempts_by_prompt: dict[int, list[SingleAttemptResult]] = {
            i: [] for i in range(len(selected_prompts))
        }

        def _worker(item: tuple[int, int, GoldenPrompt]) -> tuple[int, SingleAttemptResult]:
            p_idx, r_idx, prompt = item
            res = self._execute_attempt(
                skill_sha256=skill.sha256,
                refs_sha256=refs_sha,
                system_prompt=system_prompt,
                prompt=prompt,
                user_prompt=user_prompts[p_idx],
                timeout_seconds=suite.defaults.timeout_seconds,
                judge_threshold=suite.defaults.judge_rubric_pass_threshold,
                mode=mode,
                model=model,
                run_index=r_idx,
                include_refs=include_refs,
                enable_judge=enable_judge,
                judge_model=judge_model,
                use_cache=use_cache,
                max_retries=max_retries,
            )
            return p_idx, res

        max_workers = max(1, min(concurrency, len(tasks) or 1))
        if max_workers == 1 or len(tasks) <= 1:
            for item in tasks:
                p_idx, res = _worker(item)
                attempts_by_prompt[p_idx].append(res)
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                for p_idx, res in pool.map(_worker, tasks):
                    attempts_by_prompt[p_idx].append(res)

        every_attempt = [a for attempts in attempts_by_prompt.values() for a in attempts]
        if every_attempt and all(a.error and not a.output.text for a in every_attempt):
            raise RunnerError(f"No prompt got an answer. First error: {every_attempt[0].error}")

        prompt_results: list[PromptResult] = []
        rubric_scores: list[float] = []
        total_in = 0
        total_out = 0
        total_lat = 0.0
        total_cost = 0.0

        for p_idx, prompt in enumerate(selected_prompts):
            attempts = sorted(attempts_by_prompt[p_idx], key=lambda a: a.run_index)
            pass_count = sum(1 for a in attempts if a.passed)
            completed = [a for a in attempts if a.error is None]
            errors = [a.error for a in attempts if a.error is not None]
            flaky = 0 < pass_count < len(completed)
            overall_passed = pass_count == runs
            primary = next((a for a in completed if not a.passed), (completed or attempts)[0])

            p_in = sum(a.output.input_tokens for a in attempts)
            p_out = sum(a.output.output_tokens for a in attempts)
            p_lat = round(sum(a.output.latency_ms for a in attempts), 2)
            p_cost = round(sum(a.output.cost_usd for a in attempts), 6)
            cached_hits = sum(1 for a in attempts if a.cached)

            if primary.rubric_result is not None:
                rubric_scores.append(primary.rubric_result.weighted_score)

            total_in += p_in
            total_out += p_out
            total_lat += p_lat
            total_cost += p_cost

            prompt_results.append(
                PromptResult(
                    prompt_id=prompt.id,
                    category=prompt.category,
                    description=prompt.description,
                    passed=overall_passed,
                    pass_count=pass_count,
                    total_runs=runs,
                    flaky=flaky,
                    deterministic_passed=all(a.deterministic_passed for a in completed or attempts),
                    trigger_passed=primary.trigger_passed,
                    assertion_results=primary.assertion_results,
                    rubric_result=primary.rubric_result,
                    output_text=primary.output.text,
                    tool_calls=primary.output.tool_calls,
                    skill_triggered=primary.output.skill_triggered,
                    attempts=attempts,
                    input_tokens=p_in,
                    output_tokens=p_out,
                    latency_ms=p_lat,
                    cost_usd=p_cost,
                    cached_hits=cached_hits,
                    trigger_skipped=(
                        prompt.expect_skill_triggered is not None
                        and any(a.trigger_passed is None for a in completed)
                    ),
                    error=errors[0] if errors else None,
                )
            )

        total_prompts = len(prompt_results)
        passed_prompts = sum(1 for r in prompt_results if r.passed)
        flaky_prompts = sum(1 for r in prompt_results if r.flaky)
        failed_prompts = total_prompts - passed_prompts
        pass_rate = round(passed_prompts / total_prompts, 4) if total_prompts else 0.0
        avg_rubric = round(sum(rubric_scores) / len(rubric_scores), 4) if rubric_scores else None

        run_id = generate_run_id(skill.sha256, suite.sha256, mode)
        resolved_model = model or (
            next((a.output.model for a in every_attempt if a.output.model), None)
        )

        metadata = RunMetadata(
            run_id=run_id,
            skill_name=skill.frontmatter.name,
            skill_dir=skill.skill_dir,
            suite_path=suite.suite_path,
            skill_sha256=skill.sha256,
            suite_sha256=suite.sha256,
            runner=self.runner.name,
            model=resolved_model,
            mode=mode,
            runs_per_prompt=runs,
            include_refs=include_refs,
            judge_enabled=enable_judge,
            judge_model=judge_model if enable_judge else None,
            total_prompts=total_prompts,
            passed_prompts=passed_prompts,
            failed_prompts=failed_prompts,
            flaky_prompts=flaky_prompts,
            errored_prompts=sum(1 for r in prompt_results if r.error),
            trigger_checks_skipped=sum(1 for r in prompt_results if r.trigger_skipped),
            pass_rate=pass_rate,
            avg_rubric_score=avg_rubric,
            total_input_tokens=total_in,
            total_output_tokens=total_out,
            total_latency_ms=round(total_lat, 2),
            total_cost_usd=round(total_cost, 6),
        )
        record = RunRecord(metadata=metadata, results=prompt_results)
        snapshot_text = "" if mode == RunMode.without_skill else skill.raw_content
        self.storage.save_run(record, snapshot_text)
        return record

    def run_ab(
        self,
        skill_dir: Path | str,
        suite_path: Path | str | None = None,
        model: str | None = None,
        runs: int = 1,
        concurrency: int = 4,
        include_refs: bool = False,
        enable_judge: bool = False,
        judge_model: str | None = None,
        use_cache: bool = True,
        prompt_ids: list[str] | None = None,
        drift_threshold: float = 0.35,
    ) -> ABLiftReport:
        """Run without-skill vs with-skill back-to-back and produce an A/B Skill Lift Report."""
        without_run = self.run_suite(
            skill_dir=skill_dir,
            suite_path=suite_path,
            mode=RunMode.without_skill,
            model=model,
            runs=runs,
            concurrency=concurrency,
            include_refs=include_refs,
            enable_judge=enable_judge,
            judge_model=judge_model,
            use_cache=use_cache,
            prompt_ids=prompt_ids,
        )
        with_run = self.run_suite(
            skill_dir=skill_dir,
            suite_path=suite_path,
            mode=RunMode.with_skill,
            model=model,
            runs=runs,
            concurrency=concurrency,
            include_refs=include_refs,
            enable_judge=enable_judge,
            judge_model=judge_model,
            use_cache=use_cache,
            prompt_ids=prompt_ids,
        )
        skill_snap_b = self.storage.load_skill_snapshot(with_run.metadata.run_id)
        diff = diff_runs(
            without_run,
            with_run,
            skill_a="",
            skill_b=skill_snap_b,
            drift_threshold=drift_threshold,
        )
        self.storage.save_latest_diff(diff)

        improved = [p.prompt_id for p in diff.prompts if p.status == DiffStatus.IMPROVED]
        regressed = [p.prompt_id for p in diff.prompts if p.status == DiffStatus.REGRESSION]
        lift = round(with_run.metadata.pass_rate - without_run.metadata.pass_rate, 4)

        return ABLiftReport(
            skill_name=with_run.metadata.skill_name,
            without_skill_run=without_run,
            with_skill_run=with_run,
            diff=diff,
            lift_pass_rate=lift,
            improved_prompts=improved,
            regressed_prompts=regressed,
        )
