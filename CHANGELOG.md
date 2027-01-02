# Release notes

## 2.10.29 - 2027-01-01

- **120 Hz GPU-composited Maki notch & performance pass:**
  - Measured and audited every Maki CSS keyframe (`9/9` now animate exclusively `transform` and `opacity` on the GPU compositor thread — converted `@keyframes live-bar` from layout-thrashing `height` to `scaleY` and `@keyframes voice-live-pulse` from repainting `box-shadow` to a GPU-composited `::after` ring).
  - Replaced detached CSS `radial-gradient` corner masks and rubber-stretching `scaleX(0.46)` animations with crisp sub-pixel inline SVG concave bezel fillets attached directly to the unified GPU surface layer, pure `#000000` top crown blending seamlessly with the MacBook notch, and deferred marching-squares backdrop rasterization past the 220 ms open morph (eliminating 17 ms+ frame-0 main-thread hitch).
  - Measured physical Apple notch (`hardwareNotchWidth`) and added 36 pt black eye wings on both sides so Maki's eyes visibly wrap outside the physical camera cutout (e.g. `209 pt` cutout -> `281 × 38 pt` pill); auto-upgrades legacy `maki-screen.json`.
  - Upgraded pointer/hover loop from `16 ms + 8 ms` jitter (`41–62 Hz`, 2× `NSScreen` IPC + 2× JSON allocations + 6× mutex locks/tick) to an exact `8 ms` (`120 Hz` ProMotion) loop with cached scalar `FastGeometry` (**1.3 ns/call** release bench — 4 CPU clock cycles), `Condvar` instant IO wakeup (`<50 µs`), parallel 6-way `refresh_knowledge`, HTTP/1.1 Keep-Alive + `TCP_NODELAY` + cached token gateway pooling (**122.3 µs/req** loopback avg), and skipped the wasted pre-prompt `session.history` RPC while tightening reply polling from `110 ms` to `35 ms` (`3.1×` lower reply delivery latency).
- **Maki model selector, shared Machina MCP, and multi-select foldering:**
  - Added model & provider switcher right in Maki's chat header and Control → General (`resident.models.list`, `resident.model.set` with optional default persistence) while keeping raw `session.setModel` restricted from notch tokens.
  - Granted Maki scoped access to Machina's shared MCP server catalog, configuration, connection, and OAuth management (`_NOTCH_MCP_METHODS`), injecting live connected MCP servers into Maki's resident context.
  - Added atomic backend batch thread/folder operations (`resident.threads.move`, `resident.threads.delete`, `resident.folders.create` with `threadIds`, `resident.folders.reorder`) and Maki sidebar multi-select (`⌘`/`Ctrl`-click, `Shift`-click range, Select mode checkboxes, per-folder select-all, `⌘A`, floating bulk bar), pointer-based drag-and-drop (single chat or multi-selected stack onto folders with 450 ms auto-expand, Unsorted, or `+ Drop to create folder`, plus vertical folder drag-to-reorder), double-click inline rename, and live sidebar filter.
- **Continuous hands-free voice, casual Maki persona, permissions persistence, and Windows Maki port:**
  - Upgraded macOS (`MakiVoice.swift`) and Windows (`MakiVoice.ps1`) voice helpers to continuous hands-free conversation mode with 1.1 s silence auto-commit, live steering mid-turn, and explicit exit phrases.
  - Hardened permissions persistence end-to-end: `full` autonomy syncs `sessions.execution_mode` and reconciles session authority across restarts; added `Maki.app` TCC usage descriptions, SHA-256 content-hashed helper builds with shared `SWIFT_BUILD_LOCK` + stable designated `codesign` requirements, live non-cached Screen Recording detection (`--check-screen-recording`) + one-click Relaunch, native 1-click Microphone/Speech Allow prompts (`--request-permissions`), and automatic live permission refresh on window focus and in Control settings.
  - Fixed `maki/build.rs` to watch `renderer/` assets and `machina/resident/setup.py` to detect source freshness and wait cleanly for Maki exit before replacing `Maki.app`.
  - Completed full Windows parity for Maki (`MakiInput.ps1`, `MakiVoice.ps1`, Win32 DPI/cursor/GDI BMP capture/registry login item/settings URIs) and added frontier SWE-bench / OSWorld / deterministic paint verification adapters.

## 2.10.28 - 2026-12-28

- **More than 2× faster everyday interactions:** full 63-task black-box suite **63/63 passed (100%)**, 62/63 clean first try, median **8.54 s** vs **17.64 s** in 2.10.27 (**2.07× faster**, 51.6% less time). An earlier clean run on the same changes hit median **8.05 s (2.19×)** with 60/63 clean. Calculator median **2.66×** faster (7.56 s); download **2.32×**; app smoke **1.87×**; browser reads **1.80×**; app interactions **1.81×**; Discord **1.85×**.
- **Where the time went:** resident coordinator stops after queuing a worker instead of paying a second model round trip; owned auto-safe workers run local desktop/browser-control steps and routine file/shell commands without waiting for the Maki approval-card poll; worker/report turns skip memory/RAG retrieval; app batches, fast typing, launch titles, and prompt handling avoid extra rounds. Calculator uses one Escape + one type/return/read batch.
- **First-try reliability:** batch computer-use accepts common model spellings (`waitMs`/`ms`/action `waitMs`, `value`, `text_only`, `headed`), inherits app/bundle context, resolves bundle IDs to app names, retries transient snapshots/locates, and handles ambiguous search suggestions; browser open reports `prompt_candidates`, rescans late banners, ignores donation banners, and skips redundant prompt/read calls; dialog prompt results now include prompt title/text/app; file tasks use one POSIX shell command with an allowlisted auto-safe fast path; coordinator replies must state concrete verified results and cannot claim file/live state from memory.
- **Actually enforce delegated worker caps:** `task_run_limits` (24 turns / 32 tool calls for desktop workers) was inert because `TaskRunPolicy.stop_reason()` always returned `None`; it now enforces only explicit context-managed overrides while ordinary turns still never self-terminate on counts.
- **Desktop reliability:** fixed Maki.app leaving unwaited `osascript`/`open`/service child processes as zombies (hundreds of notifications exhausted the process table and caused “Resource temporarily unavailable” launch failures). Child processes are now reaped; Maki.app rebuilt and reinstalled. Browser worker tabs auto-close after the task unless the operator asks to leave them open.

## 2.10.27 - 2026-12-27

- **Everyday workflows:** Maki can now create, move, copy, and delete files from plain-language requests, download real files to Downloads, search a site and look up facts, and run in-app searches (Maps, Weather) — in addition to Calculator, dialogs, Settings, Finder, Discord, web reading, cookie banners and app launches.
- **No runaway loops:** workers now break out of repeated read-only observation streaks (e.g. re-reading Maps) and repeated website block/captcha pages, nudging once and then forcing a bounded final answer. Desktop workers are capped at 24 turns / 32 tool calls; browser prompt clicks fall back to a direct DOM click when a re-rendered banner moves between scan and click, and retries stop on blocked sites. Timed-out benchmark prompts are cancelled with `resident.prompt.cancel` so a stuck worker cannot block the next task.
- **Decimals & browser verification:** Calculator guidance specifies normal decimal digit order (`12.5` = 1, 2, ., 5), URL navigation requests cannot be answered from memory without a worker, and browser-read checks require an actual private-browser tool result.
- **Benchmark suite expanded to 63 black-box tasks:** added file operations (4), real PDF download (1), natural-language site search (2), and Maps/Weather app search (2). Quick validation: new 9/9 clean first try (median 11.4 s); regression subset 13/13 clean first try (median 12.8 s). First full 63-task pass: 61/63 (median 17.6 s), both failures Calculator decimals; after the decimal/order guard fixes the targeted rerun was 3/3 clean. Details in `internal/docs/verification/RELEASE_2.10.27.md`.

## 2.10.26 - 2026-12-27

- **On-screen prompt handling:** `computer action="prompt"` lists or clicks native dialogs/alerts/sheets by named choice and verifies whether the prompt was dismissed. Private-browser `browser command="prompt"` accepts `reject`/`accept`/`close` or a label, matches only real consent controls (not news headlines), returns `clicked`/`matched`/`dismissed`, and uses a 12 s element timeout instead of waiting 90 s on a bad selector.
- **Faster, cleaner delegation:** provider rate-limit default raised from 10 to 120 calls/min so steps are no longer paced ~6 s apart after the first few calls; desktop assignments get fresh worker context (no cross-task transcript reuse); coordinator guards catch progress-promise phrasing and live-state claims from memory; `computer run` batches accept up to 16 steps, `read` shows selected controls and caps huge table cells, `get text` without a selector returns body text, and `launch`/`focus` accept bundle/app aliases.
- **Black-box real-world benchmark:** added `maki/bench/blackbox.py` (54 natural-language tasks across Calculator, native dialogs, Settings, Finder, Discord, public web pages, cookie banners and real app launches) with external-evidence oracles and timestamped reports under `~/.machina/maki-bench/`. Full run: **54/54 passed (100%)**, **49/54 clean first try**, median **19.1 s**.

## 2.10.25 - 2026-12-27

