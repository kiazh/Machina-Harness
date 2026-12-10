<!-- LOGO PLACEHOLDER: replace with docs/assets/readme/logo.svg -->
<p align="center"><code>[ MACHINA HARNESS LOGO ]</code></p>

<h1 align="center">Machina</h1>

<h3 align="center">Built for agent work that has to survive the turn.</h3>

<p align="center">
  Machina is a terminal coding-agent harness with durable turns, exact
  approvals, recoverable context, and deterministic routing. It plans,
  implements, tests, and reviews before a turn is allowed to finish.
</p>

<p align="center">
  PostgreSQL state · digest-bound approvals · fenced turn ownership ·
  terminal workbench
</p>

<p align="center">
  <a href="https://github.com/kiazh/Machina-Harness/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/kiazh/Machina-Harness/ci.yml?branch=main&style=flat-square" alt="CI"></a>
  <a href="https://www.npmjs.com/package/machina-harness"><img src="https://img.shields.io/npm/v/machina-harness?style=flat-square" alt="npm"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT"></a>
</p>

<!-- DEMO PLACEHOLDER: replace with docs/assets/readme/demo.gif -->
<p align="center"><code>[ DEMO GIF / VIDEO PLACEHOLDER ]</code></p>

## Install

macOS or Linux:

```bash
curl -fsSL [https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh](https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh) | bash
```

Windows PowerShell:

```powershell
irm [https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1](https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1) | iex
```

Homebrew:

```bash
brew install kiazh/machina/machina
```

npm or Bun:

```bash
npm install -g machina-harness
```

Then run:

```bash
machina
```

Setup asks for your database, model provider, and optional MCP connectors. It
provisions PostgreSQL, applies the schema, verifies the install, and launches
the workbench. Run `machina doctor` at any time to check health.

## Why Machina

Most coding agents persist the chat. Machina persists the turn.

That sounds like an implementation detail until something goes wrong: the
process dies during an approval, the session unloads, the file changes after
review, or the context window rolls over. In a chat-first harness, the
transcript survives but the exact reviewed action may not.

Machina makes three things durable:

- **The turn is an owned operation.** A fenced claim gives one worker ownership, and a crash leaves committed state plus an expiring claim that another turn can safely take over.
- **The approval is an execution claim.** A digest binds the command, arguments, targets, working directory, network declarations, file revision, and workspace identity. One claim authorizes one execution.
- **The context is a projection, not just a summary.** Every provider call gets a fitted view, protected material is disclosed when omitted, and folded history remains searchable and recoverable.

Those three mechanisms are the difference between an agent that looks reliable
and one that can resume, audit, and defend what it did.

## The three outliers

### 1. A turn is an owned operation

Sessions, context chunks, memory, approvals, usage, goals, and retained
artifacts are PostgreSQL rows. A turn holds a fenced claim in
`sessions.claim_owner`, `claim_kind`, and `claim_expires_at`.

A crash leaves committed state and an expiring claim. Another turn can safely
take over. Approval waits do not hold a database transaction. Headless turns
can pause on a durable approval and resume the exact reviewed action with a
fresh claim.

This is why a restart can resume a turn, why an approval can survive a pause,
and why usage can be audited after the process is gone.

### 2. Approval is an execution claim, not a tool-name rule

Ordered policy rules decide intent. They do not authorize execution by
themselves. A digest binds the operation, mode, capabilities, targets,
arguments or shell payload, working directory, network declarations, content
digest, workspace identity, and applicable file base revision.

A separate one-time claim authorizes exactly one execution and is revalidated
against the live proposal. If the file changes after you approve it, the old
approval dies. The reviewed action is the action that runs.

### 3. Context is projected, not just summarized

Before every provider call, the request gate fits messages and tool schemas to
the effective window, protects required material, and discloses omissions.

Older turns can be folded or archived without losing recall. `context_search`
finds the original excerpt, and `context_read` restores it. Oversized tool
output is stored exactly before a reduced view is published. If protected
material cannot fit, the request is refused rather than silently truncated.

The model gets a fitted view. The original evidence remains recoverable.

## What else is rare in a chat-first harness

### Durable artifacts with authorized recovery

Oversized tool results are stored verbatim before any lossy view is published.
`artifact_read` pages through the original with the true total,
`artifact_search` finds literal substrings with positions, and
`artifact_describe` returns metadata.

Every access is re-authorized against the delegation tree. A session can read
artifacts from its ancestors and descendants, never unrelated sessions.
Quotas refuse new stores; they never evict live evidence.

### Deterministic skill and agent routing

Skill and agent selection costs zero provider tokens.

- **Task families.** Prompts normalize into canonical families. No embedding call, no routing model.
- **Skill index.** Skills carry aliases, triggers, task families, capabilities, stacks, exclusions, and stages.
- **Stage-aware loading.** The harness emits a bounded pointer; `skill_read` loads the body only when needed.
- **Agent routing.** `delegate(agent="auto")` scores 75 built-in agents with 71 curated specialist routes and about 500 trigger phrases.
- **Measured cost.** Auto-routing takes about 219 microseconds warm, with a 34/34 labeled routing matrix and zero provider tokens.

