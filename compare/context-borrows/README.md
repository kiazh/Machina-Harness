# Context-borrows benchmarks

Evidence for the three borrowed ideas. Scripts write JSON under `results/`;
generated task data and live logs are gitignored.

## Ranked artifact search (zero model)

```bash
MACHINA_TEST_DATABASE_URL=postgresql://.../machina_desktop_test_<32hex> \
  PYTHONPATH=. .venv/bin/python compare/context-borrows/bench_ranked_search.py
```

60 retained artifacts, one needle in the oldest. Literal substring paging scans
the newest 50 artifacts first and needs a cursor; ranked search indexes the
chunks lazily and finds the oldest evidence in one call.

Latest measured result (`results/ranked_search.json`):

| arm | calls | tokens | latency | success |
|---|---:|---:|---:|---|
| literal paging | 2 | 470 | 142 ms | yes |
| ranked cold (backfill) | 1 | 93 | 52 ms | yes |
| ranked warm | 1 | 89 | 2.6 ms | yes |

Tokens use Machina's canonical tokenizer over the model-facing tool envelope.

## Compute on a large CSV (live provider only)

```bash
PYTHONPATH=. .venv/bin/python compare/context-borrows/bench_compute_large_data.py \
  --provider opencode-go --model muse-ember-1.1-free
```

Creates a ~2 MB CSV, then runs two headless sessions: direct file inspection
(compute unavailable) and deferred `tool_search("compute")` +
`tool_invoke("compute", ...)`. It reads the durable `llm_usage` ledger for
total/fresh/cache tokens and records wall time, tool calls, and success against
the exact expected answer.

This benchmark makes real provider calls. Run it only in a scheduled provider
slot. The script deletes its disposable benchmark database afterward.

A single preliminary compute arm completed before the paired run was deferred:
success in 3 agent iterations / 2 tool calls, 14,732 ledger tokens
(4,996 fresh, 7,144 cache-read), ~15.9 s wall. See
`results/compute_large_data_preliminary.json`. It is not a baseline comparison;
the paired result is produced by the scheduled after-run.
