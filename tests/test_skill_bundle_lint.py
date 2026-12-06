"""Linter tests verifying skills/ pass validation and reference only valid MCP tools and CLI commands."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import typer
from typer.testing import CliRunner

from skill_harness.cli import app as cli_app
from skill_harness.loader import validate_skill_and_suite
from skill_harness.mcp_server import create_mcp_server

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"

_CALL_RE = re.compile(r"\b([a-z][a-z0-9_]*)\(")
_BACKTICK_MCP_RE = re.compile(
    r"`((?:validate|scaffold|run|compare|promote|list|get)_[a-z0-9_]+)`"
)
_CLI_RE = re.compile(r"\bskill-harness\s+([a-z][a-z0-9-]*)(?:\s+([a-z][a-z0-9-]*))?")


def _get_registered_mcp_tools() -> set[str]:
    mcp = create_mcp_server()
    tools = asyncio.run(mcp.list_tools())
    return {t.name for t in tools}


def _get_registered_cli_commands() -> dict[str, set[str]]:
    root_cmd = typer.main.get_command(cli_app)
    commands = getattr(root_cmd, "commands", None)
    assert isinstance(commands, dict), f"Unexpected CLI root command type: {type(root_cmd)}"
    mapping: dict[str, set[str]] = {}
    for name, cmd in commands.items():
        subcommands = getattr(cmd, "commands", None)
        mapping[name] = set(subcommands.keys()) if isinstance(subcommands, dict) else set()
    return mapping


def test_skill_bundle_lint_validation_and_references() -> None:
    skill_mds = sorted(SKILLS_DIR.glob("*/SKILL.md"))
    assert len(skill_mds) == 3, f"Expected 3 bundled skills, found {skill_mds}"

    mcp_tools = _get_registered_mcp_tools()
    cli_commands = _get_registered_cli_commands()
    cli_runner = CliRunner()

    for skill_md in skill_mds:
        skill_dir = skill_md.parent
        text = skill_md.read_text(encoding="utf-8")

        # 1. Must pass library validator and CLI validate with exit 0, and stay < 250 lines
        val = validate_skill_and_suite(skill_dir)
        assert val.valid is True, f"{skill_dir.name} failed validation: {val.issues}"
        cli_res = cli_runner.invoke(cli_app, ["validate", str(skill_dir)])
        assert cli_res.exit_code == 0, f"{skill_dir.name} CLI validate failed:\n{cli_res.output}"
        assert len(text.splitlines()) < 250, f"{skill_dir.name} exceeds 250 lines"

        # 2. Every function-call reference `<name>(` must be a valid MCP tool
        called_names = set(_CALL_RE.findall(text))
        unknown_calls = called_names - mcp_tools
        assert not unknown_calls, f"{skill_dir.name} references unknown MCP call(s): {sorted(unknown_calls)}"

        # 3. Every backticked MCP-verb identifier must be a valid MCP tool
        backticked_tools = set(_BACKTICK_MCP_RE.findall(text))
        unknown_bt = backticked_tools - mcp_tools
        assert not unknown_bt, f"{skill_dir.name} references unknown backticked MCP tool(s): {sorted(unknown_bt)}"

        # 4. Every `skill-harness <cmd> [subcmd]` invocation must exist in CLI app
        cli_matches = _CLI_RE.findall(text)
        assert cli_matches, f"{skill_dir.name} should document CLI fallback commands"
        for cmd_name, sub_name in cli_matches:
            assert cmd_name in cli_commands, (
                f"{skill_dir.name} references unknown CLI command 'skill-harness {cmd_name}'"
            )
            subcommands = cli_commands[cmd_name]
            if subcommands:
                assert sub_name in subcommands, (
                    f"{skill_dir.name} references unknown CLI subcommand 'skill-harness {cmd_name} {sub_name}'"
                )