### Seventy-five specialists with durable ownership

Four core roles plus 71 bundled specialists. Each delegated worker gets its own
session, turn claim, and usage ledger. The parent keeps `agent_messages`, team
events, and per-child token counts.

Routing covers React builds, security review, accessibility, Django migrations,
RAG pipelines, network troubleshooting, documentation, test coverage, and more.
Ambiguous tasks fall back to a core role instead of inventing a specialist.

### Memory with provenance, not a second summary

- Durable facts, preferences, decisions, events, and transient records.
- Importance, decay, access tracking, and consolidation.
- Entity and time graph with provenance edges.
- Duplicate detection and redaction.
- Optional approval queue before a write is trusted.
- Hybrid retrieval and a bounded memory digest.
- Correction, forgetting, and persona memories.

Memory is queryable and provenance-bearing. It survives sessions and model
changes.

### RAG in the same database

- Structure-aware document chunking.
- Embeddings in PostgreSQL via `pgvector`.
- Hybrid dense and sparse retrieval with reranking.
- Query-conditioned context, citations, and provenance.
- `search_documents` for indexed documents; `context_search` for chat history.
- Retrieval-quality checks in the RAG module.

No external vector service. No pasted document pretending to be retrieval.

### Usage accounting that separates cost from accepted work

The usage ledger records provider tokens, cache reads and writes, estimated and
unknown calls, model purpose, session ancestry, and cost.

It also reports `acceptedCompletions`, `knownCostUsd`, `unknownCostCalls`, and
`costPerAcceptedCompletionUsd`. Failed calls, retries, summaries, reranks, and
consolidation calls count toward cost. Only natural completions count as
accepted.

### Plugins that run out of process

Plugins use a bounded stdio JSON-RPC host with manifest capabilities, an
allowlisted environment, no provider keys or OAuth tokens, and approval-gated
tool calls. Python and TypeScript SDKs are included.

This is isolation, not an OS sandbox. Plugins still run as the user.

### OpenSpec with reviewed plans

A reviewed plan graph, delta specs, ordered tasks, dependency blocking,
evidence, and archive. The plan layer is confirmation-bound; it is not an
autonomous runner.

## How a turn works

1. **Route.** Infer the task class and families: bug fix, feature, refactor, performance, review, research, design, web, or complex delivery.
2. **Plan and inspect.** Load the matching playbook and skill pointer. Inspect the repository and its conventions before editing.
3. **Implement.** Use the normal tool loop. Post-edit syntax checks catch broken Python, JSON, and TOML immediately.
4. **Verify.** Run the project's tests, build, or typecheck. A change is not "done" because the model says so.
5. **Review.** Inspect the diff, review findings, and evidence. File changes invalidate an old approval.
6. **Delegate when useful.** Hand a scoped task to a specialist, or fan out independent work, with a child session and a token ledger.

The same lifecycle serves the TUI, CLI chat, HTTP/SSE, MCP, and ACP. There is
no second agent loop with different rules.

## Why Machina over OpenCode

Machina is not proven better than OpenCode overall. The honest split is
specific:

| Need | Better fit |
| --- | --- |
| Turns that survive crashes, restarts, and unloaded sessions | **Machina** |
| Approvals bound to the exact command, arguments, and file revision | **Machina** |
| Durable memory, provenance, graph retrieval, and hybrid RAG | **Machina** |
| Multi-agent ownership, child ledgers, and auditability | **Machina** |
| Out-of-process plugins with a scrubbed environment | **Machina** |
| Ordered policy rules with fail-closed execution authority | **Machina** |
| Broad plugin ecosystem and third-party extensions | **OpenCode** |
| Native-provider compaction checkpoints | **OpenCode** |
| Uniform workspace, VCS, and PTY API breadth | **OpenCode** |
| Zero-ops install with no database | **OpenCode** |

Pick Machina when the work is long, headless, reviewed, or parallel. Pick
OpenCode when you want a single binary with no database and the broadest plugin
surface.

## Measured token use

Same task, same workspace, same mock provider, first request only:

| Harness | Input tokens | Tools |
| ---: | ---: | ---: |
| Machina | **2,101** | 9 |
| OpenCode | **6,361** | 12 |

Machina's first request is 4,260 tokens smaller on this fixed task. The same
harness went from 4,226 to 2,101 input tokens, a 50.28% reduction, with a
999-token resident prefix.

This is first-request input size. It is not a model-quality, task-success,
latency, or total-cost ranking. Method:
[Token efficiency](docs/TOKEN_EFFICIENCY.md) and
[Head-to-head](docs/platform/HEAD_TO_HEAD.md).

## What usually goes wrong

