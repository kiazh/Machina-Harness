<!-- LOGO PLACEHOLDER: replace with docs/assets/readme/logo.svg -->
<p align="center"><code>[ MACHINA HARNESS LOGO ]</code></p>

<h1 align="center">Machina</h1>

<p align="center">
  The all-in-one agent harness that keeps the work after the turn.
</p>

<p align="center">
  Durable PostgreSQL state · digest-bound approvals · 75 routed specialists · terminal workbench
</p>

<p align="center">
  <a href="https://github.com/kiazh/Machina-Harness/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/kiazh/Machina-Harness/ci.yml?branch=main&style=flat-square" alt="CI"></a>
  <a href="https://www.npmjs.com/package/machina-harness"><img src="https://img.shields.io/npm/v/machina-harness?style=flat-square" alt="npm"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT"></a>
</p>

<!-- DEMO PLACEHOLDER: replace with docs/assets/readme/demo.gif -->
<p align="center"><code>[ DEMO GIF / VIDEO PLACEHOLDER ]</code></p>

## Why Machina?

Most harnesses optimize the prompt. Machina optimizes the **whole turn**.

- **The turn survives.** Sessions, context, memory, approvals, usage, and
  artifacts are PostgreSQL state, not a chat file. Crash, restart, or unload a
  session: the claim, transcript, and evidence are still there.
- **The exact action is reviewed.** Policy decides intent; a digest-bound
  approval and one-time execution claim authorize the exact revision. Change
  the file and the approval is stale — by design.
- **Context is managed, not hoped for.** Live and archived history, a request
  gate, omitted-evidence disclosure, `context_search` / `context_read`,
  compaction checkpoints, and exact retained tool output.
- **One terminal, the whole workbench.** Editor, LSP, Problems, Quick Open,
  per-prompt diffs, review findings, agents, jobs, MCP, and live status. No
  second app, no separate state store, no glue scripts.

## One tool, not a stack

| What teams otherwise assemble | Machina |
| --- | --- |
| Session file + vector DB + memory service | PostgreSQL sessions, context, memory, approvals, usage |
| Per-call confirmation or tool allowlists | Ordered policy + digest-bound approval + execution claim |
| Provider thread or best-effort summary | Archive/fold + request gate + recoverable context |
| A subagent script and a manual roster | 75 built-in specialists + deterministic auto-routing |
| Editor, LSP, diffs, and review in another app | Editor, LSP, Problems, diffs, review in the same TUI |
| Skill folders copied by hand | Digest-bound repo staging + schema-v2 routing metadata |
| MCP client + plugin runner + secrets store | Catalog-first MCP, out-of-process plugins, `/keys` |
| One model for everything | Planner/supervisor/worker routing with cost and quota awareness |
| Local-only chat | Optional persistent remote host with SSH/browser access |

## Token efficiency, measured

Same task, same mock provider, first request only:

| Harness | Input tokens | Tools |
| ---: | ---: | ---: |
| Machina | **2,101** | 9 |
| OpenCode | **6,361** | 12 |

Machina is **3.0× smaller** on that first request — and the same harness went
from **4,226 → 2,101 tokens (−50.28%)** during this optimization pass. Resident
prefix: **999 tokens**. Full method and caveats:
[Token efficiency](docs/TOKEN_EFFICIENCY.md) ·
[Head-to-head](docs/platform/HEAD_TO_HEAD.md).

This is input size, not a model-quality claim.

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

Guided setup asks for:

- **Database:** native PostgreSQL, a Machina Docker container, or an existing URL
- **Model:** provider and model, with an API key or subscription sign-in
- **MCP:** optional connectors; OAuth stays explicit in `/mcp`

It provisions the database, applies the schema, verifies the install, and
prints the next command. `machina doctor` checks health at any time.

## Everything in one harness

| Area | What you get |
| --- | --- |
| **Durable turns** | Claim-backed sessions, expiring ownership, resumable transcripts, goals, forks, exports, crash reconciliation |
| **Reviewed execution** | Ordered policy, digest-bound approvals, one-time execution claims, fresh review after edits |
| **Context engine** | Typed chunks, archive/fold, request fitting, omission disclosure, `context_search`/`context_read`, exact artifacts |
| **Compaction** | Auto-compaction threshold, LLM summary with deterministic fallback, recent-turn preservation, durable checkpoint |
| **Memory** | Provenance-aware recall, hybrid retrieval, query digest, correction/forgetting, personas, bounded RSI |
| **Agents** | 75 built-in roles, deterministic auto-routing, custom YAML agents, child sessions, ledger, peer mailbox, team events |
| **Skills** | Progressive disclosure, deterministic search, schema-v2 metadata, review/approve/revert, repo staging, `skill_learn` |
| **Workbench** | Editor, LSP, Problems, Quick Open, `/attach`, per-prompt diffs, review findings, live session/agent/shell/tool status |
| **OpenSpec** | Reviewed plan graph, delta specs, ordered tasks, dependency blocking, evidence, archive |
| **Providers** | Anthropic, OpenAI, OpenRouter, Google, xAI, DeepSeek, Mistral, Groq, Together, OpenCode Go, Kimi, Kiro, Hermes, Ollama, custom and named endpoints |
| **MCP** | Catalog-first remote tools, namespaced calls, stdio/HTTP, optional OAuth, trust and allowlists |
| **Automation** | Interval jobs, heartbeats, UTC cron, scripts, background shell jobs, durable approval pauses |
| **Remote host** | Persistent tmux shell, loopback browser bridge, SSH/Tailscale guidance, explicit consent |
| **Usage** | Provider tokens, cache reads/writes, estimated/unknown calls, accepted completions, budgets, cost per completion |
| **Safety** | Secret redaction, SSRF-safe fetch, approval revalidation, plugin capability manifests, workspace boundaries |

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

Diagrams live in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Full contracts,
tables, and failure semantics are in [docs/TECHNICAL.md](docs/TECHNICAL.md).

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
- The token comparison is first-request input size, not a quality or total-cost ranking.
- Provider inference, database round trips, and child model calls are external bounds. Local wins and hard ceilings are in the [scorecard](docs/ARCHITECTURE_SCORECARD.md).

## Contributing

Report issues at [github.com/kiazh/Machina-Harness/issues](https://github.com/kiazh/Machina-Harness/issues).
See [AGENTS.md](AGENTS.md) for repository rules and [SECURITY.md](SECURITY.md) for
security reporting.

## License

MIT
