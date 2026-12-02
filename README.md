# Machina

**A self-hosted agent harness where PostgreSQL owns the work and the model sees a bounded projection of it.**

<p align="center">
  <a href="docs/assets/readme/machina-harness-tour.mp4"><img src="docs/assets/readme/readme-hero.gif" width="760" alt="Animated Machina hero: the name, the promise, and a state line from session to PostgreSQL with memory/RSI and delegation branches, ending on a small real TUI and notch inset."></a>
</p>

**Watch the 90-second harness tour** — real mono TUI + Maki captures + motion graphics. [MP4](docs/assets/readme/machina-harness-tour.mp4) · [9-second loop](docs/assets/readme/readme-hero.mp4) · [static poster](docs/assets/readme/harness-tour-poster.png) · [asset provenance](docs/assets/readme/PROVENANCE.md).

Machina is not a chat window with tools bolted on. It is a durable state machine around a model turn: sessions, context, memory, goals, approvals, usage, and artifacts live in PostgreSQL, and every conversational surface drives the same turn engine. The model is the stateless part of the loop.

## 30-second quick start

**macOS / Linux**

```bash
curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash
```

**Windows PowerShell (native; no WSL required)**

```powershell
irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex
```

The installer hands off to first-run Setup and provisions the Python environment, terminal UI, local configuration, and database schema. If schema setup fails, it stops instead of reporting success. Then launch and verify:

```bash
machina
machina doctor
```

Manual deployment lives in [Operations](OPERATIONS.md). Internals live in the [Technical README](docs/TECHNICAL.md).

## Contents

