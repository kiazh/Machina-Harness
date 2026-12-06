# Memory benchmark audit — LoCoMo replay harness

Date: 2026-12-05
Scope: `machina/research/locomo_memory.py`, the production memory path it
exercises (`consolidator`, `retriever`, `digest`), and the LoCoMo comparison
against Memori.

This audit separates *measurement* defects from *product* defects. A
measurement defect changes the conclusion even when the memory pipeline is
unchanged; a product defect changes memory quality. Both are listed because the
benchmark exists to rank product changes.

## Summary

The held-out **0.575 judge accuracy is a lower bound**. The index used for that
run lost four of 51 sessions to a silent extraction failure, including the only
evidence session for one temporal question. The harness also sampled 59 of 80
questions from one conversation, compared 161-token memory digests against
518-token lexical context, and dropped unparseable judge labels from the
denominator.

The fixes below make the harness fail loudly, sample fairly, measure at the
right granularity, and report uncertainty. They do not make Memori and Machina
directly comparable: Memori's published 87.0% overall / 90.3% temporal numbers
use a different split, answer model, and judge rubric and must stay in a
separate table.

## Status

| # | Weakness | Severity | Status |
|---|---|---|---|
| 1 | Sampling is not stratified by conversation | High | Fixed |
| 2 | `--reuse-index` has no fingerprint check or run manifest | High | Fixed |
| 3 | Lexical baseline is not token-matched | High | Fixed |
| 4 | Judge parse failures are dropped from the denominator | High | Fixed |
| 5 | Retrieval is scored at session granularity only; no candidate recall | High | Fixed |
| 6 | Replay timestamps are wall-clock, and the digest omits dates | High | Fixed |
| 7 | MMR diversity can starve list answers | Medium | Fixed (seam + retrieval-only review) |
| 8 | No confidence intervals or paired significance tests | High | Fixed |
| 9 | The answer model judges itself | Medium | Fixed (separate judge provider) |
| 10 | The benchmark bypasses production ingestion; dedup scans 1000 rows | Medium | Fixed |
| 11 | Answer and digest truncation can silently lower F1 | Medium | Fixed |
| 12 | `--sessions` silently drops gold evidence from the denominator | Medium | Fixed |

## Fixed during the audit

### 1. Silent extraction loss

`consolidate_from_text()` caught every provider, timeout, and parse error and
returned `[]`. A failed session was indistinguishable from a legitimately empty
one. The held-out index has **4 of 51 sessions with zero facts**, including
`LoCoMo 1 session_21`, the only evidence session for "Around which US holiday
did Maria get into a car accident?".

The replay now calls extraction with `strict=True`, retries transient failures,
aborts on a quota error, and records `sessions_without_facts` in the index.
`consolidate_session` failures (`status == "failed"` or `"partial"`) are also
treated as errors instead of empty successes.

### 2. Index provenance overwritten on reuse

Reusing a gpt-4.1-extracted index with ChatGPT answers rewrote the JSON
`model` field to the answer model. The artifact claimed an extraction that
never happened. `MemoryIndex` now carries `extraction_provider` and
`extraction_model` separately, and the run manifest records both sides.

### 3. One 429 discarded an entire answer arm

Answer arms now checkpoint each completed question, resume from the partial
block, and write atomically. A rate limit costs at most the in-flight
questions.

## Remaining weakness detail

### 1. Conversation-stratified sampling

The original `_select_questions` balanced categories globally but ignored
conversations. The 80 held-out questions were **59 from conversation 1 and 21
from conversation 2**; categories 2 and 4 were entirely conversation 1.
Per-category results were single-conversation estimates.

Selection now uses a greedy fair scheduler: each pick goes to the category with
the fewest selected questions, then to the conversation with the fewest selected
questions within that category. Categories stay balanced globally, and
conversation counts stay within one question of each other whenever the
category availability allows it. A category that exists in only one
conversation is still sampled, but it cannot unbalance the rest of the split.

