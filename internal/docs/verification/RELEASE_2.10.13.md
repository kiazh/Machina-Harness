# Machina 2.10.13

Activity's Harnesses and control-plane Fleet views are now one calmer live
section, and this release packages the landscape products merged since 2.10.12:
Machina Receipts, Context OS, the governed control plane and worktree fleet,
standards compatibility, Maki's private resident runtime with real channel
transports and Windows support, and crash-safe in-terminal restart/live reload.

## What changed

- **Activity › Fleet is the unified live view**:
  - The separate `Harnesses` tab is folded into `Fleet` (shortcut `0`); `/fleet`,
    `/harnesses`, and `/harnesses <harness>` all open it, with `/harnesses`
    focusing the requested harness.
  - One live row per external harness merges `interop.list`, ACP discovery,
    live ACP sessions, and background harness jobs, followed by non-empty
    Worktrees, Ships, Triggers, Deliveries, and Team groups in the same list.
  - A single quiet summary line reports harnesses, connected/running counts,
    and approvals, replacing the stacked metric banners; section labels and
    action hints are muted, and streamed ACP updates use compact lines.
  - The detail pane shows background jobs with streamed progress and bounded
    output, ACP sessions with streamed updates, answer stream, elapsed time,
    exact-action approval evidence, and cached/stale/offline detection state,
    plus worktree/ship/trigger/delivery/team evidence.
  - The panel refreshes every 3s, applies `harness.job` events immediately,
    preserves selection by stable entry key, and supports confirmed inline
    actions: Register, Unregister, Run task, Stop job, Connect/Prompt/Cancel/
    Disconnect ACP, Approve/Deny, Open session, ship plan/execute/abort,
    worktree cleanup, trigger pause/resume, delivery approve/reject, and team
    inspection. Hosts without pages keep the action picker fallback.
- **Machina Receipts**: signed, verifiable Work Receipts with evidence views in
  Changes and export/verify commands.
- **Context OS**: standalone local context server/plugin with provenance-tagged
  memory, checkpoints and context tools.
- **Governed control plane**: worktree workers, ship plans, triggers,
  deliveries, team state, and push notifications live alongside harnesses in
  the unified Activity › Fleet panel.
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
- Architecture ratchet clean; UI typecheck, tests and eslint clean (1,562 UI
  tests passed, 7 skipped).
- Repository smoke suite, disposable PostgreSQL suite and pinned external
  contracts run in CI on the release commit.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.13.tgz`:
    `44cbb85e4c7440f522570a3b0e2a1d0c68252e96a7505bbcad1808a6abc60562`
  - `machina-setup-source-2.10.13.tar.gz`:
    `f3e168a8f328479e248d33b3167d525d639ac58da50b301b5686e32fd796887f`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing package installs pick up the new runtime through launch-time
auto-update (or `machina update`) once the npm `latest` dist-tag points at
2.10.13. Set `MACHINA_AUTO_UPDATE=0` to disable launch-time checks.
