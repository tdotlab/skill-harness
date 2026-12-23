"""PR-comment-ready Markdown reporter."""

from __future__ import annotations

import re

from skill_harness.models import (
    ABLiftReport,
    DiffReport,
    DiffStatus,
    RunRecord,
    RunSummaryWithDiff,
)
from skill_harness.reporters.terminal import trigger_note


def _cell(text: str) -> str:
    """Make text safe inside one table cell."""
    return " ".join(text.split()).replace("|", "\\|").replace("<", "&lt;")


def _diff_block(text: str) -> list[str]:
    """Fence a diff with more backticks than it contains, so it cannot close the fence."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}diff", text.rstrip(), fence]


def _render_run_md(run: RunRecord) -> str:
    m = run.metadata
    lines = [
        f"## `skill-harness` Run Report: `{m.skill_name}`",
        "",
        f"- **Run ID**: `{m.run_id}`",
        f"- **Mode**: `{m.mode.value}` | **Runner**: `{m.runner}` (`{m.model or 'default'}`)",
        f"- **Pass Rate**: **{m.passed_prompts}/{m.total_prompts} ({m.pass_rate:.1%})** | Flaky: `{m.flaky_prompts}`",
        f"- **Tokens**: `{m.total_input_tokens}` in / `{m.total_output_tokens}` out | **Latency**: `{m.total_latency_ms:.1f} ms`",
    ]
    if m.errored_prompts:
        lines.append(f"- **Incomplete**: {m.errored_prompts} prompt(s) could not be run or judged")
    if m.trigger_checks_skipped:
        lines.append(f"- {trigger_note(m.trigger_checks_skipped)}")
    lines += [
        "",
        "| Prompt ID | Category | Status | Runs | Details |",
        "| --- | --- | --- | --- | --- |",
    ]
    for r in run.results:
        status = "FLAKY" if r.flaky else ("PASS" if r.passed else "FAIL")
        fails = [a.message for a in r.assertion_results if not a.passed]
        if r.error:
            status = "ERROR"
            fails.insert(0, r.error)
        detail = _cell("; ".join(fails)) if fails else "OK"
        lines.append(
            f"| `{_cell(r.prompt_id)}` | `{r.category.value}` | **{status}** | {r.pass_count}/{r.total_runs} | {detail} |"
        )
    return "\n".join(lines)


def _render_diff_md(diff: DiffReport) -> str:
    s = diff.summary
    if s.regressions > 0:
        badge = "BLOCKED (Regressions Detected)"
    elif s.not_run > 0:
        badge = "INCOMPLETE (Some Prompts Not Run)"
    else:
        badge = "PASS (No Regressions)"
    lines = [
        f"## `skill-harness` Diff Report: `{diff.skill_name}` — {badge}",
        "",
        f"- **Baseline (`run_a`)**: `{diff.run_a}`",
        f"- **Candidate (`run_b`)**: `{diff.run_b}`",
        f"- **Pass Rate**: `{s.pass_rate_a:.1%}` -> `{s.pass_rate_b:.1%}` (**{s.pass_rate_delta:+.1%}**)",
        f"- **Breakdown**: `{s.regressions}` regressions, `{s.improved}` improved, "
        f"`{s.still_failing}` still failing, `{s.still_passing}` still passing, "
        f"`{s.flaky_shift}` flaky shifts, `{s.not_run}` not run, `{s.high_drift_count}` high drift",
        "",
        "| Prompt ID | Status | Before | After | Drift | Flips |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for p in diff.prompts:
        flips = ", ".join(f"`{f.type}` ({f.before_passed}->{f.after_passed})" for f in p.assertion_flips) or "-"
        drift_txt = f"{p.drift_score:.2f}" + (" (HIGH)" if p.high_drift else "")
        before_s = f"{p.before_pass_count}/{p.before_total_runs}" if p.before_total_runs else "-"
        after_s = f"{p.after_pass_count}/{p.after_total_runs}" if p.after_total_runs else "-"
        lines.append(
            f"| `{_cell(p.prompt_id)}` | **{p.status.value}** | {before_s} | {after_s} | {drift_txt} | {flips} |"
        )

    if diff.skill_diff:
        lines.extend(
            [
                "",
                "<details>",
                "<summary>SKILL.md Diff</summary>",
                "",
                *_diff_block(diff.skill_diff),
                "",
                "</details>",
            ]
        )

    for p in diff.prompts:
        if p.unified_output_diff and (p.status in (DiffStatus.REGRESSION, DiffStatus.IMPROVED) or p.high_drift):
            lines.extend(
                [
                    "",
                    "<details>",
                    f"<summary>Output Diff: {p.prompt_id} ({p.status.value})</summary>",
                    "",
                    *_diff_block(p.unified_output_diff),
                    "",
                    "</details>",
                ]
            )
    return "\n".join(lines)


def render_markdown(obj: RunRecord | DiffReport | ABLiftReport | RunSummaryWithDiff) -> str:
    """Render a RunRecord, DiffReport, ABLiftReport, or RunSummaryWithDiff as Markdown."""
    if isinstance(obj, RunRecord):
        return _render_run_md(obj)
    if isinstance(obj, DiffReport):
        return _render_diff_md(obj)
    if isinstance(obj, RunSummaryWithDiff):
        parts = [_render_run_md(obj.run)]
        if obj.diff is not None:
            parts.append("")
            parts.append(_render_diff_md(obj.diff))
        return "\n".join(parts)
    if isinstance(obj, ABLiftReport):
        parts = [
            f"## A/B Skill Lift Report: `{obj.skill_name}`",
            "",
            f"- **Without Skill (`{obj.without_skill_run.metadata.run_id}`)**: {obj.without_skill_run.metadata.pass_rate:.1%}",
            f"- **With Skill (`{obj.with_skill_run.metadata.run_id}`)**: {obj.with_skill_run.metadata.pass_rate:.1%}",
            f"- **Skill Lift**: **{obj.lift_pass_rate:+.1%}**",
            "",
            _render_diff_md(obj.diff),
        ]
        return "\n".join(parts)
    return str(obj)
