# Machina + Maki handoff

Written 2026-12-25 at the end of the macOS work block, before moving to Windows.
This is the document to read first; it is meant to give a fresh model working
knowledge of the project, what is already done, what is verified, and what is
still open.

## 0. Start here

- **Repository:** `https://github.com/kiazh/Machina-Harness.git`, branch `main`.
- **Current Mac checkout:** `/private/var/folders/sk/y8w9dwmd4lnc2yvygqqxd4xw0000gn/T/opencode/machina-src` (a temp path; on Windows use a normal checkout).
- **Version:** `2.10.20` everywhere (`pyproject.toml`, `maki/Cargo.toml`, `maki/tauri.conf.json`, `ui/package.json`).
- **Latest feature commits:**
  - `e21c5802` — Add live job and inbox dexterity benchmarks with persistent macOS helper
  - `814817c5` — Add brush-only emerald dragon scene to Maki Paint
  - `08c4487b` — Add Antigravity harness interop, MCP registration, and ACP discovery
  - `1abf650a` — Add live cursor feedback during Maki Paint jobs
  - Earlier: `7bb181ea` (brush-only 3D castle), `5af1936c` (deterministic reply placement + Maki Paint chess), `92277f62`, `f9923135`, `f296e799` (Rust/Tauri rewrite).
- **Working tree:** clean after this file is committed. Everything is pushed to `origin/main`.
- **Mac helper:** `~/.machina/maki-bin/MakiInput` was recompiled from `maki/native/macos/MakiInput.swift` (paced typing + persistent `--server` JSON-lines mode for `global_click`/`global_move`/`global_scroll`/`global_key`/`global_type`; one-shot mode and `paint_batch` unchanged). Maki auto-rebuilds the helper when the Swift source is newer, but compile it explicitly after helper edits:
  `/usr/bin/swiftc -O -swift-version 5 maki/native/macos/MakiInput.swift -o ~/.machina/maki-bin/MakiInput`.
- **Live dexterity benchmark evidence (2026-12-25):** job application PASS in 2.92 s (21 actions) and inbox triage PASS in 1.69 s (20 clicks) with zero model tokens/retries; full recording and reports are under `~/.machina/maki-bench/live/` (`dexterity-live.mov`, `contact-sheet.jpg`, PNGs, JSON). Details in §4b.
- **Mac release binary:** `maki/target/release/maki` was rebuilt after the dragon commit, tested live (dragon painted), and left running (launcher + app in the background; check `pgrep -fl 'target/release/maki'`). Release builds have no dev control endpoint; only debug builds do.
- **Next machine:** Windows. Nothing in the Rust/Tauri app has been compiled or run on Windows yet; the Python Machina test suite has only run on macOS.

- **Maki Paint chess, castle, and dragon scenes are real-cursor dexterity
  benchmarks, not art features.** They exist to measure the desktop-control
  stack end-to-end: toolbar target acquisition, real pointer travel, real
  clicks/drags, swatch/size changes, freehand stroke fidelity, coalescing
  resistance, endpoint commits, long action sequences without dropped strokes
  or stray marks, first-try completion, zero retries, zero model tokens, and
  wall-clock throughput versus a human painting the same fixture by hand.
  Treat the picture only as the fixture output; the scored product is the
  cursor execution. Current measured throughput (helper time):
  - Chess 3D: 257 actions / ~3.97 s ≈ 65 actions/s (15.4 ms/action)
  - Chess 2D: 230 actions / ~3.56 s ≈ 65 actions/s (15.5 ms/action)
  - Castle: 390 actions / ~5.20 s ≈ 75 actions/s (13.3 ms/action)
  - Dragon: 294 actions / ~5.02 s ≈ 59 actions/s (17.1 ms/action; latest release 5015 ms)
  Pass/fail should become mechanical: expected action and stroke count
  executed, no dropped/stray strokes, deterministic pixel/coverage match
  against the preview truth, zero retries, zero model calls, plus repeated
  trials and a recorded human baseline. Today completion is verified visually
  plus by trace counts; the automated fidelity check is still open (see §8).

### What Maki is

Maki is the desktop companion for Machina, now a native Rust/Tauri v2 app (no
Node/Electron runtime). It keeps Machina's backend, auto-update, version
`2.10.20`, notch identity, voice shortcut, on-screen replies, and real desktop
control. Maki talks only to the local Machina gateway (`http://127.0.0.1:8000`)
with the notch token in `~/.machina/notch.token` (or `MACHINA_NOTCH_TOKEN`);
`MACHINA_GATEWAY_URL` and `MACHINA_HOME` override gateway URL and state dir.

### Non-negotiable product requirements

- **One-request execution:** when the user asks Maki to draw or do something,
  do exactly that request. No retries, no asking the user to adjust, no scope
  creep, no follow-up unless information is truly missing. Pick the right tool
  (local command, MCP server, browser, CLI, desktop input) and finish on the
  first try. Be faster than the user could do it by hand.
- **Maki Paint is brush/ordinary-tool only for organic scenes:** castle and
  dragon use only Clear + Brush + color + size clicks. No stamps, no text tool,
  no pasted images, no Rect/Line/Oval/Fill shape calls. Chess boards do use
  paint tools (Rect/Line/Fill/Oval) and are 3D by default, 2D/flat only when
  the wording asks for it.
- **The real system cursor must visibly drive desktop and paint actions.** Never
  fake a pointer, never hide the cursor, never replace it with an overlay
  drawing. Users must see it move, click controls, drag strokes, and see live
  feedback (pressed buttons/swatches, live stroke status).
- **Visual identity:** Volt theme, solid eyes that never blink, fixed-geometry
  notch/presence window (never moves or resizes on hover/collapse), compact
  bar, deterministic reply placement in a quiet readable screen region.
- **Open performance ask:** “do anything possible to decrease tokens and
  increase speed 10x.” Instant local commands and paint plans already bypass
  the model, but a systematic token/latency reduction pass has not been done.
  See §8.

---

## 1. Repository map

| Path | What it is |
| --- | --- |
| `machina/` | Python backend: gateway/RPC features, core runtime, providers, MCP server/client, interop harness registry, self-model, context/memory, CLI. |
| `maki/` | Rust/Tauri v2 desktop companion: macOS + Windows targets, renderer HTML/CSS/JS, native mouse/keyboard/voice helpers, Maki Paint. |
| `maki/bench/` | Real-cursor dexterity benchmark suite beyond Paint: fixture HTTP server, job-application form and inbox-triage HTML fixtures, Playwright+`MakiInput` runner, screenshots/metrics (`dexterity.py`), `README.md`. Tests in `tests/test_maki_dexterity_bench.py`. |
| `ui/` | TypeScript terminal UI built on `@earendil-works/pi-tui` (uses the gateway over JSON-RPC stdio). Also has `/interop` harness commands. |
| `docs/` | Project docs; `docs/SELF_MODEL.md` is generated (see below), other docs are hand-maintained. |
| `tests/` | Python pytest suite (large). `ui/test/` holds Node test-runner tests for the TUI. |
| `tools/` | Utility scripts, including `tools/render_self_model.py`. |
| `assets/`, `scripts/`, `install.sh`, `install.ps1`, ... | Packaging/install/update scripts. |

Key docs: `maki/README.md` (Maki architecture, features, benchmark notes; up to
date through dragon/cursor feedback), `docs/META_HARNESS.md`,
`docs/TECHNICAL.md`, `docs/MCP.md`, `docs/SELF_MODEL.md`.

---

## 2. Antigravity harness integration (just completed)

### What “the fleet harnesses MCP thing” is in code

