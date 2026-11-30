# Backend and stability evidence — 2026-11-30 QA sweep

All checks were run against the local gateway on `127.0.0.1:8000` with the
0600 notch token. No external messages, forms, payments, or account actions
were performed.

## Runtime

| Item | Value |
| --- | --- |
| App | `~/Applications/MachinaNotch.app` |
| App PID at handoff | `18630` |
| Gateway PID at handoff | `16982` |
| Gateway health | `healthy`, version `v2.4.2` |
| Session | `8610b970-6ec6-4320-b58b-1fb3279c2be4` |
| Idle CPU, compact | 0.0–0.7% across five 2 s samples |
| Idle RSS, compact | ~58–61 MB |
| Expanded CPU sample | ~16–19% while an expanded page was open |
| Screen state | Locked at 01:23:29; UI input blocked after that point |

## Resident prompt latency

Direct `resident.prompt` call with a correlated receipt:

- accepted in `0.08 s`
- reply `QA-RPC` in `2.27 s`
- idempotent replay of the same `clientRequestId` returned the same
  `turnId`/`acceptedAt` and did not create a second turn
- a second prompt during a live turn returned HTTP `409` with
  `a turn is already running for this session` (the notch handles this as
  queued/waiting, not as a hard failure)

## RPC throughput

55 concurrent (5-way) `resident.status` calls:

- `55 × 200`
- p50 `0.364 s`, p95 `0.467 s`, max `0.500 s`
- no `429` from this sweep

Mixed reads (`resident.status`, `resident.goal.list`, `resident.batch.list`,
`resident.approval.list`, `resident.memory.get`, `resident.events`) all
returned `200` with no RPC error.

Note: one `resident.status` response with 24 workers was ~52 KB. This is the
main recurring poll payload; the UI polls it every 5 s.

## Two parallel workers and peer messages

Prompt asked Maki to create two read-only workers that exchanged their first
file headings through `peer_message`.

| Worker | Session | Status | Result |
| --- | --- | --- | --- |
| A | `b24a48b4-497d-406c-9171-e508d1b91a10` | complete / archived | `GLOSSARY.md` → `# Glossary` |
| B | `29879003-ddf5-484a-8c26-b72566a3adf6` | complete / archived | `docs/HANDOFF.md` → `# Maki handoff — 2026-11-30` |

Both workers completed in about 15 s, both were archived, and neither had a
live claim afterward. `delegation_peer_messages` rows 5 and 6 show the two
directions; `delegation_team_events` rows 36–39 show delegate start, decision,
and complete for both under the same root session. No edits, commands,
network, or external sends were requested or performed.

## Approvals and grants

A temporary `ask` autonomy mode was used to force real review cards, then full
authority was restored.

| Step | Request | Operation | Verdict | Outcome |
| --- | --- | --- | --- | --- |
| create | `3507230eb9b34f82b6519dda4263d294` | `delegate` | approved | worker created |
| approve once | `0e584c34e15348e2b5c36b64aa912509` | `process.exec` | approved | `printf qa-approval-ok` → stdout `qa-approval-ok`, exit 0 |
| duplicate | `0e584c34e15348e2b5c36b64aa912509` | `process.exec` | approved again | rejected: `approval already consumed or not permitted`; no second run |
| deny | `51d3678710a542f18fd0553e4c0f646d` | `process.exec` | denied | worker reported `Permission denied: approval denied. The action was NOT executed.`; command did not run |
| wrong session | `0e584c34e15348e2b5c36b64aa912509` | `process.exec` | session = resident root | rejected: `approval does not belong to this session`; worker-session id is required |

All pending approvals were resolved after testing. No approvals remain.

## Clear-history count fix

Before the fix the gateway's `clear_goals` used `asyncpg.fetchval("DELETE ...")`
without `RETURNING`; that returns `None`, so the RPC returned
`{"cleared": 0}` even after deleting rows. The UI toast consequently said
"Cleared 0 finished tasks."

Retest after the CTE fix with a disposable terminal goal plus the three real
operator terminal records:

- response: `{"cleared": 4}`
- active/paused records stayed present
- all four terminal records were deleted
- the three operator terminal records were restored verbatim from a snapshot
  (ids, timestamps, status)
- the disposable record was not restored
- final goal counts: `active 2`, `paused 1`, `cancelled 3`

Focused test with a disposable PostgreSQL database:
`tests/test_resident_goal_clear.py` → `3 passed` (including a real database
round trip that asserts the returned count).

## Gateway restart and reconnection

- `machina service stop` stopped PID 71666.
- The app did not restart the service because the service metadata marked the
  stop as intentional. This is correct: a user-requested stop is not a crash.
- `machina service start` started PID 13306.
- The notch reconnected within ~8 s; the service log showed new
  `POST /rpc 200` traffic from the app.
- After a final restart, gateway PID `16982` is healthy and the app is still
  connected.

## Database consistency

- Session and goals survived the gateway restart.
- No live `claim_expires_at > now()` rows remain for this sweep's workers.
- Two old sessions still carry expired claims:
  `bd03217f…` and `933859c2…`. The goal query already maps an expired claim to
  `interrupted`; they are not presented as running.
- One canceled disposable worker session (`9501354a…`) remains `active` with
  no claim; its records are read-only history and are not presented as
  running.

## Logs

No unexpected exceptions were found after the sweep started. Instrumentation
warnings after 06:00 UTC were all expected test errors:

- invalid autonomy mode (`manual` is not a valid mode)
- approval resolved with the wrong session id
- duplicate resolution of a consumed approval
- deliberate approval denial
- expected 409 for a concurrent prompt

Old `ConnectionRefusedError` tracebacks in `service.log` predate this sweep and
come from a PostgreSQL restart; they are not from the current app.

## Screen-lock blocker

`CGSessionCopyCurrentDictionary` reports:

- `CGSSessionScreenIsLocked = 1`
- lock time `2026-11-30 01:23:29 -05:00`

After the lock, `screencapture` returned the login screen and AX/mouse input
could no longer reach the app. This blocked the remaining visual and interaction
retests. The app stayed running and compact; idle CPU and memory above were
measured after the lock.

## Desktop / Chrome receipts

- Permissions page before the lock: Accessibility `Granted`, Screen Recording
  `Denied`, Microphone `Not requested`, Speech Recognition `Not requested`.
- `file://` navigate step is rejected before execution:
  `Error: Invalid desktop step` (the desktop schema only accepts http/https
  URLs for `navigate`).
- Local HTTP test page served at `http://127.0.0.1:8765/maki-qa-lab.html`
  (HTTP 200).
- Worker read-only sequence (navigate → read) returned:
  `Desktop sequence stopped after 0 of 2 steps. Check the app before retrying.`
  with 0 of 2 steps executed. This is consistent with the console being
  locked and/or Screen Recording being denied; no page text was returned and
  the worker correctly did not claim verification.
- Earlier in the same session a worker received:
  `Sent 1 desktop steps. Allow Machina Notch under Screen & System Audio
  Recording to verify the result.`

Exact user action to unblock desktop verification: sign in, then enable
Machina Notch under System Settings → Privacy & Security → Screen & System
Audio Recording and relaunch the app. Accessibility is already granted.
