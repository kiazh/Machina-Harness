# Machina

## Quick start

**macOS / Linux**

```bash
curl -fsSL https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.sh | bash
```

**Windows PowerShell (native; no WSL required)**

```powershell
irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex
```

The installer hands off to first-run Setup and provisions the Python
environment, terminal UI, local configuration, and database schema. If schema
setup fails, it stops instead of reporting success. Then launch the terminal UI
and verify the install:

```bash
machina
machina doctor
```

See [Operations](OPERATIONS.md) for manual deployment and the
[Technical README](docs/TECHNICAL.md) for internals.

Machina is a self-hosted, local-first agent harness. It treats the model as the stateless part of a turn: PostgreSQL keeps the conversation, context, evidence, memory, approvals, and usage, while the engine decides what the model sees and what actions may run.

## Why Machina exists

Chat wrappers are good at streaming text. Machina is built for work that outlives a chat window: interrupted turns, changed files, large histories, delegated tasks, scheduled activity, and external effects that need review.

```mermaid
flowchart LR
  subgraph WRAPPERS[Chat wrapper shape]
    W1[Prompt] --> W2[Model]
    W2 --> W3[Answer]
    W3 --> W4[Local chat log]
  end
  subgraph MACHINA[Harness shape]
    M1[Prompt] --> M2[Owned turn]
    M2 --> M3[Durable state]
    M3 --> M4[Bounded model view]
    M4 --> M5[Model]
    M5 --> M6[Reviewed effects]
    M6 --> M3
  end
```

The difference is not a larger prompt. It is a durable state machine around the prompt: turns have owners, actions have authority, and evidence can be retained without being loaded all at once.

| If work is interrupted… | Machina keeps… |
| --- | --- |
| The process dies | Committed context, approvals, usage, and a turn claim that can expire |
| Context no longer fits | Archived history plus a bounded projection and recoverable artifacts |
| A reviewed file changes | A digest that binds approval to the reviewed revision |
| Several agents work in parallel | Child sessions, delegation records, and a peer mailbox |
| A device reconnects | A cursor over persisted events for mobile-started turns |

## What makes it different

All items below exist in this checkout. Details and limits are in the [technical README](docs/TECHNICAL.md).

| Capability | What it is |
| --- | --- |
| One core, many surfaces | Terminal UI, CLI, HTTP/SSE, MCP clients, ACP editors, and external harnesses reach the same turn engine. |
| Durable context | PostgreSQL stores typed context; the request gate fits a bounded projection into the model window. |
| Memory lifecycle | Claims carry provenance and can be reviewed, retrieved, corrected, or forgotten. |
| Reviewed authority | Explicit modes, scoped grants, digest-bound approvals, and one-shot execution. |
| Delegation | Child agents run in their own sessions; running siblings can coordinate through `peer_message`. |
| Skills and agents | Catalog-first skill selection with on-demand bodies, plus bundled and user-defined agent definitions. |
| OpenSpec inspection | A read-only workspace tool lists specs, checks structure and conflicts, and drafts issue text for approval. |
| Maki resident | A dedicated session with a stable persona, bounded personal activity, and a native macOS notch client. |
| Narrow mobile facade | Pair a device, start detached turns, watch SSE, and resolve approvals without exposing generic RPC. |
| Local-first operation | You run the database, provider connections, gateway, and any remote TLS edge. |

CodeRabbit research notes exist in `internal/docs/`, but CodeRabbit is **not** a shipped Machina integration. There is no hosted Machina SLA and no comparative benchmark claim here.

## Architecture in pictures

### One turn

A turn begins with an owned claim. The engine prepares context, calls the model, and only runs tool effects that pass the permission broker. Durable writes and ownership release happen before a terminal result is reported.

```mermaid
sequenceDiagram
  actor Human
  participant Surface
  participant Edge as Protocol edge
  participant Engine as Turn engine
  participant DB as PostgreSQL
  participant Model as Provider
  participant Broker as Permission broker
  participant Tool

  Human->>Surface: submit prompt
  Surface->>Edge: turn request
  Edge->>Engine: acquire owned turn
  Engine->>DB: persist input
  Engine->>DB: read bound history and evidence
  loop model step
    Engine->>Model: bounded request
    Model-->>Engine: answer or tool calls
    opt tool proposed
      Engine->>Broker: check canonical action
      opt review required
        Broker->>DB: store approval
        Engine-->>Surface: show approval card
        Human->>Surface: decide
        Surface->>Broker: record decision
      end
      alt permitted
        Broker-->>Engine: stamped execution context
        Engine->>Tool: run action
        Tool-->>Engine: result
        Engine->>DB: record result and artifact
      else denied
        Broker-->>Engine: no effect
      end
    end
  end
  Engine->>DB: flush records and release claim
  Engine-->>Edge: terminal outcome
```

