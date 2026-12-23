"""Regression diffing, drift detection, and assertion-level comparison."""

from __future__ import annotations

import difflib
from difflib import SequenceMatcher

from skill_harness.models import (
    AssertionFlip,
    AssertionResult,
    DiffReport,
    DiffStatus,
    DiffSummary,
    PromptDiff,
    PromptDiffDetail,
    PromptResult,
    RunRecord,
)
from skill_harness.storage import RunStorage


def normalized_edit_distance(a: str, b: str) -> float:
    """Compute normalized edit distance in [0.0, 1.0] via SequenceMatcher ratio."""
    if a == b:
        return 0.0
    if not a and not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    return round(1.0 - ratio, 4)


def unified_diff_text(a: str, b: str, fromfile: str, tofile: str) -> str:
    """Return unified diff lines joined as a string."""
    lines_a = a.splitlines(keepends=True)
    lines_b = b.splitlines(keepends=True)
    return "".join(difflib.unified_diff(lines_a, lines_b, fromfile=fromfile, tofile=tofile))


def _assertion_key(res: AssertionResult) -> str:
    return f"{res.index}:{res.type}"


def _compute_assertion_flips(
    before: list[AssertionResult], after: list[AssertionResult]
) -> list[AssertionFlip]:
    map_a = {_assertion_key(a): a for a in before}
    map_b = {_assertion_key(b): b for b in after}
    all_keys = list(dict.fromkeys([*map_a.keys(), *map_b.keys()]))
    flips: list[AssertionFlip] = []
    for key in all_keys:
        ra = map_a.get(key)
        rb = map_b.get(key)
        pa = ra.passed if ra is not None else None
        pb = rb.passed if rb is not None else None
        if pa != pb:
            flips.append(
                AssertionFlip(
                    key=key,
                    type=(rb.type if rb else ra.type if ra else "unknown"),
                    before_passed=pa,
                    after_passed=pb,
                    before_message=ra.message if ra else "",
                    after_message=rb.message if rb else "",
                )
            )
    return flips


def _classify_prompt(a: PromptResult | None, b: PromptResult | None) -> DiffStatus:
    if a is None and b is not None:
        return DiffStatus.ADDED
    if a is not None and b is None:
        return DiffStatus.REMOVED
    assert a is not None and b is not None

    # A lost API call or a silent judge says nothing about the skill.
    if a.error or b.error:
        return DiffStatus.NOT_RUN

    # Full deterministic flips take precedence (100% -> 0% or 0% -> 100%)
    if a.passed and not b.passed and not b.flaky:
        return DiffStatus.REGRESSION
    if not a.passed and b.passed and not a.flaky:
        return DiffStatus.IMPROVED

    # Multi-run stability shifts (when either run was flaky or partial pass count changed)
    if (a.flaky or b.flaky) and (a.flaky != b.flaky or a.pass_count != b.pass_count):
        return DiffStatus.FLAKY_SHIFT

    if a.passed and not b.passed:
        return DiffStatus.REGRESSION
    if not a.passed and b.passed:
        return DiffStatus.IMPROVED
    if not a.passed and not b.passed:
        return DiffStatus.STILL_FAILING
    return DiffStatus.STILL_PASSING


