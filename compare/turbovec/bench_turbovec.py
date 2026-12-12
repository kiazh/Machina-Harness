#!/usr/bin/env python3
"""Deterministic benchmark: turbovec vs exact float vs PostgreSQL pgvector.

No provider or model is used. Synthetic vectors are clustered unit vectors
with exact float ground truth; the real-text arm uses a deterministic hashing
embedder over repository docs.

Usage:
    PYTHONPATH=. .venv/bin/python compare/turbovec/bench_turbovec.py \
        --out compare/turbovec/results/benchmark.json \
        --report compare/turbovec/results/benchmark.md

    # optional pgvector arm (dedicated database with the vector extension)
    MACHINA_TURBOVEC_BENCH_DSN=postgresql://.../machina_turbovec_bench \
      PYTHONPATH=. .venv/bin/python compare/turbovec/bench_turbovec.py

Memory note: 1M x 1536 float32 is 6.1 GB and is skipped on this 8 GB host;
1M x 768 uses a disk-backed memmap and is included.
"""

from __future__ import annotations

import argparse
import asyncio
import gc
import hashlib
import json
import os
import re
import resource
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RESULT_DIR = Path(__file__).resolve().parent / "results"


# ── utilities ───────────────────────────────────────────────────────────────


def percentile(values: list[float], q: float) -> float:
    return float(np.percentile(np.asarray(values, dtype=np.float64), q)) if values else 0.0


def rss_bytes() -> int:
    value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return value if sys.platform == "darwin" else value * 1024


def normalize_rows(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32, copy=False)


