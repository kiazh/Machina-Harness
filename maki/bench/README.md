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
| `search` (`fixtures/search.html`) | Type `dinosaur offline game` into a fixture search engine, scan 8 distractors (dino park, museum, Mario tribute, FAQ, …), click the actual Dino Runner result. | Landed on `/games/dino` with title `Dino Runner`. |
| `calc` (`fixtures/task-calc.html`) | Click the on-screen keypad to compute `47 × 19 + 126 =` and press `=`. | Display `1019`, operator cleared, 11 real button presses. |
| `aim` (`fixtures/game-aim.html`) | Click 20 glowing targets in a 4×3 grid as they jump between seeded cells, zero timeouts. | Game state: 20 hits, 0 misses, avg/min/max reaction time. |
| `dino` (`fixtures/game-dino.html`) | Real Space presses timed from live gap state to jump 12 cacti in a row. | Game state: 12/12 cleared, 0 crashes. |
| `snake` (`fixtures/game-snake.html`) | Arrow-key BFS steering around the body to eat 20 apples without wall/self collision. | Game state: 20 apples, 0 deaths. |
| `breakout` (`fixtures/game-breakout.html`) | Stream real pointer moves to track the ball with the paddle and clear 6 bricks with one life. | Game state: 6/6 bricks, 0 misses; moves/actions/s. |
| `online-dino` | Type `dinosaur game online play` into real Bing, pick the `chromedino.com` result, focus the canvas, press Space to start and jump 8 cacti using live `Runner.instance_` obstacle positions. | Landed `https://chromedino.com/`; score digits reach **100** with `crashed=false`; live screenshots/JSON saved. |
| `online-snake` | Type `google snake` into real Bing, pick `www.google.com › fbx`, click Play, then autopilot the real canvas with `getImageData` white-eye centroid + border-staging/tail-reachability policy, queued turns (`Google Snake buffers 2 inputs`), and precise border-turn timing. Target **80 apples** (env `MAKI_SNAKE_TARGET` override). | **PASS at 20** live real-helper run: 20/20 apples, alive at target, 33.9 s in-game / 55.7 s wall, 60 actions (3 clicks + 57 keys), 0 tokens/retries; snapshot `~/.machina/maki-bench/online/google-snake/snake-20-playfield.png`. Best long live run reached **81 apples** in 218.8 s (378 turns, 0 slips) before a tracking/collision error; JSON `snake-81-best-live.json`. |
| `online-run3` | Type `run 3 coolmath games` into real Bing, open the Coolmath Run 3 page, wait out the pre-roll ad overlay (noting/blocking ad frames), wait until the `iframe#html5game` is uncovered and the OpenFL canvas is ready, click Play in the iframe, send 12 real movement/jump keys. | Iframe rect + OpenFL canvas found; PNG hashes change after Play and again after keys; menu/playing screenshots saved. Network-dependent (slow, 60–100 s due ads). |
| `dragon` / `castle` / `chess` (Maki Paint) | Paint the brush-only scenes in `maki/renderer/canvas.js` with real cursor drags/clicks; see `maki/README.md` and `HANDOFF.md` §4. | `[paint] finished variant=… actions=… helper_ms=…` trace + visual/canvas check (automated pixel verifier still open). |

The `job` and `inbox` fixtures use synthetic data (`example.test` / `.test`
addresses). Nothing is sent to a real employer or a real mailbox. This matches
the project acceptance rule in `docs/MAKI_AND_HARNESS_DONE.md`: verify on a
fixture or test account, confirm one submission and a receipt.

## Universal live-app benchmark (any installed app)

`maki/bench/live_apps.py` is the app-agnostic layer. It drives real macOS apps
through the same `agent-desktop` accessibility backend Maki's `computer` tool
uses, with no per-app code path and no hardcoded contacts or button maps in the
runner. A task is an ordered JSON spec; every control selector resolves against
a fresh snapshot before acting, and the run passes only after a fresh snapshot
or window check verifies the postcondition. Runs default to headed real control
(`--headed` is passed to `agent-desktop`); `--headless` is available for
semantic-only checks.

