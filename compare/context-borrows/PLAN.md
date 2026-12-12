# Implementation plan and status

1. **Compute/Code Mode** — deferred `compute` tool, broker digest binds
   language/program/cwd/argv/timeout, existing sandbox + `shell_jobs` runner,
   full output retained before a bounded view, artifact recovery, schema/
   permission/catalog/playbook wiring, unit + agent-loop tests. **Done.**
2. **Structural retrieval** — `chunking.py`, additive `tool_artifact_chunks`
   migration (tsvector/GIN + trigram), lazy backfill, ranked RRF search with
   literal fallback, 800-char snippets, ACL/expiry reuse, DB tests. **Done.**
3. **Whole-line-or-pointer + archive push** — `line_pack.py` integrated into
   reducers and hot previews; prompt-matched archive queries with agreement
   ranking, live-window dedupe, bounded output, no journal; tests. **Done.**
4. **Docs and gates** — docs, token-budget baseline update, architecture
   ratchet, ruff, full pytest, zero-model benchmark. **Done except the live
   compute benchmark, which is deferred to the scheduled after-run.**