The external-agent harness feature is driven by one registry in
`machina/interop.py` (`PLATFORMS`), and every surface fans out from it:

- **CLI:** `machina harnesses status|enable|disable|setup|run` and alias
  `machina interop ...` (`machina/cli/interop.py`).
- **Gateway RPC:** `interop.status`, `interop.list`, `interop.enable`,
  `interop.disable`, `interop.run` (`machina/gateway/features/interop.py`).
- **Fleet overview:** `fleet.overview` / `_interop_harness_rows()` in
  `machina/gateway/features/control_plane.py` reads `interop.detect_cached()`
  plus `supported_runs()`, so new `PLATFORMS` entries appear in Fleet
  automatically with `runSupported` / `runHint`.
- **TUI Fleet page:** merges `interop.list` rows, `fleet.overview` agents, ACP
  discovery, and background jobs (`ui/src/harnesses.ts`,
  `ui/src/components/FleetPanel.ts`).
- **Meta-harness router:** `machina/core/meta_harness.py` has `_EXTERNAL_KEYS`
  and `_BASE_EXTERNAL_CARDS`; availability comes from
  `interop.state_summary()` and `interop.supported_runs()`.
- **Harness capability inventory:** `machina/core/harness_inventory.py`.
- **ACP client discovery:** `machina/acp_client.py` `KNOWN_ACP_AGENTS`.
- **Self-model / prompts:** `machina/core/self_model.py`; its human-readable
  output is generated into `docs/SELF_MODEL.md`.

### What was added for Antigravity

Google Antigravity's CLI is `agy` (binary also installed as `~/.local/bin/agy`
on this Mac; tested with **1.5.25**).

`machina/interop.py`:

- New `PLATFORMS["antigravity"]`:
  - `label="Antigravity"`, binary `agy`, `--version`, list args `mcp list`
  - `supports_scopes=("global",)` — `agy mcp add` only writes the user-global
    config; a `scope="project"` request is clamped to `global` with the note
    `Antigravity registers user-level only (no project scope); using global scope`.
  - `remove_args=("mcp", "remove", "machina")`
  - No `env_passthrough`, no `auth_args`.
- Config file evidence: `_antigravity_global_config()` →
  `~/.gemini/config/mcp_config.json` (uses `Path.home()`, so `HOME` isolation
  works in tests). `_config_files` returns `{"global": ...}`.
- Registration argv: `[binary, "mcp", "add", "machina", *server_command()]`,
  i.e. `agy mcp add machina <sys.executable> -m machina.mcp_server`. `agy mcp
  add` is an upsert and stores:
  ```json
  {"mcpServers": {"machina": {"command": "<python>", "args": ["-m", "machina.mcp_server"], "disabled": false}}}
  ```
- Removal argv: `agy mcp remove machina` (writes `{"mcpServers": {}}`; returns
  exit 1 and `Error: MCP server "machina" not found` if absent, which the
  generic already-absent path handles before spawning).
- Listing parser: `_parse_antigravity_listing()`:
  - Real output with an entry:
    ```
    NAME     TYPE   STATUS   COMMAND/URL
    machina  stdio  enabled  /usr/bin/python3 -m machina.mcp_server
    ```
    → `[("machina", "enabled")]`.
  - Empty output: `No MCP servers configured.` → `[]`.
- `_registered_in_file` treats `antigravity` and `claude` the same: parse JSON,
  require top-level `mcpServers` dict containing `"machina"`.

Other Python changes:

- `machina/core/meta_harness.py`: added `"antigravity"` to `_EXTERNAL_KEYS` and
  added a curated `HarnessCard` with `run_supported=False`. Because
  `run_supported` is false, `card.available` is false and `route_prompt()` will
  **never route a task to Antigravity** until a headless adapter exists. Keep
  this honest: there is no `RUN_PLATFORMS` entry and `supported_runs()` does
  not include Antigravity.
- `machina/core/harness_inventory.py`: `_probe()` maps binary names `agy` /
  `antigravity` to key `antigravity`; `_antigravity_features()` probes
  `agy mcp list` and fills `profile.mcp_servers`.
- `machina/acp_client.py`: `KNOWN_ACP_AGENTS` now includes
  `("antigravity", ("agy", "acp"), "google")`. Discovery (`discover_acp_agents`)
  and `resolve_agent_spec("antigravity")` work; `agy acp` is Antigravity CLI's
  stdio Agent Client Protocol server. The ACP handshake itself was not
  live-tested (only discovery/argv/spec resolution).
- CLI text/docs: `machina/cli/interop.py`, `machina/cli/maintenance.py`,
  `machina/core/self_model.py` (then regenerated `docs/SELF_MODEL.md`),
  `docs/META_HARNESS.md`, `docs/MCP.md`, `docs/TECHNICAL.md`.
- UI: `ui/src/features/interop.ts` `/interop` autocomplete/labels now list
  Claude Code and Antigravity too (Claude was previously missing there), and
  `ui/src/harnesses.ts` has `KEY_LABELS.antigravity = "Antigravity"`. The Fleet
  panel/page is data-driven. UI tests were updated but see §7 about the broken
  local `ui/node_modules`.

### Verified Antigravity behavior

- `tests/test_antigravity_interop.py` (11 tests, all pass):
  spec/argv/scopes/config evidence, list parsing, missing-binary no-spawn,
  live detection (version/list/running), config fallback detection, dry-run,
  enable → idempotent second enable → state summary → disable → already-absent,
  unverified failure path, Fleet row + meta card + ACP discovery, inventory
  probe, gateway `interop.list` shape, and a real-CLI roundtrip that is skipped
  when `agy` is not on PATH.
- Real CLI roundtrip was run against `agy 1.5.25` with `HOME` isolated to a
  temp directory: detect (installed, not registered) → `enable` → config has
  `machina` → second `enable` is a no-op (`changed=False`) → detect shows
  registered (`global`) → `disable` → config empty → detect not registered.
- Live checks:
  - `machina harnesses status` prints **External agent harnesses (5)** and shows
    `Antigravity` with its enable hint.
  - `_interop_harness_rows()` returns an `antigravity` row with
    `runSupported: False`, `runHint: None`.
- Safety: always set `HOME` (and `MACHINA_INTEROP_STATE_FILE`) to a temp dir
  when testing real `agy`; `GEMINI_HOME` does **not** redirect config in
  1.5.25, `HOME` does. A workspace `.agents/mcp_config.json` was not read by
  `agy mcp list` in 1.5.25, so only the global config is tracked. The real
  `~/.gemini/config/mcp_config.json` on the Mac was restored to its original
  empty state (0 bytes) after probing.

### Adding another harness later (checklist)

1. Add a `PlatformSpec` in `machina/interop.py` `PLATFORMS`.
2. Add branches in `_config_files`, `add_argv`, `_parse_listing` (if custom),
   `_registered_in_file` (if custom config shape). `remove_argv` comes from
   `remove_args`; `_effective_scope` clamps unsupported scopes automatically.
3. Add to `meta_harness._EXTERNAL_KEYS` and `_BASE_EXTERNAL_CARDS`; only set
   `run_supported=True` and add a `RUN_PLATFORMS` + literal prompt invocation
   (see `_literal_prompt_invocation` in `interop.py`) when a real headless run
   path is implemented and tested.
4. Add inventory feature probing (`harness_inventory._discover_one` + `_probe`
   name mapping).
5. Add ACP entry to `acp_client.KNOWN_ACP_AGENTS` if the CLI speaks ACP.
6. Update CLI help strings, `self_model.py`, regenerate `docs/SELF_MODEL.md`,
   and UI `/interop` labels/completions.