### 2. Reuse fingerprint and run manifest

`--reuse-index` previously accepted any prior file. A resume with a different
dataset slice, session limit, extraction prompt, embedding model, or ingestion
path silently paired mismatched retrieval with answers.

Each index now stores a SHA-256 configuration fingerprint covering:

- dataset bytes and the selected conversation slice,
- session limit,
- prompt variant and extraction-prompt hash,
- embedding backend/model/space,
- ingestion path (`text` or `session`).

A mismatch raises before any model call. Legacy files without a fingerprint
require `--allow-unverified-index`. The output includes a manifest with git
commit, argv, embedding status, per-model roles, per-arm wall time, and model
call counts.

### 3. Token-matched lexical baseline

The lexical baseline used `k=8` turns and averaged **518 evidence tokens**;
the memory digest averaged **161**. That confounds retrieval quality with
context compression.

`--baseline-max-tokens` now truncates whole turns to a token budget, and the
result reports the achieved mean. Run a matched pair (the held-out retrieval
sweep measured 208.4 digest tokens, so `--baseline-max-tokens 208` is the
pre-registered budget) and an uncompressed pair for reference. Never compare
the uncompressed baseline to the compressed digest as if only retrieval
differed.

### 4. Judge parse failures

`judge_accuracy` averaged only non-null labels. An unparseable judge response
became a skipped question and inflated accuracy.

Metrics now report:

- `judge_accuracy`: CORRECT / all questions, with unparsed labels treated as
  not correct (conservative, used as the headline),
- `judge_accuracy_parsed`: CORRECT / parsed labels,
- `judge_parse_failures` and `judge_coverage`.

### 5. Retrieval granularity and candidate recall