| The usual problem | What Machina does instead |
| --- | --- |
| The agent says "done" without running anything | Runs tests, build, or typecheck and reviews the diff before the turn can finish |
| You approve one thing, a different thing runs | Binds approval to a digest, claims execution once, and revalidates before running |
| A restart or compaction loses the thread | Stores sessions, claims, context, and artifacts in PostgreSQL so the turn can resume |
| The harness spends tokens choosing a skill or agent | Routes by task family, triggers, and metadata with no routing model |
| Subagents are hand-wired and hard to track | Routes to 75 specialists with child sessions, a ledger, and per-child usage |
| Editing, testing, and review live in different tools | Keeps editor, LSP, Problems, diffs, and review findings in the terminal |

## Setup details

Guided setup asks for:

- **Database:** native PostgreSQL, a Machina Docker container, or an existing URL
- **Model:** provider and model, with an API key or subscription sign-in
- **MCP:** optional hosted connectors; OAuth stays explicit in `/mcp`

It provisions the database, applies the schema, verifies the install, and
prints the next command. `machina doctor` checks health at any time.

## Capabilities

| Area | What you get |
| --- | --- |
| **Turns** | Claim-backed sessions, resumable transcripts, goals, forks, exports, crash reconciliation |
| **Approvals** | Ordered policy, digest-bound approvals, one-time claims, revalidation, fresh review after edits |
| **Context** | Typed chunks, archive and fold, request fitting, omission disclosure, exact artifacts, `context_search` and `context_read` |
| **Compaction** | Threshold compaction, LLM summary with deterministic fallback, recent-turn preservation, durable checkpoint |
| **Memory** | Provenance-aware recall, hybrid retrieval, digest, correction and forgetting, personas, bounded RSI |
| **Agents** | 75 roles, 71 curated specialist routes, custom YAML agents, child sessions, ledger, peer mailbox, team events |
| **Skills** | Deterministic search, schema-v2 metadata, stage-aware pointers, review and approve and revert, repo staging, `skill_learn` |
| **Workbench** | Starts chat-only; opening a file reveals the split editor. Editor, LSP, Problems, Quick Open, `/attach`, per-prompt diffs, review findings, live status |
| **OpenSpec** | Reviewed plan graph, delta specs, ordered tasks, dependency blocking, evidence, archive |
| **Providers** | Anthropic, OpenAI, OpenRouter, Google, xAI, DeepSeek, Mistral, Groq, Together, OpenCode Go, Kimi, Kiro, Hermes, Ollama, custom and named endpoints |
| **MCP** | 20+ hosted presets including Google Workspace, Notion, Linear, Atlassian, Supabase, Neon, Sentry, Cloudflare, Stripe, Figma, and Canva; namespaced calls, stdio and HTTP, OAuth, trust and allowlists |
| **Automation** | Interval jobs, heartbeats, UTC cron, scripts, background shell jobs, approval pauses |
| **Remote host** | Persistent tmux shell, loopback browser bridge, SSH and Tailscale guidance, explicit consent |
| **Usage** | Provider tokens, cache reads and writes, estimated and unknown calls, accepted completions, budgets, cost per completion |

## Architecture

- [Turn lifecycle](docs/ARCHITECTURE.md#one-turn)
- [Durable data model](docs/ARCHITECTURE.md#durable-data-model)
- [Context and projection](docs/ARCHITECTURE.md#context-and-projection)
- [Authority and approvals](docs/ARCHITECTURE.md#authority)
- [Delegation and agents](docs/ARCHITECTURE.md#delegation-and-agents)
- [Providers and routing](docs/ARCHITECTURE.md#providers-and-routing)
- [Workbench](docs/ARCHITECTURE.md#workbench)

Diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
Full contracts and failure semantics: [docs/TECHNICAL.md](docs/TECHNICAL.md).

## Documentation

- [Setup](docs/SETUP.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Technical README](docs/TECHNICAL.md)
- [Command surface](docs/COMMAND_SURFACE.md)
- [Agent routing](docs/AGENT_ROUTING.md)
- [Token efficiency](docs/TOKEN_EFFICIENCY.md)
- [Architecture scorecard](docs/ARCHITECTURE_SCORECARD.md)
- [Context and memory](docs/CONTEXT_MEMORY_DEEP_DIVE.md)
- [OpenCode comparison](docs/platform/OPENCODE-COMPARISON.md)
- [Operations](OPERATIONS.md)
- [Security](SECURITY.md)
- [Archived README](docs/README_FULL.md)

## Limits

- The model still writes the code. The harness improves context, procedure, verification, and review; it does not guarantee correctness.
- Provider calls receive what you send them; local execution uses your privileges.
- Docker is optional. It is required only for the Docker database backend or container sandbox modes.
- Plugins are isolated out of process with a scrubbed environment, not sandboxed by the OS.
- Provider inference, database round trips, and child model calls are external bounds.
- The token comparison is first-request input size, not a quality or total-cost ranking.

## Contributing

Report issues at [github.com/kiazh/Machina-Harness/issues](https://github.com/kiazh/Machina-Harness/issues).
See [AGENTS.md](AGENTS.md) and [SECURITY.md](SECURITY.md).

## License

MIT
