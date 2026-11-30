# Maki Notch / Machina — UI and feature sweep

Date: 2026-11-30 (operator asleep; autonomous sweep)
App: `~/Applications/MachinaNotch.app` (one instance)
Gateway: `http://127.0.0.1:8000`
Session: `8610b970-6ec6-4320-b58b-1fb3279c2be4`

## Outcome at a glance

- The first UI pass exercised the shell, Now, Talk, Work, His world, Settings,
  permissions, artifacts, filters, long titles, clear-history, multiple chat
  turns, queued follow-ups, and every world page.
- Six functional defects were found. One (clear-history count) is verified end
  to end against the live gateway and a disposable PostgreSQL database; five
  are fixed in code and pass the native compile/test set, but could not be
  visually retested after the Mac locked at **01:23:29**.
- Backend delegation, peer messaging, approvals, idempotency, latency,
  throughput, reconnection, and database consistency were tested directly
  against the local gateway.
- **No external email, message, form, payment, or account action was sent.**
- **No commit was made.** The operator's frozen shell geometry was not changed.
- At handoff: one app process (`18630`), compact, 0.0–0.7% idle CPU, ~58 MB
  RSS; gateway `16982` healthy.

## The screen-lock blocker

The Mac locked at **01:23:29** while the sweep was between UI checks. At that
point macOS puts the app behind `loginwindow`; `screencapture` returns the login
screen and AX/mouse input cannot reach the notch. The app itself kept running
and polling.

That is why the rows marked **fixed / retest blocked** below have code changes
and green compile/tests but no post-fix screenshot. They need one short visual
pass after the operator unlocks. This is an environment block, not an app
failure; the exact unlock action is at the end.

Evidence: `docs/qa/evidence-2026-11-30/backend-evidence.md` (screen-lock section).

## Bugs found

| ID | Feature | Before | Fix | Retest |
| --- | --- | --- | --- | --- |
| BUG-001 | Shell / keyboard | A camera click expanded the notch, but the composer did not take focus. Typing and Escape were ignored until the operator clicked inside. `focusComposerTick` was bumped but had no observer. | Reconnected `model.focusComposerTick` to `focusComposer(after: 0.16)` so a click-open focuses the composer; hover-open still does not steal focus. | Compile + native tests pass. Visual retest blocked by lock. |
| BUG-002 | Talk / history | Opening Talk landed at the oldest message. New user messages and replies often landed below the composer (`QA-2`, `QA-BUSY-1`, `QA-BUSY-2` were at y=721–937 while the viewport ended at 709). | Force bottom on entering Talk; schedule pinning on the next runloop after layout; treat a user send as explicit follow; widen the “near bottom” threshold on chat only. | Compile + native tests pass. Visual retest blocked by lock. Evidence of the original failure: `talk-03-second-send.png`, `talk-04-second-reply.png`, `talk-06-busy-replies.png`. |
| BUG-003 | Work / Settings / His world confirmation | SwiftUI `.alert` windows opened behind the always-on-top notch or were invisible (dimmed app, no dialog). Canceling/escaping returned focus to the previous app and collapsed the notch. | Replaced all three system alerts (Clear finished work, Suspend & revoke grants, Forget interest) with one in-surface `MakiConfirmationCard`; Escape dismisses it before page/back handling. | Compile passes. Visual retest blocked by lock. Before evidence: `work-06-clear-dialog-2.png`, `work-08-after-esc.png`, `work-12-after-cancel.png`, `world-13-forget-alert.png`. |
| BUG-004 | Work / clear history | `resident.goal.clear` deleted the rows but returned `{"cleared": 0}` because `asyncpg.fetchval("DELETE …")` returns `None` without `RETURNING`. The toast said “Cleared 0 finished tasks.” | Use a `WITH removed AS (DELETE … RETURNING 1) SELECT count(*)` CTE. | **Verified on the live gateway:** `{"cleared": 4}` after adding a disposable terminal goal; active/paused records stayed; operator terminal records restored verbatim; disposable record cleaned. Disposable-PostgreSQL test `3 passed`. |
| BUG-005 | His world / artifact | “Save a copy” opened `NSSavePanel` at normal window level, behind the level-27 notch. The save panel was in the window list but invisible/unusable. | Added `NotchPanelController.saveTextCopy`; save panel is raised above the notch and modal collapse is suppressed until it closes. | Compile passes. Visual retest blocked by lock. Before evidence: `world-08-save-panel.png`. |
| BUG-006 | Work / task detail | A canceled/running worker showed “Partial worker result” and “No worker result has been saved yet.” — contradictory. | “Worker in progress” while running; “This attempt ended without a written result.” for terminal statuses without text; real text is labeled as the saved result. | Compile passes. Visual retest blocked by lock. Before evidence: `work-14-task-detail.png`, `work-16-stopped-refreshed.png`. |

