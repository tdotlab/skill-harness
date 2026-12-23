"""Typed data schemas for skill-harness."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PromptCategory(str, Enum):
    happy_path = "happy_path"
    edge_case = "edge_case"
    trigger_positive = "trigger_positive"
    trigger_negative = "trigger_negative"
    pressure = "pressure"
    format = "format"


class RunMode(str, Enum):
    with_skill = "with-skill"
    without_skill = "without-skill"
    ab = "ab"


class AssertionType(str, Enum):
    contains_all = "contains_all"
    contains_any = "contains_any"
    not_contains = "not_contains"
    regex_match = "regex_match"
    regex_not_match = "regex_not_match"
    valid_json = "valid_json"
    valid_yaml = "valid_yaml"
    json_keys_present = "json_keys_present"
    min_words = "min_words"
    max_words = "max_words"
    max_lines = "max_lines"
    tool_called = "tool_called"
    tool_not_called = "tool_not_called"
    command_present = "command_present"
    section_headers = "section_headers"


class DiffStatus(str, Enum):
    REGRESSION = "REGRESSION"
    IMPROVED = "IMPROVED"
    STILL_FAILING = "STILL_FAILING"
    STILL_PASSING = "STILL_PASSING"
    FLAKY_SHIFT = "FLAKY_SHIFT"
    NOT_RUN = "NOT_RUN"
    ADDED = "ADDED"
    REMOVED = "REMOVED"


class SkillFrontmatter(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    description: str


class SkillPackage(BaseModel):
    skill_dir: str
    skill_md_path: str
    frontmatter: SkillFrontmatter
    body: str
    raw_content: str
    sha256: str
    referenced_files: dict[str, str] = Field(default_factory=dict)


class AssertionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: AssertionType
    values: list[str] = Field(default_factory=list)
    value: int | str | None = None
    pattern: str | None = None
    case_insensitive: bool = False
    keys: list[str] = Field(default_factory=list)
    tool: str | None = None
    command: str | None = None
    headers: list[str] = Field(default_factory=list)


class RubricCriterion(BaseModel):
    id: str
    criterion: str
    weight: float = Field(default=1.0, gt=0.0)


class SuiteDefaults(BaseModel):
    timeout_seconds: int = Field(default=60, gt=0)
    judge_rubric_pass_threshold: float = Field(default=0.8, ge=0.0, le=1.0)


class GoldenPrompt(BaseModel):
    id: str
    category: PromptCategory
    description: str = ""
    input: str
    context_files: list[str] = Field(default_factory=list)
    expect_skill_triggered: bool | None = None
    assertions: list[AssertionSpec] = Field(default_factory=list)
    rubric: list[RubricCriterion] = Field(default_factory=list)


class EvalSuite(BaseModel):
    version: int = 1
    skill_name: str
    defaults: SuiteDefaults = Field(default_factory=SuiteDefaults)
    prompts: list[GoldenPrompt] = Field(min_length=1)
    suite_path: str | None = None
    sha256: str = ""


class ValidationIssue(BaseModel):
    level: str  # "error" | "warning"
    location: str
    message: str


class ValidationResult(BaseModel):
    valid: bool
    skill_name: str | None = None
    skill_path: str
    suite_path: str | None = None
    prompt_count: int = 0
    issues: list[ValidationIssue] = Field(default_factory=list)


class ToolCall(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class RunnerConfig(BaseModel):
    """Configuration passed to a Runner. Never stores API keys or secrets."""

    model: str | None = None
    timeout_seconds: int = 60
    temperature: float = 0.0
    max_tokens: int = 4096
    extra: dict[str, Any] = Field(default_factory=dict)


class RunnerOutput(BaseModel):
    text: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    skill_triggered: bool | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    model: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class AssertionResult(BaseModel):
    index: int
    type: str
    passed: bool
    message: str


class RubricVerdict(BaseModel):
    id: str
    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    rationale: str = ""
    weight: float = 1.0


class RubricResult(BaseModel):
    passed: bool
    weighted_score: float = Field(ge=0.0, le=1.0)
    threshold: float = 0.8
    verdicts: list[RubricVerdict] = Field(default_factory=list)
    judge_model: str | None = None
    error: str | None = None


class SingleAttemptResult(BaseModel):
    run_index: int = 0
    passed: bool
    deterministic_passed: bool
    trigger_passed: bool | None = None
    assertion_results: list[AssertionResult] = Field(default_factory=list)
    rubric_result: RubricResult | None = None
    output: RunnerOutput
    cached: bool = False
    cache_key: str | None = None
    error: str | None = None


class PromptResult(BaseModel):
    prompt_id: str
    category: PromptCategory
    description: str = ""
    passed: bool
    pass_count: int
    total_runs: int
    flaky: bool = False
    deterministic_passed: bool
    trigger_passed: bool | None = None
    assertion_results: list[AssertionResult] = Field(default_factory=list)
    rubric_result: RubricResult | None = None
    output_text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    skill_triggered: bool | None = None
    attempts: list[SingleAttemptResult] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0
    cached_hits: int = 0
    trigger_skipped: bool = False
    error: str | None = None


class RunMetadata(BaseModel):
    run_id: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    skill_name: str
    skill_dir: str
    suite_path: str | None = None
    skill_sha256: str
    suite_sha256: str
    runner: str
    model: str | None = None
    mode: RunMode = RunMode.with_skill
    runs_per_prompt: int = 1
    include_refs: bool = False
    judge_enabled: bool = False
    judge_model: str | None = None
    total_prompts: int = 0
    passed_prompts: int = 0
    failed_prompts: int = 0
    flaky_prompts: int = 0
    errored_prompts: int = 0
    trigger_checks_skipped: int = 0
    pass_rate: float = 0.0
    avg_rubric_score: float | None = None
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_latency_ms: float = 0.0
    total_cost_usd: float = 0.0


class RunRecord(BaseModel):
    metadata: RunMetadata
    results: list[PromptResult] = Field(default_factory=list)


class BaselineRecord(BaseModel):
    skill_name: str
    baseline_name: str = "default"
    run_id: str
    skill_sha256: str
    suite_sha256: str
    pass_rate: float
    updated_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class AssertionFlip(BaseModel):
    key: str
    type: str
    before_passed: bool | None = None
    after_passed: bool | None = None
    before_message: str = ""
    after_message: str = ""


class PromptDiff(BaseModel):
    prompt_id: str
    category: str | None = None
    status: DiffStatus
    before_passed: bool | None = None
    after_passed: bool | None = None
    before_pass_count: int = 0
    before_total_runs: int = 0
    after_pass_count: int = 0
    after_total_runs: int = 0
    assertion_flips: list[AssertionFlip] = Field(default_factory=list)
    drift_score: float = 0.0
    high_drift: bool = False
    rubric_score_delta: float | None = None
    latency_delta_ms: float = 0.0
    token_delta: int = 0
    cost_delta_usd: float = 0.0
    unified_output_diff: str = ""


class PromptDiffDetail(BaseModel):
    run_a: str
    run_b: str
    prompt_id: str
    status: DiffStatus
    assertion_flips: list[AssertionFlip] = Field(default_factory=list)
    drift_score: float = 0.0
    high_drift: bool = False
    before_output: str = ""
    after_output: str = ""
    unified_output_diff: str = ""
    skill_diff: str = ""


class DiffSummary(BaseModel):
    total_prompts: int = 0
    regressions: int = 0
    improved: int = 0
    still_failing: int = 0
    still_passing: int = 0
    flaky_shift: int = 0
    not_run: int = 0
    added: int = 0
    removed: int = 0
    high_drift_count: int = 0
    pass_rate_a: float = 0.0
    pass_rate_b: float = 0.0
    pass_rate_delta: float = 0.0
    avg_rubric_delta: float | None = None
    latency_delta_ms: float = 0.0
    token_delta: int = 0
    cost_delta_usd: float = 0.0


class DiffReport(BaseModel):
    run_a: str
    run_b: str
    skill_name: str
    drift_threshold: float = 0.35
    skill_diff: str = ""
    summary: DiffSummary
    prompts: list[PromptDiff] = Field(default_factory=list)


class ABLiftReport(BaseModel):
    skill_name: str
    without_skill_run: RunRecord
    with_skill_run: RunRecord
    diff: DiffReport
    lift_pass_rate: float
    improved_prompts: list[str] = Field(default_factory=list)
    regressed_prompts: list[str] = Field(default_factory=list)


class RunSummaryWithDiff(BaseModel):
    run: RunRecord
    baseline_run_id: str | None = None
    diff: DiffReport | None = None


class ScaffoldResult(BaseModel):
    suite_path: str
    skill_name: str
    prompt_count: int
    overwritten: bool = False