```bash
# Inventory running apps and every installed macOS app bundle
.venv/bin/python maki/bench/live_apps.py list --installed --json

# Inspect any app's live accessibility tree and write a starter spec
.venv/bin/python maki/bench/live_apps.py inspect --app com.apple.TextEdit \
  --spec-out /tmp/textedit-task.json

# Universal no-side-effect smoke task: works for any app name or bundle ID
.venv/bin/python maki/bench/live_apps.py smoke --app com.hnc.Discord

# Run an arbitrary JSON task spec (selectors, controls, verification)
.venv/bin/python maki/bench/live_apps.py spec --spec /tmp/task.json --var who=world

# Built-in real-input tasks
.venv/bin/python maki/bench/live_apps.py calculator --expression "47*19+126"
.venv/bin/python maki/bench/live_apps.py message --contact Alex --text "hi"
```

The spec vocabulary covers `launch`, `click`, `double_click`, `right_click`,
`focus`, `type`, `set_value`, `clear`, `select`, `toggle`, `check`, `uncheck`,
`scroll`, `scroll_to`, `expand`, `collapse`, `press`, `wait_for`, `wait_gone`,
`wait_text`, `verify_text`, `verify_value`, `assert_window`, `assert_controls`,
`wait`, `noop`, and `screenshot`. Selectors accept `role`, `name`,
`name_contains`, `name_regex`, `value`, `value_contains`, `value_regex`,
`clickable`, `actionable`, `enabled`, and `index`. Text fields support
`{{var}}`, `{{env:NAME}}`, `{{uuid}}`, and `{{timestamp}}`. Reports include
per-action latency, per-step witnesses, the resolved app, wall time, zero-token
and zero-retry fields, and screenshots.

Verified live on 2026-12-27 (real headed app control, zero tokens, zero retries):

| Task | Result | Wall | Receipt |
| --- | --- | ---: | --- |
| Calculator `47*19+126` | PASS | 5.27 s | display verified `1,019`; 25 actions, 12 fresh snapshots |
| Messages (real contact) | PASS | 9.18 s | bubble verified in fresh full snapshot; 10 actions |
| Discord open DM conversation | PASS | 2.16 s | window title verified `@<contact> - Discord`; 6 actions |
| Discord send real DM | PASS | 2.22 s | sent text verified in fresh full snapshot; 9 actions |
| Smoke: Messages / Discord | PASS | 2.11 s / 7.38 s | window + controls verified, screenshots written |
| Installed catalog | PASS | — | 100 app bundles enumerated with bundle IDs and paths |

### Speed pass (2.10.24)

Headed live-app specs now combine accessibility bounds with Maki's persistent
`MakiInput --server` helper instead of paying a fresh `agent-desktop` click/type/
key round trip for every action:

- snapshots request `--include-bounds` (no extra latency) and physical clicks,
  focus, typing, and key presses go through the persistent helper (~20–60 ms
  each versus ~200–450 ms per ref action);
- `"reuse_snapshot": true` lets consecutive steps on an unchanged layout reuse
  the last control snapshot (the Calculator keypad does this; fresh `wait`,
  `verify`, and window checks still run);
- `smoke` reuses an already-running app window, uses a skeleton snapshot for
  its control check, and captures a window PNG through `screencapture -l`
  (~30 ms instead of ~0.5 s);
- `message` resolves the composer and baseline count in one full snapshot and
  uses physical contact → composer → type → Return, with verification through
  one fresh full snapshot.

Live measurements on the Mac test machine after the fast path landed (control
wall excludes the evidence screenshot; totals in parentheses):

| Task | Old (2.10.22) | New (2.10.24+) | Reduction |
| --- | ---: | ---: | ---: |
| Calculator `47*19+126` (launch, snapshot, clear, 11 clicks, verify) | 5.27 s | **1.03 s** (1.14 s) | **5.1× faster** |
| Universal smoke — Messages (skeleton snapshot + verify) | 2.11 s | **0.944 s** (1.11 s) | **55% faster** |
| Universal smoke — Discord | 7.38 s | **0.312 s** (0.57 s) | **95.8% faster** |

