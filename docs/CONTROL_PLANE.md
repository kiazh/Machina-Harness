# Governed control plane

This document describes the control-plane product added in the
`feat/control-plane` line: worktree-isolated delegation plus the governed ship
flow, a live ACP client manager, event triggers and lifecycle hooks, durable
detached mobile turns with Web Push and an installable PWA shell, durable team
identity/ACL, and the TUI **Activity › Fleet** panel that ties the live state
together.

Everything is additive to the existing turn engine, permission broker, and
PostgreSQL schema. Single-operator API-key / notch deployments keep their
historical access model by default (`team_mode="single"`).

## Architecture at a glance

| Capability | Pure kernel (`machina/control_plane/`) | Runtime / surfaces |
| --- | --- | --- |
| Worktrees & ship | `worktrees.py` (bounds, cleanup, branch/path naming), `ship.py` (`execute_gate`, digest, fixed argv validation) | `WorktreeManager`, `ShipService`, orchestrator delegation hooks, `ship_runs` / `delegation_worktrees` tables, gateway `worktrees.*` / `ship.*`, CLI `machina fleet` |
| Event triggers & hooks | `triggers.py` (`decide_ingest`, state transitions, signature verification, redaction), `hooks.py` (argv validation, scrubbed env, bounded payload) | `TriggerService`, `/api/v1/triggers/*` + signed ingress, `event_triggers` / `trigger_deliveries` / `trigger_dedupe` / `lifecycle_hook_runs`, turn/tool/session/trigger/ship hooks |
| Live ACP client | (bridged to existing approval kernel) | `machina/acp_client.py`: `ExternalAcpSession`, `AcpClientManager`, permission bridge, discovery; gateway `acp.*`; existing server-side `machina/acp_bridge.py` is untouched |
| Durable detached mobile | `durable_turns.py` (claims, recovery, cancellation, status mapping) | `detached_turns` table, background runner, `mobile.py` turns/cancel/status endpoints, startup reconciliation |
| Web Push & PWA | `push.py` (allowlisted payload redaction, dedupe key, expiry, failure classification) | RFC 8291 `aes128gcm` + VAPID ES256 sender, `push_subscriptions` / `push_notifications`, `/api/v1/mobile/push/*`, `/pwa/` static shell + service worker |
| Team identity & ACL | `team.py` (role lattice, access lattice, assign/remove/change/transfer guards, ACL grants, invitations) | `users` / `teams` / `team_members` / `team_invitations` / `team_audit` / `session_acl` tables, `/api/v1/teams/*`, `/api/v1/team/me`, session ACL/owner routes, OIDC team-mode guards |
| Activity Fleet UI | `ui/src/fleet.ts` (view model, validation, action hints, summary) | `FleetController` (`ui/src/app/fleet.ts`), `StatusPage` Fleet section, `StatusController` refresh/stale/coalescing, `/fleet` command, shortcut `0`, Tab cycle, clickable filters/rows |

Database additions live in `machina/db/control_plane_schema.sql` and are applied
through the runtime schema path in `machina/db/connection.py` (schema version
`2026-12-20.control-plane.2`). Verified runtime behavior on PostgreSQL is
enforced by repository tests using disposable databases; secrets are never read
or printed by tests, fixtures, or the UI.

## Worktree-isolated delegation

Delegated child sessions receive their own git worktree and branch when the
parent workspace is a git repository. The policy is controlled by
`delegate_worktree_isolation` (`auto` default, `on`, `off`) or an explicit
`isolate_worktrees` argument on `Orchestrator.delegate` / `run_parallel`:

- `auto` isolates when the parent workspace is a git repo and durable parent
  state is available; it skips cleanly when no durable state exists.
- Branches use the `machina/wt/` prefix and are derived from a portable label,
  session token, and nonce. Paths are direct children of a dedicated worktree
  root outside the repository (`worktree_root`; symlinked roots and roots
  containing or inside the repository are rejected).
