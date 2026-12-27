# Machina 2.10.25

Make app tasks work on the first try and remove multi-second stalls.

## What changed

- **Compact text-only `read`:** returns window title, static text, headings,
  values, and text fields (with refs), keeps the newest/bottom lines and
  composer when capping, and no longer dumps every control or triggers artifact
  paging for a Discord conversation.
- **Frontmost-aware fast input:** MakiInput reports the frontmost app; terminal
  `press`/`type` and `run` batches skip `focus-window` when the target is already
  frontmost. Live Discord `press end`: 34 ms (was 385–8000 ms with inventory
  timeouts).
- **Natural scroll parameters:** `computer` and `run` accept `direction`
  (up/down/left/right) and `amount` (1-100); legacy key/text fallback retained.
- **First-try batches:** a step after a click/locate may omit `ref` and reuses
  the previous control automatically (`$last`).
- **No stale worker reuse:** reusable child sessions must have handled a task
  within the last 15 minutes and hold <=20,000 context tokens.
- **Instant worker reports:** completion coalescing is 0 s and `_record_end`
  wakes the delivery loop immediately, removing the ~10–15 s delay before
  Maki's final reply.
- **Prompt discipline:** stop once `read` confirms the sent bubble; use one
  `computer run` batch for known sequences.

## Live measurements (Mac test machine)

| Task | Before | After |
| --- | ---: | ---: |
| Calculator keypad control loop | 5.27 s | **1.03 s** (5.1×) |
| Universal smoke — Messages | 2.11 s | **0.944 s** control wall (1.11 s with screenshot) |
| Universal smoke — Discord | 7.38 s | **0.312 s** control wall (0.57 s with screenshot) |
| Discord `press end` | 385–8000 ms | **34 ms** |
| Discord text `read` | 1 s+, artifact paging | **255 ms**, 7.6k chars, no artifacts |
| Fresh Discord read-only worker task | 90 s+ with retries | **6.8 s**, 2 tool calls, 0 errors |

## Verification

- Targeted tests: `test_computer_tool.py`, `test_computer_guard.py`,
  `test_fast_input.py`, `test_maki_live_apps_bench.py`,
  `test_subagent_followup.py`, `test_worker_updates.py`,
  `test_durable_worker_replies.py`, `test_token_bench.py`,
  `test_self_model.py`, `test_research_prompts.py`,
  `test_agency_browser_fallback.py`, `test_maki_dexterity_bench.py`.
- Live `computer run` draft test in Discord: locate composer → click → type →
  cmd+a → backspace completed all 5 steps first try in 3.45 s and left the
  composer empty.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.25.tgz`: `fe0581b19980ab37a25cb664325647c9df0cf7dd4c5d2ffd1562f7dbff21a7d8`
- `machina-setup-source-2.10.25.tar.gz`: `0ec992654411b78e01f5378194965f67afb15e5d486473b213c3a47499f8f927`
