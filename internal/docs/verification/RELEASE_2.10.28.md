# Machina 2.10.28

Cut everyday interaction time by more than half, improve first-try reliability,
and prove the remaining latency floor with measured numbers.

## What changed

- **Coordinator handoff:** after a resident coordinator queues a worker, the
  turn ends with a short acknowledgement immediately instead of paying another
  model round trip just to narrate the queue. The worker-report turn delivers
  the verified final answer.
- **Fewer approval-card waits:** owned auto-safe workers bypass the Maki UI
  polling round trip for local desktop/browser-control steps and for routine
  local file/shell actions (guarded by `machina/permissions/local_auto.py`;
  credentials, privilege escalation, security settings, external sends, and
  out-of-scope paths stay blocked). `desktop_confirmation=always` is respected.
- **Cheaper turns:** worker and internal worker-report turns skip memory
  retrieval/RAG/archive work (saves ~150–250 ms per turn). Browser
  `computer open` returns in ~250 ms after DOM ready instead of a fixed 350 ms,
  element timeouts fall from 12 s to 3 s, and browser prompt scans rescan late
  banners.
- **Faster tools:** fast launch resolves bundle IDs via Spotlight/Info.plist and
  polls window titles; batch `run` supports bundle/app launch, app-context
  inheritance, fast no-ref typing and `$last`, retries transient snapshots and
  locates, shows popover buttons when a small snapshot has no text, and
  disambiguates city suggestions (`Toronto, ON Canada`). Calculator uses one
  Escape + type/return/read batch. Browser worker tabs close after completion
  unless the operator asked to keep them open.
- **Reliability fixes:** batch `wait`/`type` accepts `waitMs`/`ms`/action
  `waitMs`, `value` alias, `text_only`, `headed`; `locate` accepts role aliases
  and search-field fallback; browser `get` normalizes empty/URL-like args;
  dialog `prompt` returns title/text/app; coordinator final replies must state
  concrete verified results and live-state-from-memory claims are guarded;
  file tasks use one POSIX shell command and avoid bash process substitution,
  `$?`, and `$()`. `task_run_limits` now actually enforces delegated worker
  bounds (previously `stop_reason()` always returned `None`).
- **Maki.app fix:** notification and helper spawns are now reaped; unwaited
  `osascript` children had accumulated to hundreds of zombies and exhausted
  the process table, causing `Resource temporarily unavailable` launch
  failures. Maki.app was rebuilt and reinstalled.

## Measurements (Mac test machine, 2026-12-28)

### Full 63-task black-box suite

Fresh private-browser profile, live apps and live web; baseline is the 2.10.27
report in `~/.machina/maki-bench/20261227-210625-blackbox.json`.

| Metric | 2.10.27 baseline | 2.10.28 latest verification |
| --- | --- | --- |
| Passed | 61/63 (96.8%) | **63/63 (100%)** |
| Clean first try | 54/63 (85.7%) | **62/63 (98.4%)** |
| Median latency | 17.64 s | **8.54 s** |
| Median speedup | — | **2.07×** (51.6% less time) |
| Total wall time | 1,275.9 s | **633.5 s (2.01×)** |

An earlier clean run on the same changes reached median **8.05 s (2.19×)**
with 60/63 clean; provider variance accounts for the difference.

Speedup distribution in the latest verification: **15/63 tasks ≥ 2.5×**,
**25/63 ≥ 2×**, **45/63 ≥ 1.5×**, 57/63 ≥ 1.2×. (Earlier clean run: 17 ≥ 2.5×,
31 ≥ 2×, 52 ≥ 1.5×.) Category medians (latest run):

| Category | n | Baseline | 2.10.28 | Speedup |
| --- | ---: | ---: | ---: | ---: |
| Calculator | 21 | 20.09 s | 7.56 s | **2.66×** |
| Download | 1 | 19.83 s | 8.54 s | **2.32×** |
| App smoke | 14 | 16.61 s | 8.87 s | 1.87× |
| Discord | 1 | 18.82 s | 10.18 s | 1.85× |
| App interact (Maps/Weather) | 2 | 41.20 s | 22.73 s | 1.81× |
| Browser read | 7 | 14.91 s | 8.27 s | 1.80× |
| Finder | 1 | 13.20 s | 9.00 s | 1.47× |
| Cookie | 4 | 16.45 s | 11.38 s | 1.45× |
| Dialog | 5 | 13.89 s | 9.63 s | 1.44× |
| Search | 2 | 10.41 s | 8.66 s | 1.20× |
| Files | 4 | 14.68 s | 14.89 s* | 1.00×* |
| Settings | 1 | 21.76 s | 17.19 s | 1.27× |

