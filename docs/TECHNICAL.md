# Technical README

Audience: engineers evaluating, operating, or extending Machina. This page describes the current checkout. The [public README](../README.md) is the visual introduction; the [deep audit index](audit/2026-11-29/README.md) is historical analysis whose P0/P1 findings were followed by scoped fixes in commit `3569dae7`.

## Scope and implementation status

| Area | Status | Source of truth |
| --- | --- | --- |
| Turn engine, leases, bounded projection, tool broker | Implemented | [`machina/core/`](../machina/core), [`machina/permissions/`](../machina/permissions) |
| Delegation and sibling peer messages | Implemented with parent-scoped access | [`machina/core/orchestrator.py`](../machina/core/orchestrator.py), [`machina/tools/peer_message.py`](../machina/tools/peer_message.py) |
| OpenSpec | Read-only workspace inspection, not a full workflow runner | [`machina/tools/openspec.py`](../machina/tools/openspec.py) |
| Maki resident and opt-in personal activity | Implemented with documented open work | [`RESIDENT.md`](RESIDENT.md) |
| Native notch client | Implemented for macOS; Developer ID signing/notarization open | [`notch/README.md`](../notch/README.md) |
| Mobile facade | Implemented narrow API; no bundled PWA or push | [`REMOTE_MOBILE.md`](REMOTE_MOBILE.md) |
| CodeRabbit | Research notes only; no shipped integration in this checkout | `internal/docs/RESEARCH_CODERABBIT_2026-11-25.md` |
| Sentience, hosted SLA, benchmark superiority | Absent / not claimed | — |

If a claim is not tied to a file or document here, treat it as unverified.

## 1. Architecture and data model

One core turn engine serves the terminal UI, CLI, HTTP/SSE, MCP bridge, ACP bridge, and the resident session. Each surface supplies transport and an approval policy; none gets a separate model loop.

```mermaid
flowchart TB
  SURFACES[Surfaces] --> EDGE[Protocol adapters]
  EDGE --> LIFECYCLE[Turn lifecycle]
  LIFECYCLE --> ENGINE[Turn engine]
  ENGINE --> MODULES[Context, memory, routing, tools, permissions]
  MODULES --> PG[(PostgreSQL)]
  MODULES --> PROVIDERS[Providers]
  MODULES --> WORLD[Workspace and external effects]
  RESIDENT[Resident cycle] --> LIFECYCLE
```

### Durable storage groups

| Group | Representative tables | Purpose |
| --- | --- | --- |
| Sessions and ownership | `sessions`, `context_chunks`, `context_archive` | Business state, `claim_owner` / `claim_kind` / `claim_expires_at`, durable context |
| Memory and learning | `memories`, `pending_memories`, `memory_edges`, `memory_entities`, `persona_memories`, `learning_reviews` | Provenance, review graph, corrections, persona facts |
| Authority | `permission_grants`, `permission_approvals`, `agent_messages` | Grants, one-shot approvals, delegation ledger |
| Work and evidence | `tool_artifacts`, `llm_usage`, `audit_events`, `jobs` | Exact retained output, usage ledger, sanitized audit, scheduled work |
| Identity and residents | `agents`, `user_profiles`, `resident_*` tables | Agent definitions, profiles, self-model, motivation, personal projects |
| Remote and protocol | `client_devices`, `turn_events`, `delegation_peer_messages`, `session_queued_messages` | Paired devices, SSE replay, peer mailbox, steering |
| Optimization | `semantic_cache_entries`, `optimization_shadow_events` | Prompt cache and shadow comparison |

