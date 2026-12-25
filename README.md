<p align="center">
  <img src="docs/assets/readme/machina-thermal.png" width="900" alt="Machina Harness: Slipstream rendered as a dithered thermal image">
</p>

<h1 align="center">Machina</h1>

<p align="center"><em>(Latin: māchina — pronounced MAH-khee-nah, "machine")</em></p>

<h3 align="center">The all-in-one coding agent, min-maxed.</h3>

<p align="center">
  Machina gives you the whole stack in one terminal: agent, editor, LSP, tests,
  diff review, subagents, document search, MCP, approvals, and background jobs.
  One install wires it together, and every layer is tuned to work with the rest
  instead of feeling bolted on.
</p>

<p align="center">
  Its memory is actual memory: durable facts, provenance, corrections, and
  hybrid retrieval from PostgreSQL. Not a folder of Markdown notes you hope the
  model reads.
</p>

<p align="center">
  It runs the checks before it says the job is done, and sends a smaller first
  request than OpenCode on our benchmark.
</p>

<p align="center">
  <a href="https://github.com/kiazh/Machina-Harness/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/kiazh/Machina-Harness/ci.yml?branch=main&style=flat-square" alt="CI"></a>
  <a href="https://www.npmjs.com/package/machina-harness"><img src="https://img.shields.io/npm/v/machina-harness?style=flat-square" alt="npm"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue?style=flat-square" alt="MIT"></a>
</p>

<p align="center">
  <strong>LoCoMo memory benchmark:</strong> best arm 85.0% published-rubric judge · 71.2% strict · 91.5% session recall (conversations 1–2).
  <a href="docs/platform/OPENCODE-COMPARISON.md#other-measured-limits">Method and ceilings</a>
</p>

<p align="center">
  <a href="#install"><strong>Install Machina</strong></a>
  ·
  <a href="docs/ARCHITECTURE.md">What is included</a>
  ·
  <a href="docs/platform/OPENCODE-COMPARISON.md">Machina vs OpenCode</a>
</p>

<p align="center">
  <img src="docs/assets/readme/demo-turn-collapse.jpg" width="100%" alt="Machina TUI: a finished turn keeps tool loads and model thoughts inside one collapsed + 2 tools row">
</p>


## Install

macOS or Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash -s -- --interactive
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

To track `main`, use the checksum-pinned nightly channel:

```bash
npm install -g machina-harness@nightly
```

Then run:

```bash
machina install
```

Run `machina` to open the workbench again, or `machina uninstall` to review what to remove. Package installs check for a newer release at interactive launch, via `machina update`, and in the managed background service (which restarts into the new runtime while the workbench is closed); set `MACHINA_AUTO_UPDATE=0` to disable these checks.

Setup asks for your database, model provider, and optional MCP connectors. It
provisions PostgreSQL, applies the schema, verifies the install, and launches
the workbench. Run `machina doctor` at any time to check health.

## The whole stack, already wired together

Most coding agents give you a chat loop and a tool API. Then you spend the next
weekend adding the editor, the diff viewer, memory, document search, approvals,
background jobs, and a way to keep long sessions alive.

Machina ships those as one system.

| What you need | What Machina gives you |
| --- | --- |
| Agent loop | Route, plan, implement, verify, review, delegate |
| Editor | Built-in editor, tabs, explorer, Quick Open |
| Code intelligence | LSP, Problems, diagnostics, go-to-definition, references |
| Review | Per-prompt diffs, review findings, Fix in Chat |
| Verification | Tests, build, typecheck, retained output |
| Memory | Provenance, corrections, forgetting, graph retrieval |
| Document search | Structure-aware chunking, embeddings, hybrid retrieval |
| Agents | 75 built-in roles, deterministic auto-routing, child ledgers |
| Extensions | MCP, out-of-process plugins, skills, custom YAML agents |
| Safety | Ordered policy, digest-bound approvals, one-time execution claims |
| Automation | Interval jobs, cron, background shell jobs, approval pauses |
| Accounting | Tokens, cache reads, accepted completions, cost per completion |

One install. One terminal. One loop.

