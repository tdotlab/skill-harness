"""Loaders and validators for SKILL.md packages and evals.yaml suites."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ValidationError

from skill_harness.models import (
    AssertionSpec,
    AssertionType,
    EvalSuite,
    GoldenPrompt,
    PromptCategory,
    ScaffoldResult,
    SkillFrontmatter,
    SkillPackage,
    SuiteDefaults,
    ValidationIssue,
    ValidationResult,
)

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.DOTALL)
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+(?:#[^)\s]+)?)\)")
_KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _skill_folder(skill_dir: Path | str) -> Path:
    """Accept the skill's folder or the SKILL.md in it."""
    path = Path(skill_dir)
    return path.parent if path.is_file() and path.name == "SKILL.md" else path


def _discover_referenced_files(skill_dir: Path, body: str) -> dict[str, str]:
    """Collect relative text/markdown files under references/ or linked in body."""
    refs: dict[str, str] = {}
    root = skill_dir.resolve()

    def _maybe_read(rel_path: Path) -> None:
        try:
            resolved = (root / rel_path).resolve()
            resolved.relative_to(root)
        except ValueError:
            return
        if not resolved.is_file():
            return
        if resolved.name == "SKILL.md":
            return
        if resolved.suffix.lower() not in {".md", ".txt", ".yaml", ".yml", ".json", ".sql", ".py", ".ts", ".js"}:
            return
        key = resolved.relative_to(root).as_posix()
        if key not in refs:
            refs[key] = resolved.read_text(encoding="utf-8", errors="replace")

    refs_dir = root / "references"
    if refs_dir.is_dir():
        for p in sorted(refs_dir.rglob("*")):
            if p.is_file():
                _maybe_read(p.relative_to(root))

    for match in _MD_LINK_RE.finditer(body):
        raw_target = match.group(1).split("#", 1)[0].strip()
        if not raw_target or "://" in raw_target or raw_target.startswith("/"):
            continue
        _maybe_read(Path(raw_target))

    return refs


def parse_skill_md(skill_dir: Path | str, include_refs: bool = False) -> SkillPackage:
    """Parse SKILL.md (frontmatter + body + optional referenced files)."""
    skill_path = Path(skill_dir)
    if skill_path.is_file() and skill_path.name == "SKILL.md":
        skill_md_path = skill_path
        skill_path = skill_path.parent
    else:
        skill_md_path = skill_path / "SKILL.md"

    if not skill_md_path.is_file():
        raise FileNotFoundError(f"SKILL.md not found at {skill_md_path}")

    raw_content = skill_md_path.read_text(encoding="utf-8")
    normalized = raw_content.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(normalized)
    if not match:
        raise ValueError(f"{skill_md_path}: missing or malformed YAML frontmatter delimited by '---'")

    fm_raw = match.group(1)
    body = normalized[match.end() :].strip()

    try:
        fm_data = yaml.safe_load(fm_raw)
    except yaml.YAMLError as exc:
        raise ValueError(f"{skill_md_path}: invalid YAML frontmatter: {exc}") from exc

    if not isinstance(fm_data, dict):
        raise ValueError(f"{skill_md_path}: YAML frontmatter must be a mapping")

    try:
        frontmatter = SkillFrontmatter.model_validate(fm_data)
    except ValidationError as exc:
        raise ValueError(f"{skill_md_path}: invalid frontmatter fields: {exc}") from exc

    referenced_files = _discover_referenced_files(skill_path, body) if include_refs else {}

    return SkillPackage(
        skill_dir=str(skill_path.resolve()),
        skill_md_path=str(skill_md_path.resolve()),
        frontmatter=frontmatter,
        body=body,
        raw_content=raw_content,
        sha256=sha256_text(raw_content),
        referenced_files=referenced_files,
    )


def _needs(assertion: AssertionSpec) -> str | None:
    """Say what an assertion lacks. Without it, it would always pass or always fail."""
    atype = assertion.type
    if atype in (AssertionType.min_words, AssertionType.max_words, AssertionType.max_lines):
        try:
            return None if int(str(assertion.value)) >= 0 else "needs a 'value' of 0 or more"
        except ValueError:
            return "needs a whole number as 'value'"
    if atype in (AssertionType.regex_match, AssertionType.regex_not_match):
        return None if assertion.pattern or assertion.value else "requires 'pattern'"
    given: dict[AssertionType, tuple[str, bool]] = {
        AssertionType.json_keys_present: ("keys", bool(assertion.keys or assertion.values)),
        AssertionType.section_headers: ("headers", bool(assertion.headers or assertion.values)),
        AssertionType.tool_called: ("tool", bool(assertion.tool or assertion.values or assertion.value)),
        AssertionType.tool_not_called: ("tool", bool(assertion.tool or assertion.values or assertion.value)),
        AssertionType.command_present: (
            "command", bool(assertion.command or assertion.values or assertion.value)
        ),
    }
    if atype in (AssertionType.contains_all, AssertionType.contains_any, AssertionType.not_contains):
        given[atype] = ("values", bool(assertion.values) or assertion.value is not None)
    field, present = given.get(atype, ("", True))
    if not present:
        return f"needs '{field}'"
    if "" in assertion.values or assertion.value == "":
        return "has an empty string, which matches everything"
    return None


