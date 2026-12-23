"""Typer CLI entrypoint for skill-harness."""

from __future__ import annotations

import os
import sys
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import typer

from skill_harness.differ import diff_runs
from skill_harness.engine import EvalEngine
from skill_harness.loader import parse_skill_md, scaffold_eval_suite, validate_skill_and_suite
from skill_harness.models import RunMode, RunSummaryWithDiff
from skill_harness.reporters import render_html, render_json, render_markdown, render_terminal
from skill_harness.runners.base import RunnerConfigError, RunnerError, create_runner
from skill_harness.storage import RunStorage, redact_secrets

app = typer.Typer(
    name="skill-harness",
    help="Evaluation and regression-testing harness for AI Agent Skills (SKILL.md packages).",
    no_args_is_help=True,
)
baseline_app = typer.Typer(help="Manage pinned skill baselines.", no_args_is_help=True)
runs_app = typer.Typer(help="Inspect historical evaluation runs.", no_args_is_help=True)
app.add_typer(baseline_app, name="baseline")
app.add_typer(runs_app, name="runs")


class OutputFormat(str, Enum):
    terminal = "terminal"
    json = "json"
    markdown = "markdown"
    html = "html"


def _render_output(obj: Any, fmt: OutputFormat, storage: RunStorage | None = None) -> str:
    if fmt == OutputFormat.json:
        return render_json(obj)
    if fmt == OutputFormat.markdown:
        return render_markdown(obj)
    if fmt == OutputFormat.html:
        return render_html(obj, storage=storage)
    return render_terminal(obj)


def _emit(text: str, out: Optional[Path]) -> None:
    text = redact_secrets(text)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        typer.echo(f"Wrote report to {out}")
    else:
        typer.echo(text, nl=not text.endswith("\n"))


def _report_errors(count: int) -> int:
    """Say that a run is incomplete; returns the exit code for that, or 0."""
    if not count:
        return 0
    typer.echo(
        f"Incomplete: {count} prompt(s) could not be run or judged. The rest is saved; "
        "run again and only the missing answers are requested.",
        err=True,
    )
    return 2


@app.command()
def validate(
    skill_dir: Path = typer.Argument(..., help="Path to directory containing SKILL.md"),
    suite: Optional[Path] = typer.Option(None, "--suite", help="Optional path to evals.yaml"),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format", help="Output format"),
) -> None:
    """Validate SKILL.md frontmatter and evals.yaml schema (zero network/token cost)."""
    if format not in (OutputFormat.terminal, OutputFormat.json):
        typer.echo(f"Unsupported format for validate: {format.value}", err=True)
        raise typer.Exit(code=2)
    result = validate_skill_and_suite(skill_dir, suite)
    rendered = render_json(result) if format == OutputFormat.json else render_terminal(result)
    typer.echo(rendered, nl=not rendered.endswith("\n"))
    raise typer.Exit(code=0 if result.valid else 2)


