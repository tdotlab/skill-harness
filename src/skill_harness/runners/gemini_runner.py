"""Google Gemini generateContent API runner."""

from __future__ import annotations

import os
import time
from typing import Any

from skill_harness.models import RunnerConfig, RunnerOutput, ToolCall
from skill_harness.runners.base import BaseRunner, RunnerConfigError, RunnerError, request_json


class GeminiRunner(BaseRunner):
    """Runner for Google Gemini API via httpx."""

    name = "gemini"

    def __init__(
        self,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        api_key_env: str = "GEMINI_API_KEY",
        default_model: str = "gemini-2.5-flash",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key_env = api_key_env
        self.default_model = default_model
        self._unsupported: set[str] = set()

    def cache_identity(self, config: RunnerConfig) -> dict[str, Any]:
        return {"model": config.model or self.default_model, "base_url": self.base_url}

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise RunnerConfigError(
                f"Missing required environment variable '{self.api_key_env}' for Gemini runner."
            )

        model = config.model or self.default_model
        url = f"{self.base_url}/models/{model}:generateContent"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": config.temperature,
                "maxOutputTokens": config.max_tokens,
            },
        }
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }

        t0 = time.perf_counter()
        data = request_json(
            "Gemini", url, payload, headers, config.timeout_seconds, self._unsupported
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        candidates = data.get("candidates") or []
        if not candidates:
            raise RunnerError("Gemini API returned empty candidates")

        parts = (candidates[0].get("content") or {}).get("parts") or []
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for part in parts:
            if "text" in part:
                text_parts.append(part["text"])
            elif "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append(
                    ToolCall(name=fc.get("name", "unknown"), arguments=fc.get("args") or {})
                )

        usage = data.get("usageMetadata") or {}
        return RunnerOutput(
            text="".join(text_parts),
            tool_calls=tool_calls,
            skill_triggered=None,
            input_tokens=int(usage.get("promptTokenCount") or 0),
            output_tokens=int(usage.get("candidatesTokenCount") or 0),
            latency_ms=latency_ms,
            model=model,
        )
