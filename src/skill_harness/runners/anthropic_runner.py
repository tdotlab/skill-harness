"""Anthropic Messages API runner."""

from __future__ import annotations

import os
import time

import httpx

from skill_harness.models import RunnerConfig, RunnerOutput, ToolCall
from skill_harness.runners.base import BaseRunner, RunnerConfigError, RunnerError


class AnthropicRunner(BaseRunner):
    """Runner for Anthropic Messages API."""

    name = "anthropic"

    def __init__(
        self,
        base_url: str | None = None,
        api_key_env: str = "ANTHROPIC_API_KEY",
        default_model: str = "claude-sonnet-4-20250514",
    ) -> None:
        self.base_url = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
        self.api_key_env = api_key_env
        self.default_model = default_model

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
            "max_tokens": config.max_tokens,
            "temperature": config.temperature,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=config.timeout_seconds) as client:
                resp = client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise RunnerError(f"Anthropic API request failed: {exc}") from exc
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
            input_tokens=int(usage.get("input_tokens", 0)),
            output_tokens=int(usage.get("output_tokens", 0)),
            latency_ms=latency_ms,
            model=data.get("model") or model,
        )
