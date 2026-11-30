# Resident, autonomy, memory, and permission layers — deep audit

Date: 2026-11-29
Scope: `machina/resident/`, `machina/permissions/`, their interaction with
`machina/memory/`, and the resident paths through `machina/core/orchestrator.py`.
Mode: read-only. No gateway started, no live DB connection, no external sends, no
code edits. Existing tests are cited by name but were **not executed** here; a
read-only Python import probe was used for prompt-size numbers.

## 1. Verdict

The **personal cycle itself is coherent**. It is one workflow, not two parallel
half-implementations:

`heartbeat tick` → `life.due` (`resident_life.next_at` + personal grant) →
`TurnLifecycle.acquire_claim` → `_admit` (one running run, daily token/cost and
storage reservation) → load self-model + motivation + ranked candidates → a
bounded prompt with **no tools** → one provider call → strict JSON → fixed-name
artifact in `~/.machina/resident-life` through the permission broker → DB run +
project checkpoint → bounded self-model update → episodic memory → initiative
event → `next_at` → next tick.

The **authority and lifecycle layers around that cycle are not coherent**.
There are two mode sources (`resident_profile.autonomy_mode` and
`sessions.execution_mode`), two grant stores (`resident_grants` and
`permission_grants`), two presence/time sources (the daemon and
`resident_presence`), and multiple `restore()` entrypoints that can each start a
heartbeat. The most important result is a **P0 revocation gap**: changing
Maki's autonomy away from `full` does not revoke the live full grants, does not
fence running full workers, and does not downgrade archived worker sessions.
A full worker can therefore keep acting after the operator believes they
switched Maki to ask/auto-safe.

## 2. Severity summary

| ID | Severity | Area | Finding | Status |
|---|---|---|---|---|
| PA-01 | **P0** | authority | Autonomy downgrade does not revoke/fence running or archived full workers | Broken by inspection |
| PA-02 | P1 | authority | Full grant bypasses final review for MCP connector sends | Broken by inspection |
| PA-03 | P1 | authority | Profile autonomy and durable `sessions.execution_mode` are two sources; bootstrap and `/mode` can diverge | Broken by inspection |
| PA-04 | P1 | lifecycle | `ensure_session` can spin forever on a dangling profile session | Broken under a dangling row |
| PA-05 | P1 | lifecycle | One unanswered commitment approval blocks the heartbeat indefinitely | Broken by inspection |
| PA-06 | P1 | spend | Commitment `budget` is stored but never enforced; no token cap | Broken by inspection |
| PA-07 | P1 | persistence | Personal artifact storage cap is never reclaimed; personal life stops forever at the cap | Broken by inspection |
| PA-08 | P1 | authority | `resident.kill`/mode downgrade do not revoke descendant permission grants; archived workers retain full | Broken by inspection |
| PA-09 | P1 | presence | Foreground/commitment busy time is counted as downtime; presence has no owner fence | Broken by inspection / multi-process untested |
| PA-10 | P2 | lifecycle | Only 8 of 24 projects are visible in status, and only 3 in the cycle prompt | Design gap |
| PA-11 | P2 | lifecycle | Admission uses a stale `now` for the run lease; pre-admission prompt failures retry without backoff | Risk |
| PA-12 | P2 | locks | `life.configure` takes locks in a different order from `_admit`/`_commit` | Deadlock risk |
| PA-13 | P2 | IO | Filesystem reconciliation runs in a thread while holding the `resident_life` row lock; disabled on Windows | Performance / portability |
| PA-14 | P2 | performance | Daemon does 1 s DB polling during a commitment and 0.5 s approval polling; status polls do many queries | Performance |
| PA-15 | P2 | initiative | No DB uniqueness for initiative references; 1-minute claim reset can duplicate; no focus/availability check at delivery | Risk |
| PA-16 | P2 | reflection | RSI proposal failure skips `mark_reflection`; failed cycles do not advance the reflection cadence | Bookkeeping |
| PA-17 | P2 | self-model | `recentActivities` is lifetime evidence count; snapshots show undecayed strength; context motivation uses only 3 projects | Semantics |
| PA-18 | P2 | memory | Core memory has a read limit but no row cap; `resident_remember` can create unbounded rows | Data growth |
| PA-19 | P2 | authority | Empty grant targets become `*`; RPC approval resolution has no digest and is not session-scoped | Breadth / local surface |
| PA-20 | P2 | dead code | `resident_pending_approvals`, batch tools, `active_goals`, and `resident.setup` are unwired; handoff turns get a coordinator policy whose tools are absent | Dead / inconsistent |
| PA-21 | P2 | lifecycle | `resident.start` interval is not persisted; `resident.stop` does not await the daemon; two daemons can race | Risk |
| PA-22 | P2 | routing | Resident route forces every worker model; desktop worker capability is selected by task-text substring | Coupling |
| PA-23 | P2 | policy | `resident-life-artifact` is a request-supplied capability not bound to the resident-life path | Defense in depth |
| PA-24 | P2 | setup | Notch setup cannot create a missing token file; `resident.setup` is documented but has no RPC | Ops |
| PA-25 | P2 | identity | Two personas and two names (profile and self-model) can diverge; personal cycle ignores profile persona | Consistency |
| PA-26 | P2 | retention | No retention for runs, events, self-updates, audit rows, or artifacts; archive accumulates | Data growth |
| PA-27 | P2 | persistence | Crash between artifact write and DB commit leaves an unlisted file; reservation is kept but no listing/cleanup | Known/documented |
| PA-28 | P2 | goals | Completed one-shot goals stay `active`; `budget`/`plan` are dead; `heartbeat_dispatched_at` is an undocumented one-shot marker | Semantics |
| PA-29 | P2 | memory | With memory approval on, personal episodes become pending and are silently not recallable | Consistency |
| PA-30 | P2 | performance | `resident_context_block` and `life.cycle` load the self-model twice; status polls are N+1 | Performance |
| PA-31 | P2 | authority | `grant_full_authority` can leave `execution_mode=full` without a grant if the grant write fails | Partial elevation |
| PA-32 | P2 | wakeups | Connector approvals resolved with `rememberConnector` wake with an empty turn/session event | UI polish |

Totals: **1 P0, 8 P1, 23 P2** (32 findings). The P0 is PA-01; the P1 set is
PA-02 through PA-09.

## 3. The real personal cycle, end to end

### 3.1 Schedule and admission

1. `ResidentDaemon.restore` starts a daemon when the profile is not paused and
   `heartbeat_enabled` OR `resident_life.enabled` OR an active project handoff
   exists (`resident/daemon.py:406-430`). Every gateway that calls `restore`
   gets its own daemon; there is no DB owner/lease.
2. `tick` returns early if paused, if this process's gateway has a foreground
   turn, or if the DB is disconnected (`daemon.py:146-157`).
3. Presence is observed before any work (`daemon.py:158-166`), then reflection
   runs (`:167-185`), then a due project handoff (`:186-188`), then one
   commitment (`:189-195`), then at most one personal cycle (`:196-201`).
4. `life.due` requires `resident_life.enabled`, `next_at <= now`, not paused, a
   session, and a live/covering `resident_grants` row
   (`resident/life.py:175-188`). `_admit` repeats the check under a
   `resident_life` row lock, retires expired runs, reconciles uncertain
   reservations, computes the UTC-day spend, applies token/cost/storage caps,
   and inserts one run (`life.py:429-544`). A partial unique index on
   `(profile_key) WHERE status='running'` enforces one run
   (`db/resident_schema.sql:191-192`).
5. The session claim is acquired before admission with a 360 s TTL
   (`core/turns.py:59`, `life.py:1283`). A foreground prompt can interrupt a
   personal run during admission (`gateway/server.py:1131-1139`).

### 3.2 Self-model/motivation selection

