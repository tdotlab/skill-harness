# `skill-harness` Agent Skills Bundle

This directory contains three portable Agent Skills that teach AI coding agents how to author golden suites, run TDD skill loops, and prevent regressions whenever a `SKILL.md` is edited:

- `skill-regression-testing/` — Pre/post-edit regression guard workflow for any `SKILL.md`.
- `skill-tdd-harness-bridge/` — Bridges `skill-harness` into `writing-skills` RED-GREEN-REFACTOR workflows.
- `golden-prompt-authoring/` — Designs balanced 10-prompt `evals.yaml` suites (with `references/suite-design-guide.md`).

---

## 1. Install `skill-harness` and Register `skill-harness-mcp`

Install the package (for example with `uv` or `pip` into a dedicated environment) so `skill-harness` and `skill-harness-mcp` are on your `PATH`, or point directly to `.venv/bin/skill-harness-mcp`.

### Claude Code

Register the MCP server:
```bash
claude mcp add skill-harness -- /path/to/skill-harness/.venv/bin/skill-harness-mcp
```
Or add to `~/.claude.json` / `.mcp.json`:
```json
{
  "mcpServers": {
    "skill-harness": {
      "command": "/path/to/skill-harness/.venv/bin/skill-harness-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

### Codex CLI

Add to `~/.codex/config.toml`:
```toml
[mcp_servers.skill-harness]
command = "/path/to/skill-harness/.venv/bin/skill-harness-mcp"
args = ["--transport", "stdio"]
```

### Gemini CLI

Add to `~/.gemini/settings.json`:
```json
{
  "mcpServers": {
    "skill-harness": {
      "command": "/path/to/skill-harness/.venv/bin/skill-harness-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

### Cursor

Add to `~/.cursor/mcp.json` (or `.cursor/mcp.json` in your project):
```json
{
  "mcpServers": {
    "skill-harness": {
      "command": "/path/to/skill-harness/.venv/bin/skill-harness-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

### OpenCode

Add to `opencode.json` (or `~/.config/opencode/opencode.json`):
```json
{
  "mcp": {
    "skill-harness": {
      "type": "local",
      "command": ["/path/to/skill-harness/.venv/bin/skill-harness-mcp", "--transport", "stdio"],
      "enabled": true
    }
  }
}
```

---

## 2. Install the Skill Bundle

Copy or symlink the three skill directories into your harness's skills folder:

- **Claude Code**: `~/.claude/skills/` (or project `.claude/skills/`)
- **Codex CLI**: `~/.agents/skills/` (or `~/.codex/skills/`)
- **Gemini CLI**: `~/.gemini/skills/` (or `~/.agents/skills/`)
- **Cursor**: `~/.cursor/skills/` (or `.cursor/skills/`)
- **OpenCode**: `~/.config/opencode/skills/` (or `.opencode/skills/`)

Example:
```bash
mkdir -p ~/.agents/skills
cp -r skills/skill-regression-testing skills/skill-tdd-harness-bridge skills/golden-prompt-authoring ~/.agents/skills/
```