- First-try native app control: `read` now returns a compact visible-text view (messages, headings, text fields, newest/last lines + composer survive the cap) instead of a huge full-control dump that triggered artifact paging; terminal `press`/`type` skip window focus when MakiInput reports the app already frontmost; `scroll` has natural `direction`/`amount` parameters again; later steps in a `computer run` batch can omit `ref` to reuse `$last` automatically.
- Worker reuse only considers workers active in the last 15 minutes with <=20k context tokens, so stale/bloated Discord chats no longer get reused for unrelated app tasks. Worker-completion reports wake the delivery loop immediately (0s coalesce + nudge) instead of waiting up to 15 seconds, and chat prompts say to stop once `read` shows the sent bubble.
- Live timings after the pass: Calculator keypad **1.03 s** control loop (5.27 s before, 5.1× faster); Messages smoke **0.944 s** control wall (2.11 s before, 55% faster); Discord smoke **0.312 s** (7.38 s before, 95.8% faster); `press end` in Discord **34 ms** (was 385–8000 ms); text-only `read` **255 ms** with no artifact paging. A fresh Discord read-only task completed in **6.8 s** with two tool calls and zero errors.

## 2.10.24 - 2026-12-27

- Cut headed native app control time by more than half. The `computer` tool and universal live-app benchmark now resolve element bounds once and drive clicks, typing, and key presses through Maki's persistent `MakiInput --server` helper (~20–60 ms per action instead of ~200–450 ms per agent-desktop ref action), with automatic fallback to agent-desktop when the helper is unavailable.
- `computer run` batches now focus the app once and execute clicks/typing/keys through the fast helper while keeping fresh post-action observations; single `type`/`press` actions use the same path. Added `reuse_snapshot` for unchanged layouts, skeleton smoke checks, and `screencapture -l` window captures (~30 ms vs ~0.5 s).
- Worker prompts now direct known multi-step app sequences into one `computer run` batch, cutting LLM round trips.
- Measured Calculator benchmark control loop: **1.15 s** vs **5.27 s** before (4.6× faster); `live_apps.py` message/smoke/discord flows use the same fast click/type/key/snapshot path. Includes the 2.10.23 headed-default, worker-reuse, and chat-app fixes.

## 2.10.23 - 2026-12-27

- Fixed Maki taking two minutes (or failing) on simple app actions like “open Discord send Bloofi hi chud”: native `computer` actions now default to `headed=true`, so Discord/chat composers receive real focus and keyboard input on the first try instead of failing headless `type`/`set_value` retries. Pass `headed=false` only for background semantic actions.
- Fixed worker-session reuse matching so unrelated Maki assignments no longer share a worker with the previous app task because both prompts contain generic boilerplate (`computer`, `tool`, `app`, `launch`, `observe`, `read`, `open`, …). Follow-ups that share the actual subject (for example another message to the same contact) still reuse the existing worker.
- Strengthened resident/worker prompts for chat apps: focus/type in the composer, press Return, verify the sent bubble with `read`, and switch to headed `type` instead of repeating `set_value` after a state mismatch.
- Refreshed the token baseline for the schema default (`tool_schema_default` 1,015, `tool_schema_full` 6,858).

## 2.10.22 - 2026-12-27

- Maki now delegates action requests instead of ending after an acknowledgement: if the resident coordinator replies with a promise like “On it — opening Discord…” without calling `delegate`, the turn is immediately replanned once with an explicit repair instruction. Normal chat and direct answers are unchanged.
- Natural-language and ambiguous browser/search requests now go to the resident LLM instead of the deterministic instant parser; prompts infer the obvious site and missing words and open the site's encoded search-results URL directly in the requested browser.
- Fixed Maki desktop permissions and overlay behavior: stable `com.machina.maki` code-signing requirement so TCC grants survive rebuilds; Settings opens the relevant macOS permission pane; hover no longer triggers screen-capture permission prompts when Screen Recording is unavailable; overlay reply text fades out after a read-time hold.
- The `computer` tool now exposes generic native-app actions for any installed app: `list_windows`, `double_click`, `focus`, `set_value`, `select`, `check`/`uncheck`, `scroll`, `headed`, and a full-tree `read` for static text/values alongside actionable `observe`. Headless `launch` no longer sends the policy-denied `--activate` flag; visible/foreground tasks pass `headed=true`.
- Added `maki/bench/live_apps.py`, a universal spec-driven live-app benchmark: `list --installed`, `inspect --app`, `smoke --app` for any app, arbitrary JSON `spec`, plus built-in `calculator` and `message` tasks. Every selector resolves from a fresh accessibility snapshot and passes only after a fresh verification. Live-verified: Calculator `47*19+126 = 1,019`, Messages send, Discord DM open/send, and universal smoke/catalog.
- Verified end to end through Maki's resident coordinator → worker → `computer` path: “open the calculator app, make it show 12 times 12, read the display to confirm, and tell me the result” returned “Calculator's open and reads 12 × 12 = 144.”
- Refreshed the checked-in deterministic token baseline for the compact generic computer schema: `tool_schema_default` 1,011, `tool_schema_full` 6,854, `capability_catalog_all` 4,788 (11 default / 89 full tools).

## 2.10.21 - 2026-12-26

- Maki is now the single desktop UI: Setup provisions the Rust/Tauri `Maki.app` (from the bundled `maki/` sources), `/agent start` opens Maki, and the legacy Swift `MachinaNotch.app` is stopped and removed. No backward-compatible fallback to the old notch app remains.
- Package source archives now include `maki/` (without Rust build output) and the hosted `web/` sources so package installs can build and launch the new desktop app. The managed service keeps auto-update enabled and checks the published release in the background.
- Maki no longer honors `MAKI_KEEP_LEGACY`; launching it always retires the legacy notch process.
- Hardening from the 2026-12-26 mega-audit: secret redaction now fails closed in harness progress, structured log extras, and restart reasons; team-mode device pairing refuses 503 instead of creating an orphaned ownerless device; Docker preflight is one shared async helper so a hung CLI cannot block the event loop; plugin manifest replacement awaits the old process stop; `Database.close()` detaches the pool before awaiting close; trailing-newline DB identifiers are rejected; optional teardown hooks catch only `ImportError`; missing Maki residents no longer trigger an ownership lookup; stderr pipe close drains buffered output before closing its read fd.
- Strengthened regression tests for edge inputs, self-equality assertions, and zero-assertion history condensation.


## 2.10.20 - 2026-12-23

- Fixed auto-update when the Machina workbench is closed: the detached `machina service` now checks for newer releases in the background (first check after 15 seconds, then every 15 minutes by default), installs the verified release, and restarts itself into the new runtime. Previously only an interactive `machina` launch or manual `machina update` checked for updates, leaving the background service on the old runtime forever.
- Package-install runs now pass the Node launcher and effective auto-update decision to the runtime; service updates also work with older launchers (`.env` fallback plus launcher discovery) and source-checkout services fast-forward clean `origin/main`.
- Explicit `machina update` and interactive launches keep working. `MACHINA_AUTO_UPDATE=0` disables launch and background checks; `MACHINA_AUTO_UPDATE_INTERVAL_SECONDS` and `MACHINA_AUTO_UPDATE_INITIAL_DELAY_SECONDS` override the service cadence. No API contracts changed.

## 2.10.19 - 2026-12-23

- Removed both static PWA shells: `/maki/` and `/pwa/`, along with their routes, assets, tests, docs, and the bundled Bricolage Grotesque font/OFL notice. Both paths now return 404.
- Kept Maki's resident backend, device pairing/tokens, `/api/v1/mobile/*` facade, Web Push, budgets, approvals, receipts, vault, channels, and the native macOS notch app. The hosted web client served by `machina web` at `/` is unchanged; no backend API contracts changed.

## 2.10.18 - 2026-12-22

- `/maki/` PWA redesigned from scratch as a mobile-first private companion. The old cream cards are gone: the new shell is a deep pine-black editorial interface with a self-hosted Bricolage Grotesque variable font, one acid-lime signal color, a redrawn open-orbit mark, and a live dot-matrix field that responds to pointer movement and resident state (pairing reveal, available, working, listening, resting). The field freezes under `prefers-reduced-motion` or the in-app Reduce motion switch.
- Pairing now uses one focused panel with automatic code formatting, a four-tab app shell (Now, Approvals, Journal, Settings), a mobile bottom dock and desktop side rail, a responsive sticky composer, and an honest history fallback when a device key lacks the `chat` scope. The `[hidden]` override bug that left the pairing form on screen after pairing is fixed.
- Now includes the real Maki conversation transcript from `GET /api/v1/mobile/sessions/{id}/history`, safe rich-text rendering for paragraphs, lists, bold, inline code, and fenced code, optimistic prompt echo with active-turn polling, character/state telemetry, and today's budget shown as three live runway meters.
- Approvals keeps allow-once/deny review cards and explicit outbound-send confirmation (approval alone never sends, unknown outcomes are never retried automatically). Journal lists redacted receipts and session activity. Settings adds tactile switches for push-to-talk, reduced motion, privacy indicator, and local speech output, plus push registration and browser unpair.
- New maskable icons, strict-CSP font serving (`machina/api/pwa/bricolage-grotesque.woff2` + OFL license retained), and a `maki-shell-v3` service worker cache. No backend API contracts changed.

## 2.10.17 - 2026-12-22