`life.cycle` loads the durable self-model, computes eight motivation values,
scores `continue`, `start`, `reflect`, `share`, and `rest` candidates, and
passes a bounded projection to the model (`life.py:1242-1266`;
`self_model.py:1192-1410`). **This is advisory, not enforced.** The parser
accepts any displayed active project for continue/finish/abandon, accepts
`start` regardless of `can_start`, and accepts any model-supplied
`candidateKey` (clamped to 80 chars) without checking that it names a displayed
candidate (`life.py:574-669`). `drive` is clamped to
`CANDIDATE_KINDS` and `candidate_key` is stored with the run, but neither is
used by the next selection. `reflect` and `share` are intentionally executable
as `start` artifacts, not as the reflection kernel; existing tests pin that
(`tests/test_resident_self.py:542-576`).

### 3.3 Prompt, inference, artifact, persistence

The prompt says explicitly: one JSON object, no narration, no tools, no
network/shell/external access, project records are untrusted evidence
(`life.py:755-786`). `_messages` shrinks evidence under an 8,192-byte bound
(`life.py:787-829`). A read-only probe of an empty projection measured a
4,973-byte system prompt and a 5,399-byte input bound; with the 2,048-token
output reservation, the empty-cycle reservation is 7,447 tokens. That is
consistent with the daily 12,000-token default once actual usage replaces the
reservation.

`_think` fences `may_have_dispatched` before inference, calls one
`usage_store.complete_call`, checks `_allowed` every second under a 60 s
timeout, and cancels/joins the call (`life.py:1113-1155`). `_commit` locks the
life/profile/grant/run rows, writes the project row and artifact inside the DB
transaction, stores the SHA-256 revision and actual size, increments
`resident_grants.actions_used`, updates `next_at`, applies the bounded
self-model outcome in a savepoint, and writes an episodic memory
(`life.py:933-1069`). Artifact write is fixed-name under the resolved
`resident-life` workspace and is revalidated by the broker request target
`life.py:892-930`; `write_file` uses the broker-stamped workspace snapshot.

This part is a real, single pipeline. Its weaknesses are the admission clock
(PA-11), lock order (PA-12), storage reclamation (PA-07), and the extra
reflection/initiative surfaces described below.

### 3.4 Reflection, initiative, next cycle

Reflection is **not part of the personal cycle**. `daemon.tick` runs
`reflection.run` on a separate cadence before commitment/personal work
(`daemon.py:167-185`). It reads completed/rested runs, records one bounded
self-model reflection, and may propose one RSI rule
(`resident/reflection.py:43-176`). The personal-cycle `reflect` candidate is a
different thing: it asks the model to save a reflection artifact and creates a
project (`life.py:597-607`). Both are intentional per tests, but they are two
different reflection mechanisms sharing one name (PA-20/PA-17).

Initiative is also split: `record_personal_work` creates one durable
`resident_events` row after a saved artifact (`life.py:1329-1343`;
`initiative.py:851-934`); delivery happens later through
`resident.status`'s `initiative.deliver_ready` (`gateway/features/resident.py:93-98`;
`initiative.py:659-749`) or the notch's event watcher. The notch expects a
claimed item to appear as `shared` in `life.status`
(`notch/Sources/MachinaNotch/NotchModel.swift:162-189,233-240`). This part is
coherent, but the delivery/dedupe edges have gaps (PA-15).

### 3.5 Persistence, restart, and demo data

- **Creation time/age.** `resident_profile.created_at` is the durable creation
  time; `resident.status` exposes it and the notch computes age from it
  (`store.py:341,436`; `notch/.../NotchModel.swift:231`). Projects have
  `created_at`/`updated_at` (`resident_schema.sql:159-167`), runs have
  `started_at`/`finished_at`/`expires_at`, and artifacts have no separate
  metadata beyond the run row.
- **Survives restart.** Profile/session, projects, runs, self-model, presence,
  initiative events, goals, and grants are DB rows. Artifacts are files under
  `~/.machina/resident-life`; `verified_project_excerpts` reads them only when
  the SHA-256 revision matches (`life.py:672-700`). Episodic memories are rows
  in `memories` under `agent_id='maki-life'` (or pending under the memory
  approval gate; PA-29).
- **No hardcoded demo data.** Production code never inserts a demo project,
  run, memory, or event. `ensure_profile` inserts only the default Maki
  profile/name/persona (`store.py:111-125`); `life.configure` inserts an empty
  settings row/grant; self-model `ensure` inserts default identity/traits only
  (`self_model.py:332-353`). The project titles in `docs/HANDOFF.md` are
  recorded live output, not code, and the only project/run inserts I found are
  in tests (`tests/test_resident_life.py`, `tests/test_resident_acceptance.py`).
- **Interrupted cycles.** A run past its 120 s lease is marked `interrupted` by
  the next admission; the unique partial index ensures one running row
  (`life.py:448-460`; `resident_schema.sql:191-192`). Storage reservations for
  uncertain failed runs are reconciled only when no canonical file exists
  (`life.py:461-477`). A crash after the file write leaves an unlisted file
  (PA-27).
- **Orphaned workers/claims.** Descendant claims expire by TTL and are fenced
  by `resident.kill`/goal pause (`store.py:171-201`); resident workers are
  archived rather than deleted (`orchestrator.py:935-940`), so their sessions
  and permission grants persist (PA-08). Pending approvals have no automatic
  TTL and can outlive the worker (PA-05/PA-19).
- **Duplicate initiative.** `enqueue` deduplicates by `payload.reference` with
  a `NOT EXISTS` predicate, but there is no unique DB constraint and delivery
  has a 60 s claim reset, so concurrent/crash cases can duplicate (PA-15).

## 4. Authority model

### 4.1 Sources of truth

- **Autonomy profile**: `resident_profile.autonomy_mode` (`ask|auto-safe|full`),
  mapped in `runtime._SESSION_MODES` (`runtime.py:24`). `auto-safe` maps to
  `workspace`.
- **Durable session authority**: `sessions.execution_mode`, read fresh by
  `session_mode.resolve_effective_mode` (`session_mode.py:311-318`) and by the
  broker's execution context. This is what actually authorizes tool modes.
- **Permission grants**: `permission_grants` for the broker, with
  `mode/capability/digest/scope_path/expires_at/revoked`.
- **Resident grants**: `resident_grants` for personal life, project handoffs,
  and connector standing grants, with `scope` JSON, `max_actions`,
  `expires_at`, `revoked_at`.
- **Approvals**: `permission_approvals`, plus the broker's per-turn grant cache.

`coordinator_authority` reads the durable `execution_mode` and a **fresh**
full grant, deliberately bypassing the turn cache
(`runtime.py:323-351`). `worker_runtime` resolves the resident root route for
descendants (`runtime.py:283-313`). `orchestrator.delegate` copies a full grant
to each child with the source grant's expiry and persists the child's
`execution_mode` (`orchestrator.py:629-660`). This is the intended inheritance
path and is pinned by `tests/test_resident_delegation_authority.py:460-520`.

### 4.2 Verification of the good paths

- Full authority requires both `mode == "full"` and a live full grant, and is
  checked fresh (`runtime.py:340-351`; `policy.py:1013-1024`). A full label
  without a live grant does **not** mint a full worker
  (`orchestrator.py:405-407`; test `:550-571`).
- Explicit grant revocation fences a worker in the same turn because
  `inherited_full_authority_is_live` reads the source grant with `fresh=True`
  (`broker.py:72-90`; test `:669-694`).
- Approval execution is atomically claimed once (`store.py:662-728`); allow-once
  saves no reusable grant (`broker.py:423-433`); exact digest revalidation is
  enforced (`broker.py:417-420`).
- Desktop actions require a live worker turn, a claimed approval, no
  grant-mediated resolution, and an exact reviewed sequence
  (`resident/desktop.py:40-85`; `broker.py:177-184`).
- `resident.kill` fences claims and retires pending/approved approvals for the
  descendant family (`store.py:171-201`; gateway `:833-858`).

