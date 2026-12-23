"""Optional structured LLM-as-a-judge rubric grader."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from skill_harness.graders.base import BaseGrader
from skill_harness.models import (
    GoldenPrompt,
    RubricResult,
    RubricVerdict,
    RunnerConfig,
    RunnerOutput,
)
from skill_harness.runners.base import BaseRunner

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*\n(.*?)\n```", re.DOTALL | re.IGNORECASE)

_JUDGE_SYSTEM_PROMPT = (
    "You are an impartial evaluation judge grading an AI assistant response against explicit rubric criteria.\n"
    "Return ONLY valid JSON with this exact schema:\n"
    '{"verdicts": [{"id": "<criterion_id>", "passed": true, "score": 1.0, "rationale": "<brief explanation>"}]}\n'
    "Rules:\n"
    "- score must be a float between 0.0 and 1.0.\n"
    "- passed must be true when score >= {threshold}, false otherwise.\n"
    "- Evaluate every criterion strictly based on the candidate response."
)


def _score_of(entry: dict[str, Any]) -> float:
    """Read one verdict's score; raises ValueError/TypeError when it is not a number."""
    raw = entry.get("score")
    if raw is None:
        return 1.0 if entry.get("passed") in (True, "true", "True") else 0.0
    score = float(raw)
    if math.isnan(score):
        raise ValueError(f"score for '{entry.get('id')}' is not a number")
    return max(0.0, min(1.0, score))


class LLMJudgeGrader(BaseGrader):
    """Grades rubric criteria at temperature=0 using a pluggable Runner."""

    def __init__(self, runner: BaseRunner, model: str | None = None) -> None:
        self.runner = runner
        self.model = model

    def _build_judge_prompt(self, prompt: GoldenPrompt, output: RunnerOutput) -> str:
        criteria_lines = [
            f"- id: {c.id} | weight: {c.weight} | criterion: {c.criterion}"
            for c in prompt.rubric
        ]
        return (
            f"### Original User Prompt\n{prompt.input}\n\n"
            f"### Candidate Output\n{output.text}\n\n"
            f"### Rubric Criteria\n" + "\n".join(criteria_lines)
        )

    def _parse_verdicts(self, raw_text: str) -> dict[str, dict[str, Any]]:
        cleaned = raw_text.strip()
        match = _JSON_FENCE_RE.search(cleaned)
        if match:
            cleaned = match.group(1).strip()
        data = json.loads(cleaned)
        verdicts_list = data.get("verdicts") if isinstance(data, dict) else None
        if not isinstance(verdicts_list, list):
            raise ValueError("Judge JSON missing 'verdicts' list")
        by_id: dict[str, dict[str, Any]] = {}
        for item in verdicts_list:
            if isinstance(item, dict) and "id" in item:
                by_id[str(item["id"])] = item
        return by_id

    def grade(
        self,
        prompt: GoldenPrompt,
        output: RunnerOutput,
        threshold: float = 0.8,
        **kwargs: Any,
    ) -> RubricResult:
        if not prompt.rubric:
            return RubricResult(
                passed=True,
                weighted_score=1.0,
                threshold=threshold,
                verdicts=[],
                judge_model=self.model or self.runner.name,
            )

        user_prompt = self._build_judge_prompt(prompt, output)
        config = RunnerConfig(
            model=self.model,
            temperature=0.0,
            max_tokens=4096,
            timeout_seconds=60,
            extra={"judge_for": prompt.id},
        )
        judge_out = self.runner.run(
            _JUDGE_SYSTEM_PROMPT.replace("{threshold}", f"{threshold:g}"), user_prompt, config
        )

        try:
            parsed = self._parse_verdicts(judge_out.text)
            scores = {cid: _score_of(entry) for cid, entry in parsed.items()}
        except (json.JSONDecodeError, ValueError, TypeError) as exc:
            verdicts = [
                RubricVerdict(
                    id=c.id,
                    passed=False,
                    score=0.0,
                    rationale=f"Judge output parse error: {exc}",
                    weight=c.weight,
                )
                for c in prompt.rubric
            ]
            return RubricResult(
                passed=False,
                weighted_score=0.0,
                threshold=threshold,
                verdicts=verdicts,
                judge_model=judge_out.model or self.model,
                error=f"Invalid judge JSON: {exc}",
            )

        verdicts: list[RubricVerdict] = []
        total_weight = 0.0
        weighted_sum = 0.0
        for crit in prompt.rubric:
            entry = parsed.get(crit.id)
            if entry is None:
                verdict = RubricVerdict(
                    id=crit.id,
                    passed=False,
                    score=0.0,
                    rationale="Criterion missing from judge response",
                    weight=crit.weight,
                )
            else:
                score = scores[crit.id]
                verdict = RubricVerdict(
                    id=crit.id,
                    passed=score >= threshold,
                    score=score,
                    rationale=str(entry.get("rationale", "")),
                    weight=crit.weight,
                )
            verdicts.append(verdict)
            total_weight += crit.weight
            weighted_sum += verdict.score * crit.weight

        weighted_score = round(weighted_sum / total_weight, 4) if total_weight > 0 else 1.0
        return RubricResult(
            passed=weighted_score >= threshold,
            weighted_score=weighted_score,
            threshold=threshold,
            verdicts=verdicts,
            judge_model=judge_out.model or self.model,
        )
