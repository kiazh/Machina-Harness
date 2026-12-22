# Technical README

Audience: engineers evaluating, operating, or extending Machina. This page describes the current checkout. The root [README](../README.md) is the concise overview, [ARCHITECTURE](ARCHITECTURE.md) is the short design tour, and the [archived visual README](README_FULL.md) preserves the previous long-form introduction. The [deep audit index](audit/2026-11-29/README.md) is historical analysis whose P0/P1 findings were followed by scoped fixes in commit `3569dae7`.

## Scope and implementation status

| Area | Status | Source of truth |
| --- | --- | --- |
| Turn engine, leases, bounded projection, tool broker | Implemented | [`machina/core/`](../machina/core), [`machina/permissions/`](../machina/permissions) |
| Durable context, memory, RSI, usage, artifacts | Implemented | [`machina/db/`](../machina/db), [`machina/memory/`](../machina/memory) |
| Delegation and sibling peer messages | Implemented with parent-scoped access | [`machina/core/orchestrator.py`](../machina/core/orchestrator.py), [`machina/tools/peer_message.py`](../machina/tools/peer_message.py) |
| Workbench editor, LSP, Problems, status | Implemented in the terminal UI | [`ui/src/features/workspace.ts`](../ui/src/features/workspace.ts), [`ui/src/app/workspace.ts`](../ui/src/app/workspace.ts) |
| Changes, diff, review, Fix in Chat | Implemented | [`machina/workspace/reviews.py`](../machina/workspace/reviews.py), [`ui/src/app/changes.ts`](../ui/src/app/changes.ts) |
| OpenSpec | Reviewed plan graph, task execution links, and archive; not an external runner | [`machina/plan/`](../machina/plan), [`machina/tools/plan.py`](../machina/tools/plan.py) |
| Maki resident and opt-in personal activity | Implemented with documented open work | [`RESIDENT.md`](RESIDENT.md) |
| Native notch client | Implemented for macOS; Developer ID signing/notarization open | [`notch/README.md`](../notch/README.md) |
| Mobile facade | Narrow API + durable detached turns, allowlisted Web Push, installable PWA shells at `/pwa/` and `/maki/`, and team-mode session ACLs | [`REMOTE_MOBILE.md`](REMOTE_MOBILE.md), [`CONTROL_PLANE.md`](CONTROL_PLANE.md) |
| Work Receipts v0.1 (capture, sign, verify, policy gate, PR gate, MCP/CLI/TUI, standards, Lean) | Implemented; local signatures labeled unsigned-local; Sigstore path optional and requires cosign/OIDC | [`machina/receipts/`](../machina/receipts), [`spec/work-receipt-v0.1/`](../spec/work-receipt-v0.1/SPEC.md), [`docs/RECEIPTS.md`](RECEIPTS.md), [`verification/lean/MachinaVerification/WorkReceipts.lean`](../verification/lean/MachinaVerification/WorkReceipts.lean) |
| CodeRabbit | Research notes only; no shipped integration in this checkout | [`internal/docs/RESEARCH_CODERABBIT_2026-11-25.md`](../internal/docs/RESEARCH_CODERABBIT_2026-11-25.md) |
| Sentience, hosted SLA, benchmark superiority | Absent / not claimed | — |

If a claim is not tied to a file or document here, treat it as unverified.

## Contents

