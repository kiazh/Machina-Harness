# Machina 2.10.24

Cut native app-control and live-app benchmark time by more than half.

## What changed

- **Persistent fast input path:** new `machina/tools/fast_input.py` keeps
  `MakiInput --server` alive and sends physical clicks, typing, and key presses
  in ~20–60 ms instead of spawning/re-resolving an `agent-desktop` ref action
  every time (~200–450 ms). Falls back to `agent-desktop` when the helper or
  permission is unavailable; `MACHINA_FAST_INPUT=0` disables it.
- **Bounds-driven actions:** accessibility snapshots include `--include-bounds`
  at no extra cost. `computer` uses those bounds for headed `type`/`press` and
  for `computer run` batches (focus once, fast click/type/key, fresh
  post-action observations preserved).
- **Benchmark fast path:** `maki/bench/live_apps.py` uses bounds + persistent
  helper clicks/typing/keys, `reuse_snapshot` for unchanged layouts (Calculator
  keypad), skeleton snapshots for universal smoke, already-open window reuse,
  and `screencapture -l` fast window screenshots (~30 ms vs ~0.5 s).
- **Fewer LLM rounds:** worker prompts now direct known multi-step native
  sequences into one `computer run` batch.
- **Includes 2.10.23 fixes:** headed native actions are the default; unrelated
  worker sessions are no longer reused from generic boilerplate matching; chat
  apps get composer focus/type/Return verification guidance.

## Verification

- `test_fast_input.py` covers the persistent protocol, disable/fallback,
  bounds-driven clicks/type/press, cached layout reuse, skeleton snapshots,
  and verifies agent-desktop click/type/press calls are skipped in fast mode.
- `test_computer_tool.py` covers fast single press/type and batch fast path
  while asserting 3 fresh post-action snapshots remain.
- Calculator live prototype (launch + bounds snapshot + 11 physical keypad
  clicks via MakiInput + verification snapshot): **1.15 s** vs **5.27 s** on the
  previous per-click snapshot/agent-desktop path (**4.6× faster**).
- Focused suites passed: fast input/live-app/computer/guard/subagent reuse/
  token/self-model/research prompts/browser fallback/dexterity.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.24.tgz`: `7bdc43751c9ae8717595cfca52bad85b7348f37679ad7f6a0ed01fb0d61d9a6e`
- `machina-setup-source-2.10.24.tar.gz`: `29c691e707eb4c286768ec89031dbb567c6ba071bce5dc0061349f56688e5844`