@app.command()
def init(
    skill_dir: Path = typer.Argument(..., help="Target skill directory"),
    prompts: int = typer.Option(10, "--prompts", min=1, help="Number of golden prompts to scaffold"),
    overwrite: bool = typer.Option(False, "--overwrite", help="Overwrite existing evals.yaml"),
) -> None:
    """Scaffold a balanced evals.yaml golden suite in <skill_dir>."""
    try:
        res = scaffold_eval_suite(skill_dir, prompt_count=prompts, overwrite=overwrite)
    except FileExistsError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except Exception as exc:
        typer.echo(f"Invalid init parameters: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(f"Scaffolded {res.prompt_count} prompts for '{res.skill_name}' at {res.suite_path}")


@app.command()
def run(
    skill_dir: Path = typer.Argument(..., help="Path to directory containing SKILL.md"),
    suite: Optional[Path] = typer.Option(None, "--suite", help="Path to evals.yaml"),
    runner: Optional[str] = typer.Option(
        None, "--runner", help="Runner backend: mock|openai|anthropic|gemini|cli"
    ),
    model: Optional[str] = typer.Option(None, "--model", help="Model name or CLI preset"),
    mode: RunMode = typer.Option(RunMode.with_skill, "--mode", help="Execution mode"),
    runs: int = typer.Option(1, "--runs", min=1, help="Repeat each prompt N times for flake detection"),
    concurrency: int = typer.Option(4, "--concurrency", min=1, help="Concurrent worker count"),
    include_refs: bool = typer.Option(False, "--include-refs", help="Include referenced files in prompt"),
    judge: bool = typer.Option(False, "--judge", help="Enable LLM-as-a-judge rubric grading"),
    judge_model: Optional[str] = typer.Option(None, "--judge-model", help="Model for LLM judge"),
    baseline: str = typer.Option(
        "none", "--baseline", help="Compare against baseline: run_id|pinned|latest|none or a baseline name"
    ),
    drift_threshold: float = typer.Option(
        0.35, "--drift-threshold", min=0.0, max=1.0, help="Normalized edit distance threshold"
    ),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format", help="Output format"),
    out: Optional[Path] = typer.Option(None, "--out", help="Write report to file path"),
    fail_on_regression: bool = typer.Option(
        False, "--fail-on-regression", help="Exit 1 if any PASS -> FAIL regression occurs (needs --baseline)"
    ),
    min_pass_rate: Optional[float] = typer.Option(
        None, "--min-pass-rate", min=0.0, max=1.0, help="Exit 1 if pass rate < threshold"
    ),
    cache: bool = typer.Option(True, "--cache/--no-cache", help="Enable/disable content-addressed cache"),
    storage_dir: Optional[Path] = typer.Option(
        None, "--storage-dir", help="Override .skill-harness storage directory"
    ),
) -> None:
    """Execute golden suite against a SKILL.md package."""
    resolved_runner_name = (runner or os.environ.get("SKILL_HARNESS_RUNNER", "")).strip()
    if not resolved_runner_name:
        typer.echo(
            "Error: --runner is required (or set SKILL_HARNESS_RUNNER). "
            "Use --runner mock for offline deterministic runs.",
            err=True,
        )
        raise typer.Exit(code=2)

    storage = RunStorage(storage_dir)
    try:
        runner_impl = create_runner(resolved_runner_name)
    except RunnerConfigError as exc:
        typer.echo(f"Configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    engine = EvalEngine(runner=runner_impl, storage=storage)

    try:
        if mode == RunMode.ab:
            ab_report = engine.run_ab(
                skill_dir=skill_dir,
                suite_path=suite,
                model=model,
                runs=runs,
                concurrency=concurrency,
                include_refs=include_refs,
                enable_judge=judge,
                judge_model=judge_model,
                use_cache=cache,
                drift_threshold=drift_threshold,
            )
            rendered = _render_output(ab_report, format, storage=storage)
            _emit(rendered, out)

            exit_code = 0
            if min_pass_rate is not None and ab_report.with_skill_run.metadata.pass_rate < min_pass_rate:
                exit_code = 1
            if fail_on_regression and ab_report.diff.summary.regressions > 0:
                exit_code = 1
            errored = (
                ab_report.without_skill_run.metadata.errored_prompts
                + ab_report.with_skill_run.metadata.errored_prompts
            )
            raise typer.Exit(code=_report_errors(errored) or exit_code)

        # Settle what to compare with before spending anything on the run.
        baseline_run_id: str | None = None
        wanted = baseline.strip().lower() or "none"
        if wanted == "none":
            if fail_on_regression:
                raise ValueError(
                    "--fail-on-regression needs something to compare with: add --baseline "
                    "pinned, latest or a run id"
                )
        elif wanted != "latest":
            skill_name = parse_skill_md(skill_dir).frontmatter.name
            baseline_run_id = storage.resolve_baseline_run_id(baseline, skill_name=skill_name)
            if baseline_run_id is None:
                raise ValueError(
                    f"No baseline is pinned for '{skill_name}'. Pin one with "
                    "`skill-harness baseline set <run_id>`"
                )
            base_run = storage.load_run(baseline_run_id)

        run_record = engine.run_suite(
            skill_dir=skill_dir,
            suite_path=suite,
            mode=mode,
            model=model,
            runs=runs,
            concurrency=concurrency,
            include_refs=include_refs,
            enable_judge=judge,
            judge_model=judge_model,
            use_cache=cache,
        )

        diff_report = None
        if wanted == "latest":
            baseline_run_id = storage.resolve_baseline_run_id(
                "latest",
                skill_name=run_record.metadata.skill_name,
                exclude_run_id=run_record.metadata.run_id,
                like=run_record.metadata,
            )
            if baseline_run_id is None:
                typer.echo("Note: no earlier run like this one, so nothing was compared.", err=True)
            else:
                base_run = storage.load_run(baseline_run_id)
        if baseline_run_id is not None:
            skill_a = storage.load_skill_snapshot(baseline_run_id)
            skill_b = storage.load_skill_snapshot(run_record.metadata.run_id)
            diff_report = diff_runs(
                base_run,
                run_record,
                skill_a=skill_a,
                skill_b=skill_b,
                drift_threshold=drift_threshold,
            )
            storage.save_latest_diff(diff_report)

        summary_obj = RunSummaryWithDiff(
            run=run_record, baseline_run_id=baseline_run_id, diff=diff_report
        )
        rendered = _render_output(summary_obj, format, storage=storage)
        _emit(rendered, out)

        exit_code = 0
        if fail_on_regression or min_pass_rate is not None:
            if fail_on_regression and diff_report is not None and diff_report.summary.regressions > 0:
                exit_code = 1
            if min_pass_rate is not None and run_record.metadata.pass_rate < min_pass_rate:
                exit_code = 1
        elif mode == RunMode.with_skill and run_record.metadata.failed_prompts > 0:
            exit_code = 1

        raise typer.Exit(code=_report_errors(run_record.metadata.errored_prompts) or exit_code)

    except typer.Exit:
        raise
    except (FileNotFoundError, ValueError, RunnerConfigError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    except RunnerError as exc:
        typer.echo(redact_secrets(f"Runner error: {exc}"), err=True)
        raise typer.Exit(code=2) from exc
    except OSError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc


@app.command()
def diff(
    run_a: str = typer.Argument(..., help="Baseline run ID"),
    run_b: str = typer.Argument(..., help="Candidate run ID"),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format", help="Output format"),
    out: Optional[Path] = typer.Option(None, "--out", help="Write report to file path"),
    only_regressions: bool = typer.Option(
        False, "--only-regressions", help="Only include REGRESSION prompts in output list"
    ),
    drift_threshold: float = typer.Option(
        0.35, "--drift-threshold", min=0.0, max=1.0, help="Drift threshold for STILL_PASSING prompts"
    ),
    storage_dir: Optional[Path] = typer.Option(None, "--storage-dir", help="Storage directory"),
) -> None:
    """Compare two saved evaluation runs and classify regressions/improvements/drift."""
    storage = RunStorage(storage_dir)
    try:
        rec_a = storage.load_run(run_a)
        rec_b = storage.load_run(run_b)
        skill_a = storage.load_skill_snapshot(run_a)
        skill_b = storage.load_skill_snapshot(run_b)
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    report = diff_runs(
        rec_a,
        rec_b,
        skill_a=skill_a,
        skill_b=skill_b,
        drift_threshold=drift_threshold,
        only_regressions=only_regressions,
    )
    storage.save_latest_diff(report)
    rendered = _render_output(report, format, storage=storage)
    _emit(rendered, out)


@baseline_app.command("set")
def baseline_set(
    run_id: str = typer.Argument(..., help="Run ID to pin as baseline"),
    name: str = typer.Option("default", "--name", help="Baseline name (e.g. default, main)"),
    storage_dir: Optional[Path] = typer.Option(None, "--storage-dir", help="Storage directory"),
) -> None:
    """Pin an evaluation run as a named baseline."""
    storage = RunStorage(storage_dir)
    try:
        record = storage.set_baseline(run_id, baseline_name=name)
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
    typer.echo(
        f"Pinned baseline '{record.baseline_name}' for '{record.skill_name}' -> {record.run_id} "
        f"(pass_rate={record.pass_rate:.1%})"
    )


@baseline_app.command("list")
def baseline_list(
    skill: Optional[str] = typer.Option(None, "--skill", help="Filter by skill name"),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format", help="Output format"),
    storage_dir: Optional[Path] = typer.Option(None, "--storage-dir", help="Storage directory"),
) -> None:
    """List pinned baselines."""
    storage = RunStorage(storage_dir)
    records = storage.list_baselines(skill_name=skill)
    rendered = render_json(records) if format == OutputFormat.json else render_terminal(records)
    typer.echo(rendered, nl=not rendered.endswith("\n"))


@runs_app.command("list")
def runs_list(
    skill: Optional[str] = typer.Option(None, "--skill", help="Filter by skill name"),
    limit: int = typer.Option(20, "--limit", min=1, help="Max runs to display"),
    format: OutputFormat = typer.Option(OutputFormat.terminal, "--format", help="Output format"),
    storage_dir: Optional[Path] = typer.Option(None, "--storage-dir", help="Storage directory"),
) -> None:
    """List historical evaluation runs."""
    storage = RunStorage(storage_dir)
    records = storage.list_runs(skill_name=skill, limit=limit)
    rendered = render_json(records) if format == OutputFormat.json else render_terminal(records)
    typer.echo(rendered, nl=not rendered.endswith("\n"))


def main() -> None:
    # Reports use characters that Windows' legacy code pages cannot print.
    for stream in (sys.stdout, sys.stderr):
        if (stream.encoding or "").lower().replace("-", "") != "utf8" and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    main()
