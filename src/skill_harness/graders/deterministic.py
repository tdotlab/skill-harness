"""Deterministic assertion grader for skill-harness."""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from skill_harness.graders.base import BaseGrader
from skill_harness.models import (
    AssertionResult,
    AssertionSpec,
    AssertionType,
    GoldenPrompt,
    RunnerOutput,
)

_FENCE_RE = re.compile(r"```(?:json|ya?ml)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)


def _extract_structured_block(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return stripped
    match = _FENCE_RE.search(text)
    if match:
        return match.group(1).strip()
    return stripped


def _parse_json_candidate(text: str) -> Any:
    candidate = _extract_structured_block(text)
    return json.loads(candidate)


def _has_nested_key(obj: Any, dotted_key: str) -> bool:
    cur = obj
    for part in dotted_key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False
    return True


def _string_list(spec: AssertionSpec, single_attr: str | None = None) -> list[str]:
    items = list(spec.values)
    if single_attr:
        attr_val = getattr(spec, single_attr, None)
        if attr_val:
            items.append(str(attr_val))
    if spec.value is not None:
        items.append(str(spec.value))
    return items


def evaluate_assertion(idx: int, spec: AssertionSpec, output: RunnerOutput) -> AssertionResult:
    """Evaluate a single deterministic AssertionSpec against a RunnerOutput."""
    text = output.text or ""
    haystack = text.lower() if spec.case_insensitive else text
    atype = spec.type

    if atype == AssertionType.contains_all:
        targets = spec.values or ([str(spec.value)] if spec.value is not None else [])
        missing = [t for t in targets if (t.lower() if spec.case_insensitive else t) not in haystack]
        passed = bool(targets) and not missing
        msg = "All required substrings present" if passed else f"Missing substrings: {missing}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.contains_any:
        targets = spec.values or ([str(spec.value)] if spec.value is not None else [])
        found = [t for t in targets if (t.lower() if spec.case_insensitive else t) in haystack]
        passed = bool(found)
        msg = f"Matched substring(s): {found}" if passed else f"None of {targets} found"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.not_contains:
        targets = spec.values or ([str(spec.value)] if spec.value is not None else [])
        present = [t for t in targets if (t.lower() if spec.case_insensitive else t) in haystack]
        passed = not present
        msg = "No forbidden substrings present" if passed else f"Found forbidden substrings: {present}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.regex_match:
        pattern = spec.pattern if spec.pattern is not None else (str(spec.value) if spec.value is not None else "")
        flags = re.MULTILINE | (re.IGNORECASE if spec.case_insensitive else 0)
        matched = bool(pattern and re.search(pattern, text, flags=flags))
        msg = f"Matched regex /{pattern}/" if matched else f"Regex /{pattern}/ did not match"
        return AssertionResult(index=idx, type=atype.value, passed=matched, message=msg)

    if atype == AssertionType.regex_not_match:
        pattern = spec.pattern if spec.pattern is not None else (str(spec.value) if spec.value is not None else "")
        flags = re.MULTILINE | (re.IGNORECASE if spec.case_insensitive else 0)
        matched = bool(pattern and re.search(pattern, text, flags=flags))
        passed = not matched
        msg = f"Regex /{pattern}/ did not match" if passed else f"Forbidden regex /{pattern}/ matched"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.valid_json:
        try:
            _parse_json_candidate(text)
            return AssertionResult(index=idx, type=atype.value, passed=True, message="Valid JSON output")
        except (json.JSONDecodeError, TypeError) as exc:
            return AssertionResult(index=idx, type=atype.value, passed=False, message=f"Invalid JSON: {exc}")

    if atype == AssertionType.valid_yaml:
        candidate = _extract_structured_block(text)
        try:
            parsed = yaml.safe_load(candidate)
        except (yaml.YAMLError, ValueError) as exc:
            return AssertionResult(index=idx, type=atype.value, passed=False, message=f"Invalid YAML: {exc}")
        if not isinstance(parsed, (dict, list)):
            return AssertionResult(
                index=idx,
                type=atype.value,
                passed=False,
                message="YAML parsed to scalar/null instead of mapping or sequence",
            )
        return AssertionResult(index=idx, type=atype.value, passed=True, message="Valid YAML output")

    if atype == AssertionType.json_keys_present:
        keys = spec.keys or spec.values
        try:
            parsed = _parse_json_candidate(text)
        except (json.JSONDecodeError, TypeError) as exc:
            return AssertionResult(
                index=idx, type=atype.value, passed=False, message=f"Cannot inspect keys, invalid JSON: {exc}"
            )
        if not isinstance(parsed, dict):
            return AssertionResult(
                index=idx, type=atype.value, passed=False, message="JSON root is not an object"
            )
        missing = [k for k in keys if not _has_nested_key(parsed, k)]
        passed = bool(keys) and not missing
        msg = "All required JSON keys present" if passed else f"Missing JSON keys: {missing}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.min_words:
        limit = int(spec.value or 0)
        count = len(text.split())
        passed = count >= limit
        msg = f"Word count {count} >= {limit}" if passed else f"Word count {count} < {limit}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.max_words:
        limit = int(spec.value or 0)
        count = len(text.split())
        passed = count <= limit
        msg = f"Word count {count} <= {limit}" if passed else f"Word count {count} > {limit}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.max_lines:
        limit = int(spec.value or 0)
        count = len(text.splitlines())
        passed = count <= limit
        msg = f"Line count {count} <= {limit}" if passed else f"Line count {count} > {limit}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.tool_called:
        required_tools = _string_list(spec, "tool")
        called_names = {tc.name for tc in output.tool_calls}
        missing = [t for t in required_tools if t not in called_names]
        passed = bool(required_tools) and not missing
        msg = f"Required tool(s) called: {required_tools}" if passed else f"Tool(s) not called: {missing}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.tool_not_called:
        forbidden_tools = _string_list(spec, "tool")
        called_names = {tc.name for tc in output.tool_calls}
        found = [t for t in forbidden_tools if t in called_names]
        passed = not found
        msg = "No forbidden tools called" if passed else f"Forbidden tool(s) called: {found}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.command_present:
        commands = _string_list(spec, "command")
        missing = [c for c in commands if (c.lower() if spec.case_insensitive else c) not in haystack]
        passed = bool(commands) and not missing
        msg = f"Required command(s) present: {commands}" if passed else f"Missing command(s): {missing}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    if atype == AssertionType.section_headers:
        headers = spec.headers or spec.values
        flags = re.MULTILINE | (re.IGNORECASE if spec.case_insensitive else 0)
        missing = [
            h for h in headers if not re.search(rf"^#{{1,6}}\s+{re.escape(h)}(?!\w)", text, flags=flags)
        ]
        passed = bool(headers) and not missing
        msg = f"All required section headers present: {headers}" if passed else f"Missing headers: {missing}"
        return AssertionResult(index=idx, type=atype.value, passed=passed, message=msg)

    return AssertionResult(index=idx, type=str(atype), passed=False, message=f"Unsupported assertion: {atype}")


def grade_deterministic(
    output: RunnerOutput, prompt: GoldenPrompt
) -> tuple[bool, list[AssertionResult], bool | None]:
    """Run all deterministic assertions and optional trigger check for a prompt."""
    results: list[AssertionResult] = []
    for idx, spec in enumerate(prompt.assertions):
        results.append(evaluate_assertion(idx, spec, output))

    trigger_passed: bool | None = None
    if prompt.expect_skill_triggered is not None:
        if output.skill_triggered is None and prompt.assertions:
            # The API and CLI runners put the skill in the system prompt and cannot see
            # whether it "triggered". That is no evidence either way, so the prompt is
            # judged on its assertions, and the run reports how many checks were skipped.
            return all(r.passed for r in results), results, None
        if output.skill_triggered is None:
            trigger_passed = False
            msg = (
                f"Expected skill_triggered={prompt.expect_skill_triggered}, "
                "but this runner cannot report it, and the prompt has no other assertion to grade"
            )
        else:
            trigger_passed = output.skill_triggered == prompt.expect_skill_triggered
            msg = (
                f"Trigger state matched ({output.skill_triggered})"
                if trigger_passed
                else f"Expected skill_triggered={prompt.expect_skill_triggered}, got {output.skill_triggered}"
            )
        results.append(
            AssertionResult(
                index=len(results),
                type="expect_skill_triggered",
                passed=trigger_passed,
                message=msg,
            )
        )

    all_passed = all(r.passed for r in results)
    return all_passed, results, trigger_passed


class DeterministicGrader(BaseGrader):
    """Deterministic grader wrapper implementing BaseGrader."""

    def grade(
        self, prompt: GoldenPrompt, output: RunnerOutput, **kwargs: Any
    ) -> tuple[bool, list[AssertionResult], bool | None]:
        return grade_deterministic(output, prompt)
