"""OpenAI and OpenAI-compatible Chat Completions API runner."""

from __future__ import annotations

import json
import os
import time

import httpx

from skill_harness.models import RunnerConfig, RunnerOutput, ToolCall
from skill_harness.runners.base import BaseRunner, RunnerConfigError, RunnerError


class OpenAICompatRunner(BaseRunner):
    """Runner for OpenAI / OpenAI-compatible Chat Completions endpoints."""

    name = "openai"

    def __init__(
        self,
        base_url: str | None = None,
        api_key_env: str = "OPENAI_API_KEY",
        default_model: str = "gpt-4o-mini",
    ) -> None:
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key_env = api_key_env
        self.default_model = default_model

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise RunnerConfigError(
                f"Missing required environment variable '{self.api_key_env}' for OpenAI runner."
            )

        model = config.model or self.default_model
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model,
            "temperature": config.temperature,
            "max_tokens": config.max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=config.timeout_seconds) as client:
                resp = client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise RunnerError(f"OpenAI API request failed: {exc}") from exc
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        choices = data.get("choices") or []
        if not choices:
            raise RunnerError("OpenAI API returned empty choices")
        message = choices[0].get("message") or {}
        text = message.get("content") or ""

        tool_calls: list[ToolCall] = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                parsed_args = {"raw": raw_args}
            tool_calls.append(ToolCall(name=fn.get("name", "unknown"), arguments=parsed_args))

        usage = data.get("usage") or {}
        return RunnerOutput(
            text=text,
            tool_calls=tool_calls,
            skill_triggered=None,
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            latency_ms=latency_ms,
            model=data.get("model") or model,
        )