- Git/gh commands use fixed argv with repository hooks and fsmonitor disabled
  via a temporary `core.hooksPath` where appropriate. There is no shell string
  interpolation of user text.
- Admission is bounded by `worktree_max_active` (1–64; default 8) and
  `worktree_min_free_mb` (default 256). Cleanup is symlink-safe and rolls back
  on creation failure.
- After the worker turn ends, `WorktreeManager` inspects the worktree:
  uncommitted changes and commits ahead of the base are retained for review
  (`status="retained"`, branch kept); clean/no-ahead worktrees are removed.
  Explicit discard is required to remove dirty work, and the service rejects
  paths outside its owned root.
- Modeled invariants in `verification/lean/MachinaVerification/ControlPlane.lean`
  cover the active-cap clamp, count/free-disk admission, and cleanup decisions
  (dirty/ahead retained, explicit discard removes, removed/retained/merged are
  no-ops).

## Governed ship flow

Shipping a retained worktree is two-phase and explicit:

1. **Plan (read-only).** `ship.plan` / `ShipService.plan` computes the diff,
   review-rule findings, changed-file list, optional OpenSpec/change evidence,
   validated check commands, and a SHA-256 digest over every action-relevant
   field. Check commands are validated argv lists; shell interpreters are
   rejected. The plan persists as `status="planned"` with no repository change.
2. **Execute (confirmed).** `ship.execute` requires `confirm=true` *and* a
   `digest` matching the stored plan *and* a freshly recomputed current digest
   (stale plans are refused), plus no blockers. Execution uses fixed git/gh
   argv, disables repo hooks, stops before later steps on failure, and records
   step results, commit, and PR URL. `ship.abort` marks a planned run aborted;
   nothing executed. Evidence is appended to plan tasks/PR URLs where
   configured.

Gateway methods: `ship.plan`, `ship.execute`, `ship.get`, `ship.list`,
`ship.abort`, `worktrees.list`, `worktrees.get`, `worktrees.cleanup`.
CLI: `machina fleet worktrees`, `machina fleet ship-plan`, `ship-execute`,
`ship-list`, `ship-abort`. The activity panel plans with `s` (commit) or `P`
(commit+push+draft PR), confirms with `x` then `y`, aborts with `b`, and
discards with `d` (all inline confirmations).

## Live ACP client orchestration

`machina/acp_client.py` is the client side of the Agent Client Protocol (the
existing `machina/acp_bridge.py` server remains unchanged):

- Agents come from `acp_agents` config (`{name, command, ...}`) plus safe
  discovery of known local ACP agents. Names are slug-validated and commands
  are argv lists validated before spawn.
- `ExternalAcpSession` drives the real `acp` SDK client over
  `spawn_agent_process` with a scrubbed environment (no Machina/provider
  secrets passed through). The session starts read-only by default; updates are
  streamed into a bounded drop-oldest queue so a noisy agent cannot exhaust
  memory.
- Prompts run with a timeout and cancellation (`prompt.cancel` /
  `session/cancel` with a grace period; teardown closes stdin, terminates, then
  kills the process). `AcpClientManager` maintains live sessions, background
  prompts, steer queuing at turn boundaries, bounded history/status snapshots,
  and close/teardown on shutdown.
- **Permissions are broker-bound, never auto-approved.** When the agent
  requests a mutating/executing permission, the bridge creates a durable
  Machina approval row (`operation="acp.external.request"`, `turn_id="acp:<id>"`,
  parent `session_id`, exact `target`/`cwd`/`argv`/digest shown). The default
  permission mode is `ask`; over RPC only `ask`/`deny` are accepted (no
  auto-allow). Approval/denial resolves the ACP request one-shot through
  `acp.resolvePermission`, which validates the approval belongs to the ACP
  turn/session before forwarding.
- Streamed history/preview content is treated as untrusted external text; the
  UI labels it as such and never renders secrets.

