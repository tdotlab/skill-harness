"""Tests for skill_harness.differ classification, flips, drift, and detail view."""

from __future__ import annotations

from pathlib import Path

from skill_harness.differ import diff_runs, get_prompt_diff_detail, normalized_edit_distance
from skill_harness.models import (
    AssertionResult,
    DiffStatus,
    PromptCategory,
    PromptResult,
    RubricResult,
    RunMetadata,
    RunMode,
    RunRecord,
)
from skill_harness.storage import RunStorage


def _pr(
    pid: str,
    passed: bool,
    text: str = "ok",
    pass_count: int | None = None,
    total_runs: int = 1,
    flaky: bool = False,
    assertion_passed: bool | None = None,
    rubric_score: float | None = None,
) -> PromptResult:
    ap = passed if assertion_passed is None else assertion_passed
    return PromptResult(
        prompt_id=pid,
        category=PromptCategory.happy_path,
        passed=passed,
        pass_count=pass_count if pass_count is not None else (total_runs if passed else 0),
        total_runs=total_runs,
        flaky=flaky,
        deterministic_passed=passed,
        assertion_results=[
            AssertionResult(index=0, type="contains_all", passed=ap, message="m1"),
            AssertionResult(index=1, type="max_words", passed=passed, message="m2"),
        ],
        rubric_result=(
            RubricResult(passed=rubric_score >= 0.8, weighted_score=rubric_score)
            if rubric_score is not None
            else None
        ),
        output_text=text,
        input_tokens=100,
        output_tokens=50,
        latency_ms=10.0,
    )


def _run(run_id: str, results: list[PromptResult], avg_rubric: float | None = None) -> RunRecord:
    passed = sum(1 for r in results if r.passed)
    total = len(results)
    return RunRecord(
        metadata=RunMetadata(
            run_id=run_id,
            skill_name="demo",
            skill_dir="/tmp/demo",
            skill_sha256="a" * 64,
            suite_sha256="b" * 64,
            runner="mock",
            mode=RunMode.with_skill,
            total_prompts=total,
            passed_prompts=passed,
            failed_prompts=total - passed,
            pass_rate=round(passed / total, 4) if total else 0.0,
            avg_rubric_score=avg_rubric,
            total_input_tokens=100 * total,
            total_output_tokens=50 * total,
            total_latency_ms=10.0 * total,
        ),
        results=results,
    )


def test_diff_all_statuses_flips_and_drift() -> None:
    run_a = _run(
        "run_a",
        [
            _pr("p-reg", True, text="old good output\nline2", rubric_score=1.0),
            _pr("p-imp", False, text="old bad", rubric_score=0.4),
            _pr("p-still-fail", False, text="still fail", assertion_passed=False),
            _pr("p-still-pass-drift", True, text="alpha beta gamma delta"),
            _pr("p-flaky", False, pass_count=2, total_runs=3, flaky=True),
            _pr("p-removed", True, text="removed"),
        ],
        avg_rubric=0.7,
    )
    run_b = _run(
        "run_b",
        [
            _pr("p-reg", False, text="new broken output\nline2", rubric_score=0.2),
            _pr("p-imp", True, text="new fixed", rubric_score=0.9),
            # STILL_FAILING but assertion 0 flipped False->True while assertion 1 remains False
            _pr("p-still-fail", False, text="still fail v2", assertion_passed=True),
            _pr("p-still-pass-drift", True, text="completely rewritten unrelated phrasing xyz 123"),
            _pr("p-flaky", False, pass_count=1, total_runs=3, flaky=True),
            _pr("p-added", True, text="added"),
        ],
        avg_rubric=0.55,
    )

    report = diff_runs(
        run_a,
        run_b,
        skill_a="# Skill\nRule 1\n",
        skill_b="# Skill\nRule 1 updated\n",
        drift_threshold=0.35,
    )

    by_id = {p.prompt_id: p for p in report.prompts}
    assert by_id["p-reg"].status == DiffStatus.REGRESSION
    assert by_id["p-imp"].status == DiffStatus.IMPROVED
    assert by_id["p-still-fail"].status == DiffStatus.STILL_FAILING
    assert len(by_id["p-still-fail"].assertion_flips) == 1
    assert by_id["p-still-pass-drift"].status == DiffStatus.STILL_PASSING
    assert by_id["p-still-pass-drift"].high_drift is True
    assert by_id["p-flaky"].status == DiffStatus.FLAKY_SHIFT
    assert by_id["p-added"].status == DiffStatus.ADDED
    assert by_id["p-removed"].status == DiffStatus.REMOVED

    assert "-Rule 1" in report.skill_diff
    assert "+Rule 1 updated" in report.skill_diff
    assert "-old good output" in by_id["p-reg"].unified_output_diff
    assert "+new broken output" in by_id["p-reg"].unified_output_diff
    assert report.summary.regressions == 1
    assert report.summary.improved == 1
    assert report.summary.avg_rubric_delta == -0.15

    only_reg = diff_runs(run_a, run_b, only_regressions=True)
    assert len(only_reg.prompts) == 1
    assert only_reg.prompts[0].prompt_id == "p-reg"
    assert only_reg.summary.improved == 1


def test_get_prompt_diff_detail_and_edit_distance(tmp_path: Path) -> None:
    assert normalized_edit_distance("abc", "abc") == 0.0
    assert normalized_edit_distance("abc", "xyz") == 1.0

    storage = RunStorage(tmp_path / ".skill-harness")
    ra = _run("20260101T000000Z_aaaa1111", [_pr("p1", True, text="hello world")])
    rb = _run("20260101T000001Z_bbbb2222", [_pr("p1", False, text="hello broken")])
    storage.save_run(ra, "skill v1")
    storage.save_run(rb, "skill v2")

    detail = get_prompt_diff_detail(storage, ra.metadata.run_id, rb.metadata.run_id, "p1")
    assert detail.status == DiffStatus.REGRESSION
    assert detail.before_output == "hello world"
    assert detail.after_output == "hello broken"
    assert "-skill v1" in detail.skill_diff
    assert "+skill v2" in detail.skill_diff