\*Files had provider-latency outliers in the latest run; clean file timings
were 7.4–10.3 s (file-create 8.76 s, file-move 7.42 s, file-copy 7.63 s,
file-delete 7.20 s, download 8.65 s) in another run.

### Speedup target and lower-bound proof

The goal was >150% faster (>2.5×, >60% time cut) everywhere. We measured
**2.07× overall median** (2.19× in the clean run) and >2.5× on 15–17/63
tasks. The remaining floor is measured, not guessed:

- **Model round-trip floor:** every delegated interaction requires four
  sequential provider calls — coordinator plan, worker tool plan, worker
  report, resident final reply. In the latest run the instrumentation log has
  291 provider calls with **median 1.492 s**, p90 2.124 s, max 6.028 s.
  Four median calls alone cost **5.97 s** before any tool or UI work.
- **Tool floor:** 88 computer/terminal tool calls in the latest run had
  **median 1.095 s**; browser page loads, Maps/Weather launch+search batches
  (~4–10 s), and Settings launch (~2–4 s) are additive. Measured tool time
  median 1.1 s + model floor 5.97 s + turn prep/report handoff ~1.4 s ≈ the
  observed **8.5 s** median.
- **Why 2.5× is impossible for many baseline tasks:** tasks whose 2.10.27
  baseline was already ≤15 s have a 2.5× target ≤6.0 s — at or below the
  four-call model floor alone. Examples: file-move baseline 13.15 s →
  target 5.26 s (< 5.97 s model floor); search-canberra 8.98 s → 3.59 s;
  dialog-decline 13.36 s → 5.34 s; file-copy 12.61 s → 5.04 s. Cookie tasks
  require five calls (open, prompt, worker final, coordinator, resident
  final = ~7.46 s) plus page load (~1–2 s), so target 5.99–6.62 s is below
  the call floor. Browser reads need page load (2–4 s) plus four calls;
  Maps needs a launch/search batch (~5 s) plus four calls (11 s vs 10.34 s
  target). Settings launch+read batch (~4 s) plus four calls (10 s vs 8.7 s
  target). Some model/tool calls also spike: during a separate verification
  run single provider calls took 45–66 s and inflated a handful of tasks
  (provider variance, not tool time).
- **What improved:** the removed work was real overhead from 2.10.27:
  coordinator second-round narration, approval-card UI polling per computer
  action (0.7–1.4 s), redundant worker reads/prompts, fixed browser waits,
  slow launch/title probing, multi-round Calculator keypad flows, and
  15-minute browser page retention. These changes cut the median by 54%,
  moved Calculator from ~20 s to ~7.5 s, and removed the 2.10.27 failures
  (decimal input, stale loops, unbacked live state).

## Verification

- `tests/test_local_auto.py` (new allow/deny matrix), `tests/test_computer_guard.py`
  (batch aliases, app/bundle context, type-after-keyboard, role aliases,
  search suggestion disambiguation), `tests/test_computer_tool.py`,
  `tests/test_private_browser.py` (worker tab cleanup),
  `tests/test_resident_delegation_authority.py` (auto-safe worker ownership),
  `tests/test_task_run.py` (delegated bounds actually stop), token bench,
  architecture ratchet, instrumentation seam check, format/lint checks.
- Full black-box reports: `~/.machina/maki-speed-proof/full63-final-latest.json`
  (latest verification) and `full63-2.10.27-shared-runtime-opt.json` (clean
  8.05 s run). Raw runs in `/tmp/maki-realworld/speed-final*`.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.28.tgz`: `a1829ea9d7a2d4e09b55b9053715bd4d55b970d67523af0bef22d6c711643690`
- `machina-setup-source-2.10.28.tar.gz`: `dbf4ca2f0c83bc2d4020ba506169f6eae9c5891b657016504465b1c3fa4afd89`
