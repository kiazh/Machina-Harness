# Maki handoff — 2026-11-30

This is the working handoff for the Maki companion project. It records where the
tree, the live runtime, the CI gate, and the open threads actually stand. Read it
with `docs/MAKI_AND_HARNESS_DONE.md` (the acceptance target).

## What we are building

Maki is a persistent, autonomous uploaded-intelligence companion, not a
chatbot. She keeps an identity, self-model, projects, memories, opinions,
initiative, and independent activity across restarts. She can use the computer,
the browser, and the phone/cloud facade. The final surface is the ported
`maki_complete.html` design: white circular mascot, black eyes/panel, sage
accents, dot age, dither waveform, Now / Talk / His world / Tasks pages.

Non-negotiables:

- One Setup action; Machina automates dependencies, DB, PATH, certificates,
  launch, and verification.
- Resident work runs with full authority from the start. Only irreversible
  external sends (email, form submit) and the exact-screen desktop reviews ask
  for final confirmation. No per-step permission prompts.
- The resident's full authority is inherited by delegated workers.
- Dead/legacy paths are deleted, not shimmed. `tools/architecture_baseline.json`
  is never raised.
- The UI is the `maki_complete` port only — no NotchAgents/Phosphor/Hearth
  variants.
- Use parallel subagents and push progress.

## Final notch build (2026-11-30 ~15:00 UTC)

- Shape: expanded shell is attached to the screen top with 30 pt continuous
  rounded top and bottom corners; the top edge is inset by the radius and curves
  into the sides; full hairline border; 520→680 pt per-tab width animation. The
  triangular regions above the rounded top corners pass through. Compact and
  glance stay anchored at the notch.
