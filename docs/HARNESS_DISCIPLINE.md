# Harness discipline: deliverables and search promotion

Machina's repair/exploration controllers (`machina/core/task_run.py`) already
enforce *process* discipline deterministically: turn/tool budgets, loop
nudges, verification evidence. This document adds two narrow, deterministic
mechanisms in the same spirit — no hard stops, no new permission paths, no
model calls in the checking logic itself.

The motivating source is the Mismatched Geniuses / “Don’t Train the Model,
Evolve the Harness” line of work: when the model is fixed, capability comes
from the harness around it — what it is asked to produce, how outputs are
verified, and how candidate harness variants are selected. The two
mechanisms below are the parts of that idea that can be made *deterministic*
and therefore testable without RFC-style ambiguity: exact rules, exact
thresholds, exact file states.

The executable loop that proposes, trials, and promotes those mechanisms is
documented in [`HARNESS_OPTIMIZATION.md`](HARNESS_OPTIMIZATION.md).

## 1. Deliverable discipline (`machina/core/deliverables.py`)

A bounded contract for prompts that name an exact output file.

**Extraction is conservative.** `extract_deliverables` only accepts a
path-like token (a filename with a 2–8 character alphabetic extension, or an
`output/` path) when at least one holds:

- it carries a directory component (`output/report.md`, `docs/x.md`),
- it was quoted or backticked (`` `notes.md` ``),
- a write verb (`write/create/save/generate/export/…`) or `as/to/into/named`
  appears within the preceding six words (`create a summary.txt`).

Plain mentions invent nothing: “fix the bug in `app.py`” and ordinary chat
extract no contract, so research/exploration turns are untouched.

**Tracking.** `DeliverableTracker.observe_entry` folds successful
`write_file`/`edit_file` calls (matched by basename — a wrong-directory write
is still an *attempted* deliverable, which is how misplacement is detected),
records full `write_file` contents for chunk analysis, and notes when a
final answer is taken.

**Verification at completion.** `verify()` checks each named file at its
named location: `satisfied` (exists, non-empty), `missing`, `empty`,
`wrong_directory`, or `scratch_only` (only under a scratch/temp segment or
the system temp root outside the workspace).

**Chunked-write recovery.** When successive full-file writes were meant as
appends, each overwrites the last. Recovery reassembles the concatenation
only when the evidence is unambiguous: ≥2 distinct non-empty contents, none
containing another, and the file on disk exactly equals the last chunk.
Anything ambiguous (e.g. a later write that contains an earlier one — a
revision, not a chunk) is left alone.

**Integration is one nudge.** `TaskRunPolicy` feeds observations to the
tracker and, at a completion-adjacent moment (final-answer step, verified
work, or a turn that moved past the last matching write), runs recovery
then emits at most one bounded nudge listing unmet deliverables. It never
stops the turn, blocks a tool, or fires when nothing was extracted. The
summary view exposes per-deliverable status for observability.

## 2. Harness-search promotion (`tools/harness_optimize/search.py`)

Bookkeeping for evolving harness candidates without training the model.
Candidates are *proposed* (in a live loop, by a proposer model); here we
only decide promotion from deterministic trial metrics
(`score`, `passed`, `tokens`, `used_held_out`). No function in this module
calls a model.

- **3-trial aggregation.** Fewer than `trials_required` (default 3) trials
  cannot promote — that is noise, not evidence.
- **Pooled score.** `mean(score) + all_pass_bonus (if every trial passed)
  − token_cost_per_1k × (mean_tokens/1000)`.
- **Min-delta promotion.** A candidate replaces the incumbent only when its
  pooled score beats the incumbent’s recomputed pooled score by at least
  `min_delta` (default 0.02). Near-ties stay put.
- **Incumbent recomputation.** The incumbent score is always recomputed
  from raw trial metrics under the *current* config. A stored score from
  older weights is provenance only and is ignored — this kills the
  stale-weight bug where an inflated historical score blocks (or waves
  through) promotion.
- **Contamination guard.** Any trial with `used_held_out=True` disqualifies
  the candidate outright. A contaminated incumbent is replaceable by an
  uncontaminated candidate meeting the trial bar.
- **Frontier lineage & orphans.** `PromotionLedger` tracks the champion
  chain. A candidate whose parent chain does not reach the frontier (parent
  rejected, unknown, or itself orphaned) is recorded as an orphan and
  cannot promote until re-parented; orphans stack in submission order
  behind rejected parents, keeping the rejected history auditable.

The proposer is named, not invoked:

```python
DEFAULT_PROPOSER_MODEL = "opencode-go/muse-ember-1.1-free#max"
```

That constant is configuration for a future live proposer loop. Tests and
promotion paths never call it; they operate on supplied metrics only.

## Limits

- Deliverable extraction is intentionally narrow: prompts that imply an
  output without naming it get no contract (by design — false contracts are
  worse than none).
- Basename matching means two deliverables with the same filename in
  different directories share write history; satisfaction is still judged
  at each named path, so the worst case is a slightly eager nudge.
- Chunk recovery only handles the unambiguous append-by-overwrite shape;
  `edit_file` chunks (no full content) are tracked as attempts, not
  reassembled.
- Promotion rules are only as good as the trial metrics fed in; scoring,
  trial design, and proposer prompting live elsewhere. This module makes
  the *decision* reproducible, not the experiments themselves.
