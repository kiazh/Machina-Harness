# Remember failed actions

## Problem

Machina records tool failures in the transcript, but it does not select them as
durable, task-scoped state. After a compaction boundary — or in a later session
— the agent can retry an action that already failed, for the same reason, with
the same arguments. The current anti-repeat guidance is turn-local; the memory
digest selects facts, not attempts; and compaction keeps a tail summary rather
than a failure record.

External evidence says this is the wrong default. Manus reports that keeping
failed actions and their errors in context is what stops the model repeating
them. LongMemEval-V2 explicitly scores "environment gotchas" — recurring local
traps. ACE shows that structured bullets with provenance and counters beat
summaries that suffer brevity bias and context collapse. MemoryAgentBench shows
that conflict resolution does not emerge from better retrieval alone.

## What changes

Record a small, structured **attempt ledger** from failed tool calls. Retrieve
ledger entries by task/action overlap and inject at most three "do not retry"
bullets, with the reason and the precondition that would make a retry valid.
Keep the full evidence in the existing transcript and artifacts; the block is
an index, not a replacement.

V1 is deterministic and makes no extra model calls:

- extraction from tool result metadata (tool name, normalized arguments, error
  class, exit status, workspace),
- deduplication by `(agent, scope, action, error_class)`,
- scope matching by agent, workspace, and session lineage,
- last-write supersession when a later success or a changed precondition
  invalidates an entry.

## Scope

In scope: tool-trap tasks in the terminal and coding flows; bounded injection
into the turn context; telemetry for selected, suppressed, and expired entries.

Out of scope for v1: abandoned plan steps (there is no plan-step abstraction
to hook yet), LLM judgment of every failure, cross-user sharing, automatic
changes to tool definitions, and deleting failed evidence.

## Evidence and gates

Build a synthetic trap suite of 20–30 tasks (a command that always fails, a
missing file, a wrong API parameter, and a retry after the missing prerequisite is restored). Compare the
current harness with the ledger behind a config flag.

Ship only if:

- repeat-dead-end rate falls by at least 30%,
- false suppression (blocking a valid retry) stays below 5%,
- token overhead stays at or below 5% on tasks with no relevant dead end.

The suite and per-task outputs are committed with the change. Do not report a
single aggregate without the per-task table.
