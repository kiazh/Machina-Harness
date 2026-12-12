# Machina 2.10.0

Cleaner menus, a faster turn path, and optional storage compaction.

## Menus and modal focus

Every picker now uses the same larger, centered overlay instead of the old
68-column panel. The MCP menu was the first target; the geometry is shared by
the skills picker, keyboard shortcuts, theme picker, session and agent pickers,
and multi-select menus.

- 92-column default width, centered, with a 64-column floor for narrow
  terminals.
- Two columns of inner padding and a raised menu surface.
- Long action hints keep the full width so the close/confirm affordance is
  never truncated.
- While a dialog is open, the page behind it is dimmed. A terminal cell grid
  cannot do a true blur, so this is a contrast scrim; the menu surface stays
  sharp.

## Faster turns

- Background memory extraction now defaults to low reasoning effort instead of
  max, cutting the deterministic post-turn stall from roughly 8–10 seconds to
  roughly 3–4 seconds per task.
- Routine edits, refactors, bug fixes, and simple algorithm changes no longer
  spend model round trips on skill discovery. Security, ML, math, and
  framework-specific work still route through skills.
- The perf playbook now asks for one baseline and one after measurement; the
  design playbook verifies once after the final edit.

In the 10-task × 3 live suite Machina kept **30/30**, with a **275.5s** suite
wall median and **392,677** total tokens. Per-task wall wins were 7/10, so the
token lead is the statistically reliable one; the benchmark page records the
limits.

## Storage and retrieval

- `machina storage report` shows growth by table and the active dense backend.
- `machina storage compact` can move RAG document vectors to an optional 4-bit
  turbovec cache and re-embed canonical text with `storage rebuild`; PostgreSQL
  remains canonical and `context_archive` vectors are retained.
- Dense backend selection is dynamic: the local profile prefers turbovec when
  installed, the server profile keeps pgvector.
- Ranked artifact search is opt-in (`mode="auto"`); literal search and exact
  cursors remain the default.

## Documentation

- LoCoMo: the README now surfaces the best measured score, and the comparison
  page records the ceiling proof (85.0% published-rubric best arm, 71.2%
  strict, 91.5% session recall on conversations 1–2; 90 was not reached).
- The live benchmark page records the before/after 10-task suite and held-out
  results, plus the turn-time A/B.
- README pronunciation line and refreshed token counts.

## Fixes

- CLI lazy exports and the database seam now honor live module bindings.
- Optional turbovec tests skip cleanly when the backend is unavailable.
- Architecture, token-budget, and self-model checks stay green.

## Verification

- Backend: **2213 passed, 133 skipped**.
- UI: **1492 passed, 6 skipped**.
- TypeScript, ESLint, architecture ratchet, token budget, and self-model:
  clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.0.tgz`:
    `1fd83a7be0f38cdce3f78db01bca4c735f38df1236f83ef8df25f3b7ed3ea252`
  - `machina-setup-source-2.10.0.tar.gz`:
    `9cab44e435a0da6fc50274d00650be4a16f708e8f0606b75df8d319e1c96db62`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