Schema files live in [`machina/db/`](../machina/db). `machina init` is replayable and uses additive, transactional migrations where specified; there are no destructive reverse migrations. Rollback is backup restore, described in [OPERATIONS.md](../OPERATIONS.md#backup-and-restore).

```mermaid
erDiagram
  SESSIONS ||--o{ CONTEXT_CHUNKS : has
  SESSIONS ||--o{ PERMISSION_APPROVALS : requests
  SESSIONS ||--o{ AGENT_MESSAGES : delegates
  AGENT_MESSAGES ||--o{ PEER_MESSAGES : coordinates
  SESSIONS ||--o{ TOOL_ARTIFACTS : retains
  SESSIONS ||--o{ LLM_USAGE : spends
  SESSIONS ||--o{ TURN_EVENTS : replays
  MEMORIES ||--o{ MEMORY_EDGES : links
  PERMISSION_GRANTS ||--o{ PERMISSION_APPROVALS : authorizes
```

### Ownership and fencing

`try_begin_turn` returns an opaque owner token stored in `claim_owner`; expiry reopens the claim. Release matches the token exactly, so a stale worker cannot clear a successor's claim. Interactive waits can renew a live claim; failure to confirm ownership or authority fails protected effects closed. See [`turns.py`](../machina/core/turns.py) and [ADR 0001](adr/0001-harness-as-state-machine.md).

## 2. Turn lifecycle and request gate

The shared path is `TurnLifecycle` → `TurnEngine` → `ReActAgent`. `agent.py` is the facade; `react_loop.py` and `react_phases.py` sequence preparation, model calls, tool handling, answers, cleanup, and terminal policy.

```mermaid
sequenceDiagram
  participant E as Protocol edge
  participant L as Turn lifecycle
  participant C as Context preparer
  participant R as Router
  participant M as Model caller
  participant B as Tool batch
  participant P as Permission broker
  participant D as PostgreSQL

  E->>L: submit
  L->>D: claim session by owner token
  L->>C: prepare session and messages
  C->>D: read durable context and memory
  opt planning or routing
    C->>R: rank connected inventory
  end
  L->>D: persist input before first model call
  loop bounded model steps
    L->>M: fit and call provider
    M-->>L: answer or tool calls
    opt tools
      L->>B: plan batch
      B->>P: authorize each action
      P-->>B: allow, deny, or approval pause
      B->>D: store results and artifacts
    end
  end
  L->>D: settle usage and terminal records
  L->>D: token-matched release
  L-->>E: terminal outcome
```

Key contracts:

- User input is persisted before the first provider call.
- The default `turn_timeout` is 3600 seconds in [`config.py`](../machina/core/config.py); teardown joins are bounded. Cancellation is best effort: resistant tasks, providers, and child processes may continue.
- A successful answer is preserved even if later usage settlement fails; settlement failures are reported separately rather than replacing the answer.
- Interactive approval waits do not hold a database transaction. Headless turns can return a durable pause and resume the exact action later.
- A final release failure can produce `turn.cleanup_pending` instead of a success terminal.

### Context projection

Context preparation gathers history, images, skills, memory, and document evidence. The request gate fits messages and tool definitions to the effective model window. It can disclose omissions or refuse a request that cannot fit without dropping protected material.

Compaction is a separate operation that archives displaced chunks and writes a checkpoint. Oversized eligible tool output is reduced after the exact bytes are retained; [`tool_views.py`](../machina/core/tool_views.py) publishes a recoverable view only after retention succeeds. If storage fails, the fallback discloses the loss rather than pretending the output is recoverable. See [TOKEN_EFFICIENCY.md](TOKEN_EFFICIENCY.md).

## 3. Tool broker, timeouts, cancellation, and artifacts

The registry in [`tools/base.py`](../machina/tools/base.py) infers JSON Schema from function signatures and stores explicit `effects`. Tool names are not authority: the permission policy evaluates effects and the canonical action, not a string match.

```mermaid
flowchart TD
  MODEL[Model tool calls] --> PLAN[Tool batch plans work]
  PLAN --> AUTH[Authorize each canonical action]
  AUTH --> GATE{Needs review}
  GATE -->|no| RUN[Run under stamped authority]
  GATE -->|yes| APPROVAL[Persist approval and wait]
  APPROVAL --> DECIDE[Human decision]
  DECIDE -->|allow| REVALIDATE[One-shot claim and recheck]
  REVALIDATE --> RUN
  DECIDE -->|deny| SKIP[No effect]
  RUN --> RECORD[Record result]
  RECORD --> RETAIN[Retain exact artifact]
  RETAIN --> PUBLISH[Publish reduced or full view]
```

- `ToolBatchExecutor` bounds concurrency, emits starts in request order, and records completions as they become ready. Wrapper or trace failures cannot silently drop a tool call.
- Timeouts are enforced on owned operations, but they are not a guarantee against cancellation-resistant code. Process children and provider streams need their own transport-level handling.
- Results are redacted before persistence. Exact output is stored in `tool_artifacts` before reduced views are published.
- A session-authorized `artifact_read` can page retained artifacts. Retention defaults and quota behavior are in [OPERATIONS.md](../OPERATIONS.md#monitoring-audit-and-retention).
- MCP tools join the registry after an explicit connection; their effects still pass the same broker.

Inspect current schemas with `machina status`, `tool_load`, or `harness_catalog`; the registry is authoritative.

## 4. Authority model

### Modes and grants

| Mode | Meaning |
| --- | --- |
| `ask` | Routine tools may proceed; risky actions ask. Default for new sessions. |
| `workspace` | Project operations proceed; crossing workspace boundaries asks. |
| `sandbox` | Selected isolated runtime; unavailable backends fail closed. |
| `full` | Explicit per-session activation of full host authority; credentials, elevation, and destructive operations still ask. |

`machina mode` sets the persistent default for new sessions. `--revoke` revokes grants and returns to `ask`. Grants are explicit rows with operation/session/target patterns, expiry, and optional action limits. The resident cannot create or extend its own grants; delegated workers inherit only narrow authority from a qualifying parent. See [`permissions/`](../machina/permissions) and [`policy.py`](../machina/permissions/policy.py).

Desktop control follows the session grant. `desktop_confirmation` is `auto` (default: a live full grant opens apps, navigates, clicks, and types without a card), `always` (review every desktop sequence), or `never` (no desktop cards, even outside full). Irreversible external sends always confirm regardless. `agent_thinking` (default `false`) skips hidden reasoning tokens on routine agent steps; set it to `true` for tasks that need deeper planning. Both are ordinary config keys (`machina config set ...` or `~/.machina/config.yaml`).

### Digest-bound approvals

Digest v3 covers tool or operation, mode and backend, capabilities, canonical targets, argv or shell payload, working directory, timeout, network declarations, content digest, workspace identity, and applicable file base revision. The durable approval row separately binds session, agent, and originating turn. The broker claims a matching approval once; the file tool rechecks the reviewed revision before mutation.

```mermaid
flowchart LR
  ACTION[Canonical action] --> DIGEST[Digest v3]
  AP[Approval row] --> MATCH{Scope and one-shot match}
  DIGEST --> MATCH
  MATCH -->|yes| EXEC[Stamp authority and execute]
  MATCH -->|no| ASK[Fresh review]
  FILE[Current file revision] --> RECHECK[Final TOCTOU check]
  RECHECK --> EXEC
```

Earlier digest versions require fresh review. Agents cannot resolve human approvals except under an explicit resident grant. See [ADR 0003](adr/0003-digest-bound-approvals.md) and [SECURITY.md](../SECURITY.md).

## 5. Resident, self-model, motivation, and personal life

Maki is a dedicated session using the normal turn engine with a stable profile, core memory, grants, and a policy layer. Default profile mode is `auto-safe`, mapped to `workspace`; `ask` and `full` map directly.

```mermaid
flowchart TD
  HEARTBEAT[Heartbeat] --> LIFE{Personal activity due}
  LIFE -->|yes| ADMIT[Claim and reserve daily budget]
  ADMIT --> SELF[Bounded self-model]
  SELF --> MOTIVE[Motivation scores]
  MOTIVE --> CHOICE[Continue, start, reflect, share, or rest]
  CHOICE --> CALL[One tool-free provider call]
  CALL --> FILE[One fixed-name artifact through broker]
  FILE --> CHECKPOINT[Project checkpoint and SHA-256 revision]
  CHECKPOINT --> MEMORY[Episodic memory and initiative]
  MEMORY --> NEXT[Next interval]
  LIFE -->|no| REST[Rest]
```

- The self-model holds identity, traits, interests, opinions, intentions, open questions, patterns, and reflection cadence. Identity and traits stay operator-owned; outcomes may gradually adjust other fields from saved evidence.
- Motivation ranks continue, start, reflect, share, and rest candidates. Rest extends scheduling.
- The personal grant permits one action type in `<machina_home>/resident-life`. The model proposes text; the runtime chooses the filename and writes through the existing broker. There is no model-facing shell, connector, browser, screen, or microphone tool.
- Defaults are four hours, 12,000 reserved tokens per UTC day, $0.05 estimated cost per UTC day, and 1 MiB lifetime artifact allocation. Configured prices come from `pricing_table_json`; actual billing depends on the provider.
- Handoff lets Maki inspect and guide an existing Harness session for a bounded time with explicit grants. Approval decisions need a separate session and operation grant.

Full detail and controls are in [RESIDENT.md](RESIDENT.md); acceptance checks are in [MAKI_AND_HARNESS_DONE.md](MAKI_AND_HARNESS_DONE.md).

## 6. Delegation and peer messaging

[`orchestrator.py`](../machina/core/orchestrator.py) creates child sessions, records exchanges in `agent_messages`, applies parent authority, and caps active concurrency with `max_delegate_concurrency`. Product child agents cannot recursively delegate.

`peer_message` in [`peer_message.py`](../machina/tools/peer_message.py) supports `list`, `send`, `inbox`, and `ask_parent`:

- Access requires a running, non-fork child with a live owned turn and a matching delegation row.
- Recipients must be running siblings of the same parent.
- Messages are bounded to 2,000 characters, redacted at the store boundary, and returned as `untrusted_peer_messages`.
- `ask_parent` uses the immediate reply channel when available; if closed, a question can be queued for Maki's next turn while the worker turn is live.

External-harness delegation is a tool effect with its own runtime and authority. Inspect status with `machina harnesses status`. See [META_HARNESS.md](META_HARNESS.md), [ECC_AGENTS.md](ECC_AGENTS.md), and [ROUTING.md](ROUTING.md).

## 7. OpenSpec workflow

[`machina/tools/openspec.py`](../machina/tools/openspec.py) registers `openspec_inspect` with the `fs.read` effect. It performs read-only workspace inspection:

- lists active changes and baseline capabilities;
- checks Requirement/Scenario headings and delta/baseline conflicts;
- identifies missing artifacts and maps unlinked tasks to GitHub issue drafts;
- reports linked issues separately and requires approval before publication.

This is an inspection and drafting aid, not an autonomous OpenSpec change runner. The shared parsing helpers live in [`machina/core/openspec.py`](../machina/core/openspec.py).

## 8. Gateway, API, SSE, and mobile

| Surface | Entry | Notes |
| --- | --- | --- |
| Terminal UI | Stdio JSON-RPC gateway | Provisions a local gateway token. |
| CLI | Lazy command modules | `machina --help` lists the installed command set. |
| HTTP | [`machina/api/`](../machina/api) | `/health`, `/ready`, authenticated `/metrics`, `/rpc` subset, and the prompt stream. |
| MCP | [`machina/tools/`](../machina/tools) and headless CLI | Inbound MCP clients invoke headless chat; outbound MCP tools are broker effects. |
| ACP | `machina acp` | Editor bridge into the shared engine. |
| Mobile | `/api/v1/mobile/*` | Narrow facade for paired devices. |

Core JSON-RPC methods and feature registries live in [`machina/gateway/`](../machina/gateway). HTTP `/rpc` refuses `host.credentials` and `interop.run` even with a valid API key. `/ready` checks database access and required tables; it does not verify providers, Docker, OAuth logins, or search endpoints.

Mobile pairing uses an operator-minted one-use code with a five-minute TTL. The server stores only a token hash. Device scopes are `chat`, `events`, `approve`, `resident:read`, and `resident:write`; unknown scopes are rejected. Device turns are capped at `max_mode="ask"` and reject `full` sessions. Mobile approvals use the same digest and one-shot store as desktop approvals.

```mermaid
sequenceDiagram
  participant phone as Paired phone
  participant api as HTTP API
  participant gw as Turn gateway
  participant db as PostgreSQL

  phone->>api: POST /mobile/sessions/{id}/turns
  api->>gw: start detached turn with capped authority
  gw->>db: claim and persist events
  api-->>phone: 202 with cursor
  phone->>api: GET /events?after=cursor
  api-->>phone: replay then live SSE
  phone->>api: resolve approval with session binding
  api->>db: one-shot decision and digest revalidation
```

Mobile limits are explicit: no PWA assets, no push notifications, no mobile cancel/steer, process-local pairing codes, in-process detached turns, no restart-resume, and bounded event replay. Read [REMOTE_MOBILE.md](REMOTE_MOBILE.md) for the full contract and threat model.

## 9. Notch, signing, TCC, and remote deployment

The native Swift client in [`notch/`](../notch/README.md) talks to the loopback gateway with `~/.machina/notch.token` (mode 0600). It never receives host credentials. `machina init` and the API lifespan create the token.

The bundle script verifies a new app before replacing an existing build. Signing uses a stable certificate: an eligible Developer ID Application or Apple Development identity when available, otherwise a locally generated `Machina Notch Local Signing` identity under `~/.machina/signing/`. Stable signing preserves the certificate-based designated requirement so macOS keeps granted TCC permissions across rebuilds. There is only one launchable path for TCC to attribute permissions to.

For remote access, keep Machina on loopback and put Tailscale or a TLS reverse proxy in front of it. Never publish the API port directly. `X-Forwarded-For` is ignored unless the TCP peer is explicitly listed in `MACHINA_TRUSTED_PROXIES`. See [REMOTE_MOBILE.md](REMOTE_MOBILE.md#deployment).

Open work: Developer ID signing and notarization. A rebuilt development bundle can require macOS permissions to be granted again.

## 10. Providers and deterministic routing

The router filters the connected-model inventory by capability and policy, then ranks planner, supervisor, worker, and utility routes without an LLM call to choose the model. The same inventory, task profile, and policy produce the same route; credentials, limits, and availability can still change between runs.

```mermaid
flowchart LR
  INV[Connected inventory] --> FILTER[Capability and policy filters]
  PROFILE[Task profile] --> SCORE[Role and task scores]
  FILTER --> SCORE
  SCORE --> ROUTE[Selected route and reasons]
  ROUTE --> FALLBACK[Fallback candidates]
  ROUTE --> CALL[Provider call]
```

- `orchestration_mode=multi_model` selects planner, supervisor, and bounded worker routes.
- `single_model` copies the session route to every role.
- Explicit parallel plans validate track count, dependencies, artifact ownership, and caps before fan-out.
- `worker_transport` can be `native`, `proxy`, or `mcp`; MCP harness transports are text-only and cannot carry Machina tool schemas.
- Pricing and usage that cannot be established remain unknown rather than guessed.

Commands and examples are in [ROUTING.md](ROUTING.md). Provider-specific connections are documented in [KIRO_PROXY.md](KIRO_PROXY.md), [HERMES_PROXY.md](HERMES_PROXY.md), and [MCP.md](MCP.md).

## 11. Skills, agents, and extensibility

Skills are `SKILL.md` packages. Selection is catalog-first; the body loads only when chosen. Bundled ECC skills and agents are documented in [ECC_SKILLS.md](ECC_SKILLS.md) and [ECC_AGENTS.md](ECC_AGENTS.md). Third-party notices are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

| Extension | Mechanism | Boundary |
| --- | --- | --- |
| Built-in tools | Decorator registry with schema and effects | Permission broker |
| MCP servers | Explicit connect/configure flow | Tool schemas and effects join the registry |
| Skills | Catalog, on-demand body, optional resources | `skill_*` tools |
| Agents | Bundled and user definitions | Child sessions and delegation policy |
| External harnesses | Interop registration and `interop.run` | Separate runtime and authority |
| Plugins | Opt-in modules | In-process with host privileges |

Use `machina skills`, `machina providers`, `machina mcp`, and `machina harnesses` to inspect extension state.

## 12. Testing and CI

The repository suite, CI gates, architecture ratchet, and static analysis are described in [tests-CI audit](audit/2026-11-29/tests-ci-quality.md) and [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).

| Evidence | What it checks | Limit |
| --- | --- | --- |
| Pytest suite | Turn transports, approval binding, tool phases, usage settlement, resident authority, remote mobile | Collection count is inventory, not a passing run |
| Disposable PostgreSQL CI | Schema and database-backed flows | Results apply to the pinned workflow environment |
| Golden turn traces | Normalized event order, content hashes, usage, and terminals for scripted providers | No live-provider calls |
| UI golden frames and replay | Rendered states and keyboard checkpoints | Fixtures cover selected states and terminal sizes |
| Swift and PowerShell gates | Notch build behavior and installer contract | Platform-specific |
| Architecture ratchet | Tracked file/method lengths and import cycles | Baseline is a policy, not proof of correctness |

Live provider behavior, platform isolation, alert delivery, and a verified restore still depend on the actual deployment.

## 13. Security, performance, and current limits

### Security model

- `ask` mode is an authorization policy, not a host sandbox. Host execution uses operator privileges unless an actual sandbox backend is selected.
- Workspace paths are canonicalized with symlink, traversal, and file-identity checks.
- The pinned static fetch path validates resolved public addresses, pins the connection, revalidates redirects, and bounds size and deadlines.
- Browser and connector targets are validated before send and rechecked at execution.
- Tool results are redacted before persistence; audit and diagnostic surfaces are sanitized.
- Plugins run in-process with host privileges. Local-first is not local-only: providers receive sent prompts and tool results.

### Performance notes

- Context projection and tokenization are on the turn hot path; the request gate can disclose omissions instead of silently dropping protected material.
- Usage reservation and settlement are durable and now preserve successful answers on settlement failure.
- Mobile text deltas are coalesced before persistence, but event replay remains a reconnect convenience with bounded retention, not an audit log.
- Hot indexes and idempotent startup DDL were added in the fix wave; profile your own workload before changing retention or concurrency defaults.
- The deep audit reports remain useful for understanding historical bottlenecks; do not treat pre-fix line numbers as current.

### Known limits

- Cancellation cannot reverse an external side effect; a crash cannot prove whether an effect completed.
- Provider retries are limited and adapter behavior can differ; a provider may have received or billed a request.
- There is no universal comparative benchmark claim or hosted SLA.
- Redaction cannot identify every unknown, encoded, or transformed secret. Protect `.env`, PostgreSQL, backups, logs, and the workspace.
- Mobile detached turns are in-process and lost on server restart; pairing codes are process-local; no push, PWA, cancel, or steering path exists.
- Resident personal activity supports small text artifacts only. A crash between file write and database commit can leave an unlisted file whose reservation still counts. A complete project correction and forgetting interface remains open.
- Notarization remains open. Stable local signing preserves TCC grants, but a development rebuild can still require fresh macOS permissions.
- Compose has no Docker socket, so terminal sandbox execution is unavailable there by design.

## 14. Contribution and runbooks

- [CONTRIBUTING.md](../CONTRIBUTING.md) — development workflow
- [OPERATIONS.md](../OPERATIONS.md) — deployment, configuration contract, backup, restore, upgrades
- [MAKI_AND_HARNESS_DONE.md](MAKI_AND_HARNESS_DONE.md) — user-facing acceptance checks
- [MAKI_MOTION_SPEC.md](MAKI_MOTION_SPEC.md) — notch motion contract
- [SECURITY.md](../SECURITY.md) — security and failure guidance
- [audit index](audit/2026-11-29/README.md) — historical audits and fix-wave context

When reporting a problem, reproduce through the same user-facing path, trace the action through the relevant surface, permission decision, provider call, and stored outcome, and keep prompts, secrets, and private artifact contents out of routine diagnostics.