The same fast path is exercised for clicks, typing, key presses, cached
snapshots, frontmost detection, and skeleton smoke checks in
`tests/test_fast_input.py`; without the helper the runner falls back to
`agent-desktop` transparently.

Reports and screenshots live under `~/.machina/maki-bench/live-apps/`. The
benchmark is deliberately spec-driven: adding another app means writing a JSON
task, not editing the runner. The Maki `computer` tool exposes the matching
generic native-app vocabulary (`list_apps`, `list_windows`, `launch`,
`observe`, `locate`, `click`, `double_click`, `focus`, `type`, `set_value`,
`press`, `select`, `check`, `uncheck`, `scroll`) with `headed=true` when a
visible app needs foreground focus; `observe` lists actionable refs and `read`
includes full static text/values for verification. End to end through the real
resident coordinator → worker → `computer` path, the prompt “open the calculator
app, make it show 12 times 12, read the display to confirm, and tell me the
result” completed with the verified reply “Calculator's open and reads
12 × 12 = 144.” on 2026-12-27.

## Black-box real-world resident benchmark

`maki/bench/blackbox.py` exercises the complete user-facing path: plain
language prompt → resident coordinator → worker → `computer` tool → real app or
private browser. Prompts contain no selectors, refs, coordinates, or control
locations; the runtime discovers everything against live state. The 63-task
catalog covers Calculator arithmetic, native macOS dialogs and permission
prompts, System Settings appearance reading, Finder navigation and counting,
Discord message reading, real public web pages in the private browser,
cookie/consent banner accept/reject prompts, file create/move/copy/delete
operations, a real PDF download, natural-language site search, in-app searches
in Maps and Weather, and opening real installed apps.

```bash
# List tasks without running them
.venv/bin/python -m maki.bench.blackbox --list

# Start a fresh private-browser profile for cookie fixtures
rm -rf /tmp/maki-bench-profile
MACHINA_PRIVATE_BROWSER_PROFILE=/tmp/maki-bench-profile \
  ~/.machina/package-install/2.10.22/.venv/bin/machina service restart

# Run the full suite (back up + clear resident chat once, then keep it intact)
.venv/bin/python -m maki.bench.blackbox \
  --private-profile /tmp/maki-bench-profile --out-dir ~/.machina/maki-bench

# Quick subset (two tasks per category)
.venv/bin/python -m maki.bench.blackbox \
  --categories calculator,dialog,browser_read,cookie --max-per-category 2 --keep-chat
```

Pass/fail comes from external evidence (Calculator display, osascript dialog
return value, Finder window status text, visible app windows, page-title facts,
actual files and downloaded PDF bytes, Maps/Weather window text, or browser
prompt receipts plus cookie-store deltas), never from trusting the assistant's
prose alone. Each task record logs end-to-end latency, whether a
worker was delegated, worker tool-call/error counts, the final reply, and
evidence. Reports are written as timestamped JSON and Markdown under
`~/.machina/maki-bench/`, with `latest.json` pointing at the newest run.

Notes:

- Run with the screen unlocked and `caffeinate -d -i -u` active; locked screens
  hide native dialog accessibility.
- Native dialog fixtures are real `osascript display dialog` prompts started by
  the runner; they clean up if a task times out.
- Desktop workers use fresh context per task (no cross-task worker reuse), so a
  worker cannot answer from an earlier transcript.
- Browser tasks use Machina's private browser only; no normal Chrome profile or
  cookies are touched.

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

## Games, search, and online live-play results (2026-12-25)

Local deterministic fixtures (all pass live with persistent helper, 0 model tokens/retries):