7. Add unit tests in the style of `tests/test_antigravity_interop.py`; keep
   real-CLI tests `skipif(shutil.which(...) is None)` and HOME-isolated.

---

## 3. Maki desktop architecture (Rust/Tauri v2)

Read `maki/README.md` too; this section highlights the moving parts and the
things that are easy to break.

### Modules (`maki/src/`)

- `main.rs`: resolves `source_root` and `~/.machina`, builds tray + windows,
  registers global shortcuts (`CmdOrCtrl+Shift+Space` toggles panel,
  `CmdOrCtrl+Shift+M` toggles voice), sets up Tauri commands and poller.
- `windows.rs`: presence/overlay/paint window lifecycle, monitor geometry,
  `shell_metrics` (macOS hardware notch metrics; Windows compact `148×34`,
  radius 17, 7px top gap, 48px surface top, 177px bar height), deterministic
  `emit_shell`/`emit_snapshot`, `allow_window_over_notch` (macOS AppKit
  override so windows can sit above the menu bar; raises to screen-saver level
  and joins all Spaces), `release_key` (releases stuck modifier/key state).
  Presence window is click-through outside the active pointer region; during an
  instant paint job `instant_busy` forces the whole presence window
  click-through so its bar cannot intercept strokes.
- `state.rs`: `AppState`/`Core` in-memory state, settings persistence,
  compact/full `snapshot_json` for the renderer, `mark_hot`/hot windows.
- `gateway.rs`: loopback-only std `TcpStream` HTTP/RPC client, token refresh
  per call (reads `~/.machina/notch.token`), handles chunked responses, calls
  `machina service start` recovery.
- `turns.rs`: prompt submission and reply lifecycle.
  - `submit_prompt`: trims; if not starting with `/` calls
    `instant::try_run` first and returns if handled; otherwise queues/starts
    `start_turn`.
  - `run_turn`: fetches `session.history` (limit 40) for known assistant ids,
    adds a screenshot only when `mentions_screen(text)` matches, POSTs
    `resident.prompt` with `sessionId`, `text`, `clientRequestId` (UUID v4),
    optional `images`; polls `resident.reply` (first wait 70ms, then every
    110ms, up to 1400 attempts) and falls back to `session.history` lookup
    every third attempt when needed; publishes reply via overlay placement and
    snapshot; notifies if panel closed and notifications on.
  - `stop_current`: cancel via `resident.prompt.cancel`, stops desktop work.
  - Busy replies re-queue the prompt once (`busy_retry_text`), other failures
    show a friendly message.
- `instant.rs`: deterministic local command parser + executor (no model
  network call): `open`, `click`/`double click`/`right click`/`click X Y`,
  `type`, `scroll`, `press`, `zoom`, `undo`, tabs, well-known site names, and
  paint trigger phrases. `try_run` routes paint variants before/around open:
  - `Instant::ChessBoard { variant: "3d" | "2d" }` (explicit 2D/flat wording
    required for 2D; typo-tolerant)
  - `Instant::CastlePaint` (`"castle3d"`, typo-tolerant; no shapes)
  - `Instant::DragonPaint` (`"dragon"`; added `dragon_request()` checking a
    draw/make/create/sketch/paint/put verb plus tokens starting with `dragon`,
    `dragn`, `draggon`, `dargon`; note `draw` excludes `drawing`).
  - Paint variants return `Drew the chess board.` / `Drew the castle.` /
    `Drew the dragon.` and call `canvas::show_and_draw` + placement prefetch +
    fallback snapshots; tests live at the bottom of `instant.rs`.
- `canvas.rs` + `renderer/canvas.{html,css,js}`: persistent **Maki Paint**
  window and live cursor driver. Details in §4.
- `poller.rs`: single loop (16ms tick base):
  - voice tick every 80ms; pointer hover forward every 16ms (emits
    `maki:pointer`, polls hover).
  - `resident.status` (includeApprovals/includeQuestions): disconnected 2500ms,
    hot 650ms, panel 3200ms, idle 6000ms. Auto-approves pending resident
    approvals and records question events.
  - `resident.events` limit 50: disconnected 3000ms, hot 300ms, panel 2800ms,
    idle 7000ms. Keeps bounded seen-event set.
  - Knowledge refresh every 60s only while live.
  - While hot: prefetch placement screen grid if a local turn is in flight,
    followups, desktop pending; process prompt queue always when live.
- `desktop.rs`: executes resident desktop actions (claim → per-step active
  check → overlay pointer → native helper calls → finish); polls desktop
  pending only in hot windows.
- `placement.rs`: deterministic on-screen reply placement. Captures the screen
  as an uncompressed BMP on macOS (PNG fallback) every ~0.15–0.35s when needed,
  downsamples to a 128×80 grid, scores candidate rectangles for low
  detail/clutter, dark uniform tone, and distance from cursor/notch/command bar/
  Dock/taskbar; emits `anchorX`/`anchorY`/`maxWidth`. No model call/tokens.
  `open` replies wait at most ~280ms for a fresh grid, else use latest.
- `native.rs`: native helper boundary. macOS: CGEvent/input helper
  `native/macos/MakiInput.swift` compiled on demand to
  `~/.machina/maki-bin/MakiInput` with
  `/usr/bin/swiftc -O -swift-version 5` (auto rebuild when source mtime is newer
  than binary; manual command if in doubt). Windows: persistent PowerShell
  server `native/windows/MakiInput.ps1 -Server` over stdin/stdout JSON lines
  with a one-shot fallback; voice helper `native/windows/MakiVoice.ps1`
  (System.Speech). Also screen capture, permissions, notifications, launch at
  login (registry `HKCU\...\Run` on Windows).
- `voice.rs`: voice shortcut state machine around `MakiVoice.app` (macOS,
  on-device `SFSpeechRecognizer`) or `MakiVoice.ps1` (Windows). Shortcut
  `⌘⇧M` / `Ctrl+Shift+M`; Esc/silence/second press stops.
- `actions.rs`: Tauri command surface (`maki_invoke` etc., including
  `maki:canvas-ready` handling).
- `sketch.rs`: normalizes raw line grids into designed `tictactoe` and `chess`
  ops for the overlay sketch engine.
- `devctl.rs`: loopback debug control endpoint, only when debug build and
  `MAKI_DEV_PORT` is set. Supports JSON POSTs like `{"cmd":"action",
  "payload":{"type":"prompt","text":"draw a dragon"}}`; not present in release.
- `renderer/`: `presence.html/css/js` (notch, eyes, bar, panel, overlay),
  `canvas.html/css/js` (Maki Paint), `bridge.js` (maps `window.maki` to Tauri
  IPC), `chess-art.js` (shared vector chess art for the overlay sketch engine;
  Maki Paint does not use it). `tauri.conf.json` uses `frontendDist: "renderer"`.

---

## 4. Maki Paint: the real-cursor dexterity benchmark

Maki Paint is where Maki's dexterity is benchmarked: every chess, castle, or
dragon run is a scripted real-pointer test fixture. The scenes exist to stress
the full desktop-control path (not to be static images): cursor travel to tiny
toolbar targets, real button clicks, color/size changes, long freehand drags,
curved multi-point paths, zigzag battlements/outlines, and exact endpoints,
all in one uninterrupted first-try job with zero model tokens.

### Flow

1. Instant command (`instant.rs`) → `canvas::show_and_draw(app, state, variant)`.
   If the canvas window exists it focuses it, releases the presence key, and if
   the page is ready calls `start_paint_job`; otherwise it creates the window
   (`canvas.html`, 1120×840 outer, min 760×580, centered) and stores
   `canvas_pending`.
