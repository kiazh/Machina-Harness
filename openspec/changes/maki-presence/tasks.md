## Tasks

- [x] Add the additive, idempotent `resident_presence` table and bump the runtime schema marker.
- [x] Implement bounded presence load/start/tick/suspend/resume, gap, missed-cycle, status, and context primitives.
- [x] Record presence at daemon start, each tick, and stop without changing the existing reflection or work ordering.
- [x] Detect wall-clock gaps from ticks and count scheduled checks without creating activity rows.
- [x] Inject the bounded gap line into the resident context and expose presence through `life.status` and `resident.status`.
- [x] Mark reflection and initiative timestamps only when those steps actually record something.
- [x] Preserve `resident_life.next_at`, budgets, grants, leases, and quiet hours across resume.
- [x] Cover start/tick/stop, restart gaps, missed cycles, suspended versus resting, honest context, and preserved reflection/initiative calls.

Verified with `tests/test_resident_presence.py`, the resident life, self-model,
initiative, commitment, pause, and worker-stop suites, and ruff. One existing
time-of-day budget case was excluded after midnight UTC because its fixed noon
timestamp is in the future; it passes with a consistent clock. The 24-hour
unattended acceptance run remains the final integration check.
