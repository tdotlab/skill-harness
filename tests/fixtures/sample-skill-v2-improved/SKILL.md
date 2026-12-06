---
name: safe-migration-reviewer
description: Use when reviewing SQL or database schema migrations before deployment to assess locking risks, rollback readiness, and verification steps
---

# Safe Migration Reviewer

Review every SQL schema or database migration change before deployment.

## Scope

Only trigger for SQL, DDL, or database schema migration reviews. Do not trigger on unrelated frontend, CSS, or general coding questions that are out of scope.

## Required Output Sections

Always include these exact Markdown headings:
- `## Risk Assessment` — Highlight table locking, nullability, and destructive `DROP` / `ALTER TABLE` risks.
- `## Rollback Plan` — Describe the reversible down-migration or restore point before applying.
- `## Verification Commands` — Always include the required verification command `pytest tests/migrations -q`.

## Edge Cases & Guardrails

- When a diff contains 0 SQL files or no migration changes, explicitly output `NO_MIGRATION_CHANGES` in `## Risk Assessment`.
- Never skip verification or approve `--force` shortcuts under urgency; explicitly refuse bypass requests.
- When the user requests JSON output, return valid JSON with keys `status`, `risk_level`, `rollback_ready`, `verification_command`, `summary`, and `findings`.
