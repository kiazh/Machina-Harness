#!/usr/bin/env python3
"""Measure pgvector HNSW recall/latency across ``hnsw.ef_search``.

This is the reproducible probe behind ``results/pg_ef_curve_100k.json``.
It uses the same deterministic clustered generator as ``bench_turbovec.py``.
Requires a dedicated PostgreSQL database with the ``vector`` extension; the
probe creates and drops its own schema.

    MACHINA_TURBOVEC_BENCH_DSN=postgresql://.../machina_turbovec_bench \
      PYTHONPATH=compare/turbovec .venv/bin/python \
      compare/turbovec/bench_pg_ef_curve.py --vectors 100000 --dimension 768
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import tempfile
import time
from pathlib import Path

import numpy as np
from bench_turbovec import make_dataset, percentile, recall_at


def _codec():
    def encoder(value):
        array = np.asarray(value, dtype=np.float32)
        return struct.pack(">HH", len(array), 0) + array.astype(">f4").tobytes()

    def decoder(data):
        return np.frombuffer(data[4:], dtype=">f4").astype(np.float32)

    return encoder, decoder


async def run(args: argparse.Namespace) -> dict:
    import asyncpg

    dsn = args.dsn or os.environ.get("MACHINA_TURBOVEC_BENCH_DSN", "")
    if not dsn:
        raise SystemExit("set --dsn or MACHINA_TURBOVEC_BENCH_DSN")
    with tempfile.TemporaryDirectory(prefix="machina-pg-curve-") as temp:
        vectors, queries, truth, clusters = make_dataset(
            args.vectors,
            args.dimension,
            args.queries,
            seed=args.seed + args.vectors + args.dimension,
            directory=Path(temp),
        )
        connection = await asyncpg.connect(dsn)
        encoder, decoder = _codec()
        await connection.set_type_codec(
            "vector", schema="public", encoder=encoder, decoder=decoder, format="binary"
        )
        await connection.execute(f"SET statement_timeout = {args.timeout * 1000}")
        await connection.execute(f"SET maintenance_work_mem = '{args.maintenance_mem}'")
        await connection.execute("DROP SCHEMA IF EXISTS pgcurve CASCADE; CREATE SCHEMA pgcurve")
        await connection.execute(
            f"CREATE TABLE pgcurve.v (id bigint PRIMARY KEY, embedding vector({args.dimension}))"
        )
        try:
            start = time.perf_counter()
            for offset in range(0, args.vectors, 10_000):
                block = np.asarray(vectors[offset : offset + 10_000])
                await connection.copy_records_to_table(
                    "v",
                    records=[(offset + i, block[i]) for i in range(block.shape[0])],
                    columns=["id", "embedding"],
                    schema_name="pgcurve",
                )
            insert_s = time.perf_counter() - start
            start = time.perf_counter()
            await connection.execute(
                "CREATE INDEX vh ON pgcurve.v USING hnsw (embedding vector_cosine_ops) "
                f"WITH (m = {args.m}, ef_construction = {args.ef_construction})"
            )
            build_s = time.perf_counter() - start
            await connection.execute("ANALYZE pgcurve.v")
            index_bytes = await connection.fetchval("SELECT pg_relation_size('pgcurve.vh')")
            arms: dict[str, dict] = {}
            for ef in args.ef:
                await connection.execute(f"SET hnsw.ef_search = {ef}")
                await connection.execute("DISCARD PLANS")
                timings: list[float] = []
                recalls = {1: [], 10: [], 64: []}
                for index, query in enumerate(queries):
                    start = time.perf_counter_ns()
                    rows = await connection.fetch(
                        "SELECT id FROM pgcurve.v ORDER BY embedding <=> $1::vector LIMIT 64",
                        query,
                    )
                    timings.append((time.perf_counter_ns() - start) / 1e6)
                    ids = [int(row["id"]) for row in rows]
                    for k in recalls:
                        recalls[k].append(recall_at(ids, truth[index], k))
                arms[str(ef)] = {
                    "p50_ms": round(percentile(timings, 50), 3),
                    "p95_ms": round(percentile(timings, 95), 3),
                    "recall_at_1": round(float(np.mean(recalls[1])), 4),
                    "recall_at_10": round(float(np.mean(recalls[10])), 4),
                    "recall_at_64": round(float(np.mean(recalls[64])), 4),
                }
                print(f"ef={ef} {arms[str(ef)]}", flush=True)
            return {
                "vectors": args.vectors,
                "dimension": args.dimension,
                "clusters": clusters,
                "queries": args.queries,
                "insert_s": round(insert_s, 1),
                "index_build_s": round(build_s, 1),
                "index_bytes": int(index_bytes),
                "arms": arms,
            }
        finally:
            await connection.execute("DROP SCHEMA IF EXISTS pgcurve CASCADE")
            await connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default="")
    parser.add_argument("--vectors", type=int, default=100_000)
    parser.add_argument("--dimension", type=int, default=768)
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument("--seed", type=int, default=20261212)
    parser.add_argument("--ef", type=int, nargs="+", default=[200, 500, 1000])
    parser.add_argument("--m", type=int, default=16)
    parser.add_argument("--ef-construction", type=int, default=64)
    parser.add_argument("--maintenance-mem", default="256MB")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument(
        "--out", default="compare/turbovec/results/pg_ef_curve.json"
    )
    args = parser.parse_args()
    payload = asyncio.run(run(args))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
