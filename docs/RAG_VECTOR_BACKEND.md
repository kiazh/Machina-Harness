# Optional turbovec dense-vector backend

Status: **dynamic**, default policy `rag_vector_backend=auto`. A local
single-writer profile prefers 4-bit turbovec when the optional dependency is
installed; a server profile keeps pgvector. Explicit `pgvector`/`turbovec`
values always win. See [`compare/turbovec/`](../compare/turbovec/README.md)
for measured results. On the 8 GB arm64 benchmark host, 4-bit turbovec was
6–8× smaller than float32, built a 1M × 768 index in 17.5 s, loaded it in
0.9 s, and answered k=10 in ~2 ms, with R@10 0.78–0.87 on clustered synthetic
data and 0.94 on real text; 2-bit was substantially less accurate. pgvector
HNSW remained better on a small real-text corpus, so server and recall-first
profiles keep it.

PostgreSQL is and stays the canonical store: chunk text, metadata, search
text, ACL/session ancestry, retention, transactions, and the full-text (FTS)
branch are unchanged. turbovec is only an optional **dense candidate
generator**; results are re-read from PostgreSQL, merged with FTS through the
existing weighted RRF path (`HybridSearch`), and ranked/reranked exactly as
before.

## Install

```bash
pip install -e ".[rag-turbovec]"     # or: uv pip install turbovec
```

Core installs do not require it. The import is guarded: with the extra absent,
selecting `turbovec` logs a line and keeps using pgvector.

## Configure

```yaml
# ~/.machina/config.yaml
rag_vector_backend: auto           # auto (default) | pgvector | turbovec
rag_vector_profile: local          # local (default) | server
rag_vector_storage: postgres       # postgres (default) | compact
rag_turbovec_path: ""              # default: MACHINA_HOME/rag/turbovec
rag_turbovec_bit_width: 4          # 4 (default) | 2
```

Environment equivalents: `MACHINA_RAG_VECTOR_BACKEND`,
`MACHINA_RAG_VECTOR_PROFILE`, `MACHINA_RAG_VECTOR_STORAGE`,
`MACHINA_RAG_TURBOVEC_PATH`, `MACHINA_RAG_TURBOVEC_BIT_WIDTH`.

`auto` is deterministic: dense disabled → pgvector; compact storage →
turbovec (or pgvector with an audited fallback when unavailable); server
profile → pgvector; local profile + installed turbovec → turbovec.
`rag_vector_storage=compact` stops writing float32 `embedding` columns to
PostgreSQL and uses turbovec 4-bit as the only dense store. Text, metadata,
ACLs, retention, transactions, and FTS remain canonical. An empty cache
bootstraps from canonical vectors on first search; in compact mode it
re-embeds canonical text.

`rag_vector_backend` participates in the shared RAG pipeline identity
(`machina/tools/rag.py`), so changing it rebuilds the pipeline instead of
leaking a stale backend into later turns. If `embedding_backend` is `off`,
there is no dense branch and this setting has no effect.

## Consistency contract

- **One source of truth.** The index stores only `uint64 id -> vector` plus a
  derived UUID/scope manifest. Text, metadata, and authorization always come
  from `context_chunks`. A turbovec result is fetched by id with the same
  `session_id` + `chunk_type` predicate as the pgvector statement.
- **Postgres first.** `RAGPipeline.index_document` commits the canonical
  transaction, then reconciles that document source in the cache. Cache
  failure is logged/audited (`rag_turbovec_index_update_failed`) and never
  rolls back or fails the insert.
- **Fallback, never empty.** A missing, corrupt, stale, model-mismatched, or
  locked index raises a typed adapter error; `HybridSearch` audits
  (`rag_dense_backend_fallback`) and runs the pgvector statement. In compact
  storage there is no pgvector column, so the same failure degrades to the
  keyword branch with an audit event instead of an empty dense branch.
- **Deletes.** A re-index removes the source's previous vectors. Deletes
  outside the pipeline (retention/session cascade) can leave stale ids; the
  SQL-derived allowlist keeps them out of results, searches opportunistically
  remove them, and a rebuild reclaims space.
- **Identity.** The manifest records embedding model, dimension, bit width,
  schema version, chunk count, and created/updated timestamps. A model or
  dimension change invalidates the cache (fallback to pgvector) until rebuilt.
- **Allowlists are canonical.** Scope ids come from a PostgreSQL predicate
  (`session_id` + `chunk_type`, plus non-NULL embedding only when PostgreSQL
  stores vectors), then map to turbovec ids. Project/ACL/retention predicates
  belong to that same SQL scope; the adapter never authorizes from its
  manifest.
- **Single writer.** Writers take an OS file lock; a concurrent writer fails
  closed (`TurboVecBusy`). Readers keep an in-memory snapshot and refresh when
  the manifest generation changes.
- **Rebuildable.** `python -m machina.rag.turbovec_index --model <model-id>`
  streams canonical document rows and rewrites the index. In compact storage,
  `machina storage rebuild --model <model-id>` re-embeds canonical text when
  the cache is lost. Deleting the whole index directory is always safe.

## Storage accounting and compaction

```bash
machina storage report                 # table/index sizes, vector bytes, policy
machina storage compact --dry-run      # measure without changing data
machina storage compact --model <id> --yes [--vacuum] [--no-persist]
machina storage rebuild --model <id>   # recover a lost compact cache from text
machina storage prune --yes            # run configured retention now
```

`storage compact` builds turbovec from the existing float32 document vectors,
nulls only `context_chunks.embedding` for `chunk_type='document'` in bounded
batches, and drops the pgvector dense index when no other chunk type still
needs it; it never nulls `context_archive` vectors (turbovec is a RAG-document
cache, so nulling archive vectors would lose context-recall candidates). It
optionally runs `VACUUM FULL`. On success it persists
`rag_vector_storage=compact` and `rag_vector_backend=auto` (disable with
`--no-persist`). `storage report` also reports retention settings and dead
tuples.

## Limits

- turbovec is a **linear scan**, not HNSW/IVF: query cost grows with corpus
  size. Measure before using it at 10M+ vectors.
- 2/4-bit TurboQuant is **lossy**. The index ranks candidates; PostgreSQL
  still returns the exact stored text. Recall is reported in the benchmark.
- Payload bit flips are not checksummed by turbovec itself. The adapter
  validates structure, counts, and id spot-checks; a periodic rebuild is the
  integrity scrub.

## Artifact semantic search (future)

The adapter's `TurboVecStore` is generic (stable ids + scope manifest), so the
artifact store (`tool_artifact_chunks`) can reuse it later: embed structural
chunks after the durable insert, keep the `artifact_search` ranked/FTS path
canonical, and use turbovec only to propose chunk ids before re-reading them
under the existing session-ancestry/expiry join. That wiring is deliberately
not included in this pass; retrieved context tokens are therefore unchanged.
