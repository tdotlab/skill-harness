"""Subprocess adapter for local CLI agent harnesses (claude, codex, gemini, custom)."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Any

from skill_harness.models import RunnerConfig, RunnerOutput
from skill_harness.runners.base import (
    BaseRunner,
    RunnerConfigError,
    RunnerError,
    RunnerRequestError,
)

# Each reads the prompt from stdin, which has no length limit and survives the .cmd
# launchers that npm installs on Windows. Codex refuses to start in our empty temporary
# directory unless told that it need not be a Git repository.
CLI_PRESETS: dict[str, str] = {
    "claude": "claude -p",
    "codex": "codex exec --skip-git-repo-check -",
    "gemini": "gemini",
}

_PLACEHOLDER_RE = re.compile(r"\{(?:prompt|system_prompt|user_prompt|model)\}")


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    """Stop an agent and everything it started, not only the process we launched."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()


def _run_process(
    cmd: list[str], stdin_input: str | None, cwd: str, timeout: float, label: str
) -> tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            cmd,
            # Never share our own stdin: under the MCP server it carries the protocol.
            stdin=subprocess.DEVNULL if stdin_input is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            shell=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        raise RunnerRequestError(
            f"Could not start CLI runner '{label}': {exc}. If the prompt is too long for a "
            "command line, use a template without {prompt} and it is sent on stdin instead."
        ) from exc
    try:
        stdout, stderr = proc.communicate(input=stdin_input, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_tree(proc)
        proc.communicate()
        raise RunnerError(f"CLI runner timed out after {timeout}s: {label}") from exc
    except BaseException:
        _kill_tree(proc)
        raise
    return proc.returncode, stdout or "", stderr or ""


class CLIAgentRunner(BaseRunner):
    """Runs a local CLI agent template inside an isolated temporary directory."""

    name = "cli"

    def __init__(self, command_template: str | None = None) -> None:
        self.command_template = command_template

    def _resolve_template(self, config: RunnerConfig) -> str:
        raw = (
            config.extra.get("command_template")
            or self.command_template
            or os.environ.get("SKILL_HARNESS_CLI_CMD")
            or config.model
            or "claude"
        )
        key = str(raw).strip()
        if key in CLI_PRESETS:
            return CLI_PRESETS[key]
        return key

    def cache_identity(self, config: RunnerConfig) -> dict[str, Any]:
        return {"model": config.model, "command": self._resolve_template(config)}

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        template = self._resolve_template(config)
        combined_prompt = f"{system_prompt}\n\n---\n\n{user_prompt}"

        try:
            tokens = shlex.split(template)
        except ValueError as exc:
            raise RunnerConfigError(f"Invalid CLI command template '{template}': {exc}") from exc

        if not tokens:
            raise RunnerConfigError("CLI command template cannot be empty")
        uses_model = "{model}" in template
        if uses_model and not config.model:
            raise RunnerConfigError(f"CLI command template '{template}' needs a model (--model)")

        values = {
            "{prompt}": combined_prompt,
            "{system_prompt}": system_prompt,
            "{user_prompt}": user_prompt,
            "{model}": config.model or "",
        }
        # One pass, so a placeholder that appears inside a prompt is left alone.
        cmd = [_PLACEHOLDER_RE.sub(lambda m: values[m.group(0)], tok) for tok in tokens]
        has_prompt_placeholder = any(
            m != "{model}" for tok in tokens for m in _PLACEHOLDER_RE.findall(tok)
        )
        stdin_input = None if has_prompt_placeholder else combined_prompt

        executable = shutil.which(cmd[0])
        if executable is None:
            raise RunnerConfigError(f"CLI executable not found: {cmd[0]}")

        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(
            prefix="skill-harness-cli-", ignore_cleanup_errors=True
        ) as tmpdir:
            returncode, stdout, stderr = _run_process(
                [executable, *cmd[1:]], stdin_input, tmpdir, config.timeout_seconds, cmd[0]
            )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        if returncode != 0:
            stderr_preview = (stderr.strip() or stdout.strip())[:500]
            raise RunnerError(
                f"CLI runner '{cmd[0]}' exited with status {returncode}: {stderr_preview}"
            )

        return RunnerOutput(
            text=stdout,
            skill_triggered=None,
            latency_ms=latency_ms,
            model=config.model if uses_model else cmd[0],
            raw_metadata={"stderr": stderr},
        )
