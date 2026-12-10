<!-- LOGO PLACEHOLDER: replace with docs/assets/readme/logo.svg -->
<p align="center"><code>[ MACHINA HARNESS LOGO ]</code></p>

<h1 align="center">Machina</h1>

<h3 align="center">The coding agent that has to prove it's done.</h3>

<p align="center">
  Machina runs every task through a real workflow: route, plan, implement,
  test, and review. It keeps state in PostgreSQL, binds approvals to the exact
  action you reviewed, and routes skills and agents without wasting tokens on
  meta-decisions.
</p>

<p align="center">
  One terminal. Durable sessions. No "trust me, it works."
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

`npm` and Homebrew install the launcher. Run `machina` once to finish Setup.
The npm package intentionally has no lifecycle script, so npm 11 never blocks
or warns about it.

Setup provisions the database, applies the schema, verifies the install, and
prints the next command. `machina doctor` checks health at any time.

## Why Machina

Most coding agents stop when the code looks plausible. Machina stops when the
evidence says it works.

The model still writes the code. The harness controls what the model sees,
which procedure it follows, which tools it can use, and what evidence the turn
must produce before it is allowed to finish.

That changes the failure modes you actually care about:

- **No fake "done."** Tests, build, or typecheck run inside the turn, and the diff is reviewed before the turn can finish.
- **No approval drift.** If a file changes after you approve it, the old approval is invalid.
- **No lost sessions.** PostgreSQL keeps the turn, claims, context, and artifacts recoverable across restarts.
- **No wasted routing tokens.** Skill and agent selection is deterministic, with no extra model call.
- **No specialist guesswork.** The parent agent can route a narrow task to one of 75 built-in roles.
- **No tool-hopping.** Editor, LSP, Problems, diffs, and review findings live in the same terminal.

## What usually goes wrong

| The usual problem | What Machina does instead |
| --- | --- |
| The agent says "done" without running anything | Runs tests, build, or typecheck and reviews the diff before the turn can finish |
| You approve one thing, a different thing runs | Binds approval to a digest, claims execution once, and revalidates before running |
| A restart or compaction loses the thread | Stores sessions, claims, context, and artifacts in PostgreSQL so the turn can resume |
| The harness spends tokens choosing a skill or agent | Routes by task family, triggers, and metadata with no routing model |
| Subagents are hand-wired and hard to track | Routes to 75 specialists with child sessions, a ledger, and per-child usage |
| Editing, testing, and review live in different tools | Keeps editor, LSP, Problems, diffs, and review findings in the terminal |

## How a turn works

1. **Route.** Infer the task class and families: bug fix, feature, refactor,
   performance, review, research, design, web, or a complex delivery.
2. **Plan and inspect.** Load the matching playbook and skill pointer. Inspect
   the repository and the relevant conventions before editing.
3. **Implement.** Use the normal tool loop. Post-edit syntax checks catch broken
   Python, JSON, and TOML immediately.
4. **Verify.** Run the project's tests, build, or typecheck. A change is not
   "done" because the model says so.
5. **Review.** Inspect the diff, review findings, and evidence. File changes
   invalidate an old approval.
6. **Delegate when useful.** Hand a scoped task to a specialist, or fan out
   independent work, with a child session and a token ledger.

The same turn lifecycle serves the TUI, CLI chat, HTTP/SSE, MCP, and ACP. There
is no second agent loop with different rules.

## What you get

### Verification before completion

A turn cannot finish just because the model claims success. Playbooks define
the expected checks, the harness runs tests or build or typecheck, and review
findings are surfaced inside the turn instead of after merge. Output is
retained as evidence.

### Approvals that match the action

Approval is not a blanket yes. Machina uses ordered policy rules, digest-bound
approvals, one-time execution claims, and revalidation before execution. The
reviewed action is the action that runs. A changed file revision invalidates
the old approval.

### Durable state

Sessions, claims, context chunks, archives, memories, approvals, grants, usage,
artifacts, jobs, plans, team events, and RSI records are ordinary PostgreSQL
rows. That is why a restart can resume a turn, why an approval can survive a
pause, and why usage can be audited after the process is gone.

- Claim-backed turns with expiring ownership and token-matched release.
- Additive, transactional migrations; rollback is backup restore.
- `pgvector` for embeddings, with the rest of the state in normal tables.
- One database for every surface: TUI, CLI, HTTP/SSE, MCP, and ACP.

Most chat-first harnesses keep a session file or the provider thread. Machina
can reconstruct the turn from durable state.

### Context that survives long sessions

- Typed context chunks plus a separate archive.
- Continuity folding for long sessions.
- A request gate that fits messages and tool schemas to the effective window.
- Omission disclosure when protected material cannot fit.
- `context_search` and `context_read` for folded or archived history.
- Threshold compaction with an LLM summary and deterministic fallback.
- Recent-turn preservation and a durable checkpoint.
- Exact tool artifacts retained before a reduced view is published.

The model gets a fitted view. The original evidence remains recoverable.

### Deterministic skill and agent routing

Skill and agent selection is deterministic and token-free.

- **Task families.** The prompt is normalized into canonical families. No embedding call, no routing model, no provider tokens.
- **Skill index.** Every installed skill has aliases, triggers, task families, capabilities, stacks, and applicability metadata. The index is built once per registry revision.
- **Stage-aware loading.** The harness emits a bounded pointer to the top matching skills. The full body is loaded with `skill_read` only when the current stage needs it.
- **Agent routing.** `delegate(agent="auto")` scores the 75 built-in agents by family overlap and curated trigger phrases. Core roles win ties; a registry failure falls back to the built-in scan.
- **Repo installs.** `repo_stage` scans a GitHub repo and returns a digest-bound plan. `repo_activate` installs validated skills, generates schema-v2 metadata, and never executes repo code. Unprompted links stay staged.
- **One skill at a time.** `skill_learn` installs a single file or URL and generates its routing metadata immediately.

