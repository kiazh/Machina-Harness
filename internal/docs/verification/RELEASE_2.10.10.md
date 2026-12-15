# Machina 2.10.10

Self-configuration now routes deterministically instead of paying the full
provider/MCP/skill instructions on every normal turn.

## What changed

- Added a deterministic `self-config` playbook. It is selected only when a
  prompt is a configuration action plus a Machina noun (provider, model, MCP,
  skill, theme, settings, config, connector, harness, key) **and** is not
  code/project work. Examples: “add qwen-home provider”, “change the theme”,
  “add an MCP server”, “install a skill”.
- The playbook carries the detailed Machina paths and commands:
  `/provider add` or `machina providers add` → `~/.machina/providers.json` +
  `MACHINA_PROVIDER_<NAME>_API_KEY` in `~/.machina/.env`; `/models`;
  `config_get`/`config_set` or `/settings`; `/keys` or `machina auth`;
  `mcp_connect`/`/mcp`; `skill_learn`/`repo_stage`/`repo_activate`/`/skills`;
  verify with `machina providers list|models`, `mcp_list`, `skill_list`, or
  `harness_status`.
- It explicitly forbids editing `~/.config/opencode/opencode.json`, Codex, or
  Hermes configs for a Machina change unless the user asks to change that
  harness, and requires giving the user exact steps when a secret or UI
  overlay is needed.
- The always-on prompt keeps only a short identity/target guard; the command
  list is no longer repeated every turn. The routing hint includes Machina
  config/MCP/skill tools only for matched requests and excludes code-edit
  tools from config-only routes.
- Updated the canonical self-model, `docs/SELF_MODEL.md`, playbook inventory,
  capability catalog, and token budget.

## Token usage

- `core_system_prompt`: 888 → 948 tokens
- `capability_compact`: 118 → 138 tokens
- **Resident per-turn prefix**: 1,006 → **1,086 tokens** (+80)
- `playbook_self_config`: 256 tokens, **only when routed**
- `capability_catalog_all`: 4,483 tokens, only when requested
- Deep self-brief remains within its 34,000-character budget

## Verification

- Focused prompt/self-model/catalog/playbook/routing tests: **87 passed**
- Ruff format/check and architecture ratchet clean
- UI unchanged since 2.10.8
- Release artifacts rebuilt reproducibly:
  - `machina-harness-2.10.10.tgz`:
    `6c304aaa209494adfe6b62cb2b25bde9d56f09066a2f5dc78b9b65d4804706de`
  - `machina-setup-source-2.10.10.tar.gz`:
    `c55691512d73e1f734aa4318549f76d98cd3d33e8e9f3aef8895ef4a5fe68f0d`

## Install

```bash
npm install -g machina-harness@latest
machina
```