Session-level hits are forgiving: any selected fact from a gold session counts,
even if the fact is unrelated to the annotated turn. The harness now records a
deterministic `fact -> dialogue turn` mapping at ingestion (best token overlap
against the session's turns) and reports:

- `evidence_turn_recall`, `turn_hit_rate`, `turn_mrr` (proxy, mapped facts),
- `candidate_session_recall` and `candidate_turn_recall` before digest
  selection,
- the existing session-level metrics for continuity,
- `skipped_questions` when a limited index cannot cover the gold evidence.

The turn mapping is a heuristic. It is reported as a proxy, not as exact
provenance, and coverage is printed with the result.

### 6. Replay timestamps and digest dates

Replayed sessions and memories were stamped with wall-clock 2026 dates while
the conversations are from 2022–2023. The digest omitted dates entirely, so
temporal answers depended on extraction writing dates into fact text (year
coverage was only 33.8%).

The replay now parses each LoCoMo session date and writes it to the session,
its context chunks, and its extracted memories. The digest labels every fact
with its recorded date (`category · YYYY-MM-DD`), and temporal questions can use
the real conversation date.

### 7. MMR and list answers

The 0.28 redundancy penalty suppressed near-duplicate facts, which are often
the separate list items a multi-hop question needs (category 3 F1 was 0.161).

`--digest-selection mmr|topk` and `--digest-diversity` expose the choice.
The default remains the pre-registered MMR 0.28/6 from the conversation-0
pilot. A retrieval-only sweep on the held-out index (80 questions, weighted
fusion, no answer inference, no model calls) is a **sensitivity check**, not
the selection run:

| Selection | Diversity | Max facts | Turn recall | Turn hit | Session recall | Candidate turn | Tokens |
|---|---|---:|---:|---:|---:|---:|---:|
| MMR | 0.28 | 6 | 0.457 | **0.562** | 0.706 | 0.515 | 208.4 |
| MMR | 0.10 | 6 | **0.460** | 0.550 | 0.708 | 0.515 | 207.3 |
| MMR | 0.00 | 6 | **0.460** | 0.550 | 0.708 | 0.515 | 207.5 |
| top-k | 0.00 | 6 | 0.453 | 0.550 | **0.716** | 0.515 | 207.7 |
| MMR | 0.28 | 8 | **0.463** | **0.562** | **0.747** | 0.515 | 272.6 |
| top-k | 0.00 | 8 | **0.463** | **0.562** | 0.741 | 0.515 | 271.6 |

The spread is within sampling noise at n=80; MMR 0.28/6 keeps the best turn-hit
rate without paying the 31% evidence-token increase of eight facts. Because the
default was fixed on conversation 0 before this sweep, these held-out numbers
are reported as robustness evidence, not as tuning input. The answer run records
the chosen setting.

### 8. Statistical power

Eighty questions with one run and no intervals cannot support a generalization
claim; category 3 had n=8, where one question moves the headline by 2–3 points.

`machina.research.locomo_stats` adds:

- bootstrap 95% confidence intervals for mean F1 and accuracy,
- paired bootstrap intervals for arm differences on the same questions,
- McNemar's exact test for paired judge labels,
- per-category intervals and counts.

Reports must include n, intervals, and parse-failure counts. Increase the
number of held-out conversations before treating a small difference as real.

### 9. Self-judging

The same provider/model generated and judged answers. A separate
`--judge-provider` / `--judge-model` is now supported. When only one model is
available, the self-judge caveat must be reported with the result.

### 10. Production ingestion and dedup window

The replay called `consolidate_from_text`, bypassing chunking, watermarks, and
`consolidate_session`'s retry semantics. It also relied on a dedup query capped
at 1000 memories per agent, so long-lived agents could accumulate duplicates
outside the window.

`--ingestion session` inserts each turn as a context chunk and runs the real
`consolidate_session` path; it is the default for new runs. Dedup now pages
through all memories for the agent instead of stopping at 1000.

### 11. Truncation

Answer generation capped at 64 tokens, and digest overflow could cut the last
fact mid-sentence. Answers now default to 256 tokens (configurable), and digest
overflow drops whole facts before truncating a single over-budget fact.

### 12. `--sessions` and the retrieval denominator

Limiting sessions previously left gold evidence out of the index but still
counted those questions as retrieval misses. Questions whose evidence is not in
the indexed session set are now excluded from retrieval metrics and reported as
`skipped_questions`.

## What the current numbers mean

- The prior held-out Copilot weighted answer arm scored **0.575 judge
  accuracy**, **0.388 F1**, **160.8 evidence tokens**, with 4/51 empty sessions.
  It used the pre-fix digest, so it is a lower bound and not a measurement of
  the current digest.
- Retrieval-only replay of the same flawed legacy index (80 questions,
  weighted fusion, MMR 0.28/6) now measures session recall **0.706**, turn-proxy
  recall **0.457**, turn hit **0.562**, candidate turn recall **0.515**, and
  **208.4 evidence tokens**. It makes no model calls.
- Lexical baseline: **518.3 evidence tokens** (unmatched). Its raw-turn
  retrieval was recall 0.409 / hit 0.475 / MRR 0.354 at turn granularity; this
  is not directly comparable to session-level memory metrics.
- The conversation-0 pilot remains a tuning set. Do not report it as held-out.
- Memori's 87.0% overall / 90.3% temporal numbers are a separate run with a
  different split, answer model, and judge. Keep them in a separate table.

## Run checklist

1. Freeze the split and record the dataset hash.
2. Build the index with `--ingestion session`; confirm
   `sessions_without_facts == 0` and extraction provenance.
3. Run the token-matched lexical baseline and the uncompressed baseline.
4. Run memory answers with a separate judge when available.
5. Verify `judge_coverage`, `judge_parse_failures`, and
   `turn_mapping_coverage`.
6. Report mean F1 and judge accuracy with 95% intervals, paired differences,
   McNemar p-values, evidence tokens, wall time, and per-category n.
7. Keep oracle-evidence scores labeled as oracle, never as retrieval.