- Voice: Command–` hold-to-talk, shared `VoiceInput`, small listening surface
  with real mic level, release sends. All four TCC grants report Granted.
- Buddy: mascot click reacts without navigation or focus theft.
- Chat: no tool receipts or system notices in Talk.
- Pull-down: 50 rapid + 20 pointer-jitter toggles end compact, no stale state.
- Life: journal-write carve-out, one JSON repair, failures count as reflection
  evidence, and `resident_life_runs.error` is stored and shown in the Journal.
- Installed app: one canonical process; stable signing root `4da464cd…`.
- 24 h acceptance window: starts `2026-11-30T15:05Z` on this build. Do not
  restart the gateway, Postgres, or rebuild the notch during the window.

## Earlier state (2026-11-30 03:00 UTC)

- Branch `main` at `d90b79ed`; CI run `46375795755` is **fully green**
  (external suite, smoke, disposable PostgreSQL, UI, native notch, Docker,
  cross-platform). The external pin is `3478a63`; the undecided repo
  cancellation cleanup tests are explicitly quarantined in `QUARANTINE.md`.
- Speed pass: hidden reasoning is off for agent turns by default
  (`agent_thinking: false`), so routine coordinator/worker steps stop paying
  for thinking tokens. Measured coordinator replies dropped from 30-60 s to
  about 2-4 s; a file-writing worker completed in ~11 s. Set
  `agent_thinking: true` to restore deeper reasoning.
- Desktop policy: a live full grant now authorizes `resident_desktop_run` and
  `resident_desktop_press` without a card. `desktop_confirmation` is
  `auto` (default), `always`, or `never`; final external sends still always
  confirm. The notch queue still records one digest-bound authorization row
  per sequence under `authority=full_grant`.
- Loopback RPC has its own 1200/min budget (`MACHINA_LOCAL_RATE_LIMIT`); the
  notch's own polling was exhausting the shared 120/min device budget and
  showing 429s.
- Gmail end-to-end: Maki opened Chrome, composed to the operator's address with
  the prefill URL, and the message was sent and confirmed by Gmail. The final
  click initially failed because the expanded notch panel covered the Send
  coordinates; the panel now yields during delivery.
- Unbacked delegation guard: a tool-free answer that claims a queued worker
  without a `delegate` call gets one repair nudge (`agent_unbacked_delegation`)
  instead of being shown as real activity.
- Full local suite: 1542 passed, 9 skipped.
- QA sweep (2026-11-30): six UI defects found and fixed (composer focus, Talk
  pinning, in-surface confirmations, clear-history count, save-copy layering,
  worker-result labels). Evidence in `docs/qa/`. Installed app PID 18630,
  idle 0.0-0.7%, but the Mac locked before five visual retests.
- 24 h acceptance audit: artifact produced and advanced for real (calculator
  v1 -> variables v2), memories/authority/budgets honest, but only 2 of 7
  personal cycles completed. Three failed: one journal write was misclassified
  `security_settings` and asked for approval unattended; two overnight
  proposal calls returned no usable plan. Self-reflection is stale at 08:09.
  The window was not a clean unattended day (development restarts/TCC churn).
- Gateway: `python -m machina serve --host 127.0.0.1 --port 8000`, PID 39158.
- Notch: the UI polish agent is rebuilding/reinstalling
  `~/Applications/MachinaNotch.app`, so no notch process is running at this
  instant. The installed bundle and `notch/build/` copy share the stable
  designated requirement `identifier "com.machina.notch" and certificate root =
  H"4da464cd0efe5d5ab288f99cc539d9fb0cdadda1"`.
- Do not create a second Machina Notch bundle. One canonical path,
  `~/Applications/MachinaNotch.app`, installed with `ditto` from
  `notch/build/`; `main.swift` already activates an existing instance unless
  `MACHINA_NOTCH_ALLOW_MULTIPLE=1`.
- Operator says Accessibility and Screen Recording were enabled after the stale
  TCC entries were reset. Verify with a fresh app launch, which logs
  `[com.machina.notch:permissions] Screen Recording granted=… Accessibility
  granted=…`. Do not trust older log lines or another process's AXI trust.
- Resident: autonomy `full`, `pendingApprovals: 0`; worker rows reconciled.
  The 24 h acceptance clock restarts after this deploy because service restarts
  during the audit killed live turns.

## Done and committed

- `209a921a` — resident architecture: durable self-model, eight motivational
  drives, interest decay/correction, reflection kernel, initiative delivery,
  temporal presence, final mail confirmation, simulated multi-day acceptance
  harness.
- `9062e1de` — final `maki_complete` UI port: pages, nav, approvals, work/world/
  settings, real resident data.
- `d373fb56` — worker full-authority inheritance: durable `full` + live grant,
  full workers with copied grants, resumed workers upgraded, heartbeat no longer
  caps workers at `ask`.
- `b70c6e33` — stable local signing so TCC grants survive rebuilds.
- `898eb43f` .. `3569dae7` — motion spec, deep audit reports, and the
  P0/P1 fix wave (approval cancellation, notch-token self-grant, mobile scope
  bypass, OpenCLI SSRF, tool-result drops, unbounded joins, schema/index drift,
  usage answer loss, turn reconciliation).
- `c435b306` — native notch rebuilt around the three-level motion spec; legacy
  views and the NotchAgents notice removed.
- `7de0653e` — 388-line public README with 10 Mermaid diagrams and
  `docs/TECHNICAL.md` (363 lines).
- `c756ac78`, `6d9be8dd` — preflight keeps broker contextvar scope; skill read
  schema restored; external suite re-pinned to `9129a865`.

## In flight (do not duplicate)

- **Team mesh** — durable same-root worker room: team events table, roster,
  board, post/help, team context on every worker task, coordinator participation.
  Owns `machina/core/team_mesh.py`, `delegation_schema.sql`,
  `peer_message.py`, orchestrator/runtime hooks, focused tests. Security
  boundary: same root only; no cross-root, cross-fork, or unrelated sessions.
- **UI polish** — Now discoveries dedupe/hierarchy, Tasks clear-history pill and
  grouped finished rows, expanded notch emerging from the camera width with a
  curved shoulder, and camera-only click-to-expand. Owns `notch/`.
- **Uncommitted approval fix** — `machina/permissions/broker.py` adds
  `approval_turn()`; `machina/core/orchestrator.py` binds delegated cards to
  `worker-<child>` (preserving `operation-*` ids); `machina/resident/runtime.py`
  adds `reconcile_stale_delegations()`; `machina/api/app.py` calls it at startup.
  Tests: `tests/test_approval_turn_scope.py`, stale-delegation case in
  `tests/test_resident_delegation_authority.py`.

## The approval bug that made the Chrome worker disappear

The desktop worker `d5992ffc` requested `tool.resident_desktop_run` at
18:00:34Z; the card was cancelled in the same second. Delegated workers
inherited the parent turn id, so the parent's turn cleanup called
`cancel_turn_approvals(parent_turn_id)` and killed the worker's pending card.
The fix gives each worker its own turn binding and leaves workflow
`operation-*` ids intact. Startup reconciliation marks delegation rows whose
worker claim is gone/expired as `interrupted` instead of "running" forever.

## External suite (fully adapted; CI pending)

CI run `46338908351` failed 64 cases / 6,455 passed. The 41 unique node IDs were
triaged and fixed in `kiazh/Machina-DevTools`; all six groups now pass locally
with fresh disposable DBs and `MACHINA_HISTORY_SQL_TEST=1` (78 parametrized
cases). DevTools is at `9129a865d4dc053b16b4d97cbbcea11c8471c80c`, which CI now
pins.

Product fixes that came out of this pass: preflight runs in the caller task
under a bounded timeout so broker contextvars survive; explicit `skill_read`
parameter schema restored. Quarantine remains only for the three
background-worker lifecycle tests in `Machina-DevTools/QUARANTINE.md`
(`MACHINA_RUN_QUARANTINE=1` to run them). Do not raise the architecture
baseline or add compatibility exports to get green.

## Open issues

1. CI run `46343930181` must finish green; then rerun local smoke/DB gates on
   the merged tree.
2. Fresh app launch must log both TCC grants true. If Screen Recording still
   reads false, relaunch once more; macOS applies that grant only on relaunch.
3. Live desktop acceptance test (every UI surface, Talk send/reply, Tasks
   filters/clear history, Settings, Escape/back) and the Chrome/Gmail draft has
   not run yet. Final Send still requires explicit confirmation.
4. Team mesh backend is landed (`machina/core/team_mesh.py`, 16 tests); Tasks/
   task detail still needs the roster + board panel.
5. Desktop delivery must collapse the panel before a sequence runs, otherwise
   clicks under the panel hit the notch window and return `changed`. The UI
   agent is implementing this.
6. The 24 h acceptance run must be restarted and left untouched (no service or
   Postgres restarts) after fixing the life-cycle journal-write policy false
   positive and the truncated/invalid proposal retries. The current window is
   audited but not a clean unattended day.
7. `tests/test_questions.py::test_notch_question_resumes_only_its_delegated_worker`
   fails in combined runs because `resident.self_model.db` binds the first
   disposable database; passes in isolation. Needs a fixture that patches the
   self-model DB or a lazy DB binding.

## Next moves, in order

1. Land UI polish; relaunch exactly one canonical app; read the fresh
   permissions log and capture screenshots.
2. Land the mesh backend; wire team roster/board into Tasks and task detail;
   verify three siblings see each other and cannot reach another root.
3. Run the full desktop acceptance pass through Maki and the Chrome/Gmail
   draft. Report receipts, not claims.
4. Commit the approval-scope and reconciliation fixes with their tests.
5. Confirm CI green, rerun smoke/DB/ruff/bandit/architecture, update this file,
   and push.
6. Restart the 24 h clock and leave the runtime alone.

## Verification commands

```bash
cd /Users/shadow/machina

