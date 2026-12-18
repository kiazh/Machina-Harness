## Tasks

- [x] Add the additive self-model and provenance tables plus a runtime-schema bump.
- [x] Implement bounded load/render, motivation scoring, candidate ranking, and executable candidate actions.
- [x] Apply clamped, evidence-backed outcome updates and keep identity/traits operator-owned.
- [x] Inject the bounded self-context into the personal prompt and the resident conversation context.
- [x] Add interest decay, ranked projection, and operator correction/forget primitives.
- [x] Persist the chosen drive and candidate key and use rest drive for scheduling.
- [x] Add the bounded reflection kernel and call it from the daemon tick.
- [x] Guard self-model bookkeeping so a saved artifact cannot be rolled back.
- [x] Add `resident.self.set` and expose the self-model in status.
- [x] Cover bounded context, gradual limits, motivation selection, rest, real-outcome updates, restart persistence, decay, reflection, and no authority expansion.

Verified with focused PostgreSQL tests: `tests/test_resident_self.py`,
`tests/test_resident_life.py`, the resident/gateway companion tests, and ruff.
The 24-hour unattended acceptance run remains the final integration check.
