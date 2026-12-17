# Compaction-chain benchmark

This page records the reproducible deterministic evidence for receipt
compaction versus the legacy truncation baseline. The runner lives at
`tools/bench_compaction_chains.py`; the frozen pre-change truncation baseline
lives at `tools/legacy_compaction.py` and is benchmark-only code.

For the **live-model graded A/B** (real provider tasks, hidden code/JSON
graders, full-context/truncation/LLM-summary/receipts arms), see
[COMPACTION_LIVE.md](COMPACTION_LIVE.md) and
`docs/platform/COMPACTION_LIVE.json`.

Run it from the checkout root:

```bash
.venv/bin/python tools/bench_compaction_chains.py
.venv/bin/python tools/bench_compaction_chains.py --json
.venv/bin/python -m pytest tests/test_bench_compaction_chains.py -q
```

## What the benchmark does

The long-horizon scenario replays six deterministic coding phases through the
real production compressor and the frozen legacy truncation compressor. Each
phase adds seven chunks: a user request, an assistant decision, a memory
decision, a `read_file` tool-call/result pair with an artifact handle, and a
`terminal` verification-call/result pair (including one failed verification).
Compaction runs at every phase boundary with the same `target_ratio=0.5` and
`preserve_recent=3` for both strategies, folding the checkpoint from session
state through `_checkpoint_for_session` each time.

The runner measures:

- **Final context tokens** and **cumulative prompt tokens** across the six
  phases, using the repository's canonical `cl100k_base` counter.
- **Probe retention** over 49 exact-token probes covering task brief,
  constraints, expected artifact, open questions, next action, file paths,
  verification commands, artifact handles, failure details, decisions, memory
  facts, per-phase verification results, phase requests, and the failed test.
- **Pointer validity**: every chunk pointer emitted by receipts or the ledger
  must resolve to a live or archived source chunk.
- **Determinism**: two runs of receipt compaction must produce identical
  rendered-context digests.
- **Provider isolation**: `get_provider` and `usage_store.complete_call` are
  patched to fail if called, and the runner reports the actual call count.

No database, network, provider, or developer config is used.

## Results

`long_horizon_6_phases`, 49 probes, default budget `target_ratio=0.5`,
`preserve_recent=3`:

| Metric | Receipts | Legacy truncation | Change |
|---|---:|---:|---:|
| Final context tokens | **921** | 1,030 | **-109 (-10.6%)** |
| Cumulative prompt tokens | **4,011** | 4,814 | **-803 (-16.7%)** |
| Live chunks after chain | **5** | 26 | -21 |
| Probe retention | **89.8%** | 65.3% | **+24.5 pts** |
| Provider calls | **0** | 0 | none |
| Deterministic digest | **yes** | n/a (not repeated) | — |
| Emitted pointers valid | **100%** (6/6) | 0 emitted | — |

Category retention:

| Probe category | Receipts | Legacy truncation |
|---|---:|---:|
| Task, constraints, expected artifact, open questions, next action | 100% | 100% |
| File paths | 100% | 100% |
| Verification commands | 100% | 100% |
| Artifact handles | 100% | 100% |
| Failed verification detail | 100% | 100% |
| Decisions | **100%** | 0% |
| Memory facts | **100%** | 0% |
| Per-phase verification results | 100% | 100% |
| Per-phase user requests | 17% | 17% |

The remaining miss in both strategies is older per-phase request prose; the
latest request survives as part of recent preservation. Receipts pin the
working-state facts that legacy truncation loses: explicit decisions and memory
facts are carried in the compact ledger, and artifact handles, paths, command
targets, failures, and verification outcomes are folded forward without
re-summarizing.

### Budget sweep

The pinned ledger is bounded state, like the checkpoint, while receipt lines
are budget-elastic. At more aggressive ratios receipts spend more tokens to
retain the same working-state facts, while legacy truncation drops facts:

| Target ratio | Receipts final tokens | Receipts retention | Legacy final tokens | Legacy retention |
|---:|---:|---:|---:|---:|
| 0.25 | 921 | 89.8% | 631 | 40.8% |
| 0.50 | 921 | 89.8% | 1,030 | 65.3% |
| 0.75 | 921 | 89.8% | 1,490 | 85.7% |

At the default 0.5 budget, receipts are both smaller and substantially more
retentive. At the tightest 0.25 budget, legacy uses fewer tokens but loses
almost half of the working-state probes; receipts keep the compact pinned
ledger rather than silently discarding constraints, decisions, artifacts, or
failures.

## 50-turn token-budget benchmark

`tools/bench_token_budget.py` pins the fixed 50-turn transcript:

| Metric | Pre-change legacy truncation | Current receipts |
|---|---:|---:|
| `transcript_50_after` | 1,355 tokens | **1,203 tokens** |
| Chunks after compaction | 30 | **4** |
| Tokens retained | 58.7% | **52.1%** |

The chain benchmark and token benchmark are both checked in CI. Any change to
the receipts/ledger output must update the deliberate baselines and the
regression tests in `tests/test_bench_compaction_chains.py` and
`tests/test_token_bench.py`.

## Honest scope and limitations

- The legacy baseline is the deterministic truncation path that existed before
  receipt compaction. The removed LLM summary path was nondeterministic and
  provider-dependent; this benchmark does not claim to measure live model
  prose quality.
- Both scenarios are deterministic synthetic traces with token probes rather
  than LLM-judge continuation scores. They prove exact-state retention, pointer
  validity, determinism, provider isolation, and token cost under repeated
  compaction; they do not prove live-model task success rates.
- The scenario has six phases and a fixed 49-probe inventory. Extend the trace
  and probe set when adding new state categories (for example new tool result
  kinds) so the benchmark keeps covering the real surfaces.
- Token counts use `cl100k_base`, not each provider's native tokenizer.
