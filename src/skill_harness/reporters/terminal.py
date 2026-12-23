"""Rich terminal reporter for runs, diffs, A/B lift, validation, and lists."""

from __future__ import annotations

from io import StringIO
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from skill_harness.models import (
    ABLiftReport,
    BaselineRecord,
    DiffReport,
    DiffStatus,
    RunMetadata,
    RunRecord,
    RunSummaryWithDiff,
    ValidationResult,
)


def trigger_note(count: int) -> str:
    return (
        f"Trigger checks skipped on {count} prompt(s): this runner cannot tell whether a skill "
        "triggered, so they were graded on their assertions only"
    )


def _make_console() -> tuple[Console, StringIO]:
    buf = StringIO()
    # markup=False: "[...]" in a prompt, message or model answer is text, not styling.
    console = Console(
        file=buf, force_terminal=False, color_system=None, width=160, markup=False, highlight=False
    )
    return console, buf


def _render_run_to_console(console: Console, run: RunRecord) -> None:
    meta = run.metadata
    header = (
        f"Run ID: {meta.run_id} | Skill: {meta.skill_name} | Mode: {meta.mode.value}\n"
        f"Runner: {meta.runner} ({meta.model or 'default'}) | "
        f"Pass Rate: {meta.passed_prompts}/{meta.total_prompts} ({meta.pass_rate:.1%}) | "
        f"Flaky: {meta.flaky_prompts}"
    )
    if meta.errored_prompts:
        header += f"\nIncomplete: {meta.errored_prompts} prompt(s) could not be run or judged"
    if meta.trigger_checks_skipped:
        header += f"\n{trigger_note(meta.trigger_checks_skipped)}"
    console.print(Panel(Text(header), title="skill-harness Run Summary"))

    table = Table(show_header=True, header_style="bold")
    table.add_column("Prompt ID")
    table.add_column("Category")
    table.add_column("Result")
    table.add_column("Runs")
    table.add_column("Details")

    for r in run.results:
        status_txt = "FLAKY" if r.flaky else ("PASS" if r.passed else "FAIL")
        failed_msgs = [a.message for a in r.assertion_results if not a.passed]
        if r.error:
            status_txt = "ERROR"
            failed_msgs.insert(0, r.error)
        detail = "; ".join(failed_msgs[:2]) if failed_msgs else "All assertions passed"
        if r.rubric_result is not None:
            detail += f" | rubric={r.rubric_result.weighted_score:.2f}"
        table.add_row(
            r.prompt_id,
            r.category.value,
            status_txt,
            f"{r.pass_count}/{r.total_runs}",
            detail,
        )
    console.print(table)


def _render_diff_to_console(console: Console, diff: DiffReport) -> None:
    s = diff.summary
    summary_text = (
        f"Skill: {diff.skill_name} | {diff.run_a} -> {diff.run_b}\n"
        f"Pass Rate: {s.pass_rate_a:.1%} -> {s.pass_rate_b:.1%} ({s.pass_rate_delta:+.1%}) | "
        f"Regressions: {s.regressions} | Improved: {s.improved} | "
        f"Still Failing: {s.still_failing} | Still Passing: {s.still_passing} | "
        f"Flaky Shifts: {s.flaky_shift} | Not Run: {s.not_run} | "
        f"High Drift: {s.high_drift_count}"
    )
    console.print(Panel(Text(summary_text), title="skill-harness Diff Summary"))

    table = Table(show_header=True, header_style="bold")
    table.add_column("Prompt ID")
    table.add_column("Status")
    table.add_column("Before")
    table.add_column("After")
    table.add_column("Drift")
    table.add_column("Assertion Flips")

    for p in diff.prompts:
        status_label = p.status.value
        if p.high_drift:
            status_label += " [HIGH DRIFT]"
        before_s = f"{p.before_pass_count}/{p.before_total_runs}" if p.before_total_runs else "-"
        after_s = f"{p.after_pass_count}/{p.after_total_runs}" if p.after_total_runs else "-"
        flips_s = ", ".join(f"{f.type}: {f.before_passed}->{f.after_passed}" for f in p.assertion_flips) or "-"
        table.add_row(p.prompt_id, status_label, before_s, after_s, f"{p.drift_score:.2f}", flips_s)
    console.print(table)

    regressions = [p for p in diff.prompts if p.status == DiffStatus.REGRESSION]
    for reg in regressions:
        if reg.unified_output_diff:
            console.print(
                Panel(
                    Text(reg.unified_output_diff.strip()),
                    title=Text(f"REGRESSION Diff: {reg.prompt_id}"),
                )
            )


