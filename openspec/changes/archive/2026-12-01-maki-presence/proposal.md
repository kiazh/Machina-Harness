## Why

Maki's heartbeat kept its last tick only in memory. After a restart or a system
sleep, the resident could not tell real elapsed time from a pause, a chosen rest,
or a runtime that was simply not there. That made it possible to imply activity
during a gap and impossible to explain why scheduled work had not run.

## Scope

Add one small, additive `resident_presence` row per resident profile and a
`machina/resident/presence.py` module. Record starts, healthy ticks, suspension,
resume, offline gaps, and missed scheduled checks. Inject a bounded, honest gap
line into the resident prompt and expose presence in `resident.status` through
`life.presence` and top-level `presence`.

The existing heartbeat loop, reflection call, commitment and personal-cycle
ordering, grants, budgets, leases, quiet hours, and `resident_life.next_at` stay
authoritative. Presence is bookkeeping: it never creates personal runs, memories,
self-model changes, or authority.
