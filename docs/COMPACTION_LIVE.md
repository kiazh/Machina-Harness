# Live-model compaction A/B

This page records the live-model evaluation requested after the deterministic
chain benchmark. Unlike [COMPACTION_BENCHMARK.md](COMPACTION_BENCHMARK.md),
this run calls an actual model on graded tasks after repeated compaction. It
measures task success, exact task score, and real provider token usage; no
synthetic probe matching is used for grading.

Script: `tools/bench_compaction_live.py`
Raw result: `docs/platform/COMPACTION_LIVE.json`

```bash
.venv/bin/python tools/bench_compaction_live.py \
  --provider copilot --model gpt-4o-mini --trials 3 \
  --tasks runbook,policy,code_spec \
  --out docs/platform/COMPACTION_LIVE.json
```

## Method

- **Model:** GitHub Copilot seat, `gpt-4o-mini`, answer temperature `0`.
  The old LLM-summary baseline uses the historical compaction temperature
  `0.3` and output cap `500`.
- **Tasks (3):**
  - `runbook`: recover exact incident identifiers, policy, artifact handle,
    rollback command, and verification token across an 8-phase session; graded
    as exact JSON fields.
  - `policy`: recover exact ticket, priority, owner, redaction rule, artifact,
    and verification token; graded as exact JSON fields.
  - `code_spec`: implement `retry_call(fn, sleep=time.sleep)` from rules
    established across the session; graded by executing hidden tests for
    three-attempt limit, `0.1s`/`0.2s` delays, `ValueError` propagation,
    unchanged success return, and `RETRY_EXHAUSTED` on exhaustion.
- **Trials:** 3 per task × 4 strategies = **9 runs per strategy**, 36 graded
  answer calls, plus compaction calls for the LLM-summary arm.
- **Compaction schedule:** `target_ratio=0.5`, `preserve_recent=3`, forced
  compaction after phases 4 and 8, using the checkpoint built from session
  state via `_checkpoint_for_session`.
- **Strategies:**
  - `full_context`: no compaction (quality upper bound).
  - `receipts`: production deterministic receipt + working-ledger compaction.
  - `legacy_truncate`: frozen old deterministic truncation baseline
    (`tools/legacy_compaction.py`).
  - `legacy_llm_summary`: frozen old LLM-summary compaction baseline with the
    historical forward-brief prompt, `max_tokens=500`, `temperature=0.3`, and
    an actual provider call at each compaction.
- **Grading:** code, not an LLM judge. JSON answers must match all expected
  fields; code answers must pass all hidden tests. A run passes only when every
  field/test passes; score is the fraction correct.
- **Tokens:** actual provider `usage` totals. For the LLM-summary arm,
  compaction-call prompt/completion tokens are included in total tokens.

## Results

`copilot/gpt-4o-mini`, 3 tasks × 3 trials = 9 runs per strategy:

| Strategy | Task pass rate | Mean score | Mean total tokens | Mean answer prompt | Mean context tokens | Compaction tokens | Provider calls/run | Mean answer seconds | Mean wall seconds/run |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `full_context` | **100.0%** (9/9) | **1.000** | 2,186.0 | 2,072.7 | 1,944.0 | 0.0 | 1.0 | 4.70s | 4.72s |
| `receipts` | **100.0%** (9/9) | **1.000** | **1,389.8** | **1,253.0** | **1,133.3** | 0.0 | 1.0 | 4.80s | 4.82s |
| `legacy_truncate` | 0.0% (0/9) | 0.206 | 1,671.2 | 1,551.7 | 1,427.3 | 0.0 | 1.0 | 4.74s | 4.76s |
| `legacy_llm_summary` | 0.0% (0/9) | 0.175 | 3,850.3 | 3,114.1 | 620.3 | 2,992.8 | 3.0 | 4.22s | 15.25s |

Per-task success and score:

| Task | `full_context` | `receipts` | `legacy_truncate` | `legacy_llm_summary` |
|---|---:|---:|---:|---:|
| `runbook` | 100% / 1.000 | 100% / 1.000 | 0% / 0.286 | 0% / 0.190 |
| `policy` | 100% / 1.000 | 100% / 1.000 | 0% / 0.333 | 0% / 0.333 |
| `code_spec` | 100% / 1.000 | 100% / 1.000 | 0% / 0.000 | 0% / 0.000 |

Head-to-head comparison against receipts:

| Baseline | Success delta | Score delta | Mean token delta | Token ratio |
|---|---:|---:|---:|---:|
| `full_context` | +0.0 pts | +0.000 | **-796.2** | **0.636×** |
| `legacy_truncate` | **+100.0 pts** | **+0.794** | **-281.4** | **0.832×** |
| `legacy_llm_summary` | **+100.0 pts** | **+0.825** | **-2,460.6** | **0.361×** |

Key observations:

- Receipts matched the **full-context quality ceiling** (9/9, score 1.000) on
  all three tasks while using **36.4% fewer total tokens**.
- Against the old deterministic truncation path, receipts preserved 100% task
  success versus 0%; the model in the truncation arm produced wrong release,
  root-cause, forbidden-action, artifact, and cache-policy values.
- Against the removed LLM-summary path, receipts made 1 provider call per run
  versus 3 (the summary arm paid two extra summary calls), used 63.9% fewer
  tokens, completed 3.2× faster overall, and retained exact state that the
  summaries lost.
- Within each arm, per-task results were stable across all three trials; the
  full-context and receipts arms passed all 9 runs.

## What this proves and what it does not

Proves:

- On these three real-model graded tasks under repeated compaction, receipt
  compaction preserved task performance equal to full context, while both old
  strategies failed the hidden checks.
- Receipt compaction avoids provider calls during compaction and reduces billed
  tokens versus full context, legacy truncation, and legacy LLM summarization
  for this workload.
- The evaluation is reproducible with code graders, fixed transcripts, and
  fixed answer temperature; the raw JSON includes per-run fields.

Does not prove:

- Universal superiority across all models, tasks, or context sizes. This is one
  model (`gpt-4o-mini`), three transcripts with nine runs per strategy, and two
  forced compactions per transcript.
- That every future workload will retain exact state; the ledger has bounded
  caps, and older free-form narrative requests can still age out (the
  deterministic probe benchmark records 17% retention for old phase request
  prose even with receipts).
- Live-model answer quality beyond deterministic JSON/code checks; there is no
  subjective LLM judge in this table.
- That the frozen LLM-summary baseline equals every historical provider/config
  path; it reproduces the old prompt, temperature, max-token cap, summary
  chunk shape, and repeated-compaction behavior used by the removed path.
