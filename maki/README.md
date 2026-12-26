# Maki desktop

Cross-platform desktop companion for Machina, built with Rust and Tauri v2 (no Node or Electron runtime is shipped). It runs on macOS and Windows and keeps Maki's identity: a black notch with the split white capsule eyes, a normal arrow pointer that Maki moves for desktop actions, and replies drawn directly on screen.

**Maki Paint chess, castle, and dragon scenes are real-cursor dexterity benchmarks**, not art features. Each scene is a deterministic fixture that measures how reliably and quickly Maki can drive the real desktop pointer through canvas controls and freehand drags: target acquisition, color/size switching, curves, zigzags, endpoint commits, stroke continuity without dropped or stray marks, first-try completion with zero retries, zero model tokens, and wall-clock throughput versus a human doing the same job by hand.

## Run

```bash
cd maki
cargo build --release
./target/release/maki
```

For development:

```bash
cargo run
```

Maki talks only to the local Machina gateway (`http://127.0.0.1:8000`) with the notch token in `~/.machina/notch.token` (or the `MACHINA_NOTCH_TOKEN` environment override). `MACHINA_GATEWAY_URL` can point at another loopback port, and `MACHINA_HOME` overrides the `~/.machina` state directory. On macOS the app always retires the legacy `MachinaNotch` process; Setup installs `Maki.app` and removes `MachinaNotch.app`. Native helpers are compiled on demand into `~/.machina/maki-bin` when their Swift sources are newer than the binaries.

## Architecture

- `src/main.rs`: Tauri setup, tray, global shortcuts (`CmdOrCtrl+Shift+Space` to open, `CmdOrCtrl+Shift+M` for voice), window lifecycle.
- `src/windows.rs`: notch and overlay window placement, hardware notch metrics, hover/glance/panel transitions. The presence window is a fixed transparent canvas centered at the top of the display; the notch plate and surface live inside it and the window never moves or resizes on hover or collapse, which prevents a one-frame WebKit viewport lag from shifting the plate. Outside the active pointer region the window ignores mouse events so clicks pass through. On macOS the window class overrides `constrainFrameRect:toScreen:`, raises the strip to screen-saver level, and joins every Space so the plate covers the real cutout instead of being clamped below the menu bar.
- `src/state.rs`: in-memory core state, settings persistence, compact/full snapshot contract for the renderer.
- `src/gateway.rs`: loopback-only std `TcpStream` HTTP/RPC client, token refresh per call, chunked responses, and `machina service start` recovery.
- `src/turns.rs`: prompt turns (`resident.prompt` → `resident.reply`/history fallback), queueing, Stop/Esc/"no" cancellation, screen capture attachments for screen questions, follow-up and overlay drawing.
- `src/poller.rs`: adaptive status/events/knowledge polling, auto-approval, question handling, pointer forwarding and presence recovery.
- `src/desktop.rs`: resident desktop action executor (claim, per-step active check, overlay pointer, helper calls, finish).
- `src/native.rs`: macOS/Windows input helpers, cursor position, permissions, notifications, screen capture, launch-at-login. The macOS helper supports both one-shot JSON requests and a persistent `--server` JSON-lines loop (`global_click`, `global_move`, `global_scroll`, `global_key`, `global_type`); Windows uses `MakiInput.ps1 -Server`.
- `src/voice.rs`: voice shortcut state machine around `MakiVoice.app` (macOS) or `MakiVoice.ps1` (Windows).
- `src/canvas.rs` + `renderer/canvas.html` / `canvas.css` / `canvas.js`: the persistent **Maki Paint** window and its live cursor driver. Maki Paint is an ordinary paint canvas with Brush, Line, Rect, Oval, Fill, Eraser, Clear, a sixteen-color palette, and S/M/L/XL sizes. `canvas.rs` asks the page for a client-space paint plan, converts it to screen points using the webview's real content origin (outer frame + macOS titlebar safe-area inset), and hands the batch to `MakiInput paint_batch`, which moves the real system cursor and performs every click, drag, and fill. While an instant paint job runs, the presence window is fully click-through so its open bar never intercepts strokes over the paint window.
- `renderer/chess-art.js`: shared canvas drawing routines for procedural chess scenes (`draw2D`, `draw3D`), used by the overlay's 3D chess sketch; Maki Paint does not use it and instead paints every shape with its tools.
- `src/placement.rs`: deterministic on-screen reply placement. It captures a coarse screen grid (uncompressed BMP parsed in-process, with a PNG fallback), scores candidate text rectangles for low detail/clutter, dark uniform tone, and distance from the cursor, notch/command bar, and Dock/taskbar, and emits `anchorX`/`anchorY`/`maxWidth`. No model call or tokens are used for placement. Text wrapping is estimated from measured system-font advance widths so the reserved box matches what the overlay draws.
- `src/sketch.rs`: normalizes raw evenly spaced line grids into the designed `tictactoe` and `chess` ops.
- `renderer/bridge.js`: maps `window.maki` calls/events onto Tauri IPC; the rest of `renderer/` is the shared HTML/CSS/canvas UI.

## Interface