## Real memory, not a Markdown folder

Pointing an agent at a notes directory is not memory. It is a search box over
text you happened to save.

Machina stores memory as structured records with provenance:

- Durable facts, preferences, decisions, events, and transient records.
- Importance, decay, access tracking, and consolidation.
- Temporal attention (recency, importance, repeated access) breaks relevance ties without outranking relevance.
- Entity and time graph with provenance edges.
- Explicit writes are embedded immediately; edits re-embed and reindex the graph.
- Duplicate detection, redaction, and secret-safe editing.
- Correction, quarantine, and forgetting as separate operations.
- Optional approval queue before a write is trusted.
- Hybrid dense and sparse retrieval with reranking.
- A bounded memory digest for the prompt.
- Interactive `/memory` menu: browse, edit, add, and forget stored memories, learned notes, and pending approvals live without restarting.
- Persona memories and human-gated growth notes; repeated tool failures add compact lessons automatically (no extra model call).
- Bounded self-cleaning prunes cold derived context, duplicate/stale/over-cap memories, and idle delegated chats without touching Maki's self-model, projects, or learned growth notes.

Memory survives sessions and model changes. It can explain where a fact came
from, and it can forget something you tell it to forget.

That is the difference between memory and a folder of Markdown notes.

## Better code, smaller requests

Machina is built around a tight loop, not a bigger prompt.

### The agent has to prove the work

A turn cannot finish because the model says it is done. The harness runs the
project's tests, build, or typecheck. It inspects the diff, surfaces review
findings, and retains the output as evidence.

A change is done when the checks say so, not when the model sounds confident.

### Review is part of the loop

Every turn produces a diff and review findings. File changes invalidate an old
approval, so a stale review cannot authorize a new action. Review is not a
separate tool you have to remember to run.

### The right procedure is loaded

Tasks are classified into families: bug fix, feature, refactor, performance,
review, research, explore, complex, design, and web. The matching playbook is
loaded for that stage.

The largest playbook is 259 tokens. The previous code-issue protocol was 985
tokens and overlapped the selected skill workflow. Machina gets the procedure
without carrying the whole manual on every turn.

### Specialists are picked without a model call

Seventy-five built-in agents, including 71 curated specialist routes, are
scored by task family and trigger phrases. A React build goes to `coder`, a
security review goes to `security-reviewer`, and an accessibility audit goes to
`a11y-architect`.

Routing covers the roster with a pinned 34/34 labeled matrix. It costs about
219 microseconds warm and zero provider tokens.

### The first request is smaller

Same task, same workspace, same mock provider, first request only:

| Harness | Input tokens | Tools |
| ---: | ---: | ---: |
| Machina | **2,101** | 9 |
| OpenCode | **6,361** | 12 |

Machina's first request is 4,260 tokens smaller on this fixed task. The same
harness went from 4,226 to 2,101 input tokens, a 50.28% reduction, with a
1,006-token resident prefix.

This is first-request input size. It is not a model-quality or total-cost
ranking.

### The live task suite

Ten fixed tasks (bug fix, feature, refactor, performance, review, research,
explore, complex, design, web), three rotated repetitions, same model and
effort (Ember 1.1 max):

| Harness | Pass | Wall median | Fresh tokens | Total tokens | Shadow cost |
| ---: | ---: | ---: | ---: | ---: | ---: |
| Machina | **30/30** | **275.5s** | 125,671 | **392,677** | **$0.023** |
| OpenCode | 29/30 | 522.4s | 153,769 | 2,346,029 | $0.035 |
| Hermes | 29/30 | 525.3s | **100,650** | 1,442,321 | $0.026 |

