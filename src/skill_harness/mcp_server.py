"""MCP server entrypoint (`skill-harness-mcp`) using mcp.server.mcpserver.MCPServer."""

from __future__ import annotations

import argparse
import functools
import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Configure all logging strictly to stderr before importing/creating MCP server.
logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    force=True,
)

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from skill_harness.differ import diff_runs, get_prompt_diff_detail
from skill_harness.engine import EvalEngine
from skill_harness.loader import (
    get_evals_schema_bundle,
    scaffold_eval_suite,
    validate_skill_and_suite,
)
from skill_harness.models import (
    ABLiftReport,
    BaselineRecord,
    DiffReport,
    PromptDiffDetail,
    RunMetadata,
    RunMode,
    RunSummaryWithDiff,
    ScaffoldResult,
    ValidationResult,
)
from skill_harness.runners.base import BaseRunner, RunnerError, create_runner
from skill_harness.runners.cli_agent_runner import CLI_PRESETS
from skill_harness.storage import RunStorage, redact_secrets


def _explained(tool: Callable[..., Any]) -> Callable[..., Any]:
    """Pass the reason for an expected failure on to the agent.

    The MCP library keeps the text of ordinary exceptions to itself, which would leave
    "no such run" or "API key missing" as a bare "Error executing tool".
    """

    @functools.wraps(tool)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return tool(*args, **kwargs)
        except (OSError, ValueError, KeyError, RunnerError) as exc:
            reason = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
            raise ToolError(redact_secrets(str(reason))) from exc

    return wrapper


