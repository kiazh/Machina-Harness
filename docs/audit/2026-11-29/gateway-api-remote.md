# Gateway, HTTP API, remote/mobile audit — 2026-11-29

Read-only audit of Machina's gateway, HTTP API, device pairing, remote/mobile
surface, approvals, and turn-event transport. Repo state: `898eb43f` ("Add the
deep-audit plan and motion specification"). No code changes, no live gateway
start, no real device pairing, no live-DB writes.

**Scope read line by line:** `machina/gateway/server.py`,
`machina/gateway/operations.py`, the gateway feature modules used by the HTTP
surface, `machina/api/app.py`, `auth.py`, `device_tokens.py`, `oidc.py`,
`rate_limit.py`, `routes/{devices,mobile,streaming,approvals,rpc,sessions,
a2a,health,openapi}.py`, `machina/core/turn_events.py`,
`turn_lifecycle.py`, `turn_engine.py`, `approval_resume.py`,
`permissions/{store,broker,policy}.py`, `core/turns.py`,
`db/schema.sql`, `docs/REMOTE_MOBILE.md`, and
`packages/contracts/src/mobile.ts`.

**Method.** Static line-by-line reading, two read-only runtime probes (Python
async-generator `aclose` semantics and `hmac.compare_digest` non-ASCII
behavior), and `ruff check` over the in-scope Python files (all checks passed).
The targeted mobile tests were **not executed** because
`MACHINA_TEST_DATABASE_URL`/`MACHINA_HISTORY_SQL_TEST` are not set; their
coverage is cited as existing evidence, not as a test run.

---

## 1. Verdict

No P0 was proven. The normal single-operator happy path has a coherent shape:
an operator mints a one-use pairing code, the device receives a hashed,
prefix-indexed bearer token, and ordinary HTTP SSE turns are claimed through
the same durable turn coordinator as the gateway.

The P1s are concentrated in four places:

1. **Scope boundaries are not enforced against the session being driven.**
   A device with only `chat` can prompt Maki (bypassing `resident:write`), and a
   `chat` device can drive an existing full-mode session where policy grants
   no-approval host authority.
2. **Reconnect is not correct.** The `after` parameter is static in the URL
   and suppresses `Last-Event-ID`, so a browser's standard SSE reconnect
   replays already-seen events. The history endpoint takes its transcript
   snapshot and its cursor in two separate reads, so events appended between
   them are skipped forever.
3. **Terminal events are not guaranteed.** Error, timeout, ownership-loss,
   cancellation, cleanup-pending, and process restart paths emit no persisted
   `done`; appends are best-effort and return `0`; the stdio writer drops
   frames under backpressure. A reconnecting phone can wait on an event stream
   that will never terminate.
4. **State can be stranded.** The SSE stream-count and turn-claim are acquired
   before the response generator exists and are released only in that
   generator's `finally`. An asynchronous generator that is never started does
   not run its `finally` (verified), so an immediate disconnect can leak the
   stream slot or hold the session claim for the claim TTL (360 s). A deferred
   engine close waits without a deadline, so a cancellation-resistant step can
   hold the claim and renewal forever.

The per-token event write (`turn_events.append` per `delta`) is also a
first-order performance problem: every text chunk takes a pool connection,
a transaction, and a session-row lock. The default pool is 10. Under pressure
the append catches the exception and returns `0`, so the phone silently loses
the event instead of seeing a gap.

---

## 2. Severity summary

| ID | Severity | Area | One line |
|----|----------|------|----------|
| F1 | **P1** | mobile scope | `chat` can prompt Maki through the generic session turn route, bypassing `resident:write`. |
| F2 | **P1** | mobile scope | `chat` inherits a full-mode session's no-approval host authority. |
| F3 | **P1** | replay cursor | History and cursor are read separately; events between them are skipped. |
| F4 | **P1** | replay cursor | `Last-Event-ID` is ignored when `after` is non-zero, so standard SSE reconnect replays duplicates. |
| F5 | **P1** | terminal event | Error/timeout/cancel/cleanup/restart paths persist no `done`; replay has no terminal. |
| F6 | **P1** | event persistence | `turn_events.append` swallows failures and callers ignore `0`; replay silently loses events. |
| F7 | **P1** | stream accounting | `_claim_stream` is released only in the SSE generator's `finally`; an unstarted generator leaks the slot. |
| F8 | **P1** | turn claim | The turn claim is acquired before the SSE generator; an uniterated response holds it for the TTL. |
| F9 | **P1** | stdio transport | The writer queue drops any frame under backpressure, including `message.complete`/approval frames. |
| F10 | **P1** | cleanup hang | Deferred engine close waits on retirements without a deadline while renewal keeps the claim alive. |
| F11 | **P1** | performance | One DB transaction per text delta makes detached turns DB-bound and drops events at pool saturation. |
| F12 | P2 | approval resume | Resume executes one tool in isolation and emits `done`; the assistant turn never continues. |
| F13 | P2 | multi-principal | Device pairing ignores the operator principal; sessions have no owner, so OIDC deployments are not tenant-isolated. |
| F14 | P2 | device lifecycle | Device tokens have no expiry or rotation; only manual revocation. |
| F15 | P2 | device auth | DB errors during device auth/setup/listing become 500, not the documented 503. |
| F16 | P2 | pairing input | Non-ASCII alphanumeric pairing codes raise `TypeError` in `compare_digest` (verified). |
| F17 | P2 | local auth | A notch token is accepted from any TCP peer; the "loopback-only" boundary is documentation, not code. |
| F18 | P2 | local capabilities | `host.setup`/`start`/`addKey`/`openUrl` are reachable over HTTP `/rpc`; only `host.credentials` is gated. |
| F19 | P2 | rate limiting | Device requests also drain the shared peer bucket; SSE polling is not counted at all. |
| F20 | P2 | retries | Mobile turn/prompt routes have no idempotency key; a lost 202 can duplicate a prompt. |
| F21 | P2 | mobile workflow | No mobile cancel, session creation, or question-answer surface. |
| F22 | P2 | approvals | Only pending approvals are listable; an approved-but-unclaimed action cannot be rediscovered after app restart. |
| F23 | P2 | approvals | Decision and `grant=session` save are separate writes; a save failure leaves an approved action without its grant. |
| F24 | P2 | event order | `approval.resolved` can be appended after the turn's `done`; logical order is not preserved. |
| F25 | P2 | event schema | HTTP v1 drops `truncated`; v2 also drops context-token fields and hardcodes `cancelled: false`. |
| F26 | P2 | SSE health | Foreground SSE has no heartbeat or `X-Accel-Buffering`; mobile poll is 1 s per stream with no global cap. |
| F27 | P2 | DB load | Approval list is N+1 over 20 sessions; approval waits and A2A block poll the DB. |
| F28 | P2 | lifecycle edges | Session deletion mid-stream, stale claims after restart, and `device_active` DB blips are not handled cleanly. |
| F29 | P2 | mobile approvals | Body `requestId` is ignored; `proposal` can be null; concurrent resumes can start a doomed turn. |
| F30 | P2 | token caching | Pairing/token/history/approval responses lack `Cache-Control: no-store`. |
| F31 | P2 | contracts | `mobile.ts` is neither exported by `@machina/contracts` nor tested; resume response type is missing. |
| F32 | P2 | dead code | Unused `NOTCH_HEADER`, `require_auth`, `_PairingCode.operator`, legacy factory body, duplicate constants. |
| F33 | P2 | gateway cleanup | Early setup failures bypass claim cleanup; `_turn_finished` is cleared wholesale; cancel returns before inner settles. |
| F34 | P2 | operations | `_approve` can cancel an unrelated approval by id; unexpected `BaseException` leaves a "running" snapshot. |
| F35 | P2 | OIDC/deployment | OIDC issuer URL is not validated as a safe endpoint; non-loopback bind is one flag away; Swagger cannot fetch its protected schema. |
| F36 | P2 | auth overhead | Device requests do a secret-backend lookup, notch checks do synchronous file I/O, and last-used UPDATE runs every request. |
| F37 | P2 | mobile status | Session/history payloads omit turn-running state; foreground and Maki gateway turns are not replayable. |
| F38 | P2 | retention | `turn_events` prunes per session only, with no global cleanup and no gap signal when a cursor falls behind. |
| F39 | P2 | lifecycle cleanup | Approval handler is cleared before a deferred close; a resistant renewal task is left running without marking release failed. |

---

## 3. End-to-end walkthrough

### A. Operator HTTP turn

1. **Authenticate** — `authenticate` resolves the API key/OIDC/device token.
   Operator keys get `ALL_SCOPES` (`auth.py:100-116`). Working.
2. **Select session** — `GET /api/v1/sessions` or the mobile equivalent.
   Working.
3. **Prompt** — `POST /api/v1/sessions/{id}/prompt` calls `_stream_session`.
   The session is loaded fresh, then the claim is acquired
   (`streaming.py:62-75`). A conflicting turn gets 409. Working, subject to
   F8 (claim leak if the response is never iterated).
4. **Events** — `turn.started`, text/tool/approval frames, then `done` and
   `[DONE]`. Working on the normal path. F5 breaks every non-normal terminal;
   F25 drops fields.
5. **Approval** — the headless broker creates a durable row and the stream
   emits `needs_approval`. Resolve via `POST /api/v1/approvals/{id}/resolve`
   requires the exact `sessionId` (`approvals.py:52-61`). Working.
6. **Resume** — `POST /api/v1/approvals/{id}/resume` revalidates the exact
   digest, action, and tool, then streams one continuation. It executes the
   approved tool and emits a synthetic `done`; the original assistant turn is
   not resumed (F12). The durable claim is atomic at execution time
   (`broker.py:238-241`). Working for the documented "one exact action", but a
   semantic break if "resume" is expected to continue the answer.
7. **Cancel** — gateway `prompt.cancel` emits `message.stopping` then one
   `message.complete` (tests cover this). HTTP `/rpc` blocks `prompt.cancel`
   (`rpc.py:79`), and mobile has no cancel route (F21). A detached turn can
   only be stopped by process shutdown.

### B. Mobile pairing and turn

1. **Pair** — operator `POST /api/v1/devices/pairing-codes`, device
   `POST /api/v1/devices/pair`. Code is one-use, 5-minute TTL, 16-code cap;
   token is `mdc_<16 hex>_<urlsafe 32 bytes>`, stored as SHA-256 with a unique
   prefix (`device_tokens.py:120-165`). Working. F16 is a public-endpoint
   input bug; F30 is missing no-store.
2. **Scoped token** — device scopes are intersected with `MOBILE_SCOPES`
   (`device_tokens.py:189`), and device tokens are rejected by `/rpc` and
   operator REST (`auth.py:132-207`). Working. F1/F2 show the scopes do not
   constrain the session authority once a turn is accepted.
3. **Sessions/history** — `chat` lists all sessions plus Maki and reads a
   transcript snapshot with a cursor. Working, but F3 makes the cursor
   snapshot inconsistent with the transcript under a live turn, and F13
   means there is no per-principal ownership.
4. **Detached turn** — `_start_detached` starts `_stream_session(persist=True)`
   in a tracked task and returns `202 {turnId, cursor}` after `turn.started`.
   Working. F8/F11 affect the claim and write cost.
5. **Events** — `GET /events?after=...` replays `seq > after` in ascending
   order, then polls once per second and heartbeats every 15 s. Working on
   the first connection. F4 duplicates on reconnect, F5 has no terminal on
   failure, F6 silently loses appends, F7 leaks stream slots, F38 has no gap
   signal.
6. **Approvals** — list pending for a session or the recent set; resolve with
   exact session binding; resume with exact turn/digest/tool. Working for the
   happy path. F22/F23/F24/F29 are the edge breaks.

### C. Reconnect / restart truth table

| Situation | Current behaviour | Result |
|-----------|-------------------|--------|
| Same URL, browser reconnect after events | `after` is non-zero, header ignored (`mobile.py:336`) | Duplicate replay |
| Client sends only `Last-Event-ID` | honoured when `after=0` | Working |
| Reconnect during a live turn | replay + live poll | Working |
| Error/timeout/ownership loss | `error`/`turn.ownership_lost` persisted, no `done` | No terminal |
| Cleanup pending / release failed | `turn.cleanup_pending`, no `done` | No terminal |
| Server restart mid-turn | no in-process task; claim TTL remains | 409 for up to 360 s, no terminal |
| Event append fails | `append` returns `0`, caller ignores | Silent gap |
| History read during a turn | chunks first, cursor second | Events in between skipped |

---

## 4. P1 findings

### F1 — `chat` scope can prompt Maki through the generic turn route

**Severity:** P1 (authorization boundary)

**Where:** `machina/api/routes/mobile.py:246-269` (session list returns
`residentSessionId` to a `chat` device), `machina/api/routes/mobile.py:299-318`
(generic turn accepts any session; only checks `harness_platform`; the auth
parameter is `_auth` and never inspected), `machina/api/routes/mobile.py:548-560`
(the dedicated Maki prompt correctly requires `resident:write`).

**Evidence:** A device holding only `chat` can call
`POST /api/v1/mobile/sessions/<resident-id>/turns`. `mobile_turn` parses the
UUID, loads the session, rejects only bridged Harness children, and starts the
normal turn lifecycle. There is no comparison against the resident profile and
no scope check. The dedicated route's `resident:write` gate is therefore
optional. The docs table says `chat` starts a turn "on any visible session",
which conflicts with the separate `resident:write` row.

**Fix:** In `mobile_turn`, resolve the resident session (the same
`resident_runtime.ensure_session`/profile lookup used by `mobile_sessions`) and
require `resident:write` when `sid` is Maki's session; otherwise 403 and point
at the dedicated route. Pass `AuthContext` rather than `_auth`. Add a
chat-only-device test that asserts 403 for the resident id and 200 for a normal
session.

### F2 — A `chat` device inherits a full-mode session's no-approval authority

**Severity:** P1 (authorization boundary)

**Where:** `machina/core/models.py:41` (`Session.execution_mode`),
`machina/core/session_mode.py:39-60` (`grant_full_default` persists a live
full-mode grant), `machina/permissions/policy.py:1043-1058` (a full-mode
session grant allows everything, "including sensitive capabilities", without
approval), `machina/api/routes/mobile.py:315-318` (device turn starts with no
mode cap).

**Evidence:** Policy explicitly returns `allowed` for `req.mode == "full"` when
the live session grant exists. `mobile_turn` and `mobile_resident_prompt` do not
inspect `session.execution_mode` or the device principal when constructing the
turn. A phone paired with only `chat` can select an existing full-mode session
from `GET /mobile/sessions` and run shell/credential/destructive tools without
a card. The device's inability to call `host.*` or `resident.grant*` does not
constrain the agent it drives.

**Fix:** At device turn admission, either reject sessions whose effective mode
is `full` (403 with a clear reason) or force a device-safe mode cap (for
example `ask`/`workspace`) that cannot be raised by the session's existing
grant. If full authority is intentional for phones, add an explicit `full`
device scope and document it in the scope table and threat model; do not inherit
it from `chat`.

### F3 — History snapshot and cursor are not atomic; live events are skipped

**Severity:** P1 (event correctness)

**Where:** `machina/api/routes/mobile.py:281-295`.

**Evidence:** `mobile_history` first awaits `context_manager.get_chunks(...)`
and later awaits `latest_seq(sid)` in the response dictionary. A turn can
append an event between those two awaits. Example:

1. History read returns chunks through assistant message N.
2. A live delta/approval event is appended with `seq=42`.
3. `latest_seq` returns 42.
4. The response tells the phone `cursor=42`, so `GET /events?after=42` will
   never return event 42.

The same race applies to `approval.resolved` events and tool events. The
endpoint docstring promises a "transcript snapshot plus the event cursor that
follows it", but the two are not from the same snapshot.

**Fix:** Read the cursor and the chunks from one repeatable-read snapshot (a
single transaction on one connection, or a durable watermark column updated in
the same transaction as the transcript write), then return events strictly
after that snapshot boundary. If a transactional read is not possible, read the
cursor first and accept benign replay overlap, documenting that clients dedupe
by `seq`; never read the cursor after the history.

### F4 — `Last-Event-ID` is ignored when `after` is non-zero, duplicating replayed events

**Severity:** P1 (event correctness)

**Where:** `machina/api/routes/mobile.py:336-340`; docs claim at
`docs/REMOTE_MOBILE.md:144-147`.

**Evidence:** The handler only consults `Last-Event-ID` when `after == 0`.
A browser opens `/events?after=42` (the documented pattern), receives events
43..100, and the connection drops. `EventSource` reconnects to the same URL and
sends `Last-Event-ID: 100`; because `after` is still 42, the server ignores the
header and replays 43..100 again. Duplicate text/tool/approval frames follow;
a client that renders every event duplicates the answer and may re-open
approval cards.

**Fix:** Resolve the cursor once as the maximum of the query cursor and a valid
`Last-Event-ID`: `after = max(after, parsed_last_event_id)`; use the header value
even when `after` is non-zero. Treat a malformed header as 400 or ignore it
explicitly, not silently as `after=0`. Add a test with `after=2` and
`Last-Event-ID: 4` asserting events 5.. only.

### F5 — No persisted terminal event on error, timeout, cancellation, cleanup, or restart

**Severity:** P1 (event correctness)

**Where:** `machina/api/routes/streaming.py:405-427` (error/timeout/
ownership/cancel paths), `:484-516` (cleanup pending, release failed, normal
`done` only), `machina/core/turn_events.py:104-108` (append failure returns
`0`).

**Evidence:** `terminal_data` is initialized to `None` and is set only inside
the `turn_event.kind == "done"` branch. A timeout emits `error`; a stalled
ownership emits `turn.ownership_lost`; an exception emits `error`; a deferred
close emits `turn.cleanup_pending`; a release failure emits
`turn.cleanup_pending`; a cancellation emits nothing. None of these paths sets
`terminal_data` or persists a terminal row. `[DONE]` is only a live SSE
sentinel and is not appended to `turn_events`. The existing
`tests/test_turn_transports.py:382-422` ownership-loss test asserts the stream
ends with `[DONE]` and never asserts a `done` frame, so the gap is not caught.

**Impact:** A detached mobile turn that fails or is interrupted leaves a phone
watching `/mobile/events` forever: the last row is `error` or
`turn.ownership_lost`, there is no `done`, and the stream stays open with
heartbeats. A reconnect after process restart has the same problem because the
in-process task is gone.

**Fix:** Define one terminal row for every terminal path (`done` with
`status: completed|failed|cancelled|aborted`, or a `turn.ended` event) and
persist it exactly once before the generator exits, including error, timeout,
ownership loss, cancellation, cleanup-pending, and release-failure paths. Make
`_persist_event` return the sequence or failure; if the terminal cannot be
persisted, keep retrying within the close budget and log/emit a durable
`turn.aborted` on the next startup reconciliation. Add tests for each terminal
path using `persist=True`.

### F6 — Event appends are best-effort and callers never observe failure

**Severity:** P1 (event correctness)

**Where:** `machina/core/turn_events.py:66-70,104-108`;
`machina/api/routes/streaming.py:116-126`.

**Evidence:** `append` catches every `Exception`, logs a warning without
content, and returns `0` for "not stored". `_persist_event` ignores the return
value. The docstring says replay is additive, but for a detached mobile turn
replay is not additive: it is the only event transport (the live generator's
frames are consumed and discarded by `_run_detached`). A pool timeout,
serialization failure, missing session row, or transient DB error therefore
silently deletes text, tool results, approval cards, and the terminal. There is
no gap marker and no cursor advance, so the client cannot distinguish "no more
events" from "events lost".

**Fix:** Make append return a typed result and have the transport check it.
For durable mobile replay, retry transient failures with a small bounded
backoff; if an event still cannot be stored, append a durable
`turn.event_gap` marker (or expose `X-Machina-Event-Gap`/a gap row) and surface
it to the client. At minimum, never silently ignore the terminal append: treat
a failed terminal as a failed turn and persist a separate aborted terminal
when storage recovers.

### F7 — A never-started SSE generator leaks the per-device stream slot

**Severity:** P1 (availability)

**Where:** `machina/api/routes/mobile.py:341-349` (claim before generator),
`:385-386` (release only in generator `finally`), `:388-396` (response
constructed after the claim).

**Evidence:** `_claim_stream(key)` increments `_stream_counts` before
`StreamingResponse` exists. The only release is the `finally` inside
`event_stream`. An unstarted async generator's `aclose()` does **not** run its
body or `finally` — verified with a read-only Python probe:

```text
{'entered': False, 'finally': False}
```

If Starlette cancels the response task before the first `__anext__` (client
disconnect before response start, server error before body iteration), the
count stays incremented for the process lifetime. With the default cap of two,
two such races permanently return 429 for that device. No endpoint resets it.

**Fix:** Move the claim into the generator's `try` (or wrap response iteration
in a release callback/background task) so the count is incremented and released
in the same lifetime. A simple pattern is to claim at the top of
`event_stream` and release in its `finally`; the 429 can still be raised before
constructing the response by checking the count separately, but the increment
must happen only when the generator actually starts. Add a test that closes the
response iterator before the first `anext` and asserts the count returns to
zero.

