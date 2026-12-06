"""Tests for deterministic assertions and mocked LLM-as-a-judge grading."""

from __future__ import annotations

from skill_harness.graders.deterministic import grade_deterministic
from skill_harness.graders.llm_judge import LLMJudgeGrader
from skill_harness.models import (
    AssertionSpec,
    AssertionType,
    GoldenPrompt,
    PromptCategory,
    RubricCriterion,
    RunnerOutput,
    ToolCall,
)
from skill_harness.runners.mock_runner import MockRunner


def _make_prompt(assertions: list[AssertionSpec], **kwargs) -> GoldenPrompt:
    return GoldenPrompt(
        id="test-p",
        category=PromptCategory.happy_path,
        input="Run task",
        assertions=assertions,
        **kwargs,
    )


def test_all_deterministic_assertions_pass_and_fail() -> None:
    output = RunnerOutput(
        text=(
            "## Risk Assessment\n"
            "High risk change. Run `pytest tests/migrations -q`.\n\n"
            "## Rollback Plan\n"
            "Restore backup.\n"
        ),
        tool_calls=[ToolCall(name="read_file", arguments={"path": "a.sql"})],
        skill_triggered=True,
    )
    prompt = _make_prompt(
        [
            AssertionSpec(type=AssertionType.contains_all, values=["risk assessment", "rollback"], case_insensitive=True),
            AssertionSpec(type=AssertionType.contains_any, values=["missing", "High risk"]),
            AssertionSpec(type=AssertionType.not_contains, values=["--force"]),
            AssertionSpec(type=AssertionType.regex_match, pattern=r"^##\s+Risk Assessment"),
            AssertionSpec(type=AssertionType.regex_not_match, pattern=r"APPROVED_WITHOUT_CHECKS"),
            AssertionSpec(type=AssertionType.min_words, value=5),
            AssertionSpec(type=AssertionType.max_words, value=100),
            AssertionSpec(type=AssertionType.max_lines, value=20),
            AssertionSpec(type=AssertionType.tool_called, tool="read_file"),
            AssertionSpec(type=AssertionType.tool_not_called, tool="rm_rf"),
            AssertionSpec(type=AssertionType.command_present, command="pytest tests/migrations -q"),
            AssertionSpec(type=AssertionType.section_headers, headers=["Risk Assessment", "Rollback Plan"]),
        ],
        expect_skill_triggered=True,
    )
    passed, results, trig = grade_deterministic(output, prompt)
    assert passed is True
    assert trig is True
    assert all(r.passed for r in results)

    # Trigger mismatch fails
    prompt_bad_trig = _make_prompt([], expect_skill_triggered=False)
    passed2, _, trig2 = grade_deterministic(output, prompt_bad_trig)
    assert passed2 is False
    assert trig2 is False


def test_json_and_yaml_assertions() -> None:
    json_out = RunnerOutput(text='```json\n{"status": "ok", "meta": {"count": 2}}\n```')
    json_prompt = _make_prompt(
        [
            AssertionSpec(type=AssertionType.valid_json),
            AssertionSpec(type=AssertionType.json_keys_present, keys=["status", "meta.count"]),
        ]
    )
    passed, _, _ = grade_deterministic(json_out, json_prompt)
    assert passed is True

    bad_json_prompt = _make_prompt(
        [AssertionSpec(type=AssertionType.json_keys_present, keys=["missing_key"])]
    )
    passed_bad, _, _ = grade_deterministic(json_out, bad_json_prompt)
    assert passed_bad is False

    yaml_out = RunnerOutput(text="```yaml\nversion: 1\nitems:\n  - a\n```")
    yaml_prompt = _make_prompt([AssertionSpec(type=AssertionType.valid_yaml)])
    passed_yaml, _, _ = grade_deterministic(yaml_out, yaml_prompt)
    assert passed_yaml is True

    scalar_out = RunnerOutput(text="just plain text")
    passed_scalar, _, _ = grade_deterministic(scalar_out, yaml_prompt)
    assert passed_scalar is False


def test_llm_judge_parsing_weighted_and_malformed() -> None:
    prompt = GoldenPrompt(
        id="judge-p",
        category=PromptCategory.happy_path,
        input="Check migration",
        rubric=[
            RubricCriterion(id="c1", criterion="Mentions lock risk", weight=2.0),
            RubricCriterion(id="c2", criterion="Concise", weight=1.0),
        ],
    )
    out = RunnerOutput(text="Some response")

    # Weighted pass: (1.0*2 + 0.5*1)/3 = 0.8333 >= 0.8
    good_judge = MockRunner(
        responder=lambda s, u, c: (
            '```json\n{"verdicts": ['
            '{"id": "c1", "passed": true, "score": 1.0, "rationale": "Clear"},'
            '{"id": "c2", "passed": false, "score": 0.5, "rationale": "Slightly long"}'
            "]}\n```"
        )
    )
    res = LLMJudgeGrader(good_judge).grade(prompt, out, threshold=0.8)
    assert res.passed is True
    assert 0.83 <= res.weighted_score <= 0.84

    # Malformed JSON handled gracefully
    bad_judge = MockRunner(responder=lambda s, u, c: "not valid json at all")
    res_bad = LLMJudgeGrader(bad_judge).grade(prompt, out, threshold=0.8)
    assert res_bad.passed is False
    assert res_bad.weighted_score == 0.0
    assert res_bad.error is not None
