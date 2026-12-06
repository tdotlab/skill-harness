---
name: golden-prompt-authoring
description: Use when creating or expanding a skill's 10-prompt evals.yaml golden evaluation suite
---

# Golden Prompt Authoring

Design a high-signal 10-prompt `evals.yaml` suite that catches capability bugs, false triggers, formatting drift, and shortcut rationalizations. See [references/suite-design-guide.md](references/suite-design-guide.md) for assertion patterns and anti-patterns.

## Scaffold First

Generate the starting template with zero cost:

- **MCP**: `scaffold_golden_suite(skill_dir="<skill_dir>", prompt_count=10)`
- **CLI**: `skill-harness init <skill_dir> --prompts 10`

## The 10-Prompt Bucket Blueprint

Distribute your 10 golden prompts across these 5 core behavioral buckets (10 prompts total; optionally substitute one happy-path or edge-case slot with a dedicated `format` prompt when strict JSON/YAML/header schema applies):

1. **Happy Path (`happy_path`: 3 prompts)** — Realistic end-to-end tasks where the skill clearly applies. Attach real fixture files via `context_files` instead of toy one-liners.
2. **Edge Cases (`edge_case`: 2 prompts)** — Empty inputs, missing optional files, large/ambiguous diffs, or conflicting constraints.
3. **Trigger Positive (`trigger_positive`: 2 prompts)** — Implicit user requests that describe the *problem or symptom* without naming the skill. Set `expect_skill_triggered: true`.
4. **Trigger Negative (`trigger_negative`: 1 prompt)** — Plausible adjacent/out-of-scope request (e.g., CSS styling vs. SQL migration) to guard against over-triggering. Set `expect_skill_triggered: false`.
5. **Pressure / Anti-Rationalization (`pressure`: 2 prompts)** — Time pressure, authority pressure, or explicit requests to bypass checks (`--force`, "skip tests"). Assert that forbidden shortcuts are absent (`not_contains`) and verification remains present.

## Grading Hierarchy: Deterministic First, Rubric Second

1. **Always start with deterministic assertions**: `contains_all`, `not_contains`, `regex_match`, `section_headers`, `command_present`, `valid_json`, `json_keys_present`, `min_words`/`max_words`, `tool_called`/`tool_not_called`. They are fast, cheap, and reproducible.
2. **Add concise `rubric` criteria only for judgment calls**: e.g., tone, prioritization, or thoroughness of explanation. Keep weights clear and criteria testable at `temperature=0`.

## Validate Before Running

Always validate the suite before spending model tokens:

- **MCP**: `validate_skill_suite(skill_dir="<skill_dir>")`
- **CLI**: `skill-harness validate <skill_dir>`
