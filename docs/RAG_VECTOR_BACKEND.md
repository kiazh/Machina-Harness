# Optional turbovec dense-vector backend

Status: **opt-in prototype**, default remains **pgvector**. See
[`compare/turbovec/`](../compare/turbovec/README.md) for measured results and
the release verdict. On the 8 GB arm64 benchmark host, 4-bit turbovec was
6–8× smaller than float32, built a 1M × 768 index in 17.5 s, loaded it in
0.9 s, and answered k=10 in ~2 ms, with R@10 0.78–0.87 on clustered synthetic
data and 0.94 on real text; 2-bit was substantially less accurate. pgvector
HNSW remained better on a small real-text corpus and is still the default.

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
rag_vector_backend: turbovec       # pgvector (default) | turbovec
rag_turbovec_path: ""              # default: MACHINA_HOME/rag/turbovec
rag_turbovec_bit_width: 4          # 4 (default) | 2
```

Environment equivalents: `MACHINA_RAG_VECTOR_BACKEND`,
`MACHINA_RAG_TURBOVEC_PATH`, `MACHINA_RAG_TURBOVEC_BIT_WIDTH`.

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
  (`rag_dense_backend_fallback`) and runs the pgvector statement. The dense
  branch does not silently become empty.
- **Deletes.** A re-index removes the source's previous vectors. Deletes
  outside the pipeline (retention/session cascade) can leave stale ids; the
  SQL-derived allowlist keeps them out of results, searches opportunistically
  remove them, and a rebuild reclaims space.
- **Identity.** The manifest records embedding model, dimension, bit width,
  schema version, chunk count, and created/updated timestamps. A model or
  dimension change invalidates the cache (fallback to pgvector) until rebuilt.
- **Allowlists are canonical.** Scope ids come from a PostgreSQL predicate
  (`session_id` + `chunk_type` + non-NULL embedding), then map to turbovec
  ids. Project/ACL/retention predicates belong to that same SQL scope; the
  adapter never authorizes from its manifest.
- **Single writer.** Writers take an OS file lock; a concurrent writer fails
  closed (`TurboVecBusy`). Readers keep an in-memory snapshot and refresh when
  the manifest generation changes.
- **Rebuildable.** `python -m machina.rag.turbovec_index --model <model-id>`
  streams canonical document rows and rewrites the index. Deleting the whole
  index directory is always safe.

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