Interactive approval waits renew the claim without holding a database transaction. Headless and mobile turns can pause on a durable approval and later resume the exact reviewed action with a fresh claim; resuming is not replaying the old model stream.

### Durable context and bounded projection

Evidence is kept in PostgreSQL, while the model sees a window-sized projection. Compaction archives displaced history and writes a checkpoint; it is separate from request fitting.

```mermaid
flowchart LR
  DB[(Context chunks, archives, checkpoint)]
  RETRIEVE[Retrieval by session and budget]
  SKILLS[Skill catalog and selected bodies]
  MEM[Memory claims]
  GATE[Request gate]
  MODEL[Provider request]

  DB --> RETRIEVE
  SKILLS --> GATE
  MEM --> GATE
  RETRIEVE --> GATE
  DB --> GATE
  GATE -->|fitted messages and tools| MODEL
  GATE -->|discloses omissions or refuses| Surface[Surface]
  MODEL -->|new turn records| DB
```

The gate protects required material and can refuse a request that cannot fit. Reducers summarize eligible oversized output, but only after the exact output is retained as an artifact.

### Memory and artifacts

Memory is a set of reviewable claims, not a rewrite of the transcript. Artifacts retain exact tool output so reduced views can be paged back with authorized reads.

```mermaid
flowchart TD
  TURN[Turn and tool results] --> CONSOLIDATE[Consolidation]
  CONSOLIDATE --> CANDIDATES[Candidates with provenance]
  CANDIDATES --> REVIEW{Optional review}
  REVIEW -->|approve| MEM[(Memories)]
  REVIEW -->|reject| REJECTED[Discarded]
  MEM --> RETRIEVE[Budgeted retrieval]
  RETRIEVE --> PROMPT[Next prompt]
  TURN --> LARGE{Oversized result}
  LARGE -->|retain first| ART[(Tool artifact)]
  ART --> VIEW[Reduced view]
  VIEW --> PROMPT
  PROMPT --> READ[artifact_read can page original]
  READ --> ART
```

Extraction can be wrong and retrieval can miss evidence. Operators can inspect, forget, or correct memory independently of the conversation. See [memory digest notes](docs/MEMORY_DIGEST.md) and [token efficiency notes](docs/TOKEN_EFFICIENCY.md).

### Tools, permissions, and approvals

Tool names are not authority. Every registration declares effects; the policy evaluates a canonical action and the broker issues execution context only after the action is allowed.

```mermaid
flowchart TD
  CALL[Model proposes tool call] --> SCHEMA[Registry schema and effects]
  SCHEMA --> POLICY[Mode and policy check]
  POLICY --> RISK{Needs human review}
  RISK -->|no| STAMP[Stamp execution authority]
  RISK -->|yes| DIGEST[Build approval digest]
  DIGEST --> CARD[Approval card]
  CARD --> DECISION{Human decides}
  DECISION -->|approve| RECHECK[One-shot claim and revalidate]
  DECISION -->|deny| BLOCK[No effect]
  RECHECK --> STAMP
  STAMP --> EFFECT[Workspace, process, browser, connector, or MCP effect]
  EFFECT --> RESULT[Result and durable record]
```

Digest v3 binds the operation, mode, capabilities, canonical targets, arguments or shell payload, working directory, network declarations, content digest, workspace identity, and applicable file base revision. A changed revision invalidates approval. See [SECURITY.md](SECURITY.md).

### Delegation and peer agents

Delegation creates a real child session and an `agent_messages` record. A child can list running siblings, send short updates, read an inbox of untrusted peer context, or ask its parent a blocking question.

```mermaid
flowchart LR
  PARENT[Parent turn] --> ORCH[Orchestrator]
  ORCH --> C1[Child session A]
  ORCH --> C2[Child session B]
  ORCH --> C3[Child session C]
  C1 -->|peer_message send| MAIL[(delegation_peer_messages)]
  MAIL -->|inbox| C2
  C3 -->|ask_parent| PARENT
  C1 --> DB[(agent_messages and usage)]
  C2 --> DB
  C3 --> DB
```

