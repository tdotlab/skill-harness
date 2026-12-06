"""Subprocess adapter for local CLI agent harnesses (claude, codex, gemini, custom)."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import time

from skill_harness.models import RunnerConfig, RunnerOutput
from skill_harness.runners.base import BaseRunner, RunnerConfigError, RunnerError

CLI_PRESETS: dict[str, str] = {
    "claude": "claude -p {prompt}",
    "codex": "codex exec {prompt}",
    "gemini": "gemini -p {prompt}",
}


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

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        template = self._resolve_template(config)
        combined_prompt = f"{system_prompt}\n\n---\n\n{user_prompt}"

        try:
            tokens = shlex.split(template)
        except ValueError as exc:
            raise RunnerConfigError(f"Invalid CLI command template '{template}': {exc}") from exc

        if not tokens:
            raise RunnerConfigError("CLI command template cannot be empty")

        has_prompt_placeholder = any("{prompt}" in tok or "{system_prompt}" in tok or "{user_prompt}" in tok for tok in tokens)
        cmd: list[str] = []
        for tok in tokens:
            if "{prompt}" in tok:
                cmd.append(tok.replace("{prompt}", combined_prompt))
            elif "{system_prompt}" in tok:
                cmd.append(tok.replace("{system_prompt}", system_prompt))
            elif "{user_prompt}" in tok:
                cmd.append(tok.replace("{user_prompt}", user_prompt))
            elif "{model}" in tok and config.model:
                cmd.append(tok.replace("{model}", config.model))
            else:
                cmd.append(tok)

        stdin_input = None if has_prompt_placeholder else combined_prompt

        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="skill-harness-cli-") as tmpdir:
            try:
                proc = subprocess.run(
                    cmd,
                    input=stdin_input,
                    cwd=tmpdir,
                    shell=False,
                    capture_output=True,
                    text=True,
                    timeout=config.timeout_seconds,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise RunnerConfigError(f"CLI executable not found: {cmd[0]}") from exc
            except subprocess.TimeoutExpired as exc:
                raise RunnerError(
                    f"CLI runner timed out after {config.timeout_seconds}s: {cmd[0]}"
                ) from exc
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        if proc.returncode != 0:
            stderr_preview = (proc.stderr or "").strip()[:500]
            raise RunnerError(
                f"CLI runner '{cmd[0]}' exited with status {proc.returncode}: {stderr_preview}"
            )

        return RunnerOutput(
            text=proc.stdout,
            skill_triggered=None,
            latency_ms=latency_ms,
            model=config.model or cmd[0],
            raw_metadata={"stderr": proc.stderr},
        )
