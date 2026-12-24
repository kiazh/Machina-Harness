# Machina 2.10.19

Remove both static PWA shells while keeping Maki's resident backend, mobile API,
and native macOS notch app.

## What changed

- **Removed static PWA shells**: deleted the `/maki/` and `/pwa/` routers,
  asset trees (`machina/api/pwa/`, `machina/mobile_pwa/`), shared asset helper
  (`machina/pwa.py`), and the Bricolage Grotesque font/OFL notice. Both paths
  now return `404`.
- **Kept mobile/backend contracts**: `/api/v1/mobile/*`, device pairing and
  tokens, durable detached turns, Web Push, Maki resident status/budgets,
  approvals, receipts, vault, channels, outbox execution, and the native macOS
  notch app are unchanged. `machina web` still serves the bundled hosted web
  client at `/`. No backend API contracts changed.
- **Tests and docs**: removed/PWA-specific assertions from the resident,
  durable-mobile, and Windows portability tests; kept mobile API coverage.
  Updated README, REMOTE_MOBILE, RESIDENT, TECHNICAL, CONTROL_PLANE,
  THIRD_PARTY_NOTICES, and regenerated `verification/FEATURE_COVERAGE.{json,md}`.
  Updated the pinned Machina-DevTools route-table contract (`802f716`) to
  drop the removed shell routes.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Local Python ruff check/format, UI typecheck/tests/lint, hosted web client
  check, architecture ratchet, self-model freshness, token-budget check,
  mypy/bandit checks, conformance fixtures, contract checks, and
  packaged-artifact build check pass.
- Local regression on the release commit: full Python suite 2727 passed (411
  skipped); UI 1581 passed (7 skipped); hosted web client 37 passed;
  verification gate passed (Lean, conformance, Context OS evals, UI, Swift).
- Disposable-PostgreSQL mobile/resident/outbox tests: 70 passed
  (`test_resident_private_e2e.py`, `test_durable_mobile_push.py`,
  `test_remote_mobile.py`, `test_web_hosting.py`, `test_device_pairing.py`).
  App route introspection confirms no `/maki` or `/pwa` routes remain while
  `/api/v1/mobile/*` stays mounted.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.19.tgz`: `d415a3e20713e5d43a6d187f1c2caa23dd29aaea3e2a43d5e0c563e2586d296e`
  - `machina-setup-source-2.10.19.tar.gz`: `3fc3fe1c7f6fbd1743a285b0f2390398deb86da8991023677f4de24df35c0074`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.19 through launch-time auto-update (or
`machina update`) once npm `latest` points at it. Set `MACHINA_AUTO_UPDATE=0`
to disable launch-time checks.
