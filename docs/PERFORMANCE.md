# Performance measurements

Measured on 2026-12-10 on macOS (Apple silicon), Python 3.14.5, using the
local PostgreSQL database already used by the checkout. No paid provider was
called. The repeatable local suite is [`tools/perf_smoke.py`](../tools/perf_smoke.py);
the end-to-end turn measurement used the loopback mock provider in
[`tools/mock_openai_provider.py`](../tools/mock_openai_provider.py).

## Local paths: before and after

| Path | Before | After | Change |
| --- | ---: | ---: | ---: |
| Redact clean 100 KB prompt text | 30.2 ms | 8.3 ms | **3.6× faster** |
| Parse the bundled skill registry | 205.6 ms | 132.2 ms | **1.6× faster** |
| First prompt context after startup warmers | 889 ms | 146 ms | **6.1× faster** |
| Steady-state context preparation | 31.5 ms | 23.4 ms | 1.35× faster |
| Full backend regression suite | 80.1 s | 71.7–84.3 s | noisy; not a reliable 50% claim |
| UI transcript render, 1,600 rows | 24.1 ms | 21.5 ms | 1.12× faster |
| Streaming text repaint cadence | 200 ms | 20 ms | **10× smoother** |
| Ambient activity/spinner cadence | 200 ms | 50 ms | **4× smoother** |
| Full 120×40 frame, 200-message chat | — | 2.96 ms p50, 5.82 ms p95, 7.17 ms max | 14.2 ms of 20 ms frame left at p95 |
| Workspace Markdown preview | — | 0.22 ms | negligible local cost |
| Workspace PNG preview payload | — | 0.19 ms | negligible local cost |
| `machina --version` | 50 ms | 60 ms | within run-to-run noise |
| `machina --help` | 90 ms | 105 ms | within run-to-run noise |

The first-prompt figure is the important one: the first turn used to parse the
skill registry and load the tokenizer inside the interactive path. The
registry now uses libyaml's safe loader, both tokenizer and skills are warmed
in the background after gateway initialize, and secret redaction gates the
expensive pattern set behind a cheap hint scan.

## End-to-end turn: the model-bound ceiling

A full Machina CLI turn against the loopback mock provider made **two model
calls**. Adding a fixed delay to every mock response produced:

| Mock delay per call | Wall clock | Model time | Local/startup time |
| ---: | ---: | ---: | ---: |
| 0 s | 1.917 s | ~0 s | 1.917 s |
| 1.0 s | 3.905 s | ~2.0 s | 1.905 s |

The delta is 1.988 s for two 1 s calls, which confirms the model calls are the
dominant term. The second call is post-turn memory extraction: the TUI runs it
in the background, while the one-shot CLI drains it before exiting, so this is
the worst-case CLI completion path. At a 1 s/call model, **50% would require
the whole turn to run in 1.953 s — less than the 2.0 s spent waiting for the
model**. That target is impossible regardless of how fast the local code
becomes; eliminating every local millisecond would still be 48.9%. At 2 s/call
the ceiling is ~32%; at 5 s/call it is ~16%.

A second reason is that several measured paths are already below the noise or
perception floor:

- a 2.96 ms median full frame becoming 1.48 ms is invisible; the 20 ms stream
  budget already has 14 ms of headroom at p95;
- a 0.22 ms Markdown preview becoming 0.11 ms is not user-observable;
- `machina --version` is ~60 ms and dominated by interpreter/package startup;
- a warm `session.list` query is ~1 ms; the first query is ~25 ms of
  driver/schema warmup, not app logic.

That is the quantitative reason a blanket "make everything 50% faster" is not
possible:

- provider/network latency is outside the process and generally dominates a
  turn;
- disk and PostgreSQL I/O are already sub-millisecond to low-millisecond on
  the measured paths;
- a 3 ms UI frame has only 1.5 ms of theoretical headroom at 50%, below the
  noise floor of the terminal;
- the only way past the ceiling is to reduce the number of model calls or the
  tokens sent, not to optimize local Python further.

## What was changed

- `machina/core/yaml_load.py` selects `yaml.CSafeLoader` (libyaml) and keeps
  the safe node set. Skill, agent, config, Soul Spec and OpenSpec parsing use
  it.
- `machina/memory/redaction.py` performs a cheap hint/digit/SSN/base64 gate
  before the full pattern set; configured secret values are still replaced
  first.
- `machina/security/secrets.py` caches the environment-derived secret list
  instead of copying and sorting the environment for every prompt fragment.
- `machina/core/context.py` skips the image-cache query for sessions already
  known to have no image context.
- `machina/core/optimization/warmers/startup.py` warms the skill registry
  alongside the tokenizer.
- The terminal stream timer repaints every 20 ms instead of 200 ms, while
  model deltas are still coalesced at 16 ms. Ambient spinners run at 50 ms,
  and the footer ripple keeps its 33 ms cadence.
- `ui/bench/frame_budget.mjs` renders a 200-message, 120×40 chat for 100 full
  frames and reports p50/p95/max frame time.
- `tools/mock_openai_provider.py` and `tools/bench_head_to_head.py` accept a
  loopback-only response delay for reproducible latency measurements.

## Reproduce

```bash
PYTHONPATH=. .venv/bin/python tools/perf_smoke.py
(cd ui && node bench/frame_budget.mjs)
```

For the end-to-end model-bound measurement, run the head-to-head harness with
`--skip-opencode` and `MACHINA_PERF_MOCK_DELAY=1.0` against a disposable
database; the report records the wall time and request count.
