# Machina 2.10.14

The hosted web app and one-command loopback hosting are now on `main` and
released, together with everything from 2.10.13 (unified live Activity › Fleet
and chat-only Ctrl+A copy plus prompt/transcript selection highlighting).

## What changed

- **Hosted web app (`machina web`)**:
  - Serves the bundled responsive desktop/mobile web client at `/` from
    `machina/web/static` (built from `web/`) on a loopback-only port, with a
    single-use pairing link for the local browser and a separate one-time code
    for a phone. `machina host` remains the tmux/ttyd terminal mirror.
  - The client supports multi-session create/switch/rename, live SSE turn
    streaming and reconnect/catch-up, steering and cancel, inline exact-action
    approvals, context and artifact inspectors, mode/settings controls, and
    installable PWA behavior; it never embeds credentials or host secrets.
  - Static assets carry a strict CSP and security headers; the app talks only
    to the scoped `/api/v1/mobile/*` facade.
- **Scoped multi-session and sandbox API**:
  - Added `/api/v1/mobile/meta`, session create/patch/mode/cancel/steer,
    steering list/remove, context, and artifact-metadata endpoints with
    per-session activity state and team/ACL checks on the shared mobile facade.
  - Added the opt-in `sandbox` device scope (never in the legacy default scopes)
    and fail-closed sandbox admission (`409 sandbox.unavailable`) for creation,
    mode switches, and turns; workspace pins are confined to the host root.
  - Preserved durable detached turns, idempotency/cancel/status, push,
    Maki private-resident endpoints, and backward-compatible default scopes.
- **CLI, docs, and verification**:
  - Added `machina web` (now 50 commands / 23 groups), `docs/WEB_HOSTING.md`,
    updated self-model/host/remote-mobile docs, and merged the hosted-web
    verification row and generated coverage/fixture counts.
  - Retains 2.10.13's unified Activity › Fleet panel and chat Ctrl+A
    transcript/draft copy with theme-highlighted prompt and transcript
    selection.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Architecture ratchet clean; Python ruff check/format clean; UI typecheck,
  tests, and eslint clean; hosted web client typecheck, Vitest suite, lint, and
  production build clean.
- Repository smoke suite, disposable PostgreSQL suite, and pinned external
  contracts run in CI on the release commit.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.14.tgz`: `aa5c2d5bea73558ea45b8a7def1ea2db5ab248c92a2791951793d87d6567948c`
  - `machina-setup-source-2.10.14.tar.gz`: `fbaf4c1758196643f819bff9255cc32a941fb0728156759154f00ec9a5ee2278`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.14 through launch-time auto-update (or
`machina update`) once npm `latest` points at it. Set `MACHINA_AUTO_UPDATE=0`
to disable launch-time checks.
