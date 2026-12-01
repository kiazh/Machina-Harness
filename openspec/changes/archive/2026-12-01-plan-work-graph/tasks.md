## Tasks

- [x] Add the plan schema, store, and delta merge
  - Acceptance: Schema exists
  - Acceptance: Delta merge round-trips

- [x] Add plan_write and the spec-planner agent
  - Acceptance: Only change-scoped paths are written

- [x] Add the Work plan list and plan detail
  - Acceptance: Draft, progress, and tasks are visible

- [x] Link plan tasks to resident workers
  - Acceptance: Worker completion moves a task to review

- [x] Apply deltas and archive into the baseline
  - Acceptance: Archived change leaves specs

- [x] Run focused backend, native, and live Work checks
  - Acceptance: Tests and build pass
