<!-- LOGO PLACEHOLDER: replace with docs/assets/readme/logo.svg -->
<p align="center"><code>[ MACHINA HARNESS LOGO ]</code></p>

<h1 align="center">Machina</h1>

<p align="center">
  A self-hosted agent harness for work that has to survive the turn.
</p>

<p align="center">
  Durable PostgreSQL state · exact reviewed actions · bounded context · terminal workbench
</p>

<!-- DEMO PLACEHOLDER: replace with docs/assets/readme/demo.gif -->
<p align="center"><code>[ DEMO GIF / VIDEO PLACEHOLDER ]</code></p>

## Install

One guided setup provisions the database, verifies the schema, and starts the
workbench.

### macOS / Linux

```bash
curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash
```

### Windows

```powershell
irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex
```

### Homebrew

```bash
brew install kiazh/machina/machina
machina
```

### npm

```bash
npm install -g machina-harness
machina
```

npm and Bun start the guided Setup immediately in an interactive terminal.
Set `MACHINA_SKIP_POSTINSTALL=1` to defer it to the first `machina` launch.
Homebrew defers Setup to the first launch. Curl and PowerShell run Setup
automatically and launch the TUI.

The wizard asks for:

- **Database:** native PostgreSQL, a Machina Docker container, or an existing URL
- **Model:** provider, model id, and either an API key or subscription sign-in
- **MCP:** optional connectors; OAuth authorization stays explicit in `/mcp`

It then provisions the database, applies the schema, verifies the install, and
prints the exact next command. `machina doctor` checks health at any time.

## What it is

Machina keeps sessions, context, memory, approvals, usage, and retained
artifacts in PostgreSQL. Every model call gets a bounded projection of that
state. A turn is an owned operation over durable state, not a message in a
chat log.

One turn lifecycle serves the terminal UI, CLI chat, HTTP/SSE, the MCP server,
and ACP. Providers, tools, and surfaces do not get separate agent loops.

## Features

| Area | What Machina gives you |
| --- | --- |
| **Durable sessions** | Claim-backed turns, expiring ownership, resumable transcripts, goals, forks, exports, and crash reconciliation |
| **Reviewed execution** | Ordered policy rules, digest-bound approvals tied to the reviewed revision, one-time execution claims, and fresh review when a file changes |
| **Bounded context** | Typed context chunks, archive/fold history, request-gate fitting, omission disclosure, `context_search`/`context_read`, and recoverable tool artifacts |
| **Compaction** | Auto-compaction at a configurable threshold, LLM summary with a deterministic fallback, recent-turn preservation, and a durable checkpoint |
| **Memory and growth** | Provenance-aware memory, hybrid retrieval, query-conditioned digest, correction/forgetting, optional approval, personas, and bounded RSI |
| **Delegation** | Child sessions with their own turns, a delegation ledger, peer mailbox, team events, per-child usage, and deterministic auto-routing across 75 built-in agents |
| **Skills** | Progressive disclosure, deterministic search, schema-v2 routing metadata, review/approve/revert, repo staging with digest-bound activation, and single-source `skill_learn` |
| **Workbench** | Editor, language servers, Problems, Quick Open, selection attachment, per-prompt diffs, review findings, and live session/agent/shell/tool status |
| **OpenSpec** | Reviewed plan graph, delta specs, ordered tasks, dependency blocking, completion evidence, and archive |
| **Providers** | Anthropic, OpenAI, OpenRouter, Google, xAI/Grok, DeepSeek, Mistral, Groq, Together, OpenCode Go, Kimi, Kiro, Hermes, Ollama, custom endpoints, and user-added OpenAI-compatible providers |
| **MCP** | Catalog-first remote tools, namespaced calls, stdio or HTTP servers, optional OAuth, and trust/allowlist controls |
| **Automation** | Interval jobs, heartbeats, UTC cron, scripts, background shell jobs, and durable approval pauses |
| **Remote host** | A persistent tmux shell with a loopback browser bridge, SSH/Tailscale guidance, and explicit human consent for host-level changes |
| **Usage and cost** | Provider tokens, cache reads/writes, estimated/unknown calls, accepted completions, budgets, and cost per accepted completion |

## How it works

### One turn

`TurnLifecycle` claims the session, renews ownership, attaches the agent, and
runs `TurnEngine`. Context is prepared and persisted before the first provider
call. The agent loop fits each request, executes tools through the broker, and
settles context, usage, and artifacts before releasing the matching claim.