- **Notch**: matches the real hardware notch on macOS (for example 209×38 on this 14-inch MacBook) using `NSScreen` safe-area and auxiliary top-area metrics cached in `~/.machina/maki-screen.json`; falls back to a 264×32 notch on displays without one, and a compact 148×34 pill on Windows. The eyes follow the pointer, flatten offline, and narrow while Maki works. They stay solid and never blink away.
- **Command bar**: hovering or clicking the notch opens a chamfered ink-blue plate directly under it in the Volt theme (cold white type, electric lime signal). It contains one prompt line, a reactive dot-matrix field that bends and heats around the pointer, a live status readout, a voice shortcut hint, and a `Manage` link. Pressing Enter keeps the bar open with a working pulse until the reply lands, then collapses it so the reply stays on the glass. The eyes stay solid and never blink away.
- **Voice**: `⌘⇧M` on macOS (or click `⌘⇧M talk` in the bar) starts and stops dictation; listening shows live partial text in the input. macOS uses an ad-hoc-signed `MakiVoice.app` with on-device `SFSpeechRecognizer` (microphone and Speech Recognition permissions are requested on first use). Windows uses `System.Speech` through `MakiVoice.ps1`. Silence, a second shortcut press, or Esc ends a session.
- **Manage sheet**: a single secondary view for tasks, settings, voice, connectors, memory, personal projects, workers, activity, identity, and machine facts. No tabs or dashboard is shown by default.
- **Maki Paint**: a real paint window with only paint tools: Brush, Line, Rect, Oval, Fill, Eraser, and Clear, plus sixteen color swatches (ink, walnut frame, dark walnut, maple, warm walnut, ivory, charcoal, light/mid/dark stone, deep shadow, lantern gold, banner red, dragon emerald, deep emerald, ember) and S/M/L/XL brush sizes. There is no stamp, text, or image-insert tool. To draw a chessboard, Maki drives the real system cursor through the toolbar and canvas: it clicks Rect/Line/Fill/Oval and colors, drags the slab and grid, flood-fills the alternating squares one at a time, and builds all 32 chess pieces from overlapping painted ovals (bases, bodies, collars, crowns, caster tabs, horse heads, eyes, king cross). The 3D board is a perspective slab with piece sizes scaled by depth; the 2D board is a top-down variant. For a castle (`draw a 3D castle`, `paint a castle with brush strokes only`), Maki uses only Clear, brush sizes, colors, and the Brush itself: every wall, shaded cylinder, conical roof, battlement, stone course, window, portcullis arch, rock mound, shadow, outline and flag is laid down as hundreds of freehand brush strokes, with no Rect/Line/Oval/Fill shape calls and no stamps, producing a shaded 3D castle on the paint canvas. For a dragon (`draw a dragon`, `paint me a dragon`), Maki again uses only Clear, the Brush, colors and sizes: a right-facing emerald dragon painted over layered tube passes, scanline-filled storm-red wings with ink arm/finger bones and ember/gold membrane veins, a curling tail with gold spines, gold horns/belly plates/claws/crest, an open jaw with white teeth, a small ink eye, and an ember-and-gold breath of fire trailing sparks. The real system cursor is never hidden or replaced: it visibly travels between the toolbar and canvas, presses controls (CSS press feedback on tools, swatches and sizes), drags every stroke with a crosshair over the canvas, and the status line counts strokes live ("Painting live · stroke 155") before settling on the final action count and time. The paint window stays on screen afterwards and its tools remain usable by hand.
- **Screen overlay**: a transparent, always-on-top, click-through window. It stays hidden when empty. It draws plain replies in system sans with no underline, hand-drawn brush strokes for sketches, tic-tac-toe boards, and 3D chessboards via the shared vector engine. Replies are placed in the quietest readable area for the current screen instead of at a fixed spot: the same text can land in a different quadrant when the windows behind it change, while identical screen content and text always produce the same placement. Maki does not draw a fake pointer: desktop actions move the real system cursor and click directly, while a quiet ring on the overlay marks clicks.
- **Instant desktop commands**: common one-step commands run locally in milliseconds without a model round-trip: `open <app or URL>`, `click` / `double click` / `right click` / `click X Y`, `type <text>` (quote it if it reads like a task), `scroll up/down [N|page]`, `press <chord>`, `zoom in/out`, `undo`, and `next/previous tab`. Well-known sites (`YouTube`, `Google`, `GitHub`, `Gmail`, `Google Drawings`, `Google Docs`, `Google Sheets`, `Google Slides`, `X`, `Reddit`, maps, and more) open directly as URLs; on macOS Chromium browsers open them in a new tab. Chess, castle and dragon drawing requests (`draw a realistic chess board`, `sketch a 3D chessboard`, `paint a flat chess board`, `draw a 3D castle with brush strokes only`, `draw a dragon`, `paint me a dragon`, typo variants like `open goggle drawing and draw a realistuic chess baord` / `make a dragn`, or phrasings such as `open Google Drawings and draw a realistic chess board`) are handled locally: Maki opens or focuses Maki Paint and the real cursor paints the 3D or 2D board with paint tools, paints the 3D castle with brush strokes only, or paints the brush-only emerald dragon. None of them touches the model, a worker, network, image upload, stamp, or pasted bitmap. Other multi-step requests still go to the model instead of being mistaken for a single app name.
- **Auto-approval**: the app accepts resident approval requests as they arrive. `Stop`, `Esc`, or telling Maki to stop cancels the current turn and pending desktop work.

