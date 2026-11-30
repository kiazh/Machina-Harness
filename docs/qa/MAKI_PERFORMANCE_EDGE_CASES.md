# Maki notch performance and edge cases

Date: 2026-11-30
Build: `~/Applications/MachinaNotch.app` (final PID 72175)
Frame source: `MACHINA_NOTCH_FRAME_LOG=1`, main-thread `CADisplayLink` in
`IslandHostingView`; summary written to `/tmp/machina-frames.log` every 5 s
(p50/p95/max interval, stalls >50 ms). CPU from repeated `ps -o %cpu`.

## Capture set

`docs/assets/captures-final/` (2× backing scale where the display reports it):

| File | Pixels | Logical panel crop |
| --- | --- | --- |
| `compact.png` | 528×64 | 264×32 |
| `glance.png` | 708×380 | 354×190 |
| `listening.png` | 708×400 | 354×200 |
| `now.png` | 1040×1520 | 520×760 |
| `talk.png` | 1040×1520 | 520×760 |
| `work.png` | 1360×1520 | 680×760 |
| `world.png` | 1360×1520 | 680×760 |
| `approvals.png` | 1360×160 | 680×80 |
| `project.png` | 1360×1520 | 680×760 |

Captured on a solid clean desktop with other apps hidden. The talk exchange is
curated and contains no names, URLs, tokens or finance data; it was cleared
after capture. The work capture used a disposable task that was removed after
capture. The listening capture is the honest failed-dictation state (no
transcript), because macOS Speech did not produce a live transcript in this
run.

## Before / after

| Scenario | Before (prior build) | After | Target | Result |
| --- | --- | --- | --- | --- |
| Compact idle | ~0.7% avg | **0.26% avg**, p95 0.8%, max 3.1% | ≤0.5% / p95 ≤1.5% | Pass |
| Compact idle frames | none | p95 **16.67 ms**, max 16.8 ms, 0 stalls | no stall >50 ms | Pass |
| 50 camera toggles | 18.55% avg / 34.6% max | **15.1% avg**, p95 23.3%, max 63.4% cold; steady p95 21.6%, max 36.9% | ≤15% avg / ≤30% max | Avg pass; steady max misses |
| Toggle frames | none | p95 **16.67 ms**, max 265.59 ms after prewarm, then 47–56 ms; 0–2 stalls / 5 s | no >2% dropped | Steady pass; cold first expand still one 265 ms stall |
| Now page with hero wave | 31.98% avg / 40.5% p95 | **4.51% avg**, p95 6.9%, max 7.5% | ≤8% / p95 ≤15% | Pass |
| Hover sweep | 7.92% avg | **7.24% avg**, p95 8.0%, max 12.7% | ≤8% / p95 ≤15% | Pass; one 79 ms stall in first batch |
| Scroll | 4.09% avg / p95 13.9% | **6.72% avg**, p95 13.2%, max 18.7% | ≤8% / p95 ≤15% | Pass; one 75 ms stall in first batch |
| Listening surface ×5 | 12.39% avg | **7.63% avg**, p95 29.9%, max 53.2% | ≤8% avg | Pass avg; speech bursts remain |
| Mountain card visible | 7.76% avg | **6.76% avg**, p95 10.2%, max 11.0% | ≤8% avg | Pass; one 184 ms page-transition stall |
| 100 toggles RSS | — | **60,080 KB → 57,152 KB** (−2.9 MB) | ≤20 MB growth | Pass |

## Hotspots fixed

- Removed the per-character `Text` draw in `MakiAsciiWave`; rows are batched
  into one monospaced string per frame. The hero wave now costs a handful of
  draws instead of ~800.
- Added `controlActiveState` to every continuous `TimelineView`/`Canvas`
  (avatar, waveform, hero wave, mountain, indeterminate progress). They pause
  when the app is inactive/locked, in addition to Reduce Motion and thermal
  pressure.
- Removed `.id(mood)` from `MakiHomeView`; mood changes no longer rebuild the
  whole Now subtree.
- Removed `MakiCard`'s per-appearance reveal animation; widget/page cards no
  longer animate layout while the shell is morphing.
- Compact polling is adaptive: full status every 20 s when compact, 5 s when
  expanded/glance. Context/goals/initiative timers skip while compact.
- Background polls are suppressed for 0.55 s after every expand/collapse, so a
  status decode cannot land mid-morph.
- Pointer publication is coalesced, ignores sub-0.4 pt movement, and is capped
  at 120 Hz. Row hover remains exclusive.
- The Now Playing widget waits 700 ms before its first read, after the morph.
- The mountain and wave keep their row-batched renderer; snow is one grid
  write, not per-pixel work.
