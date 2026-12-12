# Context borrows: compute, structural retrieval, and whole-line evidence

This page documents the three context-mode ideas implemented on top of
Machina's existing artifact, permission, and prompt seams. They are clean-room
implementations: no context-mode code, Node dependency, hook, host execution,
journal/state block, MCP surface, or 16 KB/96 B replacement scheme was taken.

## 1. `compute` — deferred Code Mode for data-heavy work

`machina/tools/compute.py` registers a deferred tool with
`language ∈ {python, shell, node}`, `code`, optional `intent`, `timeout`,
`workdir`, and `input_path`. It exists for one shape of work: the answer is much
smaller than the data.

Execution path:

1. `machina.permissions.tools.action_for_tool("compute")` builds a
   `process.exec` request whose digest binds the actual program text (`content`
   plus argv), cwd, language-specific argv, and timeout.
2. The normal broker guard approves/denies that exact request.
3. `compute` re-validates the broker-stamped snapshot against the argv/cwd/
   timeout/shell payload it is about to run; a mismatch is a validation error,
   not an execution.
4. The program runs through the same `shell_jobs` foreground runner and
   sandbox backend selection as `terminal`. Sandbox mode with a non-isolated
   backend is refused; the approved backend is never downgraded.
5. The full captured output is stored as a `tool:compute` artifact **before**
   any bounded view is returned. Output beyond the capture bound is marked
   `upstream_truncated`/`complete=false`; it is never presented as complete.

The model sees printed stdout when it is small (≤900 chars) or a whole-line
head/tail summary with an exact artifact pointer. It does not see the retained
data. Recover it with `artifact_read`/`artifact_search`.

Discovery stays deferred: `compute` is not in `CORE_TOOL_NAMES`, so the
resident schema cost is zero. The model calls `tool_search("compute")` and then
`tool_invoke("compute", {...})`. The feature playbook adds one line: for a
large local dataset, load `compute` and print only the answer.

Environment exposed to the program:

- `MACHINA_COMPUTE_LANGUAGE`
- `MACHINA_COMPUTE_INPUT` (resolved workspace path when `input_path` is given)

## 2. Structural chunks + ranked artifact search

`machina/core/chunking.py` splits retained artifact text into about 4 KB
chunks with exact `char_start`/`char_end` spans. Rules:

- line-safe: a line is never cut; an oversized line becomes its own chunk;
- Markdown ATX heading paths are tracked outside fenced blocks and stored with
  each chunk;
- a fenced block is kept whole unless it exceeds the hard bound, in which case
  it splits only at line boundaries.

`tool_artifact_chunks` is an additive PostgreSQL table (tsvector generated
column + GIN, trigram GIN on content). It is an index only: it has no
independent ACL, no expiry, and no second evidence copy. Rows cascade with the
artifact, and every search joins the same session-ancestry ACL and expiry
predicate as literal paging.

`artifact_store.store()` indexes a new artifact after the durable insert.
Existing artifacts are backfilled lazily on search (bounded batch), so an
upgrade needs no content scan or rewrite.

`artifact_search` defaults to the legacy `mode="literal"` exact-cursor path.
With `mode="auto"` it uses the ranked index:

- lexical arm: `ts_rank_cd` over `search_tsv`;
- trigram arm: `similarity(content, query)`;
- recency arm: newest artifact first among matching candidates;
- reciprocal-rank fusion (`k=60`) combines the three arms;
- 800-character snippets keep whole lines where possible and report the exact
  character position for `artifact_read`;
- if the chunk index is unavailable or no chunk matches, it falls back to the
  case-insensitive substring scan.

Cursor paging for ranked results binds the query, scope, session, head
revision/source version, and the creation-time basis observed at issue, and
rejects a resume whose evidence basis changed.

## 3. Whole-line-or-pointer packing and prompt-matched archive push

`machina/core/line_pack.py` enforces one rule wherever bounded evidence lines
are packed: a line is kept byte-for-byte, or replaced by an exact recoverable
pointer such as:

```
[machina pointer: artifact=<uuid> chars=<start>-<end>]
```

`artifact_read(artifact_id, offset=start, limit=end-start)` recovers the exact
text. Pointer lines are stable and parseable; `parse_pointer` is tested for
round-trip. Reducer views and hot tool previews use this discipline, so a
bounded view never ends with half a command, path, number, or error line.

`machina/core/prompt_archive.py` derives focused archive queries from the
prompt (quoted phrases, identifiers, content-word bigrams) and merges hits by
agreement + score. Results are bounded and deduped against the live window
before they enter the existing retrieved-evidence list. This only reads the
existing archive path: it creates no journal, no state block, and no second
source of truth. `context_search`/`context_read` remain the explicit recovery
tools.

## Verification

```bash
.venv/bin/python -m pytest -q tests/test_chunking.py tests/test_line_pack.py \
  tests/test_artifact_chunks_db.py tests/test_compute_tool.py tests/test_prompt_archive.py
.venv/bin/python -m ruff check machina tests
.venv/bin/python -m ruff format --check machina tests
.venv/bin/python -m pytest -q
.venv/bin/python tools/architecture_report.py --check
.venv/bin/python tools/bench_token_budget.py --format json --check
```

Database tests require the disposable PostgreSQL harness
(`MACHINA_TEST_DATABASE_URL` pointing at a local
`machina_desktop_test_<32-hex>` database and `MACHINA_HISTORY_SQL_TEST=1`).

## Benchmarks

- `compare/context-borrows/bench_ranked_search.py` — zero-model; 60 artifacts,
  needle in the oldest; literal paging vs ranked search; search calls, tokens,
  latency, success.
- `compare/context-borrows/bench_compute_large_data.py` — live-provider;
  ~2 MB CSV; direct file inspection vs deferred compute; usage-ledger
  total/fresh/cache tokens, wall time, tool calls, success. Run only in a
  scheduled provider slot.

Results are written under `compare/context-borrows/results/`.

## Limitations

- Ranked search indexes text only; binary artifacts are not searchable beyond
  their retained text representation.
- Chunk offsets are Python/PostgreSQL character offsets, not byte offsets.
- The trigram arm depends on the `pg_trgm` extension already present in the
  schema. If the chunk table migration has not run, search falls back to the
  literal path.
- `compute` is a program runner, not a general package installer: the sandbox
  keeps its network and filesystem limits. Container programs use `python3`/
  `node` from the configured terminal image.
- The archive push is deterministic query expansion, not a learned retriever.