def diff_runs(
    run_a: RunRecord,
    run_b: RunRecord,
    skill_a: str = "",
    skill_b: str = "",
    drift_threshold: float = 0.35,
    only_regressions: bool = False,
    include_output_diffs: bool = True,
) -> DiffReport:
    """Compare baseline run_a against candidate run_b and classify every prompt."""
    map_a = {r.prompt_id: r for r in run_a.results}
    map_b = {r.prompt_id: r for r in run_b.results}
    ordered_ids = list(dict.fromkeys([*map_a.keys(), *map_b.keys()]))

    skill_diff = ""
    if skill_a != skill_b:
        skill_diff = unified_diff_text(
            skill_a,
            skill_b,
            fromfile=f"{run_a.metadata.run_id}/SKILL.md",
            tofile=f"{run_b.metadata.run_id}/SKILL.md",
        )

    all_diffs: list[PromptDiff] = []
    counts = {s: 0 for s in DiffStatus}
    high_drift_count = 0

    for pid in ordered_ids:
        pa = map_a.get(pid)
        pb = map_b.get(pid)
        status = _classify_prompt(pa, pb)
        counts[status] += 1

        before_text = pa.output_text if pa else ""
        after_text = pb.output_text if pb else ""
        drift = normalized_edit_distance(before_text, after_text)
        high_drift = status == DiffStatus.STILL_PASSING and drift > drift_threshold
        if high_drift:
            high_drift_count += 1

        flips = _compute_assertion_flips(
            pa.assertion_results if pa else [],
            pb.assertion_results if pb else [],
        )

        rubric_delta: float | None = None
        if pa and pb and pa.rubric_result is not None and pb.rubric_result is not None:
            rubric_delta = round(pb.rubric_result.weighted_score - pa.rubric_result.weighted_score, 4)

        tok_a = (pa.input_tokens + pa.output_tokens) if pa else 0
        tok_b = (pb.input_tokens + pb.output_tokens) if pb else 0
        lat_delta = round((pb.latency_ms if pb else 0.0) - (pa.latency_ms if pa else 0.0), 2)
        cost_delta = round((pb.cost_usd if pb else 0.0) - (pa.cost_usd if pa else 0.0), 6)

        u_diff = ""
        if include_output_diffs and before_text != after_text:
            u_diff = unified_diff_text(
                before_text,
                after_text,
                fromfile=f"{run_a.metadata.run_id}/{pid}",
                tofile=f"{run_b.metadata.run_id}/{pid}",
            )

        category = (pb.category.value if pb else pa.category.value if pa else None)
        all_diffs.append(
            PromptDiff(
                prompt_id=pid,
                category=category,
                status=status,
                before_passed=pa.passed if pa else None,
                after_passed=pb.passed if pb else None,
                before_pass_count=pa.pass_count if pa else 0,
                before_total_runs=pa.total_runs if pa else 0,
                after_pass_count=pb.pass_count if pb else 0,
                after_total_runs=pb.total_runs if pb else 0,
                assertion_flips=flips,
                drift_score=drift,
                high_drift=high_drift,
                rubric_score_delta=rubric_delta,
                latency_delta_ms=lat_delta,
                token_delta=tok_b - tok_a,
                cost_delta_usd=cost_delta,
                unified_output_diff=u_diff,
            )
        )

    avg_rubric_delta: float | None = None
    if run_a.metadata.avg_rubric_score is not None and run_b.metadata.avg_rubric_score is not None:
        avg_rubric_delta = round(
            run_b.metadata.avg_rubric_score - run_a.metadata.avg_rubric_score, 4
        )

    tokens_a = run_a.metadata.total_input_tokens + run_a.metadata.total_output_tokens
    tokens_b = run_b.metadata.total_input_tokens + run_b.metadata.total_output_tokens

    summary = DiffSummary(
        total_prompts=len(ordered_ids),
        regressions=counts[DiffStatus.REGRESSION],
        improved=counts[DiffStatus.IMPROVED],
        still_failing=counts[DiffStatus.STILL_FAILING],
        still_passing=counts[DiffStatus.STILL_PASSING],
        flaky_shift=counts[DiffStatus.FLAKY_SHIFT],
        not_run=counts[DiffStatus.NOT_RUN],
        added=counts[DiffStatus.ADDED],
        removed=counts[DiffStatus.REMOVED],
        high_drift_count=high_drift_count,
        pass_rate_a=run_a.metadata.pass_rate,
        pass_rate_b=run_b.metadata.pass_rate,
        pass_rate_delta=round(run_b.metadata.pass_rate - run_a.metadata.pass_rate, 4),
        avg_rubric_delta=avg_rubric_delta,
        latency_delta_ms=round(run_b.metadata.total_latency_ms - run_a.metadata.total_latency_ms, 2),
        token_delta=tokens_b - tokens_a,
        cost_delta_usd=round(run_b.metadata.total_cost_usd - run_a.metadata.total_cost_usd, 6),
    )

    visible_prompts = (
        [p for p in all_diffs if p.status == DiffStatus.REGRESSION]
        if only_regressions
        else all_diffs
    )

    return DiffReport(
        run_a=run_a.metadata.run_id,
        run_b=run_b.metadata.run_id,
        skill_name=run_b.metadata.skill_name or run_a.metadata.skill_name,
        drift_threshold=drift_threshold,
        skill_diff=skill_diff,
        summary=summary,
        prompts=visible_prompts,
    )


def get_prompt_diff_detail(
    storage: RunStorage,
    run_a_id: str,
    run_b_id: str,
    prompt_id: str,
    drift_threshold: float = 0.35,
) -> PromptDiffDetail:
    """Return full output and assertion diff for a single prompt across two runs."""
    run_a = storage.load_run(run_a_id)
    run_b = storage.load_run(run_b_id)
    skill_a = storage.load_skill_snapshot(run_a_id)
    skill_b = storage.load_skill_snapshot(run_b_id)

    report = diff_runs(
        run_a,
        run_b,
        skill_a=skill_a,
        skill_b=skill_b,
        drift_threshold=drift_threshold,
        only_regressions=False,
        include_output_diffs=True,
    )
    match = next((p for p in report.prompts if p.prompt_id == prompt_id), None)
    if match is None:
        raise KeyError(f"Prompt '{prompt_id}' not found in runs '{run_a_id}' or '{run_b_id}'")

    pa = next((r for r in run_a.results if r.prompt_id == prompt_id), None)
    pb = next((r for r in run_b.results if r.prompt_id == prompt_id), None)

    return PromptDiffDetail(
        run_a=run_a_id,
        run_b=run_b_id,
        prompt_id=prompt_id,
        status=match.status,
        assertion_flips=match.assertion_flips,
        drift_score=match.drift_score,
        high_drift=match.high_drift,
        before_output=pa.output_text if pa else "",
        after_output=pb.output_text if pb else "",
        unified_output_diff=match.unified_output_diff,
        skill_diff=report.skill_diff,
    )