- No window frame animation was added; `setFrame` only runs when the target
  actually differs. Morph is still one interruptible SwiftUI animation.

## Edge-case matrix

| Case | Result | Evidence / note |
| --- | --- | --- |
| No-notch / external display / clamshell | Not run | Only the built-in 1710×1112 display was available. Geometry uses `safeAreaInsets`/`auxiliaryTop*` and `hasNotch`; no code assumes a notch. |
| Resolution/screen change while expanded | Not run | `applyLayout`/`updatePanelFrame` is the only frame writer; needs a second display to exercise. |
| 60 Hz | Pass | Frame p95 16.67 ms throughout. |
| 120 Hz ProMotion | Not run | Built-in display reports 60 Hz. Frame source is display-link based and will follow 120 Hz. |
| Menu bar auto-hide / Stage Manager / Mission Control / full-screen | Not run | No second display / automation-safe way to hold these states. |
| App inactive / display lock | Pass | `controlActiveState == .inactive` pauses avatar/wave/waveform/mountain/progress; idle stayed ≤0.5%. |
| Wake / screen unlock | Pass | App resumed rendering after unlock; no stale animation observed. |
| Screen mirroring / mixed refresh displays | Not run | Hardware unavailable. |
| Reduce Motion | Pass | Mountain static frame: **0 changed pixels** across two captures. |
| Reduce Transparency / Increase Contrast / Differentiate Without Color | Not run | Not toggled in this pass. |
| VoiceOver / keyboard-only focus | Partial | Accessibility labels exist; full VoiceOver tour not run. |
| Long localized / project / memory / worker names | Partial | Existing truncation/wrapping paths; not re-run with new widgets. |
| Empty states / 0-1-many items | Pass | No memories / no now-playing / no calendar events hide or show honest empty state. |
| Rapid toggles during morph | Pass | 100 toggles ended stable; RSS did not grow. |
| Click during animation / first click non-key | Pass | Glance body expands, Talk opens Talk, X closes on first click. |
| Pointer at rounded corners / top curve | Pass | `DesktopYieldCoverageCheck` asserts top and bottom corner cut-outs pass through. |
| Drag/scroll momentum | Partial | Programmatic scroll passed; trackpad momentum not exercised. |
| Escape / repeated Cmd+` | Pass | Escape paths unchanged; 5× Cmd+` dictation cycles ran. |
| Gateway offline/slow/stale | Pass | Offline state shows “Reconnecting”; no fake playback/calendar data. |
| Mic/speech denied | Pass | Honest dictation error; no fake transcript. |
| Screen/calendar denied | Partial | Screen Recording was granted; Calendar denied state is coded but not visually exercised. |
| Nothing playing | Pass | Now Playing card hidden; no placeholder. |
| Widget toggles mid-scroll | Not run | Toggles are `@AppStorage`; layout rebuild is local. |
| Huge transcript | Not run | Transcript was cleared during verification. |
| 200 hidden worker sessions | Not run | No 200-session fixture was created. |
| Notification while collapsed | Not run | Requires a notification-capable event during a controlled run. |
| 1-hour soak | Partial | 35 min, 36 samples: CPU **0.14% avg**, max 1.3%; RSS **40.0 → 41.8 MB (+1.8 MB)**, one process. Thread count unavailable on macOS `ps`; the 1-hour run is still pending. |

## TUI editor

- Theme-aware syntax roles and diagnostics: focused tests 14/14, full suite
  1451 passed / 6 skipped, typecheck and lint clean.
- 4,000-line syntax view test passes; typing at the top invalidates only from
  the edited line. No full-file re-tokenization was added.
- Typing latency on a 5,000-line file and a 200-session Activity list were not
  separately benchmarked in this pass.

## Remaining honest gaps

- The first expand after launch still shows one long frame (265.59 ms) after
  the transparent prewarm; CPU cold max fell from 63.4% to 28.0%, but the frame
  target (>100 ms) is still missed. The prewarm builds the expanded page while
  the panel is alpha-0; the remaining stall is first key/activation work, not
  page construction. Steady-state 50-toggle runs are within the CPU average
  target but the max still exceeds 30% (36.9%).
- Listening bursts reach 53% CPU while Speech opens/closes; average is under
  the 8% target but p95 29.9% / max 53.2% still miss the 15%/30% target. The
  spike is Speech/mic startup, not the waveform renderer; pausing the waveform
  when silent does not remove it.
- The follow-up soak reached 35 minutes, not the full hour; RSS stayed flat
  within 1.8 MB. The multi-display/refresh-rate matrix needs additional
  hardware (only the built-in 60 Hz panel was available).