2. Renderer loads, registers controls, and invokes `maki:canvas-ready`.
   `canvas::canvas_ready` marks ready and takes `canvas_pending`, starting the
   paint thread for a `paint` request.
3. The paint thread calls `window.__makiPlan(variant)` in JS via
   `evaluate_plan`. The plan is JSON:
   `{variant, stage:{left,top,width,height}, actions:[...]}`.
   Actions are client-coordinate toolbar clicks (`clickElement` with
   `pauseMs`) or canvas `stroke` drags (`kind:"drag", points:[[x,y],...],
   pauseMs, precise`). `makePlanBuilder()` in `canvas.js` handles tool/color/
   size clicks, reset, `strokeCanvas` and stroke counting.
4. Rust translates client coords to global screen points using the real webview
   content origin (`webview_origin`):
   - macOS: `NSWindow` frame + `contentRectForFrameRect` +
     `contentView.safeAreaInsets().top` (content origin was `(295,147)` logical
     on the test Mac; outer paint window ~X=294, Y=114, 1120×840).
   - non-macOS (Windows): outer position + centering offsets from outer vs
     inner size. **Untested on Windows; verify.**
5. Rust spawns `MakiInput paint_batch` (JSON over stdin) with actions in screen
   points. The helper drives real `CGEvent` mouse moves/clicks/drags while the
   Maki Paint window is focused; WebKit `mousemove`/`mousedown`/`mouseup` on the
   page draw with normal Canvas 2D. `precise:true` adds ~8.5ms/point pacing;
   otherwise at most 1–2 intermediate steps. Each drag's mouse-up is posted
   twice 0.9ms apart so WebKit coalescing cannot swallow the stroke commit
   (`finishDrag` also draws the final segment).
6. The page updates a live status line while strokes run: `Painting live ·
   stroke N` → final `Live paint · N actions · T s` (latched in
   `finishedSummary`). Buttons/swatches have CSS `:active` press feedback; the
   cursor stays the real system cursor (crosshair over canvas). The presence
   window is click-through and the bar stays open until the job finishes, then
   the final reply is placed and the panel/bar collapses.
7. Rust logs if `MAKI_TRACE=1`:
   - `[instant] paint start variant=... result=Ok("ok") at ...ms`
   - `[paint] plan variant=... actions=N origin=(295.0,147.0) scale=2 stage=Some(...)`
   - `[paint] finished variant=... actions=N helper_ms=... total=...s`

### Plans (`maki/renderer/canvas.js`)

- Coordinates: stage is `W=1120`, `H=758` design units mapped with
  `k = min(W/1120, H/758)`; required fixed paint window content area was
  1120×758 (stage top is 50 after toolbar).
- Global palette is 16 swatches in `canvas.html` / `COLORS` in `canvas.js`:
  `ink #1b120b`, `walnutFrame #5a3a20`, `walnutSide #37210f`, `cream #f2e0c4`,
  `darkSquare #a9764f`, `whitePiece #f7f3ea`, `blackPiece #1d2740`,
  `stoneLight #dbe2ec`, `stoneMid #a9b6c9`, `stoneDark #6d7d95`,
  `shadow #33425a`, `gold #ffd166`, `banner #e2564e`, plus dragon additions
  `emerald #2fae8f`, `emeraldDark #155e5a`, `ember #ff8a3d`.
- Plans: `plan2D()`, `plan3D()`, `planCastle3D()`, `planDragon()`.
  - `planCastle3D`: 390 actions, 278 brush strokes; only brush sizes/colors/
    Clear + brush drags. Details: shaded cylinder walls, conical roofs,
    battlements, stone courses, arch gate with a paced precise multi-point
    drag, portcullis, windows, mound, shadow, flag.
  - `planDragon`: 294 actions; only brush/clear/color/size. Right-facing
    emerald dragon with scanline-filled storm-red (`banner`) far/near wings,
    ink wing-arm/finger lines, ember/gold membrane veins, layered tube passes
    for neck/body/tail, curling tail with gold spines, gold horns/belly
    plates/claws/crest, open jaw with white teeth, ink/gold eye, ember-and-gold
    fire breath with trailing sparks. All outline/crevice shapes are two-point
    strokes; smooth curves use `smooth()` points with small step counts.
  - `simulatePlan(plan)` previews the same plan deterministically for the
    headless preview mode: `canvas.html?preview=dragon` (variants: `2d`, `3d`,
    `castle3d`, `dragon`).
  - A debug-only experiment recorded max segment lengths in the preview to
    catch accidental long consecutive points; ensure any new multi-point path
    keeps max segment < ~150 design units or split it into multiple strokes.

### Coalescing lesson (important)

Fast `CGEvent` mousemove batches can be coalesced/dropped by WKWebView. Do not
depend on >2 points for precise geometry. Outlines/zigzags/crenellations are
individual two-point brush drags; `finishDrag` commits the final segment on
mouseup (and `MakiInput.swift` posts a duplicate mouseup). Only smooth curves
(castle arch) use `precise:true` paced multi-point drags. In `canvas.js`,
`mousemove` must always continue the drag; an earlier attempt to finish on
`buttons` bit changes was reverted because it interfered with live behavior.

### Measured live results (macOS release/debug)

| Variant | Cursor actions | Helper time | Wall total | Throughput | Notes |
| --- | --- | --- | --- | --- | --- |
| Chess 3D | 257 | ~3.97 s | — | ~65 actions/s | 3D default |
| Chess 2D | 230 | ~3.56 s | — | ~65 actions/s | only on explicit 2D/flat wording |
| Castle 3D | 390 (278 strokes) | 5.20–5.21 s | 5.32 s | ~75 actions/s | brush only |
| Dragon | 294 | 4.81–5.02 s | 4.93–5.12 s | ~59 actions/s | brush only; latest release: helper 5015 ms, total 5.120 s |

The presence bar status counter, gallery/preview image, and live cursor
screenshots were checked on the Mac. `/tmp/cursor-castle.mov` and frame sheets
`/tmp/ccf/`, `/tmp/ccf-sheet*.jpg` exist for the castle cursor recording but
are ephemeral temp artifacts. Dragon screenshots: `/tmp/release-dragon.png`
(live release), `/tmp/release-dragon-small.png`, `/tmp/dragon-preview2.png`.

Completion is currently verified visually plus by `[paint] finished` counts,
not by an automated pass/fail verifier. A rough screenshot-vs-preview pixel
diff of the live dragon run (2026-12-25) showed anti-aliased edge differences,
white halo/ghost bands on strokes, and toolbar layout differences, so a real
verifier should read live canvas pixels directly (via the page) or calibrate a
tolerance before scoring. A dexterity benchmark report should cover first-try
success, dropped/stray stroke count, pixel/coverage fidelity, retries (0),
model tokens (0), ms/action, actions/s, repeated N trials, and the ratio to a
recorded human baseline.

---

## 4b. Live job + inbox dexterity benchmarks (`maki/bench/`)

Added after the Paint benchmarks, using the same real-cursor helper and the
same zero-model / zero-retry / server-verified-receipt rules:

- `maki/bench/dexterity.py` — fixture HTTP server (in-memory job/inbox state),
  real-cursor `Cursor` driver, Playwright geometry/state reader, metrics and
  report writer. CLI:
  `.venv/bin/python maki/bench/dexterity.py all --out ~/.machina/maki-bench`
  (scenarios `job`, `inbox`, `all`; `--one-shot` for spawn-per-action
  comparison; `--helper`, `--profile`, `--keep-browser`).
- `maki/bench/fixtures/job.html` — synthetic Northstar Labs application
  (6 contact inputs, resume picker modal with 3 PDFs, 3 radio groups, textarea,
  consent checkbox, submit → confirmation with receipt). Server verifies every
  field equals `PROFILE` and returns `NL-2027-0001`.