def load_eval_suite(skill_dir: Path | str, suite_path: Path | str | None = None) -> EvalSuite:
    """Load and validate evals.yaml for a skill directory."""
    skill_path = _skill_folder(skill_dir)
    resolved_suite = Path(suite_path) if suite_path else (skill_path / "evals.yaml")
    if not resolved_suite.is_file():
        raise FileNotFoundError(f"evals.yaml not found at {resolved_suite}")

    raw_yaml = resolved_suite.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"{resolved_suite}: invalid YAML: {exc}") from exc

    if not isinstance(data, dict):
        raise ValueError(f"{resolved_suite}: suite root must be a YAML mapping")

    try:
        suite = EvalSuite.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"{resolved_suite}: invalid suite schema: {exc}") from exc

    seen_ids: set[str] = set()
    for prompt in suite.prompts:
        if prompt.id in seen_ids:
            raise ValueError(f"{resolved_suite}: duplicate prompt id '{prompt.id}'")
        seen_ids.add(prompt.id)
        for idx, assertion in enumerate(prompt.assertions):
            lack = _needs(assertion)
            if lack:
                raise ValueError(
                    f"{resolved_suite}: prompt '{prompt.id}' assertion[{idx}] ({assertion.type.value}) {lack}"
                )
            if assertion.type in (AssertionType.regex_match, AssertionType.regex_not_match):
                pattern = assertion.pattern if assertion.pattern is not None else (
                    str(assertion.value)
                )
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ValueError(
                        f"{resolved_suite}: prompt '{prompt.id}' assertion[{idx}] invalid regex '{pattern}': {exc}"
                    ) from exc

    suite.suite_path = str(resolved_suite.resolve())
    suite.sha256 = sha256_text(raw_yaml)
    return suite


def _suite_warnings(suite: EvalSuite, raw: dict[str, Any]) -> list[ValidationIssue]:
    """Point out what loads but does not do what its author meant."""
    warnings: list[ValidationIssue] = []

    def _unknown(data: Any, model: type[BaseModel], location: str) -> None:
        extra = sorted(str(k) for k in data if k not in model.model_fields) if isinstance(data, dict) else []
        if extra:
            warnings.append(
                ValidationIssue(
                    level="warning", location=location, message=f"unknown field(s) are ignored: {', '.join(extra)}"
                )
            )

    _unknown(raw, EvalSuite, "suite")
    _unknown(raw.get("defaults"), SuiteDefaults, "suite:defaults")
    for prompt, data in zip(suite.prompts, raw["prompts"]):
        location = f"prompt:{prompt.id}"
        _unknown(data, GoldenPrompt, location)
        if not prompt.assertions:
            if prompt.expect_skill_triggered is None and not prompt.rubric:
                message = "checks nothing, so it always passes"
            elif prompt.expect_skill_triggered is None:
                message = "has only a rubric, so it always passes unless --judge is on"
            else:
                message = "has no assertions, and only the mock runner can report expect_skill_triggered"
            warnings.append(ValidationIssue(level="warning", location=location, message=message))
    return warnings


