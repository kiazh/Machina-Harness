# Machina 2.5.2

Guided install and uninstall, automatic npm Setup, full-roster agent routing,
a deep prompt-safety pass, and a concise technical README.

## Install

```bash
npm install -g machina-harness
machina
```

Interactive npm installs now run the guided Setup immediately. Homebrew and
headless installs start Setup on the first `machina` launch. Curl and
PowerShell installers run it automatically.

## Highlights

- **Guided setup** with arrow-key menus for database, provider, and
  authentication. Choose native PostgreSQL, a Machina Docker container, or an
  existing URL; Setup provisions and verifies the schema.
- **Guided uninstall** with an inventory and `everything` / `choose` / `cancel`
  modes. `everything` requires typing `DELETE`; data and the source checkout
  stay kept by default. Piped callers keep the historical per-item prompts.
- **npm postinstall** runs the guided Setup in an interactive terminal;
  `MACHINA_SKIP_POSTINSTALL=1` defers it. Headless installs print one command
  and succeed.
- **75-agent routing**: all 71 bundled specialists have curated task-family and
  trigger metadata; `delegate(auto)` also scores registered YAML agents that
  declare `task_families`.
- **Muse Ember 1.1 Free** in the OpenCode Go catalog, including high/xhigh/max
  effort variants.
- **First-class config and skill tools**: `config_get`/`config_set` for
  validated non-secret settings, and `skill_learn` for one skill file or URL
  with schema-v2 metadata generation. Repo links use the digest-bound
  `repo_stage` → `repo_activate` flow.
- **Turn throughput**: the turn summary now shows average `tok/s` beside total
  tokens.
- **README rewrite**: placeholders for logo/demo, guided install, feature and
  selling table, condensed architecture, and documentation index. The previous
  long-form README is archived at `docs/README_FULL.md`.

## Prompt-safety pass

Applied the high-confidence findings from the 71-agent audit:

- Redacted secret output and pinned `PROJECT_DIR` in `opensource-sanitizer`;
  added `Write` for its report and corrected the read-only wording.
- Added measured-values-only reporting to `performance-optimizer`; removed
  `npx` fetches, placeholder production URLs, interactive profilers, and
  executable DDL.
- Fixed Vue/Flutter/Nuxt/ESLint guidance, duplicate rules, and invalid flags.
- Replaced impossible cross-agent handoffs with “report; parent may delegate.”
- Fixed `spec-miner` metadata contradictions and template placeholders.
- Added an adapter-level “unavailable artifact” disclosure and a
  local-binaries-only/no-fetch rule for bundled roles.

## Measured

- First request: **2,101 tokens** (system 1,137 · tools 857 · messages 28 ·
  envelope 79), **9 tools**; baseline 4,226 (**−50.28%**).
- OpenCode same task: **6,361 tokens / 12 tools**; Machina is **4,260 smaller**.
- Resident prefix: **999 tokens**.
- Python: **1,962 passed, 118 skipped**. UI: **1,482 passed, 6 skipped**.
- Architecture ratchet and token-budget gates clean.

## Notes

- Docker is optional: it is required only for the Docker database backend or
  container sandbox modes.
- Provider inference, database round trips, and child model calls are external
  latency bounds; local measured wins and ceilings are in
  `docs/ARCHITECTURE_SCORECARD.md`.
- Upgrade with the same install command. Existing `.env`, database, memory, and
  sessions are preserved.
