# Maki dexterity benchmarks

These are **real-cursor benchmarks**, not model or artwork demos. Each scenario
is a deterministic fixture that measures how reliably and quickly Maki's
desktop-control stack can operate a real pointer and keyboard end to end:

- target acquisition on real UI controls (small toolbar buttons, fields, radio
  labels, checkboxes, submit buttons, message rows),
- real pointer travel and click delivery through `MakiInput` (CGEvent-level),
- real keyboard input via the same helper,
- multi-step decision + action sequences completed on the first try,
- zero retries, zero model tokens, and server-verified final state,
- wall-clock throughput (`actions/s`, `ms/action`) and pass/fail receipts.

Playwright launches Chrome and reads DOM geometry / server state; it never
sends the measured inputs. Every click, key, and typed character goes through
Maki's real input helper, the same helper Maki Paint's `paint_batch` uses.

## Scenarios

| Scenario | What the real cursor has to do | Verified by |
| --- | --- | --- |
| `job` (`fixtures/job.html`) | Fill 6 contact fields on a realistic job application, open the resume picker and attach `Alex_Morgan_Resume_2027.pdf`, choose 3 radio answers, type a short answer, tick consent, submit. | Server-side submission matches `PROFILE` exactly and receipt (`NL-2027-0001`) matches the on-page confirmation. |
| `inbox` (`fixtures/inbox.html`) | Open and read all 10 messages in a fixture inbox, classify each from the visible triage rules (Recruiting → label + star; Finance → label + archive; Newsletter/promo → archive; everything else → read and keep), and apply the actions with the real cursor. | Server-side mailbox state: every message read, exact labels, stars, and folder for all 10 messages. |
| `dragon` / `castle` / `chess` (Maki Paint) | Paint the brush-only scenes in `maki/renderer/canvas.js` with real cursor drags/clicks; see `maki/README.md` and `HANDOFF.md` §4. | `[paint] finished variant=… actions=… helper_ms=…` trace + visual/canvas check (automated pixel verifier still open). |

The `job` and `inbox` fixtures use synthetic data (`example.test` / `.test`
addresses). Nothing is sent to a real employer or a real mailbox. This matches
the project acceptance rule in `docs/MAKI_AND_HARNESS_DONE.md`: verify on a
fixture or test account, confirm one submission and a receipt.

## Requirements (macOS)

- Google Chrome installed (`channel="chrome"`), visible desktop session
  (unlocked screen; the cursor must actually move).
- Playwright's Python package in the repo venv (`.venv/bin/python -c "import playwright"`).
- Maki's real input helper at `~/.machina/maki-bin/MakiInput` (built by Maki on
  demand, or compile it explicitly from this repo's Swift source):
  ```bash
  /usr/bin/swiftc -O -swift-version 5 \
    maki/native/macos/MakiInput.swift -o ~/.machina/maki-bin/MakiInput
  ```
  The benchmark uses the helper's persistent `--server` JSON-lines mode (added
  alongside this benchmark) so each action does not pay a process spawn. If
  the helper binary is old and does not answer `--server`, the runner fails
  clearly with a "rebuild MakiInput" message; pass `--one-shot` to compare the
  old spawn-per-action path.
- Accessibility permission for the terminal/helper (already granted on the
  Mac test machine; Maki Paint uses the same helper).

## Run

```bash
.venv/bin/python maki/bench/dexterity.py all --out ~/.machina/maki-bench
# or one scenario:
.venv/bin/python maki/bench/dexterity.py job --out /tmp/maki-bench
.venv/bin/python maki/bench/dexterity.py inbox --out /tmp/maki-bench
```

Options: `--helper PATH` (override helper binary), `--out DIR` (default
`~/.machina/maki-bench`), `--profile DIR` (persistent Chrome profile; default
is a fresh temp profile), `--keep-browser` (leave the window open for
inspection), `--one-shot` (spawn a fresh helper process per action instead of
the default persistent helper server).

Each run prints every real action live:

```
=== JOB BENCHMARK (real cursor, persistent-helper-server) ===
  [01] click click firstName               120.9 ms  (390.0, 346.5)
  [02] type  type firstName                 75.6 ms  4 chars
  ...
[job] PASS · 2.922 s · 21 actions · 14 clicks / 7 type / 0 keys · 7.19 actions/s · 0 model tokens · 0 retries
```

It writes per-scenario reports (`job.json`, `inbox.json`), a combined
`dexterity-<timestamp>.json`, and `results.jsonl` under `--out`, plus
screenshots: `job-form-filled.png`, `job-confirmation.png`,
`inbox-reading-e1.png`, `inbox-reading-e6.png`, `inbox-triage.png`, and
full-screen `*-screen.png` captures.

## Report fields

- `pass` / `first_try` — server receipt/mailbox state matches expectations;
  any wrong click, mis-typed value, or missing field fails the run.