Gateway methods: `acp.discover`, `acp.connect`, `acp.sessions`,
`acp.session.get`, `acp.prompt`, `acp.prompt.start`, `acp.prompt.steer`,
`acp.cancel`, `acp.close`, `acp.resolvePermission`. See
[`ACP_CLIENT.md`](ACP_CLIENT.md) for the message/streaming lifecycle and
fixture-agent testing notes.

## Event triggers and lifecycle hooks

### Triggers

`TriggerService` owns durable event triggers (`webhook`, `github`, `mcp_push`):
a trigger targets a Machina session, has a prompt template, allowed events,
payload/rate limits, and a signing-secret **environment variable name**
(`secret_env`) stored with a SHA-256 fingerprint only — the value is never
stored or displayed.

- Ingress endpoints `POST /api/v1/triggers/{id}/webhook`,
  `/mcp`, and `/github` verify requests before revealing anything else:
  - webhook / `mcp_push`: timestamped HMAC-SHA256 (`X-Machina-Timestamp`,
    `X-Machina-Signature-256`), tolerance 300 seconds;
  - GitHub: `X-Hub-Signature-256` HMAC over the raw body;
  - missing or rotated secrets fail closed (503 secret missing; 401 bad
    signature). Replays are deduped by delivery id/event/body hash in
    `trigger_dedupe`; per-trigger rate limits bound floods; malformed JSON,
    unknown events, disabled triggers, and oversized payloads are rejected
    with explicit outcomes.
- Deliveries pause for approval by default (`require_approval=true`).
  `triggers.approve` maps an approved delivery to a durable, ask-capped
  detached turn (`principal="trigger:<id>"`, idempotency
  `trigger:<delivery>`), while `require_approval=false` explicitly auto-queues.
  `triggers.reject` creates no turn. Delivery history rows and audit events
  record each transition; pending approvals expire honestly.
- `triggers.list/create/get/update/delete/deliveries/delivery.get/approve/reject/expirePending`
  RPCs back the CLI (`machina fleet triggers`, `trigger-set`,
  `trigger-approve`, `trigger-reject`), HTTP management routes, and the
  Activity Fleet panel.

### Lifecycle hooks

`lifecycle_hooks` config accepts a bounded list (max 64) of
`{id, event, command: [argv...], timeout, enabled}` entries for events
`turn.start`, `turn.end`, `tool.before`, `tool.after`, `session.create`,
`trigger.fire`, `ship.before`, and `ship.after`.

- Commands are argv lists only (no shell strings). Timeouts range 0.1–120s
  (default 5s); process groups are killed on timeout; stdout/stderr are
  bounded and redacted; payload JSON on stdin is bounded (64 KiB).
- Hooks run with a scrubbed allowlisted environment
  (`MACHINA_HOOK_ISOLATED=1`); failures, timeouts, and skipped hooks are
  recorded in `lifecycle_hook_runs` and never fail the turn, tool, trigger, or
  ship step that emitted the event. Hooks grant no authority.
- Wiring: `TurnLifecycle.start/close`, `tool_batch._run_one`, session
  creation, trigger fire, and ship before/after call `emit_lifecycle_hook`
  fire-and-forget.

## Durable detached mobile turns, Web Push, and PWA

### Durable detached turns

`POST /api/v1/mobile/sessions/{id}/turns` (scope `chat`, optional
`Idempotency-Key`) creates a `detached_turns` row *before* starting the turn:

- Idempotent replay with the same key on the same session returns the existing
  turn. A busy session or a different key while a turn is active returns 409
  `turn.busy` (the row/session claim prevents interleaving). Queue depth is
  bounded (200); text is bounded (20,000 chars); idempotency keys are 1–128
  chars of `[A-Za-z0-9_.:-]`.
- A background runner claims queued rows with an owner/instance lease and TTL
  renewal, runs them through the existing session streaming path (persisting
  events), and supports cancellation of queued or running turns. Each turn
  produces exactly one terminal event (completed/cancelled/failed/interrupted).