### 4.3 The failure paths

- **PA-01/P0**: changing `autonomy_mode` away from `full` does not revoke the
  full grant, does not fence workers, and does not change descendant sessions.
  The coordinator grant remains live, so the broker's source check still
  passes. See §5.1.
- **PA-08/P1**: descendant grants are independent rows. `resident.kill` revokes
  `resident_grants` and the coordinator's `permission_grants` (via
  `activate_durable_mode`), but not the archived workers' `permission_grants`.
  Archived workers are retained (`orchestrator.py:935-940`), so the grants are
  retained.
- **PA-02/P1**: full grants bypass all `REVIEW_CAPABILITIES`, including
  `mcp_external_review`; only `CONFIRM_OPERATIONS`/`opencli-send`/desktop are
  forced pending first.
- **PA-19/P2**: the RPC approval path does not pass `expected_digest` and is not
  scoped to Maki's session; the local notch token can list/resolve another
  session's approval if it knows the session/request IDs.
- **Cache staleness**: `permissions.store` caches grants per broker turn;
  revocation by another process is only observed on the next turn
  (`store.py:45-70,249-277`). This is documented, but a resident worker turn can
  be long, so "revoked" may not mean "stopped" for one turn.

## 5. Findings

Every finding below carries its severity in the heading (P0 / P1 / P2), a
**Where** code-location set, an **Evidence** section, and a concrete
**Fix**. Severity scale per the audit wave rules: P0 blocker, P1 correctness,
P2 polish.

### 5.1 P0 — PA-01: autonomy downgrade is not a revocation

**Where:** `machina/gateway/features/resident.py:452-464`,
`machina/core/orchestrator.py:629-660`,
`machina/permissions/broker.py:72-90`,
`machina/gateway/features/mode.py:127-131`,
`machina/core/session_mode.py:334-340`,
`machina/resident/store.py:185-201`.

**Evidence.** When `resident.profile.set` receives `autonomyMode`, it
persists the mapped mode to the **coordinator session only** and calls
`grant_full_authority` only when the new mode is `full`. There is no
`permission_broker.revoke`, no `fence_resident_workers`, no
`activate_durable_mode`, and no loop over descendants. `orchestrator.delegate`
has already created a separate full grant for every worker
(`orchestrator.py:645-657`) and set that worker's `execution_mode` to `full`
(`:658-660`). The broker's inherited-authority check only asks whether the
source grants named in `full_grant_sources` are still live
(`broker.py:72-90`); the coordinator's grant was **not revoked**, so it is
still live. The worker's own full grant is also still live.

**Impact.** A worker created while Maki was `full` can continue executing
full-authority actions after the operator switches the profile to `ask` or
`auto-safe`. This includes terminal commands, credential access, destructive
operations, and connector calls that the full fast path allows. The UI and
`resident.status` report the new lower autonomy while the running worker still
holds the old authority. `/mode ask` is better (it revokes the coordinator's
session grants) but still does not fence running worker claims or revoke child
grants; only `resident.kill` fences.

**Concrete fix.** Add one durable `revoke_resident_authority(session_id)`
operation that, in one transaction:
1. revokes all `permission_grants` for the coordinator and every descendant
   (same family CTE as `fence_resident_workers`);
2. sets descendant `sessions.execution_mode` to the new mapped mode (or `ask`);
3. expires descendant claims and cancels pending approvals via the existing
   fence helper;
4. cancels live delegations (`cancel_live_delegations`);
5. invalidates the grant cache and any per-turn mode snapshots.
Call it from `resident_profile_set` on any non-full mode change, from
`/mode` changes, and from `resident_kill`. As defense in depth, make a copied
child full grant valid only while its source grant and the source session's
mode are live, or tag child grants with the source grant ID and validate both
at `_has_full_grant`.

**Status:** broken by inspection. The existing tests cover explicit
`revoke_grants(coordinator)` while `parent_authority` is set
(`tests/test_resident_delegation_authority.py:669-694`), not an autonomy
profile downgrade. No test creates a full worker, downgrades, and then guards a
new child action.

### 5.2 P1 — PA-02: MCP sends bypass the final confirmation under full authority

**Where:** `machina/permissions/policy.py:27-36,1030-1058`,
`machina/connectors/execution.py:115-124`,
`machina/connectors/policy.py:522-539`, `docs/RESIDENT.md:109-111`.

**Evidence.** `CONFIRM_OPERATIONS` contains `tool.apple_mail_send`,
`tool.web_form_submit`, and `tool.opencli.send`. `call_spec` classifies every
non-`trusted_read` MCP tool as `needs_approval` but gives it only the
`mcp_external_review` capability. `decide` checks `CONFIRM_OPERATIONS` and
`opencli-send` first, then immediately returns `allowed` for a live full grant
before `_sensitive_capabilities` runs. `mcp_call` is not in
`CONFIRM_OPERATIONS`, so a Gmail/Slack/other connector "send" tool is allowed
without a final card whenever Maki has full authority.

**Impact.** This contradicts the documented promise that external sends and
irreversible actions still need approval (`docs/RESIDENT.md:109-111`) and the
notch copy that email, a message, or a form submission "always need your final
confirmation" (`notch/Sources/MachinaNotch/MakiWorkPages.swift:728-732`). It
also makes the "final review" guarantee depend on which transport the send
uses.
`tests/test_resident_delegation_authority.py:697-718` only proves
`apple_mail_send` and `web_form_submit`.

**Concrete fix.** Extend the connector classification with an explicit
irreversible-send capability (or an exact operation such as
`tool.mcp_call.send`) and add it to the forced-pending set, or change `decide`
so a full grant still requires `pending` when `mcp_external_review` is present
and the connector tool is classified as a send. Bind the exact connector,
account, tool, schema revision, and arguments. Add a regression test for an
MCP send under a full grant.

### 5.3 P1 — PA-03: profile autonomy and durable execution mode are two sources

**Where:** `machina/resident/runtime.py:316-320,385-415`,
`machina/core/session.py:108-112`,
`machina/core/session_mode.py:303-318`,
`machina/gateway/features/resident.py:452-462`,
`machina/gateway/features/mode.py:117-140`.

**Evidence.** `resident.profile.set` is the one path that keeps both stores
aligned: it calls `_apply_mode` and then `session_manager.set_execution_mode`
(`resident.py:452-462`). The other paths do not. `ensure_session` creates the
session with no `execution_mode` (`runtime.py:399-405`), so it takes the global
default `ask` (`session.py:110`; `config.py:492`), then `_apply_mode` writes
only the in-process registry with the profile's `auto-safe`→`workspace`
mapping (`runtime.py:316-320`). A fresh profile therefore reports `auto-safe`
while durable tool authorization resolves `ask`. In the other direction,
`/mode full` on the resident session calls `activate_durable_mode`, which
writes `sessions.execution_mode=full` and creates the grant
(`mode.py:117-140`; `session_mode.py:321-360`), but never updates
`resident_profile.autonomy_mode`; the next `ensure_session` re-applies the
stale profile to the registry. `resolve_effective_mode` reads durable only
while the DB is connected and otherwise falls back to the registry
(`session_mode.py:303-310`), so the same session can resolve differently by
path.

**Impact.** The notch/`resident.status` can understate real authority after
`/mode full` (profile says auto-safe while the durable mode and grant are full),
or overstate it on a fresh bootstrap (profile says auto-safe while tools run
ask). Combined with PA-01/PA-08, the displayed autonomy is not a reliable
statement of what Maki can do.

**Concrete fix.** Make `sessions.execution_mode` the single authority and
`resident_profile.autonomy_mode` its projection. On bootstrap, create the
session with `_SESSION_MODES[profile.autonomy_mode]`; on `/mode` for the
resident coordinator, update the profile in the same transaction (or stop
presenting the profile as authority); in `ensure_session`, reconcile durable
vs profile with one explicit rule and use `_apply_mode` only to cache the
durable value. Have `resident.status` report the durable effective mode. Test
both directions: fresh profile → `workspace`, and `/mode full` → status shows
`full`.