### F8 — The turn claim is acquired before the SSE response and leaks when the response is never iterated

**Severity:** P1 (availability / correctness)

**Where:** `machina/api/routes/streaming.py:73-75` (acquire claim),
`machina/api/routes/streaming.py:158-205` (lifecycle construction and
`lifecycle.start` are inside the generator, after the claim),
`machina/api/routes/streaming.py:518-528` (response returned);
`machina/api/routes/mobile.py:156-183` (detached runner).

**Evidence:** `_stream_session` calls `TurnLifecycle.acquire_claim` before
returning the `StreamingResponse`. The generator body that owns cleanup starts
only when the response is iterated. If the client disconnects before the first
`anext`, or an exception occurs while constructing `TurnLifecycle`/starting
renewal, no `finally` runs. The claim remains in `sessions.claim_owner` until
the 360 s TTL. The detached path can hit this directly: `_start_detached`
creates the task and then awaits `ready`; a request cancellation in that window
cancels the task, and `_close_iterator` calls `aclose()` on a possibly
unstarted generator. The same unstarted-generator probe applies.

**Fix:** Acquire the claim inside the generator's first iteration (before
yielding any frame), or keep the pre-header claim but wrap all post-claim setup
in `try/except` that releases the token on every failure and add a response
background task that releases if the body is never started. Add a test that
calls `_stream_session`, never iterates `body_iterator`, and asserts the session
is claim-free.