One additional observation was not reproducible and is not being called a bug:
in the first right-wing click attempt the shell expanded; three subsequent
wing-click repetitions (delay > 0.52 s hover and rapid click) did not expand.
The reproducible wing tests pass (`shell-02-left-wing.png`,
`shell-02b-right-wing-retest.png`).

## 1. Shell

| Check | Repetitions | Expected | Observed | Result | Evidence |
| --- | --- | --- | --- | --- | --- |
| Compact resting shell | 3 | Camera-width black cap, one process, no page chrome | Compact 184 pt camera cap with eyes; AX exposes “Maki is resting. Click to open.” | Pass | `shell-01a-collapsed.png` |
| Hover glance | 3 | Pointer over camera shows glance without focus/key steal | Glance expanded after ~0.52 s; “Just here.”, waveform, Close, Talk; leaving hid it after ~0.32 s | Pass | `shell-01b-hover-glance.png`, `shell-01c-glance-hidden.png` |
| Camera-only expand | 3 | Only camera center opens; wings do not | Camera click expanded; left wing click did not; right wing did not on retest | Pass | `03-expanded.png`, `shell-02-left-wing.png`, `shell-02b-right-wing-retest.png` |
| Camera collapse | 3 | Click camera cap while expanded returns compact | Collapsed cleanly each time; no stale expanded AX tree | Pass | `shell-01a-collapsed.png` |
| Rapid two-click toggle mid-animation | 2 | End in the state of the last click, no stuck half-shell | Two rapid clicks ended compact and stable | Pass | `shell-03-rapid-2.png` |
| Rapid three-click toggle mid-animation | 2 | End expanded, one coherent shell | Three rapid clicks ended expanded and stable | Pass | `shell-03b-rapid-3.png` |
| Escape from Home | 3 | Collapse the shell | Failed before BUG-001 when nothing had keyboard focus; after a field click, Escape collapsed | Fixed / retest blocked | AX before fix in `backend-evidence.md`; `shell-04-typed.png` shows the manual field focus workaround |
| Escape from Work | 3 | Go Back to Home, not collapse | Same focus dependency pre-fix; page remained Work when no view had focus | Fixed / retest blocked | session notes; BUG-001 |
| Focus loss / app switch | 2 | Expanded shell closes when another app becomes key | It did close on app switch; while a system alert was up, closing the alert also handed focus back and collapsed (BUG-003) | Pass for app switch; alert path fixed | `work-12-after-cancel.png` |
| Sleep / wake | — | Collapse on sleep, re-layout on wake | Not executed: an actual system sleep would end this remote session; it was not safe to force | Blocked | — |
| Second click | 3 | Second camera click collapses | Collapsed each time; rapid retarget stable | Pass | `shell-01a-collapsed.png` |
| Keyboard / VoiceOver | 1 partial | Every control has a spoken label; Escape/Tab usable | AX descriptions exist for buttons, fields, links; nav uses AXDescription, not name. Escape focus bug above. Full Tab/VoiceOver tour not completed | Partial | AX dumps in session; BUG-001 |
| One process | 5 | Exactly one `MachinaNotch` | Always one during the sweep; final one PID 18630 | Pass | `pgrep -fl MachinaNotch` |

