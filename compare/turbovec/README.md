# turbovec as an optional Machina dense-vector backend

Prototype branch: `feat/turbovec`. Upstream:
[ryancodrai/turbovec](https://github.com/ryancodrai/turbovec) (MIT, Rust +
Python, 2/4-bit TurboQuant, linear scan).

PostgreSQL remains canonical for text, metadata, ACL/session scope, FTS,
retention, and transactions. turbovec replaces only the **dense candidate
generation** step when `rag_vector_backend: turbovec` is set; results are
re-read from PostgreSQL and fused with PostgreSQL FTS through the existing
weighted RRF path. Any cache failure falls back to pgvector.

Implementation map:

- `machina/rag/turbovec_index.py` — guarded import, stable uint63 id manifest
  (SQLite), single-writer file lock, load/sync/rebuild, allowlist scope,
  dimension/bit-width validation, PostgreSQL-aware backend.
- `machina/rag/search.py` — optional dense backend with audited pgvector
  fallback; RRF path unchanged.
- `machina/rag/pipeline.py` — config-driven backend construction, post-commit
  cache reconciliation (never fails the canonical insert).
- `machina/core/config.py` — `rag_vector_backend`,
  `rag_turbovec_path`, `rag_turbovec_bit_width`.
- `pyproject.toml` — optional `rag-turbovec` extra.
- `docs/RAG_VECTOR_BACKEND.md` — operator contract and rebuild command.

## Reproduce

```bash
# optional dependency
uv pip install -e ".[rag-turbovec]"

# deterministic benchmark (no provider/model calls)
PYTHONPATH=. .venv/bin/python compare/turbovec/bench_turbovec.py \
  --pg-skip 100000:1536 --pg-timeout 600

# optional pgvector ef_search curve (same generator)
MACHINA_TURBOVEC_BENCH_DSN=postgresql://.../machina_turbovec_bench \
  PYTHONPATH=compare/turbovec .venv/bin/python \
  compare/turbovec/bench_pg_ef_curve.py --vectors 100000 --dimension 768
```

Raw JSON and the generated tables live in
[`results/benchmark.json`](results/benchmark.json) and
[`results/benchmark.md`](results/benchmark.md). The pgvector arm uses a
dedicated database (`MACHINA_TURBOVEC_BENCH_DSN`) and a temporary schema.

## Method

- **Synthetic:** clustered unit vectors (32–4096 cluster centres, noise 0.45),
  exact float cosine ground truth for 200 queries, `k=64`. 10k and 100k at
  d=768/1536; 1M at d=768 (1M×1536 float32 is 6.1 GB and exceeds this 8 GB
  host).
- **turbovec:** 4-bit and 2-bit `IdMapIndex`, build via `add_with_ids` +
  `prepare` + `sync`, single-query latency (p50/p95) at k=10 and k=64, recall
  against exact top-64, clean-process load RSS delta, file size, 10% allowlist
  latency.
- **pgvector:** HNSW (`m=16`, `ef_construction=64`, `ef_search=200`; an
  initial `ef_search=40` arm was discarded because it under-retrieved k=64),
  binary COPY insert, index build time/size, single-query latency, recall.
  The 100k×1536 HNSW build exceeded 30 minutes on this host (I/O-bound) and
  is reported as skipped; 1M is beyond the practical arm.
- **Real text:** 563 chunks from 37 repository documents, deterministic signed
  feature hashing (tokens + bigrams, d=768), 100 queries built from 8 shuffled
  content words of a reference chunk. This measures ranking quality, not byte
  savings. It is a lexical embedding, not a semantic model; it exercises the
  same index mechanics.
- **Tokens:** artifact semantic search is not wired in this pass. Retrieved
  context tokens are unchanged; only memory/latency are reported.

## Results

Raw evidence: [`results/benchmark.json`](results/benchmark.json) and the
100k HNSW curve in [`results/pg_ef_curve_100k.json`](results/pg_ef_curve_100k.json).

