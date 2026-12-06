# Continuation and context baseline

The replay exercises two different paths. In the cross-session update suite,
the production consolidator writes an initial fact and later correction from
two separate source sessions. Each checkpoint reads scoped memory from a fresh
session. In the compaction suite, the benchmark writes a long conversation to
PostgreSQL and calls the production continuity and prompt assembly code. It
reloads the persisted session for every checkpoint. Prompts and predictions
from checkpoints are never written into the history.

The two compaction arms both receive the original constraint. The explicit-goal
arm also sets it on the session before replay begins, through the existing goal
field. The goal enters the prompt as ordinary harness state. There is no
oracle evidence.

## Live fixture results

| Suite | Checkpoints correct | What happened |
| --- | ---: | --- |
| Same-session update | 4/4 | The reader used the newest value, recalled the previous value, and abstained on missing information |
| Cross-session update | 3/4 | Fresh sessions recovered current and historical values. The reader guessed the old deployment value when asked for an unsupported rollback value |
| Compaction, history alone | 1/3 | The early constraint left the prompt, and both post-fold checks failed |
| Compaction, explicit goal | 3/3 | The early constraint remained visible at both post-fold checks |

The cross-session replay used ChatGPT `gpt-6.1-sol` for extraction and answers,
Copilot `gpt-4.1` for judging, and local model2vec
`minishlab/potion-base-8M` for dense search with the sparse lane active. Each
source session wrote one fact. The cross-session digest used 34 tokens before
the correction and 62 afterward. The explicit goal added 16 text tokens to
the post-fold prompt, from 835 to 851. These counts exclude provider framing.
The full run took 49.7 seconds. Judge coverage was 14/14 with zero parse
failures. Counts come from a single synthetic scenario per ability. The two
post-fold checkpoints use the same durable boundary, so they are repeated
checks of persistence rather than independent trials.

[Per-checkpoint output](artifacts/continuation-baseline.json)

## How to use this baseline

- Expand knowledge-update, historical, and abstention checkpoints before
  claiming a general continuation gain. Require explicit corrections and
  provenance, and include cases with related facts but missing answers.
  [LongMemEval](https://arxiv.org/abs/2410.10813) ·
  [MemoryAgentBench](https://arxiv.org/abs/2507.05257)
- Compare structured goal and constraint state against history-only compaction
  across several budgets and positions. Measure survival separately from answer
  accuracy and charge for the extra text in every turn.
  [Anthropic context engineering](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents)
- Add interrupted actions and valid retries as a third suite. Hold out task
  families and report both repeat-dead-end rates and false suppression.
  [Attempt ledger](../../../openspec/changes/attempt-ledger/proposal.md)

Use a fresh `machina_continuation_test_<32 hex characters>` database on local
PostgreSQL with pgvector available. The command initializes the database and
writes the synthetic fixture. Without `--answers`, it inspects prompts without
calling a provider.

```bash
MACHINA_EMBEDDING_BACKEND=local \
MACHINA_EMBEDDING_MODEL=minishlab/potion-base-8M \
MACHINA_MEMORY_APPROVAL_ENABLED=false \
python -m machina.research.continuation_bench --db-url "$CONTINUATION_TEST_DSN" \
  --answers --report /tmp/machina-continuation.json
```