### 5.4 P1 — PA-04: `ensure_session` can loop forever on a dangling session

**Where:** `machina/resident/runtime.py:385-415`;
`machina/db/resident_schema.sql:4-16`.

**Evidence.** If `resident_profile.session_id` is non-null but
`session_manager.get_fresh` returns `None`, the code enters the profile-lock
transaction, sees `profile["session_id"] is not None`, and executes
`continue` without changing anything (`runtime.py:398-403`). The loop then
repeats the same state forever, issuing DB queries as fast as the event loop
allows. The schema has `ON DELETE SET NULL`, so a normal delete avoids it, but
`CREATE TABLE IF NOT EXISTS` does not add the FK to a pre-existing table and
there is no migration that does. A corrupt/restored row can also produce it.

**Impact.** Any `resident.status`, `ensure_session`, or daemon tick can hang in
a tight loop; the daemon logs nothing useful and never reaches presence/tick
work.

**Concrete fix.** If a non-null session ID resolves to `None`, clear it under
the profile lock (`UPDATE resident_profile SET session_id=NULL`) and create a
new session in the same transaction, or raise a typed `ResidentError`. Never
`continue` without a state change. Add an idempotent migration that ensures the
FK exists. Test with a manually dangling `session_id`.

### 5.5 P1 — PA-05: one unanswered approval blocks the heartbeat forever

**Where:** `machina/resident/daemon.py:329-345,390-394,194-195`,
`machina/gateway/server.py:203-230`,
`machina/permissions/broker.py:379-394`,
`machina/core/config.py:502`.

**Evidence.** `_run_commitment` installs an interactive approval handler that
awaits `_await_approval_decision`. That helper polls the durable approval row
every 0.5 s with no deadline while the row is pending. `approval_timeout`
defaults to `0`, which the broker explicitly treats as "wait for the human".
The daemon's 300 s commitment timeout deliberately excludes review time. The
daemon's `tick` awaits `_run_commitment`, so while one approval is pending no
new commitment, project handoff, reflection, or presence tick runs. Only
`_personal_while_waiting` keeps personal cycles alive.

**Impact.** A single never-answered approval (operator asleep, client closed,
stale card) effectively parks the commitment half of the heartbeat until the
gateway restarts or the operator kills Maki. The approval row also survives
forever, because there is no automatic approval TTL.

**Concrete fix.** Run each commitment in a supervised background task and let
`tick` continue (with a DB-backed `resident_commitments` lease). Alternatively,
return a typed `NeedsApproval` at a bounded review deadline and resume later;
do not exclude review waits from a total wall bound. Add a test that leaves a
pending approval and asserts a second goal/handoff/presence tick still runs.

### 5.6 P1 — PA-06: commitment budget is accepted but never enforced

**Where:** `machina/resident/store.py:1042-1062,1170-1201`,
`machina/resident/daemon.py:268-285,391-394`,
`machina/core/react_loop.py:99-188`.

**Evidence.** `create_goal` accepts and stores a `budget` JSON, but the gateway
RPC never passes one (`gateway/features/resident.py:186-199`) and the only
claim query (`claim_heartbeat_goal`) returns `id,title,detail,dispatched_at,
resume_worker_id` without selecting `budget`. `_run_commitment` does not read
it. The worker is bounded only by the 300 s compute timeout, with approval waits
excluded, and the ReAct loop has no iteration/token cap (see the separate
`core-turn-tools.md` F3).

**Impact.** A commitment can spend an unbounded number of provider tokens and
tool calls within the compute window, and a user-supplied budget has no effect.
There is no daily/commitment token ledger analogous to `resident_life`.

**Concrete fix.** Return `budget` from `claim_heartbeat_goal` and enforce it
through `usage_store` reservation/limits for the child session, or pass it to
the orchestrator as a hard token/cost cap. Add a total wall-clock bound that
includes review wait. Record the used spend in the goal/worker row. Test with a
budget of one small call.

### 5.7 P1 — PA-07: personal artifact storage is never reclaimed

**Where:** `machina/resident/life.py:429-544` (especially `:487,509-512`),
`machina/resident/life.py:26`, `machina/db/resident_schema.sql:147-157`.

**Evidence.** `_admit` computes `bytes = sum(r.reserved_bytes)` over **all**
runs. Completed runs store their actual artifact size, not zero. There is no
`DELETE`/retention path in `machina/resident/` or the gateway for
`resident_life_runs` or the `resident-life` directory; `_runs_without_artifacts`
only releases failed/interrupted reservations whose files are absent. The
default `storage_bytes` is 1 MiB and each artifact reserves 4,096 bytes
(`ARTIFACT_LIMIT`), so roughly 256 completed artifacts saturate the cap.

**Impact.** Once `spent["bytes"] + ARTIFACT_LIMIT > storage_bytes`, `_admit`
returns `None` forever (not just until the next day; the same check repeats),
so personal life stops completely — even `rest` needs admission. The UI shows
"Personal activity budget exhausted"; the user must raise the cap or manually
delete files/rows. The docs acknowledge only the smaller crash orphan case
(`docs/RESIDENT.md:223-226`).

**Concrete fix.** Add a retention/cleanup policy: delete (or archive and exclude
from accounting) artifacts older than a configurable window, remove their
runs/projects, or compute storage from an actual on-disk directory scan minus
known orphans. Expose the used/limit in `life.status`. Add a test that fills the
cap and asserts an explicit cleanup path restores a cycle.

### 5.8 P1 — PA-08: descendant grants survive kill/downgrade and archived workers

**Where:** `machina/gateway/features/resident.py:833-858`,
`machina/resident/store.py:171-201`,
`machina/core/orchestrator.py:935-940`,
`docs/RESIDENT.md:120,171`.

