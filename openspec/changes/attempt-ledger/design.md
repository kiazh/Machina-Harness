# Design

## Goal

Make a failed action and its reason selectable in a later turn or session, so
the agent stops repeating dead work, without deleting the failure evidence and
without adding a model call to the turn path.

The ledger is an index over evidence that already exists:

- write once when a tool call fails,
- select by scope and lexical overlap with the current ask,
- inject at most three bullets, 80 tokens, with a retry precondition,
- invalidate on success, scope change, or age.

Abandoned plan steps are deferred: the harness has no durable plan-step
abstraction to hook, so v1 does not invent one.

## Write path

Hook `ToolResultRecorder.record_action_joined` after `_write_chunk`, where the
outcome, tool name, args, redacted result, agent, and session are already in
hand. Extend `write_chunk` to return the durable chunk id (the pending path
already mints a UUID; the store path returns the row) and store it as
`evidence_chunk_id`. That keeps the entry restorable and non-destructive.

Eligibility is deterministic:

- `_failed` or a result beginning with `Error:` is a candidate.
- Transport/transient failures (`timeout`, `connection_reset`, `rate_limited`)
  are not recorded.
- Permanent classes are active immediately: `command_not_found`,
  `file_not_found`, `permission_denied`, `invalid_arguments`,
  `missing_dependency`, `auth_required`, `unsupported_operation`,
  `approval_denied`.
- Ambiguous classes (`test_failure`, `syntax_error`, `nonzero_exit`) are
  stored but selected only after a second failure of the same signature, so a
  normal red test does not become a permanent "do not retry".

`classify_error` is a pure regex over the first non-empty line of the redacted
result: strip ANSI, paths, line numbers, and IDs, then map to one class. Tests
cover each class and the fallback.

`task_signature` is the normalized content words of the turn goal (top eight,
stopwords removed), from the session goal when present, otherwise the user
message. It ranks retrieval; it is not part of the uniqueness key.

`scope_key` is a hash of agent, workspace root (`desktop_workspace_root`,
`config.workspace_root`, or the resolved cwd), and parent session lineage. A
different workspace cannot inherit another workspace's dead ends.

`action` is a redacted one-line `tool + normalized args`; `action_hash` is a
stable hash of the same normalized form. `reason` is the redacted first line,
capped at 160 characters. Args and results pass through the existing
`redact_secrets` before storage.

`retry_precondition` is a per-class template, never model output: missing file
→ "Retry only if the file exists"; permission → "Retry only with approval or a
permitted path"; command → "Retry only if the tool is installed"; invalid args
→ "Retry only with corrected arguments"; ambiguous → "Retry only after a change
that addresses the failure".

Dedupe: on conflict of `(agent_id, scope_key, action_hash, error_class)` among
active rows, update `last_seen_at` and increment `seen_count`; never insert a
second active row.

Success: a completed call with the same `action_hash` in the same scope marks
matching active rows `superseded`. The evidence stays.

## Storage

New table `attempt_ledger`, following the additive-DDL pattern used by
`tool_artifacts`:

```sql
CREATE TABLE IF NOT EXISTS attempt_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_id TEXT NOT NULL,
    session_id UUID REFERENCES sessions(id) ON DELETE SET NULL,
    scope_key TEXT NOT NULL DEFAULT '',
    task_signature TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    action_hash TEXT NOT NULL,
    error_class TEXT NOT NULL,
    reason TEXT NOT NULL,
    retry_precondition TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'superseded', 'expired')),
    seen_count INTEGER NOT NULL DEFAULT 1,
    evidence_chunk_id UUID REFERENCES context_chunks(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS attempt_ledger_active_key
    ON attempt_ledger(agent_id, scope_key, action_hash, error_class)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS attempt_ledger_scope_recent
    ON attempt_ledger(agent_id, scope_key, status, last_seen_at DESC);
```

Add the table to `machina/db/schema.sql` and the mirrored idempotent DDL in
`machina/db/connection.py`, then bump `_RUNTIME_SCHEMA_VERSION`.

A new table is deliberate. `context_chunks` has no queryable status or unique
key and its payload is opaque msgpack; `memories` is for extracted facts and
would need three coordinated category CHECK edits plus extraction changes.
Attempts need exact action identity, status transitions, and dedupe, not
semantic similarity.

## Read and selection

At `context_prep.prepare`, after `collect_memory_evidence`, call
`AttemptLedger.select(agent_id, scope_key, query, limit=3)`:

1. filter `status = 'active'` and `agent_id` + `scope_key`,
2. rank by token overlap between the query/task signature and
   `task_signature` + `action`, tie-break by `last_seen_at`,
3. exclude ambiguous classes with `seen_count < 2`,
4. return at most three.

Render:

```text
[do not retry: 2 known dead ends]
- `pytest tests/foo.py` — file not found. Retry only if the file is created.
- `git push origin main` — permission denied. Retry only with approval.
[+1 omitted]
```

The header, each bullet, and the omission line are whole units; the renderer
drops whole bullets to stay within 80 tokens and discloses the omitted count.
No entries means no block and no budget change.

## Injection seam

Append the block as a synthetic `ContextChunk(chunk_type="memory",
category="do_not_retry", importance=1.0)` with the highest retrieved score.
It then flows through the existing `retrieved` section of
`PromptAssembler.assemble` and the per-step projection.

Why not the alternatives:

- `ProjectionPins.blockers` is built synchronously from `session.state` in
  `request_gate._collect_pins`; adding a database read there couples request
  projection to storage.
- `required_tail` is appended to the system prompt. It survives truncation but
  changes the prefix every turn, which fights KV-cache stability (Manus).
- A new assembler section would duplicate the retrieved-budget path.

The block is small and scored highest; a test with a saturated memory digest
must still show it. If the assembler cannot guarantee that after the first
implementation, the fallback is the `blockers` pin, not a silent drop.

## Invalidation

- Success on the same `action_hash` in the same scope → `superseded`.
- Different workspace → different `scope_key`; old rows are not selected.
- Lazy expiry: rows with `last_seen_at` older than
  `attempt_ledger_ttl_days` (default 30) are marked `expired` during selection.
- Dependency-version or user-constraint changes are not detected in v1. The
  retry precondition text and the TTL bound the staleness; a future slice can
  add an explicit invalidation signal.

## Configuration

| Key | Default | Meaning |
| --- | ---: | --- |
| `attempt_ledger_enabled` | `false` | Write and inject; off until the trap gate passes |
| `attempt_ledger_max_items` | `3` | Maximum bullets in the block |
| `attempt_ledger_max_tokens` | `80` | Hard block budget |
| `attempt_ledger_ttl_days` | `30` | Lazy expiry for unrefreshed entries |

## Telemetry and safety

- Audit `attempt_ledger` with `selected`, `suppressed`, `expired`, `omitted`,
  and `tokens`; never content.
- All stored text is redacted before insert; `reason` and `action` are bounded.
- Ledger read/write failures call `record_failure("attempt_ledger", error)` and
  never fail the turn.
- Disabling the flag stops both writes and injections.

## Verification

Unit tests: classification table, dedupe and seen-count, scope isolation,
success supersession, TTL expiry, render budget and omission, disabled flag,
and a saturated-context test proving the block survives projection.

Integration: a failed tool call in `tests/test_tool_batch_phases.py` writes one
row; a turn with a matching entry renders one block and audits the counts.

Benchmark: `machina/research/attempt_bench.py` runs 20–30 trap tasks with the
ledger off and on, reporting repeat-dead-end rate, false suppression, token
overhead, and per-task outcomes. Ship only on the proposal's gates.