### F9 — The stdio writer drops terminal and approval frames under backpressure

**Severity:** P1 (event correctness)

**Where:** `machina/gateway/__main__.py:60` (`_WRITE_QUEUE_MAX = 4096`),
`:141-153` (`_write` drops any frame when the queue is full), `:122-138`
(`_stop_writer` can abandon the queue if the sentinel cannot be queued).

**Evidence:** Every gateway notification — token deltas, `needs_approval`,
`message.complete`, `turn.cleanup_pending`, `shell.job` — goes through the same
fixed queue. On `Full`, `_write` logs and drops the frame. There is no priority
class, no terminal reservation, and no retry. A UI that stops draining the pipe
for one large answer can therefore lose the terminal completion or the approval
card that the user must answer. The comment says dropping keeps the loop
responsive (true), but it sacrifices exactly the frames that carry protocol
state. The SSE transports have no equivalent drop, so the same event is
delivered differently by transport.

**Fix:** Reserve capacity or a priority lane for terminal/control frames
(`message.complete`, `error`, `needs_approval`, `turn.ownership_lost`,
`turn.cleanup_pending`, `shutdown` acknowledgements), and drop only best-effort
deltas. On drop, record a gap counter and emit a final `event.gap`/status frame
if the connection recovers. Alternatively, make the terminal write block with a
bounded deadline while deltas remain non-blocking. Add a backpressure test that
fills the queue with deltas and asserts the terminal still reaches the client.