def render_terminal(obj: Any) -> str:
    """Render any skill-harness report object to a Rich-formatted string."""
    console, buf = _make_console()

    if isinstance(obj, ValidationResult):
        status = "VALID" if obj.valid else "INVALID"
        console.print(
            Panel(
                f"Status: {status}\nSkill: {obj.skill_name or 'unknown'} ({obj.skill_path})\n"
                f"Suite: {obj.suite_path or 'none'} ({obj.prompt_count} prompts)",
                title="Validation Result",
            )
        )
        if obj.issues:
            tbl = Table(show_header=True)
            tbl.add_column("Level")
            tbl.add_column("Location")
            tbl.add_column("Message")
            for issue in obj.issues:
                tbl.add_row(issue.level.upper(), issue.location, issue.message)
            console.print(tbl)
        return buf.getvalue()

    if isinstance(obj, RunSummaryWithDiff):
        _render_run_to_console(console, obj.run)
        if obj.diff is not None:
            _render_diff_to_console(console, obj.diff)
        return buf.getvalue()

    if isinstance(obj, RunRecord):
        _render_run_to_console(console, obj)
        return buf.getvalue()

    if isinstance(obj, DiffReport):
        _render_diff_to_console(console, obj)
        return buf.getvalue()

    if isinstance(obj, ABLiftReport):
        console.print(
            Panel(
                f"Skill: {obj.skill_name}\n"
                f"Without Skill: {obj.without_skill_run.metadata.pass_rate:.1%} ({obj.without_skill_run.metadata.run_id})\n"
                f"With Skill:    {obj.with_skill_run.metadata.pass_rate:.1%} ({obj.with_skill_run.metadata.run_id})\n"
                f"Skill Lift:    {obj.lift_pass_rate:+.1%}\n"
                f"Improved: {len(obj.improved_prompts)} | Regressed: {len(obj.regressed_prompts)}",
                title="A/B Skill Lift Report",
            )
        )
        _render_diff_to_console(console, obj.diff)
        return buf.getvalue()

    if isinstance(obj, list):
        if not obj:
            console.print("No records found.")
            return buf.getvalue()
        if isinstance(obj[0], RunMetadata):
            tbl = Table(title="Saved Runs")
            tbl.add_column("Run ID", no_wrap=True)
            tbl.add_column("Skill")
            tbl.add_column("Mode", no_wrap=True)
            tbl.add_column("Runner")
            tbl.add_column("Pass Rate", no_wrap=True)
            tbl.add_column("Timestamp")
            for m in obj:
                tbl.add_row(
                    m.run_id,
                    m.skill_name,
                    m.mode.value,
                    m.runner,
                    f"{m.passed_prompts}/{m.total_prompts} ({m.pass_rate:.1%})",
                    m.timestamp,
                )
            console.print(tbl)
            return buf.getvalue()
        if isinstance(obj[0], BaselineRecord):
            tbl = Table(title="Pinned Baselines")
            tbl.add_column("Skill")
            tbl.add_column("Name")
            tbl.add_column("Run ID")
            tbl.add_column("Pass Rate")
            tbl.add_column("Updated")
            for b in obj:
                tbl.add_row(b.skill_name, b.baseline_name, b.run_id, f"{b.pass_rate:.1%}", b.updated_at)
            console.print(tbl)
            return buf.getvalue()

    console.print(str(obj))
    return buf.getvalue()
