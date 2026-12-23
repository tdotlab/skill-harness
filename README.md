# `skill-harness`

A general-purpose evaluation and regression-testing harness for AI Agent Skills (`SKILL.md` packages).

In one run, `skill-harness` executes a `SKILL.md` against a suite of 10+ golden prompts (`evals.yaml`), grades outputs with deterministic assertions and optional LLM-as-a-judge rubrics, saves immutable run snapshots under `.skill-harness/`, and diffs outputs across runs to surface regressions, improvements, flakiness, and behavioral drift.

## Features

- **Shared Core Engine**: CLI (`skill-harness`) and MCP Server (`skill-harness-mcp`) share identical loading, execution, grading, snapshot storage, and diffing logic.
- **Pluggable Runners**: `mock` (offline deterministic CI/tests), `openai` (OpenAI / OpenAI-compatible APIs), `anthropic`, `gemini`, and `cli` (Claude Code, Codex or Gemini CLI, or a custom command template, each call in its own empty temporary directory).
- **15 Deterministic Assertions + Optional LLM Judge**: `contains_all`, `contains_any`, `not_contains`, `regex_match`, `regex_not_match`, `valid_json`, `valid_yaml`, `json_keys_present`, `min_words`, `max_words`, `max_lines`, `tool_called`, `tool_not_called`, `command_present`, `section_headers`, plus `expect_skill_triggered` and structured rubric grading (at `temperature=0` where the model still accepts it).
- **Execution Modes**: `with-skill`, `without-skill` (RED baseline), `ab` (Skill Lift Report), multi-run flake detection (`--runs N`), and content-addressed caching (`--cache`).
- **4 Reporters**: Rich terminal tables, JSON, PR-ready Markdown, and a self-contained static HTML side-by-side diff viewer (zero external CDN dependencies).
- **Agent Skills Bundle (`skills/`)**: Ready-to-install skills for regression testing, TDD skill authoring bridge, and golden prompt design.

## Quickstart

```bash
# Validate SKILL.md and evals.yaml (zero token cost)
skill-harness validate tests/fixtures/sample-skill-v1

# Scaffold a 10-prompt suite for a new skill
skill-harness init path/to/my-skill --prompts 10

# Run A/B Skill Lift with the offline mock runner
skill-harness run tests/fixtures/sample-skill-v1 --runner mock --mode ab

# Pin a baseline and check a candidate edit for regressions
skill-harness baseline set <run_id>
skill-harness run tests/fixtures/sample-skill-v2-regressed --runner mock --baseline pinned --fail-on-regression

# Export a self-contained HTML side-by-side diff
skill-harness diff <run_a> <run_b> --format html --out diff.html
```

## What a Run Tells You

- **Trigger checks.** `expect_skill_triggered` is graded only when the runner can see whether the skill triggered, which today means `mock`. The API and `cli` runners put `SKILL.md` straight into the prompt, so they skip that check, grade the prompt on its assertions and say how many checks they skipped.
- **Lost calls.** Network errors, rate limits and server errors are retried twice. If a prompt still gets no answer, it is reported as `ERROR`, every other answer is kept, and the next run asks only for the missing ones. In a diff such a prompt is `NOT_RUN`, not a regression.
- **Cache.** Answers are reused until the skill, the prompt, a context file, the model, the command or endpoint, or the judge's settings change. Use `--no-cache` for fresh answers.
- **`--baseline`.** `pinned`, a baseline name or a run id must exist, and is checked before anything is spent. `latest` is the newest earlier run with the same mode and runner.

| Exit code | Meaning |
| --- | --- |
| 0 | The run passed, or passed the gates you set |
| 1 | A gate failed: a regression with `--fail-on-regression`, a rate below `--min-pass-rate`, or, with neither set, any failing prompt |
| 2 | Bad input or setup, or some prompts could not be run or judged |

## Runner Environment Variables

- `OPENAI_API_KEY` (and optional `OPENAI_BASE_URL`) for `--runner openai`
- `ANTHROPIC_API_KEY` (and optional `ANTHROPIC_BASE_URL`) for `--runner anthropic`
- `GEMINI_API_KEY` for `--runner gemini`
- `SKILL_HARNESS_CLI_CMD` for custom `--runner cli` command templates. `{prompt}` (or `{system_prompt}` and `{user_prompt}`) and `{model}` are filled in; with no prompt placeholder the prompt is sent on stdin, as in `claude -p --model {model}`
- `SKILL_HARNESS_RUNNER` optional default runner name
- `SKILL_HARNESS_DIR` optional override for `.skill-harness/` storage root

API keys are read strictly from environment variables. Their values, and those of other variables named like a key, token, secret or password, are replaced before anything is written to `.skill-harness/` or a CLI report. A command you run through the `cli` runner works with your own login and permissions.

## MCP Server

Start over stdio (default, strict stdout JSON-RPC hygiene; all logs go to stderr):
```bash
skill-harness-mcp
```
Or streamable HTTP:
```bash
skill-harness-mcp --transport streamable-http --port 8080
```
Over MCP, `model` with the `cli` runner can only be `claude`, `codex` or `gemini`. To let an agent use another command, set `SKILL_HARNESS_CLI_CMD` where you start the server.

See [skills/README.md](skills/README.md) for client setup instructions (Claude Code, Codex, Gemini CLI, Cursor, OpenCode).
