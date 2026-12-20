# Machina Context OS — Agent Plugin

This directory is a complete Agent Plugins 1.1.0 package:

- `plugin.json` — closed portable manifest (1.1.0 schema).
- `skills/context-os/SKILL.md` — Agent Skill describing when and how to use the tools.
- `mcp.json` — portable stdio MCP server configuration (`machina.context_os.server`).
- `hooks.json` — portable 1.1 `SessionStart` hook that injects bounded guidance.
- `scripts/context-os-mcp` — single-token stdio launcher (finds a Python with Machina installed).
- `hooks/session-start` — portable hook handler (outputs one JSON object, never reads config).
- `.claude-plugin/plugin.json` and `.mcp.json` — Claude Code-native compatibility shims so the
  same unmodified directory also loads through Claude Code's plugin loader.

## Requirements

Python 3.11+ with Machina installed (`pip install .` from the repository, or a checkout's `.venv`).
The launcher checks `MACHINA_CONTEXT_OS_PYTHON`, `VIRTUAL_ENV`, a nearby checkout `.venv`, and
`python3`/`python`. No provider key, network access, PostgreSQL, or Docker is needed.

## Install

```bash
machina context-os plugin validate machina/context_os/agent_plugins/v1_1_0
machina context-os plugin install --target ~/.local/share/machina-context-os/plugin
```

The store defaults to `${PLUGIN_DATA}/store/context_os.sqlite3` (the client-managed per-plugin
data directory) with project/session `local`/`default`. Set `MACHINA_CONTEXT_OS_PROJECT` /
`MACHINA_CONTEXT_OS_SESSION` in the client environment to change the local defaults. For an
HTTP server scoped by bearer tokens, see `docs/CONTEXT_OS.md`.

## Client compatibility

- **Agent Plugins 1.1 clients**: load `plugin.json` + `skills/` + `mcp.json` + `hooks.json` directly.
- **Agent Plugins 1.0 clients (e.g. Codex 0.173–0.179)**: use the `v1_0_0` package sibling, which
  targets the 1.0.0 schema identifiers and omits `hooks.json`.
- **Claude Code**: load the directory with `--plugin-dir`; the native `.claude-plugin/plugin.json`,
  `.mcp.json` (expanding `${CLAUDE_PLUGIN_ROOT}`/`${CLAUDE_PLUGIN_DATA}`), and `skills/` are
  already present. Claude Code does not read the portable `plugin.json`/`mcp.json`/`hooks.json`.
- **OpenCode**: OpenCode's plugin API loads JavaScript/TypeScript modules; use its MCP config
  (`mcp` entry with command `./scripts/context-os-mcp`, args `["--transport","stdio"]`, env
  `MACHINA_CONTEXT_OS_STORE=${PLUGIN_DATA}/store/context_os.sqlite3`) and point its Agent Skills
  discovery at `skills/context-os/SKILL.md`.

All content is local-first and stateless per MCP request; the store is the only state.