Peer access is restricted to running siblings of the same parent. The mailbox does not grant host authority, and peer messages are treated as data rather than instructions. See [ECC agents](docs/ECC_AGENTS.md) and [routing](docs/ROUTING.md).

### Resident autonomy

Maki is a normal Machina session with an identity and policy layer, not a second agent runtime. Optional personal activity is a bounded cycle through the same turn engine.

```mermaid
flowchart TD
  TICK[Heartbeat tick] --> DUE{Activity due and enabled}
  DUE -->|no| IDLE[Rest]
  DUE -->|yes| CLAIM[Claim Maki session]
  CLAIM --> ADMIT[Check daily token, cost, and storage reservation]
  ADMIT --> SELF[Read bounded self-model and motivation]
  SELF --> PROMPT[One tool-free model call]
  PROMPT --> ARTIFACT[Write one fixed-name artifact through broker]
  ARTIFACT --> RECORD[Save checkpoint, reflection, and memory]
  RECORD --> NEXT[Schedule next cycle]
  IDLE --> TICK
  NEXT --> TICK
```

The cycle has no model-facing shell, connector, browser, screen, or microphone tools. It can rest, continue a project, or start a small bounded one; external content is evidence, never authority. See [Maki](docs/RESIDENT.md) and [what done looks like](docs/MAKI_AND_HARNESS_DONE.md).

### Remote, mobile, and the notch

The desktop notch uses a local token and loopback gateway. A phone uses a separately paired bearer token and a narrow mobile facade; it cannot call generic `/rpc` or reach host credentials.

```mermaid
flowchart LR
  NOTCH[macOS notch] -->|0600 local token| GW[Machina gateway]
  PHONE[Paired phone] -->|TLS edge| API[HTTP API]
  API --> MOBILE[/api/v1/mobile facade/]
  MOBILE --> GW
  MOBILE --> EVENTS[(SSE plus turn events)]
  PHONE --> EVENTS
  GW --> CORE[Shared turn engine]
  API --> CORE
  CORE --> DB[(PostgreSQL)]
```

Device turns are detached from the HTTP request and capped at `ask` authority. There is no bundled PWA, push notification sender, or mobile cancel/steer path yet. See [remote mobile](docs/REMOTE_MOBILE.md).

### Deployment topology

Machina runs under operator control. The default deployment keeps the API on loopback and adds a private tunnel or TLS proxy only where remote access is intended.

```mermaid
flowchart TB
  CLI[Local CLI and TUI] --> GW
  NOTCH[Notch app] --> GW
  GW[Gateway stdio JSON-RPC] --> ENGINE
  API[HTTP API and SSE] --> ENGINE
  EDGE[Optional tunnel or TLS proxy] --> API
  PHONE[Phone] --> EDGE
  MCP[MCP clients] --> HEADLESS[Headless CLI]
  ACP[ACP editors] --> ENGINE
  HEADLESS --> ENGINE
  ENGINE[(Turn engine)] --> PG[(PostgreSQL and pgvector)]
  ENGINE --> PROVIDERS[Connected model providers]
  ENGINE --> WORLD[Workspace, processes, connectors, MCP tools]
```

