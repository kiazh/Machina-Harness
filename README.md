<!-- LOGO PLACEHOLDER: replace with docs/assets/readme/logo.svg -->
<p align="center"><code>[ MACHINA HARNESS LOGO ]</code></p>

<h1 align="center">Machina</h1>

<p align="center">
  A self-hosted agent harness for work that has to survive the turn.
</p>

<p align="center">
  Durable PostgreSQL state · exact reviewed actions · bounded context · terminal workbench
</p>

<p align="center">
  <a href="https://github.com/kiazh/Machina-Harness/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/kiazh/Machina-Harness/ci.yml?branch=main&style=flat-square" alt="CI"></a>
  <a href="https://www.npmjs.com/package/machina-harness"><img src="https://img.shields.io/npm/v/machina-harness?style=flat-square" alt="npm"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT"></a>
</p>

<!-- DEMO PLACEHOLDER: replace with docs/assets/readme/demo.gif -->
<p align="center"><code>[ DEMO GIF / VIDEO PLACEHOLDER ]</code></p>

## Why Machina?

- **Durable by construction.** Sessions, context, memory, approvals, usage, and
  artifacts live in PostgreSQL. A crash or restart resumes state, not a lost
  chat.
- **Reviewed execution.** Policy decides intent; a digest-bound approval and
  one-time execution claim authorize the exact action. A changed file needs
  fresh review.
- **Bounded context.** Each model call gets a fitted projection of live and
  archived history, with omissions disclosed and originals recoverable.
- **A real workbench.** Editor, LSP, Problems, diffs, review findings, live
  agent/shell/tool status, and a terminal-first workflow.

## Install

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash

# Windows
irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex

# Homebrew
brew install kiazh/machina/machina

# npm / Bun
npm install -g machina-harness
```

Then run:

```bash
machina
```

The guided setup asks for:

- **Database:** native PostgreSQL, a Machina Docker container, or an existing URL
- **Model:** provider and model, with an API key or subscription sign-in
- **MCP:** optional connectors; OAuth stays explicit in `/mcp`

It provisions the database, applies the schema, verifies the install, and
prints the next command. `machina doctor` checks health at any time.

## What you get

| Area | Feature |
| --- | --- |
| **Sessions** | Claim-backed turns, resumable transcripts, goals, forks, exports, crash reconciliation |
| **Approvals** | Ordered policy, digest-bound approvals, one-time execution claims, fresh review after edits |
| **Context** | Typed chunks, archive/fold, request gate, omission disclosure, `context_search`/`context_read`, exact artifacts |
| **Compaction** | Auto-compaction at a threshold, LLM summary with deterministic fallback, recent-turn preservation, durable checkpoint |
| **Memory** | Provenance-aware recall, hybrid retrieval, digest, correction/forgetting, personas, bounded RSI |
| **Delegation** | Child sessions, ledger, peer mailbox, team events, per-child usage, deterministic routing across 75 built-in agents |
| **Skills** | Progressive disclosure, deterministic search, schema-v2 metadata, review/approve/revert, repo staging, `skill_learn` |
| **Workbench** | Editor, LSP, Problems, Quick Open, `/attach`, per-prompt diffs, review findings, live status |
| **OpenSpec** | Reviewed plan graph, delta specs, ordered tasks, dependency blocking, evidence, archive |
| **Providers** | Anthropic, OpenAI, OpenRouter, Google, xAI, DeepSeek, Mistral, Groq, Together, OpenCode Go, Kimi, Kiro, Hermes, Ollama, custom and named endpoints |
| **MCP** | Catalog-first remote tools, namespaced calls, stdio/HTTP, optional OAuth, trust and allowlists |
| **Automation** | Interval jobs, heartbeats, UTC cron, scripts, background shell jobs, durable approval pauses |
| **Remote host** | Persistent tmux shell, loopback browser bridge, SSH/Tailscale guidance, explicit consent |
| **Usage** | Provider tokens, cache reads/writes, estimated/unknown calls, accepted completions, budgets, cost per completion |

## Architecture

One turn lifecycle serves the terminal UI, CLI chat, HTTP/SSE, the MCP server,
and ACP. Providers, tools, and surfaces do not get separate agent loops.

- [Turn lifecycle](docs/ARCHITECTURE.md#one-turn)
- [Durable data model](docs/ARCHITECTURE.md#durable-data-model)
- [Context and projection](docs/ARCHITECTURE.md#context-and-projection)
- [Authority and approvals](docs/ARCHITECTURE.md#authority)
- [Delegation and agents](docs/ARCHITECTURE.md#delegation-and-agents)
- [Providers and routing](docs/ARCHITECTURE.md#providers-and-routing)
- [Workbench](docs/ARCHITECTURE.md#workbench)

The diagrams live in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). The full
contracts, tables, and failure semantics are in
[docs/TECHNICAL.md](docs/TECHNICAL.md).

## Documentation

- [Setup](docs/SETUP.md) — guided install, database modes, provider auth, MCP, uninstall
- [Architecture](docs/ARCHITECTURE.md) — diagrams and system design
- [Technical README](docs/TECHNICAL.md) — contracts, tables, failure semantics
- [Command surface](docs/COMMAND_SURFACE.md) — every slash command and alias
- [Agent routing](docs/AGENT_ROUTING.md) — 75 roles, task families, routing matrix
- [Token efficiency](docs/TOKEN_EFFICIENCY.md) — measured first-request results
- [Architecture scorecard](docs/ARCHITECTURE_SCORECARD.md) — measured wins and ceilings
- [Context and memory](docs/CONTEXT_MEMORY_DEEP_DIVE.md) — compaction and retrieval
- [Operations](OPERATIONS.md) — deployment, backup/restore, runbooks
- [Security](SECURITY.md) — threat model, secrets, approvals, reporting
- [Archived visual README](docs/README_FULL.md) — previous long-form README

## Limits

- Model output is still model output. Durability and approval do not make it correct.
- Provider calls receive what you send them; local execution uses your privileges.
- Docker is optional; it is required only for the Docker database backend or container sandbox modes.
- Provider inference, database round trips, and child model calls are external bounds. Measured local wins and hard ceilings are in the [scorecard](docs/ARCHITECTURE_SCORECARD.md).

## Contributing

Report issues at [github.com/kiazh/Machina-Harness/issues](https://github.com/kiazh/Machina-Harness/issues).
See [AGENTS.md](AGENTS.md) for repository rules and [SECURITY.md](SECURITY.md) for
security reporting.

## License

MIT