1. [Architecture and data model](#1-architecture-and-data-model)
2. [Turn lifecycle and request gate](#2-turn-lifecycle-and-request-gate)
3. [Tool broker, timeout, cancellation, and artifacts](#3-tool-broker-timeout-cancellation-and-artifacts)
4. [Authority model](#4-authority-model)
5. [Resident, self-model, motivation, and personal life](#5-resident-self-model-motivation-and-personal-life)
6. [Delegation and peer messaging](#6-delegation-and-peer-messaging)
7. [Memory, RSI, and growth](#7-memory-rsi-and-growth)
8. [Workbench: editor, LSP, Problems, and status](#8-workbench-editor-lsp-problems-and-status)
9. [Changes, diff, and review](#9-changes-diff-and-review)
10. [OpenSpec plan graph](#10-openspec-plan-graph)
11. [Gateway, API, SSE, and mobile](#11-gateway-api-sse-and-mobile)
12. [Notch, signing, TCC, and remote deployment](#12-notch-signing-tcc-and-remote-deployment)
13. [Providers and deterministic routing](#13-providers-and-deterministic-routing)
14. [Skills, agents, and extensibility](#14-skills-agents-and-extensibility)
15. [Testing and CI](#15-testing-and-ci)
16. [Security, performance, and current limits](#16-security-performance-and-current-limits)
17. [Contribution and runbooks](#17-contribution-and-runbooks)
18. [Work Receipts v0.1](#18-work-receipts-v01)

## 1. Architecture and data model

One core turn lifecycle and engine serve the terminal UI, CLI, HTTP/SSE, MCP bridge, ACP bridge, mobile facade, and the resident session. Each surface supplies transport and an approval policy; none gets a separate model loop.

```mermaid
flowchart TB
  SURFACES[Surfaces] --> EDGE[Protocol adapters]
  EDGE --> LIFECYCLE[TurnLifecycle: claim, renew, build, release]
  LIFECYCLE --> ENGINE[TurnEngine: relay, settle, cleanup]
  ENGINE --> MODULES[Context, memory, RSI, routing, tools, permissions]
  MODULES --> PG[(PostgreSQL)]
  MODULES --> PROVIDERS[Providers]
  MODULES --> WORLD[Workspace and external effects]
  RESIDENT[Resident heartbeat] --> LIFECYCLE
```

### Durable storage groups

| Group | Representative tables | Purpose |
| --- | --- | --- |
| Sessions, ownership, context | `sessions`, `context_chunks`, `context_archive`, `session_image_context` | Business state, `claim_owner` / `claim_kind` / `claim_expires_at`, durable and archived context |
| Memory and learning | `memories`, `pending_memories`, `memory_edges`, `memory_entities`, `memory_provenance`, `persona_memories`, `learning_reviews`, `agent_beliefs` | Provenance, review graph, corrections, persona facts, beliefs |
| Adaptation | `agent_growth`, `growth_episodes`, `rsi_profiles`, `rsi_revisions`, `rsi_episodes`, `resident_preference_rules` | Outcome episodes, bounded strategy/skill weights, reversible revisions |
| Authority | `permission_grants`, `permission_approvals`, `agent_messages` | Grants, one-shot approvals, delegation ledger |
| Work and evidence | `tool_artifacts`, `llm_usage`, `audit_events`, `jobs`, `session_steering`, `plan_changes`, `plan_tasks`, `turn_receipts`, `turn_receipt_events` | Exact retained output, usage ledger, sanitized audit, scheduled work, steering, plan review and task execution, durable Work Receipt capture and per-turn action journal |
| Delegation | `delegation_peer_messages`, `delegation_team_events` | Peer mailbox and append-only worker-team mesh |
| Identity and residents | `agents`, `user_profiles`, `resident_profile`, `resident_self_model`, `resident_core_memory`, `resident_goals`, `resident_life*` | Agent definitions, profiles, self-model, goals, personal projects |
| Remote and protocol | `client_devices`, `turn_events`, `connector_action_receipts` | Paired devices, SSE replay, connector receipts |
| Optimization | `semantic_cache_entries`, `optimization_shadow_events` | Prompt cache and shadow comparison |

Schema files live in [`machina/db/`](../machina/db). `machina init` is replayable and uses additive, transactional migrations where specified; there are no destructive reverse migrations. Rollback is backup restore, described in [OPERATIONS.md](../OPERATIONS.md#backup-and-restore).

```mermaid
erDiagram
  SESSIONS ||--o{ CONTEXT_CHUNKS : has
  SESSIONS ||--o{ CONTEXT_ARCHIVE : archives
  SESSIONS ||--o{ PERMISSION_APPROVALS : requests
  SESSIONS ||--o{ PERMISSION_GRANTS : grants
  SESSIONS ||--o{ AGENT_MESSAGES : parent
  SESSIONS ||--o{ TOOL_ARTIFACTS : retains
  SESSIONS ||--o{ LLM_USAGE : spends
  SESSIONS ||--o{ TURN_EVENTS : replays
  SESSIONS ||--o{ DELEGATION_PEER_MESSAGES : receives
  SESSIONS ||--o{ SESSION_STEERING : steers
  MEMORIES ||--o{ MEMORY_EDGES : links
  MEMORIES ||--o{ MEMORY_PROVENANCE : documents
  AGENT_GROWTH ||--o{ GROWTH_EPISODES : records
  GROWTH_EPISODES ||--|| RSI_EPISODES : adapts
```

### Ownership and fencing

`try_begin_turn` returns an opaque owner token stored in `claim_owner`; the default TTL is 360 seconds and renewal runs every 30 seconds. Expiry reopens the claim. Each claim also records its owning process instance in `claim_instance`, heartbeated in `runtime_instances` (PID/start-marker on the same host, heartbeat TTL across hosts), so a freshly started process can immediately reclaim a provably dead local owner without waiting for the full TTL. Release matches the token exactly, so a stale worker cannot clear a successor's claim. Interactive waits can renew a live claim; failure to confirm ownership or authority fails protected effects closed. See [`turns.py`](../machina/core/turns.py), [`instances.py`](../machina/core/instances.py), [`recovery.py`](../machina/core/recovery.py), and [ADR 0001](adr/0001-harness-as-state-machine.md).

### What survives a restart

The database is the durable copy. Sessions, context and archives, compaction checkpoints, memories, goals/tasks, approvals, queued steering, worker/delegation rows, usage, artifacts, devices, and RSI records are ordinary rows. Startup (and a prompt blocked by a stale claim) reconciles durable state honestly: claims owned by dead instances or expired TTLs are released only under an owner-matched row lock, an interrupted top-level turn gets one `[interrupted]` transcript marker when no reply was persisted, orphaned pending approvals are cancelled, interrupted workers are marked `interrupted`, blocked plan tasks are parked, and queued steering stays retained for the user. Nothing is reported as a silent success and external tool effects are never assumed complete. The 2026-11-30 QA sweep verified that sessions and goals survived a gateway restart and that no live expired claims were presented as running: [`backend-evidence.md`](qa/evidence-2026-11-30/backend-evidence.md#database-consistency).

### In-terminal reload and restart

The terminal UI owns one Python gateway child process over stdio. `/reload` calls the local-only `runtime.reload` RPC to re-read `config.yaml`/`.env`, invalidate provider secret/response caches, re-scan skills, reconnect configured MCP servers, refresh plugin entry points/hooks, and recompute capabilities; `/restart` stops the old gateway gracefully (cancelling owned turns and releasing claims), waits for it to exit, spawns exactly one replacement with the same token, re-initializes, resumes the visible session from durable history, and preserves the composer draft and queued input. The model can request the same safe restart through the approval-gated `restart_runtime` tool (or local `runtime.restart` RPC) with a required reason, a cooldown, and an hourly limit; the UI performs it after the current turn finishes and shows the reason/result. No UI relaunch or terminal restart is required.

## 2. Turn lifecycle and request gate

The shared path is `TurnLifecycle` → `TurnEngine` → `ReActAgent`. `agent.py` is the facade; `react_loop.py` and `react_phases.py` sequence preparation, model calls, tool handling, answers, cleanup, and terminal policy.

```mermaid
sequenceDiagram
  participant E as Protocol edge
  participant L as TurnLifecycle
  participant C as Context preparer
  participant R as Router
  participant M as Model caller
  participant B as Tool batch
  participant P as Permission broker
  participant D as PostgreSQL

  E->>L: submit
  L->>D: try_begin_turn owner token
  L->>D: persist input before first provider call
  L->>C: prepare session and messages
  C->>D: read durable context and memory
  opt planning or routing
    C->>R: rank connected inventory
  end
  loop bounded model steps
    L->>M: request gate and provider call
    M-->>L: answer or tool calls
    opt tools
      L->>B: plan batch
      B->>P: authorize each canonical action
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

Context preparation gathers history, images, skills, memory, and document evidence. The request gate fits messages and tool definitions to the effective model window. It can disclose omissions or refuse a request that cannot fit without dropping protected material. The wired projector is enabled by default (`request_projection_enabled=True`) and degrades to the legacy hard guard only on failure.

```mermaid
flowchart LR
  subgraph PG[PostgreSQL]
    CHUNKS[context_chunks]
    ARCHIVE[context_archive]
    ART[tool_artifacts]
    MEM[memories and graph]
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
  GATE -->|fitted messages and tools| MODEL
  GATE -->|cannot fit| LOOP
  LOOP -->|omission or refusal disclosed| SURFACE
  MODEL --> LOOP
  LOOP -->|durable records| CHUNKS
  LOOP -->|compaction| ARCHIVE
```

Compaction is a separate operation that archives displaced chunks and writes a checkpoint. Oversized eligible tool output is reduced only after the exact bytes are retained; [`tool_views.py`](../machina/core/tool_views.py) publishes a recoverable view only after retention succeeds. If storage fails, the fallback discloses the loss rather than pretending the output is recoverable. See [TOKEN_EFFICIENCY.md](TOKEN_EFFICIENCY.md) and [CONTEXT_MEMORY_DEEP_DIVE.md](CONTEXT_MEMORY_DEEP_DIVE.md).

## 3. Tool broker, timeout, cancellation, and artifacts

The registry in [`tools/base.py`](../machina/tools/base.py) infers JSON Schema from function signatures and stores explicit `effects`. Tool names are not authority: the permission policy evaluates effects and the canonical action, not a string match.

```mermaid
flowchart TD
  MODEL[Model tool calls] --> PLAN[Plan and validate whole batch]
  PLAN --> STARTS[Emit starts in request order]
  STARTS --> RUN[Run bounded concurrent calls]
  RUN --> AUTH[Authorize each canonical action]
  AUTH --> GATE{Needs review}
  GATE -->|no| STAMP[Stamp execution context]
  GATE -->|yes| APPROVAL[Persist approval and pause]
  APPROVAL --> DECIDE[Human decision]
  DECIDE -->|allow| REVALIDATE[One-shot claim and recheck]
  DECIDE -->|deny| SKIP[No effect]
  REVALIDATE --> STAMP
  STAMP --> EFFECT[Run under stamped authority]
  EFFECT --> RECORD[Record result]
  RECORD --> RETAIN[Retain exact artifact]
  RETAIN --> PUBLISH[Publish reduced or full view]
  SKIP --> RECORD
```

- `ToolBatchExecutor` bounds concurrency, emits starts in request order, and records completions as they become ready. Persistence and provider replies follow the original order so the transcript stays deterministic. Wrapper or trace failures cannot silently drop a tool call.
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

Computer use is one model-facing `computer` tool. It routes native apps to agent-desktop accessibility snapshots/refs, browser tasks to Machina's private browser or the OpenCLI backend, and physical input/apps without an AX tree to the notch desktop queue. `locate` resolves a fresh snapshot label to a ref, `instant` executes deterministic one-line commands (`observe`, `open`, `find`, `press`, `type`), and `run` preflights an atomic 1-8 step batch, holds a non-blocking per-user acting lock, labels step risk, and observes fresh state after each input (`machina/tools/computer_guard.py`). `opencli` and `resident_desktop_*` remain internal backends for policy, tests, and direct execution but are hidden from the model.

Desktop control follows the session grant. `desktop_confirmation` is `auto` (default: a live full grant opens apps, navigates, clicks, and types without a card), `always` (review every desktop sequence), or `never` (no desktop cards, even outside full). Irreversible external sends always confirm regardless. `agent_thinking` (default `false`) skips hidden reasoning tokens on routine agent steps; set it to `true` for tasks that need deeper planning. Both are ordinary config keys (`machina config set ...` or `~/.machina/config.yaml`).

### Digest-bound approvals

Digest v3 covers tool or operation, mode and backend, capabilities, canonical targets, argv or shell payload, working directory, timeout, network declarations, content digest, workspace identity, and applicable file base revision. The durable approval row separately binds session, agent, and originating turn. The broker claims a matching approval once; the file tool rechecks the reviewed revision before mutation. A delegated child's pending approval renders in the visible parent chat but resolves against the child session id; listing and rehydration use `approvals.list` with `includeChildren`, and keyboard routing restores approval-card focus before decision keys so typing into the composer cannot strand an approval.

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
  HEARTBEAT[Heartbeat] --> BUSY{Foreground turn running}
  BUSY -->|yes| WAIT[Wait]
  BUSY -->|no| PRESENCE[Presence and reflection]
  PRESENCE --> DUE{Due commitment or personal cycle}
  DUE -->|commitment| COMMIT[Bounded commitment through the engine]
  DUE -->|personal| CLAIM[Claim resident session]
  CLAIM --> ADMIT[Reserve daily tokens, cost, and storage]
  ADMIT --> SELF[Load bounded self-model and motivation]
  SELF --> CALL[One tool-free provider call]
  CALL --> ARTIFACT[One fixed-name artifact through the broker]
  ARTIFACT --> CHECKPOINT[Project checkpoint and SHA-256 revision]
  CHECKPOINT --> MEMORY[Episodic memory and initiative]
  MEMORY --> NEXT[Next interval]
  DUE -->|no| REST[Rest]
```

- The self-model holds identity, traits, interests, opinions, intentions, open questions, patterns, and reflection cadence. Identity and traits stay operator-owned; outcomes may gradually adjust other fields from saved evidence.
- Motivation ranks continue, start, reflect, share, and rest candidates. Rest extends scheduling.
- The personal grant permits one action type in `<machina_home>/resident-life`. The model proposes text; the runtime chooses the filename and writes through the permission broker. The personal cycle has no model-facing shell, connector, browser, screen, or microphone tool.
- The resident session also has explicit `resident_*` tools for goals, project inspection/direction, worker replies, batches, and desktop runs. Those are ordinary broker-guarded tools outside the tool-free personal cycle.
- Defaults are four hours, 12,000 reserved tokens per UTC day, $0.05 estimated cost per UTC day, and 1 MiB lifetime artifact allocation. Configured prices come from `pricing_table_json`; actual billing depends on the provider.
- Handoff lets Maki inspect and guide an existing Harness session for a bounded time with explicit grants. Approval decisions need a separate session and operation grant.

### Private boundaries: receipts, budgets, vault, channels, local voice

- **Receipts:** `resident_receipts` is an append-only per-profile hash chain. Every resident approval, grant, kill, desktop, handoff, personal-cycle, memory/vault/budget/voice setting, channel, and general `resident_actions` row emits a redacted receipt binding grant, exact approval id/digest, budget snapshot, redacted action metadata, artifact SHA-256/size, outcome, and mandatory `limitsDisclosed`. A local Ed25519 key (0600) signs the chain hash and labels receipts `signed-local`; absent signing they are honestly `unsigned-local`. `machina resident receipts list|export|verify` and `resident.receipt.*` verify format, links, hashes, limits disclosure, redaction disclosure, and signatures; all receipts are mirrored into the encrypted vault. Start receipts for personal cycles commit in the same transaction as run admission (fail closed).
- **Budgets:** `resident_budgets` holds hard per-UTC-day token/cost/action/storage limits and cooldown defaults (200,000 tokens / $2.00 / 500 actions / 64 MiB / 0 s). `resident_budget_usage`, `resident_budget_reservations`, and `resident_cooldowns` are updated in one transaction under an advisory lock; denial order is paused → disabled → vault → cooldown → token → cost → action → storage. Personal cycles, channel prompts/approvals/sends, and vault-dependent actions pass the shared gate; settled actuals adjust usage, releases refund only no-effect reservations, and crashes leave reservations counted so restart cannot reset spend. Budgets and grants are operator-only; channel scopes never authorize them.
- **Vault:** `machina/resident/vault.py` stores AES-256-GCM ciphertext per item under `private-vault/` (on POSIX: 0700 directories, 0600 files, owner/single-link/symlink checks, key file 0600 or OS keyring; on Windows: DPAPI-wrapped key file by default, `msvcrt` lock, atomic replace retries, and link/reparse checks instead of POSIX mode bits, with the optional OS keyring backend). Cross-platform filesystem/locking/DPAPI primitives live in `machina/resident/platform_support.py`; Windows status reports `keyProtection: windows-dpapi`. The encrypted index carries per-item kind, size, SHA-256, timestamps, expiry, tags, provenance, and redaction. Core-memory writes/forgets mirror encrypted copies fail-closed; personal-cycle artifacts receive encrypted vault copies (cycle fails closed if unavailable); channel shared secrets/outbox bodies and redacted receipts live only as ciphertext. Rotation adds the new key before re-encrypting and prunes old keys last; batch deletion is one atomic index write; key loss/corruption/unsafe permissions fail closed. Controls: `machina resident vault status|init|export|delete|retention|rotate` and `resident.vault.*`.
- **Channels:** `machina/resident/channels/` implements Email, Slack, Telegram, and generic webhook adapters with HMAC-SHA256 raw-body verification (`X-Maki-Signature`), one-use sender/channel-bound expiring pairing codes (`MPAIR-...`, stored hashed), capability-separated `read`/`prompt`/`approve` sender scopes, optional allowlists, rate/size limits, and `(channel, external_id)` replay idempotency. Privileged commands are always denied with a receipt. Inbound HTTP is `POST /api/v1/channels/{channel_id}/inbound`. Outbound defaults to an inspectable local spool (`local`); explicit per-channel production transports are `smtp` (stdlib `smtplib` + `EmailMessage`, STARTTLS/implicit SSL with strict certificate verification, authored Message-ID, header-injection and size checks), `slack_api` (fixed `chat.postMessage`, bearer-header token), `telegram_api` (fixed Bot API `sendMessage`, no forwarded `parse_mode`/client fields, token confined to the fixed request path), and `https` (signed HTTPS webhook with HMAC-SHA256 over `<timestamp>.<body>`, https-only URL validation, DNS resolution checked for globally routable addresses and pinned to the connection, no redirects). Non-secret options and timeouts (1–60s, default 15) live in config; credentials (`username`/`password`, `botToken`, `signingSecret`) are validated and sealed in the encrypted vault under a `transportRef` omitted from public views/status/receipts. Operator surfaces are `resident.channels.transport.set` and `channels transport` (credentials via stdin/hidden prompt only). Outbound sends store bodies as vault ciphertext, require an explicit human approval bound to the exact digest recorded on the outbox (`approved_by`; grants/agents/residents/policies cannot resolve), claim once, and record `sent`/`failed`/`unknown`: definite pre-delivery transport rejections (`transport_rejected:<reason>`) fail, while timeouts/ambiguous/malformed responses and stale sends become `unknown` (`outcome_unknown:<reason>`) without automatic retry. Missing/mismatched transport credentials fail closed before approval claim.
- **Voice and PWA:** voice policy is shared between `machina/resident/voice.py` and the notch's `VoiceReplyPolicy.swift`: push-to-talk gating, explicit permission states, privacy indicator only while the mic is open, reduced-motion waveform disable, explicit opt-in local TTS with text-only fallback. Notch adds opt-in on-device `AVSpeechSynthesizer` reply speech; backend TTS uses local `/usr/bin/say` argv on macOS or Windows SAPI via fixed PowerShell argv/stdin when available, otherwise honest text-only fallback, and never captures/stores audio. The native notch, Apple Speech, screen capture, and focused desktop input are macOS-only; on Windows the resident backend, vault (DPAPI), budgets/receipts, channels/transports, CLI/RPC, mobile API, and `/maki/` PWA run natively. `/maki/` serves an installable PWA shell (strict CSP, no inline script, service worker that never caches `/api/*`, pairing, status/budget, conversation history with prompt composer, approvals, receipts and activity ledger, outbound messages with explicit confirm-then-send for approved rows, voice surface, notification/push registration, and a self-hosted Bricolage Grotesque font with a stateful dot-matrix field that respects reduced motion). Mobile adds receipt/voice/push-subscription/outbox endpoints: `GET /api/v1/mobile/resident/outbox` is redacted and reconciles stale sends to `unknown`, while `POST .../outbox/{id}/execute` requires the `approve` scope and calls the same single-claim `execute_outbound` path; approval alone never sends and unknown outcomes are never retried automatically. No push sender exists yet (parent integration).

Full detail and controls are in [RESIDENT.md](RESIDENT.md); acceptance checks are in [MAKI_AND_HARNESS_DONE.md](MAKI_AND_HARNESS_DONE.md).

## 6. Delegation and peer messaging

[`orchestrator.py`](../machina/core/orchestrator.py) creates child sessions, records the exchange in `agent_messages`, applies parent authority, and caps active concurrency with `max_delegate_concurrency` (default 8). Product child agents cannot recursively delegate. Settled/failed child chats stay briefly so related follow-ups resume the same subagent (and parent compaction retires idle children); `subagent_retention_minutes` (1440) and `subagent_max_retained` (4) bound cleanup without touching live claims, pending approvals, user sessions, or Maki's resident session.

```mermaid
flowchart LR
  PARENT[Parent turn] --> ORCH[Orchestrator]
  ORCH -->|agent_messages row| C1[Child session A]
  ORCH -->|agent_messages row| C2[Child session B]
  ORCH -->|agent_messages row| C3[Child session C]
  C1 -->|peer_message send| MAIL[(delegation_peer_messages)]
  MAIL -->|inbox| C2
  C3 -->|ask_parent| PARENT
  C1 -->|team event| MESH[(delegation_team_events)]
  C2 -->|team event| MESH
  C3 -->|team event| MESH
  C1 --> USAGE[(llm_usage with ancestry)]
  C2 --> USAGE
  C3 --> USAGE
```

`peer_message` in [`peer_message.py`](../machina/tools/peer_message.py) supports `list`, `send`, `inbox`, and `ask_parent`:

- Access requires a running, non-fork child with a live owned turn and a matching delegation row.
- Recipients must be running siblings of the same parent.
- Messages are bounded to 2,000 characters, redacted at the store boundary, and returned as `untrusted_peer_messages`.
- `ask_parent` uses the immediate reply channel when available; if closed, a question can be queued for Maki's next turn while the worker turn is live.
- `delegation_team_events` is append-only under one root session and can carry an optional directed recipient. It is team context, not authority.
- Usage rows snapshot ancestor session/agent IDs so subtree spend survives deleting an intermediate worker.

External-harness delegation is a tool effect with its own runtime and authority. Inspect status with `machina harnesses status`. See [META_HARNESS.md](META_HARNESS.md), [BUNDLED_AGENTS.md](BUNDLED_AGENTS.md), and [ROUTING.md](ROUTING.md).

## 7. Memory, RSI, and growth

### Memory pipeline

Memory consolidation is a post-turn pipeline, not a rewrite of the transcript. Candidates carry provenance; importance, deduplication, embeddings, and the entity/time graph decide what can be retrieved later. The approval gate is opt-in (`memory_approval_enabled`, default off); when enabled, `pending_memories` holds the candidate until `machina memory-approve` or `memory-reject`.

```mermaid
flowchart TD
  TURN[Turn and tool results] --> EXTRACT[LLM extraction]
  EXTRACT --> CAND[Candidates with provenance]
  CAND --> SCORE[Importance, dedup, embeddings]
  SCORE --> GATE{Approval enabled}
  GATE -->|yes| PENDING[(pending_memories)]
  PENDING -->|approve| MEM[(memories)]
  GATE -->|no, default| MEM
  MEM --> GRAPH[memory_entities and memory_edges]
  GRAPH --> RETRIEVE[Budgeted retrieval]
  RETRIEVE --> PROMPT[Next projection]
  MEM --> FORGET[Correct, quarantine, or forget]
  TURN --> EPISODE[RSI episode]
  EPISODE --> WEIGHTS[Strategy and skill weights]
  WEIGHTS --> PROMPT
```

- Extraction asks the provider for preference, decision, fact, event, and transient candidates, then scores and deduplicates them (cosine threshold and normalized-content dedup). A partial write keeps the checkpoint retryable.
- Retrieval combines dense similarity and keyword search with graph expansion, persona boosts, and reranking under a budget; recency and importance are tiebreakers, not overrides of relevance. Omitted entries are counted rather than silently dropped.
- Forgetting, correction, and quarantine are separate operations. Extraction can be wrong; retrieve with care and inspect provenance.
- RSI records a bounded episode from actual tool outcomes, terminal status, tokens, iterations, and skills. It adjusts strategy and capability weights in a small range and keeps revisions; it does not rewrite model weights, executable code, permissions, or raw turn text. Human feedback can replace the automatic proxy.
- `rsi_enabled`, `memory_enabled`, and `personality_growth_enabled` must all be on for RSI. Revisions are reversible and capped.

### Human-gated improvement proposals

The agent can propose changes to its own skills, growth notes, strategy, or the harness source. Proposals are human-gated: nothing applies until the operator accepts one in the **Activity → RSI** panel (or `/rsi`).

- The model-facing `propose_improvement` tool and the autonomous resident heartbeat both write candidates into `rsi_proposals`. The heartbeat proposer is deterministic (no model call) and idempotent: it mines recurring tool failures and, using a Harness²-style contrastive signal read from past executions (not fresh runs), the per-domain strategy that measurably outperformed another. It files bounded `strategy` proposals with the observed evidence attached, skipping any idea already pending, scheduled, or filed in the last seven days.
- The optional model-assisted skill reviewer reserves against a 50,000-token discovery budget per session. The ledger counts input and output and reserves room before each call, including concurrent calls. Accepted work uses the ordinary operator-configured usage limits.
- Accept schedules a proposal; the next launch drains the schedule, spawning one apply subagent per proposal through the orchestrator so every actual edit still passes the permission broker. Decline discards it. The **Versions** panel rolls back to any retained `rsi_revision`.
- `skill`, `note`, and `strategy` proposals commit as ordinary reversible revisions. A `harness` proposal is guarded: `harness_guard.py` snapshots every `machina/*.py` file byte-exact before the apply, runs a self-check in a fresh subprocess that imports the critical modules and rebuilds the tool registry, and reverts the snapshot (restoring modified files and deleting added ones) if the check fails. This keeps a self-edit from leaving the harness unable to start a turn or show the panel; it is a startup smoke test, not a full sandbox.

See [`proposals.py`](../machina/memory/proposals.py), [`harness_guard.py`](../machina/memory/harness_guard.py), and the `rsi_proposals` schema in [`growth_schema.sql`](../machina/db/growth_schema.sql).

See [MEMORY_DIGEST.md](MEMORY_DIGEST.md), [CONTEXT_MEMORY_DEEP_DIVE.md](CONTEXT_MEMORY_DEEP_DIVE.md), [PERSONALITY_GROWTH.md](PERSONALITY_GROWTH.md), and the RSI schema in [`growth_schema.sql`](../machina/db/growth_schema.sql).

## 8. Workbench: editor, LSP, Problems, and status

The terminal UI is a real workbench, not only a chat pane. It is built on `@earendil-works/pi-tui` and talks to the Python gateway over JSON-RPC on stdio.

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

| Layer | What the code does | Boundaries |
| --- | --- | --- |
| Workspace and editor | Opens a trusted workspace, tracks tabs and buffers, save-as, compare-and-swap saves, conflict choices, dirty-close sequencing, quick open | `ui/src/features/workspace.ts`, `ui/src/app/workspace.ts`, `ui/src/editor/` |
| LSP | Starts/restarts language servers, sends document/version/position requests, tracks server generation and freshness, cancels superseded work | [`machina/workspace/lsp.py`](../machina/workspace/lsp.py), `ui/src/editor/intelligence.ts` |
| Problems | Version-aware per-producer diagnostics; stale pushes dropped; bounded rows; severity ordering; jump-to-line | [`ui/src/components/ProblemsPane.ts`](../ui/src/components/ProblemsPane.ts), [`ui/test/editor-problems.test.ts`](../ui/test/editor-problems.test.ts) |
| Changes | Per-prompt snapshot list, diff files, review runs, handled findings, Fix in Chat | [`machina/gateway/features/changes.py`](../machina/gateway/features/changes.py), [`ui/src/app/changes.ts`](../ui/src/app/changes.ts) |
| Status | Sessions, agents, shells, tools, MCP, harness jobs, queued steering, approvals count | [`ui/src/app/status.ts`](../ui/src/app/status.ts), [`ui/src/app/statusRows.ts`](../ui/src/app/statusRows.ts) |
| Commands | `/workspace`, `/lsp`, `/changes`, `/activity`, `/reload`, `/restart`, model/mode/session/skill commands, pickers | [`ui/src/commands.ts`](../ui/src/commands.ts), [`ui/src/features/workspace.ts`](../ui/src/features/workspace.ts), [`ui/src/features/runtime.ts`](../ui/src/features/runtime.ts) |

Limits: this is a TUI workspace, not a VS Code extension host or a general IDE. LSP quality depends on the servers you configure and the trust state of the workspace. Status lists are bounded projections, not an audit log.

## 9. Changes, diff, and review

The Changes screen is prompt-centric, not commit-centric. Each row is the snapshot opened at the start of one agent turn and finalized at its end. Before a file tool changes a path, the previous bytes are copied once into that turn's snapshot; at turn end the manifest records post-write hashes. Undo refuses to overwrite edits made after the snapshot.

```mermaid
flowchart LR
  TURN[Turn starts] --> SNAP[Open workspace snapshot]
  SNAP --> EDIT[File tools copy prior bytes]
  EDIT --> END[Turn ends and finalize hashes]
  END --> LIST[changes.list per prompt]
  LIST --> DIFF[changes.diff]
  DIFF --> RULES[Rules review]
  DIFF --> MODEL[Read-only model review]
  RULES --> FINDINGS[Stored findings]
  MODEL --> FINDINGS
  FINDINGS --> FIX[Fix in Chat steering]
  FIX --> ENGINE[Shared turn engine]
  ENGINE --> BROKER[Permission broker]
  BROKER --> APPLY[Any actual edit]
```

- Two engines share one record shape: deterministic rules and an optional read-only model reviewer. Rules cover secrets, dangerous permissions, bare exceptions, unsafe deserialization, shell execution, SQL construction, and similar patterns. The model reviewer receives the stable diff (80k chars cap), may call bounded read-only tools (`read_file`, `read_diff`, `search_repo`, `find_files`) for surrounding context, and runs up to two review rounds so later rounds can add defects instead of repeating confirmed ones. It anchors findings by line or `existing_code` snippet, omits findings it cannot tie to the reviewed diff, and discloses truncation. The tools are read-only and cannot edit, execute, or leave the workspace.
- Review runs are workspace- and snapshot-scoped. They do not depend on a Git commit and do not touch working-tree state.
- **Fix in Chat** queues a normal steering message through the shared engine. It does not apply a patch. The model's actual edit still passes the ordinary permission broker, including digest-bound approval when policy requires it. This is the permissioned apply path.
- Assistant prose detects known file references and renders a clickable `files` row. The click opens `workspace.preview` in the right-side pane: Markdown is rendered with the shared Markdown/LaTeX renderer, text is read-only, images use the terminal image protocol when available, and PDFs show bounded extracted text or an explicit external-open fallback.
- `review-readonly` is a deterministic task class recognized by [`intent.py`](../machina/core/intent.py) and [`task_descriptor.py`](../machina/core/task_descriptor.py). It sets read-only operation scope and pins the request accordingly. [`controller/complexity.py`](../machina/controller/complexity.py) scores that class for routing. The controller package is deterministic triage/scoring; parts are wired into routing and the meta-harness, but it is not a separate reviewer loop or a fully wired controller.
- CodeRabbit is research input only: [`RESEARCH_CODERABBIT_2026-11-25.md`](../internal/docs/RESEARCH_CODERABBIT_2026-11-25.md). It is not installed and not a hosted integration. The built-in pipeline reproduces diff-scoped review runs, severity findings, handled state, and a conversation handoff; it does not reproduce CodeRabbit's hosted service, GitHub app, or external corpus.

## 10. OpenSpec plan graph

OpenSpec is a reviewed plan layer over the harness, not an external runner.

- [`machina/tools/openspec.py`](../machina/tools/openspec.py) registers `openspec_inspect` with the `fs.read` effect: change/baseline inventory, Requirement/Scenario validation, delta conflicts, missing artifacts, task pages, linked issues, and issue drafts.
- [`machina/tools/plan.py`](../machina/tools/plan.py) registers `plan_write` with the `fs.write` effect. It writes only inside `openspec/changes/<id>/`, validates delta specs, renders `tasks.md`, and indexes the change. The proposal is written as a draft.
- [`machina/plan/`](../machina/plan) holds the durable index: change status, stable task keys, dependency edges, per-task agent/verification, evidence, issue/PR links, and the goal/worker link. The markdown folder remains the source for prose.
- `plan.list`, `plan.detail`, `plan.approve`, `plan.clear`, `plan.task.start`, `plan.task.cancel`, `plan.task.retry`, `plan.task.done`, `plan.publish`, and `plan.archive` remain the OpenSpec plan surface for the gateway and CLI. `plan_changes.session_id` scopes a plan to the chat that authored it; `/plan` passes the current session, while the CLI can still list a workspace. Maki's **Tasks** page shows live resident tasks and goals, including a one-off request while it runs; OpenSpec plans are not embedded in the notch.
- `plan.publish` creates GitHub issues or a draft PR only after an explicit confirmation. It uses fixed `gh` argv in the plan workspace, never a shell, and stores the returned links. A PR requires a clean feature branch.
- Archive requires every task done, applies deltas to `openspec/specs/`, and moves the change under `openspec/changes/archive/`. `machina plan archive-completed` backfills completed changes; the repository currently has 15 baseline specs.
- The TUI exposes one guided flow: `/plan` starts planning or shows this chat's plan, plain-language replies revise it, and `/plan list|show|approve|start|done|archive` review and execute it. The CLI exposes `machina plan list` and `machina plan archive-completed`.
- Settings → Connections lists configured MCP servers and the curated starters in `machina/connectors/catalog.py` (Google Workspace, Notion, Linear, Atlassian, Canva, Figma, Supabase, Neon, Sentry, Cloudflare, Stripe, Context7, DeepWiki, Composio, Airtable, Arcade, GitHub, Firecrawl, Vercel). Added OAuth presets go straight into the browser flow; API-key starters and Google Workspace's pre-registered OAuth client stay in `/mcp` where the credential can be written safely. Connected and needs-attention counts are separate, and a failed launch never shows as connected.
- Direct fixes can stay in the normal edit-and-test flow. The plan path is for behavior changes, ambiguous requirements, and delegated work.

The shared parsing helpers live in [`machina/core/openspec.py`](../machina/core/openspec.py); plan file rules live in [`machina/plan/core.py`](../machina/plan/core.py); issue/PR publication is [`machina/plan/publish.py`](../machina/plan/publish.py). The workflow is in [`machina/core/openspec_workflow.md`](../machina/core/openspec_workflow.md) and [the issue tracker guide](agents/issue-tracker.md). Publication is operator-confirmed, never automatic.

## 11. Gateway, API, SSE, and mobile

| Surface | Entry | Notes |
| --- | --- | --- |
| Terminal UI | Stdio JSON-RPC gateway | Provisions a local gateway token. |
| CLI | Lazy command modules | `machina --help` lists the installed command set. |
| HTTP | [`machina/api/`](../machina/api) | `/health`, `/ready`, authenticated `/metrics`, `/rpc` subset, the prompt stream, and the bundled web app at `/`. |
| MCP | [`machina/tools/`](../machina/tools) and headless CLI | Inbound MCP clients invoke headless chat; outbound MCP tools are broker effects. |
| ACP | `machina acp` | Editor bridge into the shared engine. |
| Notch | Loopback HTTP `/rpc` with a 0600 token | Resident-scoped local surface; not a generic remote credential. |
| Mobile / Web | `/api/v1/mobile/*`, `machina web` | Narrow facade for paired devices plus the responsive browser client and one-command loopback hosting. |

Core JSON-RPC methods and feature registries live in [`machina/gateway/`](../machina/gateway). HTTP `/rpc` refuses `host.credentials`, `interop.run`, `runtime.reload`, and `runtime.restart` even with a valid API key; the local stdio channel keeps runtime reload/restart control. `/ready` checks database access and required tables; it does not verify providers, Docker, OAuth logins, or search endpoints.

Mobile pairing uses an operator-minted one-use code with a five-minute TTL. The server stores only a token hash. Device scopes are `chat`, `events`, `approve`, `resident:read`, `resident:write`, `push`, and the opt-in `sandbox` scope; unknown scopes are rejected. Non-sandbox device turns are capped at `max_mode="ask"` and reject `full` sessions; sandbox sessions require the `sandbox` scope and a ready isolated backend, and fail closed (`409 sandbox.unavailable`) otherwise for every caller. Mobile approvals use the same digest and one-shot store as desktop approvals; for outbound channel sends, approval only marks the row `approved`, and a separate explicit `POST /api/v1/mobile/resident/outbox/{outboxId}/execute` (scope `approve`, PWA confirm dialog) performs the one-time send with the same transport/approval/budget/receipt checks and `unknown` no-resend semantics. HTTP/mobile turns register a process-local control handle for steering and cancel through the shared `TurnLifecycle`; `machina web` serves the bundled `web/` client built into `machina/web/static`.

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

Mobile/web limits are explicit: no generic `/rpc`, no host/provider/secret/resident-grant APIs from devices, process-local pairing codes, no mid-turn restart-resume (interrupted detached turns end honestly and can be resubmitted), bounded event replay, and Web Push only (VAPID keys fail closed; payloads carry allowlisted ids/kinds only). Installable PWA shells live at `/pwa/` and `/maki/`, and `machina web` serves the bundled responsive `web/` client at `/`; durable detached turns support idempotency/cancel/status and restart reconciliation; team mode adds session-ACL checks; Maki outbound execution is limited to already human-approved rows with explicit confirmation. Maki's resident backend, encrypted vault, budgets, receipts, channels, CLI/RPC, mobile API, and `/maki/` PWA also work on Windows (vault key protection via user-scope DPAPI, Windows-safe locking/paths, browser voice; backend voice uses Windows SAPI or honest text-only fallback); the native notch/desktop input remain macOS-only. Read [REMOTE_MOBILE.md](REMOTE_MOBILE.md), [RESIDENT.md](RESIDENT.md), [CONTROL_PLANE.md](CONTROL_PLANE.md), and [WEB_HOSTING.md](WEB_HOSTING.md) for the full contracts and threat models.

## 12. Notch, signing, TCC, and remote deployment

The native Swift client in [`notch/`](../notch/README.md) reaches the gateway over loopback HTTP with `~/.machina/notch.token` (mode 0600). It never receives host credentials. `machina init` and the API lifespan create the token. The notch credential is scoped to resident routes; it is not a generic API key.

The bundle script verifies a new app before replacing an existing build. Signing uses a stable certificate: an eligible Developer ID Application or Apple Development identity when available, otherwise a locally generated `Machina Notch Local Signing` identity under `~/.machina/signing/`. Stable signing preserves the certificate-based designated requirement so macOS keeps granted TCC permissions across rebuilds. There is only one launchable path for TCC to attribute permissions to.

For remote access, keep Machina on loopback and put Tailscale or a TLS reverse proxy in front of it. Never publish the API port directly. `X-Forwarded-For` is ignored unless the TCP peer is explicitly listed in `MACHINA_TRUSTED_PROXIES`. See [REMOTE_MOBILE.md](REMOTE_MOBILE.md#deployment) and [REMOTE_HOST.md](REMOTE_HOST.md).

Open work: Developer ID signing and notarization. A rebuilt development bundle can require macOS permissions to be granted again.

## 13. Providers and deterministic routing

The router filters the connected-model inventory by capability and policy, then ranks planner, supervisor, worker, and utility routes without an LLM call to choose the model. The same inventory, task profile, and policy produce the same route; credentials, limits, and availability can still change between runs.

```mermaid
flowchart LR
  INV[Connected inventory] --> FILTER[Capability and policy filters]
  PROFILE[Task profile and complexity] --> SCORE[Role and task scores]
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
- `score_complexity` feeds routing and the meta-harness. It is deterministic and has no provider call; it is not a hidden second agent.

Commands and examples are in [ROUTING.md](ROUTING.md). Provider-specific connections are documented in [KIRO_PROXY.md](KIRO_PROXY.md), [HERMES_PROXY.md](HERMES_PROXY.md), and [MCP.md](MCP.md).

## 14. Skills, agents, and extensibility

Skills are `SKILL.md` packages. Selection is catalog-first; the body loads only when chosen. Bundled skills and agents are documented in [BUNDLED_SKILLS.md](BUNDLED_SKILLS.md) and [BUNDLED_AGENTS.md](BUNDLED_AGENTS.md). Per-task token costs and routing roles are in [SKILL_MAP.md](SKILL_MAP.md). Third-party notices are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

| Extension | Mechanism | Boundary |
| --- | --- | --- |
| Built-in tools | Decorator registry with schema and effects | Permission broker |
| MCP servers | Explicit connect/configure flow | Tool schemas and effects join the registry |
| Skills | Catalog, on-demand body, optional resources | `skill_*` tools |
| Agents | Bundled and user definitions | Child sessions and delegation policy |
| External harnesses | Interop registration and `interop.run` (OpenCode, Codex, Hermes, Claude Code) | Separate runtime and authority |
| Plugins | Out-of-process JSON-RPC modules | Host privileges, manifest capabilities |
| Agent Plugins 1.0/1.1 + APM | `machina plugin validate/import/installed/remove/export/apm-import/apm-export` | Managed copy under `~/.machina/agent-plugins`; default skills-only allowlist; MCP servers/hooks require explicit approval |
| Project instructions | `AGENTS.md` / `AGENTS.override.md` loader | Model guidance only; never a permission grant |

Use `machina skills`, `machina providers`, `machina mcp`, `machina harnesses`, and `machina plugin --help` to inspect extension state.

### Standards compatibility

- **AGENTS.md hierarchy.** Context preparation loads the global `AGENTS.override.md`/`AGENTS.md` and one file per directory from the workspace root down to the selected target directory (override shadows `AGENTS.md`; nearest-only lookup available). Only resolved paths inside the workspace are read; binary/NUL files are skipped; invalid UTF-8 is marked; secret-like text is redacted; per-file bytes, total bytes, and file-count caps plus include/exclude globs are enforced (`project_instructions_enabled`, `project_instructions_max_bytes`, `project_instructions_total_bytes`, `project_instructions_max_files`, `project_instructions_include`, `project_instructions_exclude`). Loaded text uses an explicit untrusted-guidance preamble and grants no authority. The default prompt is byte-identical when no file exists.
- **Agent Plugins 1.0/1.1 + APM.** Validation is read-only and never executes or fetches package code. Managed import copies regular files only (bounded count/size; symlink escapes rejected), stores an explicit capability allowlist, and leaves MCP server launch and portable hooks disabled until reviewed (`allow_mcp`, `allow_hooks`). 1.1 hooks run as fresh bounded subprocesses with a scrubbed environment plus `PLUGIN_ROOT`/`PLUGIN_DATA`, strict input/output schemas, timeout/output caps, and failure isolation; a hook can deny or add bounded untrusted context but cannot grant permissions (`agent_plugin_hooks_enabled`). APM manifest/lockfile v1-4/policy validation and allowlist narrowing are supported (deny wins; enforcement off/warn/block); APM export writes an Agent Plugin plus `apm.yml` and lockfile v4 local deployed files/hashes; plain APM project import records an inert no-fetch/no-execute receipt.
- **Stateless MCP 2026-07-28 + Claude Code interop.** See [MCP.md](MCP.md#stateless-mcp-2026-07-28) for the server/client compatibility matrix, `server/discover` negotiation, routing headers, MRTR fail-closed connector behavior, tasks extension polling, and `mcp_protocol_mode`/`mcp_tasks_enabled`. Claude Code is an interop platform with project/user registration (`claude mcp add --scope`), CLI-only auth status (`claude auth status`; auth files are never read), and bounded print-mode delegation (`claude -p --output-format json --permission-mode dontAsk --max-turns 20 -- <prompt>`).

## 15. Testing and CI

The repository suite, CI gates, architecture ratchet, and static analysis are described in [tests-CI audit](audit/2026-11-29/tests-ci-quality.md) and [`.github/workflows/ci.yml`](../.github/workflows/ci.yml).

| Evidence | What it checks | Limit |
| --- | --- | --- |
| Pytest suite | Turn transports, approval binding, tool phases, usage settlement, resident authority, remote mobile, memory, delegation, OpenSpec, review | Collection count is inventory, not a passing run |
| UI unit and golden suites | Workspace, editor, LSP, Problems, Changes, review, approval, activity frames | Fixtures cover selected states and terminal sizes |
| Disposable PostgreSQL CI | Schema and database-backed flows | Results apply to the pinned workflow environment |
| Golden turn traces | Normalized event order, content hashes, usage, and terminals for scripted providers | No live-provider calls |
| Golden UI frames | Byte-stable Chat/Activity/Changes/approval screens | Deterministic fixtures, not live customer sessions |
| Swift and PowerShell gates | Notch build behavior and installer contract | Platform-specific |
| Architecture ratchet | Tracked file/method lengths and import cycles | Baseline is a policy, not proof of correctness |

Useful focused tests: [`test_turn_lifecycle.py`](../tests/test_turn_lifecycle.py), [`test_tool_batch_phases.py`](../tests/test_tool_batch_phases.py), [`test_approval_resume.py`](../tests/test_approval_resume.py), [`test_post_turn_memory.py`](../tests/test_post_turn_memory.py), [`test_peer_message.py`](../tests/test_peer_message.py), [`test_review_model.py`](../tests/test_review_model.py), [`test_openspec.py`](../tests/test_openspec.py), [`editor-problems.test.ts`](../ui/test/editor-problems.test.ts), [`changes.test.ts`](../ui/test/changes.test.ts), and [`test_remote_mobile.py`](../tests/test_remote_mobile.py).

Live provider behavior, platform isolation, alert delivery, and a verified restore still depend on the actual deployment.

## 16. Security, performance, and current limits

### Security model

- `ask` mode is an authorization policy, not a host sandbox. Host execution uses operator privileges unless an actual sandbox backend is selected.
- Workspace paths are canonicalized with symlink, traversal, and file-identity checks.
- The pinned static fetch path validates resolved public addresses, pins the connection, revalidates redirects, and bounds size and deadlines.
- Browser and connector targets are validated before send and rechecked at execution.
- Tool results are redacted before persistence; audit and diagnostic surfaces are sanitized.
- Plugins run out of process with a manifest capability envelope and a scrubbed environment; they still run as your OS user. Local-first is not local-only: providers receive sent prompts and tool results.
- Review findings are advisory. They do not grant authority and do not apply edits.

### Performance notes

- Context projection and tokenization are on the turn hot path; the request gate can disclose omissions instead of silently dropping protected material.
- Usage reservation and settlement are durable and preserve successful answers on settlement failure.
- Mobile text deltas are coalesced before persistence, but event replay remains a reconnect convenience with bounded retention, not an audit log.
- Hot indexes and idempotent startup DDL were added in the fix wave; profile your own workload before changing retention or concurrency defaults.
- Problems and status lists are bounded projections; they are not unbounded logs.
- The deep audit reports remain useful for understanding historical bottlenecks; do not treat pre-fix line numbers as current.

### Known limits

- Cancellation cannot reverse an external side effect; a crash cannot prove whether an effect completed.
- Provider retries are limited and adapter behavior can differ; a provider may have received or billed a request.
- There is no universal comparative benchmark claim or hosted SLA.
- Redaction cannot identify every unknown, encoded, or transformed secret. Protect `.env`, PostgreSQL, backups, logs, and the workspace.
- Mobile detached turns are durable across reconnect and restart reconciliation, while pairing codes are process-local; `/maki/` and `/pwa/` PWA shells and the bundled web client share the scoped mobile facade. Steering and cancel cover live in-process turns. Sandbox isolation depends on a configured, reachable external backend (Docker/OCI runtime or wasmtime). Local receipt signing and encrypted-vault key loss cannot be recovered without the operator's key.
- Resident personal activity supports small text artifacts only. A crash between file write and database commit can leave an unlisted file whose reservation still counts. A complete project correction and forgetting interface remains open.
- RSI is bounded strategy/skill weighting, not model self-modification. It can be wrong and should be inspected.
- The memory approval gate is opt-in; default behavior writes approved-by-policy memories directly.
- The workbench is a TUI. LSP quality depends on configured servers; the Problems pane is diagnostic state, not a full static-analysis product.
- Change review is per-prompt and diff-scoped. The model reviewer can miss issues, and the rules engine is pattern-based. "Fix in Chat" is a conversation handoff, not an automatic patch.
- Restart recovery reports interrupted work honestly but cannot prove whether an external effect completed or replay it. A resistant process may survive termination escalation and is handled by the gateway's bounded shutdown, not guaranteed kill.
- OpenSpec planning does not publish issues; publication is a separate authorized agent action. A task starts only after the plan is approved, and archive applies the delta before moving the change.
- Notarization remains open. Stable local signing preserves TCC grants, but a development rebuild can still require fresh macOS permissions.
- Compose has no Docker socket, so terminal sandbox execution is unavailable there by design.

## 17. Contribution and runbooks

- [CONTRIBUTING.md](../CONTRIBUTING.md) — development workflow
- [OPERATIONS.md](../OPERATIONS.md) — deployment, configuration contract, backup, restore, upgrades
- [MAKI_AND_HARNESS_DONE.md](MAKI_AND_HARNESS_DONE.md) — user-facing acceptance checks
- [MAKI_MOTION_SPEC.md](MAKI_MOTION_SPEC.md) — notch motion contract
- [SECURITY.md](../SECURITY.md) — security and failure guidance
- [audit index](audit/2026-11-29/README.md) — historical audits and fix-wave context

When reporting a problem, reproduce through the same user-facing path, trace the action through the relevant surface, permission decision, provider call, and stored outcome, and keep prompts, secrets, and private artifact contents out of routine diagnostics.

## 18. Work Receipts v0.1

Every settled turn is captured with zero extra model calls into durable
`turn_receipts` + `turn_receipt_events` rows and assembled into a canonical,
signed **Work Receipt**. Capture hooks live in `TurnLifecycle` (open/finalize),
`PermissionBroker.guard` (authorized action/digest/approval/grant journal),
`ToolResultRecorder` (exit code/output hash/artifact handle), and
`request_gate.evaluate_request` (projection/omission summary); snapshots record
`turn_id`/`finalized_at`. The assembler reads approvals/grants, `llm_usage`,
`tool_artifacts`, `context_chunks` compaction/memory, `plan_*` OpenSpec rows,
and read-only git state; missing optional rows are disclosed, never invented.

- **Signing**: ed25519 key at `~/.machina/keys/receipt_ed25519.key` (0600) labels
  local receipts `unsigned-local`/`untrusted-local-identity`. Optional
  Sigstore/OIDC signing fails closed unless `cosign` + explicit opt-in exist.
- **Verifier**: `machina.receipts.verify` is deterministic, reads the workspace
  read-only (no mutation), uses row statuses `pass/fail/warn/skip`, and emits
  JSON, human, SARIF 2.1.0, or static HTML. `--reexecute` runs declared checks
  as argv in a clean temp copy with sanitized env and OS network isolation when
  available. Rules cover schema/canonical hash/signature/trust anchor,
  base-commit + file/diff binding and coverage gaps, approval digest → claim →
  action binding (replay/expiry/scope/revocation), artifact hashes, check on
  final diff/test edits, disclosures/unknown cost, and policy gate
  (required checks, allowed provenance, max unsandboxed, models/routes,
  skill/plugin hashes, approval/sandbox requirements, base-branch policy).
- **Surfaces**: CLI `machina receipt export|verify|status|attach-pr|wrap`;
  gateway `receipt.get/export/verify`; MCP `receipt_status/receipt_verify/
  receipt_emit`; TUI Changes **4 Evidence** tab (`V` verify, `E` export);
  composite GitHub Action `.github/actions/machina-receipts-gate`; Agent Plugin
  under `integrations/agent-plugin/`.
- **Standards**: bundle exports in-toto Statement, SLSA-style provenance,
  in-toto test-result predicate, and CycloneDX ABOM profile with explicit
  non-certification notes; spec/schema/corpus under `spec/work-receipt-v0.1/`.
- **Verification**: `WorkReceipts.lean` proves provenance/no-inflation,
  coverage/hash binding, approval-claim binding/no replay/expiry/scope/grants,
  check-on-final-diff/test edits, disclosures, artifact binding, policy gate,
  and base-branch policy source. Conformance fixtures `workreceipt.*` are
  cross-checked in `MachinaTests`; a 24-task seeded fraud benchmark
  (`tools/receipts_fraud_bench.py`) proves zero false greens. PostgreSQL,
  cryptography, git, subprocess re-execution, and UI remain tested/unmodeled
  runtime boundaries. See [RECEIPTS.md](RECEIPTS.md).