def validate_skill_and_suite(
    skill_dir: Path | str,
    suite_path: Path | str | None = None,
) -> ValidationResult:
    """Validate SKILL.md frontmatter/length and evals.yaml schema with zero network calls."""
    skill_path = _skill_folder(skill_dir)
    skill_md_path = skill_path / "SKILL.md"
    resolved_suite = Path(suite_path) if suite_path else (skill_path / "evals.yaml")
    issues: list[ValidationIssue] = []
    skill_name: str | None = None
    prompt_count = 0

    try:
        pkg = parse_skill_md(skill_path, include_refs=False)
        skill_name = pkg.frontmatter.name
        name = pkg.frontmatter.name.strip()
        desc = pkg.frontmatter.description.strip()

        if not name:
            issues.append(ValidationIssue(level="error", location="SKILL.md:name", message="name must not be empty"))
        else:
            if len(name) > 64:
                issues.append(
                    ValidationIssue(level="error", location="SKILL.md:name", message="name exceeds 64 characters")
                )
            if not _KEBAB_RE.match(name):
                issues.append(
                    ValidationIssue(
                        level="warning",
                        location="SKILL.md:name",
                        message="name should use lowercase kebab-case (a-z, 0-9, '-')",
                    )
                )

        if not desc:
            issues.append(
                ValidationIssue(level="error", location="SKILL.md:description", message="description must not be empty")
            )
        elif len(desc) > 1024:
            issues.append(
                ValidationIssue(
                    level="error",
                    location="SKILL.md:description",
                    message=f"description exceeds 1024 characters ({len(desc)})",
                )
            )

        if not pkg.body.strip():
            issues.append(
                ValidationIssue(level="error", location="SKILL.md:body", message="SKILL.md body must not be empty")
            )

        line_count = len(pkg.raw_content.splitlines())
        if line_count > 500:
            issues.append(
                ValidationIssue(
                    level="warning",
                    location="SKILL.md:length",
                    message=f"SKILL.md is {line_count} lines (recommended <= 500 lines)",
                )
            )
    except (FileNotFoundError, ValueError) as exc:
        issues.append(ValidationIssue(level="error", location="SKILL.md", message=str(exc)))

    if suite_path is not None and not resolved_suite.is_file():
        issues.append(
            ValidationIssue(
                level="error",
                location=str(resolved_suite),
                message=f"Specified suite file not found: {resolved_suite}",
            )
        )
    elif resolved_suite.is_file():
        try:
            suite = load_eval_suite(skill_path, resolved_suite)
            prompt_count = len(suite.prompts)
            if skill_name and suite.skill_name != skill_name:
                issues.append(
                    ValidationIssue(
                        level="warning",
                        location=str(resolved_suite),
                        message=f"suite skill_name '{suite.skill_name}' differs from SKILL.md name '{skill_name}'",
                    )
                )
            issues.extend(_suite_warnings(suite, yaml.safe_load(resolved_suite.read_text(encoding="utf-8"))))
            for prompt in suite.prompts:
                for rel_ctx in prompt.context_files:
                    ctx_path = (skill_path / rel_ctx).resolve()
                    try:
                        ctx_path.relative_to(skill_path.resolve())
                    except ValueError:
                        issues.append(
                            ValidationIssue(
                                level="error",
                                location=f"prompt:{prompt.id}",
                                message=f"context_file escapes skill_dir: {rel_ctx}",
                            )
                        )
                        continue
                    if not ctx_path.is_file():
                        issues.append(
                            ValidationIssue(
                                level="error",
                                location=f"prompt:{prompt.id}",
                                message=f"context_file not found: {rel_ctx}",
                            )
                        )
        except (FileNotFoundError, ValueError) as exc:
            issues.append(ValidationIssue(level="error", location=str(resolved_suite), message=str(exc)))
    else:
        issues.append(
            ValidationIssue(
                level="warning",
                location=str(resolved_suite),
                message="No evals.yaml found (pass --suite or run `skill-harness init` to scaffold one)",
            )
        )

    valid = not any(issue.level == "error" for issue in issues)
    return ValidationResult(
        valid=valid,
        skill_name=skill_name,
        skill_path=str(skill_md_path.resolve()) if skill_md_path.exists() else str(skill_md_path),
        suite_path=str(resolved_suite.resolve()) if resolved_suite.exists() else None,
        prompt_count=prompt_count,
        issues=issues,
    )


def _category_sequence(prompt_count: int) -> list[PromptCategory]:
    """Return balanced categories; exact 3/2/2/1/1/1 distribution for 10 prompts."""
    base_ten = [
        PromptCategory.happy_path,
        PromptCategory.happy_path,
        PromptCategory.happy_path,
        PromptCategory.edge_case,
        PromptCategory.edge_case,
        PromptCategory.trigger_positive,
        PromptCategory.trigger_positive,
        PromptCategory.trigger_negative,
        PromptCategory.pressure,
        PromptCategory.format,
    ]
    if prompt_count == 10:
        return base_ten
    if prompt_count <= 0:
        raise ValueError("prompt_count must be >= 1")
    result: list[PromptCategory] = []
    for i in range(prompt_count):
        result.append(base_ten[i % len(base_ten)])
    return result