### F10 — Deferred close waits forever while renewal keeps the claim alive

**Severity:** P1 (hang / stranded session)

**Where:** `machina/core/turn_engine.py:440-461` (`_defer_close` awaits
`asyncio.wait(pending)` with no timeout), `:645-646` (pending retirements
trigger the defer), `:694-708` (renewal is stopped only inside
`_release_claim`).

**Evidence:** When `_close_source` returns `False` or a transport retirement
task is still running, `close()` schedules `retire()` and returns
`release_failed=True` without stopping renewal. `retire()` waits for every
pending future (source finalizer, transport step, agent consolidation/learning
tasks) and only then calls `close()` again. Those futures can be
cancellation-resistant or genuinely hung. During that wait the renewal loop
continues to extend `claim_expires_at`, so the session never becomes free.
There is no deadline, no escalation, and no terminal event that says "aborted".
The session is effectively locked until the process exits.

**Fix:** Bound the deferred close with a hard retirement deadline. At the
deadline, stop renewal, emit a persisted `turn.aborted`/`cleanup_pending`
terminal, and quarantine the provider/claim with an explicit reconciliation
record rather than renewing indefinitely. Keep the old task strongly
referenced and observed, but do not let it own the session forever.

### F11 — One database transaction per text delta makes detached turns DB-bound

**Severity:** P1 (performance / event loss)

**Where:** `machina/api/routes/streaming.py:116-126` (`_persist_event`),
`:257-264` (every `delta` is persisted), `machina/core/turn_events.py:76-103`
(acquire connection, `FOR UPDATE` session row, `MAX(seq)`, insert, optional
delete), `machina/db/connection.py:345-347` (default pool `max_size=10`).

**Evidence:** The engine emits a `delta` for each safe redaction frontier
(usually a model token/chunk). With `persist=True`, each one awaits a pool
connection, starts a transaction, takes a row lock on `sessions`, computes
`MAX(seq)`, inserts JSONB, and possibly deletes. The docs acknowledge "one
small transaction per event" (`docs/REMOTE_MOBILE.md:262-264`) but call it
acceptable. On a 10-connection pool shared with the agent, tools, auth, and
event polling, a long answer can starve the pool; `append` then hits its
10-second acquire timeout, catches the exception, and returns `0` (F6), so the
answer silently loses chunks. It also serializes the turn behind DB latency
instead of model latency.

**Fix:** Coalesce deltas into bounded batches (for example 50-200 ms or 1-4 KB)
and write one row per batch, or use a single writer task with a bounded queue.
Persist only semantic milestones (`turn.started`, tool start/complete, approval,
terminal) plus periodic text checkpoints; let `done.content` be the canonical
answer. If per-delta replay is required, use `COPY`/`executemany` or a
dedicated append-only writer, and reserve pool capacity for event persistence.
Add a load test that runs a long answer while the pool is near saturation and
asserts no silent gap.

---

## 5. P2 findings

All findings in this section are **P2**. Each entry has the exact location,
evidence, and a concrete fix.

### F12 — Resume executes one tool and ends; it does not resume the assistant turn

**Where:** `machina/core/approval_resume.py:70-99`,
`machina/api/routes/mobile.py:511-516`, `machina/api/routes/approvals.py:177-181`;
docs `docs/REMOTE_MOBILE.md:173-177`.

**Evidence:** `resume_action_stream` builds a synthetic `LLMResponse` with the
single approved tool call, runs `agent._execute_tool_calls_stream` with an empty
message list, then yields a `done` whose content is the tool result preview or
`"continuation ended"`. It never calls `agent.run_stream` again, never adds the
tool result to a model prompt, and never produces the assistant's next answer.
The docs say "continue one approved exact action", so this may be intentional;
if the product promises "resume the turn", the UI will show a tool result as a
completed answer.

**Fix:** After the tool execution, continue the model loop with the tool result
and the original turn context (bounded), or rename the endpoint/contract to
"execute approved action" and make the UI prompt the user for a follow-up
message. Whichever is chosen, document that the original turn is not replayed.

### F13 — Pairing ignores the operator principal; sessions are not tenant-scoped

**Where:** `machina/api/device_tokens.py:137` (`principal` defaults to
`device:<uuid>`), `machina/api/routes/devices.py:152-155` (pair does not pass
`record.operator`), `machina/api/routes/mobile.py:235-240,246-269` (any session
by id), `machina/core/models.py:23-45` (no session owner field).

**Evidence:** `_PairingCode.operator` is stored but never used. A paired device
gets `device:<uuid>`, not the OIDC/API-key operator. Every mobile route
authorizes by scope only, and every session is globally visible. In a
single-operator deployment this matches the documented threat model; in an
OIDC deployment with two humans, either phone can read and prompt any session.
Treat as P1 if multi-principal use is supported.

**Fix:** Pass `principal=record.operator` at pairing, add a session owner (or
owner-principal column) and filter session/history/events/approval queries by
it, or explicitly document that Machina is single-operator and refuse OIDC
multi-principal deployments for the mobile facade.

### F14 — Device tokens never expire and cannot rotate themselves

**Where:** `machina/db/schema.sql:878-887` (no `expires_at`),
`machina/api/device_tokens.py:126-205`; docs
`docs/REMOTE_MOBILE.md:268-269`.

**Evidence:** A paired token is valid until an operator revokes it. There is no
`expires_at`, no last-used max age, no rotation endpoint, and no self-revoke.
A lost phone that is not noticed is a permanent bearer credential.

**Fix:** Add `expires_at` (and optionally a max idle age) to `client_devices`,
check it in `resolve_device_token`, return a typed 401 on expiry, and add a
rotation/self-revoke route. Document the default lifetime and the operator
revocation path.

### F15 — Device-store DB errors become 500 instead of the documented 503

