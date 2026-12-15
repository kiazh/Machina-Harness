# Machina 2.10.9

Self-configuration awareness: the agent now knows it runs inside Machina and
keeps its own settings, providers, MCP servers, and skills in Machina rather
than editing another harness's config.

## What changed

- **Always-on identity and target guidance.** The default system prompt now
  states: you run inside Machina, not OpenCode/Codex/Hermes; Machina config
  lives under `~/.machina` (config.yaml, providers.json, .env, mcp.json); use
  Machina's own tools/commands; edit another harness's config only when the
  user explicitly asks to change that harness; give exact Machina steps when
  a secret or UI overlay is needed.
- **Compact capability context** repeats the target rule on ordinary turns
  (including custom personas): Machina's own settings/providers/MCP/skills
  are changed with `config_get`/`config_set`, `mcp_connect`,
  `skill_learn`/`repo_stage`, `/provider /settings /mcp /skills`, or the
  `machina` CLI — never another harness's config unless asked.
- **Provider workflow recorded in the self-model.** New `add_provider`
  recipe: use `/provider add` or `machina providers add NAME BASE_URL`
  (writes `~/.machina/providers.json` and stores the key in
  `~/.machina/.env` as `MACHINA_PROVIDER_<NAME>_API_KEY`), then choose a
  model via `/models` or `machina config-set model <id> --persist`. It
  explicitly forbids editing `~/.config/opencode/opencode.json` (or
  Codex/Hermes configs) for a Machina provider request.
- **Expanded self-model sections** for models/providers, skills, MCP,
  harnesses, self-change, and configuration storage so ordinary and
  self-knowledge answers point at the right Machina paths/commands.
- **Token budget deliberately re-baselined** (documented in
  `docs/platform/TOKEN_BUDGET.md`): `core_system_prompt` 888 → 976,
  `capability_compact` 118 → 170, `capability_catalog_all` 4263 → 4483;
  resident prefix 1,146 tokens. The deep self-brief stays within its
  34,000-character budget.

## Verification

- Python: 164 focused prompt/self-model/catalog/routing/playbook tests
  passed; Ruff format/check clean; self-model Markdown current; architecture
  ratchet clean.
- UI unchanged since 2.10.8 (1511 passed, 6 skipped).
- Release artifacts rebuilt reproducibly:
  - `machina-harness-2.10.9.tgz`:
    `fa480c74a5fc294481953919c6c9009ffa9f8a4f263fb54976ec9b2e9d3ac789`
  - `machina-setup-source-2.10.9.tar.gz`:
    `25480d902674176efe6366818528993ef5c4f5426ef6121b15370f47fdbbb5d1`

## Install

```bash
npm install -g machina-harness@latest
machina
```
