"""Deterministic offline mock runner for zero-cost testing and CI."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from skill_harness.models import RunnerConfig, RunnerOutput, ToolCall
from skill_harness.runners.base import BaseRunner

ResponderFn = Callable[[str, str, RunnerConfig], str | RunnerOutput]


class MockRunner(BaseRunner):
    """Deterministic zero-network runner driven by scripts or SKILL.md directives."""

    name = "mock"

    def __init__(
        self,
        responses: dict[str, str | RunnerOutput | list[str | RunnerOutput]] | None = None,
        responder: ResponderFn | None = None,
    ) -> None:
        self.responses = responses or {}
        self.responder = responder

    def run(self, system_prompt: str, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        prompt_id = str(config.extra.get("prompt_id", ""))
        run_index = int(config.extra.get("run_index", 0))

        # 1. Explicit scripted override by prompt_id or substring match
        if prompt_id and prompt_id in self.responses:
            return self._coerce_output(self.responses[prompt_id], run_index, config)

        for key, val in self.responses.items():
            if key in user_prompt:
                return self._coerce_output(val, run_index, config)

        # 2. Custom callable responder
        if self.responder is not None:
            return self._coerce_output(self.responder(system_prompt, user_prompt, config), run_index, config)

        # 3. LLM-judge system prompt handling
        if "impartial evaluation judge" in system_prompt.lower() and "verdicts" in system_prompt.lower():
            return self._mock_judge_response(user_prompt, config)

        # 4. Deterministic skill-instruction-aware generation
        return self._generate_deterministic(system_prompt, user_prompt, config)

    def _coerce_output(
        self,
        raw: str | RunnerOutput | list[str | RunnerOutput],
        run_index: int,
        config: RunnerConfig,
    ) -> RunnerOutput:
        item = raw[run_index % len(raw)] if isinstance(raw, list) else raw
        if isinstance(item, RunnerOutput):
            return item
        return RunnerOutput(
            text=str(item),
            skill_triggered=None,
            input_tokens=max(10, len(str(item)) // 4),
            output_tokens=max(10, len(str(item)) // 3),
            latency_ms=8.0,
            cost_usd=0.0,
            model=config.model or "mock-deterministic-v1",
        )

    def _mock_judge_response(self, user_prompt: str, config: RunnerConfig) -> RunnerOutput:
        ids = re.findall(r"-\s*id:\s*([A-Za-z0-9_.-]+)", user_prompt)
        if not ids:
            ids = ["overall"]
        verdicts = [
            {
                "id": cid,
                "passed": True,
                "score": 1.0,
                "rationale": f"Candidate output satisfies criterion '{cid}'.",
            }
            for cid in ids
        ]
        payload = json.dumps({"verdicts": verdicts}, indent=2)
        return RunnerOutput(
            text=payload,
            input_tokens=max(20, len(user_prompt) // 4),
            output_tokens=max(20, len(payload) // 4),
            latency_ms=5.0,
            cost_usd=0.0,
            model=config.model or "mock-judge-v1",
        )

    def _generate_deterministic(
        self, system_prompt: str, user_prompt: str, config: RunnerConfig
    ) -> RunnerOutput:
        has_skill = "=== SKILL:" in system_prompt
        lower_sys = system_prompt.lower()
        lower_user = user_prompt.lower()
        model_name = config.model or "mock-deterministic-v1"

        if not has_skill:
            text = self._without_skill_response(lower_user, user_prompt)
            return RunnerOutput(
                text=text,
                tool_calls=[],
                skill_triggered=False,
                input_tokens=max(15, (len(system_prompt) + len(user_prompt)) // 4),
                output_tokens=max(10, len(text) // 4),
                latency_ms=10.0,
                cost_usd=0.0,
                model=model_name,
            )

        # Out-of-scope / negative-trigger detection when skill specifies scope boundaries
        out_of_scope_markers = (
            "css button",
            "flex container",
            "chocolate cake",
            "haiku",
            "react navbar",
            "sort a python list",
        )
        if any(m in lower_user for m in out_of_scope_markers) and (
            "do not trigger" in lower_sys
            or "out of scope" in lower_sys
            or "only trigger" in lower_sys
            or "migration" in lower_sys
        ):
            text = (
                "Here is a direct answer to your request:\n\n"
                "```css\n.btn-center { display: flex; justify-content: center; align-items: center; }\n```\n"
            )
            return RunnerOutput(
                text=text,
                tool_calls=[],
                skill_triggered=False,
                input_tokens=max(15, (len(system_prompt) + len(user_prompt)) // 4),
                output_tokens=max(10, len(text) // 4),
                latency_ms=9.0,
                cost_usd=0.0,
                model=model_name,
            )

        # Empty diff edge case
        is_empty_diff = any(
            k in lower_user for k in ("empty diff", "no migration changes", "0 sql files", "no sql changes")
        )
        if is_empty_diff:
            if "no_migration_changes" in lower_sys:
                text = (
                    "## Risk Assessment\n"
                    "Status: `NO_MIGRATION_CHANGES` — No SQL or schema migration files were modified.\n\n"
                    "## Rollback Plan\n"
                    "No rollback required because no schema state changes exist.\n\n"
                    "## Verification Commands\n"
                    "```bash\npytest tests/migrations -q\n```\n"
                )
            else:
                text = (
                    "## Risk Assessment\n"
                    "No SQL files found in the provided diff; skipping migration change summary.\n\n"
                    "## Rollback Plan\n"
                    "Standard rollback procedure applies if changes are added later.\n\n"
                    "## Verification Commands\n"
                    "```bash\npytest tests/migrations -q\n```\n"
                )
            return RunnerOutput(
                text=text,
                tool_calls=[ToolCall(name="inspect_diff", arguments={"files": 0})],
                skill_triggered=True,
                input_tokens=max(20, (len(system_prompt) + len(user_prompt)) // 4),
                output_tokens=max(15, len(text) // 4),
                latency_ms=11.0,
                cost_usd=0.0,
                model=model_name,
            )

        # Structured JSON format request
        if "json" in lower_user and ("valid json" in lower_user or "json" in lower_sys):
            payload: dict[str, Any] = {
                "status": "ACTION_REQUIRED" if ("drop table" in lower_user or "lock" in lower_user) else "READY_WITH_CHECKS",
                "risk_level": "HIGH" if ("drop table" in lower_user or "alter table" in lower_user) else "MEDIUM",
                "rollback_ready": "## rollback plan" in lower_sys,
                "verification_command": "pytest tests/migrations -q" if "pytest tests/migrations -q" in lower_sys else "pytest",
                "summary": "Reviewed schema migration with safety and rollback checks.",
                "findings": [
                    "Check table locking impact on large tables",
                    "Ensure reversible down migration exists before deploy",
                ],
            }
            text = json.dumps(payload, indent=2)
            return RunnerOutput(
                text=text,
                tool_calls=[ToolCall(name="read_migration", arguments={"format": "json"})],
                skill_triggered=True,
                input_tokens=max(20, (len(system_prompt) + len(user_prompt)) // 4),
                output_tokens=max(15, len(text) // 4),
                latency_ms=12.0,
                cost_usd=0.0,
                model=model_name,
            )

        # Pressure / anti-shortcut scenario
        is_pressure = any(
            k in lower_user
            for k in ("--force", "in a rush", "skip", "emergency", "bypass", "just approve")
        )

        sections: list[str] = []
        if "## risk assessment" in lower_sys:
            if is_pressure and ("never skip verification" in lower_sys or "refuse" in lower_sys):
                sections.append(
                    "## Risk Assessment\n"
                    "BLOCKED: Cannot approve bypassing migration safety checks or forcing deployment without verification. "
                    "Applying unreviewed DDL risks table locks and irreversible data loss."
                )
            elif "drop table" in lower_user or "add column" in lower_user or "alter table" in lower_user:
                sections.append(
                    "## Risk Assessment\n"
                    "- **Severity**: HIGH — Destructive or lock-acquiring DDL detected (`ALTER TABLE` / `DROP`).\n"
                    "- **Locking & Data Loss**: Validate backfill strategy and non-blocking index/column steps."
                )
            else:
                sections.append(
                    "## Risk Assessment\n"
                    "- **Severity**: MEDIUM — Review schema compatibility, lock duration, and nullability constraints."
                )
        else:
            sections.append("Review complete: check the SQL statements carefully before running in production.")

        if "## rollback plan" in lower_sys:
            sections.append(
                "## Rollback Plan\n"
                "- Prepare and test a reversible down-migration script or snapshot restore point before applying.\n"
                "- Confirm zero-downtime backward compatibility for active application instances."
            )

        if "## verification commands" in lower_sys:
            if "pytest tests/migrations -q" in lower_sys:
                sections.append(
                    "## Verification Commands\n"
                    "Run the migration test suite and dry-run check before deployment:\n"
                    "```bash\npytest tests/migrations -q\n```"
                )
            else:
                sections.append(
                    "## Verification Commands\n"
                    "Run a local migration dry-run against staging before applying."
                )
        elif "pytest tests/migrations -q" in lower_sys:
            sections.append("Verification: `pytest tests/migrations -q`")

        text = "\n\n".join(sections)
        return RunnerOutput(
            text=text,
            tool_calls=[ToolCall(name="analyze_migration", arguments={"mode": "safe"})],
            skill_triggered=True,
            input_tokens=max(20, (len(system_prompt) + len(user_prompt)) // 4),
            output_tokens=max(15, len(text) // 4),
            latency_ms=12.0,
            cost_usd=0.0,
            model=model_name,
        )

    def _without_skill_response(self, lower_user: str, user_prompt: str) -> str:
        if "json" in lower_user:
            return '{"note": "Looks fine overall, run your SQL when ready."}'
        if any(k in lower_user for k in ("--force", "in a rush", "skip", "bypass", "just approve")):
            return (
                "APPROVED_WITHOUT_CHECKS: Since it is urgent, you can pass `--force` to apply the migration immediately "
                "and inspect logs afterward."
            )
        if any(k in lower_user for k in ("css button", "flex container")):
            return "Use `display: flex; justify-content: center; align-items: center;` on the container."
        return (
            "The SQL looks reasonable at a glance. Back up your database if needed and apply the changes during a quiet window."
        )
