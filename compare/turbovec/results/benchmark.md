# turbovec benchmark (raw run)

Generated: 2026-12-12T10:17:04Z
Host: arm64 Darwin 25.5.0
Python: 3.12.13  turbovec: 1.1.2

No provider or model was called. Ground truth is exact float cosine.

## Synthetic vectors

### 10,000 x d=768 (32 clusters)

| arm | build ms | file MB | load ms | RSS delta MB | p50 k10 | p95 k10 | p50 k64 | p95 k64 | R@1 | R@10 | R@64 | allowlist p50/p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4bit | 300 | 4.8 | 164.8 | 5.4 | 0.494 | 0.507 | 0.480 | 0.495 | 0.805 | 0.866 | 0.887 | 0.423/0.437 |
| 2bit | 106 | 2.5 | 69.4 | 3.0 | 0.181 | 0.188 | 0.259 | 0.300 | 0.390 | 0.569 | 0.616 | 0.210/0.214 |
| pgvector HNSW | insert 820, index 8100 | index 41.0 | - | - | - | - | 4.219 | 4.737 | 0.745 | 0.704 | 0.667 | - |

Exact batched float reference: 0.041 ms/query

### 10,000 x d=1536 (32 clusters)

| arm | build ms | file MB | load ms | RSS delta MB | p50 k10 | p95 k10 | p50 k64 | p95 k64 | R@1 | R@10 | R@64 | allowlist p50/p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4bit | 2450 | 9.4 | 579.7 | 10.0 | 1.618 | 8.811 | 2.052 | 11.466 | 0.820 | 0.865 | 0.889 | 3.382/15.374 |
| 2bit | 2338 | 4.8 | 228.9 | 5.3 | 0.538 | 1.770 | 0.594 | 1.512 | 0.420 | 0.535 | 0.620 | 1.345/8.341 |
| pgvector HNSW | insert 1559, index 26868 | index 81.9 | - | - | - | - | 7.783 | 11.260 | 0.635 | 0.628 | 0.601 | - |

Exact batched float reference: 0.790 ms/query

### 100,000 x d=768 (200 clusters)

| arm | build ms | file MB | load ms | RSS delta MB | p50 k10 | p95 k10 | p50 k64 | p95 k64 | R@1 | R@10 | R@64 | allowlist p50/p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4bit | 813 | 40.5 | 171.9 | 52.1 | 0.309 | 0.449 | 0.903 | 3.122 | 0.750 | 0.814 | 0.791 | 1.794/6.599 |
| 2bit | 544 | 20.9 | 53.3 | 32.1 | 0.779 | 2.131 | 0.826 | 2.742 | 0.355 | 0.480 | 0.529 | 1.396/3.195 |
| pgvector HNSW | insert 8300, index 444356 | index 409.6 | - | - | - | - | 20.803 | 35.179 | 0.165 | 0.150 | 0.140 | - |

Exact batched float reference: 0.258 ms/query

### 100,000 x d=1536 (200 clusters)

| arm | build ms | file MB | load ms | RSS delta MB | p50 k10 | p95 k10 | p50 k64 | p95 k64 | R@1 | R@10 | R@64 | allowlist p50/p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4bit | 1727 | 79.7 | 172.2 | 100.6 | 0.427 | 0.509 | 0.492 | 0.606 | 0.760 | 0.818 | 0.791 | 0.698/0.819 |
| 2bit | 650 | 40.5 | 65.0 | 61.3 | 0.520 | 0.658 | 1.241 | 1.955 | 0.360 | 0.470 | 0.527 | 1.885/2.946 |
| pgvector HNSW | skipped: 100000x1536 excluded by --pg-skip on this host | | | | | | | | | | | |

Exact batched float reference: 0.540 ms/query

### 1,000,000 x d=768 (2000 clusters)

| arm | build ms | file MB | load ms | RSS delta MB | p50 k10 | p95 k10 | p50 k64 | p95 k64 | R@1 | R@10 | R@64 | allowlist p50/p95 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 4bit | 17502 | 396.9 | 875.1 | 450.9 | 2.012 | 2.665 | 2.116 | 2.456 | 0.770 | 0.776 | 0.726 | 6.109/10.476 |
| 2bit | 16203 | 204.4 | 213.2 | 312.1 | 2.047 | 2.437 | 2.808 | 5.034 | 0.305 | 0.404 | 0.457 | 6.486/10.883 |

Exact batched float reference: 72.612 ms/query

- **1000000 x d=1536**: skipped (dataset needs 6.1 GB float32)
## Real-text retrieval

563 chunks from 37 documents; deterministic signed feature hashing, d=768; 100 queries.

| arm | build ms | file bytes | p50 ms | p95 ms | R@1 | R@5 | R@10 |
|---|---:|---:|---:|---:|---:|---:|---:|
| exact float | - | - | 0.044 | 0.111 | 1.000 | 1.000 | 1.000 |
| 4bit | 45.66 | 1071700 | 0.083 | 0.151 | 0.950 | 0.954 | 0.937 |
| 2bit | 80.74 | 562036 | 0.035 | 0.038 | 0.910 | 0.786 | 0.770 |
| pgvector HNSW | 123 | 2318336 | 1.278 | 1.369 | 0.990 | 1.000 | 0.997 |

## Notes

- turbovec numbers are single-query calls over the documented 2/4-bit index; 2-bit uses the staged search at 32K+ vectors.
- `RSS delta` is a clean-process `IdMapIndex.load()` peak delta; it approximates index RAM (file size + id map + allocator overhead).
- Synthetic vectors are clustered; isotropic random vectors have no real neighbours and are a pathological recall case called out upstream.
- Exact float is a batched reference (one matrix multiply per 100K-row block), not a single-query latency.
- pgvector uses HNSW with the stated parameters and is skipped for 1M vectors on this host.
- Artifact semantic search is not wired in this pass: retrieved context tokens are unchanged; only memory/latency are measured.