## Performance notes

- The command bar, polling, and overlay are demand-driven:
  - Idle compact mode polls the gateway about once every 6–7 seconds; active turns poll reply state every 110 ms and events/status much faster only while hot.
  - Instant desktop commands bypass the gateway and model entirely.
  - The desktop executor polls `resident.desktop.pending` every 140 ms only during hot windows and stops when idle.
  - Follow-up history reads only happen during hot windows.
  - Compact snapshots omit tasks, events, memory, and connectors until the surface opens.
  - The full-screen overlay window is hidden while there is nothing to show.
  - Chess-, castle- and dragon-drawing requests do not touch the network or the model. Opening Maki Paint takes roughly 0.15–0.3 s on the first request and later requests reuse the warm window. The live paint batch is 257 cursor actions for the 3D board (about 4.0 s, ~65 actions/s), 230 actions for the 2D board (about 3.6 s, ~65 actions/s), 390 actions for the brush-only castle (about 5.2 s, ~75 actions/s; 278 brush strokes plus Clear/tool/color/size clicks), and 294 actions for the brush-only dragon (about 4.8–5.0 s helper, ~5.1 s total, ~59 actions/s; see the live paint log `variant=dragon actions=294`), measured from the `paint_batch` helper; that is roughly 13–17 ms per real cursor action and more than an order of magnitude faster than a person can paint the same scene by hand. The bar stays open while the cursor is working and collapses as the finished reply lands. The bar's presence window is forced click-through while an instant paint job runs so it can never intercept strokes in the middle of the paint window. Shape-defining outlines are painted as individual two-point brush drags, each brush stroke commits a final segment at the pointer-up position (and the mouse-up is posted twice, 0.9 ms apart, so WebKit cannot coalesce it away), so mouse-move coalescing can never turn a crenellation, wing edge or outline into a stray diagonal; only smooth multi-point curves (castle gate arch, dragon neck/body/wing bones) use paced multi-point drags.
  - Reply placement uses a 128×80 grid of the current screen. A warm capture is taken shortly after launch, when the pointer reaches the notch, and when voice starts; while a turn is working it refreshes in the background. Capturing as an uncompressed BMP and downsampling in-process takes roughly 0.15–0.35 s including parsing, compared with the slower JPEG + `sips` path it falls back to. `open ...` replies wait at most 280 ms for a snapshot of the new screen and otherwise use the latest grid so the confirmation is not held behind a launch animation.
- `computer(action="sketch")` records a bounded `overlay/sketch` resident event. Raw evenly spaced line grids are normalized into the designed `tictactoe` and `chess` ops before rendering.
- Windows uses one persistent PowerShell helper (`MakiInput.ps1 -Server`) so input steps do not pay PowerShell startup and `Add-Type` compilation on every action; a one-shot fallback handles helper restarts. macOS has the same idea now via `MakiInput --server` (one JSON line in, one JSON line out), which cut web-task click latency from ~140 ms/action one-shot to ~30–40 ms.
- macOS typing uses a ~5.8 ms glyph cadence (600 µs key-down hold + 5.2 ms gap): synthetic unicode events at 1.5 ms were dropped by busy Chrome pages (`"Alex"` became `"A"`). Callers should let the UI paint (one animation frame) after a DOM change before aiming the next physical click.

## Dexterity benchmarks

`maki/bench/` holds live, fixture-backed real-cursor benchmarks beyond Maki Paint: a job application (6 text fields, resume picker modal, 3 radio groups, textarea, consent, submit, server receipt) and an email triage inbox (read all 10 messages, apply labels/stars/archive by rule, verify final mailbox state). Both drive Chrome through the same real `MakiInput` helper and verify server-side outcomes; model tokens = 0 and retries = 0.

```bash
.venv/bin/python maki/bench/dexterity.py all --out ~/.machina/maki-bench
```

Live baseline after the persistent helper + typing pacing + paint-settle fixes: job application **PASS, 2.92 s, 21 actions (14 clicks / 7 type), 7.19 actions/s, receipt `NL-2027-0001`**; inbox triage **PASS, 1.69 s, 20 clicks, 11.86 actions/s, 10/10 messages correct**. The one-shot path gives 4.1–4.5 s and 3.8–3.9 s respectively. Recording, screenshots, and reports are under `~/.machina/maki-bench/live/`; see `maki/bench/README.md` for details and the reliability findings.

## Tests

```bash
cargo test
```

Covers sketch normalization, instant command parsing (including site shortcuts and leaving compound prompts for the model), deterministic placement box metrics and quiet-region selection, BMP grid downsampling, desktop step labels/outcomes, UUID request ids, and base64 capture encoding. Debug builds also expose a loopback control endpoint when `MAKI_DEV_PORT` is set for local UI verification; release builds omit it.
