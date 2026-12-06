"""Tests for skill_harness.loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from skill_harness.loader import (
    get_evals_schema_bundle,
    load_eval_suite,
    parse_skill_md,
    scaffold_eval_suite,
    validate_skill_and_suite,
)
from skill_harness.models import PromptCategory

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
SKILLS = ROOT / "skills"


def test_parse_skill_md_and_include_refs(tmp_path: Path) -> None:
    skill_dir = tmp_path / "demo-skill"
    (skill_dir / "references").mkdir(parents=True)
    (skill_dir / "references" / "guide.md").write_text("# Extra Guide\nDetails here.", encoding="utf-8")
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Use when testing refs\n---\n\nSee [guide](references/guide.md).\n",
        encoding="utf-8",
    )

    pkg_no_refs = parse_skill_md(skill_dir, include_refs=False)
    assert pkg_no_refs.frontmatter.name == "demo-skill"
    assert pkg_no_refs.referenced_files == {}
    assert len(pkg_no_refs.sha256) == 64

    pkg_with_refs = parse_skill_md(skill_dir, include_refs=True)
    assert "references/guide.md" in pkg_with_refs.referenced_files
    assert "Extra Guide" in pkg_with_refs.referenced_files["references/guide.md"]


def test_parse_skill_md_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        parse_skill_md(tmp_path / "missing")

    bad_dir = tmp_path / "bad-skill"
    bad_dir.mkdir()
    (bad_dir / "SKILL.md").write_text("# No frontmatter here", encoding="utf-8")
    with pytest.raises(ValueError, match="frontmatter"):
        parse_skill_md(bad_dir)


def test_load_and_validate_fixture_suites() -> None:
    for name in ("sample-skill-v1", "sample-skill-v2-regressed", "sample-skill-v2-improved"):
        res = validate_skill_and_suite(FIXTURES / name)
        assert res.valid is True, f"{name} failed validation: {res.issues}"
        assert res.prompt_count == 10
        suite = load_eval_suite(FIXTURES / name)
        assert len(suite.prompts) == 10


def test_validate_bundled_skills() -> None:
    for skill_name in (
        "skill-regression-testing",
        "skill-tdd-harness-bridge",
        "golden-prompt-authoring",
    ):
        skill_dir = SKILLS / skill_name
        res = validate_skill_and_suite(skill_dir)
        assert res.valid is True, f"{skill_name} invalid: {res.issues}"
        pkg = parse_skill_md(skill_dir, include_refs=True)
        assert len(pkg.raw_content.splitlines()) <= 250


def test_validate_catches_invalid_regex_and_missing_context(tmp_path: Path) -> None:
    sdir = tmp_path / "broken-skill"
    sdir.mkdir()
    (sdir / "SKILL.md").write_text(
        "---\nname: broken-skill\ndescription: Use when testing\n---\nBody.\n",
        encoding="utf-8",
    )
    (sdir / "evals.yaml").write_text(
        """version: 1
skill_name: broken-skill
prompts:
  - id: p1
    category: happy_path
    input: "hi"
    context_files: ["missing.txt"]
    assertions:
      - type: regex_match
        pattern: "[unclosed"
""",
        encoding="utf-8",
    )
    res = validate_skill_and_suite(sdir)
    assert res.valid is False
    assert any(i.level == "error" for i in res.issues)


def test_scaffold_eval_suite_balanced_10(tmp_path: Path) -> None:
    sdir = tmp_path / "new-skill"
    sdir.mkdir()
    (sdir / "SKILL.md").write_text(
        "---\nname: new-skill\ndescription: Use when testing scaffold\n---\nDo work.\n",
        encoding="utf-8",
    )
    res = scaffold_eval_suite(sdir, prompt_count=10)
    assert res.prompt_count == 10
    suite = load_eval_suite(sdir)
    counts = {c: 0 for c in PromptCategory}
    for p in suite.prompts:
        counts[p.category] += 1
    assert counts[PromptCategory.happy_path] == 3
    assert counts[PromptCategory.edge_case] == 2
    assert counts[PromptCategory.trigger_positive] == 2
    assert counts[PromptCategory.trigger_negative] == 1
    assert counts[PromptCategory.pressure] == 1
    assert counts[PromptCategory.format] == 1

    with pytest.raises(FileExistsError):
        scaffold_eval_suite(sdir, prompt_count=10, overwrite=False)


def test_get_evals_schema_bundle() -> None:
    bundle = get_evals_schema_bundle()
    assert "json_schema" in bundle
    assert "annotated_example" in bundle
    assert "prompts" in bundle["json_schema"]["properties"]