- `maki/bench/fixtures/inbox.html` — synthetic Maki Mail inbox with 10 messages,
  visible triage rules, reading pane with Star / Label Recruiting / Label
  Finance / Archive and a final server-side mailbox state check.
- `tests/test_maki_dexterity_bench.py` — 3 tests covering triage rules, server
  submission/action contracts, and required fixture selectors (no network
  assets). `maki/bench/README.md` has the full protocol and results.

### How the runner works (and pitfalls)

- Playwright launches visible Chrome in a **fresh temp profile** at window
  `(160, 50)`, 1280×940 outer (`no_viewport=True`; do **not** pass
  `viewport=None` — in the Python binding that still gave a 1280×720 viewport
  and shifted the computed origin, so clicks landed ~39 px low). Fixture
  content is 1280×853, no scrolling needed.
- Screen coordinates come from `getBoundingClientRect()` plus
  `screenX/screenY + (outerWidth-innerWidth)/2, outerHeight-innerHeight`.
  Playwright only reads DOM and verifies; **every click/keystroke is sent by
  `MakiInput`** (`global_click`, `global_type`, `global_key`, persistent
  `--server` mode). Model tokens and retries stay 0 by construction; any failed
  action aborts the scenario rather than retrying.
- `settle(page, frames)` waits for animation frames before aiming; every click
  waits one frame first. `type_into` verifies focus (activeElement id) and the
  resulting value.
- `Cursor` starts `MakiInput --server` once per scenario and talks JSON lines
  over stdin/stdout. If the helper has no server mode, it fails clearly; pass
  `--one-shot` to use fresh helper processes per action.

### Final live results (2026-12-25, persistent helper server)

| Scenario | Result | Wall | Actions | Mix | Throughput | Tokens | Retries |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Job application | PASS · receipt `NL-2027-0001` | 2.92 s (2.42–2.92 s, 3/3) | 21 | 14 clicks / 7 type | 7.19 actions/s | 0 | 0 |
| Inbox triage | PASS · 10/10 correct | 1.69 s (1.54–1.69 s, 3/3) | 20 | 20 clicks | 11.86 actions/s | 0 | 0 |

- Inbox outcome: 2 Recruiting (label + star + keep), 2 Finance (label +
  archive), 2 archive-only (newsletter/promo), 4 read-and-keep; final mailbox
  6 inbox / 4 archive / 2 starred; all 10 read.
- One-shot comparison (`--one-shot`): job 4.11–4.53 s (~4.6–5.1 actions/s),
  inbox 3.80–3.92 s (~5.1–5.3 actions/s). Persistent helper cut wall time
  ~1.6× on the typing-heavy job and ~2.4× on inbox.
- Evidence in `~/.machina/maki-bench/live/`: `dexterity-live.mov` (12.9 s
  recording; cursor visible while filling the form, opening the resume modal,
  confirming submission, and triaging the inbox), `contact-sheet.jpg`,
  `job-form-filled.png`, `job-confirmation.png`, `inbox-reading-e1.png`,
  `inbox-reading-e6.png`, `inbox-triage.png`, `job.json`, `inbox.json`,
  `results.jsonl`, `dexterity-<timestamp>.json`.

### Reliability findings fixed by this benchmark

1. **Dropped typewriter characters.** `MakiInput.sendText` posted unicode
   key events 1.5 ms apart; busy Chrome dropped 3 of 4 characters (`"Alex"`
   became `"A"`). Fixed in `maki/native/macos/MakiInput.swift`:
   `600 µs` key-down hold + `5.2 ms` after key-up per scalar (~5.8 ms/glyph,
   ~165 chars/s). Job then passed every subsequent run (8/8 across one-shot
   and persistent modes).
2. **Clicking before repaint.** After archiving an inbox row, the next click
   could arrive before the reflowed layout was hit-testable (`e3` stayed
   unread). `click_selector` now waits one `requestAnimationFrame` before
   reading coordinates and clicking. Inbox then passed 8/8 runs across
   one-shot (5/5) and persistent (3/3) modes.
3. **Per-action process spawn cost.** Spawning `MakiInput` per action cost
   ~140 ms per click. Added `--server` persistent JSON-lines mode in the Swift
   helper (subset: global move/click/scroll/key/type); clicks now take
   ~30–40 ms and the helper stays alive for the whole scenario. The one-shot
   code path and `paint_batch` are untouched, so Maki Paint and existing
   callers continue to work.

### Caveats

- Fixtures are synthetic (`*.test` data, synthetic resume); no real employer
  or real inbox was contacted. On this Mac the **real Chrome profile is signed
  out of Gmail** (a raw launch of the default profile redirects to
  `workspace.google.com` sign-in; a copied profile also hit Google sign-in),
  so a real-account email pass was not possible without credentials. Run the
  fixture suite for regression, and only run a real-account scenario after the
  operator signs in and names the target job / authorized mail action.
- Resume selection uses the in-page picker modal, not the native macOS open
  panel. Native file dialogs remain a future dexterity scenario.
- The runner's `Cursor` is macOS-only (`MakiInput --server`). On Windows,
  adopt `native/windows/MakiInput.ps1 -Server` (already persistent); fixtures
  and server are portable.

### Added later the same day: local arcade/search fixtures + online live-play

New local scenarios (all use the same real `Cursor` helper, 0 model tokens,
0 retries, 0 network):

- `search` (`fixtures/search.html`): type `dinosaur offline game`, scan 8
  results (Dino Park, Dino Runner, Museum, Snake, Mario tribute, Breakout, Aim,
  FAQ), click the real Dino Runner link, verify landing on `/games/dino`.
  **PASS 1.75 s, 4 actions.**
- `calc` (`fixtures/task-calc.html`): click on-screen keypad `C 4 7 × 1 9 + 1 2 6 =`.
  **PASS 1019, 0.97 s, 11 clicks.**
- `aim` (`fixtures/game-aim.html`): 20 targets in a 4×3 grid, real clicks only.
  **PASS 20/20, 0 misses, 2.58 s, 21 clicks (8.14/s).**
- `dino` (`fixtures/game-dino.html`): Space jumps timed from live gap state,
  **12 cacti**. **PASS 12/12, 0 crashes, 10.95 s, 1 click + 12 keys.** (Fixed a
  physics sign bug in the fixture itself: gravity now subtracts from upward
  velocity.)
- `snake` (`fixtures/game-snake.html`): BFS steering around body, **20 apples**
  at 85 ms/tick. **PASS 20/20, 0 deaths, 29.88 s, 346 ticks, 1 click + 45 arrow
  keys.**
- `breakout` (`fixtures/game-breakout.html`): cursor tracking paddle with
  real `global_move` stream. **PASS 6/6 bricks, 8 paddle hits, 0 misses,
  17.72 s, 1537 actions (1536 moves, 86.7 actions/s).**

New online scenarios (real Bing + real public sites; network-dependent):

- `online-dino`: Bing query `dinosaur game online play` → pick result with
  cite `chromedino.com` / title containing `Dinosaur Game` + `Chrome Dino` →
  `https://chromedino.com/` → click `canvas.runner-canvas`, Space to start,
  then jump with real Space keys using live `Runner.instance_.horizon.obstacles`
  (gap < 95 px, not jumping, on ground). **PASS: score 100, 8 jumps, 0 crashes,
  33.5 s wall, 14 actions (3 clicks + 11 keys including search/start), 0
  tokens/retries.** State source: `Runner.instance_.distanceMeter.digits`,
  `tRex`, `horizon.obstacles` (NOT `R.obstacles`, which is an empty decoy).
