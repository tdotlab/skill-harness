"""Core evaluation engine: concurrent execution, caching, retries, flake detection, A/B mode."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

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
    build_system_prompt,
    build_user_prompt,
)
from skill_harness.storage import RunStorage, compute_cache_key, generate_run_id


class EvalEngine:
    """Orchestrates skill evaluation runs and A/B skill lift experiments."""

    def __init__(
        self,
        runner: BaseRunner,
        storage: RunStorage,
        judge_runner: BaseRunner | None = None,
    ) -> None:
        self.runner = runner
        self.storage = storage
        self.judge_runner = judge_runner

    def _execute_attempt(
        self,
        *,
        skill_dir: Path,
        skill_sha256: str,
        refs_sha256: str,
        system_prompt: str,
        prompt: GoldenPrompt,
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
        cache_key = compute_cache_key(
            skill_sha256=skill_sha256,
            prompt=prompt,
            runner_id=self.runner.name,
            model=model,
            mode=mode,
            run_index=run_index,
            include_refs=include_refs,
            refs_sha256=refs_sha256,
        )
        if use_cache:
            cached = self.storage.get_cached_attempt(cache_key)
            if cached is not None:
                return cached

        user_prompt = build_user_prompt(prompt, skill_dir)
        config = RunnerConfig(
            model=model,
            timeout_seconds=timeout_seconds,
            temperature=0.0,
            extra={
                "prompt_id": prompt.id,
                "category": prompt.category.value,
                "run_index": run_index,
                "mode": mode.value,
            },
        )

        last_exc: Exception | None = None
        output: RunnerOutput | None = None
        for _ in range(max(1, max_retries + 1)):
            try:
                output = self.runner.run(system_prompt, user_prompt, config)
                break
            except RunnerConfigError:
                raise
            except Exception as exc:
                last_exc = exc

        if output is None:
            raise last_exc if last_exc is not None else RuntimeError("Runner produced no output")

        det_passed, assertion_results, trigger_passed = grade_deterministic(output, prompt)

        rubric_result: RubricResult | None = None
        rubric_passed = True
        if enable_judge and prompt.rubric:
            j_runner = self.judge_runner or self.runner
            grader = LLMJudgeGrader(runner=j_runner, model=judge_model or model)
            rubric_result = grader.grade(prompt, output, threshold=judge_threshold)
            rubric_passed = rubric_result.passed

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
        )
        if use_cache:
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
                skill_dir=skill_path,
                skill_sha256=skill.sha256,
                refs_sha256=refs_sha,
                system_prompt=system_prompt,
                prompt=prompt,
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

        prompt_results: list[PromptResult] = []
        rubric_scores: list[float] = []
        total_in = 0
        total_out = 0
        total_lat = 0.0
        total_cost = 0.0

        for p_idx, prompt in enumerate(selected_prompts):
            attempts = sorted(attempts_by_prompt[p_idx], key=lambda a: a.run_index)
            pass_count = sum(1 for a in attempts if a.passed)
            flaky = 0 < pass_count < runs
            overall_passed = pass_count == runs
            primary = next((a for a in attempts if not a.passed), attempts[0])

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
                    deterministic_passed=all(a.deterministic_passed for a in attempts),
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
            prompt_results[0].attempts[0].output.model
            if prompt_results and prompt_results[0].attempts
            else None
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