The result: the model does not spend a turn deciding how to decide. It gets a
short, relevant skill pointer and a deterministic agent choice.

### Specialist delegation

Seventy-five built-in agents route by task family and curated triggers. Custom
YAML agents can declare their own `task_families`. Delegation gives each child
a session, a ledger, a peer mailbox, and per-child usage tracking.

### A terminal workbench

- Editor, LSP, Problems, Quick Open, `/attach`, per-prompt diffs, review
  findings, and live agent, shell, and tool status.
- Ordered policy rules, digest-bound approvals, one-time execution claims, and
  revalidation before execution.
- A changed file revision invalidates the old approval.
- A visible pane grants no file, edit, command, or network permission.

### Memory that is more than a summary

- Durable facts, preferences, decisions, events, and transient records.
- Importance, decay, access tracking, and consolidation.
- Entity and time graph with provenance edges.
- Duplicate detection and redaction.
- Optional approval queue before a write is trusted.
- Hybrid retrieval and a bounded memory digest.
- Correction, forgetting, and persona memories.

Memory is not a second chat summary. It is a queryable, provenance-bearing
store that survives sessions and model changes.

### RAG in the same session

- Document ingestion with structure-aware chunking.
- Embeddings in PostgreSQL via `pgvector`.
- Hybrid dense and sparse retrieval with reranking.
- Query-conditioned context, citations, and provenance.
- `search_documents` for indexed docs; `context_search` for chat history.
- Evaluation and retrieval-quality checks in the RAG module.

Most harnesses leave RAG to an external service or a pasted document. Machina
ships it as part of the same session and the same database.

### Operational self-improvement

- Builds a bounded episode from actual tool outcomes, terminal status, tokens,
  iterations, and skills used.
- Adjusts skill ranks and tool order within a fixed band.
- Chooses short task guidance from domain evidence; no extra classifier call.
- Keeps revisions and supports human feedback over the automatic proxy.
- Proposals for skills, growth notes, strategy, or harness changes are
  human-gated.
- It does **not** rewrite model weights, executable code, permissions, or raw
  turn text.

This is operational self-improvement with a rollback path, not an ungrounded
"the model learns" claim.

## Measured token use

Same task, same mock provider, first request only:

| Harness | Input tokens | Tools |
| ---: | ---: | ---: |
| Machina | **2,101** | 9 |
| OpenCode | **6,361** | 12 |

Machina is **3.0x smaller** on that request. The same harness went from
**4,226 to 2,101 tokens (-50.28%)** in the optimization pass. Resident prefix:
**999 tokens**.

This is first-request input size, not a model-quality or total-cost claim.
Method: [Token efficiency](docs/TOKEN_EFFICIENCY.md) and
[Head-to-head](docs/platform/HEAD_TO_HEAD.md).

## How it compares

| Chat-first harness | Machina |
| --- | --- |
| Session file or provider thread | PostgreSQL sessions with claims and resumable turns |
| Per-call approval or tool allowlist | Policy plus digest-bound approval and execution claim |
| Best-effort summary compaction | Archive and fold plus request gate and recoverable context |
| Ad-hoc subagents | 75 routed specialists with a child ledger |
| Skills copied into a prompt | Indexed, stage-aware skill pointers with metadata |
| Editor, diffs, and review in another tool | Editor, LSP, Problems, diffs, and review in the terminal |
| One model for the turn | Planner, supervisor, and worker routing with cost awareness |
| Local session only | Optional persistent remote host |

## Pick Machina if

- You want the agent to verify its own work before it stops.
- You care that an approval matches the exact action that executes.
- You run long sessions and need state to survive restarts.
- You want deterministic skill and agent routing without extra model calls.
- You are fine running PostgreSQL to get durable state and exact approvals.

## Do not pick Machina if

- You want a zero-setup chat wrapper.
- You do not want a database in the loop.
- You only need one-shot code generation with no review or verification.

Machina asks for PostgreSQL and a real setup. That is the cost of durable state,
exact approvals, and recoverable context.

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
| **Agents** | 75 roles, auto-routing, custom YAML agents, child sessions, ledger, peer mailbox, team events |
| **Skills** | Deterministic search, schema-v2 metadata, stage-aware pointers, review and approve and revert, repo staging, `skill_learn` |
| **Workbench** | Editor, LSP, Problems, Quick Open, `/attach`, per-prompt diffs, review findings, live status |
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
- [Operations](OPERATIONS.md)
- [Security](SECURITY.md)
- [Archived README](docs/README_FULL.md)

## Limits

- The model still writes the code. The harness improves context, procedure,
  verification, and review; it does not guarantee correctness.
- Provider calls receive what you send them; local execution uses your privileges.
- Docker is optional. It is required only for the Docker database backend or
  container sandbox modes.
- Provider inference, database round trips, and child model calls are external bounds.
- The token comparison is first-request input size, not a quality or total-cost ranking.

## Contributing

Report issues at [github.com/kiazh/Machina-Harness/issues](https://github.com/kiazh/Machina-Harness/issues).
See [AGENTS.md](AGENTS.md) and [SECURITY.md](SECURITY.md).

## License

MIT
