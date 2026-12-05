# Machina

**A self-hosted agent harness where PostgreSQL owns the work and the model sees a bounded projection of it.**

<p align="center">
  <a href="docs/assets/readme/machina-harness-tour.mp4"><img src="docs/assets/readme/readme-hero.gif" width="760" alt="Animated Machina hero: the name, the promise, and a state line from session to PostgreSQL with memory/RSI and delegation branches, ending on a small real TUI and notch inset."></a>
</p>

**Watch the 90-second harness tour** — real mono TUI + Maki captures + motion graphics. [MP4](docs/assets/readme/machina-harness-tour.mp4) · [9-second loop](docs/assets/readme/readme-hero.mp4) · [static poster](docs/assets/readme/harness-tour-poster.png) · [asset provenance](docs/assets/readme/PROVENANCE.md).

Machina is a terminal workbench and agent runtime. Sessions, context, memory, goals, approvals, usage, and retained tool artifacts live in PostgreSQL. The runtime assembles each model request from the context available to that turn.

## Get started

**Homebrew**

```bash
brew tap kiazh/machina
# Homebrew 7+ requires trust for third-party formulas.
brew trust --formula kiazh/machina/machina-harness
brew install kiazh/machina/machina-harness
machina
```

**npm or Bun**

```bash
npm install -g https://github.com/kiazh/Machina-Harness/releases/download/v2.4.2/machina-harness-2.4.2.tgz
# Or use Bun with Node.js 22.19+ available:
bun add -g https://github.com/kiazh/Machina-Harness/releases/download/v2.4.2/machina-harness-2.4.2.tgz
machina
```

Choose one package manager. The first `machina` launch verifies the pinned release, runs Setup, and opens the workbench after Setup succeeds.

### Shell installers

**macOS / Linux**

```bash
curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash
```

**Windows PowerShell (native; no WSL required)**

```powershell
irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex
```

The installer provisions the runtime and checks the database. Run Setup to finish configuration and connect a model provider, then open the workbench. You can run `machina doctor` to inspect installation health.

```bash
machina setup
machina
```

Manual deployment lives in [Operations](OPERATIONS.md). Internals live in the [Technical README](docs/TECHNICAL.md).

## Contents

