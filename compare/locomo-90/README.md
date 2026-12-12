# LoCoMo 90+ investigation

This directory holds the reproducible artifacts for the question: **can
Machina's LoCoMo memory pipeline reach 0.90 judge accuracy, 0.90 session
recall/hit, 0.90 turn recall/hit, and 0.90 token F1 under the measured
constraints?**

The short answer is **no**. The hard ceiling is the answer model on gold
evidence, not retrieval. The report in [`REPORT.md`](REPORT.md) gives the
quantitative proof; this README explains how every number was produced.

## Environment

- Dataset: `/Users/shadow/.machina/locomo/locomo10.json`
  - SHA-256 `79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`
  - 10 conversations, 1,986 QA pairs, CC BY-NC 4.0. **Not committed.**
- Answer/extraction model: `opencode-go/muse-ember-1.1-free`
  (`MACHINA_REASONING_EFFORT=max`).
- Judge: `copilot/gpt-4.1`, through the separate judge seam. The answer model
  never judges itself.
- Embeddings: local `minishlab/potion-base-8M` (`model2vec`). Install it in the
  venv if missing: `uv pip install --python .venv/bin/python 'model2vec>=0.10.0'`.
- Database: the local PostgreSQL test database (`DATABASE_URL` in `.env`).
  Every replay uses a unique `locomo90-*` agent prefix.

## Split

The evaluation split is conversations 1–2, 80 questions selected by
`_select_questions` (category- and conversation-balanced): 24 multi-hop,
24 temporal, 8 open-domain, 24 single-hop. Conversation 0 is the tuning set;
conversations 3–4 are the held-out validation split.

## Commands

Use `python -m` (not the file path) so the worktree's `machina` package is the
one that runs; a direct script path resolves the editable install instead.

### 1. Build the index and measure the current pipeline

```bash
MACHINA_REASONING_EFFORT=max MACHINA_EMBEDDING_BACKEND=local \
  .venv/bin/python -m machina.research.locomo_memory \
  /Users/shadow/.machina/locomo/locomo10.json \
  --skip-conversations 1 --conversations 2 --max-questions 80 \
  --prompt-variants new --ingestion session --fusion-modes weighted \
  --agent-prefix locomo90-baseline --concurrency 3 --keep \
  --provider opencode-go --model muse-ember-1.1-free \
  --provider-read-timeout 300 \
  --output compare/locomo-90/baseline-index.json
```

This writes `baseline-index.json` (index + 6-fact retrieval). The answer arm
resumes from it:

```bash
... --reuse-index compare/locomo-90/baseline-index.json \
  --answers --judge --judge-provider copilot --judge-model gpt-4.1 \
  --answer-max-tokens 4096 --output compare/locomo-90/baseline-answers.json
```

### 2. Oracle ceilings

```bash
# Gold dialogue turns fed to the same answer model and judge.
PYTHONPATH=. .venv/bin/python tools/locomo_ceiling.py turns \
  --dataset /Users/shadow/.machina/locomo/locomo10.json \
  --skip-conversations 1 --conversations 2 --max-questions 80 \
  --output compare/locomo-90/oracle-turns.json

# Facts extracted from the gold sessions (the stronger oracle).
PYTHONPATH=. .venv/bin/python tools/locomo_ceiling.py facts \
  --dataset /Users/shadow/.machina/locomo/locomo10.json \
  --skip-conversations 1 --conversations 2 --max-questions 80 \
  --index compare/locomo-90/baseline-index.json --max-items 12 \
  --output compare/locomo-90/oracle-facts.json

# Deterministic F1 ceilings (no model calls).
PYTHONPATH=. .venv/bin/python tools/locomo_ceiling.py f1 \
  --dataset /Users/shadow/.machina/locomo/locomo10.json \
  --skip-conversations 1 --conversations 2 --max-questions 80 \
  --output compare/locomo-90/f1-ceiling.json
```

### 3. Improved retrieval arm (12 facts, session-diverse selection)

```bash
... --reuse-index compare/locomo-90/baseline-index.json --refresh-retrieval \
  --answers --judge --judge-provider copilot --judge-model gpt-4.1 \
  --answer-max-tokens 4096 --max-items 12 --max-chars 4000 \
  --candidate-limit 32 --session-penalty 0.1 --no-access-updates \
  --output compare/locomo-90/best-12f.json
```

`--no-access-updates` makes retrieval read-only. The legacy replay updated
`last_accessed` while scoring, so early questions changed the ranking of later
ones. The corrected protocol is deterministic.

### 4. Held-out validation (conversations 3–4)

Build a fresh index with `--skip-conversations 3 --conversations 2` and the
same flags, then run the same 12-fact arm. The validation arm is not used for
any tuning decision.

### 5. Ceiling and loss decomposition

```bash
PYTHONPATH=. .venv/bin/python compare/locomo-90/ceiling_analysis.py \
  --dataset /Users/shadow/.machina/locomo/locomo10.json \
  --index compare/locomo-90/baseline-index.json \
  --baseline compare/locomo-90/baseline-answers.json \
  --best compare/locomo-90/best-12f.json \
  --oracle-turns compare/locomo-90/oracle-turns.json \
  --f1-ceiling compare/locomo-90/f1-ceiling.json \
  --output compare/locomo-90/ceiling.json
```

## Artifact map

| File | Contents |
|---|---|
| `baseline-index.json` | Ember extraction index + 6-fact retrieval arms |
| `baseline-answers.json` | Baseline answers, judges, per-question timing/tokens |
| `baseline-readonly.json` | 6-fact retrieval rerun with access updates off |
| `best-12f.json` | 12-fact, session-diverse, read-only retrieval arm |
| `oracle-turns.json` | Gold dialogue-turn answer/judge ceiling |
| `oracle-facts.json` | Gold-session fact answer/judge ceiling |
| `f1-ceiling.json` | Best contiguous-span and grounded bag-of-tokens F1 |
| `rejudge-published.json` | Baseline/best/oracle answers re-judged with the published rubric + blank guard |
| `rejudge-published-oracle.json` | Earlier oracle-only re-judge (kept for provenance) |
| `validation-index.json` | Conversations 3–4 index and 6-fact retrieval |
| `validation-baseline-6f.json` | Held-out baseline answer arm |
| `validation-best-12f.json` | Held-out 12-fact answer arm |
| `validation-oracle-turns.json` | Held-out gold-turn answer/judge ceiling |
| `ceiling.json` | Index/candidate/oracle ceilings and loss decomposition |
| `per-question.csv` | Flat per-question rows for the baseline and best arms |

Raw per-question JSON is embedded in each result file under
`answers.<variant>.<fusion>.scores` (and `retrieval...scores`). No gold labels
were changed. Oracle evidence is labeled `oracle-*` and is never part of a
non-oracle score.