- `GET /api/v1/mobile/turns/{turn_id}` and
  `GET /api/v1/mobile/sessions/{id}/turns` expose durable state;
  `POST /api/v1/mobile/sessions/{id}/turns/{turn_id}/cancel` cancels an active
  turn and cancels pending approvals bound to it. Approval
  resume/decision remains scoped and session-ACL checked.
- On startup, reconciliation marks dead/expired `running` rows `interrupted`,
  appends one `aborted` terminal event if missing, cancels pending approvals
  for the orphaned turn, and **keeps queued rows** so they execute after the
  restart. Reconciliation is idempotent. Modeled decisions: claim eligibility,
  recovery action, cancellation eligibility, terminal mapping, idempotency.

### Web Push

`push_notifications_enabled` (default true) gates sender work. VAPID keys come
from `MACHINA_VAPID_PUBLIC_KEY`, `MACHINA_VAPID_PRIVATE_KEY` (base64url
uncompressed P-256 / 32-byte scalar), and `MACHINA_VAPID_SUBJECT`. A missing
or malformed configuration fails closed (reported as not configured; no keys
are invented).

- Devices need the `push` mobile scope (added to `MOBILE_SCOPES` alongside
  `chat`, `approve`, `resident:read`, `resident:write`, `events`).
  `/api/v1/mobile/push/vapid` returns configuration status/public key;
  `/api/v1/mobile/push/subscriptions` lists/creates (max 10 per principal) and
  deletes only the caller's device subscriptions; endpoint/keys are validated
  and never returned. `/api/v1/mobile/push/test` queues an allowlisted test
  notification for the caller's device.
- Payloads are constructed from an allowlist: only kind, static title/body
  copy, validated identity ids (`sessionId`, `turnId`, `approvalId`,
  `eventType`, `triggerId`), status, and a bounded tag. Assistant text, prompt
  content, titles, tokens, and arbitrary fields are never forwarded.
- Delivery uses RFC 8291 `aes128gcm` encryption (ephemeral P-256 ECDH + HKDF +
  AES-128-GCM) with RFC 8292 VAPID ES256 JWTs, 24h notification TTL/expiry,
  dedupe keys per subscription, and bounded attempts (max 3, failure threshold
  5). Response classification: 2xx ok; 404/410 deletes the subscription and
  cascades notifications; permanent 4xx disables; 429/5xx/transport errors
  retry until the failure threshold disables. Duplicate/disabled/expired
  notifications are suppressed without calling the transport. Stored payloads
  are redacted. Pure decisions and limits are modeled in `ControlPlane.lean`.

### PWA shell

`/pwa/` serves a static, CSP-strict installable shell (`index.html`,
`app.js`, `app.css`, `manifest.webmanifest`, `sw.js`, maskable icons) via
`machina/pwa.py` and `machina/api/routes/pwa.py`. Assets are allowlisted from
the package directory only; the route rejects traversal/unknown files, sets
`Service-Worker-Allowed: /pwa/`, and serves an app manifest with
`display="standalone"` and scope `/pwa/`. The page contains no inline scripts,
no embedded API key, and talks only to the narrow `/api/v1/mobile/*` facade.
The service worker caches only the `/pwa/` shell and displays allowlisted push
notifications; tapping one focuses/opens the shell. This route is additive to
the existing `web-hosting` root `/` surface.

## Team identity and ACL

Team support is durable and off by default (`team_mode="single"`):

- **Single-operator mode**: API-key and notch principals bypass team checks;
  OIDC principals retain the historical shared-session behavior. Existing
  deployments and tests keep working.
- **Team mode** (`team_mode="team"`): users (`users`), teams
  (`teams`), memberships (`team_members`), hash-only one-time invitations
  (`team_invitations`, `mti_<16hex>_<secret>` tokens with TTL/revocation and
  email binding), session ACL entries (`session_acl`: subject user/team,
  access level), session owner (`owner_user_id` / `owner_team_id`), and audit
  rows (`team_audit`). Sessions, approvals, mobile routes, and paired devices
  enforce session access; unowned sessions are operator-only for OIDC callers
  unless shared. Device pairing binds the owner user in team mode.

