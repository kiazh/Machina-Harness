---
name: context-os
description: Reversible context compression, exact artifact recovery, checkpoints, and provenance memory for long sessions. Use when a conversation, tool output, log, or document is too large to keep in context, when older details were dropped, or when durable facts and decisions must be remembered and recalled across turns.
license: MIT
---

# Context OS

Context OS exposes a stateless, project/session-scoped context engine over MCP.
Stored content is redacted before persistence, and every tool result is bounded
with explicit omission disclosures.

## Tools

- `context_compress` — turn long text or structured transcript/tool entries into
  deterministic receipts, a pinned working ledger, and the active checkpoint
  within `budget_chars`. Returns `compression_id`, `artifact_ids`, omission
  counts, and a tier-L2 headline. `mode="adaptive"` accepts a model-written
  summary in `adaptive.l1`/`adaptive.l2`; the server always appends a fallback
  ledger and falls back to receipts if the summary is empty.
- `context_decompress` — recover a compression by `compression_id`:
  `tier="exact"` restores the stored source verbatim, `tier="L1"` returns the
  receipts/ledger view, `tier="L2"` the headline. Page with `cursor`.
- `context_checkpoint` — persist the task brief, objective, expected artifact,
  constraints, findings with exact counts, open questions, and next action.
  Later compressions fold the active checkpoint automatically.
- `context_search` / `context_read` — find stored chunks and read one exact
  chunk (character-paged, revision-bound cursors).
- `artifact_search` / `artifact_read` — search retained artifacts (literal exact
  positions or ranked) and read exact pages of the original.
- `memory_remember` / `memory_recall` / `memory_digest` — store provenance-tagged
  facts, recall them, or build a bounded query-conditioned digest with omission
  disclosure.

## Workflow

1. Before compacting a long session, call `context_checkpoint` with the verbatim
   task brief (bounded to 1600 chars), objective, artifact, constraints, findings
   with counts, open questions, and next action.
2. Call `context_compress` with `entries` (`kind`: user, assistant, tool,
   result, memory, system, note, chunk; `tool`/`args`/`status`/`call_id` for tool
   pairs) or a single `content` string. Keep `compression_id` and any artifact
   ids in your working notes.
3. Continue with the compact view. To verify an older detail, use
   `context_search` → `context_read`, `artifact_search` → `artifact_read`, or
   `context_decompress` for the exact source. Never guess what an omission hid:
   read it.
4. For durable user preferences, decisions, and facts, call `memory_remember`
   with a clear `source`; use `memory_digest` when many facts might be relevant.

## Edge cases and safety

- Cursors are bound to the scope generation and query/artifact revision. After a
  write in the same scope, restart paged searches from the first page; a stale
  cursor returns `stale_cursor` instead of skipping or duplicating data.
- `project`/`session` are isolated scopes. When a bearer token pins them, do not
  pass a different scope; the call fails with `scope_denied`.
- Empty content, Unicode, CRLF, and multiline text round-trip exactly through
  `context_decompress`. Secrets are redacted before storage, so exact recovery
  returns the redacted stored bytes.
- Tool errors are returned as MCP tool results with `isError: true` and a
  `code` (`invalid_argument`, `not_found`, `scope_denied`, `stale_cursor`,
  `read_only_token`, `store_corrupt`, ...). Fix the argument and retry.
- Prefer `budget_chars` between 640 and 8000 and read pages with `limit` and
  `cursor` rather than requesting oversized single outputs.
