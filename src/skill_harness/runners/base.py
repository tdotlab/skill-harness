"""Base runner interface and prompt-building helpers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx

from skill_harness.models import GoldenPrompt, RunnerConfig, RunnerOutput, SkillPackage

NEUTRAL_SYSTEM_PROMPT = (
    "You are a helpful AI assistant. Respond directly and concisely to the user request."
)


class RunnerError(RuntimeError):
    """Error raised when a runner fails during execution."""


class RunnerConfigError(RunnerError):
    """Error raised when runner configuration or credentials are invalid/missing."""


class RunnerRequestError(RunnerError):
    """The provider rejected the request itself, so repeating it cannot help."""


def build_system_prompt(skill: SkillPackage | None, include_refs: bool = False) -> str:
    """Build the system prompt with or without a SKILL.md package."""
    if skill is None:
        return NEUTRAL_SYSTEM_PROMPT

    parts = [
        "You are an AI coding assistant operating with the following active Agent Skill.",
        "Follow every applicable rule, required section, command, and guardrail in this skill.",
        "",
        f"=== SKILL: {skill.frontmatter.name} ===",
        skill.raw_content.strip(),
        "=== END SKILL ===",
    ]
    if include_refs and skill.referenced_files:
        parts.append("")
        parts.append("=== REFERENCED FILES ===")
        for rel_path, content in sorted(skill.referenced_files.items()):
            parts.append(f"--- {rel_path} ---")
            parts.append(content.strip())
        parts.append("=== END REFERENCED FILES ===")
    return "\n".join(parts)


def build_user_prompt(prompt: GoldenPrompt, skill_dir: Path | str) -> str:
    """Build the user prompt, injecting any context_files relative to skill_dir."""
    if not prompt.context_files:
        return prompt.input

    root = Path(skill_dir).resolve()
    sections: list[str] = ["### Context Files"]
    for rel in prompt.context_files:
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise RunnerConfigError(f"context_file escapes skill_dir: {rel}") from exc
        if not target.is_file():
            raise RunnerConfigError(f"context_file not found: {rel}")
        sections.append(f"--- {rel} ---\n{target.read_text(encoding='utf-8', errors='replace').strip()}")
    sections.append("### Task")
    sections.append(prompt.input)
    return "\n\n".join(sections)


class BaseRunner(ABC):
    """Abstract interface for all model and CLI agent runners."""

    name: str = "base"

    def cache_identity(self, config: RunnerConfig) -> dict[str, Any]:
        """Everything about this runner, beyond its name, that can change an answer."""
        return {"model": config.model}

    @abstractmethod
    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        """Execute a single prompt against the underlying model or agent."""


def request_json(
    label: str,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    unsupported: set[str] | None = None,
) -> dict[str, Any]:
    """POST a model request and return the JSON object it answers with.

    Newer models refuse sampling settings such as ``temperature``, and some want
    ``max_completion_tokens`` in place of ``max_tokens``. A refusal that names one of
    them is answered by sending the request again without it; ``unsupported`` remembers
    that for the runner's later calls.
    """
    unsupported = unsupported if unsupported is not None else set()

    def _adapted() -> dict[str, Any]:
        body = dict(payload)
        if "temperature" in unsupported:
            body.pop("temperature", None)
        if "max_tokens" in unsupported and "max_tokens" in body:
            body["max_completion_tokens"] = body.pop("max_tokens")
        return body

    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, json=_adapted(), headers=headers)
            for _ in range(2):
                if resp.status_code != 400:
                    break
                body = _adapted()
                if "temperature" in body and "temperature" in resp.text:
                    unsupported.add("temperature")
                elif "max_tokens" in body and "max_completion_tokens" in resp.text:
                    unsupported.add("max_tokens")
                else:
                    break
                resp = client.post(url, json=_adapted(), headers=headers)
    except httpx.HTTPError as exc:
        raise RunnerError(f"{label} API request failed: {exc or type(exc).__name__}") from exc

    if resp.is_error:
        message = f"{label} API request failed: HTTP {resp.status_code}: {resp.text.strip()[:500]}"
        # Bad key, unknown model, malformed request: the same call will fail the same way.
        if resp.status_code < 500 and resp.status_code not in (408, 409, 425, 429):
            raise RunnerRequestError(message)
        raise RunnerError(message)
    try:
        data = resp.json()
    except ValueError as exc:
        raise RunnerError(f"{label} API did not answer with JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RunnerError(f"{label} API answered with {type(data).__name__} instead of an object")
    return data


def create_runner(name: str, **kwargs: Any) -> BaseRunner:
    """Instantiate a runner by name."""
    normalized = name.strip().lower()
    if normalized == "mock":
        from skill_harness.runners.mock_runner import MockRunner

        return MockRunner(**kwargs)
    if normalized in ("openai", "openai-compat", "openai_compat"):
        from skill_harness.runners.openai_compat import OpenAICompatRunner

        return OpenAICompatRunner(**kwargs)
    if normalized == "anthropic":
        from skill_harness.runners.anthropic_runner import AnthropicRunner

        return AnthropicRunner(**kwargs)
    if normalized == "gemini":
        from skill_harness.runners.gemini_runner import GeminiRunner

        return GeminiRunner(**kwargs)
    if normalized == "cli":
        from skill_harness.runners.cli_agent_runner import CLIAgentRunner

        return CLIAgentRunner(**kwargs)
    raise RunnerConfigError(
        f"Unknown runner '{name}'. Supported runners: mock, openai, anthropic, gemini, cli."
    )