**Evidence.** `resident.kill` calls `fence_resident_workers` (claims and
approvals only) and `activate_durable_mode` for the coordinator (revokes only
that session's `permission_grants`). `fence_resident_workers` never touches
`permission_grants`. Resident workers are archived, not deleted
(`orchestrator.py:935-940`), so their sessions and their copied full grants
remain. The docs say kill "revokes every active grant" and "fences detached
Maki workers, retires their unused approvals and revokes grants".

**Impact.** The explicit emergency stop does not actually remove all granted
authority. If a worker session is later resumed by a path that does not impose
the coordinator's current cap (direct session prompt, API resume, or a race
before the coordinator's own authority is re-read), its own full grant still
authorizes full actions. At minimum, the grant list/audit is misleading.

**Concrete fix.** Extend the kill/downgrade transaction to revoke every
`permission_grants` row whose `session_id` is in the resident family, and set
those sessions' `execution_mode` to `ask`/`workspace`. Consider deleting or
redacting archived worker grants after a retention period. Add a test that
creates a full worker, calls kill, and asserts
`permission_grants.revoked` for the worker and `sessions.execution_mode != full`.

### 5.9 P1 — PA-09: presence counts foreground/commitment time as downtime

**Where:** `machina/resident/daemon.py:151-153,194-195`,
`machina/resident/presence.py:209-248,310-394,426-472`,
`machina/api/app.py:163-165`, `machina/gateway/server.py:868-870`.

**Evidence.** `tick` returns as soon as `gateway.turn_running(session.id)` is
true, without calling `presence.tick` or `finish_tick`. The next tick compares
`last_tick_at` with now and, if the gap exceeds `interval + 180`, counts missed
cycles and emits an "unavailable" context line. A commitment also blocks the
daemon, so its compute time can be counted as absence. `resident_presence` has a
single row and no owner token; `mark_started` increments the epoch for every
process, and `suspended` marks the single row asleep even if another process is
still running. Both `api/app.py` and `gateway/server.py` call `restore`.

**Impact.** Maki can be told it was "unavailable" while it was actually in a
long conversation or doing a commitment. Missed-cycle counts and the notch
presence state become inaccurate. Two gateways (e.g. TUI + service) can flap
each other's presence because each `suspended` overwrites the shared row.

**Concrete fix.** Add a presence owner/lease (boot ID + PID + heartbeat
timestamp); only the current owner may mark suspended or count a gap. Record a
`busy`/completed observation before returning on foreground busy and after a
commitment finishes, rather than leaving the old `last_tick_at`. Add a
two-process presence test.

### 5.10 P2 — PA-10: project visibility and rotation

**Where:** `machina/resident/life.py:191-212,215-226,406,1247`;
`machina/resident/life.py:29`.

**Evidence.** `MAX_PROJECTS` is 24, but `life.status` calls `projects()` with the
default `limit=8`, so the notch sees at most 8 projects. The cycle prompt
displays at most 3: the top two plus one rotating alternative
(`alternatives[runs % len]`). The model can only continue/finish/abandon a
displayed project (`life.py:647-656`). A project with low engagement can wait
many cycles before appearing; at 24 active projects, new starts are declined,
and a project outside the current three cannot be closed in that cycle. The
rotating third slot gives each alternative a turn only once every (active-2)
runs. **Fix:** return `MAX_PROJECTS` in status and show all 24 (or paginate),
and display/rotate all active projects in the prompt within the input bound.
Test with 24 projects.

### 5.11 P2 — PA-11: stale admission clock and pre-admission failures

**Where:** `machina/resident/life.py:1236,514,542,829,1255-1267`.

**Evidence.** `cycle` captures `now` before building the prompt, self-model
projection, and verified excerpts, then `_admit` uses that same `now` for
`started_at` and `expires_at = now + 120`. A prompt build longer than 120 s can
create a run that is already expired, so `_think`/`_commit` fail. Also, if
`_messages` raises before `_admit` (pathological persona/evidence), no `next_at`
is written, so the daemon retries the same failure every interval with no
backoff. **Fix:** take a fresh clock inside `_admit`; on pre-admission
prompt/price failures, write a bounded `next_at`/reason. Test with a slow
projection and an oversized persona.

### 5.12 P2 — PA-12: inconsistent lock order can deadlock

**Where:** `machina/resident/life.py:128-137` (`configure`:
`resident_life` insert → `self_model.ensure` → `resident_life FOR UPDATE`),
vs `life.py:429-447` (`_admit`: `resident_life` → `resident_profile`) and
`life.py:1044-1059` (`_commit`: holds `resident_life`/profile/grant/run then
`self_model`).

**Evidence.** An operator toggling personal life while a cycle commits can have
`configure` holding/acquiring `self_model` and waiting for `resident_life` while
`_commit` holds `resident_life` and waits for `self_model`; `_admit` holds
`resident_life` and waits for `resident_profile`, while a `configure` insert
can hold a profile key-share and wait for `resident_life`. Postgres will detect
and abort one, but the API will surface a 500 and the cycle may be
interrupted. **Fix:** establish one lock order (profile → resident_life →
self_model → run/grant) and use it in `configure`, `_admit`, `_commit`, and
`update_profile`; move `self_model.ensure` outside the `resident_life`
transaction. Add a concurrency test with `asyncio.gather`.

### 5.13 P2 — PA-13: filesystem reconciliation under a DB row lock

**Where:** `machina/resident/life.py:461-477`,
`machina/resident/life.py:76-102`.

**Evidence.** `_admit` holds `resident_life FOR UPDATE` and the transaction
while `asyncio.to_thread(_runs_without_artifacts, ...)` stats up to 32 run IDs ×
7 formats. On a slow/network filesystem this blocks admission and every other
writer for the row. `_runs_without_artifacts` returns `[]` when
`fsops.dir_fd_supported(os.stat)` is false (e.g. Windows), so failed-run
reservations are never released there. **Fix:** collect IDs under the lock,
release the lock, reconcile in the thread, then re-lock/update; or use a
per-file existence check in the DB writer; implement a Windows fallback. Test
the slow-filesystem and Windows paths.

### 5.14 P2 — PA-14: polling and N+1 status work

**Where:** `machina/resident/daemon.py:364,386-394`,
`machina/gateway/server.py:203-230`,
`machina/gateway/features/resident.py:93-111`,
`machina/resident/life.py:368-426`,
`machina/resident/store.py:788-811`.

**Evidence.** During a commitment the daemon queries `heartbeat_goal_current`
every second; during a review `_await_approval_decision` queries the approval
row every 0.5 s. `resident.status` calls `profile_status` (approvals/grants/core
memory), `life.status` (presence, settings, runs, projects, self-model,
initiative, which itself does 3+ queries), `worker_history`, `handoffs`,
`turn_active`, desktop actions, and `initiative.deliver_ready`.
`family_pending_approvals` gathers one query per worker (up to 24). **Fix:**
use LISTEN/NOTIFY or a single status snapshot query; increase the commitment
poll to 1–5 s with a cheap lease check; batch family approvals; return a cached
status with an explicit `updatedAt`.

### 5.15 P2 — PA-15: initiative uniqueness and delivery races

**Where:** `machina/resident/initiative.py:438-474,659-749`,
`machina/resident/initiative.py:616-656`,
`machina/db/resident_schema.sql:86-101`.

**Evidence.** `enqueue` uses `INSERT ... WHERE NOT EXISTS` with no unique index,
so two concurrent producers of the same reference can both insert. `deliver_ready`
resets any `claimed` row older than 60 s without `delivered_at`; a server crash
or a slow delivery after a successful `_write` can therefore re-deliver the same
card. `next_ready` checks quiet/cooldown/pending_shared but not
`focus_active`/`user_available`; those are only evaluated at enqueue time.
**Fix:** add a unique partial index on
`(payload->>'schema', payload->>'reference')` for `source='initiative'`; make
delivery two-phase with a client ack (or a much longer claim lease); pass a
current focus/availability signal into `next_ready`. Add concurrent enqueue and
crash-between-deliver-and-mark tests.

### 5.16 P2 — PA-16: reflection bookkeeping can misreport

**Where:** `machina/resident/reflection.py:142-160`,
`machina/resident/daemon.py:167-185`,
`machina/resident/self_model.py:889-919`.

**Evidence.** `reflection.run` records the self-model reflection and then
proposes an RSI rule. If `rsi.propose_rule` raises, `run` raises even though the
reflection was recorded, so the daemon's `else` branch never calls
`presence.mark_reflection`. The notch/self-context then reports the reflection
as not done. Separately, `record_failure` increments `cyclesSinceRest` but not
`cyclesSinceReflection`, so repeated failed cycles do not push the cadence
toward a reflection. **Fix:** wrap the RSI proposal in its own try/except (or
propose before writing), mark presence before proposing, and increment
`cyclesSinceReflection` in `record_failure`. Add a test with a failing RSI
store.

### 5.17 P2 — PA-17: self-model interest semantics

**Where:** `machina/resident/self_model.py:1041-1058,1543-1556`,
`machina/resident/store.py:355-360,414`.

**Evidence.** `ranked_interests` returns `recentActivities = evidenceCount`
(lifetime evidence count), while the fallback path in `life.recent_interests`
returns an actual recent count. `snapshot` returns the stored `strength`, not
`_effective_strength`, so the notch can show a high strength that the ranker
has already decayed. `resident_context_block` computes motivation from
`projects(limit=3)`, so active ratio/engagement are undercounted for the
prompt. **Fix:** expose `effectiveStrength` and a recent window count
separately; derive motivation from all active projects (or a bounded
`MAX_PROJECTS` summary); update the UI/types.

### 5.18 P2 — PA-18: core memory has no row cap

**Where:** `machina/resident/store.py:31-32,207-213,257-289`,
`machina/tools/resident.py:226-263`; `docs/RESIDENT.md:142-144`.

**Evidence.** `CORE_MEMORY_MAX_ROWS=24` is only used by the read query.
`upsert_core_memory` and `resident_remember` can insert unlimited distinct
keys; the UI renders only the newest/pinned 24, so old rows silently accumulate
and are never shown. The docs claim core memory is "bounded to 24 rows".
**Fix:** enforce the row cap on write (evict oldest unpinned, or reject), or
change the docs to "24 rendered"; add a test that 30 inserts leave a bounded
table and a deterministic view.

### 5.19 P2 — PA-19: grant defaults and approval RPC breadth

**Where:** `machina/resident/store.py:455-485,557-588`;
`machina/gateway/features/resident.py:650-689`;
`machina/resident/store.py:841-925`.

**Evidence.** `_clean_scope` defaults `sessions`/`targets` to `["*"]`;
`grant_allows` skips the session check if `session_id` is falsy and treats an
empty target list as `*`. A grant created with only `operations=["file.write"]`
is therefore unbounded by target. The local `resident.approval.list/resolve`
handlers accept any `sessionId` and the non-remember resolve path does not pass
`expectedDigest`. The docs say the notch token scopes approvals to Maki's
session (`docs/RESIDENT.md:129-132`). **Fix:** require explicit targets for
mutating operations or fail closed on empty; require the approval to belong to
the coordinator or a descendant; pass `expected_digest` on every
grant-mediated resolve. Test with a wildcard/empty grant and a foreign session
ID.

### 5.20 P2 — PA-20: dead and unwired surfaces

**Evidence.** The following surfaces exist but are not wired into the resident
model allow-list or the production lifecycle:

- `resident_pending_approvals` (`machina/tools/resident.py:283-296`) is not in
  `COORDINATOR_TOOLS` or `PROJECT_TOOLS` (`runtime.py:31-39`), so the resident
  model cannot call it. The coordinator policy tells Maki to review exact
  pending actions, but the normal tool surface has no way to list them.
- `resident_batch_create/claim/finish/status` (`tools/resident.py:361-444`) are
  in `CORE_TOOL_NAMES` but not in the resident allow-list. `resident/batches.py`
  has no executor/daemon loop; the notch only lists batches. The durable batch
  queue is a half-implementation.
- `active_goals` (`resident/store.py:1112-1113`) has no production caller.
- `resident.setup` is listed as unavailable to devices in
  `docs/REMOTE_MOBILE.md:113`, but no gateway method is registered
  (`gateway/features/__init__.py:405-427`); the local setup path is
  `cli/maintenance.py:662`, not an RPC.
- In a project handoff turn, `agent_factory.py:199-204` restricts tools to
  `PROJECT_TOOLS`, but `resident_context_block` still injects
  `COORDINATOR_POLICY` (`store.py:338`), which tells the model to delegate and
  use tools it does not have. Add a handoff-specific policy or add the tools.
**Fix:** either wire these surfaces with tests or delete them and update the
catalog/docs. Do not leave catalog entries that the resident allow-list
excludes.

### 5.21 P2 — PA-21: start interval, stop await, multiple daemons

**Where:** `machina/gateway/features/resident.py:131-143,176-183`,
`machina/resident/daemon.py:46-67,406-430`.

**Evidence.** `resident.start(intervalSeconds=...)` sets only the in-memory
`ResidentDaemon.interval`; `restore` later creates a daemon with the env/default
interval, not the one stored in `presence.interval_seconds`. `resident.stop`
calls `daemon.stop()` but does not await the returned task, so
`presence.suspended` may not be written before the process/response ends.
`_stopping` holds only one previous task, so rapid stop/start cycles can leave
an older `_run` finishing after a newer one has marked presence started.
**Fix:** persist the requested interval (presence/profile), await the `stop()`
task in the RPC, and key daemon ownership with a lease (also fixes PA-09).

### 5.22 P2 — PA-22: routing and desktop capability coupling

**Where:** `machina/core/orchestrator.py:544-556,700-711`.

**Evidence.** For any resident descendant, `resident_route` is passed as
`provider_override/model_override`, which outranks a specialist definition pin
(`resolve_provider_model` layers, `agent_factory.py:97-110`). The comment for
non-resident workers says the definition wins; resident workers silently do
not. `desktop_worker` is selected by `any(name in task for name in TOOL_NAMES)`,
i.e. task text, not a declared worker capability. **Fix:** make the resident
route a default below the definition pin (or document the override); pass an
explicit `desktop` capability in the delegation spec instead of string
matching. Test a specialist with a model pin and a task that merely mentions a
desktop tool.

### 5.23 P2 — PA-23: resident-life artifact capability is not path-bound

**Where:** `machina/permissions/policy.py:1067-1076`,
`machina/resident/life.py:892-930`.

**Evidence.** `decide` allows a `file.write` with capability
`resident-life-artifact` if every target is inside the request-supplied
`workspace_root`. The capability is a plain string in `ActionRequest`; any
trusted caller that can construct a request can set it and a different
workspace, bypassing `_sensitive_capabilities`. `life._write_artifact` does
verify its own target, but the policy rule itself is broader than the one path
it is meant to serve. **Fix:** require a dedicated `resident_life_root` on the
request (or compare against the configured `life.workspace()`), and keep the
capability out of general `build_request` callers. Add a negative test with a
different workspace.

### 5.24 P2 — PA-24: setup/token provisioning

**Where:** `machina/resident/setup.py:184-199,263-315`,
`machina/resident/token.py:71-97`,
`machina/cli/maintenance.py:319-322`.

**Evidence.** `_ensure_gateway` reads the token with `_read_token_file(token_path)`
and only calls `service._start` if a token was already read; it never calls
`ensure_notch_token`. At the end of `setup_desktop` it calls `_ensure_gateway`
again. A missing token file (or one with too-loose permissions, which
`_read_token_file` refuses without `repair_permissions=True`) makes setup fail
with "could not verify the local resident gateway" instead of provisioning it.
`_install_candidate` also leaves `.retired-*` bundles next to the source build.
**Fix:** call `ensure_notch_token()` in `setup_desktop` before `_ensure_gateway`,
and use the returned token; add a test with a missing token file and bad
permissions. Delete/retire old bundles with a retention rule.

### 5.25 P2 — PA-25: identity/persona duplication

**Where:** `machina/resident/store.py:24-30,353-354`,
`machina/resident/life.py:30,758`,
`machina/resident/self_model.py:55-59`.

**Evidence.** The stored `DEFAULT_PERSONA` is not the prompt persona:
`resident_context_block` uses `life.PERSONA` from `companion.md`, and only
appends `profile["persona"]` when it differs from `DEFAULT_PERSONA`. The
personal cycle uses only `life.PERSONA` and never the profile persona. The
profile `name` and the self-model `identity.name` are separate; changing one
does not change the other. **Fix:** one persona source (file or profile), one
name/identity source (or an explicit sync), and include the operator persona in
the personal-cycle prompt within a bound. Add a test that changes
`profile.persona` and asserts the next personal-cycle prompt contains it.

### 5.26 P2 — PA-26: unbounded retention

**Where:** `machina/db/resident_schema.sql:56-101,169-198,270-280`;
`machina/resident/life.py` (no DELETE); `machina/resident/store.py:606-651`.

**Evidence.** `resident_actions`, `resident_events`, `resident_life_runs`,
`resident_self_updates`, `resident_self_model.provenance` history,
`resident_desktop_actions`, and artifacts have no retention/pruning path. The
notch polls `recent_events`/status, but old rows remain forever. **Fix:** add a
daily maintenance job with configurable retention (e.g. 90 days for
events/runs, 30 days for desktop actions), preserve aggregate counters, and
expose a `resident.maintenance` status. Test the deletion predicates.

### 5.27 P2 — PA-27: crash window between file and DB (known)

**Where:** `machina/resident/life.py:1013-1020`,
`machina/resident/life.py:461-477`, `docs/RESIDENT.md:223-226`.

**Evidence.** `_write_artifact` writes the file before the run update/commit.
A crash after the write and before the commit leaves a file that no run lists;
the next admission keeps the reservation because `_runs_without_artifacts` sees
the file. This is documented, but there is no listing/cleanup/repair command.
**Fix:** add a `resident.life.repair` RPC/tool that lists unclaimed
`resident-life` files (with size/hash/age) and offers quarantine/delete; or use
a write-ahead intent row (`artifact_pending`) that a startup sweep can
reconcile.

### 5.28 P2 — PA-28: goal lifecycle and dead fields

**Where:** `machina/resident/store.py:1042-1062,1095,1196-1197`;
`machina/resident/daemon.py:373`; `machina/db/resident_schema.sql:70-84,103-115`.

**Evidence.** A successful commitment is never marked `done`; the goal remains
`active` after its one attempt. `heartbeat_dispatched_at` is set on claim and
never cleared on success; because `heartbeat_admission_deadline` is NULL, the
claim query no longer selects it. This is an undocumented one-shot marker.
`budget` (goals) and `plan` (batches) are stored but unused. **Fix:** transition
the goal to `done` on a complete result, or explicitly document the one-shot
semantics and add a `last_result` field. Remove or enforce `budget`/`plan`.

### 5.29 P2 — PA-29: memory approval can silently stop personal episodic recall

**Where:** `machina/resident/life.py:1099-1110`,
`machina/memory/store.py:146-166`,
`machina/memory/approval.py:162-175`.

**Evidence.** `_remember` calls `memory_store.add` without `bypass_approval`;
when `memory_approval_enabled` is on, the write returns `PendingMemory` and the
personal episode is not in the `memories` table until a CLI approval. The
cycle still reports success, and the notch has no pending-memory surface.
**Fix:** either bypass the gate for system-generated `maki-life` episodes
(they are already bounded/redacted), or surface pending personal memories in
the notch and fail the memory step explicitly. Test with the gate enabled.

### 5.30 P2 — PA-30: duplicate reads and N+1

**Where:** `machina/resident/life.py:1242-1244`,
`machina/resident/life.py:229-247`,
`machina/resident/store.py:355-360,404-417`,
`machina/resident/store.py:788-811`,
`machina/gateway/features/resident.py:110-111`.

**Evidence.** `life.cycle` loads the self-model twice (`self_model.load` and
`recent_interests`, which calls `load` again). `resident_context_block` loads
it again for chat. `family_pending_approvals` does one query per worker and
`worker_history` does another family query; `resident.status` calls both plus
`life.status` and `initiative.status`. **Fix:** pass the loaded model into
`recent_interests`; batch approvals/worker history in one query with a lateral
aggregate; add a status snapshot cache with an explicit timestamp.

### 5.31 P2 — PA-31: partial full elevation

**Where:** `machina/gateway/features/resident.py:460-464`,
`machina/resident/runtime.py:354-382`.

**Evidence.** `resident.profile.set` persists `execution_mode=full` before
`grant_full_authority` writes the grant. If the grant write fails (DB error,
validation, duplicate race), the profile/session is `full` with no full grant;
every full tool call then falls to "full mode requires explicit session
activation" and prompts/denies. The reverse (grant exists, mode ask) is inert
but confusing. **Fix:** create the grant first in the same transaction as the
mode update, then update the session; roll back both on failure. Test a grant
insert failure.

### 5.32 P2 — PA-32: approval wake event loses turn/session for connector grants

**Where:** `machina/gateway/features/resident.py:671-695`,
`machina/resident/store.py:928-983`,
`machina/gateway/features/resident.py:698-725`.

**Evidence.** `resolve_connector_with_grant` returns `{**resolved, "session_id":
session_id}` where `resolved` is only `{"request_id","status"}` from
`resolve_decision`; it has no `turn_id`. `_wake_awaiting_turn` then emits an
`approval.resolved` event with an empty turn id (and the forked UI may not
correlate it). **Fix:** return the original approval's `turn_id` (and redacted
target) in the decision payload; use that in the event.

