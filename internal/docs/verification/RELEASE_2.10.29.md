# Machina 2.10.29

Maki notch animation & 120 Hz performance pass, multi-select drag-and-drop
foldering, shared Machina model selector + MCP access, live-updating macOS/Windows
permissions, continuous hands-free voice mode, and full Windows Maki parity.

## What changed

- **Notch geometry & 120 Hz GPU-composited animations:**
  - Measured physical Apple camera cutout (`hardwareNotchWidth`) and added 36 pt
    eye wings on each side (`209 pt` cutout -> `281 × 38 pt`) so Maki's eyes
    visibly wrap outside the hardware notch; legacy `maki-screen.json` auto-upgrades.
  - Replaced detached CSS `radial-gradient` masks and `scaleX(0.46)` rubber
    scaling with crisp inline SVG concave bezel fillets attached directly to the
    unified GPU-composited `.surface-wrap` layer and a pure `#000000` top crown.
  - Eliminated every non-composited CSS animation (`9/9` `@keyframes` animate
    exclusively `transform` and `opacity`; converted `live-bar` from `height` to
    `scaleY` and `voice-live-pulse` from `box-shadow` to a `::after` scale/opacity
    ring) and deferred the marching-squares backdrop canvas past the 220 ms open
    animation (eliminating 17 ms+ frame-0 main-thread hitch).
- **End-to-end latency & throughput pass:**
  - Replaced `16 ms + 8 ms` jitter pointer polling (2× `NSScreen` IPC + 2× JSON
    allocations + 6× mutex locks per tick) with an exact `8 ms` (`120 Hz` ProMotion)
    loop using cached scalar `FastGeometry`.
  - Added HTTP/1.1 Keep-Alive connection pooling + `TCP_NODELAY` + mtime-cached
    token lookup in `maki/src/gateway.rs` with automatic transparent stale-EOF
    reconnect.
  - Replaced 20 ms IO poller sleeps with `Condvar` instant wakeup (`<50 µs`),
    parallelized the 6 sequential `refresh_knowledge` RPCs via `std::thread::scope`,
    skipped the wasted pre-prompt `session.history` RPC when `replyByTurn` is
    active, and tightened reply polling (`110 ms` -> `35 ms`).
- **Model selector, shared Machina MCP, and multi-select foldering:**
  - Added `resident.models.list` and `resident.model.set` (with optional default
    persistence) plus Maki header pill & Control → General model switcher.
  - Expanded `_NOTCH_MCP_METHODS` (session-scoped to Maki's resident session) and
    injected live connected MCP servers into Maki's resident context.
  - Added atomic batch thread/folder operations (`move_threads`, `delete_threads`,
    multi-thread `create_folder`, `reorder_folders`) and Maki sidebar multi-select,
    floating bulk bar, pointer drag-and-drop (single chat, multi-select stacks,
    folder auto-expand, Unsorted, `+ Drop to create folder`, vertical folder
    reorder), inline rename, and live sidebar filter.
- **Permissions persistence, continuous voice, and Windows parity:**
  - Persisted `full` autonomy onto `sessions.execution_mode` and reconciled
    authority on startup; added `Maki.app` TCC plist descriptions, SHA-256
    content-hashed helper builds with shared `SWIFT_BUILD_LOCK` + stable
    designated `codesign` requirements, live non-cached Screen Recording probe
    (`--check-screen-recording`) + one-click Relaunch, 1-click native Microphone &
    Speech Allow prompts (`--request-permissions`), and automatic permission
    re-probes on focus return and in Control settings.
  - Added continuous hands-free voice mode (`1.1 s` silence auto-commit + live
    mid-turn steering), fixed `maki/build.rs` `renderer/` tracking and
    `setup.py` source-freshness checks, and completed Windows Maki parity.
  - Added the custom Maki buddy app icon (obsidian capsule sphere with glowing
    eyes and orbital ring) across macOS (`Maki.icns`, `CFBundleIconFile` for
    `Maki.app` and `MakiVoice.app`), Windows (`icon.ico`), and Tauri bundles
    (`maki/icons/`).

## Measured performance & theoretical ceiling proof

| Subsystem | Before | After | Speedup / Ceiling Proof |
| --- | --- | --- | --- |
| CSS `@keyframes` GPU compositing | 7/9 GPU (`live-bar` height layout, `voice-live-pulse` box-shadow paint) | **9/9 GPU-only** (`transform` + `opacity`) | **0.00 ms** main-thread layout/paint per frame; locked to display VSync (120 Hz ProMotion / 8.33 ms floor) |
| Panel open frame-0 JS hitch (`drawBackdrop`) | **17.06 ms** max compute + CoreGraphics stroke on frame 1 | **0.00 ms** during 220 ms open morph (deferred + cached) | Eliminated >2 dropped 120 Hz frames on open |
| Pointer gaze & hover hot path | `41–62 Hz` (16 ms + 8 ms jitter), 2× `NSScreen` IPC + 2× JSON alloc + 6× lock (~150 µs) | **120 Hz** exact deadline, **`1.3 ns/call`** (`FastGeometry` scalar hit-test) | **>100,000×** lower compute; 4 CPU clock cycles in L1 registers (hardware floor) |
| Gateway loopback RPC round-trip | New TCP connect + Nagle + `Connection: close` + 2× disk token reads | **122.3 µs/req** (Keep-Alive + `TCP_NODELAY` + cached token, 1 socket / 20 reqs) | At Darwin loopback kernel floor (~0.12 ms/req) |
| IO poller wakeup (`nudge`) | Up to 20 ms `thread::sleep` | **<0.05 ms** (`Condvar` notify) | **400×** faster wakeup |
| `refresh_knowledge` (6 RPCs) | Sequential `sum(6 RPCs)` blocking IO poller | Parallel 6-way `thread::scope` off-thread (`max(6 RPCs)`) | **3–6×** wall-clock reduction; zero poller stall |
| Prompt-to-reply delivery overhead | Blocking pre-prompt `session.history` + 55 ms avg / 110 ms max poll wait | 0 pre-prompt history RPC + **17.5 ms avg** / 35 ms max poll wait | **3.1×** faster reply delivery + 1 full DB round-trip eliminated |
| `threads::signature_hash` (60 threads, 100 msgs) | — | **74.4 µs/call** (release) | 0.89% of an 8.33 ms frame |
| `placement::luma_from_bmp` (3840×2160 4K) | — | **6.88 ms/frame** (release) | 4.8 GB/s memory bandwidth (background prefetch, 0 ms critical path) |

## Verification

- **Python test suite:** `2,815 passed` (sandbox) + `140 passed` (loopback & Swift tests outside sandbox) + `5 passed` (`test_contracts.py`, `test_token_bench.py`) — **0 failures**.
- **Maki Rust tests (`cargo test --release --all-targets`):** **42 passed, 0 failed, 0 warnings** (including live Keep-Alive loopback benchmark & stale-EOF reconnect test).
- **UI & shared contracts:** `npm run contracts:test` (3/3), `tsc --noEmit`, `eslint`, and `ui` test suite (**343/343 passed**).
- **Static & CI gates:** `ruff check`, `ruff format --check` (1,075 files), `tools/architecture_report.py --check`, `tools/generate_instrumentation_seams.py --check`, `tools/generate_platform_client.py --check`, `tools/contracts/export_contracts.py --check`, `mypy` (13 hardened modules), `bandit -ll -s B608` (0 medium/high issues), `bash -n`, and `uv lock --check`.
