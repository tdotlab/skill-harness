"""Tests for MCP server tool/resource/prompt registration, behavior, and stdio hygiene."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

from skill_harness.mcp_server import create_mcp_server

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _extract_json_payload(call_result):
    """Extract parsed JSON from MCP CallToolResult or structured dict."""
    if getattr(call_result, "structured_content", None) is not None:
        return call_result.structured_content
    if getattr(call_result, "structuredContent", None) is not None:
        return call_result.structuredContent
    content = getattr(call_result, "content", call_result)
    if isinstance(content, list) and content:
        text = getattr(content[0], "text", None)
        if text is not None:
            return json.loads(text)
    if isinstance(content, dict):
        return content
    raise AssertionError(f"Unexpected tool result format: {call_result}")


def test_mcp_registration_and_tools(tmp_path: Path) -> None:
    mcp = create_mcp_server(storage_dir=tmp_path / ".skill-harness")

    async def _run():
        tools = await mcp.list_tools()
        tool_names = {t.name for t in tools}
        assert {
            "validate_skill_suite",
            "scaffold_golden_suite",
            "run_skill_eval",
            "run_ab_skill_lift",
            "compare_skill_runs",
            "promote_baseline",
            "list_skill_runs",
            "get_prompt_diff",
        }.issubset(tool_names)

        resources = await mcp.list_resources()
        uris = {str(r.uri) for r in resources}
        assert {
            "skill-harness://schema/evals",
            "skill-harness://runs/latest",
            "skill-harness://diff/latest",
        }.issubset(uris)

        prompts = await mcp.list_prompts()
        prompt_names = {p.name for p in prompts}
        assert {"tdd-skill-cycle", "triage-skill-regression"}.issubset(prompt_names)

        # Read schema resource
        schema_res = await mcp.read_resource("skill-harness://schema/evals")
        schema_contents = list(schema_res) if not isinstance(schema_res, dict) else [schema_res]
        raw_schema = getattr(schema_contents[0], "content", schema_contents[0])
        schema_obj = json.loads(raw_schema if isinstance(raw_schema, str) else raw_schema["text"])
        assert "json_schema" in schema_obj

        # Run v1, promote baseline, run v2-regressed, inspect prompt diff
        r1 = _extract_json_payload(
            await mcp.call_tool(
                "run_skill_eval",
                {
                    "skill_dir": str(FIXTURES / "sample-skill-v1"),
                    "runner": "mock",
                    "compare_to_baseline": False,
                },
            )
        )
        run1_id = r1["run"]["metadata"]["run_id"]
        await mcp.call_tool("promote_baseline", {"run_id": run1_id})

        r2 = _extract_json_payload(
            await mcp.call_tool(
                "run_skill_eval",
                {
                    "skill_dir": str(FIXTURES / "sample-skill-v2-regressed"),
                    "runner": "mock",
                    "compare_to_baseline": True,
                },
            )
        )
        run2_id = r2["run"]["metadata"]["run_id"]
        assert r2["diff"]["summary"]["regressions"] == 2

        cmp_res = _extract_json_payload(
            await mcp.call_tool(
                "compare_skill_runs",
                {"run_a": run1_id, "run_b": run2_id, "only_regressions": True},
            )
        )
        assert len(cmp_res["prompts"]) == 2

        pdiff = _extract_json_payload(
            await mcp.call_tool(
                "get_prompt_diff",
                {"run_a": run1_id, "run_b": run2_id, "prompt_id": "gp-01-happy-alter-table"},
            )
        )
        assert pdiff["status"] == "REGRESSION"
        assert "## Rollback Plan" in pdiff["before_output"]

        # Prompt rendering
        tdd_prompt = await mcp.get_prompt("tdd-skill-cycle", {"skill_dir": str(FIXTURES / "sample-skill-v1")})
        assert tdd_prompt.messages

    asyncio.run(_run())


def test_mcp_stdio_stdout_hygiene(tmp_path: Path) -> None:
    """Spawn real stdio MCP subprocess and verify every byte on stdout is valid JSON-RPC."""
    init_req = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest-client", "version": "0.1.0"},
            },
        }
    )
    initialized_notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    list_req = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})

    proc = subprocess.Popen(
        [sys.executable, "-m", "skill_harness.mcp_server", "--storage-dir", str(tmp_path / ".sh")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    try:
        proc.stdin.write(init_req + "\n")
        proc.stdin.flush()
        line1 = proc.stdout.readline()
        assert line1.strip(), "Expected initialize response on stdout"
        msg1 = json.loads(line1)
        assert msg1.get("jsonrpc") == "2.0" and msg1.get("id") == 1

        proc.stdin.write(initialized_notif + "\n" + list_req + "\n")
        proc.stdin.flush()
        line2 = proc.stdout.readline()
        assert line2.strip(), "Expected tools/list response on stdout"
        msg2 = json.loads(line2)
        assert msg2.get("jsonrpc") == "2.0" and msg2.get("id") == 2
        tool_names = {t["name"] for t in msg2["result"]["tools"]}
        assert "run_skill_eval" in tool_names

        proc.stdin.close()
        remaining_stdout = proc.stdout.read()
        stderr_out = proc.stderr.read()
        rc = proc.wait(timeout=5)
        assert rc == 0, f"stderr: {stderr_out}"
        for extra in remaining_stdout.splitlines():
            if extra.strip():
                assert json.loads(extra).get("jsonrpc") == "2.0"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