## 6. Verified working

Code-read plus the existing test names below (not executed here):

1. **Bootstrap/profile and core memory.** `ensure_profile` creates a stable
   row; `ensure_session` serializes creation on the profile row; core memory is
   injected into the resident prompt and shared chats only when
   `shared_memory` is set, with contact email hidden
   (`resident/store.py:111-125,317-449`). Covered by `test_resident_life.py`
   memory tests.
2. **One personal run at a time.** `_admit` checks `resident_life`, profile,
   grant, retires expired runs, and relies on the partial unique index
   (`machina/resident/life.py:429-460`; `resident_schema.sql:191-192`). This is a real
   cross-process fence for personal cycles.
3. **Bounded personal prompt and artifact.** 8,192-byte input bound, 2,048
   output, strict JSON, no tools, fixed artifact filename, 4,096-byte artifact,
   broker-guarded write inside the resident-life root
   (`life.py:24-30,574-669,703-829,892-930`). Read-only probe measured the
   empty prompt at 4,973 bytes / 7,447 reserved tokens.
4. **Self-model is bounded and evidence-gated.** Identity/traits are
   operator-only; outcomes require artifact + revision; interests/opinions/
   intentions/questions/patterns are clamped and trimmed; rest/failure are
   distinct outcomes (`self_model.py:678-919`). Covered by
   `test_resident_self.py`.