- Activity › Fleet cards now navigate as a spatial grid: up/down (or `j`/`k`) move between card rows while preserving the column, left/right (or `h`/`l`) move linearly. `Esc` is nested: it first cancels a Fleet prompt or returns from detail to the card grid, then a second `Esc` closes Activity back to Chat.
- Text selection highlights only actual text glyphs in the active skin's contrast-checked colors. Spaces, padding, box-drawing borders, icons and chrome are never painted, and a mouse press on blank background no longer starts a selection.
- Approval cards can no longer freeze behind the mode controls or composer. Keyboard routing restores approval-card focus before decision keys, clicking the review dock claims focus, and typed characters never get diverted into the draft while an approval is pending.
- Delegated subagent permission requests now appear in the visible parent chat, stay bound to the child session id for `approvals.resolve`, and survive navigation/rehydration via parent-scoped pending listings (`approvals.list` with `includeChildren`). Related follow-ups reuse the existing idle child chat instead of spawning duplicates; retention, per-parent cap, and parent compaction clean up idle/failed children while never deleting live claims, pending approvals, resident sessions, or user sessions.
- Context, memory and operational state now self-clean on the hourly maintenance cycle. Cold derived context chunks/archive rows default to 90/180-day retention, weak/duplicate/over-cap memories are trimmed to `memory_max_per_agent` (default 5000), and settled delegated children expire after `subagent_retention_minutes` (1440) or above `subagent_max_retained` (4 per parent). Summaries, documents, checkpoints, pinned facts, Maki's resident session/self-model/core memory/personal projects/growth notes/RSI history are preserved. Legacy configs carrying the old explicit zero retention defaults migrate once and persist; a later explicit zero still disables a pruner. `/context cleanup` and `/memory cleanup [all]` (plus `context.cleanup` / `memory.cleanup` RPCs) run the bounded sweeps on demand.
- The `computer` tool is upgraded with guardrails inspired by Opensky and Freefall: `locate` resolves a control label from a fresh accessibility snapshot, `instant` runs deterministic one-line commands without model parsing, and `run` preflights 1–8 atomic steps, labels risk, serializes desktop input with a non-blocking acting lock, and captures fresh post-action state (with `$last` ref chaining and change detection). Malformed or unsafe steps fail before any input executes.
- Regression coverage added for spatial Fleet navigation and nested Esc, text-only selection and blank-cell presses, approval focus recovery, child approval routing/rehydration, subagent reuse and bounded cleanup, context/memory housekeeping with Maki state preservation, legacy retention migration, and computer guard/batch behavior.

## 2.10.16 - 2026-12-21

- Activity › Fleet now uses a calm live card grid instead of the list/detail split: each card names the harness or work item and shows what it is doing, permissions needed, how to steer/prompt it, and `Enter` opens full details and actions. Run-task, confirm, and prompt inputs render as a focused card over the grid; mouse and keyboard selection stay live.
- Maki's macOS notch is back in the packaged install: `machina setup` now runs desktop provisioning after the installer's non-interactive setup (including updates), and the release setup source includes `notch/` so the native app can be rebuilt and launched. The already-installed app was relaunched; future updates keep it present.
- `/memory` is now an interactive full-screen menu: browse stored memories, learned notes, and pending approvals; add, edit content/category/importance, forget, search, filter, approve/reject, and see RSI revision state. Every change reloads from durable storage immediately, so the next turn sees it without restarting the session.
- Memory writes now embed explicitly added facts (`remember`, `/memory add`, REST/gateway writes, and approval completions), edits re-redact/re-embed/reindex the entity graph, and temporal attention (recency, importance, repeated access, inspired by Caudal-style attention memory) breaks retrieval ties while relevance stays primary.
- When a tool fails repeatedly in a domain, a compact always-in-context lesson is saved automatically (redacted, no extra model call) and RSI proposals are refreshed; these lessons appear in `/memory` → Learned and `/growth` and are managed like other learned notes.
- New `memory.update` RPC and generated contract entries; verification matrix counts updated for the new method.

## 2.10.15 - 2026-12-21

- Fixed upgrades from older package installs: `plan_tasks.goal_id` is added by the additive runtime schema before its index is created, so `machina update`/`machina init` no longer fail with `column "goal_id" does not exist` on existing databases. The runtime schema marker was bumped so installations already at an earlier 2.10.x re-run the fix.
- Corrected the slash-command catalog to report the actual 61 TUI commands and documented `/agent` in `docs/COMMAND_SURFACE.md`, the self-model, and conformance/Lean counts.

## 2.10.14 - 2026-12-21

- Restores Maki's macOS companion, resident runtime, mobile API, and notch integration on top of the terminal harness.
- Hosted web app and loopback hosting (`machina web`): serves the bundled responsive desktop/mobile browser client at `/` with one-command pairing codes for the local browser and phone, multi-session chat, SSE turn streaming/reconnect, steering and cancel, inline approvals, context/artifact inspectors, mode switching including opt-in fail-closed sandbox sessions, confined workspace pins, and the existing scoped mobile API (durable turns, push, Maki resident, team ACLs). Also includes the unified Activity Fleet panel and chat-only Ctrl+A copy/prompt-selection work from 2.10.13.
- Activity's combined `Fleet` tab (shortcut `0`; also opened by `/fleet`, `/harnesses`, or `/harnesses <harness>`) now unifies live harness work with worktrees, ships, triggers, deliveries, and teams in one calmer split panel. One live row per external harness merges interop detection and ACP discovery, with a single quiet summary line for harnesses, connected/running counts, and approvals instead of stacked metric banners. The detail pane shows background jobs with live progress and bounded output, ACP sessions with streamed updates, prompt state, elapsed time, pending approvals, and control-plane evidence. It refreshes every 3s, applies `harness.job` events immediately, preserves selection by stable entry key, labels cached/stale/offline states honestly, and keeps confirmed inline actions (Register, Unregister, Run task, Stop job, Connect/Prompt/Cancel/Disconnect ACP, Approve/Deny, Open session, plus ship/trigger/delivery worktree controls); `r` refreshes, Space expands history/output, PgUp/PgDn scrolls the detail, Esc returns to Chat, and hosts without pages keep the action picker fallback.
- Chat copy and selection now stay inside the chat surfaces. `Ctrl+A` copies only the chat transcript text when the prompt is empty, or selects and copies the whole prompt draft when it has text, and never includes the nav strip, sidebar, composer chrome, or footer; `Esc`/navigation collapse the selection. Dragging with the mouse over the transcript or prompt highlights text with the active skin's contrast-checked selection colors, copies the selected span on release, and the prompt selection is a real edit selection (`Ctrl+C` copies it, Shift+arrows/Home/End extend it, typing replaces it, Backspace/Delete remove it).

## 2.5.1

Security and release hardening pass across the harness and installer.

### Fixed

- Tool arguments and retained artifacts are redacted/refused like tool results; retrieved memory, RAG, archive, and artifact evidence is explicitly fenced as untrusted data.
- Approval decisions and their reusable grants commit in one transaction; approved actions expire (default one hour), and legacy or consumed approvals fail closed.
- OIDC requires an operator allowlist, resolves issuer hostnames before discovery, refuses metadata/private endpoints unless explicitly enabled, and keeps multi-principal deployments behind an explicit shared-workspace opt-in.
- The shared HTTP `/rpc` bridge is limited to session/read methods; host setup, credentials, provider endpoints, workspace roots, skill learning, and other control-plane mutations stay on the local terminal channel.
- Managed PostgreSQL survives container recreation: the installer uses a named volume, aligns the role password through the container's local socket, and never deletes a volume after a failed schema/persist step.
- Existing databases receive the full current schema and runtime migrations, with a long migration timeout instead of the request-path 30-second bound.
- Turn-event sequences recover from missing/behind cursors and concurrent writers without locking the sessions row; A2A message ids are idempotent and cancellation no longer reports a live turn as canceled.
- REST-resolved approvals wake background operations, unstarted SSE streams release their claim, and idle SSE waits send keep-alives.
- Installers pin a release tag, verify `uv.lock` and artifact hashes, refresh an installer-managed update pin, and secure Windows `.env` ACLs with well-known SIDs before writing secrets.
- Release artifacts are built from the tagged, CI-green commit on `main`; the SBOM describes the runtime dependency closure, and the npm/Homebrew launcher artifacts are reproducible and hash-pinned.

## 2.5.0