- `online-snake` (**target 20 apples; in progress**): Bing query
  `google snake` → pick `www.google.com › fbx` result → click Play → autopilot
  via `canvas.getContext('2d').getImageData`. Detection: cell grid 17×15,
  scaled by `W/650` (visible Retina Chrome gives 1300×1160 backing store, not
  650×580!), apple = red pixel count, body = blue count, head = centroid of
  near-white eye pixels (max-white-cell flickers). Steering: BFS distance to
  apple + flood-fill free-space safety + border penalty; send real arrow keys
  only on desired direction changes. **Headless test script
  `/tmp/gsnake_auto7.py` reached 20/20 in 50.8 s; live runner reached 18/20**
  (history: apples 1–18 in 55.9 s, then dead near top edge from eye-cell
  jitter / redundant turns). The live loop currently requires two identical
  head reads before committing a move (set pending_count threshold 1 = commit
  immediately for the 18-apple behavior). Remaining issue: robust head tracking
  at edges + avoiding turn spam; then restore a clean 20-apple live pass.
  **Do not claim online 20 apples live until rerun passes.**
  `online-snake` old target-1 behavior is documented below for the 23 s video.
  Bing results vary per request; picker requires `www.google.com` + `fbx` in
  the cite and forces `target=_self` so real-cursor clicking navigates in-tab.
  Live target-1 recording: `~/.machina/maki-bench/online/google-snake/
  google-snake-live.mov` (30 s, cursor visible), `contact-sheet.jpg`,
  `online-snake-result.png`.
- `online-run3`: Bing query `run 3 coolmath games` → click Coolmath result
  → wait out the pre-roll ad overlay (not dismissible without paying Premium;
  do NOT click the paid "Skip All Ads" button) → pass `_frame_has_canvas` only
  when a frame has `#openfl-content canvas` (ad frames also have canvases) AND
  `elementFromPoint` at the iframe center returns `iframe#html5game` (ad
  overlay gone) → click Play at iframe-relative (0.5, 0.62) → send 12 real
  movement keys. **PASS (PNG hashes change after Play and after keys; menu →
  blue tunnel gameplay).** Wall 65–99 s because Coolmath's ad wait is long.
  Evidence under `~/.machina/maki-bench/online/run3/`.
- Google Search from automation redirects to `/sorry` CAPTCHA; do not try to
  bypass it. Bing is the working search backend.
- Real supermarioplay.com exploration (not yet a committed scenario): cookie
  banner `span OK` at bottom, game in `iframe#game` (FullScreenMario canvas +
  live `SCORE/COINS/WORLD/TIME/LIVES` text). Clicking inside iframe focuses it;
  holding ArrowRight + Space makes TIME tick down (396→390) and removes
  `UNPAUSE`; real key-down/key-up and scroll actions were added to `MakiInput
  --server` for this (`global_key_down`, `global_key_up`, `global_key holdMs`,
  `global_scroll`). `global_scroll` dy is in CGEvent lines (~2 px per line on
  macOS; dy=-120 scrolled ~250 px), so scroll-to-iframe loops need small dy
  like -30. The automated `run_online_mario` is currently NOT in `all`/CLI
  choices because it is still flaky (cookie OK click + Bing paste intermittency
  + scroll tuning); finish and stabilise it before exposing it.

`dismiss_blockers` in `dexterity.py` handles cookie/consent/close clicks
(leaf text allowlist `ok/accept/accept all/agree/close/...`, real cursor click).
`Cursor` now also counts moves/scrolls; `all` runs job, inbox, search, aim,
dino, snake, breakout, online-snake, online-run3.

---

## 5. macOS dev / test / live-check playbook

Run everything from the repo root unless noted. Python venv: `.venv/bin/python`.

### Rust / Maki build and tests

```bash
export PATH="$HOME/.cargo/bin:$PATH"
cd maki
cargo test                      # 16 tests pass
cargo build --release           # re-embeds renderer assets; ~35s
```

- Editing anything in `maki/renderer/` requires a rebuild (`cargo build` or
  `cargo build --release`) because files are embedded via `frontendDist`; the
  running binary does not hot-reload.
- Editing the Swift helper `maki/native/macos/MakiInput.swift` requires
  recompiling `~/.machina/maki-bin/MakiInput`:
  ```bash
  /usr/bin/swiftc -O -swift-version 5 native/macos/MakiInput.swift -o ~/.machina/maki-bin/MakiInput
  ```
  (The app auto-rebuilds on next use if the source mtime is newer, but manual
  compilation catches errors immediately.)
- Python changes used by the gateway need the gateway service restarted or a
  fresh gateway launched; Maki itself only speaks HTTP to it. `MAKI_DEV_PORT`
  is a Maki **debug build** control endpoint for injecting prompts/testing —
  it is not the gateway. In this session, Antigravity live checks used
  `machina harnesses status` and direct Python calls, not a restarted Maki
  gateway.

### Release launch (detached, logs)

```bash
pkill -f 'target/debug/maki' 2>/dev/null || true
pkill -f 'target/release/maki' 2>/dev/null || true
sleep 0.5
cd maki
python3 - <<'PY'
import subprocess, os
log = open('/tmp/maki-rel.log', 'wb')
p = subprocess.Popen(
    ['/bin/sh', '-c', 'cd /path/to/machina-src/maki && ./target/release/maki; echo EXIT=$? > /tmp/maki-rel-exit.log'],
    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
    start_new_session=True, env={**os.environ, 'MAKI_TRACE': '1'})
print('launcher', p.pid)
PY
```

Release has no devctl. Debug devctl (only in debug builds):

```bash
cd maki
MAKI_DEV_PORT=17890 MAKI_TRACE=1 nohup ./target/debug/maki >/tmp/maki-rs.log 2>&1 &
# then POST JSON:
# {"cmd":"action","payload":{"type":"prompt","text":"draw a dragon"}}
# to http://127.0.0.1:17890/
```

### Live UI test on release (requires unlocked, awake screen)

The test Mac auto-locks to the login screen frequently. Check with
`/usr/sbin/screencapture -x /tmp/screen-check.png` and view the resized image;
`caffeinate -u -t 2` wakes the display but cannot unlock login. Keep
`caffeinate -d -u -t 7200` running.

Notch is at logical `(855, 20)` on the 1710×1112-point @2x test display. A
test-only CLI `/tmp/makiinput` (not in the repo; compiled earlier, usage:
`move x y`, `click x y`, `type "text"`, etc.) was used for real cursor input.
Live dragon trigger pattern:

```bash
/tmp/makiinput move 500 400
sleep 0.2
/tmp/makiinput move 855 20          # hover notch; bar opens ~0.55s
sleep 0.7
/tmp/makiinput click 855 20         # focus input
sleep 0.8
/tmp/makiinput type "draw a dragon"
sleep 0.4
osascript -e 'tell application "System Events" to key code 36'   # Return
sleep 7
/usr/sbin/screencapture -x /tmp/release-dragon.png
grep -E '\[paint\]|\[instant\]|paint failed' /tmp/maki-rel.log | tail -8
```

Expected log tail:

```
[instant] paint start variant=dragon result=Ok("ok") at 117.005041ms
[paint] plan variant=dragon actions=294 origin=(295.0,147.0) scale=2 stage=Some(Object {"height": Number(758), "left": Number(0), "top": Number(50), "width": Number(1120)})
[paint] finished variant=dragon actions=294 helper_ms=5015 total=5.120069458s
```

Live run verified: dragon rendered completely in the Maki Paint window; status
ended `Live paint · 294 actions · 5.1 s`; bar collapsed; no leftover presence
overlap.