- [Why this is different](#why-this-is-different)
- [How the agent works](#how-the-agent-works)
- [A real workbench, not just chat](#a-real-workbench-not-just-chat)
- [OpenSpec and change review](#openspec-and-change-review)
- [What it feels like](#what-it-feels-like)
- [Feature matrix and evidence](#feature-matrix-and-evidence)
- [Measured results](#measured-results)
- [Safety and limits](#safety-and-limits)
- [Go deeper](#go-deeper)

<p align="center">
  <img src="docs/assets/readme/section-why.svg" width="100%" alt="Where the work lives. Durable state, not a chat log.">
</p>

## Why this is different

Machina tracks each turn as an owned operation over durable state. Each prompt contains a bounded view of that state, including the recent conversation and relevant evidence.

| If work is interrupted… | Machina keeps… |
| --- | --- |
| The process dies | Committed context, approvals, usage, goals, and a turn claim that expires safely |
| Context no longer fits | Archived history plus a bounded projection and recoverable artifacts |
| A reviewed file changes | A digest that binds approval to the reviewed revision |
| Several workers run in parallel | Child sessions, a delegation ledger, a team mesh, and a peer mailbox |
| A device reconnects | A cursor over persisted events for mobile-started turns |
| A session is unloaded | Identity, memory, projects, artifacts, and the next turn can be rebuilt from PostgreSQL |

- **Durable state, not a chat log.** Identity, sessions, context, memory, goals, approvals, usage, artifacts, devices, and RSI rows survive unload and restart in PostgreSQL. See [`machina/db/`](machina/db).
- **Recoverable context.** Earlier evidence can be retrieved from the transcript or archive. The request gate can refuse a request when its protected material cannot fit. See [`request_gate.py`](machina/core/request_gate.py).
- **A workbench, not just a prompt box.** Editor, LSP intelligence, Problems, per-prompt diffs, review findings, and live session/agent/shell/tool status. See [the workbench section](#a-real-workbench-not-just-chat).
- **Reviewed authority.** Tool names are not permissions; canonical actions carry effects, scopes, and digest-bound approvals. See [`permissions/`](machina/permissions).
- **Delegation with a ledger.** Child sessions have their own turns and claims; the parent keeps `agent_messages`, team events, and subtree usage. See [`orchestrator.py`](machina/core/orchestrator.py).
- **Memory and RSI.** Reviewable claims, retrieval with provenance, correction/forgetting, and bounded strategy/skill adaptation. See [memory and RSI](#memory-rsi-and-growth).
- **Shared conversation runtime.** Terminal, CLI chat, HTTP streaming, ACP, mobile, and the notch use the shared turn lifecycle. The MCP server exposes tools to external clients. See [one system](#one-system-many-surfaces).

The model still makes mistakes, providers still receive what you send them, and local execution still uses your privileges. Those limits are listed [below](#safety-and-limits).

<p align="center">
  <img src="docs/assets/readme/section-loop.svg" width="100%" alt="A turn is a transaction. Claim, project, act, settle, release.">
</p>

## How the agent works

Each diagram is deliberately small. The precise contracts, tables, and failure semantics are in the [Technical README](docs/TECHNICAL.md).

### One turn

The turn driver acquires a session claim and uses `TurnLifecycle` to attach the agent, renew ownership, and run through `TurnEngine`. Context preparation loads the working history and stages the user record. The agent loop handles model calls and tools, and turn cleanup releases the matching owner token.

```mermaid
sequenceDiagram
  participant Client as Turn driver
  participant Life as TurnLifecycle
  participant DB as PostgreSQL
  participant Agent as TurnEngine and agent
  participant Model as Model provider
  participant Tools as Tool batch and broker

  Client->>Life: Submit prompt and claim session
  Life->>DB: Record claim
  Life->>Agent: Start turn
  Agent->>DB: Load context
  loop Model and tool steps
    Agent->>Model: Send fitted request
    Model-->>Agent: Return text or tool calls
    opt Tool calls
      Agent->>Tools: Validate and authorize batch
      Tools-->>Agent: Results or approval pause
    end
  end
  Agent->>DB: Flush records and settle usage
  Client->>Life: Close turn
  Life->>DB: Release matching claim
  Life-->>Client: Finish cleanup
```

Claims live in `sessions.claim_owner / claim_kind / claim_expires_at`; renewal is separate from the request path. Interactive approval waits do not hold a database transaction. Headless and mobile turns can pause on a durable approval and later resume the exact reviewed action with a fresh claim.

### Durable context and bounded projection

History is stored as typed context chunks and archived chunks. Before each provider call, the request gate fits messages and tool definitions to the effective window, protects required material, and discloses omissions. Continuity folding can leave older turns in the durable transcript outside the active window. Scoped retrieval searches those folded turns alongside archived rows and can return the original excerpt. Archival and request projection each have their own budget.

```mermaid
flowchart TB
  LIVE["Recent transcript"] --> PREP["Prepare context"]
  HIST["Folded dialogue and archive"] --> RECALL["Scoped evidence lookup"]
  DOCS["Indexed documents and memory"] --> PREP
  RECALL --> PREP
  PREP --> GATE["Fit request and tool schemas"]
  ART["Verified retained artifacts"] --> GATE
  GATE -->|fits| MODEL["Model provider"]
  GATE -->|protected content exceeds limit| REFUSE["Report refusal"]
  MODEL --> LOOP["Agent loop"]
  LOOP -->|committed records| LIVE
  LIVE -->|continuity fold or archival| HIST
```

Oversized eligible tool output is retained exactly before a reduced view is published. `artifact_read` can page the original back. If retention fails, the fallback says the loss is unrecoverable instead of pretending the output is recoverable.

### Tool batch and authority

A model's tool calls are planned and validated as one batch, started in request order, and executed with bounded concurrency. The broker evaluates the canonical action and its declared effects before execution. A review-required action produces a durable approval. An interactive driver can wait for a decision, while a headless driver can return a resumable pause.

```mermaid
flowchart TD
  CALLS["Model tool calls"] --> PLAN["Plan and validate batch"]
  PLAN --> START["Publish starts in request order"]
  START --> AUTH{"Authorize each call within bounded concurrency"}
  AUTH -->|allowed| EXEC["Stamp scope and execute"]
  AUTH -->|denied| DENY["Return denial"]
  AUTH -->|review required| APPROVAL["Persist approval"]
  APPROVAL -->|interactive| WAIT["Wait for decision"]
  APPROVAL -->|headless| PAUSE["Return resumable pause"]
  WAIT -->|approve| CHECK["Claim approval once and revalidate"]
  PAUSE -->|approved resume| CHECK
  WAIT -->|deny| DENY
  CHECK -->|valid| EXEC
  CHECK -->|stale or invalid| DENY
  EXEC --> RETAIN["Retain eligible output before publishing a reduced view"]
  RETAIN --> RECORD["Record results in provider order"]
  DENY --> RECORD
```

The digest binds operation, mode, capabilities, targets, arguments or shell payload, working directory, network declarations, content digest, workspace identity, and the applicable file base revision. A changed revision invalidates the approval. See [SECURITY.md](SECURITY.md).

### Delegation and the worker ledger

Delegation creates a real child session and an `agent_messages` row. A child has its own turn and claim; the parent keeps a ledger of the task and result. Running siblings can share short updates through `delegation_peer_messages` and `delegation_team_events`, or ask the parent a blocking question. Peer content is untrusted context, not authority.

```mermaid
flowchart TB
  PARENT["Parent session"] --> ORCH["Orchestrator"]
  ORCH --> LEDGER[("agent_messages")]
  ORCH -->|create child and claim turn| A["Child A"]
  ORCH -->|create child and claim turn| B["Child B"]
  A -->|peer message| MAIL[("Peer mailbox")]
  MAIL -->|receive| B
  B -->|blocking question| PARENT
  A --> TEAM[("Team events and subtree usage")]
  B --> TEAM
  A -->|task outcome| LEDGER
  B -->|task outcome| LEDGER
```

Active concurrency is capped by `max_delegate_concurrency` (default 8). Product child agents cannot recursively delegate. The parent's authority is inherited narrowly; the mailbox never grants host authority.

### Memory, RSI, and growth

Memory is a reviewable claim store, not a transcript rewrite. Post-turn consolidation extracts candidates with provenance, scores and deduplicates them, and either writes them or routes them to optional approval. Retrieval can combine lexical search, embeddings, and entity or time evidence. Dense retrieval and reranking depend on configuration. RSI records the outcome of a turn as an episode and uses bounded strategy and skill weights; it does not rewrite model weights or grant permissions.

```mermaid
flowchart TD
  TURN["Completed turn and tool results"] --> EXTRACT["Extract and deduplicate memory candidates"]
  EXTRACT --> GATE{"Memory approval enabled?"}
  GATE -->|yes| PENDING[("Pending memories")]
  PENDING -->|approved| MEM[("Stored memories")]
  GATE -->|no| MEM
  MEM --> RETRIEVE["Budgeted retrieval"]
  GRAPH["Entity and time evidence"] --> RETRIEVE
  RETRIEVE --> PROMPT["Later request"]
  MEM --> CONTROL["Inspect, correct, or forget"]
  TURN --> RSI[("RSI execution evidence")]
  RSI --> POLICY["Scoped strategy and skill hints"]
  POLICY --> PROMPT
```

Extraction can be wrong and retrieval can miss evidence. Operators can inspect, forget, or correct memory independently of the conversation. RSI is evidence-backed adaptation, not sentience and not autonomous code change. See [memory digest notes](docs/MEMORY_DIGEST.md) and [token efficiency notes](docs/TOKEN_EFFICIENCY.md).

### The resident life cycle

Maki uses a Machina session with a resident profile and policy. The heartbeat checks handoffs and commitments before it considers an opt-in personal cycle. Commitments run through delegated worker turns. Personal cycles use a separately budgeted model call and brokered writes.

```mermaid
flowchart TD
  TICK["Heartbeat tick"] --> READY{"Profile active and session idle?"}
  READY -->|no| WAIT["Wait for another tick"]
  READY -->|yes| UPDATE["Update presence and reflect when due"]
  UPDATE --> DUE{"First eligible activity"}
  DUE -->|project handoff| DISPATCH["Advance authorized handoff"]
  DUE -->|commitment| WORKER["Delegate to a worker turn"]
  DUE -->|none due| WAIT
  DUE -->|personal cycle| CLAIM["Claim session and check budgets"]
  CLAIM --> CHOOSE["Choose an activity with tool-free inference"]
  CHOOSE -->|artifact proposed| WRITE["Brokered write in personal workspace"]
  CHOOSE -->|rest or reflect| SAVE["Record meaningful outcome and next due time"]
  WRITE --> SAVE
```

Personal activity is opt-in and bounded: four hours by default, 12,000 reserved tokens per UTC day, $0.05 estimated cost per UTC day, and 1 MiB lifetime artifact allocation. The personal cycle has no model-facing shell, connector, browser, screen, or microphone tools. See [Maki](docs/RESIDENT.md) and [acceptance checks](docs/MAKI_AND_HARNESS_DONE.md).

### One system, many surfaces

The terminal UI, headless chat, HTTP streaming, ACP, mobile, and notch use Machina's conversation paths. External MCP clients can launch bounded headless chat or delegate work through the MCP server.

```mermaid
flowchart TB
  CLIENTS["Terminal UI and macOS notch"] --> GW["Gateway JSON-RPC"]
  HTTP["HTTP chat and paired phone"] --> SSE["Streaming API"]
  DIRECT["Headless CLI and ACP bridge"] --> CORE["Shared turn lifecycle and engine"]
  GW --> CORE
  SSE --> CORE
  CORE --> AGENT["Agent loop"]
  AGENT --> PROVIDER["Model providers"]
  AGENT --> DB[("PostgreSQL and pgvector")]
  AGENT --> TOOLS["Authorized tools"]
  MCP["External MCP client"] --> EXPORT["Machina MCP server"]
  EXPORT -->|headless chat| CORE
  EXPORT -->|delegation tools| WORKERS["Worker orchestrator"]
  WORKERS -->|child session and claim| AGENT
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
  EDIT["Editor and explorer"] --> GW["Gateway RPC"]
  GW --> FS["Workspace files"]
  GW --> LSP["Language servers"]
  LSP -->|diagnostics and symbols| GW
  GW --> PROBLEMS["Problems and editor feedback"]
  STATUS["Activity panel"] -->|read status| GW
  CHANGES["Changes panel"] --> GW
  GW --> SNAP["Snapshots and diff review"]
  CHANGES -->|Fix in Chat| CHAT["Chat or steering queue"]
  CHAT --> GW
  GW -->|conversation requests| TURN["Shared turn engine"]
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

*Terminal workbench capture from the 2026-11-30 local build showing editor tabs and the status strip.*

## OpenSpec and change review

### OpenSpec plan graph

OpenSpec is integrated as a reviewed plan layer, not an autonomous runner:

- [`machina/tools/openspec.py`](machina/tools/openspec.py) registers `openspec_inspect` with the `fs.read` effect. It lists active changes and baseline capabilities, checks Requirement/Scenario headings and delta/baseline conflicts, finds missing artifacts, and pages tasks, linked GitHub issues, and issue drafts.
- [`machina/tools/plan.py`](machina/tools/plan.py) registers `plan_write` with the `fs.write` effect. It writes only under `openspec/changes/<id>/`, validates delta specs, renders `tasks.md`, and indexes the change for the Work view. The write is approval-bound like any other reviewed file write.
- [`machina/plan/`](machina/plan) keeps the durable index: change status (`draft`, `approved`, `active`, `done`, `archived`), stable task IDs, dependency edges, per-task agent and verification fields, evidence, and the link from a task to the resident goal that executes it. The markdown change folder remains the authoring source.
- Work shows active plans across workspaces and their tasks. A draft must be approved before a task can start. Dependencies block a start until every prerequisite is done; a task can be cancelled and retried; a queued task is labelled Queued before a worker attaches.
- Starting a task queues it through the existing resident worker path. Each task can name its agent and a verification command; the worker reports evidence, and the task cannot be closed without evidence. Worker completion moves it to Review.
- Archiving requires every task to be done, applies the delta specs to `openspec/specs/`, and moves the change into `openspec/changes/archive/`. Archived changes remain available in that directory.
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

## Measured results

- **Long-session retrieval.** On 1,977 scored LoCoMo evidence questions, keyword recall at five rose from **42.5% to 50.6%** while retrieved excerpts fell from **208 to 192 estimated tokens** per question. The benchmark scores evidence retrieval. [Method and results](openspec/changes/rsi-token-economy/design.md)
- **Request preparation.** With 32 retained tool artifacts, batching reduced database calls from **64 to one** and median preparation time from **77–78 ms to about 21 ms**. The before and after requests matched. [Replay details](openspec/changes/rsi-token-economy/design.md)
- **FrontierHarness pilot.** Four selected tasks each had a verifier pass across separate OpenCode Go runs. The pilot used different configurations and has no official rank. [Harbor adapter and reporting](integrations/harbor/README.md)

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

Machina is self-hosted. Redaction can miss transformed secrets. Read [SECURITY.md](SECURITY.md), [remote mobile limits](docs/REMOTE_MOBILE.md#limitations-and-deferred-work), and [resident limits](docs/RESIDENT.md#next) before exposing an interface or enabling autonomous work.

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
