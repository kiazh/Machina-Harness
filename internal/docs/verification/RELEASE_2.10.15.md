# Machina 2.10.15

Upgrade and command-catalog fix on top of 2.10.14.

## What changed

- **Fixed existing-install database migration**: the additive runtime plan
  schema now executes `ALTER TABLE plan_tasks ADD COLUMN IF NOT EXISTS goal_id
  UUID` before creating `idx_plan_tasks_goal`. Databases created by older
  releases (2.10.12/2.10.13) previously failed `machina init` with
  `column "goal_id" does not exist`, which blocked `machina update` and
  launch-time auto-update. `_RUNTIME_SCHEMA_VERSION` was bumped so marked
  installations re-run the fix.
- **Slash-command catalog corrected to 61**: `SLASH_COMMANDS`, the rendered
  self-model, `docs/COMMAND_SURFACE.md` (including the missing `/agent` row),
  conformance fixtures, and Lean catalog counts now agree with the live TUI
  registry.
- **Regression coverage**: added a disposable-PostgreSQL test that strips
  `plan_tasks.goal_id` and its index, clears the runtime marker, re-runs
  `initialize_runtime_schema()`, and asserts both are restored.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Python ruff check/format, UI typecheck/tests/lint, hosted web client
  typecheck/Vitest/lint/build, architecture ratchet, self-model freshness,
  conformance fixtures, and the packaged-artifact build check pass.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.15.tgz`: `8735f845090e49f4f85d4f442bf9d880a0c5761bdb88e4687a902528b7da4994`
  - `machina-setup-source-2.10.15.tar.gz`: `aa12f8392003c6113d573cec163dc360f456edb18bfee5a202e6aacf27694247`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.15 through launch-time auto-update (or
`machina update`) once npm `latest` points at it. Set `MACHINA_AUTO_UPDATE=0`
to disable launch-time checks.
