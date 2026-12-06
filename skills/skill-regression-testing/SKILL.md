---
name: skill-regression-testing
description: Use when editing, refactoring, pruning, or reviewing any SKILL.md file to verify changes do not break existing behavior
---

# Skill Regression Testing

Run before-and-after golden evaluations around every `SKILL.md` edit so regressions, lost guardrails, and silent output drift are caught immediately.

## Preconditions

Ensure the target skill directory has a valid `SKILL.md` and `evals.yaml` (at least 10 golden prompts). Validate first with zero token cost:

- **MCP**: `validate_skill_suite(skill_dir="<skill_dir>")`
- **CLI**: `skill-harness validate <skill_dir>`

If `evals.yaml` is missing, create it first (see `golden-prompt-authoring` or run `scaffold_golden_suite` / `skill-harness init`).

## Workflow

### 1. Ensure a Pinned Baseline Exists

Check existing runs and baselines before touching `SKILL.md`:

- **MCP**: Call `list_skill_runs(skill_name="<skill_name>", limit=10)`. If no baseline is pinned, run `run_skill_eval(skill_dir="<skill_dir>", runner="<runner>", mode="with-skill", compare_to_baseline=False)` and pin it with `promote_baseline(run_id="<run_id>", baseline_name="default")`.
- **CLI**:
  ```bash
  skill-harness runs list --skill <skill_name>
  skill-harness run <skill_dir> --runner <runner>
  skill-harness baseline set <run_id> --name default
  ```

### 2. Edit `SKILL.md`

Make the intended edit to `<skill_dir>/SKILL.md`. Do not skip re-running the full golden suite even for wording cleanups or token-trimming refactors.

### 3. Re-Run All Golden Prompts Against the Baseline

- **MCP**: Call `run_skill_eval(skill_dir="<skill_dir>", runner="<runner>", mode="with-skill", compare_to_baseline=True)`.
- **CLI**:
  ```bash
  skill-harness run <skill_dir> --runner <runner> --baseline pinned --fail-on-regression
  ```

For fast inner-loop debugging on a single broken prompt, pass `prompt_ids=["<id>"]` in MCP, then always finish with a full 10+ prompt run before accepting the edit.

### 4. Triage Regressions and High Drift

If any prompt is classified as `REGRESSION` (`PASS -> FAIL`) or flagged with `high_drift`:

1. Inspect the exact prompt diff without flooding context:
   - **MCP**: Call `get_prompt_diff(run_a="<baseline_run_id>", run_b="<new_run_id>", prompt_id="<id>")`.
   - **CLI**: `skill-harness diff <baseline_run_id> <new_run_id> --only-regressions` or `--format html --out diff.html`.
2. Correlate the lost assertion or changed output with `skill_diff`.
3. Fix the wording in `SKILL.md` (or revert the harmful deletion) and repeat Step 3 until `regressions == 0`.

### 5. Promote the New Baseline

Once all regressions are resolved and pass rate meets your bar:

- **MCP**: `promote_baseline(run_id="<new_run_id>", baseline_name="default")`
- **CLI**: `skill-harness baseline set <new_run_id> --name default`