- `retries` — always `0`; the runner aborts on the first failed action rather
  than retrying.
- `model_tokens` — always `0`; no model call is involved.
- `actions`, `clicks`, `types`, `keys` — real helper invocations in the run.
- `helper_ms` — sum of helper call durations; `wall_s` / `wall_ms` — first
  action to verified finish. `helper_mode` is `persistent-helper-server`
  (default) or `one-shot`.
- `ms_per_action`, `actions_per_s` — dexterity throughput.
- `action_log` — every real action with label, duration, and click coordinates.
- `receipt` (job) / `rule_counts` + `final_folder_counts` (inbox) — evidence.

## Verified live baseline on the Mac test machine (2026-12-25)

Recorded live run with screen video:

| Scenario | Result | Wall | Actions | Mix | Throughput | Tokens | Retries |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Job application | PASS · receipt `NL-2027-0001` | 2.92 s | 21 | 14 clicks / 7 type | 7.19 actions/s | 0 | 0 |
| Email triage | PASS · 10/10 messages | 1.69 s | 20 | 20 clicks | 11.86 actions/s | 0 | 0 |

Repeated-run ranges on the same machine:

- **Persistent helper server (default):** job 2.42–2.92 s (3/3 passes,
  7.2–8.7 actions/s); inbox 1.54–1.69 s (3/3 passes, 11.9–13.0 actions/s).
- **One-shot helper (spawn per action, `--one-shot`):** job 4.11–4.53 s (4/4
  passes, 4.6–5.1 actions/s); inbox 3.80–3.92 s (6/6 passes, 5.1–5.3
  actions/s). Replacing process-spawn-per-action with the persistent server
  cut wall time ~1.6x on the typing-heavy job and ~2.4x on inbox triage.

Evidence saved under `~/.machina/maki-bench/live/` (and `/tmp/maki-bench-final*`
during this session):

- `dexterity-live.mov` — 12.9 s screen recording with the real cursor visible
  over Chrome while the job form is filled/submitted and the inbox is triaged.
- `contact-sheet.jpg` — 1 s frames from that recording.
- `job-form-filled.png`, `job-confirmation.png`, `inbox-reading-e1.png`,
  `inbox-reading-e6.png`, `inbox-triage.png`, `*-screen.png` — Playwright page
  and full-screen captures from the passing run.
- `job.json`, `inbox.json`, `results.jsonl`, `dexterity-<timestamp>.json` —
  full metrics, per-action logs, receipts, and verified state.

Reliability bugs this benchmark caught and the fixes now in place:

1. **Dropped typed characters:** `MakiInput.sendText` posted synthetic unicode
   key events 1.5 ms apart; under a busy Chrome page `"Alex"` arrived as
   `"A"` and the job task failed. `sendText` now uses a ~5.8 ms down/up cadence
   (`600 µs` key-down hold + `5.2 ms` between key-ups); the job then passed
   every run (8/8 one-shot + persistent).
2. **Click before repaint:** clicking a freshly re-rendered row immediately
   after a server-state poll hit the pre-repaint layout (e.g. inbox `e3` did
   not open). `click_selector` now waits one animation frame before reading
   geometry/clicking; the inbox then passed 8/8 runs across both helper modes.
3. **Spawn cost per action:** one-shot helper calls cost ~140 ms each; the
   helper's new `--server` mode keeps one process alive, cutting per-click
   latency to ~30–40 ms. Batch/persistent native input is now the default
   dexterity path on macOS; the same principle is already how Maki Paint
   reaches 59–75 actions/s through `paint_batch`.

## Notes / limits

- **Persistent helper server is macOS-only today:** `native/macos/MakiInput.swift
  --server` handles `global_click`, `global_move`, `global_scroll`,
  `global_key`, `global_type` as JSON lines; the one-shot switch below it is
  unchanged, so Maki Paint and existing actions still work. On Windows,
  `native/windows/MakiInput.ps1` already has a `-Server` mode; port the
  Python `Cursor` to speak to that process and re-measure. The fixtures and
  fixture server are portable.
- **Fixture, not real account.** The real Chrome profile on the Mac is signed
  out of Gmail, and real applications must not be submitted to arbitrary
  employers. The fixtures model the same fields, controls, and triage
  decisions locally. A real-account run should use the operator's actual
  authorized profile/connector and explicit job target.
- **First-run browser window:** the script launches a fresh Chrome window at
  (160, 50), 1280×940 outer / 1280×853 content. The fixture pages fit that
  viewport with no scrolling. A fixed `--profile` may restore previous tabs or
  zoom; use the default fresh profile for benchmark comparability.
- **No native file picker:** resume selection uses an in-page picker modal
  instead of a macOS open panel. A real ATS file chooser is a separate desktop
  dexterity case worth adding next.
- Add new scenarios as local fixtures + a `run_*` function that uses
  `Cursor` for every measured input and verifies through server state.