5. **Reflection kernel.** Only completed/rested runs, bounded lookback, one
   summary, optional proposed RSI rule; idempotent via `require_due`
   (`reflection.py:29-176`). `test_resident_self.py:579-625`.
6. **Presence gap math.** `mark_started`/`tick`/`finish_tick`/`suspended`
   correctly account for a clean stop/start and avoid double-counting an
   incomplete resume (`presence.py:209-472`; `test_resident_presence.py`).
7. **Initiative policy.** Deterministic score, quiet hours, cooldown,
   interruption backoff, dismiss memory, idempotent reference enqueue (single
   writer) (`initiative.py:204-474`). `test_resident_initiative.py`.
8. **Broker exact-action contract.** Canonical digest includes mode/backend/
   tool/capabilities/argv/shell/cwd/targets/content/base revision/network/
   timeout/workspace; allow-once and approval rows are atomically claimed;
   denial is sticky within a turn; headless pauses are typed
   (`policy.py:947-999`; `broker.py:173-434`; `store.py:558-833`). 
9. **Full worker inheritance is explicit and test-pinned.** A full coordinator
   copies a grant and execution mode to a new worker; a full label without a
   live grant does not mint full; explicit grant revocation makes the source
   check fail (`orchestrator.py:426-465,629-660`; `broker.py:72-90`;
   `test_resident_delegation_authority.py:460-571,669-694`).
10. **Desktop bridge.** Exact bundle/label/sequence validation, redacted review,
    one native claim, 40 s expiry, worker-turn/approval fencing, observation
    redaction (`resident/desktop.py:40-352`; `test_resident_desktop.py`).
11. **Resident kill fences claims/approvals.** `fence_resident_workers` expires
    descendant claims, retires pending/approved approvals, and resident tool
    admission rejects a paused/changed profile (`store.py:171-201`;
    `test_resident_worker_stop.py`, `test_resident_acceptance.py:1297-1420`).
12. **Notch token file.** 0600, owner/link/mode checks, atomic write, constant-
    time compare (`resident/token.py:26-107`).
13. **Project handoff fencing.** Grant checks, turn ownership, guidance
    deletion/revalidation, check limit, checkpoint family checks
    (`project_handoffs.py:30-250`; `project_guidance.py:28-243`).
14. **Memory write path.** Redaction before storage, identity gate, optional
    approval gate, graph ingest best-effort (`memory/store.py:99-294`). The
    resident layer treats memory failure as additive and does not lose the
    artifact (`life.py:1072-1110`).