### Headless preview (works even when screen locked)

```bash
rm -rf /tmp/chrome-prev
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless=new --disable-gpu --no-sandbox --hide-scrollbars \
  --allow-file-access-from-files --user-data-dir=/tmp/chrome-prev \
  --window-size=1120,808 --screenshot=/tmp/prev.png \
  "file:///.../machi-src/maki/renderer/canvas.html?preview=dragon"
```

Use PIL from `.venv` to resize/crop and inspect. Preview runs
`simulatePlan(plan)` on the real canvas, so it catches geometry/color issues
without unlocking the screen, but not real cursor timing/coalescing.

### Python / Machina tests

The venv has `pytest 9.1.1` and `pytest-asyncio 1.4.0`, but the installed
`pytest_asyncio-1.4.0.dist-info` has no `entry_points.txt`, so pytest does
**not** auto-load the asyncio plugin. Plain `pytest` reports `async def
functions are not natively supported`. Load the plugin explicitly:

```bash
.venv/bin/python -m pytest -p pytest_asyncio.plugin tests/test_antigravity_interop.py \
  tests/test_acp_client.py tests/test_interop_fast.py tests/test_interop_state_lock.py \
  tests/test_refactor_tools_interop.py tests/test_claude_code_interop.py \
  tests/test_meta_harness.py tests/test_harness_inventory.py tests/test_self_model.py \
  tests/test_interop_run_retry.py -q
```

Result after this work: **77 passed, 3 skipped** (skips are environment-specific
in claude/acp suites; the Antigravity real-CLI test ran and passed here).
`ruff` is available at `.venv/bin/ruff`; all changed Python files pass
`ruff check`.

### Self-model doc regeneration (required after editing `machina/core/self_model.py`)

```bash
.venv/bin/python tools/render_self_model.py
```

`tests/test_self_model.py::test_generated_markdown_is_current_and_grounded`
fails if `docs/SELF_MODEL.md` is stale. Also note the deep-brief budget:
`capability_context(...)` was **34,625 chars** after the first Antigravity
wording and failed the `<= 34,600` char assertion. It is now **34,578 chars /
7,707 tokens by `assembler.get_token_count`** — only 22 chars of headroom.
If you add prompt text there, trim elsewhere in the same section or the budget
test fails. `test_deep_brief_has_no_secrets_or_private_paths` also forbids
`/Users/`, `/home/`, etc.

### UI tests caveat

`cd ui && npm test` currently fails for every test file before running because
`ui/node_modules/@earendil-works/pi-tui` is incomplete (contains only `dist/`
and `native/`, no `package.json`/`index.js`), so Node throws
`ERR_MODULE_NOT_FOUND`. This is pre-existing in the local checkout, not caused
by the interop edits. Fix with a clean `npm install`/`npm ci` in `ui/` (or run
on the Windows machine) and then run `npm test` / `npm run typecheck`.
`ui/test/interop.test.ts` was updated for the new completions and Antigravity
confirm path but could not be executed here.

---

## 6. Windows plan (start here on the next machine)

1. **Checkout and inspect state.**
   ```powershell
   git clone https://github.com/kiazh/Machina-Harness.git
   cd Machina-Harness
   git log --oneline -5
   ```
   Read this file and `maki/README.md`. Install Rust (stable, >=1.77),
   Python 3.12 + `uv`/venv for Machina, and Node >=22 only if working on `ui/`.
   Tauri v2 on Windows needs WebView2 (normally present on Windows 10/11).
2. **Get Maki compiling/running on Windows.**
   ```powershell
   cd maki
   cargo test
   cargo build --release
   .\target\release\maki.exe
   ```
   `src/native.rs`, `src/windows.rs`, `src/canvas.rs`, etc. contain
   `#[cfg(target_os = "windows")]` branches that have never been compiled.
   Expect and fix cfg-specific compile errors. Windows specifics:
   - `maki/native/windows/MakiInput.ps1` (persistent PowerShell `-Server`,
     JSON-lines protocol) and `MakiVoice.ps1` are launched from `source_root`
     (`native/windows/...`), so run from a checkout or ensure `source_root`
     resource resolution finds them.
   - `webview_origin` non-macOS branch computes origin from outer/inner sizes;
     verify Maki Paint strokes land exactly under the real cursor on Windows
     (including display scaling other than 100%).
   - `shell_metrics` has compact pill 148×34, radius 17, top gap 7, surface top
     48, bar height 177 on Windows; verify the presence window, hover region,
     click-through while `instant_busy`, and overlay positioning on the Windows
     taskbar/DPI layout.
   - Placement uses BMP capture on macOS; on Windows the PNG fallback path
     (`native.rs` screen capture path) needs live verification. Check
     multi-monitor/DPI coordinates as well.
   - Verify `stop_current`/Esc releases input; verify tray, global shortcuts
     (`Ctrl+Shift+Space`, `Ctrl+Shift+M`), and launch-at-login registry key.
   - The macOS-only `allow_window_over_notch` override is cfg-gated; Windows
     top-position behavior is separate (`top_position_y` etc.) and untested.
3. **Re-verify Maki instant actions and paint on Windows.**
   - `draw a dragon`, `draw a 3D castle with brush strokes only`, chess 3D and
     explicit 2D/flat; check `MAKI_TRACE=1` logs for
     `[paint] finished variant=...` and measure helper times. The PowerShell
     helper protocol/actions should match the macOS `paint_batch` semantics;
     inspect `native/windows/MakiInput.ps1` if timing/coalescing differs.
   - If live cursor input on Windows is unreliable, test the helper directly
     with JSON lines and compare against the action batch from `canvas.rs`.
4. **Test Antigravity on Windows.**
   ```powershell
   # after installing Antigravity CLI (agy) and its Python dependencies
   .venv\Scripts\python -m pytest -p pytest_asyncio.plugin tests\test_antigravity_interop.py -q
   machina harnesses status
   machina harnesses enable antigravity
   ```
   Confirm `agy` writes `%USERPROFILE%\.gemini\config\mcp_config.json`,
   `agy mcp list` parsing works with Windows line endings/paths, and removal
   works. The test suite's real-CLI roundtrip auto-runs if `agy` is on PATH;
   it uses a temp `HOME`, but on Windows `Path.home()` uses `USERPROFILE` — the
   fixture only sets `HOME`, so **fix the test fixture to set `USERPROFILE`
   too on Windows** if it fails there. (In `machina/core/child_process.py`,
   `sanitized_env` already passes `USERPROFILE`/`APPDATA`/`LOCALAPPDATA`.)
   Also verify the TUI `/interop` autocomplete and Fleet page in a clean UI
   install.
5. **Run the Python test suite portions** with
   `.venv\Scripts\python -m pytest -p pytest_asyncio.plugin ...` (same plugin
   workaround may or may not be needed after a fresh install).
6. **Only then** work on the token/speed 10x pass (§8), measuring before/after.

---

## 7. Gotchas and operational notes

- **Chrome won't open / SingletonLock:** if a Chrome process is killed (or a
  benchmark Chrome is terminated mid-run), `~/Library/Application Support/
  Google/Chrome/SingletonLock/Socket/Cookie` can point at a dead PID/host and
  normal Chrome appears not to open. Fix: `pkill -f '[G]oogle Chrome'`, ensure
  no headless Playwright Chrome is left, delete the three `Singleton*`
  symlinks, then launch Chrome normally. Always close normal Chrome before
  running cursor benchmarks so real clicks/keys cannot hit the wrong window.
  Use `caffeinate -d -u -t 7200` while benchmarking; if the screen sleeps,
  helper clicks/keys go nowhere even though Playwright's DOM input focus looks
  correct (this produced the Bing typing false failures).