### Synthetic vectors — turbovec vs exact float

| vectors × d | float32 MB | 4-bit file MB | 2-bit file MB | 4-bit build s | 2-bit build s | 4-bit p50 k10 ms | 2-bit p50 k10 ms | 4-bit R@10 | 2-bit R@10 | 4-bit R@64 | 2-bit R@64 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 10k × 768 | 30.7 | 4.8 | 2.5 | 0.30 | 0.11 | 0.49 | 0.18 | 0.866 | 0.569 | 0.887 | 0.616 |
| 10k × 1536 | 61.4 | 9.4 | 4.8 | 2.45 | 2.34 | 1.62 | 0.54 | 0.865 | 0.535 | 0.889 | 0.620 |
| 100k × 768 | 307 | 40.5 | 20.9 | 0.81 | 0.54 | 0.31 | 0.78 | 0.814 | 0.480 | 0.791 | 0.529 |
| 100k × 1536 | 614 | 79.7 | 40.5 | 1.73 | 0.65 | 0.43 | 0.52 | 0.818 | 0.470 | 0.791 | 0.527 |
| 1M × 768 | 3,072 | 396.9 | 204.4 | 17.5 | 16.2 | 2.01 | 2.05 | 0.776 | 0.404 | 0.726 | 0.457 |

- 1M × 1536 was skipped (6.1 GB float32 exceeds the 8 GB host).
- 1M × 768 load: 4-bit 875 ms / 451 MB RSS delta; 2-bit 213 ms / 312 MB.
- 2-bit is not consistently faster for small k: turbovec switches to staged
  search at 32K+ vectors, and that overhead can exceed the halved scan.
- 4-bit file size is 6.4–7.7× smaller than float32 across the row set.

### Synthetic vectors — pgvector HNSW

`m=16`, `ef_construction=64`, `ef_search=200`.

| vectors × d | insert s | index build s | index MB | p50 k10 ms | p50 k64 ms | R@10 | R@64 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 10k × 768 | 0.8 | 8.1 | 41.0 | 3.63 | 4.22 | 0.704 | 0.667 |
| 10k × 1536 | 1.6 | 26.9 | 81.9 | 6.10 | 7.78 | 0.629 | 0.601 |
| 100k × 768 | 8.3 | 444.4 | 409.6 | 15.93 | 20.80 | 0.151 | 0.140 |
| 100k × 1536 | — | >30 min, skipped | — | — | — | — | — |
| 1M × 768 | — | skipped on this host | — | — | — | — | — |

HNSW recall is strongly `ef_search`-dependent. On the same 100k × 768
clustered corpus:

| ef_search | p50 ms | p95 ms | R@1 | R@10 | R@64 |
|---:|---:|---:|---:|---:|---:|
| 200 | 26.5 | 52.5 | 0.195 | 0.153 | 0.137 |
| 500 | 46.0 | 89.1 | 0.355 | 0.303 | 0.288 |
| 1000 (max) | 79.3 | 106.5 | 0.555 | 0.487 | 0.457 |

At 100k, turbovec 4-bit reaches R@64 0.791 at 0.9 ms and 40.5 MB, while
pgvector needs the maximum `ef_search` to reach R@64 0.457 at 79 ms and
409.6 MB (separate rebuild, 471 s). On a 563-chunk real-text corpus, however,
pgvector HNSW at `ef_search=200` reaches R@10 0.997 (1.28 ms) versus turbovec
4-bit 0.937 (0.083 ms), so the trade-off is data- and scale-dependent.

### Real-text retrieval

