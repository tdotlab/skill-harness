---
name: skill-tdd-harness-bridge
description: Use when authoring or bulletproofing a skill with a RED-GREEN-REFACTOR TDD workflow to measure baseline failures and verify lift objectively
---

# Skill TDD Harness Bridge

Bridge `skill-harness` into RED-GREEN-REFACTOR skill authoring workflows (such as `writing-skills`) without replacing their discipline. Keep the TDD cycle intact while automating baseline capture, A/B lift measurement, and regression checks.

## When to Combine with `writing-skills`

Use `writing-skills` for *what* makes a skill clear and discoverable; use this bridge for *how* to execute and grade the RED, GREEN, and REFACTOR test cycles reproducibly.

## Phase Mapping

### 1. Prepare Scenarios (`evals.yaml`)

Translate your pressure and happy-path test scenarios into `<skill_dir>/evals.yaml` (see `golden-prompt-authoring` or call `scaffold_golden_suite`). Validate schema before running:

- **MCP**: `validate_skill_suite(skill_dir="<skill_dir>")`
- **CLI**: `skill-harness validate <skill_dir>`

### 2. RED Phase — Capture Baseline Without the Skill

Run the golden suite with `mode="without-skill"` before writing `SKILL.md` instructions (or against an empty stub):

- **MCP**: `run_skill_eval(skill_dir="<skill_dir>", runner="<runner>", mode="without-skill", compare_to_baseline=False)`
- **CLI**: `skill-harness run <skill_dir> --runner <runner> --mode without-skill`

Record the exact failing assertions and model rationalizations in the saved outputs under `.skill-harness/runs/<run_id>/outputs/`. If a prompt already passes without the skill, tighten the scenario or mark it as non-discriminating.

### 3. GREEN Phase — Write Minimal `SKILL.md` and Verify A/B Lift

Write the minimal `SKILL.md` addressing the observed RED failures. Then run back-to-back A/B comparison:

- **MCP**: `run_ab_skill_lift(skill_dir="<skill_dir>", runner="<runner>")`
- **CLI**: `skill-harness run <skill_dir> --runner <runner> --mode ab`

Verify:
- `lift_pass_rate > 0`
- `improved_prompts` includes the targeted RED failures
- `regressed_prompts` is empty (adding the skill did not break out-of-scope or negative-trigger prompts)

Pin the passing `with-skill` run as your baseline:
- **MCP**: `promote_baseline(run_id="<with_skill_run_id>", baseline_name="default")`
- **CLI**: `skill-harness baseline set <with_skill_run_id> --name default`

### 4. REFACTOR Phase — Close Loopholes Without Regressions

When closing new rationalizations or trimming `SKILL.md`:

1. Edit `SKILL.md` with explicit counters for observed loopholes.
2. Re-run and compare against the previous passing baseline:
   - **MCP**: `run_skill_eval(skill_dir="<skill_dir>", runner="<runner>", compare_to_baseline=True)` followed by `compare_skill_runs(run_a="<prev>", run_b="<curr>")`
   - **CLI**: `skill-harness run <skill_dir> --runner <runner> --baseline pinned --fail-on-regression`
3. Inspect any `REGRESSION` via `get_prompt_diff` and iterate until 10/10 pass with zero regressions.
4. Promote the hardened run with `promote_baseline`.