## 7. Broken / risky / untested

### Broken by inspection
- PA-01, PA-02, PA-03, PA-04 (conditional), PA-05, PA-06, PA-07, PA-08,
  PA-09.
- `resident.kill` docs vs descendant grant behavior (PA-08).
- `resident.start` interval persistence (PA-21).
- `resident.setup` RPC absence (PA-24).
- `core_memory` row-cap docs vs implementation (PA-18).

### Untested / needs a live or DB-backed run
1. **PA-01 downgrade test**: create a full worker, switch profile to
   `auto-safe`/`ask`, assert the worker's next guard is denied or downgraded and
   its running tool is cancelled.
2. **PA-02 MCP send**: a connector tool classified `needs_approval` (not
   trusted-read) under a live full grant; assert a pending card, not execution.
3. **PA-04 dangling profile**: delete the session while leaving
   `resident_profile.session_id`, call `resident.status`, assert a bounded
   error/recovery (no loop).
4. **PA-05 never-answered approval**: leave a commitment approval pending and
   assert a second goal/handoff/presence tick still runs within the interval.
5. **PA-06 goal budget**: create a goal with a 1-call budget and a worker that
   keeps calling tools; assert it stops at the budget.
6. **PA-07 storage saturation**: fill 1 MiB with 4 KiB artifacts; assert the
   documented cleanup/retention path (currently none) restores admission.
7. **PA-08 kill cascade**: create a full worker, call `resident.kill`, assert
   `permission_grants.revoked` and `sessions.execution_mode != full`.
8. **PA-09 multi-gateway presence**: run TUI gateway + HTTP service; assert one
   owner, no false suspension/flap, and no false missed cycles during a
   foreground turn.
9. **MCP/desktop/approval resume** across two gateways: resolve on one, ensure
   the other's worker wakes or its durable poll sees the decision.
10. **PA-15 concurrent initiative enqueue** and crash between delivery and
    `delivered_at` mark.
11. **PA-29 memory approval** enabled: personal episode should either be
    bypassed for system events or visible as pending in the notch.

### Live-state assumptions (not verified here)
- The audit did not connect to the live DB. `docs/HANDOFF.md:58-60` records the
  last known live state as autonomy `full`, execution `full`, presence
  `resting`, next cycle `2026-11-29T15:13:40Z`. That snapshot was not
  re-checked; it may have changed.
- PA-01/PA-08 matter most when the live DB contains full grants or archived
  resident workers created while full. The docs say worker inheritance was
  implemented and a 24 h autonomy run started, so such rows are plausible. The
  code permits them regardless.
- PA-07 requires ~256 completed 4 KiB artifacts at the default 1 MiB cap; the
  live HANDOFF lists only two personal projects, so saturation is not immediate.
- PA-09 multi-daemon flapping requires two processes that each call
  `restore()` (e.g. TUI gateway + `machina serve`). The live setup may run only
  one.
- The live `resident_profile` may have `execution_mode=full`, so PA-03's
  fresh-profile divergence is latent rather than current.
- PA-04 requires a dangling session ID; the normal FK should prevent it, but an
  upgraded DB without the FK migration is untested.
- PA-02 requires a full grant and a `needs_approval` connector tool (not a
  trusted-read allowlist); no such live call was made.

## 8. Dead code, duplicates, and stale compatibility

| Item | Evidence | Disposition |
|---|---|---|
| `resident_pending_approvals` | `tools/resident.py:283-296`; not in `runtime.COORDINATOR_TOOLS`/`PROJECT_TOOLS` (`runtime.py:31-39`) | Dead for the resident model; either add to the surface (scoped to family) or delete |
| Batch tools | `tools/resident.py:361-444`; no daemon executor; `resident/batches.py` has no loop | Half-implemented queue; wire a worker loop or delete |
| `active_goals` | `resident/store.py:1112-1113` | Unused outside a test |
| `resident.setup` RPC | `docs/REMOTE_MOBILE.md:113`; not in `gateway/features/__init__.py:405-427` | Docs/API mismatch |
| `_apply_mode` | `runtime.py:316-320` | Registry-only; makes a second, non-authoritative mode source |
| `heartbeat_requested` | `resident_schema.sql:77`; `store.py:1051,1132` | Redundant with `status='active'` + `heartbeat_dispatched_at` |
| `resident_goals.budget` | `store.py:1043,1056` | Stored, never selected/enforced |
| `resident_batches.plan` | `resident_schema.sql:106` | Never written |
| `resident_life_runs.drive/candidate_key` | `life.py:1028-1029`; `self_model` never reads them for selection | Audit-only |
| `resident_presence.epoch/boot_id` | `presence.py:209-259`; no owner check | Display-only; no fencing |
| `COORDINATOR_POLICY` in handoff turns | `store.py:338`; `agent_factory.py:199-204` | Prompt/table mismatch |
| `reflect`/`share` personal candidates | `life.py:597-607`; tests `test_resident_self.py:542-576` | Intentionally executable as `start`; do not treat as kernel reflection |
| `resident_route` model override | `orchestrator.py:544-556` | Forces a model over a specialist pin; document or change |
| Profile `DEFAULT_PERSONA` vs `companion.md` | `store.py:24-30`; `life.py:30` | Two persona sources |
| `resident.setup._retire_source_build` | `setup.py:113-130` | Renames old bundles but never deletes |

## 9. Performance / hang inventory

- **Infinite loop:** `ensure_session` dangling session (PA-04).
- **Unbounded wait:** commitment approval (PA-05); approval TTL default 0
  (`config.py:502`); a worker question path has its own wait but is not part of
  this cycle.
- **Permanent budget stop:** storage cap (PA-07).
- **Busy retries:** pre-admission prompt failure (PA-11); goal with missing
  resume worker raises and is retried only on operator action.
- **1 s / 0.5 s DB polls:** `daemon.py:364` and `server.py:217-230`.
- **Row lock held across a thread filesystem scan:** `life.py:461-477`.
- **Row lock held across a file write + broker guard:** `life.py:936-1013`.
- **Synchronous policy work on the event loop:** `_file_base_revision` reads up
  to 8 MiB (`policy.py:910-944`); `_recursive_copy_reach` scans up to 4,096
  entries (`policy.py:593-682`); both run inside `decide`/`build_request`.
- **Status poll N+1:** `family_pending_approvals` one query per worker
  (`store.py:788-811`); `resident.status` calls `life.status`, `worker_history`,
  `handoffs`, `desktop.pending`, and `initiative.deliver_ready`
  (`gateway/features/resident.py:93-111`).
- **40 s desktop wait:** `_run_desktop_action` polls every 150 ms up to 41 s
  (`tools/resident.py:495-505`).
- **Artifact retention:** no cleanup; see PA-07/PA-26.

## 10. Checks performed

- `find`/`wc -l` inventory of `machina/resident`, `machina/permissions`,
  `machina/memory`.
- `rg`/`nl` line-by-line reads of all files in those trees, plus
  `core/orchestrator.py`, `core/agent_factory.py`, `core/tool_batch.py`,
  `core/session_mode.py`, `core/turns.py`, `core/turn_lifecycle.py`,
  `gateway/features/resident.py`, `gateway/features/mode.py`,
  `gateway/server.py`, `api/app.py`, `db/resident_schema.sql`,
  `db/schema.sql`, `notch/Sources/MachinaNotch/NotchModel.swift`, and the
  resident tests named above.
- Read-only Python import probe:
  `life._messages([], {}, can_start=True)` → system 4,973 bytes, user 23 bytes,
  `_input_bound` 5,399, reserved tokens 7,447; `PERSONA` 2,985 bytes.
- `git status` to confirm no repository edits; only this report and the
  pre-existing UI worktree changes are present.
- No gateway start, no DB connection, no network calls, no test execution, no
  commit.