| arm | file/index | build | p50 k10 ms | R@1 | R@5 | R@10 |
|---|---:|---:|---:|---:|---:|---:|
| exact float | — | — | 0.044 | 1.000 | 1.000 | 1.000 |
| turbovec 4-bit | 1.07 MB | 45.7 ms | 0.083 | 0.950 | 0.954 | 0.937 |
| turbovec 2-bit | 0.56 MB | 80.7 ms | 0.035 | 0.910 | 0.786 | 0.770 |
| pgvector HNSW (ef 200) | 2.32 MB index | 123 ms | 1.278 | 0.990 | 1.000 | 0.997 |

The text corpus is 563 chunks from 37 repository documents embedded with a
deterministic signed feature hashing model, not a semantic transformer. It
measures ranking mechanics on real text, not semantic quality.

## Verdict

**Dynamic. A local single-writer profile selects 4-bit turbovec; server and
recall-first profiles keep pgvector. Compact storage is an explicit mode.**

Where it helps:

- Single-host, memory-bound RAG with roughly 10k–1M document chunks. The
  4-bit index is 6–8× smaller than float32, builds roughly 25–550× faster
  than the local pgvector HNSW arm, loads in under a second at 1M, and
  answers a single k=10 query in about 2 ms without training.
- Deployments already keeping PostgreSQL local but unwilling to pay HNSW's
  build/RAM cost on a laptop-class machine.
- A cache-like dense layer where rebuilding from PostgreSQL is acceptable
  and occasional pgvector fallback is fine.

Where it does not help:

- Recall-critical retrieval. 4-bit is lossy (R@10 0.78–0.87 on the synthetic
  set, 0.937 on real text); 2-bit is materially worse (R@10 0.40–0.57
  synthetic, 0.77 real text). Calibration (TQ+) was not enabled and is the
  obvious next recall lever.
- Multi-process/service deployments with concurrent writers. The cache has a
  single-writer file lock and per-process snapshots; PostgreSQL stays the
  only safe multi-writer source of truth.
- 10M+ vectors under strict latency: turbovec is a linear scan, not HNSW.
- Small corpora where pgvector at high `ef_search` is fast enough and has
  better recall (the 563-chunk text arm).

Why not a global replacement: pgvector remains transactional, multi-writer,
and already integrated with the canonical schema. Turbovec requires a derived
cache, an explicit consistency/rebuild contract, and a fallback path. The
measured wins are real on this host but workload-dependent, so `auto` uses a
local profile for turbovec and a server profile for pgvector. Dense retrieval
itself remains opt-in (`embedding_backend` defaults to `off`).

Raw index numbers exclude the adapter's two PostgreSQL round trips (scope
allowlist and canonical row fetch) plus RRF/reranking; end-to-end RAG latency
is higher for both arms and was not separately benchmarked.

## Consistency and rebuild

- The cache is derived state. Delete the index directory at any time; the
  next search falls back to pgvector.
- Rebuild explicitly after a model/dimension change or to reclaim stale ids:

  ```bash
  python -m machina.rag.turbovec_index --model <embedding-model-id>
  ```

- A failed index update is audited (`rag_turbovec_index_update_failed`) and
  never rolls back the PostgreSQL row. A corrupt/missing/stale cache is
  audited (`rag_dense_backend_fallback`) and pgvector serves the query.
- Single writer per index path (OS file lock). Readers refresh from the
  manifest generation and never read a torn file; a concurrent writer makes
  the other writer fail closed.

## Remaining risks

- turbovec is a linear scan: cost grows with corpus size; it is not an HNSW
  replacement at 10M+ vectors if low latency is required.
- Quantization is lossy; 2-bit is materially worse on low-dimensional or
  isotropic data. Measure on the deployment's embedding model before opting
  in.
- turbovec does not checksum payload codes. Structural/count/id checks catch
  torn writes and truncated files, not arbitrary bit flips; periodic rebuild
  is the integrity scrub.
- The per-session allowlist is rebuilt from SQL on every query. Very large
  sessions add manifest lookup cost; the synthetic 10% allowlist arm bounds
  the effect but is not a substitute for measuring real session sizes.
