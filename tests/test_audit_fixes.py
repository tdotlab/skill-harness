"""Regression tests: lost runs, stale caches, real runners, gates, reports and MCP limits."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from skill_harness.cli import app
from skill_harness.engine import EvalEngine
from skill_harness.graders.deterministic import evaluate_assertion, grade_deterministic
from skill_harness.graders.llm_judge import LLMJudgeGrader
from skill_harness.loader import load_eval_suite, validate_skill_and_suite
from skill_harness.models import (
    AssertionSpec,
    DiffStatus,
    GoldenPrompt,
    RunMode,
    RunnerConfig,
    RunnerOutput,
)
from skill_harness.differ import diff_runs
from skill_harness.reporters import render_html, render_markdown, render_terminal
from skill_harness.runners.base import BaseRunner, RunnerConfigError, RunnerError, create_runner
from skill_harness.runners.cli_agent_runner import CLI_PRESETS, CLIAgentRunner
from skill_harness.storage import RunStorage, redact_secrets

FIXTURES = Path(__file__).resolve().parent / "fixtures"
GOOD_JUDGE = '{"verdicts": [{"id": "ok", "passed": true, "score": 1.0}]}'
cli = CliRunner()


def make_skill(root: Path, prompts: list[dict], name: str = "demo") -> Path:
    skill = root / name
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Use it\n---\nSay hello.\n", encoding="utf-8")
    suite = {"version": 1, "skill_name": name, "prompts": prompts}
    (skill / "evals.yaml").write_text(yaml.safe_dump(suite), encoding="utf-8")
    return skill


def prompt(pid: str, **extra) -> dict:
    return {
        "id": pid,
        "category": "happy_path",
        "input": f"ask {pid}",
        "assertions": [{"type": "contains_all", "values": ["hello"]}],
        **extra,
    }


class Script(BaseRunner):
    """Answers from a function and counts the calls, standing in for a paid model."""

    name = "script"

    def __init__(self, answer) -> None:
        self.answer = answer
        self.calls: list[str] = []

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        self.calls.append(user_prompt)
        out = self.answer(system_prompt, user_prompt)
        return out if isinstance(out, RunnerOutput) else RunnerOutput(text=out, model="m")


def engine(runner: BaseRunner, root: Path, **kw) -> EvalEngine:
    return EvalEngine(runner, RunStorage(root / "store"), retry_delay_seconds=0, **kw)


# --- one lost call -------------------------------------------------------------------


def test_one_failed_call_keeps_the_other_answers(tmp_path: Path) -> None:
    down = {"bad"}

    def answer(_sys: str, user: str) -> str:
        if any(f"ask {b}" in user for b in down):
            raise RunnerError("HTTP 503")
        return "hello"

    skill = make_skill(tmp_path, [prompt("a"), prompt("bad"), prompt("c")])
    runner = Script(answer)
    eng = engine(runner, tmp_path)
    first = eng.run_suite(skill)
    assert [r.passed for r in first.results] == [True, False, True]
    assert first.results[1].error == "HTTP 503"
    assert not first.results[1].flaky
    assert first.metadata.errored_prompts == 1
    assert eng.storage.load_run(first.metadata.run_id).metadata.errored_prompts == 1

    # The next run asks only for what is missing.
    down.clear()
    runner.calls.clear()
    second = eng.run_suite(skill)
    assert runner.calls == ["ask bad"]
    assert second.metadata.pass_rate == 1.0

    # An outage is neither a regression nor an improvement, and is no baseline.
    assert diff_runs(second, first).summary.regressions == 0
    assert diff_runs(second, first).summary.not_run == 1
    assert diff_runs(first, second).prompts[1].status == DiffStatus.NOT_RUN
    with pytest.raises(ValueError, match="incomplete"):
        eng.storage.set_baseline(first.metadata.run_id)


def test_a_run_with_no_answers_is_an_error(tmp_path: Path) -> None:
    def answer(_sys: str, _user: str) -> str:
        raise RunnerError("HTTP 500")

    runner = Script(answer)
    eng = engine(runner, tmp_path)
    with pytest.raises(RunnerError, match="No prompt got an answer.*HTTP 500"):
        eng.run_suite(make_skill(tmp_path, [prompt("a")]))
    assert len(runner.calls) == 3
    assert eng.storage.list_runs() == []


def test_failed_judge_keeps_the_answer_and_is_not_cached(tmp_path: Path) -> None:
    judge_reply = ["I think it is fine!"]
    runner = Script(lambda s, _u: judge_reply[0] if "evaluation judge" in s else "hello")
    skill = make_skill(tmp_path, [prompt("a", rubric=[{"id": "ok", "criterion": "good"}])])
    eng = engine(runner, tmp_path)
    first = eng.run_suite(skill, enable_judge=True)
    assert first.results[0].output_text == "hello"
    assert "Judge gave no verdict" in first.results[0].error
    judge_reply[0] = GOOD_JUDGE
    assert eng.run_suite(skill, enable_judge=True).results[0].passed


def test_missing_context_file_stops_before_any_call(tmp_path: Path) -> None:
    runner = Script(lambda *_: "hello")
    skill = make_skill(tmp_path, [prompt("a"), prompt("b", context_files=["gone.sql"])])
    with pytest.raises(RunnerConfigError, match="gone.sql"):
        engine(runner, tmp_path).run_suite(skill)
    assert runner.calls == []


# --- cache ---------------------------------------------------------------------------


def test_cache_notices_the_judge(tmp_path: Path) -> None:
    fail = '{"verdicts": [{"id": "ok", "score": 0.5}]}'
    runner = Script(lambda s, _u: fail if "evaluation judge" in s else "hello")
    skill = make_skill(tmp_path, [prompt("a", rubric=[{"id": "ok", "criterion": "good"}])])
    eng = engine(runner, tmp_path)
    assert eng.run_suite(skill).results[0].passed
    judged = eng.run_suite(skill, enable_judge=True).results[0]
    assert judged.rubric_result is not None and not judged.passed

    suite = yaml.safe_load((skill / "evals.yaml").read_text())
    suite["defaults"] = {"judge_rubric_pass_threshold": 0.4}
    (skill / "evals.yaml").write_text(yaml.safe_dump(suite))
    assert eng.run_suite(skill, enable_judge=True).results[0].passed


def test_cache_notices_an_edited_context_file(tmp_path: Path) -> None:
    runner = Script(lambda _s, user: "hello" if "good" in user else "no")
    skill = make_skill(tmp_path, [prompt("a", context_files=["f.txt"])])
    (skill / "f.txt").write_text("bad")
    eng = engine(runner, tmp_path)
    assert not eng.run_suite(skill).results[0].passed
    (skill / "f.txt").write_text("good")
    assert eng.run_suite(skill).results[0].passed
    assert eng.run_suite(skill).results[0].cached_hits == 1


def test_cache_notices_another_cli_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    skill = make_skill(tmp_path, [prompt("a")])
    eng = engine(CLIAgentRunner(), tmp_path)
    for word, passes in (("bye", False), ("hello", True)):
        monkeypatch.setenv("SKILL_HARNESS_CLI_CMD", f'"{sys.executable}" -c "print(\'{word}\')"')
        assert eng.run_suite(skill).results[0].passed is passes


# --- real runners --------------------------------------------------------------------


def test_scaffolded_suite_can_pass_on_a_runner_that_cannot_see_triggers(tmp_path: Path) -> None:
    answer = '{"status": "ok", "summary": "' + "word " * 20 + '"}'
    skill = make_skill(tmp_path, [prompt("x")])
    assert cli.invoke(app, ["init", str(skill), "--overwrite"]).exit_code == 0
    run = engine(Script(lambda *_: answer), tmp_path).run_suite(skill)
    assert run.metadata.pass_rate == 1.0
    assert run.metadata.trigger_checks_skipped == 10
    assert "Trigger checks skipped on 10" in render_terminal(run)
    assert "Trigger checks skipped on 10" in render_markdown(run)


def test_trigger_check_alone_is_not_a_free_pass() -> None:
    only_trigger = GoldenPrompt(id="a", category="happy_path", input="x", expect_skill_triggered=True)
    assert grade_deterministic(RunnerOutput(text="x"), only_trigger)[0] is False
    assert grade_deterministic(RunnerOutput(text="x", skill_triggered=True), only_trigger)[0] is True


class FakeApi:
    def __init__(self, respond) -> None:
        self.bodies: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.bodies.append(body)
                status, reply = respond(body)
                raw = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_args) -> None:
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def fake_api(monkeypatch: pytest.MonkeyPatch):
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(key, "test-key-not-real")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    made: list[FakeApi] = []

    def make(respond) -> FakeApi:
        made.append(FakeApi(respond))
        return made[-1]

    yield make
    for api in made:
        api.server.shutdown()
        api.server.server_close()


def test_openai_runner_adapts_to_models_that_refuse_old_settings(fake_api) -> None:
    def respond(body: dict):
        if "max_tokens" in body:
            return 400, {"error": {"message": "'max_tokens' is not supported. Use 'max_completion_tokens' instead."}}
        if "temperature" in body:
            return 400, {"error": {"message": "'temperature' does not support 0 with this model."}}
        call = {"function": {"name": "t", "arguments": "[1]"}}
        return 200, {"choices": [{"message": {"content": "hi", "tool_calls": [call]}}], "usage": {"prompt_tokens": None}}

    api = fake_api(respond)
    runner = create_runner("openai", base_url=api.url)
    out = runner.run("s", "u", RunnerConfig())
    assert (out.text, out.tool_calls[0].arguments) == ("hi", {"raw": [1]})
    assert len(api.bodies) == 3
    runner.run("s", "u", RunnerConfig())
    assert len(api.bodies) == 4, "the second call should already know"


def test_anthropic_runner_drops_temperature_and_leaves_room_to_think(fake_api) -> None:
    def respond(body: dict):
        if "temperature" in body:
            return 400, {"error": {"message": "temperature is not supported for this model"}}
        return 200, {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "hi"}]}

    api = fake_api(respond)
    out = create_runner("anthropic", base_url=api.url).run("s", "u", RunnerConfig())
    assert out.text == "hi"
    assert api.bodies[-1]["max_tokens"] >= 16_000
    assert api.bodies[-1]["model"] != "claude-sonnet-4-20250514"  # retired June 2026


@pytest.mark.parametrize(
    ("status", "reply", "calls"),
    [(401, {"error": "bad key"}, 1), (503, {"error": "busy"}, 3), (200, b"<html>", 3), (200, [1], 3)],
)
def test_only_failures_that_can_pass_are_repeated(fake_api, tmp_path: Path, status, reply, calls) -> None:
    api = fake_api(lambda _b: (status, reply))
    skill = make_skill(tmp_path, [prompt("a")])
    with pytest.raises(RunnerError, match="OpenAI API"):
        engine(create_runner("openai", base_url=api.url), tmp_path).run_suite(skill)
    assert len(api.bodies) == calls


# --- cli runner ----------------------------------------------------------------------


def py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def test_cli_runner_does_not_share_our_stdin() -> None:
    out = CLIAgentRunner(py("import sys; print(repr(sys.stdin.read()))") + " {prompt}").run("s", "u", RunnerConfig())
    assert out.text.strip() == "''"


def test_cli_runner_fills_placeholders_once_and_keeps_utf8() -> None:
    code = "import sys; sys.stdout.buffer.write(sys.argv[1].encode())"
    runner = CLIAgentRunner(py(code) + " {system_prompt}|{user_prompt}|{model}")
    out = runner.run("sys", "é {system_prompt}", RunnerConfig(model="m1"))
    assert out.text == "sys|é {system_prompt}|m1"
    assert out.model == "m1"
    with pytest.raises(RunnerConfigError, match="needs a model"):
        runner.run("s", "u", RunnerConfig())


def test_cli_runner_reports_the_command_when_the_model_was_not_used() -> None:
    out = CLIAgentRunner(py("print(1)")).run("s", "u", RunnerConfig(model="some-model"))
    assert out.model == sys.executable


def test_presets_send_the_prompt_on_stdin_and_let_codex_start() -> None:
    assert not any("{prompt}" in command for command in CLI_PRESETS.values())
    # Codex refuses a folder that is not a Git repository, and ours is empty.
    assert "--skip-git-repo-check" in CLI_PRESETS["codex"]


@pytest.mark.skipif(os.name == "nt", reason="uses sh")
def test_timeout_stops_what_the_agent_started(tmp_path: Path) -> None:
    mark = tmp_path / "alive"
    script = tmp_path / "agent.sh"
    script.write_text(f"(sleep 2; touch '{mark}') &\nwait\n")
    start = time.monotonic()
    with pytest.raises(RunnerError, match="timed out"):
        CLIAgentRunner(f"sh {script}").run("s", "u", RunnerConfig(timeout_seconds=1))
    assert time.monotonic() - start < 1.9
    time.sleep(1.6)
    assert not mark.exists()


# --- suites and grading --------------------------------------------------------------


@pytest.mark.parametrize(
    "assertion",
    [
        {"type": "min_words", "value": "ten"},
        {"type": "max_words"},
        {"type": "not_contains"},
        {"type": "tool_not_called"},
        {"type": "section_headers"},
        {"type": "json_keys_present"},
        {"type": "contains_any", "values": [""]},
        {"type": "command_present"},
    ],
)
def test_assertions_that_check_nothing_are_refused(tmp_path: Path, assertion: dict) -> None:
    skill = make_skill(tmp_path, [prompt("a", assertions=[assertion])])
    with pytest.raises(ValueError, match="needs|matches everything"):
        load_eval_suite(skill)
    assert not validate_skill_and_suite(skill).valid


def test_validate_points_out_typos_and_empty_prompts(tmp_path: Path) -> None:
    skill = make_skill(tmp_path, [{"id": "a", "category": "format", "input": "x", "assertion": []}])
    result = validate_skill_and_suite(skill)
    text = " ".join(i.message for i in result.issues)
    assert result.valid and "assertion" in text and "always passes" in text
    assert validate_skill_and_suite(FIXTURES / "sample-skill-v1" / "SKILL.md").issues == []


def test_grading_edges() -> None:
    header = AssertionSpec(type="section_headers", headers=["Ready?"])
    assert evaluate_assertion(0, header, RunnerOutput(text="## Ready?\nyes")).passed
    assert not evaluate_assertion(
        0, AssertionSpec(type="section_headers", headers=["Risk"]), RunnerOutput(text="## Risky")
    ).passed
    bad_date = evaluate_assertion(0, AssertionSpec(type="valid_yaml"), RunnerOutput(text="day: 2026-13-45"))
    assert not bad_date.passed


@pytest.mark.parametrize("reply", ["[]", '{"verdicts": [{"id": "ok", "score": "high"}]}', '{"verdicts": [{"id": "ok", "score": NaN}]}'])
def test_judge_survives_odd_replies(reply: str) -> None:
    golden = GoldenPrompt(id="a", category="format", input="x", rubric=[{"id": "ok", "criterion": "c"}])
    result = LLMJudgeGrader(Script(lambda *_: reply)).grade(golden, RunnerOutput(text="x"))
    assert not result.passed and result.error


def test_judge_is_told_the_threshold_in_use() -> None:
    seen: list[str] = []
    golden = GoldenPrompt(id="a", category="format", input="x", rubric=[{"id": "ok", "criterion": "c"}])
    LLMJudgeGrader(Script(lambda s, _u: seen.append(s) or GOOD_JUDGE)).grade(golden, RunnerOutput(text="x"), threshold=0.6)
    assert ">= 0.6" in seen[0] and "0.8" not in seen[0]


# --- baselines and gates -------------------------------------------------------------


def run_cli(tmp_path: Path, *args: str):
    skill = str(FIXTURES / "sample-skill-v2-regressed")
    return cli.invoke(app, ["run", skill, "--runner", "mock", "--storage-dir", str(tmp_path / "s"), *args])


def test_gate_without_a_baseline_does_not_pass_quietly(tmp_path: Path) -> None:
    for args in (["--fail-on-regression"], ["--fail-on-regression", "--baseline", "pinned"], ["--baseline", "nope"]):
        assert run_cli(tmp_path, *args).exit_code == 2
    assert RunStorage(tmp_path / "s").list_runs() == [], "refused before the run was paid for"
    first = run_cli(tmp_path, "--fail-on-regression", "--baseline", "latest")
    assert first.exit_code == 0 and "nothing was compared" in first.output


def test_latest_skips_the_without_skill_half(tmp_path: Path) -> None:
    eng = engine(create_runner("mock"), tmp_path)
    skill = FIXTURES / "sample-skill-v1"
    with_skill = eng.run_suite(skill)
    eng.run_suite(skill, mode=RunMode.without_skill)
    latest = eng.storage.resolve_baseline_run_id("latest", with_skill.metadata.skill_name, like=with_skill.metadata)
    assert latest == with_skill.metadata.run_id
    with pytest.raises(ValueError, match="own meaning"):
        eng.storage.set_baseline(latest, "latest")


def test_incomplete_run_exits_2_and_still_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code = "import sys; t=sys.stdin.read(); sys.exit(3) if 'ask bad' in t else print('hello')"
    monkeypatch.setenv("SKILL_HARNESS_CLI_CMD", py(code))
    monkeypatch.setattr("skill_harness.engine.time.sleep", lambda _s: None)
    skill = make_skill(tmp_path, [prompt("a"), prompt("bad")])
    out = tmp_path / "r.md"
    res = cli.invoke(app, ["run", str(skill), "--runner", "cli", "--format", "markdown", "--out", str(out), "--storage-dir", str(tmp_path / "s")])
    assert res.exit_code == 2 and "Incomplete: 1 prompt" in res.output
    assert "**ERROR**" in out.read_text(encoding="utf-8")


# --- storage and reports -------------------------------------------------------------


def test_prompt_ids_that_look_alike_keep_their_own_files(tmp_path: Path) -> None:
    skill = make_skill(tmp_path, [prompt("a/b"), prompt("a_b"), prompt("A_b")])
    eng = engine(Script(lambda _s, user: f"hello {user}"), tmp_path)
    run = eng.run_suite(skill)
    files = list((eng.storage.runs_dir / run.metadata.run_id / "outputs").iterdir())
    assert {f.read_text() for f in files} == {"hello ask a/b", "hello ask a_b", "hello ask A_b"}
    assert len({f.name.lower() for f in files}) == 3


def test_redaction_covers_other_secrets_and_printed_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_SERVICE_TOKEN", 'abc"def-ghi-jkl')
    assert "def-ghi" not in redact_secrets(json.dumps({"x": 'abc"def-ghi-jkl'}))
    monkeypatch.setenv("SKILL_HARNESS_CLI_CMD", py("import os; print(os.environ['OPENAI_API_KEY'])"))
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key-123")
    skill = make_skill(tmp_path, [prompt("a")])
    res = cli.invoke(app, ["run", str(skill), "--runner", "cli", "--format", "json", "--storage-dir", str(tmp_path / "s")])
    assert "not-a-real-key-123" not in res.output and "[REDACTED:OPENAI_API_KEY]" in res.output


def test_reports_show_model_text_as_it_is(tmp_path: Path) -> None:
    nasty = "[/red] a | b <img src=x>\n```\nfence\n```"
    items = [prompt("p[/x]|1", assertions=[{"type": "contains_all", "values": [nasty]}])]
    good = engine(Script(lambda *_: nasty), tmp_path).run_suite(make_skill(tmp_path, items), use_cache=False)
    bad = engine(Script(lambda *_: "--- cut here\nother"), tmp_path).run_suite(make_skill(tmp_path, items), use_cache=False)
    diff = diff_runs(good, bad)
    assert "[/red]" in render_terminal(bad) and "p[/x]|1" in render_terminal(diff)
    markdown = render_markdown(bad)
    row = next(line for line in markdown.splitlines() if "**FAIL**" in line)
    assert row.replace("\\|", "").count("|") == 6 and "<img" not in row
    assert "````diff" in render_markdown(diff)
    assert "cut here" in render_html(diff)


def test_main_prints_reports_on_a_legacy_code_page(tmp_path: Path) -> None:
    import subprocess

    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    cmd = [sys.executable, "-m", "skill_harness.cli", "run", str(FIXTURES / "sample-skill-v1"), "--runner", "mock", "--storage-dir", str(tmp_path)]
    done = subprocess.run(cmd, capture_output=True, env=env)
    assert b"UnicodeEncodeError" not in done.stderr and b"Prompt ID" in done.stdout


# --- mcp -----------------------------------------------------------------------------


def test_mcp_model_is_not_a_way_to_run_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from skill_harness.mcp_server import create_mcp_server

    monkeypatch.delenv("SKILL_HARNESS_CLI_CMD", raising=False)
    skill = make_skill(tmp_path, [prompt("a")])
    mark = tmp_path / "ran"
    server = create_mcp_server(tmp_path / "s")
    touch = shutil.which("touch") or "touch"
    for tool in ("run_skill_eval", "run_ab_skill_lift"):
        args = {"skill_dir": str(skill), "runner": "cli", "model": f"{touch} {mark}"}
        with pytest.raises(Exception, match="model must be one of"):
            asyncio.run(server.call_tool(tool, args))
        assert not mark.exists()


def test_mcp_failures_say_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from skill_harness.mcp_server import create_mcp_server

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    server = create_mcp_server(tmp_path / "s")
    with pytest.raises(Exception, match="Run 'nope' not found"):
        asyncio.run(server.call_tool("promote_baseline", {"run_id": "nope"}))
    args = {"skill_dir": str(FIXTURES / "sample-skill-v1"), "runner": "anthropic"}
    with pytest.raises(Exception, match="ANTHROPIC_API_KEY"):
        asyncio.run(server.call_tool("run_skill_eval", args))
