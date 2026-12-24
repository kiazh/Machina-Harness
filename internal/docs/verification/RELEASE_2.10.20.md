# Machina 2.10.20

Make auto-update work while the Machina workbench is closed: the detached
background service now checks for and installs releases and restarts itself
into the new runtime.

## What changed

- **Background service auto-update**: the managed `machina service` process now
  runs a periodic update check (15s initial delay, 15-minute interval by
  default). Package installs delegate to the verified npm launcher; clean
  source checkouts use the pinned/unpinned `origin/main` updater. After a new
  runtime is installed, the service spawns a detached `service restart` on the
  new runtime so Maki and paired devices move forward without an interactive
  launch.
- **Transition-safe launcher context**: the npm launcher passes its script and
  Node executable paths plus the effective auto-update decision to the runtime.
  Older launchers (which only passed `MACHINA_AUTO_UPDATE=0` as a child guard)
  are handled by `.env` fallback and Node-launcher discovery.
- **Controls**: `MACHINA_AUTO_UPDATE=0` disables launch and background checks.
  `MACHINA_AUTO_UPDATE_INTERVAL_SECONDS` and
  `MACHINA_AUTO_UPDATE_INITIAL_DELAY_SECONDS` override the cadence.
- **Docs/setup**: README, SETUP, README_FULL, npm launcher README, `.env.example`,
  and the regenerated self-model describe background updates. No backend API
  contracts changed.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Local Python ruff check/format, UI typecheck/tests/lint, hosted web client
  check, architecture ratchet, self-model freshness, token-budget check,
  mypy/bandit checks, conformance fixtures, contract checks, and
  packaged-artifact build check pass.
- Local regression on the release commit: full Python suite 2736 passed (411
  skipped, including 9 new auto-update/service tests); UI 1581 passed (7
  skipped); hosted web client 37 passed; verification gate passed (Lean,
  conformance, Context OS evals, UI, Swift).
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.20.tgz`: `ad012a48a978461036f55b73bd812be8ad3034e1a1b712e334015ca2bf856537`
  - `machina-setup-source-2.10.20.tar.gz`: `3f24b38df34237fcdb93e1619f679d195e9e7a89156faaae978fc0a11e9e1862`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.20 through launch-time auto-update, a running
managed service's background check, or `machina update` once npm `latest`
points at it. Set `MACHINA_AUTO_UPDATE=0` to disable launch and background
checks.