## 2. Now

| Check | Expected | Observed | Result | Evidence |
| --- | --- | --- | --- | --- |
| Avatar, age, waveform | Real mood, age, live waveform | Porcelain face, “2 days old”, low-power waveform | Pass | `now-01.png` |
| Newest discoveries | Card opens the real project | Opened “A tiny calculator of quiet numbers” project; Back returned to Now | Pass | `now-01.png` |
| His world link on discovery | Opens the same project in His world | Discovery row opened project detail; Back returned | Pass | `world-05-project-detail.png` |
| Empty-state suggestions | Suggestions when no project/discovery/work | Not reachable with the operator's real resident data (2 projects, 1 discovery, active goals). Testing would require a disposable resident/gateway | Blocked | — |
| Long/empty/error data | Honest truncation and empty/error states | Long discovery note truncates to one line; no invented data. No empty/error dataset available | Partial | `now-01.png` |

## 3. Talk

| Check | Repetitions | Expected | Observed | Result | Evidence |
| --- | --- | --- | --- | --- | --- |
| Open Talk | 3 | Conversation page, composer, history | Opened; history restored from the real session | Pass | `talk-03-second-send.png` |
| Type / send / real reply | 3 | User bubble then real assistant text | `QA ping` → `QA-PONG` in ~2 s; `QA two` → `QA-2`; `QA busy one` → `QA-BUSY-1` | Pass | `talk-03-second-send.png`, `talk-04-second-reply.png`, `talk-06-busy-replies.png` |
| Multiple messages while busy | 2 | Second message queued and sent after first, in order | `QA-BUSY-1` then `QA-BUSY-2`; Stop this reply appeared; Send disabled while draft empty | Pass | `talk-05-busy-two.png`, `talk-06-busy-replies.png` |
| Empty send disabled | 3 | Send disabled if draft is blank | AX `en=false`; enabled with text | Pass | `03-expanded.png` / AX dump |
| Emoji | 1 | Emoji accepted by the text field | AppleScript typed “aaaa” for “🧪🚀”; app accepted the fallback and replied. This is an automation-input limitation, not an app rejection | Partial (automation) | `talk-07-emoji.png` |
| Long message | 1 | Accept and send without clipping or hang | Not completed: UI locked before the long-message pass | Blocked | — |
| Mic / speech | 1 | Prompt or honest absence | TCC: Microphone and Speech Recognition are “Not requested”; no permission was granted. UI shows Request access | Blocked (TCC) | `perms-01.png`, `settings-02-scrolled.png` |
| No hang | 5 | Reply or clear timeout, never a permanent spinner | All 5 turns returned; one `Stop this reply` was available while busy | Pass | session notes |
| Scroll / history alignment | 6 | Newest messages visible; reading old history not yanked | **BUG-002**: new messages and replies were below the viewport; Talk opened at the top | Fail → fixed, retest blocked | `talk-03-second-send.png`, `talk-04-second-reply.png`, `talk-06-busy-replies.png` |

## 4. Work

