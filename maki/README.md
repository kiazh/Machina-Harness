# Maki desktop

Cross-platform desktop companion for Machina, built with Rust and Tauri v2 (no Node or Electron runtime is shipped). It runs on macOS and Windows and keeps Maki's identity: a black notch with the split white capsule eyes, a normal arrow pointer that Maki moves for desktop actions, and replies drawn directly on screen.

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

Maki talks only to the local Machina gateway (`http://127.0.0.1:8000`) with the notch token in `~/.machina/notch.token` (or the `MACHINA_NOTCH_TOKEN` environment override). `MACHINA_GATEWAY_URL` can point at another loopback port, and `MACHINA_HOME` overrides the `~/.machina` state directory. On macOS the app retires the legacy `MachinaNotch` process unless `MAKI_KEEP_LEGACY=1`. Native helpers are compiled on demand into `~/.machina/maki-bin` when their Swift sources are newer than the binaries.

## Architecture

- `src/main.rs`: Tauri setup, tray, global shortcuts (`CmdOrCtrl+Shift+Space` to open, `CmdOrCtrl+Shift+M` for voice), window lifecycle.
- `src/windows.rs`: notch and overlay window placement, hardware notch metrics, hover/glance/panel transitions. The presence window is a fixed transparent canvas centered at the top of the display; the notch plate and surface live inside it and the window never moves or resizes on hover or collapse, which prevents a one-frame WebKit viewport lag from shifting the plate. Outside the active pointer region the window ignores mouse events so clicks pass through. On macOS the window class overrides `constrainFrameRect:toScreen:`, raises the strip to screen-saver level, and joins every Space so the plate covers the real cutout instead of being clamped below the menu bar.
- `src/state.rs`: in-memory core state, settings persistence, compact/full snapshot contract for the renderer.
- `src/gateway.rs`: loopback-only std `TcpStream` HTTP/RPC client, token refresh per call, chunked responses, and `machina service start` recovery.
- `src/turns.rs`: prompt turns (`resident.prompt` → `resident.reply`/history fallback), queueing, Stop/Esc/"no" cancellation, screen capture attachments for screen questions, follow-up and overlay drawing.
- `src/poller.rs`: adaptive status/events/knowledge polling, auto-approval, question handling, pointer forwarding and presence recovery.
- `src/desktop.rs`: resident desktop action executor (claim, per-step active check, overlay pointer, helper calls, finish).
- `src/native.rs`: macOS/Windows input helpers, cursor position, permissions, notifications, screen capture, launch-at-login.
- `src/voice.rs`: voice shortcut state machine around `MakiVoice.app` (macOS) or `MakiVoice.ps1` (Windows).
- `src/sketch.rs`: normalizes raw evenly spaced line grids into the designed `tictactoe` and `chess` ops.
- `renderer/bridge.js`: maps `window.maki` calls/events onto Tauri IPC; the rest of `renderer/` is the shared HTML/CSS/canvas UI.

## Interface

- **Notch**: matches the real hardware notch on macOS (for example 209×38 on this 14-inch MacBook) using `NSScreen` safe-area and auxiliary top-area metrics cached in `~/.machina/maki-screen.json`; falls back to a 264×32 notch on displays without one, and a compact 148×34 pill on Windows. The eyes follow the pointer, blink, flatten offline, and narrow while Maki works.
- **Command bar**: hovering or clicking the notch opens a chamfered ink-blue plate directly under it in the Volt theme (cold white type, electric lime signal). It contains one prompt line, a reactive dot-matrix field that bends and heats around the pointer, a live status readout, a voice shortcut hint, and a `Manage` link. Pressing Enter keeps the bar open with a working pulse until the reply lands, then collapses it so the reply stays on the glass. The eyes stay solid and never blink away.
- **Voice**: `⌘⇧M` on macOS (or click `⌘⇧M talk` in the bar) starts and stops dictation; listening shows live partial text in the input. macOS uses an ad-hoc-signed `MakiVoice.app` with on-device `SFSpeechRecognizer` (microphone and Speech Recognition permissions are requested on first use). Windows uses `System.Speech` through `MakiVoice.ps1`. Silence, a second shortcut press, or Esc ends a session.
- **Manage sheet**: a single secondary view for tasks, settings, voice, connectors, memory, personal projects, workers, activity, identity, and machine facts. No tabs or dashboard is shown by default.
- **Screen overlay**: a transparent, always-on-top, click-through window. It stays hidden when empty. It draws plain replies in system sans with no underline, hand-drawn brush strokes for sketches, tic-tac-toe boards, and ice/ink chessboards. Maki does not draw a fake pointer: desktop actions move the real system cursor and click directly, while a quiet ring on the overlay marks clicks.
- **Instant desktop commands**: common one-step commands run locally in milliseconds without a model round-trip: `open <app or URL>`, `click` / `double click` / `right click` / `click X Y`, `type <text>` (quote it if it reads like a task), `scroll up/down [N|page]`, `press <chord>`, `zoom in/out`, `undo`, and `next/previous tab`.
- **Auto-approval**: the app accepts resident approval requests as they arrive. `Stop`, `Esc`, or telling Maki to stop cancels the current turn and pending desktop work.

## Performance notes

- The command bar, polling, and overlay are demand-driven:
  - Idle compact mode polls the gateway about once every 6–7 seconds; active turns poll reply state every 110 ms and events/status much faster only while hot.
  - Instant desktop commands bypass the gateway and model entirely.
  - The desktop executor polls `resident.desktop.pending` every 140 ms only during hot windows and stops when idle.
  - Follow-up history reads only happen during hot windows.
  - Compact snapshots omit tasks, events, memory, and connectors until the surface opens.
  - The full-screen overlay window is hidden while there is nothing to show.
- `computer(action="sketch")` records a bounded `overlay/sketch` resident event. Raw evenly spaced line grids are normalized into the designed `tictactoe` and `chess` ops before rendering.
- Windows uses one persistent PowerShell helper (`MakiInput.ps1 -Server`) so input steps do not pay PowerShell startup and `Add-Type` compilation on every action; a one-shot fallback handles helper restarts.

## Tests

```bash
cargo test
```

Covers sketch normalization, instant command parsing, desktop step labels/outcomes, UUID request ids, and base64 capture encoding. Debug builds also expose a loopback control endpoint when `MAKI_DEV_PORT` is set for local UI verification; release builds omit it.