Roles form a strict cumulative lattice `owner > admin > member > viewer` with
session access `none < read < write < manage`. Rules (all mirrored by pure
functions in `team.py` and universal theorems in `ControlPlane.lean`):

- Only owners assign `admin`/`owner`; admins manage only `member`/`viewer`;
  members/viewers cannot administer.
- No self role changes; use leave or ownership transfer.
- The last owner can never be removed, demoted, or leave. Role changes cannot
  promote to `owner` (ownership transfer only); admins cannot change owners.
- Ownership transfer requires an owner acting on another existing member and
  leaves at least one owner (actor becomes `admin`, target becomes `owner`).
- Explicit session ACL grants require `manage` access on the session and may
  not exceed the grantor's access; `none` cannot be granted.
- Invitations are usable only once and only while unaccepted, unrevoked, and
  unexpired; only hashes are stored, and listing never returns tokens.
- OIDC team-mode negative paths are covered by tests (IDOR probes return 404,
  privilege escalation/self-role/transfer by non-owner return 403, device
  ownership isolation, last-owner protection, audit visibility, single-operator
  compatibility).

Surfaces: HTTP `/api/v1/teams/*`, `/api/v1/team/me`, `/api/v1/sessions/{id}/acl`,
`/api/v1/sessions/{id}/owner`; gateway `team.me`, `team.create`, `team.list`,
`team.members`, `team.invite`, `team.acceptInvitation`,
`team.listInvitations`, `team.revokeInvitation`, `team.changeRole`,
`team.removeMember`, `team.transfer`, `team.audit`, `team.sessionAcl`,
`team.grantAcl`, `team.revokeAcl`, `team.transferSessionOwner`; CLI
`machina team whoami|create|list|members|invite|accept|invitations|revoke-invitation|role|remove|leave|transfer|audit|acl|grant-acl|revoke-acl|owner|users|create-user`.

## Activity › Fleet panel (TUI)

The terminal UI's Activity page includes a first-class **Fleet** filter/tab
(opened by `/fleet`, numeric shortcut `0`, Tab cycling, or clicking its chip).
It consumes the single `fleet.overview` RPC (also exposed over typed platform
contracts and the HTTP `/rpc` surface) that aggregates live bounded snapshots:

- summary counts: connected/found agents, live ACP sessions, running prompts,
  pending approvals, error sessions, active/retained worktrees, active/pending
  triggers, teams;
- grouped rows: external harnesses (ACP discovery + interop cache), live ACP
  sessions with untrusted history/pending approvals, worktrees with live git
  status and latest ship plan, ship runs, triggers, trigger deliveries, team
  membership;
- per-source honest degradation markers (`sources[].ok/error`), `generatedAt`,
  and settings (triggers enabled, team mode, worktree isolation, push);
- the controller validates payloads (`isFleetOverview`), keeps the last good
  snapshot marked stale on errors/invalid payloads, coalesces post-action
  refreshes so they never overlap, and preserves selection across refresh
  while falling back if the selected row disappears.

Detail pane shows exact action/argv/cwd/digest for pending approvals, process
status/stats for ACP sessions, branch/parent/changed files/diff stat/ship
blockers for worktrees, trigger secret **env name only**, delivery body
SHA-256/history, and team roles/members. No secrets or tokens are rendered.

The Fleet grid renders calm live cards in two columns (one when narrow), each
naming the item, what it is doing, permissions needed, and steer/run guidance.
`Enter` opens the detail/actions view; `Esc` first cancels an inline prompt or
returns from detail to the card grid, and a second `Esc` leaves Fleet for Chat.
Up/down (or `k`/`j`) move between card rows while preserving the column;
left/right (`h`/`l`) move between cards linearly. Context actions always show
hints and require inline confirmation (`y` confirms, `n`/Esc cancels; prompt
input shows typed text and Enter sends, Esc cancels). Home/End, PgUp/PgDn, `r`
refresh, `?` keys help, and row/filter clicks remain available:

| Row | Keys | Effect |
| --- | --- | --- |
| Harness | `c` | Connect a found, disconnected ACP agent in `ask` mode (confirm) |
| ACP session | `p`, `c`, `a`, `d`, `x` | Prompt/steer, cancel running turn, approve/deny exact permission request (one-shot), disconnect/teardown |
| Worktree | `s`, `P`, `x`, `b`, `d` | Plan commit ship / plan draft PR ship (read-only), execute planned ship with digest confirmation, abort plan, discard worktree |
| Ship | `x`, `b` | Execute planned ship / abort plan |
| Trigger | `t` | Pause or resume |
| Delivery | `a`, `x` | Approve (queues durable turn) / reject pending delivery |

Narrow terminals fall back to a stacked list/detail layout without overflow;
rendering is deterministic under reduced motion. E2E backend tests drive the
real fixture ACP agent (`tests/fixtures/fake_acp_agent.py`) for connect,
permission grant/deny, streaming, steer, cancel, teardown, and offline
degradation; UI tests in `ui/test/fleet.test.ts` exercise panel rendering,
selection preservation, keyboard/mouse/prompt flows, stale/offline states, and
action RPC wiring.

## Configuration and operations

New config keys (all validated by `core/config.py`):

| Key | Default | Purpose |
| --- | --- | --- |
| `delegate_worktree_isolation` | `auto` | `auto` / `on` / `off` worktree policy for delegated children |
| `worktree_root` | `""` | Dedicated worktree root (default sibling `<repo>.worktrees`) |
| `worktree_max_active` | `8` | Active worktree cap (1–64) |
| `worktree_min_free_mb` | `256` | Minimum free disk MB before creating a worktree |
| `worktree_retain_dirty` | `true` | Retain dirty/ahead worktrees (dirty/ahead are never silently discarded) |
| `event_triggers_enabled` | `true` | Enable signed trigger ingress |
| `lifecycle_hooks` | `[]` | Bounded argv hook specs for lifecycle events |
| `push_notifications_enabled` | `true` | Enable Web Push sender work |
| `team_mode` | `"single"` | `single` operator compatibility or `team` ACL mode |
| `acp_agents` | `[]` | Configured external ACP agents (name + argv command, max 32) |

Environment: `MACHINA_VAPID_PUBLIC_KEY`, `MACHINA_VAPID_PRIVATE_KEY`,
`MACHINA_VAPID_SUBJECT` (Web Push), trigger secret env vars referenced by name
from `secret_env`, and `MACHINA_OPERATOR_PRINCIPAL` for stdio gateway actor
attribution (HTTP `/rpc` sets its actor from auth context).

Upgrades rely on runtime schema application; PostgreSQL remains the only
durable store (no Docker, no SQLite substitute). Shutdown stops the detached
runner and closes live ACP processes; startup reconciles orphaned detached
turns and expires stale pending trigger approvals.

## Verification

- `verification/lean/MachinaVerification/ControlPlane.lean` contains universal
  theorems and executable checks for worktree admission/cleanup, ship execute
  gate, trigger ingress precedence/transitions, team role/ACL monotonicity and
  guards, durable turn claims/recovery/cancel/status/idempotency, and push
  dedupe/failure classification/limits.
- `verification/conformance/export_fixtures.py` exports `control_plane.*`
  fixtures from the real Python kernels; `expected_fixtures.txt` pins them and
  `MachinaTests` cross-checks each against the Lean model. `Protocol.lean` /
  `Auth.lean` pin the 37 core operations and mobile scopes including `push`.
- `verification/FEATURE_COVERAGE.{md,json}` includes the
  `control-plane-governance` row.
- Repository tests: `tests/test_worktrees_ship.py`,
  `tests/test_event_triggers_hooks.py`, `tests/test_acp_client.py`,
  `tests/test_durable_mobile_push.py`, `tests/test_team_identity.py`,
  `tests/test_fleet_rpc.py`, existing mobile/device/restart suites, and
  `ui/test/fleet.test.ts`.