| Check | Expected | Observed | Result | Evidence |
| --- | --- | --- | --- | --- |
| All / Active / Finished filters | Each shows the correct subset | All 7 rows; Active 4 (3 active/paused goals + long test goal); Finished 4 terminal records | Pass | `work-01-all.png`, `work-02-active.png`, `work-03-finished.png` |
| Task rows | Title, detail, status badge, chevron | Rows show real titles/details/badges; chevrons align | Pass | `work-01-all.png` |
| Task detail | Title, status, actions, progress/details | Opened the long-title goal detail; Pause/Stop/View activity, progress, disclosure | Pass | `work-14-task-detail.png` |
| Pause / resume / stop | State changes and honest labels | Pause → Paused; Resume → new attempt; Stop → Stopped. `worker_status`/`response` updated after refresh | Pass | `work-15-paused.png`, `work-16-stopped-refreshed.png` |
| Clear-history dialog | Confirmation, Cancel, count | Dialog appeared, but system alert could land behind the panel and cancel collapsed the shell | **Fail → fixed** (BUG-003) | `work-04-clear-dialog.png`, `work-06-clear-dialog-2.png` |
| Clear only terminal + count | Delete finished records, keep active, accurate toast count | Deleted terminal records but returned 0; toast would say “Cleared 0” | **Fail → fixed** (BUG-004) | `backend-evidence.md` |
| Grouped records | Repeated finished titles collapse with “N records” | “Review active jobs” showed “2 records” | Pass | `work-03-finished.png` |
| Count badge | Nav shows active/paused count | “Work 3” before the disposable goal, “Work 4” during it; accurate | Pass | `work-13-long-title.png` |
| Long titles | Wraps without pushing badge/chevron | Two-line title with ellipsis; badge and chevron stayed visible | Pass | `work-13-long-title.png` |
| Empty state | Honest empty message | Not reachable without removing real work; not tested | Blocked | — |
| Worker result text | Real result or honest empty/running label | Section initially showed contradictory “Partial worker result” + “No result” | **Fail → fixed** (BUG-006) | `work-14-task-detail.png` |

## 5. His world

| Page / action | Expected | Observed | Result | Evidence |
| --- | --- | --- | --- | --- |
| His world home | Project hero, self card, tiles, recent experience | All present; scroll reaches all six tiles | Pass | `world-01-home.png`, `world-03-scrolled-up.png` |
| Projects list | Both real projects | “A tiny calculator…” active, “Graceful degradation…” abandoned | Pass | `world-04-projects.png` |
| Project detail | Art, observation, notes, next question, actions | All present; long observation wraps | Pass | `world-05-project-detail.png` |
| Open artifact | Local revision-verified content | Code artifact loaded with monospace wrapping | Pass | `world-06-artifact.png` |
| Long artifact | Scroll to end, actions reachable | Scrolled to end; “Save a copy” visible | Pass | `world-07-artifact-bottom.png` |
| Save a copy | Visible, usable save panel | Save panel opened behind the level-27 notch and was invisible in the screenshot | **Fail → fixed** (BUG-005) | `world-08-save-panel.png` |
| Missing artifact | Honest unavailable state | Renamed the artifact file, opened row → “This artifact is unavailable.”; restored file and reopened successfully | Pass | `world-21-missing-artifact.png`, `world-06-artifact.png` |
| Interests / detail | Real strength, evidence, related projects | 0.32, 2 experiences, related project row | Pass | `world-11-interests.png`, `world-12-interest-detail.png` |
| Journal / entry | Records and detail or honest “no observed note” | 8 records; failed entry says “No observation was saved…” | Pass | `world-15-journal.png`, `world-16-journal-entry.png` |
| Collections empty | Honest empty state | “Nothing kept yet…” | Pass | `world-17-collections-empty.png` |
| Memories | Real keys, search, detail | 3 core memories; detail page loaded; no edit was saved | Pass | `world-18-memories.png` |
| Workspace | Saved creations and artifact links | 2 artifacts listed and openable | Pass | `world-20-workspace.png` |

## 6. Settings

| Check | Expected | Observed | Result | Evidence |
| --- | --- | --- | --- | --- |
| Autonomy modes | Reflect real server mode, no local widening | Server `full` → “Full/Online”; server `ask` → “Ask/Manual”; restored `full` | Pass | `settings-01.png`, `settings-05-ask.png` |
| Permissions page | Real TCC status and 4 kinds | Accessibility Granted; Screen Recording Denied; Microphone/Speech Not requested; 1 of 4 | Pass | `perms-01.png` |
| Standing grants | Show real scope, revoke control | 1 personal-activity grant with operations/targets; Revoke present | Pass | `perms-01.png` |
| Toggles persist | Quiet, Reduce Motion, Screen Preview, Sound survive reopen | Defaults changed and restored; read back from `com.machina.notch` | Pass | `settings-03-bottom.png`, `settings-04-reduced.png` |
| Close / reopen Settings | Values reload without duplication | Navigated away/back; fields reloaded from resident | Pass | `settings-01.png`, `settings-02-scrolled.png` |
| Suspend / revoke alert | Confirmation, cancel is safe | System alert path had the same layering/focus failure as BUG-003 | **Fail → fixed** | BUG-003 |
| No fake success | Controls disabled when offline/not allowed | Send disabled when blank; Set buttons disabled while saving; permission actions open real settings | Pass | `settings-02-scrolled.png` |

