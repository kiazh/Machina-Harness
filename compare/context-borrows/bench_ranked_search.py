"""Zero-model benchmark: literal artifact paging vs structural ranked search.

Creates a disposable local PostgreSQL database, writes 60 retained artifacts
with one needle in the oldest artifact, and measures the real model-facing
``artifact_search`` tool:

* literal: newest-first substring scan; the oldest artifact is outside the
  first 50-artifact window, so the model must page with a cursor.
* ranked: tsvector + trigram + recency RRF over structural chunks; lazy
  backfill indexes the existing artifacts on the first search.

Run from the repository root::

    .venv/bin/python compare/context-borrows/bench_ranked_search.py

The script never contacts a model provider. It writes JSON evidence under
``compare/context-borrows/results/``.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import statistics
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).resolve().parent / "results"
SEARCH_CALLS = 6


def _admin_dsn() -> str:
    dsn = os.environ.get("MACHINA_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not dsn:
        env = ROOT / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                if line.startswith("DATABASE_URL="):
                    dsn = line.split("=", 1)[1].strip().strip('"')
                    break
    if not dsn:
        raise SystemExit("no DATABASE_URL / MACHINA_TEST_DATABASE_URL available")
    return dsn


def _with_database(dsn: str, database: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path=f"/{database}"))


async def _trial(limit: int) -> dict:
    from machina.core import artifacts, session
    from machina.core.assembler import get_token_count
    from machina.db.connection import Database
    from machina.tools import agents as agents_module
    from machina.tools.artifacts import artifact_search

    admin_dsn = _admin_dsn()
    database_name = f"machina_desktop_test_{secrets.token_hex(16)}"
    admin = await asyncpg.connect(admin_dsn)
    await admin.execute(f'CREATE DATABASE "{database_name}"')
    database = Database(_with_database(admin_dsn, database_name))
    try:
        await admin.execute(
            "CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public; "
            "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public"
        )
        database._pool = await asyncpg.create_pool(
            _with_database(admin_dsn, database_name),
            min_size=1,
            max_size=4,
            server_settings={"search_path": "public"},
        )
        await database.initialize_schema()
        artifacts.db = database
        session.db = database
        agents_module.db = database
        owner = await session.session_manager.create()
        needle = (
            "# Historical Calibration\n\n"
            "The archived north sensor calibration decision was ORCHID-5521: "
            "use gain 4.25 for the winter baseline.\n"
        )
        for index in range(60):
            content = (
                needle
                if index == 0
                else f"# Routine note {index}\n\nUnrelated filler evidence about weather, "
                f"build status, and tool readiness for record {index}.\n"
            )
            await database.execute(
                "INSERT INTO tool_artifacts "
                "(session_id, agent_id, kind, content, content_bytes, complete, created_at) "
                "VALUES ($1, $2, 'tool:bench', $3, $4, TRUE, "
                "now() - make_interval(mins => $5))",
                owner.id,
                owner.agent_id,
                content,
                len(content.encode()),
                120 - index,
            )

        from machina.tools.agents import current_agent_id, current_session_id

        agent_token = current_agent_id.set(owner.agent_id)
        session_token = current_session_id.set(owner.id)
        try:
            literal_query = "ORCHID-5521"
            ranked_query = "archived north sensor calibration ORCHID-5521"

            literal = await _run_literal(artifact_search, literal_query, get_token_count)
            ranked_cold = await _run_ranked(
                artifact_search, ranked_query, get_token_count, backfill=True
            )
            ranked_warm = await _run_ranked(
                artifact_search, ranked_query, get_token_count, backfill=False
            )

            async def store_ranked():
                return await _run_ranked(
                    artifact_search, ranked_query, get_token_count, backfill=False
                )

            warm_samples = []
            for _ in range(3):
                started = time.perf_counter()
                await store_ranked()
                warm_samples.append((time.perf_counter() - started) * 1000)
        finally:
            current_session_id.reset(session_token)
            current_agent_id.reset(agent_token)
        return {
            "literal": literal,
            "ranked_cold": ranked_cold,
            "ranked_warm": ranked_warm,
            "ranked_warm_latency_ms_median": round(statistics.median(warm_samples), 2),
        }
    finally:
        await database.close()
        await admin.execute(f'DROP DATABASE IF EXISTS "{database_name}"')
        await admin.close()


async def _run_literal(search, query: str, token_count) -> dict:
    cursor = ""
    calls = 0
    tokens = 0
    started = time.perf_counter()
    found = False
    while calls < SEARCH_CALLS:
        calls += 1
        result = await search(query=query, limit=5, cursor=cursor, mode="literal")
        tokens += token_count(result)
        if "ORCHID-5521" in result and "No artifact matches" not in result:
            found = True
            break
        marker = "next_cursor="
        if marker not in result:
            break
        cursor = result.split(marker, 1)[1].splitlines()[0].strip()
    return {
        "calls": calls,
        "tokens": tokens,
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "success": found,
    }


async def _run_ranked(search, query: str, token_count, *, backfill: bool) -> dict:
    started = time.perf_counter()
    result = await search(query=query, limit=5, mode="auto")
    elapsed = (time.perf_counter() - started) * 1000
    return {
        "calls": 1,
        "tokens": token_count(result),
        "latency_ms": round(elapsed, 2),
        "success": "ORCHID-5521" in result,
        "mode": "ranked" if "mode=ranked" in result else "literal",
        "backfilled": "backfilled=" in result,
        "warm": not backfill,
    }


def main() -> int:
    result = asyncio.run(_trial(limit=5))
    payload = {
        "benchmark": "ranked-artifact-search",
        "model_calls": 0,
        "artifacts": 60,
        "needle_position": "oldest artifact",
        "results": result,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / "ranked_search.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