- **Screen lock:** the Mac locks to the login screen often; live cursor tests
  need an unlocked user session. Headless preview and Python tests work while
  locked. `caffeinate -u -t 2` wakes the display only; don’t fight the login
  screen.
- **Do not create user-visible config mutations when testing `agy`:** always
  set `HOME` (and `USERPROFILE` on Windows) to a temp dir plus
  `MACHINA_INTEROP_STATE_FILE` to a temp path. `~/.machina/interop.json` is the
  real Machina state file.
- **Paint geometry is sensitive to titlebar safe-area inset:** the
  `+ safeAreaInsets.top` in `canvas.rs webview_origin` is required on macOS; losing
  it shifts every stroke and click by ~32 points. The non-macOS branch uses
  outer/inner deltas and must be validated on Windows.
- **Never use multi-point strokes for precise outlines** without `precise:true`
  pacing; even then prefer 2-point strokes. The duplicate mouseup in
  `MakiInput.swift` is intentional.
- **Presence window click-through:** `show_and_draw` releases the presence key
  and the state sets `instant_busy`; without this the open bar intercepts
  cursor strokes. After the paint job, `run_paint_job` clears `instant_busy`,
  sets final reply/`LastReply`, collapses the panel, and emits snapshots.
- **Design tokens/layout:** `renderer/canvas.html` has 16 swatches; with all 16
  the toolbar fits at 1120px width with reduced spacing (check in preview if
  editing toolbar CSS).
- **Reply placement:** identical screen content + text must yield identical
  placement; placement runs without model calls. Avoid introducing
  nondeterministic ordering in `placement.rs` scoring/tie-breaks.
- **Trace logs** go to `/tmp/maki-rel.log` when launched as above (stderr) and
  to `~/.machina/logs/maki.log` for `native::log`. `MAKI_TRACE=1` is required
  for `[paint]`/`[instant]`/`[placement]` stderr lines.
- **Stale processes:** kill both debug and release Maki processes before live
  tests (`pkill -f 'target/debug/maki'`, `pkill -f 'target/release/maki'`).
  Old release binaries may still be running after rebuild until relaunched.
- **Git push:** remote is `https://github.com/kiazh/Machina-Harness.git`.
  Credentials are whatever is configured on the machine; no tokens are stored
  in the repo.

---

## 8. Open backlog: tokens + speed (“decrease tokens and increase speed 10x”)

This ask came right after the dragon test; in context it belongs to the
dexterity benchmark: make Maki's real desktop actions execute with far fewer
tokens and far higher speed/reliability than a human, and prove it per run.
It is **not** implemented as a complete pass yet. What already exists:

- **Zero-token web dexterity paths now measured (`maki/bench/`):**
  deterministic job-form and inbox-triage plans execute through the real
  `MakiInput` helper with 0 model tokens and 0 retries, verified by server
  receipts/state. Persistent `--server` helper mode raised throughput to
  7.2–8.7 actions/s (job) and 11.9–13.0 actions/s (inbox), versus
  ~4.6–5.3 actions/s with one-shot spawning. Remaining wall time is dominated
  by `requestAnimationFrame` settle waits, state polling, and ~5.8 ms/glyph
  typing (165 chars ≈ 1 s); batching more steps or a faster reliable paste/type
  path is the next 10× lever for web tasks, while Paint already reaches
  59–75 actions/s via single-process `paint_batch`.

- **No-model paths (0 LLM tokens, low latency):**
  - All instant desktop commands (`maki/src/instant.rs`) run locally:
    `open`, app/URL launches, clicks, typing, scroll, press, zoom, undo, tabs,
    and all paint triggers (chess 2D/3D, castle, dragon).
  - Paint plans are static/deterministic JS (no model, no network, no image
    uploads).
  - Reply placement runs locally over a downsampled screen grid; no model.
  - Instant commands bypass `resident.prompt` entirely; `submit_prompt` calls
    `instant::try_run` before starting a turn.
- **Latency already measured on this Mac:** paint helper 5.0–5.2s for
  castle/dragon, ~4.0s/3.6s for 3D/2D chess; placement capture
  0.15–0.35s; WebView paint plan round-trip included in the ~5.1s wall time.
- **Potential waste / cost hot spots to inspect next (not yet changed):**
  1. **Prompt/context size:** `capability_context()` is ~34.6k chars
     (~7.7k tokens by assembler's counter) per call; find out where the
     gateway injects self-model/capability text per turn and whether all of it
     is needed every turn. Any trim must keep `tests/test_self_model.py` and
     `docs/SELF_MODEL.md` in sync. Measure real prompt tokens from gateway
     traces before touching it.
  2. **Maki `run_turn` pre-fetch:** every prompt does `session.history` limit
     40 before `resident.prompt` just to collect known assistant ids; that is
     latency + payload but no LLM tokens. Consider fetching only ids or using
     the `resident.reply` turn-id lookup (already preferred) and skipping the
     pre-fetch when `replyByTurn` is true (check status shape first).
  3. **Reply polling:** first wait 70ms then 110ms; 1400 attempts max (~154s).
     Could use gateway events/SSE/long-poll or adaptive backoff to cut
     per-turn wall latency and redundant `resident.reply` / `session.history`
     calls. Poller status/events intervals (650/300ms hot, 6000/7000ms idle)
     are already tuned; verify with trace timing before changing.
  4. **Followups / knowledge:** only in hot windows/60s; check payload sizes
     against gateway logs.
  5. **Screenshots:** only captured when `mentions_screen` matches; good for
     tokens (no image tokens on every turn). Verify the detector doesn’t miss
     legitimate visual requests or trigger too broadly.
  6. **MCP/tool description tokens:** Antigravity docs note lazy vs eager MCP
     tool loading; Machina’s MCP server shim currently exposes tools
     statically, and client-side tool schemas/prompt sections can be large.
     Check `machina/core/self_model.py` + MCP tool list sizes if optimizing
     per-turn tokens.
  7. **User’s “first try, no retries” rule:** `finish_turn_failure` re-queues a
     busy prompt once; paint/instant actions have no retry loops. Keep it that
     way; avoid adding automatic retries that re-ask or re-run tasks unless
     explicitly required.
- A good next step is a small instrumentation pass: log prompt token/count and
  wall milestones per turn (`instant`, `prompt_submit`, `first reply poll`,
  `reply received`, `overlay placed`) and compare before/after changes. Do not
  claim 10x without measured numbers.

---

## 9. Quick verification checklist before starting new work

- [ ] `git status` clean; `git log --oneline -5` shows `814817c5`, `08c4487b`
      and this handoff commit.
- [ ] `cd maki && cargo test` → 16 passed.
- [ ] `.venv/bin/python -m pytest -p pytest_asyncio.plugin tests/test_maki_dexterity_bench.py -q` → 3 passed; then run the live suite:
      `.venv/bin/python maki/bench/dexterity.py all --out ~/.machina/maki-bench`
      (unlocked screen + rebuilt `MakiInput` helper; expect PASS for job and inbox).
- [ ] `cargo build --release` succeeds; on Mac live test dragon + castle if
      screen is unlocked (preview via `canvas.html?preview=dragon` works
      locked).
- [ ] `.venv/bin/python -m pytest -p pytest_asyncio.plugin
      tests/test_antigravity_interop.py ...` → all pass (plugin explicitly
      loaded).
- [ ] `~/.gemini/config/mcp_config.json` real file untouched (only temp HOME
      test dirs should have `machina` in `mcpServers`).
- [ ] Read §6 before Windows edits; verify `cfg(windows)` compilation first,
      then live paint cursor alignment.