## 7. Approvals and questions

Direct gateway checks (the notch UI was behind the lock screen at this point):

| Check | Expected | Observed | Result |
| --- | --- | --- | --- |
| Create a non-sending approval | Real card, no external action | A `delegate` card and a `process.exec` card with exact digest/proposal appeared in `approvalCards` | Pass (server) |
| Approve once | Worker resumes, command runs once | Approved `process.exec` for `printf qa-approval-ok`; worker completed; stdout `qa-approval-ok`, exit 0 | Pass |
| Deny | No execution, clear denial | Denied `printf qa-deny-ok`; worker quoted “Permission denied: approval denied. The action was NOT executed.”; no stdout | Pass |
| Duplicate resolution | Second decision rejected, no rerun | “approval already consumed or not permitted” | Pass |
| Wrong session | Must use the approval's own session | Root-session resolution rejected; worker-session resolution worked (matches `NotchModel.resolve`, which passes `approval.session_id`) | Pass |
| Expiry / cancel | Honest expired/cancel states | Not exercised; no expired card was created | Blocked |
| “Something interrupted my reply” | Only if the turn truly died | Not shown for any successful, queued, approved, or denied turn in this sweep | Pass |
| Visual card in notch | Visible pending card with target/digest/Approve/Decline | Not observed after the lock; card data was verified server-side | Blocked |
| Questions | Real answer path | No question was pending during the sweep; no question was fabricated | Not applicable |

## 8. Desktop / Chrome

| Check | Expected | Observed | Result |
| --- | --- | --- | --- |
| Local test page | Chrome opens a local page | Created `maki-qa-lab.html`, served at `http://127.0.0.1:8765` (HTTP 200) | Pass (page) |
| Read page | Return title/text | Worker `resident_desktop_run` (navigate → read, waitMs 900) returned `Desktop sequence stopped after 0 of 2 steps. Check the app before retrying.` 0 of 2 steps ran; no title/text | Blocked |
| Click / “CLICKED” / navigate / type / scroll | Real receipts | Not executed: console locked and Screen Recording denied; no click was attempted against the lock screen | Blocked |
| Exact TCC error | Quote it | Screen Recording is `Denied`; earlier worker receipt: `Sent 1 desktop steps. Allow Machina Notch under Screen & System Audio Recording to verify the result.` | Recorded |
| `file://` test URL | Should be accepted if schema allows | Rejected before execution: `Error: Invalid desktop step` (desktop `navigate` accepts only http/https) | Schema limitation, not a TCC error |

Exact user action needed: unlock, enable **Screen Recording** for
“Machina Notch” in System Settings → Privacy & Security, relaunch the app,
then rerun the local-page read/click. Accessibility is already granted.

## 9. Backend, workers, memory, reconnection

| Check | Expected | Observed | Result |
| --- | --- | --- | --- |
| Resident prompt latency | < 3 s for a short turn | Accepted 0.08 s; `QA-RPC` reply 2.27 s | Pass |
| Idempotent client request | Same receipt, no duplicate turn | Same `turnId`/`acceptedAt` | Pass |
| Delegate a worker | Real worker returns a result | Multiple workers completed with reports | Pass |
| Two parallel workers | Both run independently | A/B completed in ~15 s, both archived | Pass |
| Peer message / roster / board | Same-root messages and events | 2 peer messages crossed; team events show decision/start/complete under one root | Pass |
| Worker status/results in Work | Visible status/results | Worker results exist and goal detail can show them; there is no separate team-board surface in the notch | Partial |
| Memory | Set/get/forget | Temporary `qa_sweep_probe` set and forgotten; real memories untouched | Pass |
| Profile | Reflect autonomy changes | `ask` → “Ask/Manual”; restored `full` | Pass |
| Project inspect | Real saved project | 2 projects, observations, artifact refs, revisions | Pass |
| Gateway restart | App reconnects | App reconnected within ~8 s; RPC 200; session survived | Pass |
| Stopped service | Don't fight an intentional stop | App did not auto-restart an intentionally stopped service | Pass |
| DB consistency | No orphan live running rows | No live claims after sweep; two old expired claims remain but are reported as interrupted; disposable canceled worker archived | Pass with note |