**Where:** `machina/api/device_tokens.py:180-184` (initial `fetchrow` can raise),
`machina/api/auth.py:86-99` (catches only `DeviceTokenRejected`/
`DeviceStoreUnavailable`), `machina/api/routes/devices.py:156-172` and
`:181-184` (catch only `DeviceStoreUnavailable`).

**Evidence:** `resolve_device_token` only raises `DeviceStoreUnavailable` when
`db.connected` is false. A transient asyncpg error, pool timeout, or query
failure propagates as an unhandled exception. `authenticate` turns it into a
generic 500, not the documented 503 "device authentication is unavailable".
`create_device`, `list_devices`, and `revoke_device` have the same gap; their
routes only catch the typed unavailable error.

**Fix:** Wrap every device-store query in `try/except Exception` and raise
`DeviceStoreUnavailable` (or a new typed transient error), preserving
`DeviceTokenRejected` for auth failures. Add route tests that inject a DB
failure and assert 503 rather than 500.

### F16 — A non-ASCII pairing code raises an unhandled `TypeError`

**Where:** `machina/api/routes/devices.py:71-73` (`_normalize` uses
`str.isalnum`, which accepts Unicode), `:94-111`
(`secrets.compare_digest(key, normalized)`).

**Evidence:** The pairing exchange is public. `POST /api/v1/devices/pair` with
`{"code":"éééé"}` normalizes to non-ASCII text; `hmac.compare_digest` raises
`TypeError: comparing strings with non-ASCII characters is not supported`
(verified in the repo's Python). The exception is not caught, so the endpoint
returns 500 and logs a traceback. It is not a code bypass, but it is an
unauthenticated input crash and log-noise vector.

**Fix:** Normalize only the fixed ASCII alphabet (or encode and validate
ASCII), and catch `TypeError` around `compare_digest` and return `None`/404.
Add a test for non-ASCII and mixed-case/hyphenated codes.

### F17 — Notch token is accepted from any TCP peer

**Where:** `machina/api/auth.py:196-207` (no peer check);
`machina/api/routes/rpc.py:90-113` (notch branch enables
`allow_notch_local`); `machina/resident/token.py:100-107`; docs
`docs/RESIDENT.md:129-133` call it loopback-only.

**Evidence:** `require_rpc_auth` returns as soon as `is_notch_token` matches.
`/rpc` then enables the local-only context for any `resident.*` method. There
is no `request.client.host` loopback test and no Unix-socket-only transport.
If the API is bound to `0.0.0.0`, placed behind a reverse proxy, or the token
is read from a backup/env, a remote caller can invoke `resident.kill`,
`resident.grant.create`, memory writes, and approval decisions.

**Fix:** Require the peer to be loopback (or the request to arrive on a Unix
socket) before accepting the notch token, and bind the token check to that
transport. If a proxy must forward it, add an explicit trusted-proxy/peer
configuration and document it. Add a test with a non-loopback client asserting
403.

### F18 — Host setup/add-key/start are reachable through HTTP `/rpc`

**Where:** `machina/gateway/features/host.py:62-172`; the gate exists only at
`:175-181` for `host.credentials`; `machina/gateway/features/_common.py:15-27`
states the local-only contract; `machina/api/app.py:155-160` constructs the
embedded gateway with `local_only=False`.

**Evidence:** `host.setup`, `host.setup.start`, `host.setup.resume`,
`host.addKey`, `host.start`, `host.stop`, `host.restart`, and `host.openUrl`
have no `_require_local_transport` call. A remote operator API key can install
a host runtime, add an SSH public key, start a browser terminal, or open a URL
on the host. `host.credentials` is correctly gated, so the current policy is
inconsistent rather than uniformly remote-allowed.

**Fix:** Gate all state-changing host methods with `_require_local_transport`
(or an explicit `host` scope plus a documented remote-host feature), keep
`host.plan`/`status`/`instructions` read-only, and add a route test asserting a
remote API key receives 401 for setup/add-key/start. If remote host setup is
intended, document it as a privileged operator action and separate it from the
chat API key.

### F19 — The rate limiter lets anonymous peers drain a device's budget and ignores SSE polling

**Where:** `machina/api/rate_limit.py:156-165`.

**Evidence:** For a valid device token, `clients` is
`[device, f"peer:{peer}"]`; `_consume` rejects if **either** bucket is full.
An unauthenticated attacker on the same NAT/proxy can send `MACHINA_HTTP_RATE_LIMIT`
requests per minute, filling the peer bucket and causing 429 for legitimate
devices that share that peer, even though their device bucket is empty. The
comment says this is deliberate to prevent token rotation, but it creates a
cross-device DoS. Separately, an SSE connection is counted once at connect;
the 1 s DB poll (`mobile.py:384`) and 15 s revocation probe are not rate
limited, so one request can generate unbounded DB work.

**Fix:** For a valid device token, use the device bucket as the authority and
give the peer bucket a separate, higher ceiling (or only use it for requests
without a device token). Count SSE connection time/events with a separate
per-device budget and a global stream cap. Add a test where an anonymous peer
exhausts its bucket and a valid device still succeeds, and a long-lived SSE test
that asserts the poll cost is bounded.

### F20 — Mobile turn/prompt routes have no idempotency key

**Where:** `machina/api/routes/mobile.py:299-319` and `:548-560`.

**Evidence:** A phone sends `POST /turns`, the server starts the turn and
returns 202, but the response is lost (network drop, app background). The phone
retries; if the first turn already finished, the session claim is free and a
second identical prompt runs. If the first is still running, the retry gets
409, which is at least visible. The resident path has `clientRequestId`
idempotency (`resident.py:228-270`), but the mobile facade does not.

**Fix:** Accept `Idempotency-Key`/`clientRequestId` on mobile turn and resident
prompt, persist a per-device request receipt (or reuse `resident_runtime`'s
receipt), and return the existing `turnId/cursor` for a duplicate. Add a test
that sends the same key twice and asserts one turn.

### F21 — No mobile cancel, session creation, or question-answer surface

**Where:** `machina/api/routes/mobile.py` route table (`:246-560`);
`machina/api/routes/rpc.py:79` blocks `prompt.cancel` over HTTP;
`docs/REMOTE_MOBILE.md:265-267` documents no cancel.

**Evidence:** A detached mobile turn cannot be stopped except by process
shutdown. There is no `POST /mobile/sessions` to create a new project. A turn
that invokes `ask_user` finds no mobile listener (`questions.py:90-100`), so the
agent gets "No interactive client..." and the phone never sees a question.
`mobile_resident_status` can show `turnRunning`, but there is no generic turn
status/cancel.

**Fix:** Add `POST /mobile/sessions/{id}/turns/{turnId}/cancel` mapping to the
claim/turn cancel path, a `chat`-scoped session-create route (or explicitly
document that phones may only select existing sessions), and either a mobile
question event/answer route or a clear "no interactive questions on mobile"
policy. Add tests for each.

### F22 — Approved-but-unclaimed approvals cannot be rediscovered

**Where:** `machina/api/routes/mobile.py:402-439` (only
`list_pending`), `machina/permissions/store.py:1006-1025` (pending only).

**Evidence:** Resolve returns a `mobileContinuation` URL, but if the app loses
that response (restart, crash, background kill), its approval is `approved`
with `consumed=false` and no longer appears in `GET /mobile/approvals`. The
phone cannot resume it and may re-run the prompt, creating a duplicate approval.
The desktop UI has the same durable row but no mobile list of resumable actions.

**Fix:** Support `GET /mobile/approvals?status=approved&resumable=true` (bounded,
redacted) returning the exact proposal/turn/tool metadata needed to call
resume, or include approved-unconsumed rows in a separate `resumable` array.
Add a test that resolves, restarts the client, lists, and resumes.

### F23 — `grant=session` is not atomic with the decision

**Where:** `machina/api/routes/approvals.py:69-87`;
`machina/gateway/features/mode.py:251-270`.

**Evidence:** `resolve_decision` commits the human verdict, then `save_grant`
runs as a separate write. If `save_grant` fails, the approval is already
`approved` and the route returns 500 (or the grant is absent), so a later
resume may execute the exact action but the reusable session authority the user
chose is missing. A retry cannot re-resolve because the row is no longer
pending.

**Fix:** Add a store method that writes the decision and grant in one
transaction (or an outbox row that is retried), and return a typed degraded
result if the grant cannot be persisted. Add a fault-injection test that fails
`save_grant` and asserts the decision/grant are either both present or both
absent.

### F24 — `approval.resolved` can be appended after the turn's terminal

**Where:** `machina/api/routes/approvals.py:88-106` (append after
`resolve_decision`/`save_grant`), `machina/gateway/server.py:203-230` (turn
polls the durable row and resumes immediately), `machina/gateway/features/mode.py:271-297`
(wakes the future before writing the event).

**Evidence:** The decision is durable before the replay event is appended. The
waiting turn polls the row and can emit tool output and `done` before the
approval route reaches `turn_events.append`. Replay then returns
`... done ... approval.resolved`, so a client that treats `done` as terminal
sees a state-changing event after the terminal. The same ordering can make a
client show an approval as still pending until it processes a later row.

**Fix:** Append the resolution event before waking the future / before the turn
can observe the approved row (or use one outbox transaction for decision +
event), and give it a sequence ordered with the turn events. Test a resolve
racing a turn completion and assert the resolution precedes the terminal.

### F25 — HTTP event serialization drops fields that exist in the engine payload

**Where:** `machina/api/routes/streaming.py:286-304` (v1 tool result omits
`truncated`), `:329-338` (v1 usage does carry context fields),
`machina/protocol/__init__.py:155-178` (v2 tool result omits `truncated`; v2
usage omits `contextTokens`/`contextPercent`/`creditsUsed`; v2 done hardcodes
`cancelled: False`).

**Evidence:** `TurnEngine` produces `truncated`, `contextTokens`,
`contextPercent`, `creditsUsed`, and the transport knows cancellation. The v1
tool-result serializer discards truncation; `canonical_http_event` drops
truncation and the context/credit fields in v2, and sets cancellation to false.
A phone cannot tell that a tool result was cut at 4,000 chars; a v2 client sees
incomplete usage and a wrong cancellation flag. The mobile contract
deliberately says "payload is the exact protocol event", which is no longer
true for these fields.

**Fix:** Forward `truncated` in both v1 and v2 tool results, forward context/
credit fields in v2 usage, and carry the actual `cancelled` flag into the v2
done event. Extend `events.json`/`mobile.ts` and add conformance tests for the
full field set.

### F26 — Foreground SSE has no heartbeat/buffering hint; mobile polls every second per stream

**Where:** `machina/api/routes/streaming.py:518-528` (no
`X-Accel-Buffering`, no heartbeat/`retry`), `machina/api/routes/mobile.py:357-384`
(1 s poll, 15 s heartbeat, per-stream revocation query).

**Evidence:** A foreground `/prompt` stream can sit silent during a long model
or tool call; nginx/Caddy defaults can buffer or close it. The mobile stream
sets `X-Accel-Buffering: no` but still wakes every second for every open
stream; a device is allowed two streams, and there is no global cap. A handful
of phones produces a steady DB query load even when no events exist.
`device_active` adds another query every 15 s per stream.

**Fix:** Send a comment/heartbeat at least every 15 s from both SSE paths while
waiting on the next event, and add `X-Accel-Buffering: no` to the foreground
response. For mobile, use LISTEN/NOTIFY or a shared poller with adaptive
backoff/jitter, and add a global stream cap. Close idle streams after a bounded
idle period or after a terminal event.

### F27 — Approval list is N+1; approval waits and A2A block poll the database

**Where:** `machina/api/routes/mobile.py:431-432` (one `list_pending` per
session), `machina/gateway/server.py:203-230` (0.5 s DB poll per pending
approval), `machina/api/routes/a2a.py:191-196,245-255` (0.25 s `turn_active`
poll per blocking request).

**Evidence:** `mobile_approvals` builds up to 20 session ids and awaits a
separate query for each, plus `family_pending_approvals`; a single request can
issue over 20 queries. Each interactive approval waits with a polling loop, and
each blocking A2A request polls the session table four times per second. These
are all on the shared event loop and pool.

**Fix:** Fetch approvals for all ids in one `session_id = ANY($1)` query, with
a single `ORDER BY created_at DESC LIMIT 50`. Replace poll loops with a DB
notification/event or a shared scheduler that batches wakeups; at minimum use
exponential backoff and a longer interval when idle. Add query-count tests.

### F28 — Mid-stream deletion, stale claims, and DB-blip revocation checks

**Where:** `machina/api/routes/mobile.py:334-335` (session existence checked
once), `:368-384` (poll loop does not re-check the session);
`machina/api/routes/sessions.py:69-86` (delete can remove the session and
cascade events); `machina/core/turns.py:59,705` (claim TTL 360 s / active);
`machina/api/device_tokens.py:220-237` (`device_active` returns False on any
DB error).

**Evidence:** Deleting a session while a phone watches it leaves the phone in a
heartbeat loop with no terminal and no 404. After a process restart, the old
claim can make `POST /mobile/turns` return 409 for up to 360 s even though no
turn exists, and there is no endpoint to inspect or clear it. A transient DB
error in `device_active` is indistinguishable from revocation, so every open
stream closes on a blip.

**Fix:** Re-check session existence/claim state on each poll (or on a slower
cadence) and emit a terminal `turn.aborted`/404 before closing. Add a startup
reconciliation that expires orphan claims and appends an aborted event for
persisted `turn.started` rows without a terminal. Make `device_active` return a
tri-state (`active`/`revoked`/`unknown`) and keep the stream open with backoff
on `unknown`, failing closed only on confirmed revocation.

### F29 — Mobile resolve ignores body `requestId`; null proposal and concurrent resume races

**Where:** `machina/api/routes/mobile.py:64-70` (body `requestId`),
`:442-455` (path id is authoritative), `:473-515` (proposal access and start),
`machina/permissions/store.py:852-857` (proposal can parse to `None`).

**Evidence:** The request model requires `requestId`, but the route uses only
`request_id` from the path. A client that sends a body id for a different
approval gets a success for the path approval. `mobile_resume_approval` does
`record["proposal"].get("tool")` after `proposal_complete`; a malformed/legacy
JSONB proposal that parses to a non-dict or `None` raises `AttributeError`
(500). Two concurrent resume requests can both pass the approved/unconsumed
check; one claims execution, the other starts a turn that emits `turn.started`
then fails "approval already consumed" with no terminal.

**Fix:** Validate `req.requestId == request_id` (or remove the body field).
Guarded `isinstance(proposal, dict)` and a typed 409 for incomplete/legacy
proposals. Atomically claim the approval before starting the detached turn (or
re-read/claim after `resumed_request`), and fail 409 before emitting
`turn.started` if another worker won.

### F30 — Pairing/token/history/approval responses lack `Cache-Control: no-store`

**Where:** `machina/api/routes/devices.py:136-142,158-163` (pairing code and
device token), `machina/api/routes/mobile.py:292-296` (history),
`:388-395` (events), `:442-458` (approval resolve).

**Evidence:** The one-time device token is returned in a normal JSON response
with no cache directive; pairing codes are also secrets. A browser/proxy cache
or a shared kiosk profile may retain them. History/approval responses are
sensitive even with `Authorization` (shared caches normally avoid them, but
private caches do not). The only cache header on the mobile events stream is
`no-cache`, not `no-store`.

**Fix:** Add `Cache-Control: no-store` and `Pragma: no-cache` to pairing-code,
pair, device-list/revoke, history, approval, and event responses. Keep
`no-cache` for SSE only where streaming semantics need it; pair/token responses
must be non-cacheable.

### F31 — `mobile.ts` is not exported or tested; the resume response has no type

**Where:** `packages/contracts/package.json:6-12` (no `./mobile` export),
`packages/contracts/src/mobile.ts:53-65` (event payload is
`Record<string, unknown>`), `:111-115` (`MobileApprovalResumeRequest` only),
`packages/contracts/test/contracts.test.ts:8-12` (only RPC allowlist).

**Evidence:** `@machina/contracts` has an exports map, so a consumer cannot
import `@machina/contracts/mobile` without bypassing the package boundary; the
file is currently dead. No test imports it or compares it with the Python
routes. `mobile_resume_approval` returns `{sessionId, turnId, cursor}`, but
there is no `MobileApprovalResumeAccepted` type; the event payload is untyped
and cannot discriminate `done`/`error`/`needs_approval`.

**Fix:** Add `"./mobile": "./src/mobile.ts"` to `exports`, add the resume
response type, and add a contract test (or a generated JSON schema shared with
the Python route models). Include the terminal/error event shapes and the
`truncated`/context fields from F25.

### F32 — Dead code and duplicated seams

**Where:** `machina/api/auth.py:38` (`NOTCH_HEADER` unused), `:140-145`
(`require_auth` has no caller), `machina/api/routes/devices.py:57,89`
(`_PairingCode.operator` stored but never read), `machina/gateway/server.py:233-247`
(`_default_agent_factory` body is unreachable because `_run_turn` branches on
identity), `machina/api/app.py:73` and `machina/gateway/server.py:72`
(duplicate `CLAIM_RENEW_INTERVAL_SECONDS`), and the duplicated decision/resume
logic in `machina/api/routes/approvals.py` vs
`machina/gateway/features/mode.py` / `machina/api/routes/mobile.py`.

**Evidence:** `require_auth` is exported but not used; `NOTCH_HEADER` is a
constant string never referenced; the pairing operator is never propagated; the
default factory body is dead by design but still creates a second code path;
the two interval constants must be patched independently, and the two approval
paths already differ (turn-event append, principal, streaming vs detached).

**Fix:** Remove unused names or wire them (the operator should be propagated per
F13). Keep one constant (import the app one or move it to a neutral module).
Consolidate approval decision/resume into one service with transport-specific
wrappers, so event append, principal, and terminal behavior cannot drift.

### F33 — Gateway early setup can bypass claim cleanup; `_turn_finished` is cleared wholesale; cancel returns early

**Where:** `machina/gateway/server.py:1823-1880` (`emit`, question bind, growth
listener, `lifecycle.start` are before the outer `try`), `:2069-2116`
(`complete()` runs even if `lifecycle.close` raised), `:2226-2227`
(`_turn_finished.clear()`), `:2155` (`float(config.get("turn_timeout"))`),
`:1528-1550` and `:2175-2216` (cancel returns after a 0.1 s grace).

**Evidence:** Any exception in the pre-`try` setup (growth listener, question
bind, lifecycle construction/start) leaves `_turn_tokens` and the session claim
without cleanup. If `lifecycle.close` raises, `_release_failed` is still false
and `complete()` emits a normal terminal while ownership may be held. Clearing
`_turn_finished` at >1000 turns can suppress or allow a late duplicate for an
older turn. `turn_timeout` is unvalidated; a non-numeric config raises before
the inner task starts, stranding the claim. `prompt.cancel` returns
`cancelled: true` after a 0.1 s grace even when the inner turn/claim is still
settling.

**Fix:** Put all post-claim setup inside one `try/finally` that releases the
token on every failure. Set `_release_failed`/skip `complete` when
`lifecycle.close` raises. Replace the wholesale clear with a bounded
`deque`/LRU of recent turn ids. Parse `turn_timeout` defensively with a
documented default. Have cancel wait for the claim release or return
`stopping`/`cancel_requested` rather than `cancelled` before settlement.

### F34 — Operations can cancel an unrelated approval and leave a stuck snapshot

**Where:** `machina/gateway/operations.py:286-324` (validation failure calls
`resolve_decision(request_id, "cancelled")`), `:343-398`
(`_run` catches `Exception` but not arbitrary `BaseException`; second
cancellation during `end_turn` skips `snapshot.update`).

**Evidence:** `_approve` derives `request_id` from the child card. If the card
is malformed or points at another operation's approval, the validation block
raises and the `except (TypeError, ValueError)` branch cancels that request id
unconditionally. A child agent/tool that can produce a card with an arbitrary
id can therefore cancel another pending approval (DoS). On an unexpected
`KeyboardInterrupt`/`SystemExit` or a second cancellation in the cleanup
`finally`, the operation snapshot stays `running`/`cancelling` forever.

**Fix:** Only call `resolve_decision` after proving the record belongs to this
operation's child/session/turn; otherwise leave it untouched and deny locally.
Catch `BaseException` in `_run` long enough to write a terminal snapshot, and
make the cleanup release cancellation-safe (shielded/bounded).

### F35 — OIDC issuer SSRF, non-loopback bind, and unusable Swagger auth

**Where:** `machina/api/oidc.py:40-56,79-99` (issuer discovery does not call
`_safe_endpoint` on the issuer URL), `machina/api/__main__.py:16`
(`--host` accepts any value), `machina/api/routes/openapi.py:28-33`
(Swagger fetches `/openapi.json` without the API key).

**Evidence:** `_safe_endpoint` validates the explicit JWKS URL and the
advertised `jwks_uri`, but the discovery GET is built from the unvalidated
`issuer`; an `http://` issuer is fetched. Binding `0.0.0.0` is one CLI flag with
no warning/refusal, despite the docs' loopback-only threat model. The protected
Swagger page returns HTML that loads `/openapi.json` without an
`X-API-Key`/Bearer, so the UI cannot fetch its schema.

**Fix:** Validate the issuer with `_safe_endpoint` before discovery, and reject
plain HTTP except loopback. Add an explicit `--allow-remote`/warning or refuse
non-loopback binding unless TLS/trusted-proxy configuration is present. For
Swagger, either add a token input (Swagger `persistAuthorization`) or serve a
non-interactive schema; do not ship a docs page that always 401s.

### F36 — Auth hot-path overhead: secret lookup on device requests, sync notch read, unconditional touch

**Where:** `machina/api/auth.py:82-86` (`configured_key` before device check),
`machina/api/auth.py:202-205` / `machina/resident/token.py:100-107` (sync file
read per `/rpc`), `machina/api/device_tokens.py:190-198` (UPDATE executed every
request).

**Evidence:** A device request does not need the operator API key, but
`authenticate` calls `configured_key` (possibly a Vault/AWS backend) first and
runs it in a thread. Every notch `/rpc` call opens/reads the token file and
stats it on the event loop. Every device auth executes an UPDATE even when the
`WHERE last_used_at < now() - 60s` clause is false. The first two are avoidable
latency; the third is an extra DB round trip per request.

**Fix:** Extract and resolve a device-shaped token before `configured_key`;
only operator paths need the secret backend. Cache the notch token with a
stat/mtime check or read it once at startup and refresh on file change (keep
the 0600 check). Select `last_used_at` with the auth row and issue the UPDATE
only when the cached value is older than 60 s.

### F37 — Mobile session/history lacks turn state; foreground/Maki turns are not replayable

**Where:** `machina/api/routes/mobile.py:266-269` (session payload has no
`turnRunning`), `:292-296` (history has no active turn), `docs/REMOTE_MOBILE.md:258-261`
(foreground `/prompt` and Maki gateway turns do not append replay rows).

**Evidence:** A phone can list a session and see `status: active` while a turn
is running; it only discovers the conflict when `POST /turns` returns 409. If
the operator starts a foreground turn or Maki runs autonomously, `/mobile/events`
has no rows for it, so the phone silently shows nothing while the session is
busy. This is a UX/observability gap, not a data leak.

**Fix:** Add `turnRunning`/`activeTurnId` (from the claim) to session/history
responses, and either persist foreground/Maki semantic events through the same
bounded writer or explicitly expose a "live view unavailable for this turn"
marker. Add a test that starts a foreground turn and asserts the mobile session
payload reports it.

### F38 — Replay retention has no global cleanup or gap signal

**Where:** `machina/core/turn_events.py:31-34` (`MAX_EVENTS_PER_SESSION`),
`:97-102` (prune only when `seq % 500 == 0`), `:111-132` (`read` has no
missing-range detection), `machina/api/routes/mobile.py:356-365` (replay cap
5,000 with no truncation marker).

**Evidence:** Pruning is per active session; idle sessions keep up to 5,000
rows forever, and there is no global age/size cleanup. If a client's cursor is
older than the retained window, `read` returns the next available seq with no
indication that rows were deleted. If a first replay exceeds 5,000 events, the
loop stops and enters live mode with no `truncated` flag. The client can only
guess that history is incomplete.

**Fix:** Add a global retention job (age/size), and return a gap marker/header
when `after < min(seq)` or when the replay cap is hit (for example
`X-Machina-Replay-Gap: <first-available-seq>` or a typed `replay.gap` event).
Document the retention bound in the mobile contract.

### F39 — Approval handler is cleared before deferred close; resistant renewal is not counted as release failure

**Where:** `machina/core/turn_lifecycle.py:228-245` (`close` clears the
approval handler first), `machina/core/turn_engine.py:645-646` (deferred close
can run later), `:694-708` (renewal join timeout is swallowed without setting
`release_failed`).

**Evidence:** A cancellation-resistant step can still be running after
`TurnLifecycle.close` returns. The approval handler is already `None`, so if
that step requests approval it falls into the headless broker path and either
creates a new pause or denies, instead of waiting for the human. In
`_release_claim`, if the renewal task ignores cancellation and the bounded join
times out, the task is cancelled again but `release_failed` remains false; the
caller may emit a normal terminal while a renewal task is still alive.

**Fix:** Keep the approval handler installed until the deferred close actually
runs (clear it in the deferred owner, not the first close), or explicitly
reject any new approval request from a retiring turn. Treat an unsettled
renewal task as `release_failed=True` and retain it for reconciliation, with a
terminal `turn.cleanup_pending` reason.

---

## 6. Verified working, broken, untested

### Working (by code inspection and existing tests; tests not executed here)

- **Pairing one-use/TTL/cap** — `devices.py:75-111`; covered by
  `tests/test_remote_mobile.py:66-108`.
- **Token generation/hash/prefix/constant-time compare** —
  `device_tokens.py:120-188`; shape test at
  `tests/test_remote_mobile.py:416-421`. The token is 256-bit entropy, stored as
  SHA-256 with a 16-hex indexed prefix.
- **Scope normalization and denial list** — `device_tokens.py:87-105`;
  `tests/test_remote_mobile.py:111-142` verifies device tokens are rejected on
  operator REST and `/rpc`.
- **Revocation** — `device_tokens.py:168-252`; immediate 401 on next request,
  covered by `tests/test_remote_mobile.py:97-108`.
- **Ordered replay** — `turn_events.py:60-132`; concurrent appends serialize
  through the session row lock, and `tests/test_remote_mobile.py:254-310`
  asserts ascending ids and `seq > after`.
- **Detached turn persistence** — `mobile.py:149-184`; fake-stream test
  `tests/test_remote_mobile.py:313-360` asserts `persist=True`, 202, and
  `turn.started/text/done` rows.
- **Approval session binding and one-shot resolve** — `approvals.py:30-112`;
  `tests/test_remote_mobile.py:178-251` covers wrong/missing session, approved,
  and second-decision 409.
- **Rate-limit device bucket and trusted-proxy parsing** —
  `rate_limit.py:97-165`; `tests/test_remote_mobile.py:363-413`.
- **Gateway cancellation/ownership-loss terminal** —
  `tests/test_turn_transports.py:119-182`; `_turn_finished` guards the normal
  gateway path.
- **Normal HTTP stream terminal and pause dedupe** —
  `tests/test_turn_transports.py:333-379`.
- **Static checks** — `ruff check machina/api machina/gateway
  machina/core/turn_events.py machina/core/turn_lifecycle.py
  machina/core/turn_engine.py` passed.

### Broken (proven by inspection or read-only probes)

- F1 (resident scope bypass), F2 (full-mode authority).
- F3 (history/cursor gap), F4 (Last-Event-ID duplicates), F5 (no terminal),
  F6 (silent append loss).
- F7/F8 (unstarted-generator leaks; `aclose` probe), F9 (writer drop),
  F10 (unbounded deferred close), F11 (per-delta DB writes).
- F16 (non-ASCII pairing 500; `compare_digest` probe).
- F15 (device DB errors 500) and F23 (non-atomic grant) are code-path
  certainties, not race-dependent.

### Untested / missing coverage

- Live SSE reconnect with `after` + `Last-Event-ID` (F4); only `after` is
  tested.
- Terminal on timeout/error/ownership/cancel/restart (F5); the HTTP
  ownership-loss test asserts only `[DONE]`.
- Stream-slot and claim leaks when the response is never iterated (F7/F8).
- Approval resume end-to-end (F12/F22/F23/F24/F29); only resolve is tested.
- Mobile cancel/create/question (F21).
- Multi-device isolation/OIDC principals (F13).
- Device expiry/rotation (F14) — feature absent.
- Pairing brute force / non-ASCII input (F16).
- Live mobile event stream backpressure, global stream load, 5,000-event cap
  (F26/F38).
- Process restart during a detached turn (F5/F28).
- Contract export/typecheck for `mobile.ts` (F31).

---

## 7. Recommended fix order

1. **Authorization (F1, F2):** cap device-driven turns by resident/session
   authority before touching transport code.
2. **Replay correctness (F3-F6):** atomic history cursor, max(after,
   Last-Event-ID), a durable terminal for every path, and observable append
   failures.
3. **State leaks (F7-F10):** claim/release in the generator lifetime, priority
   terminal writes, and a hard deferred-close deadline.
4. **Cost (F11, F26, F27):** batch/coalesce event writes and replace polling
   with notifications or bounded backoff.
5. **P2 hardening:** expiry/idempotency/no-store, contract export, dead-code
   removal, and the gateway cleanup edges.

No fixes were applied. No commit was made. Only this report was written.