def create_mcp_server(storage_dir: Path | str | None = None) -> MCPServer:
    """Create and configure the skill-harness MCPServer instance."""
    mcp = MCPServer(
        name="skill-harness",
        version="0.1.0",
        instructions=(
            "Evaluation and regression-testing harness for SKILL.md packages. "
            "Use validate_skill_suite, run_skill_eval, run_ab_skill_lift, compare_skill_runs, "
            "promote_baseline, list_skill_runs, and get_prompt_diff to test skills safely."
        ),
        log_level="WARNING",
    )

    def _storage() -> RunStorage:
        return RunStorage(storage_dir)

    def _runner(name: str, model: str | None) -> BaseRunner:
        runner = create_runner(name)
        # On the command line --model may hold a whole command. Here it comes from an
        # agent, which must not get a way to run any program it likes out of an eval tool.
        if runner.name == "cli" and model and not os.environ.get("SKILL_HARNESS_CLI_CMD"):
            if model.strip() not in CLI_PRESETS:
                raise ValueError(
                    f"With the cli runner, model must be one of {sorted(CLI_PRESETS)}. Set "
                    "SKILL_HARNESS_CLI_CMD where the server starts to use another command."
                )
        return runner

    @mcp.tool()
    @_explained
    def validate_skill_suite(skill_dir: str, suite_path: str | None = None) -> ValidationResult:
        """Validate SKILL.md frontmatter and evals.yaml schema with zero network or token cost."""
        return validate_skill_and_suite(skill_dir, suite_path)

    @mcp.tool()
    @_explained
    def scaffold_golden_suite(
        skill_dir: str, prompt_count: int = 10, overwrite: bool = False
    ) -> ScaffoldResult:
        """Scaffold a balanced golden evals.yaml suite in skill_dir."""
        return scaffold_eval_suite(skill_dir, prompt_count=prompt_count, overwrite=overwrite)

    @mcp.tool()
    @_explained
    def run_skill_eval(
        skill_dir: str,
        runner: str,
        model: str | None = None,
        mode: str = "with-skill",
        runs: int = 1,
        enable_judge: bool = False,
        compare_to_baseline: bool = True,
        prompt_ids: list[str] | None = None,
    ) -> RunSummaryWithDiff:
        """Run all or selected golden prompts for a skill and optionally diff against pinned/latest baseline."""
        storage = _storage()
        runner_impl = _runner(runner, model)
        engine = EvalEngine(runner=runner_impl, storage=storage)
        run_mode = RunMode(mode)
        if run_mode == RunMode.ab:
            raise ValueError("Use run_ab_skill_lift for A/B comparison mode.")

        record = engine.run_suite(
            skill_dir=skill_dir,
            mode=run_mode,
            model=model,
            runs=runs,
            enable_judge=enable_judge,
            prompt_ids=prompt_ids,
        )

        baseline_run_id: str | None = None
        diff_report: DiffReport | None = None
        if compare_to_baseline:
            baseline_run_id = storage.resolve_baseline_run_id(
                "pinned", skill_name=record.metadata.skill_name, exclude_run_id=record.metadata.run_id
            )
            if baseline_run_id is None:
                baseline_run_id = storage.resolve_baseline_run_id(
                    "latest",
                    skill_name=record.metadata.skill_name,
                    exclude_run_id=record.metadata.run_id,
                    like=record.metadata,
                )
            if baseline_run_id is not None:
                base_run = storage.load_run(baseline_run_id)
                diff_report = diff_runs(
                    base_run,
                    record,
                    skill_a=storage.load_skill_snapshot(baseline_run_id),
                    skill_b=storage.load_skill_snapshot(record.metadata.run_id),
                )
                storage.save_latest_diff(diff_report)

        return RunSummaryWithDiff(run=record, baseline_run_id=baseline_run_id, diff=diff_report)

    @mcp.tool()
    @_explained
    def run_ab_skill_lift(
        skill_dir: str, runner: str, model: str | None = None
    ) -> ABLiftReport:
        """Run without-skill vs with-skill back-to-back to measure skill lift over baseline."""
        storage = _storage()
        runner_impl = _runner(runner, model)
        engine = EvalEngine(runner=runner_impl, storage=storage)
        return engine.run_ab(skill_dir=skill_dir, model=model)

    @mcp.tool()
    @_explained
    def compare_skill_runs(
        run_a: str,
        run_b: str,
        only_regressions: bool = False,
        include_output_diffs: bool = True,
    ) -> DiffReport:
        """Compare two saved runs and classify regressions, improvements, and drift."""
        storage = _storage()
        rec_a = storage.load_run(run_a)
        rec_b = storage.load_run(run_b)
        report = diff_runs(
            rec_a,
            rec_b,
            skill_a=storage.load_skill_snapshot(run_a),
            skill_b=storage.load_skill_snapshot(run_b),
            only_regressions=only_regressions,
            include_output_diffs=include_output_diffs,
        )
        storage.save_latest_diff(report)
        return report

    @mcp.tool()
    @_explained
    def promote_baseline(run_id: str, baseline_name: str = "default") -> BaselineRecord:
        """Pin a run_id as a named baseline for its skill."""
        return _storage().set_baseline(run_id, baseline_name=baseline_name)

    @mcp.tool()
    @_explained
    def list_skill_runs(skill_name: str | None = None, limit: int = 20) -> list[RunMetadata]:
        """List recent evaluation runs in the workspace."""
        return _storage().list_runs(skill_name=skill_name, limit=limit)

    @mcp.tool()
    @_explained
    def get_prompt_diff(run_a: str, run_b: str, prompt_id: str) -> PromptDiffDetail:
        """Inspect the full unified output diff and assertion flips for a single prompt."""
        return get_prompt_diff_detail(_storage(), run_a, run_b, prompt_id)

    @mcp.resource("skill-harness://schema/evals", mime_type="application/json")
    def resource_evals_schema() -> str:
        """JSON Schema and annotated example of evals.yaml."""
        return json.dumps(get_evals_schema_bundle(), indent=2)

    @mcp.resource("skill-harness://runs/latest", mime_type="application/json")
    def resource_latest_run() -> str:
        """Summary of the most recent evaluation run in the workspace."""
        latest = _storage().get_latest_run()
        if latest is None:
            return json.dumps({"status": "empty", "message": "No runs recorded yet."}, indent=2)
        return latest.model_dump_json(indent=2)

    @mcp.resource("skill-harness://diff/latest", mime_type="application/json")
    def resource_latest_diff() -> str:
        """Most recent DiffReport JSON."""
        latest = _storage().load_latest_diff()
        if latest is None:
            return json.dumps({"status": "empty", "message": "No diff recorded yet."}, indent=2)
        return latest.model_dump_json(indent=2)

    @mcp.prompt("tdd-skill-cycle")
    def prompt_tdd_skill_cycle(skill_dir: str) -> str:
        """Guide an agent through a RED-GREEN-REFACTOR skill TDD cycle using skill-harness."""
        return (
            f"Run a TDD skill-creation cycle for `{skill_dir}`:\n"
            f"1. Call `validate_skill_suite(skill_dir=\"{skill_dir}\")` to confirm SKILL.md and evals.yaml are valid.\n"
            "2. Call `run_ab_skill_lift` to verify the RED baseline (`without-skill`) fails as expected and the GREEN draft (`with-skill`) produces measurable lift.\n"
            "3. Tighten loopholes in `SKILL.md` for any failing or weak prompts.\n"
            "4. Run `run_skill_eval` and `compare_skill_runs` against the previous run/baseline to verify zero regressions.\n"
            "5. When 10/10 golden prompts pass with zero regressions, call `promote_baseline(run_id)`."
        )

    @mcp.prompt("triage-skill-regression")
    def prompt_triage_skill_regression(run_a: str, run_b: str) -> str:
        """Guide an agent to inspect regressions and correlate them with the SKILL.md diff."""
        return (
            f"Triage regressions between baseline `{run_a}` and candidate `{run_b}`:\n"
            f"1. Call `compare_skill_runs(run_a=\"{run_a}\", run_b=\"{run_b}\", only_regressions=True)` to list every PASS -> FAIL flip and view `skill_diff`.\n"
            f"2. For each regressed prompt ID, call `get_prompt_diff(run_a=\"{run_a}\", run_b=\"{run_b}\", prompt_id=\"<id>\")`.\n"
            "3. Correlate the lost output behavior with removed or altered rules in `skill_diff`.\n"
            "4. Propose a minimal, non-regressing edit to `SKILL.md` and re-run `run_skill_eval` to verify zero regressions."
        )

    return mcp


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="skill-harness MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host for streamable-http")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port for streamable-http")
    parser.add_argument("--storage-dir", default=None, help="Override .skill-harness directory")
    args = parser.parse_args(argv)

    server = create_mcp_server(storage_dir=args.storage_dir)
    if args.transport == "streamable-http":
        server.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        server.run(transport="stdio")


if __name__ == "__main__":
    main()