Machina kept 30/30, posted the lowest suite wall median and total tokens, and
won 10/10 paired total-token comparisons (p = 0.001). It won 7/10 per-task wall
comparisons, so the wall lead is not statistically proven. On six held-out
tasks repeated twice: Machina 11/12, OpenCode 11/12, Hermes 12/12; Machina and
OpenCode each hit one flaky 180s web timeout. These are small-sample results
on one host and model.
[Method and caveats](docs/platform/OPENCODE-COMPARISON.md#live-benchmark-evidence-2026-12-12).

## How a turn works

1. **Route.** Infer the task class and families.
2. **Plan and inspect.** Load the matching playbook and skill pointer. Inspect the repository and its conventions before editing.
3. **Implement.** Use the normal tool loop. Post-edit syntax checks catch broken Python, JSON, and TOML immediately.
4. **Verify.** Run the project's tests, build, or typecheck. A change is not done because the model says so.
5. **Review.** Inspect the diff, review findings, and evidence. File changes invalidate an old approval.
6. **Delegate when useful.** Hand a scoped task to a specialist, or fan out independent work, with a child session and a token ledger.

The same lifecycle serves the TUI, CLI chat, HTTP/SSE, MCP, and ACP. There is
no second agent loop with different rules.

## Built to survive the session

### The turn has an owner

Sessions, context chunks, memory, approvals, usage, goals, and retained
artifacts are PostgreSQL rows. A turn holds a fenced claim with an expiry and a
matching owner token.

A crash leaves committed state and an expiring claim that another turn can
safely take over. Approval waits do not hold a database transaction. Headless
turns can pause on a durable approval and resume the exact reviewed action with
a fresh claim.

### The approval is exact

Ordered policy rules decide intent. They do not authorize execution by
themselves. A digest binds the operation, mode, capabilities, targets,
arguments or shell payload, working directory, network declarations, content
digest, workspace identity, and applicable file base revision.

A separate one-time claim authorizes exactly one execution and is revalidated
against the live proposal. If the file changes after you approve it, the old
approval dies.

### The context is recoverable

Before every provider call, the request gate fits messages and tool schemas to
the effective window, protects required material, and discloses omissions.

Older turns can be folded or archived without losing recall. `context_search`
finds the original excerpt, and `context_read` restores it. Oversized tool
output is stored exactly before a reduced view is published.

The model gets a fitted view. The original evidence remains recoverable.

## What else is included

### Verification and review

- Tests, build, or typecheck run inside the turn.
- Review findings are stored and surfaced before completion.
- Per-prompt diffs are snapshot-scoped and do not depend on a Git commit.
- Fix in Chat queues a normal steering message; actual edits still pass the permission broker.

### Durable artifacts

- Oversized tool results are stored verbatim before any lossy view is published.
- `artifact_read` pages through the original with the true total.
- `artifact_search` finds literal substrings with positions and excerpts.
- `artifact_describe` returns metadata.
- Access is re-authorized against the delegation tree, never unrelated sessions.

### Deterministic routing

- Task families, triggers, capabilities, stacks, and exclusions are indexed ahead of time.
- No embedding call, no routing model, no provider tokens.
- Stage-aware pointers load the skill body only when needed.
- Agent routing falls back to a core role when the task is ambiguous.

### Delegation with ownership

- 75 built-in agents: 4 core roles and 71 curated specialists.
- Each child gets its own session, turn claim, and usage ledger.
- The parent keeps a ledger, peer mailbox, and team events.
- Related follow-ups reuse an idle child chat; retention and parent compaction clean up settled workers without touching live claims or pending approvals.
- Usage rows snapshot ancestry so subtree spend survives worker deletion.

### Guarded computer use

- One `computer` tool covers native accessibility, private browser, OpenCLI, and physical desktop fallback.
- Deterministic `instant` commands and `locate` resolve routine steps without model parsing.
- `run` preflights 1–8 atomic steps, labels per-step risk, holds a non-blocking acting lock, and observes a fresh snapshot after each input (`$last` reuses a located ref).

### Terminal workbench

- Editor, tabs, explorer, and Quick Open.
- LSP intelligence and a version-aware Problems pane.
- Per-prompt diffs, review findings, and Fix in Chat.
- Live session, agent, shell, tool, MCP, and job status.
- `/attach` shares unsaved content; a visible pane grants no file or command permission.

### Maki companion

Maki also ships as a cross-platform desktop companion in [`maki/`](maki/README.md), built with Rust and Tauri v2: a minimal notch that matches the real hardware cutout, a normal arrow pointer that Maki moves to act, hand-drawn replies and sketches drawn on screen, push-to-talk voice (`⌘⇧M` on macOS, `Ctrl+Shift+M` on Windows), full-access auto-approval with Stop/Esc, and Windows desktop input. The legacy native macOS notch remains in [`notch/`](notch/README.md).

This branch also ships Maki's resident backend: resident heartbeat, personal projects, `computer(action="sketch")` overlay events, Windows desktop action support, and the narrow paired-device mobile API. Maki uses the same turn engine, PostgreSQL state, and permission broker; the resident tools stay scoped to the resident session. Run `machina web` for the hosted responsive web app (desktop + phone) with one-command pairing, multi-session streaming, steering/cancel, inline approvals, and server-enforced sandbox sessions. See [WEB_HOSTING.md](docs/WEB_HOSTING.md), [REMOTE_MOBILE.md](docs/REMOTE_MOBILE.md), [RESIDENT.md](docs/RESIDENT.md), and [notch/README.md](notch/README.md).

### RAG in the same database

- Structure-aware document chunking.
- Embeddings in PostgreSQL via `pgvector`.
- Hybrid dense and sparse retrieval with reranking.
- Query-conditioned context, citations, and provenance.
- `search_documents` for indexed docs; `context_search` for chat history.

### Plugins that run out of process

- Bounded stdio JSON-RPC host with manifest capabilities.
- Allowlisted environment with no provider keys or OAuth tokens.
- Approval-gated tool calls with exact arguments in the digest.
- Python and TypeScript SDKs.
- Isolation, not an OS sandbox. Plugins still run as the user.

### Usage accounting

- Provider tokens, cache reads and writes, estimated and unknown calls.
- Model purpose and session ancestry.
- Accepted completions, known cost, unknown-cost calls, and cost per accepted completion.
- Retries, failures, summaries, reranks, and consolidation count toward cost. Only natural completions count as accepted.

### OpenSpec

A reviewed plan graph with delta specs, ordered tasks, dependency blocking,
evidence, and archive. The plan layer is confirmation-bound, not an autonomous
runner.

## Why Machina over OpenCode

Machina is not proven better than OpenCode overall. The honest split is
specific:

| Need | Better fit |
| --- | --- |
| One install with the whole stack already wired together | **Machina** |
| Real memory with provenance, correction, and forgetting | **Machina** |
| Turns that survive crashes, restarts, and unloaded sessions | **Machina** |
| Approvals bound to the exact command, arguments, and file revision | **Machina** |
| Multi-agent ownership, child ledgers, and auditability | **Machina** |
| Out-of-process plugins with a scrubbed environment | **Machina** |
| Smaller first request on the fixed benchmark | **Machina** |
| Broad plugin ecosystem and third-party extensions | **OpenCode** |
| Native-provider compaction checkpoints | **OpenCode** |
| Uniform workspace, VCS, and PTY API breadth | **OpenCode** |
| Zero-ops install with no database | **OpenCode** |

Pick Machina when you want the whole stack in one place and the work to survive
the session. Pick OpenCode when you want a single binary with no database and
the broadest plugin surface.

## Setup details

Guided setup uses Spotlight. Search providers by name, model ID, or connection type. Setup asks for:

- **Database:** native PostgreSQL, a Machina Docker container, or an existing URL
- **Model:** provider and model, with an API key or subscription sign-in
- **MCP:** optional hosted connectors; OAuth stays explicit in `/mcp`

It provisions the database, applies the schema, verifies the install, and
prints the next command. `machina doctor` checks health at any time.

From a source checkout with development dependencies available, run the
animated setup and uninstall previews with sample data. Choose Spotlight or one of the six alternate layouts. You can also open a layout directly:

```bash
python -B -m tools.preview_installer
python -B -m tools.preview_installer --layout spotlight install
```

## Capabilities

| Area | What you get |
| --- | --- |
| **Turns** | Claim-backed sessions, resumable transcripts, goals, forks, exports, crash reconciliation |
| **Approvals** | Ordered policy, digest-bound approvals, one-time claims, revalidation, fresh review after edits |
| **Context** | Typed chunks, archive and fold, request fitting, omission disclosure, exact artifacts, `context_search` and `context_read`; standalone **Context OS** stateless MCP server + Agent Plugin with reversible compression, adaptive/L1/L2 tiers, exact artifacts, and provenance memory (`machina context-os`, [CONTEXT_OS.md](docs/CONTEXT_OS.md)) |
| **Compaction** | Threshold compaction, LLM summary with deterministic fallback, recent-turn preservation, durable checkpoint |
| **Memory** | Provenance-aware recall, hybrid retrieval, digest, correction and forgetting, personas, bounded RSI |
| **Agents** | 75 roles, 71 curated specialist routes, custom YAML agents, child sessions, ledger, peer mailbox, team events |
| **Skills** | Deterministic search, schema-v2 metadata, stage-aware pointers, review and approve and revert, repo staging, `skill_learn` |
| **Workbench** | Editor, LSP, Problems, Quick Open, `/attach`, per-prompt diffs, review findings, live status |
| **OpenSpec** | Reviewed plan graph, delta specs, ordered tasks, dependency blocking, evidence, archive |
| **Providers** | Anthropic, OpenAI, OpenRouter, Google, xAI, DeepSeek, Mistral, Groq, Together, OpenCode Go, Kimi, Kiro, Hermes, Ollama, custom and named endpoints |
| **MCP** | 20+ hosted presets including Google Workspace, Notion, Linear, Atlassian, Supabase, Neon, Sentry, Cloudflare, Stripe, Figma, and Canva; namespaced calls, stdio and HTTP, OAuth, trust and allowlists |
| **Automation** | Interval jobs, heartbeats, UTC cron, scripts, background shell jobs, approval pauses |
| **Remote host & web** | `machina web` responsive hosted web app with one-command pairing, multi-session chat, steering/cancel, approvals, and isolated sandbox sessions; persistent tmux shell + loopback terminal mirror via `machina host` |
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
- [Control plane](docs/CONTROL_PLANE.md)
- [ACP client](docs/ACP_CLIENT.md)
- [Self-model](docs/SELF_MODEL.md)
- [Self-knowledge answers](docs/SELF_KNOWLEDGE.md)
- [Self-knowledge audit](docs/SELF_KNOWLEDGE_AUDIT.md)
- [Agent routing](docs/AGENT_ROUTING.md)
- [Token efficiency](docs/TOKEN_EFFICIENCY.md)
- [Architecture scorecard](docs/ARCHITECTURE_SCORECARD.md)
- [Context and memory](docs/CONTEXT_MEMORY_DEEP_DIVE.md)
- [Context OS (portable MCP server, store, Agent Plugin, evals)](docs/CONTEXT_OS.md)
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
- The first-request comparison is input size. The 10-task ×3 live suite adds pass rate, wall time, total tokens, and shadow cost, but remains small-sample and provider-variance-limited.
- There is a controlled harness/tool-loop task-success suite, but no independent model-quality grading; checks are deterministic and the sample is small.

## Contributing

Report issues at [github.com/kiazh/Machina-Harness/issues](https://github.com/kiazh/Machina-Harness/issues).
See [AGENTS.md](AGENTS.md) and [SECURITY.md](SECURITY.md).

## License

MIT

## Verifiable work receipts

Every settled turn captures a durable, portable **Work Receipt v0.1** (zero
extra model calls): task/turn binding, repo base commit and file/diff hashes,
approvals/claims/grants, tool actions, checks on the final diff, artifacts,
usage/cost, context omissions, and mandatory limit disclosures. Export, verify
deterministically, re-execute declared checks in a clean copy, attach to PRs
with confirmation, or wrap external harnesses with honest provenance labels
(`runtime_bound` / `observed_hook` / `reexecuted` / `self_reported`).

```bash
machina receipt export --session <id> --out ./receipt-bundle
machina receipt verify ./receipt-bundle --policy policy.json --repo . --reexecute
```

See [docs/RECEIPTS.md](docs/RECEIPTS.md) and the open
[Work Receipt v0.1 spec](spec/work-receipt-v0.1/SPEC.md).