| Scenario | Result | Wall | Actions |
| --- | --- | --- | --- |
| `search` | PASS · 8 results scanned, picked Dino Runner → `/games/dino` | 1.75 s | 4 (3 clicks, 1 type) |
| `calc` | PASS · `47 × 19 + 126 = 1019` | 0.97 s | 11 clicks (11.3/s) |
| `aim` | PASS · 20/20 targets, 0 misses | 2.58 s | 21 clicks (8.14/s) |
| `dino` | PASS · **12/12 cacti**, 0 crashes, 12 jumps | 10.95 s | 13 (1 click, 12 keys) |
| `snake` | PASS · **20/20 apples**, 0 deaths, 346 ticks, 45 turns | 29.88 s | 46 (1 click, 45 keys) |
| `breakout` | PASS · 6/6 bricks, 8 paddle hits, 0 misses | 17.72 s | 1537 (1 click, 1536 real moves; 86.7 actions/s) |

Online live websites (real Bing results, real game sites, network-dependent):

| Scenario | Result | Wall | Notes |
| --- | --- | --- | --- |
| `online-dino` | **PASS** · Bing `dinosaur game online play` → picked `Dinosaur Game — Chrome Dino T-Rex Run Online (chromedino.com)` → focused canvas, Space to start, **8 timed jumps**, **score 100**, no crash | 33.5 s | `~/.machina/maki-bench/online/dino/`; state read from `Runner.instance_` (`horizon.obstacles`, `tRex`, `distanceMeter.digits`). First jump cadence ~4 s, then roughly every 1 s. |
| `online-snake` | **PASS** · Bing `google snake` → picked `Google (https://www.google.com › fbx)` → Google Snake at `https://www.google.com/fbx?fbx=snake_arcade` → clicked Play, steered right, **score 1** while still in-board | 22.7–23.5 s | Bing results vary per request; picker requires `www.google.com` + `fbx` in the cite and forces `target=_self` so real-cursor clicking navigates in-tab. Live recording: `~/.machina/maki-bench/online/google-snake/google-snake-live.mov` (30 s, cursor visible), `contact-sheet.jpg`, `online-snake-result.png`. |
| `online-run3` | **PASS** · Bing `run 3 coolmath games` → picked Coolmath `Run 3 - Play Online at Coolmath Games` → waited out pre-roll ad overlay → clicked Play inside the game iframe → sent 12 real keys (Space/Left/Right/Down) | 65–99 s | Coolmath plays a 15–60 s ad before uncovering `iframe#html5game`; pass requires the OpenFL canvas frame (`#openfl-content canvas`) and `elementFromPoint` at iframe center returning the game iframe (ad iframe gone). Screenshots: `online-run3-menu.png` (Run 3 title/Play screen) and `online-run3-playing.png` (blue tunnel gameplay); results in `~/.machina/maki-bench/online/run3/`. |

Online caveats:

- **Bing, not Google Search:** Google search from automation hits `/sorry` CAPTCHA; Bing works. Queries can return varying result sets/empty skeleton anchors for a moment, so the runner waits for non-empty titles before matching.
- **Ad/cookie handling:** `dismiss_blockers` finds visible leaf elements whose own text is `OK`, `Accept`, `Accept all`, `Close`, etc. and clicks them with the real cursor. Coolmath's pre-roll ad is a timed overlay (not dismissible without paying for Premium); the runner waits until it is uncovered rather than bypassing it, and skips the paid "Skip All Ads" button.
- **Chrome Singleton lock incident (fixed):** killing the raw Chrome instance used for a Gmail test left `~/Library/Application Support/Google/Chrome/SingletonLock -> …-39400` pointing at a dead PID, and an old headless Playwright Chrome stayed alive. Normal Chrome then appeared not to open. Fix: `pkill -f '[G]oogle Chrome'`, delete `SingletonLock/SingletonSocket/SingletonCookie`, then launch Chrome normally. Also quit/close normal Chrome before running benchmarks so real cursor clicks/keys cannot land in the wrong Chrome window.
- **Mac typing into Bing:** Bing's search input ignored synthetic unicode `global_type` events; the runner focuses `#sb_form_q` and uses real Cmd+V paste (clipboard saved/restored) and waits for the value to match.
- `online-run3` and `online-snake` inspect only public pages; no credentials/sign-ins; the fixture search index remains for deterministic offline runs.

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