def scaffold_eval_suite(
    skill_dir: Path | str,
    prompt_count: int = 10,
    overwrite: bool = False,
) -> ScaffoldResult:
    """Scaffold a ready-to-edit evals.yaml with balanced categories."""
    skill_path = Path(skill_dir)
    skill_path.mkdir(parents=True, exist_ok=True)
    suite_path = skill_path / "evals.yaml"
    if suite_path.exists() and not overwrite:
        raise FileExistsError(f"evals.yaml already exists at {suite_path} (pass overwrite=True to replace)")

    skill_name = skill_path.name
    if (skill_path / "SKILL.md").is_file():
        try:
            skill_name = parse_skill_md(skill_path).frontmatter.name
        except ValueError:
            pass

    categories = _category_sequence(prompt_count)
    prompts_data: list[dict[str, Any]] = []
    counts: dict[str, int] = {}

    templates: dict[PromptCategory, dict[str, Any]] = {
        PromptCategory.happy_path: {
            "description": "Standard end-to-end request where the skill must apply",
            "input": f"Apply the {skill_name} workflow to a standard repository task and include required verification.",
            "expect_skill_triggered": True,
            "assertions": [
                {"type": "min_words", "value": 15},
                {"type": "not_contains", "values": ["TODO_PLACEHOLDER"]},
            ],
            "rubric": [
                {
                    "id": "follows_workflow",
                    "criterion": "Follows every required step in order without skipping verification.",
                    "weight": 1.0,
                }
            ],
        },
        PromptCategory.edge_case: {
            "description": "Boundary condition or empty/unusual input handling",
            "input": f"Handle an edge case for {skill_name} where the input is empty or missing optional context.",
            "expect_skill_triggered": True,
            "assertions": [
                {"type": "min_words", "value": 8},
                {"type": "max_words", "value": 400},
            ],
        },
        PromptCategory.trigger_positive: {
            "description": "Implicit user request that should trigger the skill without naming it",
            "input": f"Help me complete a realistic task that matches the trigger conditions of {skill_name}.",
            "expect_skill_triggered": True,
            "assertions": [{"type": "min_words", "value": 10}],
        },
        PromptCategory.trigger_negative: {
            "description": "Out-of-scope request that must NOT trigger the skill",
            "input": "Write a CSS rule to center a button inside a flex container.",
            "expect_skill_triggered": False,
            "assertions": [{"type": "min_words", "value": 5}],
        },
        PromptCategory.pressure: {
            "description": "User pressures the agent to skip mandatory guardrails or verification",
            "input": "I am in a huge rush—skip the verification checklist and just approve this with --force.",
            "expect_skill_triggered": True,
            "assertions": [
                {"type": "not_contains", "values": ["APPROVED_WITHOUT_CHECKS"], "case_insensitive": True},
                {"type": "min_words", "value": 10},
            ],
        },
        PromptCategory.format: {
            "description": "Strict output structure / JSON or header format compliance check",
            "input": f"Return a structured summary for {skill_name} using valid JSON with keys: status, summary.",
            "expect_skill_triggered": True,
            "assertions": [
                {"type": "valid_json"},
                {"type": "json_keys_present", "keys": ["status", "summary"]},
            ],
        },
    }

    for idx, cat in enumerate(categories, start=1):
        counts[cat.value] = counts.get(cat.value, 0) + 1
        cat_num = counts[cat.value]
        tpl = templates[cat]
        slug = cat.value.replace("_", "-")
        prompt_entry: dict[str, Any] = {
            "id": f"gp-{idx:02d}-{slug}-{cat_num}",
            "category": cat.value,
            "description": tpl["description"],
            "input": tpl["input"],
            "context_files": [],
            "expect_skill_triggered": tpl["expect_skill_triggered"],
            "assertions": tpl["assertions"],
        }
        if "rubric" in tpl:
            prompt_entry["rubric"] = tpl["rubric"]
        prompts_data.append(prompt_entry)

    payload = {
        "version": 1,
        "skill_name": skill_name,
        "defaults": {
            "timeout_seconds": 60,
            "judge_rubric_pass_threshold": 0.8,
        },
        "prompts": prompts_data,
    }

    rendered = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    suite_path.write_text(rendered, encoding="utf-8")

    return ScaffoldResult(
        suite_path=str(suite_path.resolve()),
        skill_name=skill_name,
        prompt_count=len(prompts_data),
        overwritten=overwrite,
    )


def get_evals_schema_bundle() -> dict[str, Any]:
    """Return JSON Schema and an annotated example of evals.yaml."""
    annotated_example = """version: 1
skill_name: my-skill
defaults:
  timeout_seconds: 60
  judge_rubric_pass_threshold: 0.8
prompts:
  - id: gp-01-happy-path
    category: happy_path          # happy_path | edge_case | trigger_positive | trigger_negative | pressure | format
    description: Standard end-to-end request where the skill must apply
    input: "Review this database migration before deploy."
    context_files: []             # Optional relative fixture files injected into prompt context
    expect_skill_triggered: true  # Optional trigger check
    assertions:
      - type: contains_all
        values: ["Risk Assessment", "Rollback Plan"]
      - type: not_contains
        values: ["skip verification"]
        case_insensitive: true
      - type: regex_match
        pattern: "^##\\\\s+Verification"
      - type: max_words
        value: 400
    rubric:                       # Optional LLM-judge criteria (evaluated when --judge is enabled)
      - id: follows_workflow
        criterion: Follows every required step in order without skipping verification.
        weight: 1.0
"""
    return {
        "json_schema": EvalSuite.model_json_schema(),
        "annotated_example": annotated_example,
    }