## 10. Performance and stability

| Check | Observed | Result |
| --- | --- | --- |
| Compact idle CPU | 0.0–0.7% across 5 samples | Pass |
| Compact idle RSS | ~58–61 MB | Pass |
| Expanded CPU | ~16–19% while a page was open (motion/waveform) | Note; may merit a follow-up if unacceptable |
| 55 RPC status calls | 55 × 200; p50 0.364 s; p95 0.467 s; max 0.500 s | Pass |
| 429s | None from this sweep | Pass |
| Prompt burst | One 200, second 409 “turn already running” (expected, not 429) | Pass |
| Exceptions | No unexpected exceptions; warnings were the deliberate invalid-mode, wrong-session, duplicate, denied, and 409 tests | Pass |
| Status payload | ~52 KB with 24 workers, polled every 5 s | Note |

## Tests run

- `notch/test-native.sh` — all four native checks passed.
- `swift build -c release` — passed.
- `notch/bundle.sh` — stable signature, replaced installed bundle; `codesign --verify --strict` passed.
- `pytest tests/test_resident_goal_clear.py` with a disposable
  `machina_desktop_test_<uuid>` database — **3 passed**, including a real
  PostgreSQL round trip for the clear count.
- `ruff check machina/resident/store.py tests/test_resident_goal_clear.py` —
  passed.
- Live gateway clear retest — `{"cleared": 4}`, operator rows restored,
  disposable row removed.

Logs: `native-tests.txt`, `pytest-clear.txt`.

## Final state

- **One app process:** PID `18630`, compact, `~/Applications/MachinaNotch.app`.
- **CPU / memory:** 0.0–0.7% / ~58 MB RSS while compact.
- **Gateway:** PID `16982`, health `{"status":"ok","version":"2.4.2"}`.
- **Work records:** 2 active, 1 paused, 3 cancelled (operator's original
  records restored; the two disposable QA goals are gone).
- **Pending approvals:** none.
- **Live worker claims:** none.
- **Code:** uncommitted changes only; no commits. Frozen geometry files were
  not modified by this sweep.
- **Screen:** locked since 01:23:29; app is compact behind the lock screen.
- **Resident transcript:** the real session now contains QA-prefixed test
  turns and read-only worker records from this sweep. No operator goal or
  project was deleted; the disposable records were removed.

## What the operator must do in the morning

1. Sign in at the lock screen (Touch ID or password). The app is still running
   and connected; it will be compact.
2. For the blocked desktop/Chrome checks and screen captures, enable
   **Screen Recording** for Machina Notch in System Settings → Privacy &
   Security, then relaunch the app. Accessibility is already granted.
3. Optional: grant **Microphone** and **Speech Recognition** if you want the
   dictation path tested; both are still “Not requested”.
4. Re-run the five post-lock visual checks:
   - click the camera and type immediately (focus fix),
   - open Talk with long history and send a message (bottom alignment),
   - open Clear finished work, Suspend & revoke, and Forget interest
     (in-surface confirmation, Cancel, Escape),
   - open an artifact and use Save a copy (panel must be above the notch),
   - open the local QA page in Chrome and perform the harmless read/click.
5. Decide whether ~16% CPU on an expanded page is acceptable; if not, the
   animated waveform is the first thing to reduce. Compact idle is already
   ~0%.