Compose provides a loopback-bound app plus PostgreSQL with pgvector. It does not mount the Docker socket, so terminal sandbox execution is unavailable in that deployment shape. See [OPERATIONS.md](OPERATIONS.md#configuration-contract).

### The whole system

This is the connection map: surfaces enter through protocol adapters, the engine owns state transitions, and modules share the same durable database.

```mermaid
flowchart TB
  subgraph SURFACES[Surfaces]
    TUI[Terminal UI]
    CLI[CLI]
    HTTP[HTTP and SSE]
    MOBILEAPP[Paired phone]
    MCPAPP[MCP client]
    ACPAPP[ACP editor]
    NOTCHAPP[macOS notch]
  end
  subgraph EDGE[Protocol edge]
    GATEWAY[Gateway RPC]
    REST[HTTP API]
    HEADLESSAPP[Headless CLI]
    MCPBRIDGE[MCP bridge]
    ACPBRIDGE[ACP bridge]
  end
  subgraph CORE[Shared core]
    LIFECYCLE[Turn lifecycle]
    ENGINEAPP[Turn engine]
    CONTEXT[Context projection]
    MEMORYAPP[Memory]
    PERMS[Permission broker]
    TOOLSAPP[Tool batch]
    ROUTER[Model router]
    RESIDENT[Maki resident]
  end
  PG[(PostgreSQL)]
  WORLDAPP[Workspace and external effects]
  PROVIDERAPP[Provider APIs]

  TUI --> GATEWAY
  NOTCHAPP --> GATEWAY
  CLI --> HEADLESSAPP
  MOBILEAPP --> REST
  HTTP --> REST
  MCPAPP --> MCPBRIDGE
  ACPAPP --> ACPBRIDGE
  MCPBRIDGE --> HEADLESSAPP
  GATEWAY --> LIFECYCLE
  REST --> LIFECYCLE
  HEADLESSAPP --> LIFECYCLE
  ACPBRIDGE --> LIFECYCLE
  LIFECYCLE --> ENGINEAPP
  ENGINEAPP --> CONTEXT
  ENGINEAPP --> MEMORYAPP
  ENGINEAPP --> PERMS
  ENGINEAPP --> TOOLSAPP
  ENGINEAPP --> ROUTER
  ENGINEAPP --> RESIDENT
  CONTEXT --> PG
  MEMORYAPP --> PG
  PERMS --> PG
  TOOLSAPP --> PG
  ROUTER --> PG
  RESIDENT --> PG
  LIFECYCLE --> PG
  ROUTER --> PROVIDERAPP
  TOOLSAPP --> WORLDAPP
```

## What it feels like

| Place | What you do there |
| --- | --- |
| **Now** | See Maki's current state, worker activity, and items waiting for a decision. |
| **Talk** | Press Option–Space to open the conversation, type or use the mic button, and read the real reply; the same conversation is available from the terminal. |
| **His world** | Inspect Maki's projects, artifacts, interests, and saved personal work. |
| **Work** | Follow active workers, inspect results, and resolve approvals. |
| **Terminal** | Drive the full harness: prompts, routing, modes, sessions, skills, memory, and diagnostics. |

The notch is a native macOS Swift client. It uses a loopback gateway token, stable local signing to preserve macOS permissions across rebuilds, and no host credentials. Developer ID signing and notarization remain open work. See [notch/README.md](notch/README.md).

## Safety and limits

Machina is an authorization and state-management system, not a host sandbox by default. `ask` mode is a policy choice; host execution still runs with the operator's privileges unless an actual sandbox backend is selected.

| Boundary | Current behavior |
| --- | --- |
| Provider data | Providers receive the prompts and tool results sent to them. |
| Approval | Digest-bound, one-shot, and revalidated before execution; a changed file revision needs fresh review. |
| Local authority | The HTTP `/rpc` surface refuses host credentials and interop execution; keep PostgreSQL and Docker sockets off untrusted networks. |
| Plugins and connectors | Plugins run in-process with host privileges; connector actions follow the permission policy and reviewed scopes. |
| Remote devices | Device tokens are narrow, revocable, capped at `ask`, and rejected on operator routes. TLS is the operator's edge. |
| Resident activity | Bounded and opt-in; it is a model-driven cycle, not sentient behavior or a 24-hour verified claim. |
| Failure semantics | Cancellation cannot reverse an external side effect, and a crash cannot prove whether an effect completed. |

There is no hosted service, no SLA, no comparative benchmark result, and no claim that redaction can identify every transformed secret. Read [SECURITY.md](SECURITY.md), [remote mobile limits](docs/REMOTE_MOBILE.md#limitations-and-deferred-work), and [resident limits](docs/RESIDENT.md#next) before exposing an interface or enabling autonomous work.

## Go deeper

- [Technical README](docs/TECHNICAL.md) — data model, lifecycle, authority, APIs, testing, and known limits
- [Product context](PRODUCT.md) and [design principles](DESIGN.md)
- [Security model](SECURITY.md) and [operations](OPERATIONS.md)
- [Maki acceptance checks](docs/MAKI_AND_HARNESS_DONE.md) and [motion spec](docs/MAKI_MOTION_SPEC.md)
- [Turn ownership ADR](docs/adr/0001-harness-as-state-machine.md), [one core ADR](docs/adr/0002-single-core-many-surfaces.md), [approval ADR](docs/adr/0003-digest-bound-approvals.md)
- [Deep audit index](docs/audit/2026-11-29/README.md) — historical findings with scoped fix waves

## License

See [LICENSE](LICENSE).