- [Why this is different](#why-this-is-different)
- [How the agent works](#how-the-agent-works)
- [A real workbench, not just chat](#a-real-workbench-not-just-chat)
- [OpenSpec and change review](#openspec-and-change-review)
- [What it feels like](#what-it-feels-like)
- [Feature matrix and evidence](#feature-matrix-and-evidence)
- [Safety and limits](#safety-and-limits)
- [Go deeper](#go-deeper)

<p align="center">
  <img src="docs/assets/readme/section-why.svg" width="100%" alt="Where the work lives. Durable state, not a chat log.">
</p>

## Why this is different

Most harnesses optimize the prompt, the model picker, or the editor. Machina optimizes **where the work lives**. A turn is a bounded, owned transaction over durable state; the prompt is a projection of that state, not the only copy of it.

| If work is interrupted… | Machina keeps… |
| --- | --- |
| The process dies | Committed context, approvals, usage, goals, and a turn claim that expires safely |
| Context no longer fits | Archived history plus a bounded projection and recoverable artifacts |
| A reviewed file changes | A digest that binds approval to the reviewed revision |
| Several workers run in parallel | Child sessions, a delegation ledger, a team mesh, and a peer mailbox |
| A device reconnects | A cursor over persisted events for mobile-started turns |
| A session is unloaded | Identity, memory, projects, artifacts, and the next turn can be rebuilt from PostgreSQL |

The difference is not a bigger prompt, and it is not a claim that other harnesses lack features. It is a difference in where the durable copy lives. The concrete differentiators in this checkout are:

- **Durable state, not a chat log.** Identity, sessions, context, memory, goals, approvals, usage, artifacts, devices, and RSI rows survive unload and restart in PostgreSQL. See [`machina/db/`](machina/db).
- **Bounded projection, not amnesia.** The full history stays archived; the model sees a fitted window that discloses omissions and refuses rather than silently dropping protected material. See [`request_gate.py`](machina/core/request_gate.py).
- **A workbench, not just a prompt box.** Editor, LSP intelligence, Problems, per-prompt diffs, review findings, and live session/agent/shell/tool status. See [the workbench section](#a-real-workbench-not-just-chat).
- **Reviewed authority.** Tool names are not permissions; canonical actions carry effects, scopes, and digest-bound approvals. See [`permissions/`](machina/permissions).
- **Delegation with a ledger.** Child sessions have their own turns and claims; the parent keeps `agent_messages`, team events, and subtree usage. See [`orchestrator.py`](machina/core/orchestrator.py).
- **Memory and RSI.** Reviewable claims, retrieval with provenance, correction/forgetting, and bounded strategy/skill adaptation. See [memory and RSI](#memory-rsi-and-growth).
- **One harness, not a pile of tools.** Terminal, CLI, HTTP/SSE, MCP, ACP, mobile, and the notch reach the same lifecycle; they do not each reimplement the loop. See [one system](#one-system-many-surfaces).

The model still makes mistakes, providers still receive what you send them, and local execution still uses your privileges. Those limits are listed [below](#safety-and-limits).

<p align="center">
  <img src="docs/assets/readme/section-loop.svg" width="100%" alt="A turn is a transaction. Claim, project, act, settle, release.">
</p>

## How the agent works

Each diagram is deliberately small. The precise contracts, tables, and failure semantics are in the [Technical README](docs/TECHNICAL.md).

### One turn

A surface asks `TurnLifecycle` to claim the session. The lifecycle persists the input, builds the agent, renews the claim, and delegates the model/tool loop to `TurnEngine`. Tool effects pass the permission broker; settlement and a token-matched release happen before the terminal result.

```mermaid
sequenceDiagram
  actor Human
  participant Surface
  participant Life as TurnLifecycle
  participant Engine as TurnEngine
  participant Ctx as Context preparer
  participant DB as PostgreSQL
  participant Model as Provider
  participant Broker as Permission broker
  participant Tool

  Human->>Surface: submit prompt
  Surface->>Life: claim and start turn
  Life->>DB: try_begin_turn owner token
  Life->>DB: persist input
  Life->>Engine: build agent and run
  Engine->>Ctx: prepare context
  Ctx->>DB: read durable context and memory
  loop bounded model steps
    Engine->>Model: projected request
    Model-->>Engine: answer or tool calls
    opt tools proposed
      Engine->>Broker: evaluate canonical action
      alt review required
        Broker->>DB: pending approval
        Broker-->>Surface: approval card or pause
        Human->>Surface: decide
        Surface->>Broker: resolve once
      end
      alt allowed
        Broker-->>Engine: stamped execution context
        Engine->>Tool: execute
        Engine->>DB: result and artifact
      else denied
        Broker-->>Engine: no effect
      end
    end
  end
  Engine->>DB: settle usage and terminal records
  Life->>DB: release matching owner token
  Life-->>Surface: terminal outcome
```

Claims live in `sessions.claim_owner / claim_kind / claim_expires_at`; renewal is separate from the request path. Interactive approval waits do not hold a database transaction. Headless and mobile turns can pause on a durable approval and later resume the exact reviewed action with a fresh claim.

### Durable context and bounded projection

History is stored as typed context chunks and archived chunks. Before each provider call, the request gate fits messages and tool definitions to the effective window, protects required material, and discloses omissions. Compaction is separate: it archives displaced history and writes a checkpoint.

```mermaid
flowchart LR
  subgraph PG[PostgreSQL]
    CHUNKS[context_chunks]
    ARCHIVE[context_archive]
    ART[tool_artifacts]
    MEM[memories and memory graph]
  end
  PREP[Context preparation]
  GATE[Request gate]
  MODEL[Provider request]
  LOOP[Turn loop]
  SURFACE[Transport]

  CHUNKS --> PREP
  ARCHIVE --> PREP
  MEM --> PREP
  ART --> GATE
  PREP --> GATE
  GATE -->|fits| MODEL
  GATE -->|cannot fit| LOOP
  LOOP -->|discloses omission or refusal| SURFACE
  MODEL --> LOOP
  LOOP -->|new records| CHUNKS
  LOOP -->|compaction| ARCHIVE
```

Oversized eligible tool output is retained exactly before a reduced view is published. `artifact_read` can page the original back. If retention fails, the fallback says the loss is unrecoverable instead of pretending the output is recoverable.

### Tool batch and authority

A model's tool calls are planned and validated as one batch, started in request order, and executed with bounded concurrency. Authorization is evaluated on the canonical action and its declared effects, not on a tool name. A review-required action pauses with a durable approval; an allowed action runs under stamped authority and records the result once.

```mermaid
flowchart TD
  CALLS[Model tool calls] --> PLAN[Plan and validate batch]
  PLAN --> STARTS[Emit starts in request order]
  STARTS --> RUN[Run bounded concurrent calls]
  RUN --> AUTH[Authorize canonical action]
  AUTH --> REVIEW{Needs human review}
  REVIEW -->|no| STAMP[Stamp execution context]
  REVIEW -->|yes| APPROVE[Persist approval and pause]
  APPROVE --> DECIDE{Human decision}
  DECIDE -->|approve| ONCE[Claim once and revalidate]
  DECIDE -->|deny| DENY[No effect]
  ONCE --> STAMP
  STAMP --> EFFECT[Workspace, process, browser, connector, or MCP effect]
  EFFECT --> RETAIN[Retain exact result]
  RETAIN --> RECORD[Record in provider order]
  DENY --> RECORD
```

The digest binds operation, mode, capabilities, targets, arguments or shell payload, working directory, network declarations, content digest, workspace identity, and the applicable file base revision. A changed revision invalidates the approval. See [SECURITY.md](SECURITY.md).

### Delegation and the worker ledger

Delegation creates a real child session and an `agent_messages` row. A child has its own turn and claim; the parent keeps a ledger of the task and result. Running siblings can share short updates through `delegation_peer_messages` and `delegation_team_events`, or ask the parent a blocking question. Peer content is untrusted context, not authority.

```mermaid
flowchart LR
  PARENT[Parent turn] --> ORCH[Orchestrator]
  ORCH -->|agent_messages| C1[Child session A]
  ORCH -->|agent_messages| C2[Child session B]
  ORCH -->|agent_messages| C3[Child session C]
  C1 -->|peer send| MAIL[(delegation_peer_messages)]
  MAIL -->|inbox| C2
  C3 -->|ask_parent| PARENT
  C1 --> MESH[(delegation_team_events)]
  C2 --> MESH
  C3 --> MESH
  C1 --> USAGE[(llm_usage subtree rows)]
  C2 --> USAGE
  C3 --> USAGE
```

Active concurrency is capped by `max_delegate_concurrency` (default 8). Product child agents cannot recursively delegate. The parent's authority is inherited narrowly; the mailbox never grants host authority.

### Memory, RSI, and growth

Memory is a reviewable claim store, not a transcript rewrite. Post-turn consolidation extracts candidates with provenance, scores and deduplicates them, and either writes them or routes them to optional approval. Retrieval combines embedding and keyword relevance with the entity/time graph, persona boosts, and reranking; recency and importance are tiebreakers. RSI records the outcome of a turn as an episode and uses bounded strategy and skill weights; it does not rewrite model weights or grant permissions.

```mermaid
flowchart TD
  TURN[Turn and tool results] --> EXTRACT[Post-turn extraction]
  EXTRACT --> CAND[Candidates with provenance]
  CAND --> SCORE[Importance, dedup, embeddings]
  SCORE --> GATE{Memory approval enabled}
  GATE -->|yes| PENDING[(pending_memories)]
  PENDING -->|approve| MEM[(memories)]
  GATE -->|no, default| MEM
  MEM --> GRAPH[Entity and time graph]
  GRAPH --> RETRIEVE[Budgeted retrieval]
  RETRIEVE --> PROMPT[Next projection]
  MEM --> FORGET[Correct or forget]
  TURN --> EPISODE[RSI episode]
  EPISODE --> WEIGHTS[Bounded strategy and skill weights]
  WEIGHTS --> PROMPT
```

Extraction can be wrong and retrieval can miss evidence. Operators can inspect, forget, or correct memory independently of the conversation. RSI is evidence-backed adaptation, not sentience and not autonomous code change. See [memory digest notes](docs/MEMORY_DIGEST.md) and [token efficiency notes](docs/TOKEN_EFFICIENCY.md).

### The resident life cycle

Maki is a normal Machina session with an identity and policy layer, not a second runtime. A heartbeat serves due commitments and, when the operator opts in, runs one bounded personal cycle through the same turn engine. Reflection, goals, handoffs, and presence are separate additive steps.

```mermaid
flowchart TD
  TICK[Heartbeat tick] --> BUSY{Foreground turn running}
  BUSY -->|yes| WAIT[Wait and retry]
  BUSY -->|no| REFLECT[Reflection and presence]
  REFLECT --> DUE{Due commitment or personal cycle}
  DUE -->|commitment| COMMIT[Bounded commitment through the engine]
  DUE -->|personal| CLAIM[Claim Maki session]
  CLAIM --> ADMIT[Admit daily token, cost, and storage]
  ADMIT --> SELF[Load bounded self-model and motivation]
  SELF --> CALL[One tool-free model call]
  CALL --> ARTIFACT[One fixed-name artifact through the broker]
  ARTIFACT --> RECORD[Checkpoint, reflection, and memory]
  RECORD --> NEXT[Schedule next cycle]
  DUE -->|no| REST[Rest]
```

Personal activity is opt-in and bounded: four hours by default, 12,000 reserved tokens per UTC day, $0.05 estimated cost per UTC day, and 1 MiB lifetime artifact allocation. The personal cycle has no model-facing shell, connector, browser, screen, or microphone tools. See [Maki](docs/RESIDENT.md) and [acceptance checks](docs/MAKI_AND_HARNESS_DONE.md).

### One system, many surfaces

The terminal UI, CLI, HTTP/SSE, MCP, ACP, mobile facade, and the macOS notch all reach the same lifecycle and engine. They differ in transport, authority, and how much of the surface they expose.

```mermaid
flowchart TB
  subgraph SURFACES[Surfaces]
    TUI[Terminal UI]
    CLI[CLI]
    HEADLESS[Headless chat]
    HTTP[HTTP API and SSE]
    MOBILE[Paired phone]
    MCPAPP[MCP client]
    ACPAPP[ACP editor]
    NOTCH[macOS notch]
  end
  subgraph EDGE[Protocol edge]
    GW[Gateway JSON-RPC]
    API[HTTP and mobile facade]
    BRIDGE[MCP and ACP bridges]
  end
  CORE[TurnLifecycle and TurnEngine]
  MODULES[Context, memory, RSI, routing, tools, permissions]
  DB[(PostgreSQL and pgvector)]
  PROVIDERS[Model providers]
  WORLD[Workspace, processes, desktop, connectors]

  TUI --> GW
  CLI --> GW
  HEADLESS --> CORE
  HTTP --> API
  MOBILE --> API
  MCPAPP --> BRIDGE
  ACPAPP --> BRIDGE
  NOTCH -->|loopback HTTP| API
  GW --> CORE
  API --> CORE
  BRIDGE --> CORE
  CORE --> MODULES
  MODULES --> DB
  MODULES --> PROVIDERS
  MODULES --> WORLD
```

Web work has two browser lanes behind the same `computer` tool. The default is
Machina's private Chromium profile: no extension, no access to the operator's
daily Chrome, and a public-URL boundary on every navigation. OpenCLI remains
the optional adapter for the operator's already signed-in Chrome and the site
adapters. See [Browser](docs/BROWSER.md).

<p align="center">
  <img src="docs/assets/readme/section-workbench.svg" width="100%" alt="The terminal workbench. Editor, LSP, Problems, sessions.">
</p>

## A real workbench, not just chat

The harness is not only a conversation. The terminal workspace combines an editor, language intelligence, a Problems pane, per-prompt change review, and live status for sessions, agents, shells, and tools.

```mermaid
flowchart TB
  subgraph UI[Terminal UI]
    SHELL[App shell, nav, command strip]
    EDITOR[Editor, tabs, explorer]
    LSP[LSP intelligence]
    PROBLEMS[Problems pane]
    CHANGES[Changes, diff, review]
    STATUS[Activity: sessions, agents, shells, tools]
    COMMANDS[Commands, pickers, quick open]
  end
  ENGINE[Shared turn engine]
  GATEWAY[Gateway RPC]

  EDITOR --> LSP
  LSP --> PROBLEMS
  CHANGES --> REVIEW[Rules or read-only model review]
  REVIEW -->|Fix in Chat| GATEWAY
  COMMANDS --> GATEWAY
  STATUS --> GATEWAY
  SHELL --> GATEWAY
  EDITOR --> GATEWAY
  LSP --> GATEWAY
  CHANGES --> GATEWAY
  GATEWAY --> ENGINE
```

| Workbench layer | What is built | Evidence | Limit |
| --- | --- | --- | --- |
| Editor and files | Split editor, tabs, explorer, save-as, conflict handling, quick open | [`ui/src/app/workspace.ts`](ui/src/app/workspace.ts), [`ui/test/editor-workspace-edits.test.ts`](ui/test/editor-workspace-edits.test.ts) | TUI workspace, not a VS Code extension |
| LSP and diagnostics | Document intelligence, navigation, completion, diagnostics, bounded Problems pane | [`ui/src/editor/intelligence.ts`](ui/src/editor/intelligence.ts), [`ui/test/editor-problems.test.ts`](ui/test/editor-problems.test.ts) | Only servers you configure; diagnostics are version/freshness-checked |
| Change review | Per-prompt snapshots, diff, rules review, read-only model review, handled findings, Fix in Chat | [`machina/workspace/reviews.py`](machina/workspace/reviews.py), [`ui/src/app/changes.ts`](ui/src/app/changes.ts) | Model review sees the diff, up to 80k chars; it does not apply edits |
| Status | Live sessions, agents, shells, tools, MCP, harness jobs, queued steering | [`ui/src/app/status.ts`](ui/src/app/status.ts), [`ui/src/app/statusRows.ts`](ui/src/app/statusRows.ts) | Bounded lists, not an audit log |
| Commands | Slash commands, pickers, quick open, workspace controls | [`ui/src/commands.ts`](ui/src/commands.ts), [`ui/src/features/workspace.ts`](ui/src/features/workspace.ts) | Feature availability depends on gateway capabilities |
| Hosting and remote | Loopback gateway, HTTP/SSE, optional TLS edge, paired mobile facade | [`machina/gateway/`](machina/gateway), [`docs/REMOTE_MOBILE.md`](docs/REMOTE_MOBILE.md) | You run the edge; no hosted SLA |

<p>
  <img src="docs/assets/readme/tui-closeup.png" width="100%" alt="Real mono terminal TUI close-up: tabs, a few editor lines from internal/evals/ragas_gate.py, and the status strip.">
</p>

*Real mono TUI from the local build on 2026-11-30: tabs, a few editor lines, and the status strip. The terminal workbench is the product; there is no browser or desktop app.*

## OpenSpec and change review

### OpenSpec plan graph

OpenSpec is integrated as a reviewed plan layer, not an autonomous runner:

- [`machina/tools/openspec.py`](machina/tools/openspec.py) registers `openspec_inspect` with the `fs.read` effect. It lists active changes and baseline capabilities, checks Requirement/Scenario headings and delta/baseline conflicts, finds missing artifacts, and pages tasks, linked GitHub issues, and issue drafts.
- [`machina/tools/plan.py`](machina/tools/plan.py) registers `plan_write` with the `fs.write` effect. It writes only under `openspec/changes/<id>/`, validates delta specs, renders `tasks.md`, and indexes the change for the Work view. The write is approval-bound like any other reviewed file write.
- [`machina/plan/`](machina/plan) keeps the durable index: change status (`draft`, `approved`, `active`, `done`, `archived`), stable task IDs, dependency edges, per-task agent and verification fields, evidence, and the link from a task to the resident goal that executes it. The markdown change folder remains the authoring source.
- Work shows active plans across workspaces and their tasks. A draft must be approved before a task can start. Dependencies block a start until every prerequisite is done; a task can be cancelled and retried; a queued task is labelled Queued before a worker attaches.
- Starting a task queues it through the existing resident worker path. Each task can name its agent and a verification command; the worker reports evidence, and the task cannot be closed without evidence. Worker completion moves it to Review.
- Archiving requires every task to be done, applies the delta specs to `openspec/specs/`, and moves the change into `openspec/changes/archive/`. The repository now has 15 baseline capability specs; the removed completed changes remain in the archive.
- Issue publication is a confirmed Work action: it creates one GitHub issue per open task from fixed `gh` arguments and stores the links. Draft PR creation is also confirmed and refuses the default branch or a dirty tree.
- The terminal surface has `/plan` and `machina plan list|archive-completed`; the notch Work surface has the same list/detail/review/run/publish actions. **Clear all** removes plan rows from Work only; OpenSpec files stay on disk.
- Settings → Connections is a curated MCP menu: GitHub, Notion, Linear, Sentry, Stripe, Supabase, Context7, Neon, plus every configured server. It shows connection state, starts the server's own OAuth/credential flow, disconnects, and removes.
- Small fixes can still use the normal edit-and-test flow. The plan path is for behavior changes, ambiguous requirements, and delegated work.

It is **not** an autonomous OpenSpec runner. It does not create branches or publish issues without an explicit confirmation, and `plan_write` cannot write outside the change folder. The human/agent workflow lives in [`machina/core/openspec_workflow.md`](machina/core/openspec_workflow.md), [the shared workflow](docs/agents/domain.md), and [the issue tracker guide](docs/agents/issue-tracker.md).

### Built-in change review

The Changes screen is prompt-centric, not commit-centric. At the start of a turn the harness opens a workspace snapshot; file-tool writes copy the previous bytes into it. At turn end the snapshot is finalized with post-write hashes, so the prompt, the files it touched, and the review stay together even when later prompts touch the same files.

Two review engines share one record shape:

- **Rules**: deterministic checks over the diff (secrets, dangerous permissions, bare exceptions, unsafe deserialization, SQL construction, and similar patterns).
- **Model**: a read-only reviewer that receives the stable diff and returns severity-ranked findings; findings that cite lines outside the diff are omitted, and truncated diffs are disclosed.

Findings are stored per snapshot. **Fix in Chat** queues a normal steering message through the shared turn engine; it does not silently apply a patch. Any actual edit still passes the ordinary permission broker, including digest-bound approval when the policy asks for it. This is the permissioned apply path.

`review-readonly` is a deterministic task class in [`machina/core/intent.py`](machina/core/intent.py) and [`machina/core/task_descriptor.py`](machina/core/task_descriptor.py); it pins the request to read-only scope. [`machina/controller/complexity.py`](machina/controller/complexity.py) scores that class for routing. The controller package is triage and scoring, not a separate reviewer loop; parts of it are wired into routing and the meta-harness, while the README does not claim a fully wired controller.

CodeRabbit is **research input only**: [`internal/docs/RESEARCH_CODERABBIT_2026-11-25.md`](internal/docs/RESEARCH_CODERABBIT_2026-11-25.md). It is not installed and not a hosted Machina integration. The built-in review pipeline reproduces the local parts that matter here — diff-scoped review runs, severity findings, handled-finding state, and a handoff back to the conversation — but not CodeRabbit's hosted service, GitHub app, or external review corpus.

<p align="center">
  <img src="docs/assets/readme/section-notch.svg" width="100%" alt="The agent surface. Same engine. Native notch.">
</p>

## What it feels like

Maki is the agent surface: a native macOS notch client over the same engine. The capture below is from the local Machina notch app.

<p>
  <img src="docs/assets/readme/maki-closeup.png" width="100%" alt="Real Maki close-up: the awake Now surface with Nothing needs you, the Pinegrove Spotify cover, For you, and the Google Calendar connect card.">
</p>

*The awake agent surface: Now, the Pinegrove Spotify cover, For you, and the Google Calendar connect card. Talk, Work, His world, and the approvals surface are the same engine. Captures are grayscale; amber is reserved for permission and listening states.*

> Screenshot provenance: the TUI and Maki images are captures from the local build on 2026-11-30. The TUI was captured with the mono skin and desaturated to the house mono palette; its window title and username are cropped out. Maki captures are grayscale; amber is reserved for permission and listening states. The old light browser-UI evidence is not the app and is no longer used. See [asset provenance](docs/assets/readme/PROVENANCE.md).

<p align="center">
  <img src="docs/assets/readme/section-proof.svg" width="100%" alt="Real captures. Real limits. Captures, evidence, and the limits that apply.">
</p>

## Feature matrix and evidence

Status is about this checkout, not a roadmap. "Partial" means the capability exists with a documented limit.

| Area | Status | Evidence | Honest limit |
| --- | --- | --- | --- |
| Durable database state | Implemented | [`machina/db/schema.sql`](machina/db/schema.sql), [`resident_schema.sql`](machina/db/resident_schema.sql), [`schema audit tests`](tests/test_db_schema_audit_fixes.py) | Durability depends on PostgreSQL; DB-less mode is single-process only |
| Bounded context projection | Implemented | [`request_gate.py`](machina/core/request_gate.py), [`projection.py`](machina/core/projection.py), [`test_request_projection_threading.py`](tests/test_request_projection_threading.py) | The gate can refuse a request that cannot fit protected material |
| Memory, retrieval, forgetting | Implemented, evidence-dependent | [`memory/`](machina/memory), [`test_post_turn_memory.py`](tests/test_post_turn_memory.py), [`test_memory_forgetting.py`](tests/test_memory_forgetting.py) | Extraction can be wrong; approval is opt-in |
| RSI / growth | Implemented, bounded | [`memory/rsi.py`](machina/memory/rsi.py), [`growth_schema.sql`](machina/db/growth_schema.sql), [`test_experience_brief.py`](tests/test_experience_brief.py) | Strategy/skill weighting only; no model or permission rewrite |
| Delegation and peer messages | Implemented | [`orchestrator.py`](machina/core/orchestrator.py), [`peer_message.py`](machina/tools/peer_message.py), [`test_peer_message.py`](tests/test_peer_message.py) | Children cannot recursively delegate; peer data is not authority |
| Skills and agents | Implemented | [`machina/skills/`](machina/skills), [`machina/bundled_agents/`](machina/bundled_agents), [`test_skill_catalog.py`](tests/test_skill_catalog.py) | Skill selection is metadata-ranked; bodies load on demand |
| Workbench editor and Problems | Implemented | [`ui/src/features/workspace.ts`](ui/src/features/workspace.ts), [`editor-problems.test.ts`](ui/test/editor-problems.test.ts) | TUI workspace; not a general IDE extension host |
| Change review and diff | Implemented | [`workspace/reviews.py`](machina/workspace/reviews.py), [`snapshots.py`](machina/workspace/snapshots.py), [`test_review_model.py`](tests/test_review_model.py) | Per-prompt snapshots; review does not auto-apply |
| OpenSpec plan graph | Implemented | [`plan/`](machina/plan), [`tools/plan.py`](machina/tools/plan.py), [`tools/openspec.py`](machina/tools/openspec.py), [`test_plan.py`](tests/test_plan.py) | Reviewed writes, Work tasks, worker links, archive; issue publication is separate |
| Hosting and remote | Implemented, operator-run | [`docs/REMOTE_HOST.md`](docs/REMOTE_HOST.md), [`docs/REMOTE_MOBILE.md`](docs/REMOTE_MOBILE.md), [`test_remote_mobile.py`](tests/test_remote_mobile.py) | No hosted service or SLA; TLS edge is yours |
| Native notch | Implemented for macOS | [`notch/`](notch/README.md), [`test_notch_gateway_transport.py`](tests/test_notch_gateway_transport.py) | Developer ID signing and notarization remain open |
| CodeRabbit | Research only | [`RESEARCH_CODERABBIT_2026-11-25.md`](internal/docs/RESEARCH_CODERABBIT_2026-11-25.md) | Not installed, not hosted, not a shipped integration |

## Safety and limits

Machina is an authorization and state-management system, not a host sandbox by default. `ask` mode is a policy choice; host execution still runs with your privileges unless an actual sandbox backend is selected.

| Boundary | Current behavior |
| --- | --- |
| Provider data | Providers receive the prompts and tool results sent to them. |
| Approval | Digest-bound, one-shot, revalidated before execution; a changed file revision needs fresh review. |
| Local authority | HTTP `/rpc` refuses host credentials and interop execution; keep PostgreSQL and Docker sockets off untrusted networks. |
| Plugins and connectors | Plugins run in-process with host privileges; connector actions follow the permission policy and reviewed scopes. |
| Remote devices | Device tokens are narrow, revocable, capped at `ask`, and rejected on operator routes. TLS is your edge. |
| Resident activity | Bounded and opt-in; a model-driven cycle, not sentient behavior or a 24-hour claim. |
| Failure semantics | Cancellation cannot reverse an external side effect; a crash cannot prove whether an effect completed. |
| Review | A finding is a review result, not an applied patch or a guarantee that the code is correct. |

There is no hosted service, no SLA, no comparative benchmark claim, and no claim that redaction identifies every transformed secret. Read [SECURITY.md](SECURITY.md), [remote mobile limits](docs/REMOTE_MOBILE.md#limitations-and-deferred-work), and [resident limits](docs/RESIDENT.md#next) before exposing an interface or enabling autonomous work.

## Go deeper

- [Technical README](docs/TECHNICAL.md) — data model, lifecycle, authority, APIs, workbench, review, testing, and known limits
- [Product context](PRODUCT.md) and [design principles](DESIGN.md)
- [Security model](SECURITY.md) and [operations](OPERATIONS.md)
- [Maki acceptance checks](docs/MAKI_AND_HARNESS_DONE.md) and [motion spec](docs/MAKI_MOTION_SPEC.md)
- [Turn ownership ADR](docs/adr/0001-harness-as-state-machine.md), [one core ADR](docs/adr/0002-single-core-many-surfaces.md), [approval ADR](docs/adr/0003-digest-bound-approvals.md)
- [Deep audit index](docs/audit/2026-11-29/README.md) — historical findings with scoped fix waves
- Social cuts: [60-second](docs/assets/readme/machina-trailer.mp4) · [vertical](docs/assets/readme/machina-vertical.mp4) — earlier HyperFrames promo

## License

See [LICENSE](LICENSE).