# Focused resident/worker/mobile checks
./.venv/bin/python -m pytest tests/test_resident_self.py tests/test_remote_mobile.py \
  tests/test_peer_message.py tests/test_opencli.py tests/test_resident_delegation_authority.py \
  tests/test_approval_turn_scope.py -q -p no:cacheprovider

# Smoke suite
./.venv/bin/python -m pytest tests -q -p no:cacheprovider

# Lint / format / architecture
./.venv/bin/python -m ruff check machina/ tools/ tests/ integrations/
./.venv/bin/python -m ruff format --check machina/ tools/ tests/ integrations/
./.venv/bin/python tools/architecture_report.py --check

# Security gate as CI runs it
./.venv/bin/bandit -r machina/ tools/ -ll -s B608

# UI
cd notch && swift build && cd .. && ./notch/bundle.sh
```

## Key files

- `machina/resident/self_model.py` — self-model, motivation, empty-companion
  start seed.
- `machina/resident/life.py` — personal cycles, artifact write marker, prompt
  rule, scheduling.
- `machina/resident/runtime.py` — coordinator authority, full-grant resolution,
  stale-delegation reconciliation.
- `machina/permissions/broker.py` — decision/execution split, approval turn
  binding.
- `machina/core/orchestrator.py` — worker creation/resume and approval scope.
- `machina/api/routes/mobile.py`, `machina/api/auth.py`,
  `machina/api/device_tokens.py`, `machina/core/turn_events.py` — remote/mobile.
- `machina/tools/opencli.py`, `docs/OPENCLI.md` — controlled logged-in browser.
- `notch/Sources/MachinaNotch/NotchView.swift`,
  `MakiSettingsView.swift`, `MakiHomeView.swift`, `MakiWorldPages.swift`,
  `MakiWorkPages.swift`, `IslandGeometry.swift`, `MakiLook.swift` — final UI.
- `docs/MAKI_AND_HARNESS_DONE.md` — acceptance target.
- `/tmp/devtools-check` — external-suite clone at the pinned revision.
