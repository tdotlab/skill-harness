"""Anthropic Messages API runner."""

from __future__ import annotations

import os
import time
from typing import Any

from skill_harness.models import RunnerConfig, RunnerOutput, ToolCall
from skill_harness.runners.base import BaseRunner, RunnerConfigError, request_json

MIN_MAX_TOKENS = 16_000


class AnthropicRunner(BaseRunner):
    """Runner for Anthropic Messages API."""

    name = "anthropic"

    def __init__(
        self,
        base_url: str | None = None,
        api_key_env: str = "ANTHROPIC_API_KEY",
        default_model: str = "claude-sonnet-5-6",
    ) -> None:
        self.base_url = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
        self.api_key_env = api_key_env
        self.default_model = default_model
        self._unsupported: set[str] = set()

    def cache_identity(self, config: RunnerConfig) -> dict[str, Any]:
        return {"model": config.model or self.default_model, "base_url": self.base_url}

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise RunnerConfigError(
                f"Missing required environment variable '{self.api_key_env}' for Anthropic runner."
            )

        model = config.model or self.default_model
        url = f"{self.base_url}/v1/messages"
        payload = {
            "model": model,
            "system": system_prompt,
            # Current models think before they answer, and that counts against max_tokens.
            "max_tokens": max(config.max_tokens, MIN_MAX_TOKENS),
            "temperature": config.temperature,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        t0 = time.perf_counter()
        data = request_json(
            "Anthropic", url, payload, headers, config.timeout_seconds, self._unsupported
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in data.get("content") or []:
            btype = block.get("type")
            if btype == "text":
                text_parts.append(block.get("text", ""))
            elif btype == "tool_use":
                tool_calls.append(
                    ToolCall(name=block.get("name", "unknown"), arguments=block.get("input") or {})
                )

        usage = data.get("usage") or {}
        return RunnerOutput(
            text="\n".join(text_parts),
            tool_calls=tool_calls,
            skill_triggered=None,
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            latency_ms=latency_ms,
            model=data.get("model") or model,
            raw_metadata={"stop_reason": data.get("stop_reason")},
        )