def make_dataset(
    n: int,
    dim: int,
    queries: int,
    *,
    seed: int,
    directory: Path,
) -> tuple[np.memmap, np.ndarray, np.ndarray, int]:
    """Write clustered unit vectors to a memmap; return queries + GT top-64."""
    rng = np.random.default_rng(seed)
    clusters = max(32, min(4096, n // 500))
    centers = normalize_rows(rng.normal(size=(clusters, dim)).astype(np.float32))
    path = directory / f"vectors_{n}_{dim}.f32"
    vectors = np.memmap(path, dtype=np.float32, mode="w+", shape=(n, dim))
    batch = 20_000
    for start in range(0, n, batch):
        count = min(batch, n - start)
        cluster_ids = rng.integers(0, clusters, size=count)
        noise = rng.normal(size=(count, dim)).astype(np.float32) * 0.45
        vectors[start : start + count] = normalize_rows(centers[cluster_ids] + noise)
    vectors.flush()

    query_matrix = np.empty((queries, dim), dtype=np.float32)
    for index in range(queries):
        center = centers[rng.integers(0, clusters)]
        query_matrix[index] = normalize_rows(
            (center + rng.normal(size=dim).astype(np.float32) * 0.45)[None, :]
        )[0]

    best_scores = np.full((queries, 64), -np.inf, dtype=np.float32)
    best_ids = np.full((queries, 64), -1, dtype=np.int64)
    block = 100_000
    for start in range(0, n, block):
        chunk = np.asarray(vectors[start : min(start + block, n)])
        similarities = (chunk @ query_matrix.T).T  # (queries, rows)
        take = min(64, similarities.shape[1])
        local = np.argpartition(similarities, -take, axis=1)[:, -take:]
        local_scores = np.take_along_axis(similarities, local, axis=1)
        merged_scores = np.concatenate([best_scores, local_scores], axis=1)
        merged_ids = np.concatenate([best_ids, local + start], axis=1)
        order = np.argsort(-merged_scores, axis=1)[:, :64]
        best_scores = np.take_along_axis(merged_scores, order, axis=1)
        best_ids = np.take_along_axis(merged_ids, order, axis=1)
    return vectors, query_matrix, best_ids, clusters


def recall_at(returned: list[int], truth: np.ndarray, k: int) -> float:
    wanted = set(int(value) for value in truth[:k])
    got = set(int(value) for value in returned[:k])
    return len(got & wanted) / k if k else 0.0


def search_one(index: Any, query: np.ndarray, k: int, allowlist: np.ndarray | None = None):
    if allowlist is None:
        scores, ids = index.search(query, k)
    else:
        scores, ids = index.search(query, k, allowlist=allowlist)
    return scores[0].tolist(), ids[0].tolist()


def latency_block(index: Any, queries: np.ndarray, k: int, allowlist: np.ndarray | None = None):
    timings = []
    all_ids: list[list[int]] = []
    for query in queries:
        q = query.reshape(1, -1)
        start = time.perf_counter_ns()
        _scores, ids = search_one(index, q, k, allowlist)
        timings.append((time.perf_counter_ns() - start) / 1e6)
        all_ids.append(ids)
    return {
        "p50_ms": round(percentile(timings, 50), 4),
        "p95_ms": round(percentile(timings, 95), 4),
        "mean_ms": round(float(np.mean(timings)), 4),
        "queries": len(timings),
        "all_ids": all_ids,
    }


# ── worker: clean-process load/RSS measurement ──────────────────────────────


def worker_load(index_path: str, dim: int) -> None:
    import importlib

    module = importlib.import_module("turbovec")
    before = rss_bytes()
    start = time.perf_counter()
    index = module.IdMapIndex.load(index_path)
    load_ms = (time.perf_counter() - start) * 1000
    after = rss_bytes()
    query = normalize_rows(np.ones((1, dim), dtype=np.float32))
    start = time.perf_counter()
    index.search(query, 10)
    first_search_ms = (time.perf_counter() - start) * 1000
    print(
        json.dumps(
            {
                "rss_before_bytes": before,
                "rss_after_bytes": after,
                "rss_delta_bytes": after - before,
                "load_ms": round(load_ms, 3),
                "first_search_ms": round(first_search_ms, 3),
                "vectors": len(index),
            }
        )
    )


# ── synthetic arm ───────────────────────────────────────────────────────────


def run_synthetic(args: argparse.Namespace, report: dict[str, Any]) -> None:
    from turbovec import IdMapIndex

    results: list[dict[str, Any]] = []
    report["synthetic"] = results
    for n in args.sizes:
        for dim in args.dims:
            if n * dim * 4 > args.max_dataset_bytes:
                results.append(
                    {
                        "vectors": n,
                        "dimension": dim,
                        "skipped": f"dataset needs {n * dim * 4 / 1e9:.1f} GB float32",
                    }
                )
                continue
            print(f"[synthetic] n={n} d={dim}: generating", file=sys.stderr)
            with tempfile.TemporaryDirectory(prefix="machina-tv-bench-") as temp:
                directory = Path(temp)
                vectors, queries, truth, clusters = make_dataset(
                    n, dim, args.queries, seed=args.seed + n + dim, directory=directory
                )
                # Exact batched reference throughput (single-query float scans
                # over 1M vectors are I/O-dominated; the batch number is the
                # fair exact-search cost).
                exact_start = time.perf_counter()
                for start in range(0, n, 100_000):
                    _ = np.asarray(vectors[start : start + 100_000]) @ queries.T
                exact_ms_per_query = (
                    (time.perf_counter() - exact_start) * 1000 / args.queries
                )

                record: dict[str, Any] = {
                    "vectors": n,
                    "dimension": dim,
                    "clusters": clusters,
                    "queries": args.queries,
                    "exact_batch_ms_per_query": round(exact_ms_per_query, 4),
                    "arms": {},
                }
                for bit_width in (() if args.pg_only else (4, 2)):
                    print(f"[synthetic] n={n} d={dim} bits={bit_width}: building", file=sys.stderr)
                    index = IdMapIndex(dim=dim, bit_width=bit_width)
                    index_path = directory / f"index_{bit_width}.tvim"
                    start = time.perf_counter()
                    batch = 20_000
                    for offset in range(0, n, batch):
                        block = np.asarray(vectors[offset : offset + batch])
                        ids = np.arange(offset, offset + block.shape[0], dtype=np.uint64)
                        index.add_with_ids(block, ids)
                    index.prepare()
                    index.sync(str(index_path))
                    build_ms = (time.perf_counter() - start) * 1000
                    file_size = index_path.stat().st_size

                    latency_10 = latency_block(index, queries, 10)
                    latency_64 = latency_block(index, queries, 64)
                    recalls = {1: [], 10: [], 64: []}
                    for query_index in range(args.queries):
                        ids = latency_64["all_ids"][query_index]
                        for k in recalls:
                            recalls[k].append(recall_at(ids, truth[query_index], k))
                    allow_count = max(1, n // 10)
                    rng = np.random.default_rng(args.seed + 7)
                    allowlist = np.sort(
                        rng.choice(n, size=allow_count, replace=False).astype(np.uint64)
                    )
                    filtered = latency_block(index, queries[: min(50, args.queries)], 10, allowlist)

                    worker = subprocess.run(
                        [
                            sys.executable,
                            str(Path(__file__).resolve()),
                            "--worker-load",
                            "--index-path",
                            str(index_path),
                            "--dim",
                            str(dim),
                        ],
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    memory = json.loads(worker.stdout.strip().splitlines()[-1])
                    record["arms"][f"{bit_width}bit"] = {
                        "build_ms": round(build_ms, 1),
                        "file_bytes": file_size,
                        "file_mb": round(file_size / 1e6, 2),
                        "load_ms": memory["load_ms"],
                        "load_rss_delta_mb": round(memory["rss_delta_bytes"] / 1e6, 2),
                        "first_search_ms": memory["first_search_ms"],
                        "search_k10": {
                            key: latency_10[key]
                            for key in ("p50_ms", "p95_ms", "mean_ms", "queries")
                        },
                        "search_k64": {
                            key: latency_64[key]
                            for key in ("p50_ms", "p95_ms", "mean_ms", "queries")
                        },
                        "recall_at_1": round(float(np.mean(recalls[1])), 4),
                        "recall_at_10": round(float(np.mean(recalls[10])), 4),
                        "recall_at_64": round(float(np.mean(recalls[64])), 4),
                        "allowlist_10pct": {
                            "allowed": allow_count,
                            **{
                                key: filtered[key]
                                for key in ("p50_ms", "p95_ms", "mean_ms", "queries")
                            },
                        },
                        "id_map_bytes_estimate": n * 8,
                    }
                    del index
                    gc.collect()
                if args.pg_dsn and n <= args.pg_max_vectors and dim in args.pg_dims:
                    if _pg_skip(args, n, dim):
                        record["arms"]["pgvector_hnsw"] = {
                            "skipped": f"{n}x{dim} excluded by --pg-skip on this host"
                        }
                    else:
                        print(f"[synthetic] n={n} d={dim}: pgvector", file=sys.stderr)
                        record["arms"]["pgvector_hnsw"] = _run_pg_arm(
                            args, vectors, queries, truth, dim, args.queries
                        )
                results.append(record)
                _checkpoint(report, args)
                del vectors


# ── pgvector arm ────────────────────────────────────────────────────────────


def _pg_skip(args: argparse.Namespace, n: int, dim: int) -> bool:
    return f"{n}:{dim}" in set(args.pg_skip or [])


def _run_pg_arm(
    args: argparse.Namespace,
    vectors: Any,
    queries: np.ndarray,
    truth: np.ndarray,
    dim: int,
    query_count: int,
) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        result = asyncio.run(
            pgvector_arm(
                args.pg_dsn,
                vectors,
                queries,
                truth,
                dim,
                query_count,
                args.pg_m,
                args.pg_ef_construction,
                args.pg_ef_search,
                statement_timeout_ms=args.pg_timeout * 1000,
                maintenance_mem=args.pg_maintenance_mem,
            )
        )
        result["elapsed_s"] = round(time.perf_counter() - start, 1)
        return result
    except Exception as error:  # timeout/abort must not kill the whole run
        return {
            "error": f"{type(error).__name__}: {str(error)[:300]}",
            "elapsed_s": round(time.perf_counter() - start, 1),
        }


def _vector_codec():
    def encoder(value):
        if value is None:
            return None
        array = np.asarray(value, dtype=np.float32)
        return struct.pack(">HH", len(array), 0) + array.astype(">f4").tobytes()

    def decoder(data):
        return np.frombuffer(data[4:], dtype=">f4").astype(np.float32)

    return encoder, decoder


async def pgvector_arm(
    dsn: str,
    vectors: np.memmap,
    queries: np.ndarray,
    truth: np.ndarray,
    dim: int,
    query_count: int,
    m: int,
    ef_construction: int,
    ef_search: int,
    *,
    statement_timeout_ms: int = 600_000,
    maintenance_mem: str = "256MB",
) -> dict[str, Any]:
    import asyncpg

    n = int(vectors.shape[0])
    schema = f"turbovec_bench_{os.getpid()}"
    connection = await asyncpg.connect(dsn)
    encoder, decoder = _vector_codec()
    try:
        await connection.execute(f"SET statement_timeout = {int(statement_timeout_ms)}")
        await connection.execute(f"SET maintenance_work_mem = '{maintenance_mem}'")
        await connection.execute(f'CREATE SCHEMA "{schema}"')
        await connection.execute(
            f'CREATE TABLE "{schema}".vectors (id bigint PRIMARY KEY, embedding vector({dim}))'
        )
        await connection.set_type_codec(
            "vector", schema="public", encoder=encoder, decoder=decoder, format="binary"
        )
        insert_start = time.perf_counter()
        batch = 10_000
        for start in range(0, n, batch):
            block = np.asarray(vectors[start : start + batch])
            records = [(start + i, block[i]) for i in range(block.shape[0])]
            await connection.copy_records_to_table(
                "vectors", records=records, columns=["id", "embedding"], schema_name=schema
            )
        insert_ms = (time.perf_counter() - insert_start) * 1000
        index_start = time.perf_counter()
        await connection.execute(
            f'CREATE INDEX vectors_hnsw ON "{schema}".vectors '
            f"USING hnsw (embedding vector_cosine_ops) "
            f"WITH (m = {m}, ef_construction = {ef_construction})"
        )
        index_build_ms = (time.perf_counter() - index_start) * 1000
        await connection.execute(f'ANALYZE "{schema}".vectors')
        await connection.execute(f"SET hnsw.ef_search = {ef_search}")

        table_bytes = await connection.fetchval(
            f"SELECT pg_total_relation_size('\"{schema}\".vectors')"
        )
        index_bytes = await connection.fetchval(
            f"SELECT pg_relation_size('\"{schema}\".vectors_hnsw')"
        )
        latencies: dict[int, list[float]] = {10: [], 64: []}
        recalls = {1: [], 10: [], 64: []}
        for k in (10, 64):
            timings = latencies[k]
            for query_index, query in enumerate(queries[:query_count]):
                start = time.perf_counter_ns()
                rows = await connection.fetch(
                    f'SELECT id FROM "{schema}".vectors '
                    f"ORDER BY embedding <=> $1::vector LIMIT {k}",
                    query,
                )
                timings.append((time.perf_counter_ns() - start) / 1e6)
                if k == 64:
                    ids = [int(row["id"]) for row in rows]
                    for recall_k in recalls:
                        recalls[recall_k].append(recall_at(ids, truth[query_index], recall_k))
        p50 = percentile(latencies[64], 50)
        p95 = percentile(latencies[64], 95)
        return {
            "vectors": n,
            "dimension": dim,
            "insert_ms": round(insert_ms, 1),
            "index_build_ms": round(index_build_ms, 1),
            "table_bytes": int(table_bytes),
            "index_bytes": int(index_bytes),
            "index_mb": round(int(index_bytes) / 1e6, 2),
            "m": m,
            "ef_construction": ef_construction,
            "ef_search": ef_search,
            "search_k10": {
                "p50_ms": round(percentile(latencies[10], 50), 4),
                "p95_ms": round(percentile(latencies[10], 95), 4),
                "mean_ms": round(float(np.mean(latencies[10])), 4),
                "queries": len(latencies[10]),
            },
            "search_k64": {
                "p50_ms": round(p50, 4),
                "p95_ms": round(p95, 4),
                "mean_ms": round(float(np.mean(latencies[64])), 4),
                "queries": len(latencies[64]),
            },
            "recall_at_1": round(float(np.mean(recalls[1])), 4),
            "recall_at_10": round(float(np.mean(recalls[10])), 4),
            "recall_at_64": round(float(np.mean(recalls[64])), 4),
        }
    finally:
        try:
            await connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            await connection.close()


# ── real-text arm ───────────────────────────────────────────────────────────


TOKEN = re.compile(r"[A-Za-z0-9_]+")


def hash_embed(text: str, dim: int) -> np.ndarray:
    vector = np.zeros(dim, dtype=np.float32)
    tokens = [token.lower() for token in TOKEN.findall(text)]
    features = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]
    for feature in features:
        digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm else vector


def build_text_corpus(chunk_chars: int = 700) -> tuple[list[str], list[str]]:
    documents: list[tuple[str, str]] = []
    for path in sorted((ROOT / "docs").glob("*.md")):
        try:
            documents.append((str(path.relative_to(ROOT)), path.read_text(encoding="utf-8")))
        except Exception:
            continue
    for name in ("README.md", "DESIGN.md", "PRODUCT.md", "OPERATIONS.md"):
        path = ROOT / name
        if path.exists():
            documents.append((name, path.read_text(encoding="utf-8")))
    chunks: list[str] = []
    sources: list[str] = []
    for source, text in documents:
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
        current = ""
        for paragraph in paragraphs:
            if len(current) + len(paragraph) + 2 > chunk_chars and current:
                chunks.append(current)
                sources.append(source)
                current = paragraph
            else:
                current = f"{current}\n\n{paragraph}".strip() if current else paragraph
        if current:
            chunks.append(current)
            sources.append(source)
    return chunks, sources


def run_text(args: argparse.Namespace, report: dict[str, Any]) -> None:
    from turbovec import IdMapIndex

    chunks, sources = build_text_corpus()
    dim = args.text_dim
    vectors = normalize_rows(np.stack([hash_embed(chunk, dim) for chunk in chunks]))
    rng = np.random.default_rng(args.seed + 99)
    query_indices = rng.choice(len(chunks), size=min(args.text_queries, len(chunks)), replace=False)
    queries = []
    query_sources = []
    for chunk_index in query_indices:
        words = [
            word
            for word in TOKEN.findall(chunks[chunk_index])
            if len(word) > 3 and not word.isdigit()
        ]
        if len(words) < 6:
            words = TOKEN.findall(chunks[chunk_index])
        rng.shuffle(words)
        queries.append(" ".join(words[:8]))
        query_sources.append(chunk_index)
    query_matrix = normalize_rows(np.stack([hash_embed(query, dim) for query in queries]))

    similarities = vectors @ query_matrix.T
    top = np.argsort(-similarities, axis=0)[:64].T
    truth = top

    record: dict[str, Any] = {
        "corpus_documents": len(set(sources)),
        "chunks": len(chunks),
        "chunk_chars": 700,
        "embedding": f"deterministic signed feature hashing, d={dim}",
        "queries": len(queries),
        "query_construction": "8 shuffled content words sampled from the reference chunk",
        "arms": {},
    }
    exact_timings = []
    for query_index, query in enumerate(query_matrix):
        start = time.perf_counter_ns()
        _order = np.argsort(-(vectors @ query))[:64]
        exact_timings.append((time.perf_counter_ns() - start) / 1e6)
    record["exact"] = {
        "search_k64": {
            "p50_ms": round(percentile(exact_timings, 50), 4),
            "p95_ms": round(percentile(exact_timings, 95), 4),
            "mean_ms": round(float(np.mean(exact_timings)), 4),
        }
    }

    with tempfile.TemporaryDirectory(prefix="machina-tv-text-") as temp:
        directory = Path(temp)
        for bit_width in (4, 2):
            index = IdMapIndex(dim=dim, bit_width=bit_width)
            start = time.perf_counter()
            index.add_with_ids(vectors, np.arange(len(chunks), dtype=np.uint64))
            index.prepare()
            path = directory / f"text_{bit_width}.tvim"
            index.sync(str(path))
            build_ms = (time.perf_counter() - start) * 1000
            timings = []
            recalls = {1: [], 5: [], 10: []}
            for query_index, query in enumerate(query_matrix):
                start = time.perf_counter_ns()
                _scores, ids = index.search(query.reshape(1, -1), 10)
                timings.append((time.perf_counter_ns() - start) / 1e6)
                ids = ids[0].tolist()
                for k in recalls:
                    recalls[k].append(recall_at(ids, truth[query_index], k))
            record["arms"][f"{bit_width}bit"] = {
                "build_ms": round(build_ms, 2),
                "file_bytes": path.stat().st_size,
                "search_k10": {
                    "p50_ms": round(percentile(timings, 50), 4),
                    "p95_ms": round(percentile(timings, 95), 4),
                    "mean_ms": round(float(np.mean(timings)), 4),
                },
                "recall_at_1": round(float(np.mean(recalls[1])), 4),
                "recall_at_5": round(float(np.mean(recalls[5])), 4),
                "recall_at_10": round(float(np.mean(recalls[10])), 4),
            }
        if args.pg_dsn:
            print("[text] pgvector", file=sys.stderr)
            record["arms"]["pgvector_hnsw"] = _run_pg_arm(
                args, vectors, query_matrix, truth, dim, len(query_matrix)
            )
    report["real_text"] = record
    _checkpoint(report, args)


# ── reporting ───────────────────────────────────────────────────────────────


def render_report(report: dict[str, Any], out_path: Path) -> None:
    lines = [
        "# turbovec benchmark (raw run)",
        "",
        f"Generated: {report['generated_at']}",
        f"Host: {report['host']}",
        f"Python: {report['python']}  turbovec: {report['turbovec_version']}",
        "",
        "No provider or model was called. Ground truth is exact float cosine.",
        "",
        "## Synthetic vectors",
        "",
    ]
    for record in report.get("synthetic", []):
        if "skipped" in record:
            lines.append(f"- **{record['vectors']} x d={record['dimension']}**: skipped ({record['skipped']})")
            continue
        lines += [
            f"### {record['vectors']:,} x d={record['dimension']} ({record['clusters']} clusters)",
            "",
            "| arm | build ms | file MB | load ms | RSS delta MB | p50 k10 | p95 k10 | p50 k64 | p95 k64 | R@1 | R@10 | R@64 | allowlist p50/p95 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for name, arm in record["arms"].items():
            if name == "pgvector_hnsw":
                continue
            allow = arm["allowlist_10pct"]
            lines.append(
                f"| {name} | {arm['build_ms']:.0f} | {arm['file_mb']:.1f} | "
                f"{arm['load_ms']:.1f} | {arm['load_rss_delta_mb']:.1f} | "
                f"{arm['search_k10']['p50_ms']:.3f} | {arm['search_k10']['p95_ms']:.3f} | "
                f"{arm['search_k64']['p50_ms']:.3f} | {arm['search_k64']['p95_ms']:.3f} | "
                f"{arm['recall_at_1']:.3f} | {arm['recall_at_10']:.3f} | {arm['recall_at_64']:.3f} | "
                f"{allow['p50_ms']:.3f}/{allow['p95_ms']:.3f} |"
            )
        if "pgvector_hnsw" in record["arms"]:
            pg = record["arms"]["pgvector_hnsw"]
            if pg.get("skipped"):
                lines.append(f"| pgvector HNSW | skipped: {pg['skipped']} | | | | | | | | | | | |")
            elif pg.get("error"):
                lines.append(
                    f"| pgvector HNSW | error after {pg.get('elapsed_s', 0)} s: "
                    f"{pg['error'][:120]} | | | | | | | | | | | |"
                )
            else:
                lines.append(
                    f"| pgvector HNSW | insert {pg['insert_ms']:.0f}, index {pg['index_build_ms']:.0f} | "
                    f"index {pg['index_mb']:.1f} | - | - | - | - | {pg['search_k64']['p50_ms']:.3f} | "
                    f"{pg['search_k64']['p95_ms']:.3f} | {pg['recall_at_1']:.3f} | "
                    f"{pg['recall_at_10']:.3f} | {pg['recall_at_64']:.3f} | - |"
                )
        lines += ["", f"Exact batched float reference: {record['exact_batch_ms_per_query']:.3f} ms/query", ""]
    text = report.get("real_text")
    if text:
        lines += [
            "## Real-text retrieval",
            "",
            f"{text['chunks']} chunks from {text['corpus_documents']} documents; "
            f"{text['embedding']}; {text['queries']} queries.",
            "",
            "| arm | build ms | file bytes | p50 ms | p95 ms | R@1 | R@5 | R@10 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        lines.append(
            f"| exact float | - | - | {text['exact']['search_k64']['p50_ms']:.3f} | "
            f"{text['exact']['search_k64']['p95_ms']:.3f} | 1.000 | 1.000 | 1.000 |"
        )
        for name, arm in text["arms"].items():
            if name == "pgvector_hnsw":
                continue
            lines.append(
                f"| {name} | {arm['build_ms']:.2f} | {arm['file_bytes']} | "
                f"{arm['search_k10']['p50_ms']:.3f} | {arm['search_k10']['p95_ms']:.3f} | "
                f"{arm['recall_at_1']:.3f} | {arm['recall_at_5']:.3f} | {arm['recall_at_10']:.3f} |"
            )
        if "pgvector_hnsw" in text["arms"]:
            pg = text["arms"]["pgvector_hnsw"]
            if pg.get("skipped"):
                lines.append(f"| pgvector HNSW | skipped: {pg['skipped']} | | | | | | |")
            elif pg.get("error"):
                lines.append(
                    f"| pgvector HNSW | error after {pg.get('elapsed_s', 0)} s: "
                    f"{pg['error'][:120]} | | | | | | |"
                )
            else:
                lines.append(
                    f"| pgvector HNSW | {pg['index_build_ms']:.0f} | {pg['index_bytes']} | "
                    f"{pg['search_k64']['p50_ms']:.3f} | {pg['search_k64']['p95_ms']:.3f} | "
                    f"{pg['recall_at_1']:.3f} | {pg['recall_at_10']:.3f} | {pg['recall_at_64']:.3f} |"
                )
    lines += [
        "",
        "## Notes",
        "",
        "- turbovec numbers are single-query calls over the documented 2/4-bit index; "
        "2-bit uses the staged search at 32K+ vectors.",
        "- `RSS delta` is a clean-process `IdMapIndex.load()` peak delta; it approximates "
        "index RAM (file size + id map + allocator overhead).",
        "- Synthetic vectors are clustered; isotropic random vectors have no real "
        "neighbours and are a pathological recall case called out upstream.",
        "- Exact float is a batched reference (one matrix multiply per 100K-row block), "
        "not a single-query latency.",
        "- pgvector uses HNSW with the stated parameters and is skipped for 1M vectors "
        "on this host.",
        "- Artifact semantic search is not wired in this pass: retrieved context tokens "
        "are unchanged; only memory/latency are measured.",
        "",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _checkpoint(report: dict[str, Any], args: argparse.Namespace) -> None:
    """Persist after each completed record so a slow/failed arm loses nothing."""
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    render_report(report, Path(args.report))


def main(argv: list[str] | None = None) -> int:
    import turbovec

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker-load", action="store_true")
    parser.add_argument("--dim", type=int, default=768)
    parser.add_argument("--sizes", type=int, nargs="+", default=[10_000, 100_000, 1_000_000])
    parser.add_argument("--dims", type=int, nargs="+", default=[768, 1536])
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--seed", type=int, default=20261212)
    parser.add_argument("--max-dataset-bytes", type=int, default=3_500_000_000)
    parser.add_argument("--text-queries", type=int, default=100)
    parser.add_argument("--text-dim", type=int, default=768)
    parser.add_argument("--skip-synthetic", action="store_true")
    parser.add_argument("--skip-text", action="store_true")
    parser.add_argument(
        "--pg-only",
        action="store_true",
        help="regenerate datasets and run only the pgvector arm (no turbovec build)",
    )
    parser.add_argument("--pg-dsn", default=os.environ.get("MACHINA_TURBOVEC_BENCH_DSN", ""))
    parser.add_argument("--pg-max-vectors", type=int, default=100_000)
    parser.add_argument("--pg-dims", type=int, nargs="+", default=[768, 1536])
    parser.add_argument(
        "--pg-skip",
        nargs="*",
        default=[],
        help="skip pgvector for n:dim entries, e.g. 100000:1536",
    )
    parser.add_argument("--pg-timeout", type=int, default=600, help="per-statement seconds")
    parser.add_argument("--pg-maintenance-mem", default="256MB")
    parser.add_argument("--pg-m", type=int, default=16)
    parser.add_argument("--pg-ef-construction", type=int, default=64)
    parser.add_argument("--pg-ef-search", type=int, default=200)
    parser.add_argument(
        "--out", default=str(RESULT_DIR / "benchmark.json")
    )
    parser.add_argument(
        "--report", default=str(RESULT_DIR / "benchmark.md")
    )
    parser.add_argument("--index-path", default="")
    args = parser.parse_args(argv)

    if args.worker_load:
        if not args.index_path:
            parser.error("--worker-load requires --index-path")
        worker_load(args.index_path, args.dim)
        return 0

    report: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": f"{os.uname().machine} {os.uname().sysname} {os.uname().release}",
        "python": sys.version.split()[0],
        "turbovec_version": getattr(turbovec, "__version__", "unknown"),
        "settings": {
            "sizes": args.sizes,
            "dims": args.dims,
            "queries": args.queries,
            "seed": args.seed,
            "text_queries": args.text_queries,
            "text_dim": args.text_dim,
            "pg_dsn_configured": bool(args.pg_dsn),
            "pg_max_vectors": args.pg_max_vectors,
            "pg_skip": args.pg_skip,
            "pg_timeout_s": args.pg_timeout,
            "pg_hnsw": {
                "m": args.pg_m,
                "ef_construction": args.pg_ef_construction,
                "ef_search": args.pg_ef_search,
            },
        },
    }
    if not args.skip_synthetic:
        run_synthetic(args, report)
    if not args.skip_text:
        run_text(args, report)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _checkpoint(report, args)
    print(f"wrote {out_path} and {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