- Maki’s macOS companion, background runtime, and mobile API now live on the [`maki` branch](https://github.com/kiazh/Machina-Harness/tree/maki).
- The terminal harness keeps delegation, memory, approvals, and OpenSpec. `/plan start` prepares a task prompt for the operator to send.
- The README lists the terminal, CLI, and server entry points and puts installation first.

**Changes screen: review each prompt, not each commit.**

### Fixed

- A broad turn that reaches its task-run turn or tool-call budget now gets one tool-free checkpoint answer instead of failing with no result. The report names what was verified and what was not; delegated research workers can then use the existing bounded continuation rounds to fill the gaps.
- HTTP approval resume for `edit_file` no longer raises `TypeError`; the rebuild passes only the canonical `build_request` fields, so an approved edit can actually resume.
- Approved edits and overwrites bind the target's base revision: the digest includes a hash of the bytes the human reviewed, and execution re-hashes before writing. A file changed during the approval wait is refused instead of edited. This is digest v3; pending v2 approvals require a fresh review after upgrade.
- `python -m <writer>` (for example `python -m ruff --fix .machina/...`) is reviewed like the writer itself; the sensitive-path classifier now unwraps `python`/`python3 -m` as well as `uv run`.
- Local Ollama is discoverable again: routing called a nonexistent `OllamaProvider.reachable()`. The probe is a short, non-constructing TCP check.
- Approvals resolved by another process now wake the owning turn: the gateway polls the durable row while also waiting on its local future.
- Memory forgetting is wired: consolidation applies the configured low-importance/per-agent cap, preserving explicitly important and quarantined rows. Audit and usage rows have age-based retention (`0` keeps them forever).
- `machina init` no longer repeats its table-wide legacy normalization and ACCESS EXCLUSIVE constraint swap on every Compose start; both run once behind a `schema_meta` marker.
- `install.sh` now exits nonzero and refuses the success banner when `machina init` failed.
- `host.credentials` and `interop.run` are refused on the shared HTTP gateway; the local stdio TUI keeps both.
- A dead Python gateway triggers a bounded UI relaunch (two attempts, one-second delay) instead of a terminal offline screen.
- Release tags are checked against `pyproject.toml` and `machina/__init__.py`, and the smoke suite runs before artifacts are signed.
- Docs now report the real counts (177 RPC methods, 27 events, 48 tools, 146 config keys, 862 local tests), the generated contract path, and the current TUI layout.

- Changes now keeps each chat's evidence separate: switching chats clears the list, late list responses cannot replace the new chat's rows, and a stale poll cannot erase a review just run from this UI.
- A diff file omitted by the 512 KiB budget is fetched by path when selected, so it no longer reads "No textual diff recorded".
- Fix handoffs mark a finding handled only after delivery, and a locally retained prompt reads **Queued** instead of **Sent**. Clearing handled findings never offers them again.
- Approvals keep navigation live: a dialog hidden by the dock no longer blocks Activity/Changes, Quick Open hides while the dock is up, and the state chip survives a 40-column strip.
- Editor tab close cells, wheel targets, short viewports, and approval evidence below 24 columns now stay inside their bounds.
- `Ctrl+C` cancels a running reply from Activity or Changes.
- All 73 palettes clear WCAG AA (4.5:1) for every text role against the terminal canvas; the default `codex` skin was using a background token as secondary ink at 1.58:1.
- Chrome labels are single-line and terminal-safe: hostile session titles, model names, completion labels, diagnostics and approval fields can no longer inject rows, control bytes or a split escape. Diff path traversal through `path` is rejected.
- Malformed gateway frames are normalized or dropped at the boundary: missing tool names/ids/results, non-string text, and unidentifiable approvals can no longer crash the renderer or open an unbound card.
- A corrupt snapshot manifest with non-numeric counters now degrades to zero instead of breaking the whole Changes list.
- The gateway is spawned once per UI launch; the early boot start and `App.start` no longer orphan a second Python process.

### Added

- Opt-in structured debug log for the UI (`--log` / `MACHINA_UI_LOG` / `MACHINA_UI_DEBUG`): NDJSON, level-filtered, redacted, rotating at 5 MB, covering RPCs, screens, sessions, Changes, approvals and render failures. The gateway's existing DEBUG log now includes workspace snapshot/review summaries.
- `Alt+←` and `Alt+→` move through Activity, Chat, and Changes; `Esc` returns to Chat. Plain arrows still edit text. `/changes` opens the current chat's changes, and blank chats have none.
- Per-prompt change history. Each completed turn that changed a file stores its prompt, provider/model, file list, `+/-` line counts, and a stable end-of-turn copy, so a later prompt editing the same file cannot rewrite an earlier row's diff.
- Three evidence views: **Files**, **Diff**, and **Review**. Keys: `↑/↓` prompt, `[`/`]` file, `1/2/3` or Tab view, `PgUp/PgDn` scroll, `r` rules review, `m` model review, and `x` cancel.
- Review runs attached to a prompt through `changes.list`, `changes.diff`, `review.start`, `review.get`, and `review.cancel` RPCs. The deterministic `rules` engine covers conflicts, credential-like values, debug breakpoints/prints, unfinished markers, broad exception handlers, `shell=True`, disabled TLS verification, world-writable permissions, dynamic execution, URL credentials, and truncated-diff disclosure. The `model` engine sends line-numbered, delimited diff data to the session's current provider/model; invalid or truncated output and provider failures are recorded as failed reviews, and partial coverage or omitted findings stay visible. `review.get` restores the full finding list when the Changes index carries only a bounded preview.
- `n`/`p` selects a finding. **Fix in Chat** sends or queues a repair in the same chat without replacing the draft. **Clear handled** hides sent findings without offering them again. A rerun reviews the original snapshot, not the repaired files.

### Changed

- The turn engine is decomposed by seam: `agent.py` shrank from 3,067 to 698 lines behind new `agent_support`, `context_prep`, `llm_calls`, `tool_batch`, `tool_results`, `react_loop`, `turn_phases`, `turn_state`, and `post_turn` modules. The tool batch is split into four phases behind a `ToolBatchHost` Protocol, and a 12-scenario golden-trace harness pins event order and terminal shapes. Behavior is unchanged.
- The terminal UI's Activity/status and Changes/review clusters now live in `ui/src/app/status.ts` and `ui/src/app/changes.ts`; `app.ts` dropped from 5,399 to 4,576 lines. A deterministic 36-frame/14-key golden harness pins layout and navigation.
- A persistent command strip keeps the Activity, Chat, and Changes tabs and session context visible across all three screens.
- The composer is a framed input card now: a rounded border, the accent `❯` inside it, and an accent frame while the composer owns focus. The full-width acid rule and hairline are gone.
- Approvals use one shared rounded-card primitive: a titled evidence card in the transcript and a matching decision card above the composer, with a padded interior, a thin border, a raised fill, and a full-width accent bar on the current choice. The hand-drawn square frame and the flat rule-based dock are gone.
- Activity and Changes put the list beside the selected evidence on wide terminals and above it on narrow ones. Activity previews command output; Changes wraps long diff lines.
- The workspace defaults to chat and editor side by side where space permits. `Alt+1/2/3` selects chat, editor, or split; the explorer opens on demand. The music bar remains one line.
- Snapshot manifests now record the prompt, route, per-file change kind, additions/deletions, and an end-of-turn copy. No-op writes are dropped; ignored paths remain as an honest disclosure.
- Command and remote RPC registries expose 53 slash commands and 176 JSON-RPC methods.

### Fixed

- Runaway tool loops now stop with a typed failure instead of burning the turn. The controller detects the same successful tool + exact args repeating three times, more than ten terminal/`list_files` directory listings without a read or edit, and more than twelve `session_recall` / `session_recall_window` calls. The exact-action counter resets after an edit; ordinary `read_file` / `search_files` exploration remains unbounded. These guards apply to chat turns too; repair-only turn and tool-call caps are unchanged.

## 2.4.2 - 2026-11-24

**Delegation survives a broken provider key.**

### Fixed

- **Subagents no longer inherit a dead provider route.** A free Hermes parent's model is now sticky for delegated children across *all* providers, not just other Hermes routes. The router ranks from "a key exists", so an unfunded DeepSeek key (HTTP 402) or an invalid OpenRouter key (HTTP 401) used to outrank the working free model; every child then failed before doing any work. An explicit agent-definition pin still wins.
- **Provider failures say what happened.** A failed turn now reports the HTTP status, provider/model and the fix ("Check the provider credential", "Add credits or switch provider/model") instead of the generic "LLM provider error. Check server logs."
- Test isolation: the local `MACHINA_HARNESS_MODEL*` overrides no longer leak into command-shape tests.

### Changed

- **Approvals no longer expire by default.** `approval_timeout` now defaults to `0`, meaning Machina waits for the human until they approve, deny, or stop the turn. Leave the screen for an hour and the card is still there. Set a positive value only when you deliberately want an unattended timeout; the previous 300-second default expired pending approvals. The setting accepts `0` through unbounded seconds.

## 2.4.1 - 2026-11-24

**Harness chats keep the conversation.**

### Fixed

- **Streamed answers no longer break into one word per line.** Hermes emits token-level `text` events; Machina rendered each as its own line. Token text is now concatenated verbatim, while tool/system events keep their own lines.
- **The final answer is no longer duplicated.** When the streamed log already ended with the answer, the completion used a raw substring check that failed across line breaks and appended the answer again. Both the transcript and the stored message now compare normalized text.
- **Harness child chats keep their conversation.** Each turn used to start a fresh harness session, so "can you retry" had no context. Machina now stores the harness session id on the child session and resumes it: Hermes with `chat --resume <id>`, OpenCode with `run --session <id>`. The id is persisted as soon as it appears, so a later turn continues even if the previous run was interrupted.
- **Headless runs cannot stall on a prompt.** Hermes runs with `--oneshot --yolo --accept-hooks`; OpenCode runs with `--format json --auto`. Previously a tool approval or clarify prompt had no TTY to answer it and the run sat until the deadline.
- **Long research turns get time to finish.** Harness chat turns are bounded at 10 minutes instead of 5; the deadline error is unchanged for shorter delegated runs.

### Changed

- **Model policy: DeepSeek only.** Machina never silently switches to another vendor's model to recover a run. The automatic replacement list only considers DeepSeek ids, and a provider-suggested model is adopted only when it is DeepSeek. `MACHINA_HARNESS_MODEL` (or `MACHINA_HARNESS_MODEL_<PLATFORM>`) pins the model used for a harness run.
- OpenCode runs now use `--format json`, so Machina captures the session id and renders `→ tool` / `← output` progress; the final answer is the concatenated text events.

### Activity screen

- Rebuilt the Activity surface for scanning: a `Machina · Activity` header with live/idle and freshness, filled filter pills, uppercase section bands with per-section counts, aligned `STATUS`/`UPDATED` columns, relative timestamps, and a `❯` selection marker.
- The inspector is now a proper details pane: title, state/section/age chips, project/detail/runtime/queue rows, and a count-labelled log block with a one-line hint that says whether Enter opens the conversation or toggles logs.
- Number keys `1–7` switch filters, the footer shows the current key map, and narrow terminals split into a list plus an inline Inspector instead of one long scrolling column.
- Empty sections and empty inspectors explain what they are waiting for instead of showing blank space.

## 2.4.0 - 2026-11-24

**Two-way harness chats.**

### Added

- Harness child sessions are now real two-way chats. Opening one from Activity and sending a message forwards it to the same harness platform as a background job; the answer streams back into that child transcript and is stored in history.
- Only harness-backed sessions get this behavior. Native delegated subagent sessions remain inspection-only.
- Session serialization exposes `harnessPlatform` so the UI can distinguish the two.
- Harness chat turns acquire/release the same durable turn claim as normal turns, so concurrent sends are still fenced.
- **Live harness output.** The shared bounded runner now streams stdout/stderr chunks to the job as they arrive (redacted, line-buffered). Activity shows the latest line and the last 20 live lines; a two-way harness chat streams the same output as `message.delta` before the final answer. This applies to every run-capable harness (OpenCode, Codex, Hermes, and any future platform using the shared runner).
- **Harness "thinking/doing" log in the chat.** A two-way harness chat keeps the streamed log in the transcript and appends the final answer, instead of replacing the log when the turn completes. The same log is stored on the child session, so reopening it shows what the harness did.
- **Hermes streams structured progress.** Hermes now runs as `hermes chat --query-file - --format stream-json` (prompt on stdin), and Machina renders its events as `model: …`, `→ tool: …`, `← tool: …` lines. The final answer is taken from the structured `result` event, so raw JSON never reaches the transcript.

### Fixed

- Streaming reads now use un-buffered byte reads. `read(n)` on a text pipe blocked until the child exited, so every harness looked silent until it finished; output now arrives line by line for all platforms.
- Hermes model fallback: when the provider reports exhausted credits, Machina skips the provider's suggested paid model, tries the live free models in a reliable order (fast ones first), refuses to start an attempt with less than 12 seconds of budget left, and remembers the last model that worked for the rest of the process. The first Hermes run after start recovers in about 30 seconds; later runs use the working model immediately.
- Retried-attempt provider prose ("didn't answer after 3 attempts", "free period has ended", billing notices) and `session_id:` lines are filtered out of the chat/Activity output, so a recovered retry no longer looks like a failure.
- A harness job publishes its terminal status only after its last progress flush and transcript store; polling never observes a half-finished completion.

## 2.3.0 - 2026-11-24

**Harness jobs become real child chats.**

### Added

- Every background harness job now creates a child chat session parented to the session that started it. The task and bounded result are stored as transcript chunks, so Activity → Agents/Sessions can open the run and read what happened.
- Activity Enter on a harness job row opens its child chat; the child also appears as an agent row after the family refresh.
- Question notifications: a harness completion that reads like a request for direction ("which one?", "need more direction", etc.) is flagged `needs_input`, shown as **“Harness X is asking: …”**, and marked `needs input` in Activity.
- `harness.job` snapshots now include `owner_session_id`, `session_id`, and `needs_input`.

### Changed

- `harness_jobs.start` is async (it creates the child session first). The tool and gateway background paths await it; the run still starts immediately after.

## 2.2.2 - 2026-11-24

**Session-workspace validation fix.**

### Fixed

- A plain chat session has no `desktop_workspace_root` pin. `/harnesses` and
  tool execution treated “no pin” as an invalid workspace and surfaced
  `Session workspace is invalid; select its folder again`. Harness runs now
  fall back to the configured workspace; explicit absolute pins still win.
- Legacy relative pins are resolved against the configured workspace instead
  of failing every harness/tool call for that session.

## 2.2.1 - 2026-11-24

**Keyboard-freeze hardening for slow commands.**

### Fixed

- `/harnesses` Run a task can never fall back to the old foreground path: it now requires a session and always starts a background job, so the "Consulting Hermes… waiting" freeze cannot occur.
- A slow slash command no longer swallows every key indefinitely. The command keeps the keyboard for its 1.5s dialog window; after that, ordinary typing reaches the composer while Enter/Esc stay reserved for the command. This protects any future long-running command, not only harness/delegation paths.

## 2.2.0 - 2026-11-24

**Background harness subagents and Activity navigation.**

### Added

- Activity screen: Enter on an agent or persisted-session row opens that session; Space still expands the retained logs. The footer says which key does what.
- External harnesses can run as background subagents. `harness_delegate` defaults to `background=true`, returns a job id immediately, and keeps the main agent usable; `harness_job` lists/reads/waits for jobs. Jobs appear in Activity under Harnesses with bounded output, and a `harness.job` event posts a completion notice in the visible session.
- `/harnesses` Run a task now starts a background job and returns immediately instead of blocking the client for the whole harness deadline.

### Changed

- `/delegate` is fire-and-forget: the command returns at once and prints the validated child result when it finishes, instead of holding `commandRunning` (and swallowing every key) until the delegation completes.

### Fixed

- Harness runs enforce one overall deadline across model-hint/free-model retries instead of granting each attempt the full timeout.

## 2.1.1 - 2026-11-24

**Dynamic tool loading and Hermes delegation patch.**

### Fixed

- `tool_load` now actually widens the next model step's schema surface. Tool execution runs in a child `asyncio` task, so the old `ContextVar` assignment was discarded when that task finished; the loaded set is now a shared per-turn value, and a regression test crosses the task boundary.
- `machina harnesses run hermes` now recovers from retired/paid model failures: it retries once with the replacement Hermes names (for example `switch to 'stepfun/step-5-preview'`), and when the account has no credits for that model it retries with a live `:free` Nous model instead of failing the delegation.
- Delegated children keep a free Hermes parent's route, and `route_task` filters paid Hermes candidates for any free session/global route (including MCP/headless callers). Free proxy rows are zero-cost in the routing inventory.
- Kiro one-click startup injects the detected `KIRO_CLI_DB_FILE` and the loopback `PROXY_API_KEY` into the gateway child, so a freshly provisioned checkout starts instead of failing with "No Kiro credentials configured".
- `machina status`, MCP `machina_status`, and HTTP status now start the idempotent runtime probes before reporting, so a first call shows `chat provider: ready` instead of `unknown`.

## 2.1.0 - 2026-11-23

**Hermes proxy detection and a more forgiving Kiro launcher.** See the [2.1.0 release notes](internal/docs/verification/RELEASE_2.1.0.md).

### Added

- One-click Hermes setup (`/auth hermes` or `machina auth hermes setup`): detects the CLI on macOS, Linux, and Windows, runs the official installer when missing, opens the OAuth consent window, then starts the proxy automatically once `hermes proxy status` reports ready.
- `/auth kiro setup` now provisions the gateway instead of printing a checklist: it clones the official checkout into the configured/default directory, creates its private venv, installs `requirements.txt`, seeds `.env`, and starts the proxy in the background.
- The `hermes` provider exposes the proxy's live `/v1/models` catalog in the CLI (`machina providers models hermes`), the gateway model picker, and connected-model routing. `MACHINA_HERMES_PROXY_AUTOSTART`, `MACHINA_HERMES_PROXY_PORT`, and `MACHINA_HERMES_PROXY_PROVIDER` control the lifecycle.
- The runtime reports Hermes readiness with the exact sign-in command when the CLI is installed but no upstream is authorized, instead of failing a turn.
- Kiro gateway detection now accepts `main.py`, `server.py`, `app.py`, `run.py`, `kiro_gateway/main.py`, and `src/main.py`, plus checkouts in `~/Downloads`/`~/Desktop` and next to the current directory. A missing launcher lists every accepted entrypoint and points at `MACHINA_KIRO_GATEWAY_COMMAND`.

### Fixed

- `/models` no longer crashes when a provider returns a differently shaped catalog row (the first Hermes rows used `model` instead of `id`). The gateway emits the shared `id`/`displayName` shape and the picker coerces/drops malformed rows defensively.
- `/auth` opens instantly: the main menu no longer waits on Kiro's TCP/CLI probe or Hermes' `hermes proxy status` subprocess. Status is fetched only after choosing an account, or by `/auth status`.
- Hermes startup is serialized, adopts a live Machina-owned proxy instead of respawning it, and closes the parent log descriptor after spawn (one handle per restart is no longer leaked).
- The Hermes proxy is stopped only when Machina started it; an externally managed proxy is left untouched.
- `HERMES_PROXY_API_KEY` is registered as an optional secret, so a token-protected proxy can be used without exposing the value in `config.yaml`.

## 2.0.1 - 2026-11-22

**Verification and diagnostics patch.** See the [2.0.1 release notes](internal/docs/verification/RELEASE_2.0.1.md).

### Fixed

- Connector ids derived from Windows executable paths now work on every host, not only on Windows.
- The host setup plan follows the inspected host platform, so Windows/WSL autostart and SSH steps are planned consistently from Linux, macOS, and tests.
- Config validation failures now raise a typed `ValidationError` (still `ValueError`-compatible), so the gateway can show the actionable message instead of a bare `ValueError`.
- Invalid `MACHINA_DB_MIN_POOL`, `MACHINA_DB_MAX_POOL`, and `MACHINA_DB_TIMEOUT` values now fail with a named, typed error.
- The external regression suite follows the 2.0 typed `Gateway.call` seam instead of importing the removed private `_RpcGateway`.

### Added

- `machina debug logs` prints the tail of a Machina log file (`gateway.log` by default), so a hidden turn traceback is one command away on Windows, macOS, and Linux.
- Untyped turn failures now point at `machina debug logs` instead of reporting only the exception class.

### Verification

- Repository smoke suite green on macOS.
- External suite updated for the typed gateway seam and run against PostgreSQL + pgvector.
- CI pin advanced to the matching DevTools commit.

## 2.0.0 - 2026-11-22

**The daily-driver major release.** See the [2.0.0 release notes](internal/docs/verification/RELEASE_2.0.0.md).

### Highlights

- OpenCode-parity workflow: snapshots/undo, opt-in formatters, project config, MCP administration, ACP, background service lifecycle, shell completions, authenticated API client, plugins, update, and rollback.
- Runtime improvements: compact prompts, on-demand tool schemas, memory graph, growth/RSI revisions and feedback, deterministic model routing, parallel delegation, steering, `ask_user`, and repair-controller safeguards.
- Provider and integration work: provider-first MCP with OAuth and exact approvals, OIDC, OpenAPI 3.2.1, A2A 1.0, CloudEvents, OTLP traces, SBOMs, and account management for ChatGPT, Grok, Copilot, and Kiro.
- UI and operations: Status tab, command reports rendered as Markdown, 73 deduplicated themes, cross-platform installers, host setup, and release-artifact hygiene.
- Auto-update now handles shallow installer clones, dirty checkouts, local commits, dependency refreshes, re-exec, and rollback.

### Breaking and compatibility changes

- The built-in `opencode_session` provider and `opencode-proxy` command were removed.
- Multi Auto is the default routing mode; explicit model/provider pins remain authoritative.
- The `onedark` alias and `catppuccin-macchiato` theme were removed; `one-dark` and the remaining Catppuccin variants stay.
- Internal evidence, audits, parity notes, and evaluation tooling moved under `internal/` and are excluded from release artifacts.

### Full change list

- Repository hygiene: moved engineering evidence, audits, parity notes, benchmark/evaluation tooling, and research fixtures under `internal/`, and excluded that tree from wheel, sdist, and Docker build contexts. No runtime behavior changed.
- Added project instruction loading from global and workspace `AGENTS.md`, platform-aware macOS/Windows keybinding fallbacks and labels, OpenAPI 3.2.1 with protected docs, opt-in CloudEvents SSE envelopes, A2A 1.0 agent-card and task bridge, read-only `machina audit`, optional OTLP/HTTP trace export, and a CycloneDX 1.7 release SBOM.
- Added optional OIDC resource-server authentication (`.[oidc]` extra) with issuer/JWKS verification, API-key fallback, and OIDC principal binding for approvals.
- Added a persistent temporal/entity memory graph with deterministic extraction, relation edges, bounded graph expansion, and the same agent/category/quarantine/date filters as flat retrieval.
- Reduced the always-on prompt: ordinary turns use a compact capability brief instead of the full feature manual, and provider tool schemas project bounded prose while preserving every parameter, type, default, enum, and range. Windows compound commands now auto-select Git Bash when installed (avoiding failed POSIX-style `;`/`ls` probes), and the system prompt tells the agent to run focused tests without output pipes and report immediately after verification. Factory agents now start with a core tool surface plus `tool_load`; the compact catalog loads missing schemas on demand. The per-turn skill query-expansion model call is now opt-in (`MACHINA_SKILL_QUERY_EXPANSION_ENABLED=0` by default), and a schema-version marker skips repeated runtime DDL after the first successful upgrade. The measured Machina exact-answer path is 2,923 prompt tokens / ~3.3s, and the code-repair path is ~18.2k prompt tokens / ~12.1s (median of five trials), with all code trials verified. Once a repair edit has passing verification evidence, the next model step is forced tool-free so the agent reports instead of rerunning tests or inspecting diffs.
- Added gVisor (`--runtime runsc`), Kata (`--runtime kata-runtime`), Kata-Firecracker, and WASI (`wasmtime`) sandbox backends, including configurable runtime names and a no-network module contract for WASI.
- Added a lazy console entry point: `--help` renders a static command table and invoking a command imports only its feature module. Added reusable evaluation gates for Promptfoo, Ragas, DeepEval, and saved metric baselines, plus keyless Sigstore signing and SLSA build provenance on tagged releases.
- Performance cleanup: `/mcp`/CLI provider imports are lazy, `machina --version` bypasses the Typer stack, status-tab slow sources refresh every 15s instead of every 3s, tool arguments/shell rows are bounded, unchanged now-playing polls no longer repaint, and transcript readers no longer fetch discarded embeddings. Also removed the duplicate `/overview` command, fixed the `/settings` alias shadow, removed dead UI helpers, and added release gates for editor backup files.
- Removed the built-in `opencode_session` provider and `opencode-proxy` command: the local OpenCode session bridge is text-only, so it is no longer exposed in the `/model` catalog. Grouped model pickers now retain a provider heading for every group that has a matching row during search, including the `Hermes proxy` category.
- Queued guidance now behaves like steering at the next safe boundary without cancelling already-running tools: the model keeps the current task context, incorporates the new instruction, and replans. Added the `ask_user` tool and `question.asked` / `question.answer` flow for inline multiple-choice questions with an optional custom answer.
- Firecrawl's default connector now uses the hosted MCP OAuth endpoint (`https://mcp.firecrawl.dev/v2/mcp-oauth`) instead of assuming a local bridge on port 3000. The menu shows the full cached catalog rather than stopping at 20 rows, and Composio/Composio-app tool slugs are parsed into familiar `Gmail · Fetch emails`, `GitHub · Create an issue`, and `Google Drive · List files` labels with markdown-free descriptions.
- Connected MCP connector IDs and cached tool names now enter the model's runtime context, and `@provider` mentions route normal prompts to `mcp_list` / `mcp_describe` / `mcp_call` instead of being treated as unavailable. Wired `mcp_call` tool rows render as `@vercel · List projects` (never the raw namespaced wire name). A command-in-flight input guard keeps `/mcp` loading from stacking slash autocomplete under the opening menu.
- Added a full-page **Status** tab: `Ctrl+N` then ←/→ instantly swaps between Chat and Status; the page shows active agents, shell jobs, recent tools/MCP calls, MCP servers, external harnesses and queued work. `/activity` opens it, and `/activity list` retains the actionable menu. Leader-key releases/repeats and Ctrl+T auto-repeat are handled without dropping the pending shortcut. The page now uses a grouped activity list with a selected-item inspector, selectable rows with expandable local logs for sessions, agents, shells, tools, MCP servers and harnesses, clickable filter tabs, and click-to-expand rows.
- Escape now requires two deliberate presses to stop a running reply (the first shows an armed hint); Ctrl+C remains the immediate stop path.
- Added `Ctrl+Shift+E` as a browser-safe file-explorer toggle; Chrome/Edge reserve `Ctrl+T` (new tab) so the page never receives it. The far-right explorer grip and `/explorer` remain available. Also optimized host SSH/firewall inspection and made all tmux targets exact so starting/stopping a host cannot prefix-match and kill another session. Installing a Windows client key now disables SSH password authentication, the SSH firewall also covers the Tailscale IPv6 range, and Cloudflare guidance requires a named Tunnel with Access instead of a public quick tunnel.
- Added the `/host` command and host gateway methods: one-shot setup/repair, live setup progress, status, browser credentials, client instructions, start/stop/restart, advanced options, client SSH key onboarding, and restart-safe resume. On Windows the setup installs or repairs a WSL2 runtime, Tailscale, OpenSSH restricted to the tailnet, a logon entry, and the `ttyd` browser bridge; on Linux/macOS it uses native tmux. Client instructions cover macOS, Windows, and Linux. Starting the host asks whether to host the current Machina session (preserving the conversation, and mirroring the terminal when already in tmux) or start a new one, and the choice can change on every start without rerunning setup. `/host` also reuses an existing tmux session, and `machina host stop` leaves a borrowed session running. See `docs/REMOTE_HOST.md`.
- Added `machina host`: a persistent tmux shell running the terminal UI with a loopback-only, token-protected `ttyd` browser bridge, plus `start`, `status`, `url`, `attach`, and `stop` commands. The gateway remains local to the host; reach the shell through SSH forwarding, Tailscale, or Cloudflare Access.
- `/mcp` now opens the centered, searchable overlay used by `/keys` instead of the bottom picker. Curated providers are headers with clean provider-relative tool labels and `ready` / `approval` / `blocked` status; no `needs_approval` wire spelling is shown. Selecting a tool prefills an explicit `@provider` request, configured authorized HTTP servers reconnect in the background at startup, and the menu reads cached catalogs without contacting providers. There is no separate Connect, Disconnect or Logout action: an unauthorized provider offers **Authorize**, and **Remove server** is the complete cleanup. `/mcp <url>` and the `mcp_connect` tool still accept a pasted link without a name, deriving the id from the URL.
- Fixed menu section headers being dropped by the app's display sanitization, which had turned grouped picker headings into selectable rows.
- Full-repository audit: fixed `machina doctor`'s launcher import, removed a deleted UI test from CI and added a path guard, made the sdist include shared contracts while excluding the review archive (8.99 MB -> 2.47 MB), tightened the Docker build context, stopped treating `0.0.0.0` as loopback, stopped now-playing/timers and released editor caches on gateway exit/replaced previews, deleted zero-caller UI helpers and duplicate generated events, and recorded the remaining architecture/performance backlog in `internal/docs/audits/2026-11-16-full-repo-audit.md`.
- Every turn now carries a generated capability index covering all surfaces, mechanisms, built-in tools, providers, and vocabularies, plus the exact callable set; the new read-only `harness_catalog` tool returns the full detailed inventory, and a local test pins it to the live registries.
- Cached update checks now report their last result on every launch (for example, "Machina is up to date. Last checked 3m ago") instead of staying silent for 15 minutes.
- Launch update status is no longer hidden by unrelated `git fetch` calls; only Machina's own check marker counts toward the 15-minute cache.
- Interactive launches now show an animated update status (checking, updating, refreshing dependencies, or up to date) before the UI opens.
- Added deterministic connected-model routing across every credentialed provider: role- and task-specific planner/supervisor/worker/utility hierarchies, single-model route copying, multi-model role selection, cost tiers, route pins, fallbacks, `machina route`/`machina routes`, and in-chat `route_explain`/`model_inventory`.
- Made **Multi Auto** the default routing mode and moved the Multi Auto / Single Model switch to `/routing mode`. Selecting it writes `orchestration_mode=multi_model`, `model_selection=auto`, and automatic explicit-parallel delegation; the current model remains the session/planner anchor. Bare `/routing` opens the same picker, `/models` keeps a visible routing-mode shortcut, and `/routing <prompt>` remains the explanation surface. Added `Ctrl+N` then `T` as an explorer fallback when a terminal captures `Ctrl+T`.
- Stopped browser-verification loops: `web_verify`/`browser_verify` now return a failure-first report under the tool cap (failed checks + counts, not every passing check), artifact pages and verification results get their full bounded budget instead of a truncated 1,000-char preview, and artifact paging gets one nudge even outside repair tasks. An empty model response with no tool calls now retries once and then fails explicitly instead of silently completing.
- Added a validated parallel delegation plan: explicit "in parallel" requests in `multi_model` mode (or `single_model` with `single_model_auto_parallel=true`) are planned once, JSON-validated (cycles, duplicate artifact ownership, task count), and executed by a dependency-aware first-wave scheduler up to `worker_count` (0=auto, 20+ supported, 64 cap). At most `max_worker_routes` worker routes are reused to preserve cache and review coherence; the selected supervisor route performs a bounded final synthesis with a deterministic fallback, and paused workers are reported as awaiting approval rather than completed.
- Added `worker_transport=native|proxy|mcp`; MCP plans run through an installed OpenCode/Codex/Hermes harness and report each task's route/status. Worker count and concurrency defaults now support eight active workers (64 cap).
- Added `opencode_session`: a text-only local bridge to OpenCode's v2 session API, including free Zen models that direct HTTP rejects, with real cache-read/write usage mapping and `machina opencode-proxy` for an OpenAI-compatible loopback facade. Tool-using work is explicitly kept on native/proxy or MCP routes.
- Added real headless-browser verification (`browser_verify`, `web_verify`) for loopback web artifacts: DOM assertions, clicks/forms, reload/localStorage, viewport changes, failed resources, console and page errors. Successful browser evidence now counts for repair/web-build verification gates.
- Added a cached live capability inventory for installed harnesses (`harness_features`): available OpenCode models/agents/auth/MCP, Codex MCP/plugins, Hermes MCP, with staleness and no secrets persisted. OpenCode's entitlement-aware model list now feeds the session bridge inventory instead of the public catalog.
- `machina usage` now reports prompt-cache capability separately from counters. Kiro is labeled `unsupported` (zero reads mean "not reported", not a miss); OpenCode session cache reads/writes are reported with uncached-input accounting.
- Extended the direct-provider HTTP timeout to five minutes so reasoning models are not aborted mid-thought, and made `harness_status` distinguish its read-only inspection effect from the session's write permission.
- Fixed the end-to-end Kiro workflow: explicit CLI provider/model choices now pin to the session, delegated children inherit the parent route when the specialist does not override it, and empty post-tool model responses retry with a fresh tool-free summary or a tool-enabled continuation instead of ending with no answer.
- When a request explicitly asks for parallel independent tracks, the default delegation policy now prefers two disjoint workers rather than collapsing the work into a serial plan; subagents are told to use workspace-relative paths.
- Raised the default completion budget to 16,384 tokens so reasoning models can finish after a tool result, and made verbose CLI output UTF-8-safe on legacy Windows consoles.
- Fixed normal build prompts being treated as read-only or entering the lean repair loop: explicit parent mutations release worker no-edit instructions, build+review requests stay coding tasks, and repair prompts that request skills/delegation keep those tools.
- Made `list_agents` search space-separated specialty terms instead of requiring one exact substring.

- Auto-update now compares `origin/main` history instead of release version numbers, so commits merged between releases fast-forward a clean checkout.

- Added a deterministic TaskRun controller for repair turns: phase tracking, turn/tool caps, repeated-failure stops, and one-shot no-edit, artifact-paging, job-polling, and finalize nudges.
- Added a cumulative repair token budget (`MACHINA_REPAIR_TOKEN_BUDGET`, default 1,000,000; `0` disables) and pressure-based stale-result condensation.
- Added a lean repair toolset (`MACHINA_REPAIR_LEAN_TOOLS`, default on) so web, memory, delegation, and skill-install tools do not bloat every repair request; set `0` to restore the full catalog.
- Counted successful direct behavior checks as verification evidence, added `machina usage --json`, and copied Harbor usage into `AgentContext`.
- Fixed Git Bash child `PATH`/preflight so Git's `grep`/`sed` tools are available, rejected local paths in `web_extract`, and skipped generated/dependency directories in content search.
- Forced LF checkout for ECC skill/agent resources so their manifest SHA-256 hashes verify on Windows as well as Linux.
- Added canonical benchmark ledger/lockbox support, clean-history benchmark isolation, and the 2026-11-12 held-out verification record.
- Reduced interactive startup latency: the no-subcommand CLI now avoids importing the full command surface, auto-update checks are reused for 15 minutes, gateway startup reads `.git/HEAD` directly instead of spawning `git`, and Python gateway boot overlaps the Node UI module load.
- Made `/models` open from warm catalogs: the picker asks for cache-only catalog rows (no live ChatGPT/named-provider discovery), warms the grouped result for repeated opens, and leaves live discovery to `/models catalog`.
- Added guided empty states for `/activity`, `/output`, `/sessions`, and `/context` so a first-run or unused view explains how to create activity instead of showing a blank or terse result.
- Rendered those guidance responses as a framed “next steps” panel, using the same adaptive width and wrapping rules as assistant responses.
- Made the auto-update check cache work in git worktrees (including Windows/macOS worktree layouts) and added cross-platform smoke coverage for the lightweight entry point, startup/update paths, and guidance panels.

## 1.2.14 — 2026-10-25

- Composer paste sanitization also covers non-bracketed paste paths (for example right-click paste in Windows Terminal), not only bracketed paste and Ctrl+V. Extended-colour SGR forms such as `[38:2::r:g:b m` are stripped as well.

## 1.2.13 — 2026-10-25

- `/auth` provider menus now always offer **Sign in** (re-authenticate), even when already signed in; **Sign out** remains alongside it. This lets an imported Codex credential be replaced without first signing out.
- Untyped agent-turn failures now include the exception class name (for example `RuntimeError`) so a remaining ChatGPT failure can be diagnosed without exposing arbitrary exception text.

## 1.2.12 — 2026-10-25

- Composer paste now also strips literal SGR mouse reports (`[<35;44;19M`-style) that Windows terminals can leave in copied text, in addition to ANSI color sequences. Raw mouse reports are ignored if a host delivers one as input.

## 1.2.11 — 2026-10-25

- Composer paste now strips terminal SGR/ANSI control sequences, including literal colour residue copied from a terminal, before the draft is created. Pasted prose, paths, and line breaks are preserved.

## 1.2.10 — 2026-10-25

- `/auth` now opens a provider/action menu instead of printing a status card; select a provider, then sign in, sign out, import, or inspect status.
- Windows now-playing detection and transport controls use the native System Media Transport Controls API through WinRT, so the music bar works with Windows media sessions.
- Legacy Windows Ctrl+Arrow encodings are normalized for the composer/editor; failed agent turns now include the redacted typed provider error so subscription failures are actionable.

## 1.2.9 — 2026-10-24

- The interactive launcher now checks `origin/main` and fast-forwards a clean source checkout, then re-executes into the updated code. `MACHINA_AUTO_UPDATE=0` disables it; dirty checkouts are left untouched.
- `/auth` is now an interactive subscription menu for ChatGPT, Grok, and GitHub Copilot: select a provider, then sign in, sign out, import, or inspect status.
- Windows now-playing detection and transport controls use the native System Media Transport Controls API (`winrt`), so the music bar works with Spotify, browsers, and other Windows media sessions.
- Normalized legacy Windows Ctrl+Arrow encodings to the standard xterm sequences; composer/editor word motion continues to accept Alt+Arrow as a fallback.
- Successful `/auth` sign-in activates the matching provider and a catalog model for the current session and future launches, addressing turns that kept using the previous provider after login.
- Failed agent turns now include a redacted provider error detail instead of only the generic `agent turn failed` notice.
- Clarified model naming: OpenAI ships GPT-6.1 Sol, but Luna remains GPT-6 Luna; the picker keeps `gpt-6-luna` rather than inventing a `gpt-6.1-luna` id.

## 1.2.8 — 2026-10-24

- When winget cannot install Docker Desktop, the Windows installer now downloads Docker's official signed installer and runs it silently instead of giving up.
- Added `MACHINA_AUTO_INSTALL_DOCKER=0` to opt out of automatic Docker Desktop installation.
- Documented the remaining hard requirement: Docker Desktop needs WSL2/Hyper-V and may require administrator approval or a reboot; without it, a native PostgreSQL server must already provide pgvector.

## 1.2.7 — 2026-10-24

- `machina init` now creates a missing database and enables `vector` and `pg_trgm` on an already-reachable PostgreSQL server instead of failing with `database "machina" does not exist`.
- The Windows installer detects an occupied PostgreSQL port and provisions the Docker container on the next free port (typically 5433), updating `DATABASE_URL` and `MACHINA_DB_PORT` together.
- The database lifecycle honors `MACHINA_DB_PORT`, so later `machina` launches start the alternate-port container correctly.
- The Windows installer now fails with a clear error when the database is not ready instead of printing “Machina is installed” after a failed `machina init`.
- Docker installation failures now explain whether winget was unavailable and what to install manually.
- Re-running the installer from inside an existing checkout now fast-forwards the repository first, so installer fixes apply instead of silently reusing stale code.

## 1.2.6 — 2026-10-24

- The Windows installer now detects a virtualenv created by a different Python version and rebuilds it, avoiding ABI-broken extension packages.
- The installer verifies `typer`, `asyncpg`, and `fastapi` imports after dependency installation and rebuilds the virtualenv once if any package is incomplete or corrupt.
- Documented the repair command for an existing broken Windows virtualenv.

## 1.2.5 — 2026-10-23

- Pinned Typer below 0.21.2 so fresh Windows installs do not pull the new `annotated-doc` dependency and fail at startup with `ImportError: cannot import name 'Doc'`.
- Re-running the installer downgrades an existing broken Typer installation in the Machina virtual environment.

## 1.2.4 — 2026-10-23

- `machina`, `machina serve`, and `machina init` now start Docker Desktop/Engine when needed, then start or create the managed `machina-db` PostgreSQL container automatically.
- A newly created container receives a generated password, a persisted `DATABASE_URL`, an automatic schema initialization, and an `unless-stopped` restart policy.
- The Windows installer now starts Docker Desktop and attempts a winget install of Docker Desktop when it is missing; the Bash installer starts Docker Desktop/Engine before provisioning.
- Kept native/external PostgreSQL untouched; `MACHINA_DB_MANAGE=0` still opts out.

## 1.2.3 — 2026-10-22

- Added `machina stop`, which shuts down the HTTP server first, then the TUI/gateway, and finally the installer-managed PostgreSQL container after the last client releases its lease.
- Long-lived TUI and `machina serve` processes now register database leases; concurrent clients prevent an early database stop.
- A normal TUI exit now stops the managed Docker database when no other Machina client is running; the next start relaunches it automatically.

## 1.2.2 — 2026-10-22

- Added a native Windows PowerShell installer (`install.ps1`) with no WSL requirement.
- The Windows installer can install missing Git/Python/Node with winget, create the venv, bootstrap dependencies, start a pgvector Docker database, run schema initialization, and add the venv Scripts directory to the user PATH.
- Windows users can now use `irm https://raw.githubusercontent.com/kiazh/Machina-Harness/main/install.ps1 | iex` as the primary install command.

## 1.2.1 — 2026-10-22

- Installer now retries transient clone failures, handles WSL/Windows explicitly, and produces a working venv when `ensurepip` is missing by bootstrapping pip.
- Added the Machina install banner and animated download indicator.
- README now surfaces WSL/Git Bash requirements for Windows users.

## 1.2.0 — 2026-10-21

- Model picker now uses the bundled models.dev catalog for built-in providers, with current names, context windows, efforts, and descriptions.
- Reworked grouped picker headers and rows: provider names in section headers, display names as labels, and compact model/context/effort descriptions.
- Grok subscription menu includes the current Grok variants and remains separate from the xAI API-key provider.

## 1.1.1 — 2026-10-21

- Cleaned the model picker to one current row per family and removed legacy duplicates.
- Added Grok subscription variants: Grok 4.7 Build Fast, 4.6, 4.5, 4.3, and Grok Build 0.1.

## 1.1.0 — 2026-10-21

- Updated curated model fallbacks and context windows from the models.dev catalog: GPT-6.1, Claude Sonnet/Opus/Haiku 5.x, Gemini 4, Grok 4.7, DeepSeek V4 Flash, Mistral Large 4, Qwen 3.8, and DeepSeek V4.1 Flash.
- Added Grok subscription OAuth via xAI's device flow (`machina auth grok login`), a `grok` provider over the Grok CLI Responses proxy, and `/models` fallback rows.

## 1.0.0 — 2026-10-21

First open-source release of Machina as a self-hosted agent harness.

- Terminal UI, CLI, HTTP API, MCP, PostgreSQL context/memory, permissions, jobs, skills, and provider integrations.
- Bounded MCP subagent delegation (`machina_agents`, `machina_delegate`, `machina_delegate_many`).
- Full-code review hardening across gateway framing/backpressure, approval redaction, memory/job ownership, extension-tool digest binding, MCP result bounds, session fork archives, OAuth cleanup, audit permissions, SoulSpec export ownership, quick-open containment, and LSP lifecycle handling.
- Release validation: 6,502 backend tests passed (2 skipped), 1,165 UI tests passed, Docker image/CLI smoke passed, wheel/sdist isolated-import checks passed, and GitHub Actions CI (backend, UI, Docker) passed.
- Known limitations: self-hosted only; no hosted service, production SLA, backup/restore certification, or guarantee for every provider/account combination. Review the release notes before use.

## 0.2.0 — development release (historical)

- Fullscreen terminal UI with themes, framed results, exact approval controls and quieter motion.
- Interactive persona editing, persisted runtime learning and feedback/revision restoration.
- Agent selection before delegation and checked, confirmed session deletion.
- 42 curated offline ECC skills and 71 default ECC subagent roles, with upstream licenses and hash manifests.
- Shell sequencing through the shared permission parser and model-capacity-based context handling.
- Default MCP SDK, saved installation-local server configuration, interactive connection management and lazy broker-bound native calls. OAuth browser authorization (Authorization Code + S256 PKCE) is supported for HTTP servers; HTTP credential profiles remain deferred.
- Consolidated CI, source/wheel resource checks, vendored-data lint exclusions and removal of tracked environment backup artifacts.
- Opt-in, independently gated semantic response caching for auxiliary/read-only calls, prompt-cache modes with an enforced minimum prefix, protected learned-compression spans on both complete and streaming calls, shadow telemetry, local startup warmers, and read-only `machina optimization` status/economics commands. All response-path modes default off; model selection and authority are unchanged.
- Resumed sessions now continue with native user/assistant history after a sawtooth compaction boundary; stable turns stay append-only for provider prefix caches, evicted turns fold into a durable summary, and the dynamic tail prunes cold tool output to single-line tombstones.
- Hot-path sweep: linear tool-call pair detection, bounded skill-token and metric-label caches, a single-query document-excluded compaction aggregate, retained embedder-close tasks, event-driven terminal completion, and corrected request-projection default documentation.
- MCP subagent delegation: `machina_agents`, `machina_delegate`, and `machina_delegate_many` let OpenCode/Codex orchestrate durable Machina child agents; batches allow up to 20 tasks in bounded waves (`max_delegate_concurrency`, default 4).
- Debug/dead-code/performance sweep: constraint detection runs once per task descriptor, continuity trimming drops a partial leading turn in one slice, and compression memoizes fallback token counts per chunk.
- Repository-performance follow-up: bounded manifest and repo-source reads, malformed-cache recovery, stale-path cache pruning, awaited LSP restart-task shutdown, and a pre-mutation overlap guard for head-to-head run destinations.
- Full-code review fixes: one-reservation ownership across wrapped providers, sanitized media metadata, editor Ctrl+C selection routing, tab-width cache invalidation, session-scoped mode responses, blank-query skill filtering, and MCP batch mode-ceiling propagation.
- Keep the workspace Problems section composed when the composer slash menu changes chrome height, instead of letting the first popup open clip it.

This candidate has not been published or deployed. See [release readiness](internal/docs/verification/RELEASE_READINESS.md) for evidence and open deployment gates. Runtime adaptation does not train neural weights or authorize self-editing.
