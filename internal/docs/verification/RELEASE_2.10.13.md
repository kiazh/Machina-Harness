# Machina 2.10.13

Activity › Harnesses now shows live per-harness work, and this release packages
the landscape products merged since 2.10.12: Machina Receipts, Context OS,
the governed control plane and worktree fleet, standards compatibility, Maki's
private resident runtime with real channel transports and Windows support, and
crash-safe in-terminal restart/live reload.

## What changed

- **Activity › Harnesses is a live fleet view**:
  - The existing `Harnesses` tab (and `/harnesses` or `/harnesses <harness>`)
    merges `interop.list`, ACP discovery, live ACP sessions and background
    harness jobs into one live-first row per harness.
  - Summary strip shows installed/registered/connected/working/approvals.
  - Detail pane shows background jobs with streamed progress and bounded
    output, ACP sessions with streamed updates, answer stream, elapsed time,
    exact-action approval evidence, and cached/stale/offline detection state.
  - The panel refreshes every 3s, applies `harness.job` events immediately,
    preserves selection by harness key, and supports confirmed inline actions:
    Register, Unregister, Run task, Stop job, Connect/Prompt/Cancel/Disconnect
    ACP, Approve/Deny, and Open session. Hosts without pages keep the action
    picker fallback.
- **Machina Receipts**: signed, verifiable Work Receipts with evidence views in
  Changes and export/verify commands.
- **Context OS**: standalone local context server/plugin with provenance-tagged
  memory, checkpoints and context tools.
- **Governed control plane**: Activity › Fleet panel for live harnesses, ACP
  sessions, worktree workers, ship plans, triggers, deliveries, team state and
  push notifications.
- **Standards compatibility**: additive MCP/ACP/OpenAI-compatible surfaces with
  unchanged defaults when the new features are absent.
- **Maki private resident**: unified mobile push, PWA outbox, channel
  transports, and real Windows support (DPAPI-wrapped vault keys, `msvcrt`
  locks, atomic replace retries, PowerShell/SAPI voice fallback with text-only
  fallback); native macOS notch/Apple Speech/screen capture/desktop input stay
  macOS-only.
- **Restart and live reload**: crash-safe in-terminal runtime restart and
  config/skills/providers/MCP reload.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Architecture ratchet clean; UI typecheck, tests and eslint clean (1,563 UI
  tests passed, 7 skipped).
- Repository smoke suite, disposable PostgreSQL suite and pinned external
  contracts run in CI on the release commit.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.13.tgz`:
    `66ada72b5a0a9243b710e3b25eb9c89af65112dd62428f5253c41c1f57950fee`
  - `machina-setup-source-2.10.13.tar.gz`:
    `723a1e4fe80576bae079efb2d4066d31131b16739bde3a769f8ddcdc36609d88`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing package installs pick up the new runtime through launch-time
auto-update (or `machina update`) once the npm `latest` dist-tag points at
2.10.13. Set `MACHINA_AUTO_UPDATE=0` to disable launch-time checks.
