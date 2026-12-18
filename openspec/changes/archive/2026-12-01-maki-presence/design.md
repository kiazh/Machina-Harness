## Decision

`resident_presence` holds one row per profile: `boot_id` and `epoch` identify the
current runtime boot; `last_tick_at` and `last_awake_at` are the last healthy
heartbeat and last known availability; `suspended_at` and `resumed_at` bracket
the most recent absence; `missed_cycles` is the last gap's count and
`missed_cycles_total` is cumulative; `last_reflection_at` and
`last_initiative_at` are written only when those steps actually recorded
something. `awake` is the current runtime bit. All DDL is additive and
idempotent, and `_RUNTIME_SCHEMA_VERSION` is bumped.

The heartbeat interval is the scheduled-cycle unit. An offline gap counts
`floor(gap_seconds / interval_seconds)` scheduled checks. `mark_started` opens a
new epoch and counts from the previous `suspended_at`, or the last awake/tick
time when no clean stop was recorded. A clean `stop()` cancels the heartbeat
first and then records suspension, so an in-flight tick cannot overwrite the
pause. If a tick observes a wall-clock gap larger than one interval plus a
three-minute grace for bounded cycle work, it records an unexpected suspension
and missed checks; this also covers a system sleep that leaves the process
alive.

The prompt sees at most one 400-character line and only for a gap of at least a
minute that resumed within the last day. The line states the start, end, and
missed count and explicitly says no scheduled work ran in that gap. It never
turns a gap into work, a rest, or a memory.

Presence does not schedule anything. `resident_life.next_at`, run budgets,
grants, leases, and quiet hours are untouched. A due personal cycle is still
admitted once by the normal heartbeat after a resume; a chosen rest or future
`next_at` stays in the future, and a long outage does not replay one cycle per
missed check.

`life.status()` includes the presence snapshot and the gateway exposes the same
object at `resident.status.presence`. `resting` is derived from the existing
personal schedule. `state` is `dormant` before the first boot, `suspended` when
the runtime is absent, `resting` when it is awake but the schedule is resting,
and `awake` otherwise. Thus a suspended runtime during a rest window reports
`suspended` while `resting` remains true for the chosen schedule.

Reflection and initiative are ordered steps inside the existing tick, not new
tasks. Presence marks reflection only when `reflection.run()` returned a recorded
result, and marks initiative only when a grounded personal or commitment
initiative event was recorded.
