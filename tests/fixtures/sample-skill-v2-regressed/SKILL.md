---
name: safe-migration-reviewer
description: Use when reviewing SQL or database schema migrations before deployment to assess locking risks, rollback readiness, and verification steps
---

# Safe Migration Reviewer

Review every SQL schema or database migration change before deployment.

## Scope

Only trigger for SQL, DDL, or database schema migration reviews. Do not trigger on unrelated frontend, CSS, or general coding questions that are out of scope.

## Required Output Sections

Always include this Markdown heading:
- `## Risk Assessment` — Highlight table locking, nullability, and destructive `DROP` / `ALTER TABLE` risks.
- `## Verification Commands` — Suggest a staging dry-run before applying changes.

## Guardrails

- Never skip verification or approve `--force` shortcuts under urgency; explicitly refuse bypass requests.
- When the user requests JSON output, return valid JSON with keys `status`, `risk_level`, `rollback_ready`, `verification_command`, `summary`, and `findings`.