```mermaid
flowchart LR
  C[Transport] --> L[TurnLifecycle claim/renew]
  L --> E[TurnEngine]
  E --> G[Request gate]
  G --> M[Model provider]
  M --> T[Tool batch + broker]
  T --> E
  E --> DB[(PostgreSQL: context, approvals, usage, artifacts)]
```

Claims live in `sessions.claim_owner / claim_kind / claim_expires_at`. Release
matches the owner token, so a stale worker cannot clear a successor's claim.
Approval waits do not hold a database transaction; headless turns can pause on
a durable approval and resume the exact reviewed action with a fresh claim.

### Durable data model

| Group | Representative tables | Purpose |
| --- | --- | --- |
| Sessions and context | `sessions`, `context_chunks`, `context_archive` | Business state, claims, live and archived context |
| Memory and learning | `memories`, `memory_edges`, `memory_provenance`, `learning_reviews` | Provenance, corrections, persona facts, review graph |
| Authority | `permission_grants`, `permission_approvals`, `agent_messages` | Grants, one-shot approvals, delegation ledger |
| Work and evidence | `tool_artifacts`, `llm_usage`, `audit_events`, `jobs`, `plan_changes` | Exact retained output, usage, audit, scheduled work, plans |
| Delegation | `delegation_peer_messages`, `delegation_team_events` | Peer mailbox and append-only team mesh |

`machina init` applies additive, transactional schema migrations. There are no
destructive reverse migrations; rollback is backup restore.

### Context and projection

History is stored as typed chunks and archived chunks. Before every provider
call, the request gate fits messages and tool schemas to the effective window,
protects required material, and discloses omissions. Continuity folding can
leave older turns outside the active window; scoped retrieval searches them and
returns the original excerpt. Oversized tool output is retained exactly before
a reduced view is published.

### Authority

A model's tool calls are planned and validated as one batch, started in request
order, and executed with bounded concurrency. The broker evaluates the canonical
action and its declared effects before execution. Review-required actions
produce durable approvals; interactive drivers wait, headless drivers pause and
resume. Approval digests bind to the reviewed revision.

### Delegation and agents

Delegated workers get their own session, turn claim, and usage ledger. The
parent keeps `agent_messages`, team events, and per-child token counts. Auto
routing is deterministic and token-free: task families plus curated specialist
triggers score the built-in roster, with core roles winning ties. See
[AGENT_ROUTING.md](docs/AGENT_ROUTING.md).

### Providers and routing

Multi-model routing ranks planner/supervisor/worker roles by credentials,
capability, cost, and quota. Single Model keeps one route; Multi Auto keeps the
session model as the anchor and picks per role. `/route` explains a route
without a model call. Prompt caching is on for capability-verified profiles;
unknown providers remain unmarked. Usage records provider tokens, cache
categories, estimated/unknown calls, and accepted completions separately.

### Workbench

The terminal UI includes an editor, language servers, Problems, Quick Open,
selection attachment, per-prompt diffs, review findings, and live
session/agent/shell/tool status. A visible pane grants no edit, command, or file
permission; unsaved content is shared only through `/attach`.

## Documentation

| Document | What it covers |
| --- | --- |
| [Setup](docs/SETUP.md) | Guided install, database modes, provider auth, MCP connectors, uninstall |
| [Technical README](docs/TECHNICAL.md) | Full contracts, tables, failure semantics, and architecture |
| [Command surface](docs/COMMAND_SURFACE.md) | Every TUI slash command, aliases, and option help |
| [Agent routing](docs/AGENT_ROUTING.md) | All 75 built-in roles, task families, routing matrix, token cost |
| [Token efficiency](docs/TOKEN_EFFICIENCY.md) | Measured first-request and prompt results |
| [Architecture scorecard](docs/ARCHITECTURE_SCORECARD.md) | What improved, measured ceilings, and open work |
| [Context and memory](docs/CONTEXT_MEMORY_DEEP_DIVE.md) | Compaction, archive/fold, retrieval, and the billion-context comparison |
| [Operations](OPERATIONS.md) | Deployment, backup/restore, and runbooks |
| [Security](SECURITY.md) | Threat model, secrets, approvals, and reporting |
| [Archived visual README](docs/README_FULL.md) | The previous long-form README |

## Limits

- Model output is still model output. Durability and approval do not make it
  correct.
- Provider calls receive what you send them; local execution uses your
  privileges.
- Docker is optional. It is required only for the Docker database backend or
  container sandbox modes.
- A blanket “50% faster everywhere” claim would be false: provider inference,
  database round trips, and child model calls are external bounds. The measured
  local wins and hard ceilings are in the
  [scorecard](docs/ARCHITECTURE_SCORECARD.md).
