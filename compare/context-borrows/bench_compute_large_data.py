"""Model-dependent benchmark: direct file reading vs deferred compute.

Creates a ~2 MB CSV and runs one headless Machina turn per arm through the real
agent loop. The baseline is told that compute is unavailable and must inspect
the file with read_file/terminal; the compute arm discovers the deferred tool
with tool_search and runs a program that prints only the answer.

Usage (run only when a live-provider slot is scheduled)::

    PYTHONPATH=. .venv/bin/python compare/context-borrows/bench_compute_large_data.py \
        --provider opencode-go --model muse-ember-1.1-free

The script measures the durable usage ledger (total/fresh/cache tokens), wall
time, turns/tool calls, and task success against the known answer. It does not
estimate bytes.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import random
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg

ROOT = Path(__file__).resolve().parents[2]
TASK = Path(__file__).resolve().parent / "tasks" / "compute-large-data"
RESULTS = Path(__file__).resolve().parent / "results"
EXPECTED = {"rows": 60000, "north_amount": 7509682.71, "north_units": 156744}

BASELINE_PROMPT = (
    "Analyze data.csv in this directory (about 2 MB). Report exactly three numbers: "
    "total row count, the sum of amount for region north rounded to 2 decimals, and "
    "the sum of units for region north. The deferred compute tool is unavailable in "
    "this run: do not call tool_search or tool_invoke. Inspect the file directly with "
    "read_file/terminal and answer."
)
COMPUTE_PROMPT = (
    "Analyze data.csv in this directory (about 2 MB). Report exactly three numbers: "
    "total row count, the sum of amount for region north rounded to 2 decimals, and "
    "the sum of units for region north. Use tool_search with the query 'compute' to "
    "find the compute tool, then tool_invoke it with a Python program that prints one "
    "JSON object and nothing else. Do not read the CSV into context."
)


def ensure_task() -> None:
    TASK.mkdir(parents=True, exist_ok=True)
    path = TASK / "data.csv"
    if path.exists() and path.stat().st_size > 1_500_000:
        return
    random.seed(20261212)
    regions = ["north", "south", "east", "west"]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["id", "name", "region", "amount", "units"])
        for index in range(60000):
            writer.writerow(
                [
                    index,
                    f"item-{index:05d}",
                    regions[index % 4],
                    f"{random.randint(100, 99999) / 100:.2f}",
                    random.randint(1, 20),
                ]
            )


def _dsn(base: str, database: str) -> str:
    parts = urlsplit(base)
    return urlunsplit(parts._replace(path=f"/{database}"))


async def _prepare_database() -> tuple[str, str]:
    base = os.environ.get("MACHINA_BENCH_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not base:
        env = ROOT / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                if line.startswith("DATABASE_URL="):
                    base = line.split("=", 1)[1].strip().strip('"')
                    break
    if not base:
        raise SystemExit("no benchmark database URL available")
    name = f"machina_bench_context_{secrets.token_hex(8)}"
    admin = await asyncpg.connect(base)
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.close()
    dsn = _dsn(base, name)
    conn = await asyncpg.connect(dsn)
    await conn.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
    await conn.close()
    return name, dsn


def _parse_session(output: str) -> str | None:
    match = re.search(r"Session ID:\s*([0-9a-f-]{36})", output)
    return match.group(1) if match else None


async def _ledger(dsn: str, session_id: str) -> dict:
    conn = await asyncpg.connect(dsn)
    try:
        row = await conn.fetchrow(
            "SELECT COUNT(*) AS calls, "
            "COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens, "
            "COALESCE(SUM(completion_tokens), 0) AS completion_tokens, "
            "COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens, "
            "COALESCE(SUM(cache_write_tokens), 0) AS cache_write_tokens, "
            "COUNT(*) FILTER (WHERE accepted) AS accepted_calls "
            "FROM llm_usage WHERE session_id = $1::text::uuid",
            session_id,
        )
    finally:
        await conn.close()
    prompt = int(row["prompt_tokens"] or 0)
    cache_read = int(row["cache_read_tokens"] or 0)
    cache_write = int(row["cache_write_tokens"] or 0)
    return {
        "calls": int(row["calls"] or 0),
        "prompt_tokens": prompt,
        "completion_tokens": int(row["completion_tokens"] or 0),
        "fresh_input_tokens": prompt - cache_read - cache_write,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": cache_write,
        "total_tokens": prompt + int(row["completion_tokens"] or 0),
        "accepted_calls": int(row["accepted_calls"] or 0),
    }


def _success(output: str) -> dict:
    compact = output.replace(",", "").replace(" ", "")
    found = {
        "rows": bool(re.search(r"\b60000\b", output)),
        "north_amount": "7509682.71" in compact,
        "north_units": bool(re.search(r"\b156744\b", output)),
    }
    return {"found": found, "success": all(found.values())}


async def _run_arm(
    label: str,
    prompt: str,
    *,
    provider: str,
    model: str,
    dsn: str,
    timeout: int,
) -> dict:
    command = [
        sys.executable,
        "-m",
        "machina",
        "run",
        "--mode",
        "full",
        "--provider",
        provider,
        "--model",
        model,
        prompt,
    ]
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": str(ROOT),
            "MACHINA_ENV_FILE": str(ROOT / ".env"),
            "MACHINA_REASONING_EFFORT": "max",
            "DATABASE_URL": dsn,
            "MACHINA_DISABLE_CONNECTOR_AUTOCONNECT": "1",
        }
    )
    started = time.perf_counter()
    completed = subprocess.run(
        command,
        cwd=TASK,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    wall = time.perf_counter() - started
    output = completed.stdout + completed.stderr
    session_id = _parse_session(output)
    ledger = (
        await _ledger(dsn, session_id)
        if session_id
        else {
            "calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "fresh_input_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "total_tokens": 0,
            "accepted_calls": 0,
        }
    )
    return {
        "label": label,
        "session_id": session_id,
        "exit_code": completed.returncode,
        "wall_time_s": round(wall, 2),
        "tool_calls": output.count("[AUDIT]") and output.count("tool_call_start"),
        "ledger": ledger,
        "answer_check": _success(output),
        "output_tail": output[-4000:],
    }


async def main_async(args) -> int:
    ensure_task()
    database, dsn = await _prepare_database()
    try:
        arms = []
        for trial in range(args.trials):
            arms.append(
                await _run_arm(
                    f"baseline-{trial + 1}",
                    BASELINE_PROMPT,
                    provider=args.provider,
                    model=args.model,
                    dsn=dsn,
                    timeout=args.timeout,
                )
            )
            arms.append(
                await _run_arm(
                    f"compute-{trial + 1}",
                    COMPUTE_PROMPT,
                    provider=args.provider,
                    model=args.model,
                    dsn=dsn,
                    timeout=args.timeout,
                )
            )
        payload = {
            "benchmark": "compute-large-data",
            "provider": args.provider,
            "model": args.model,
            "reasoning_effort": "max",
            "dataset_bytes": (TASK / "data.csv").stat().st_size,
            "expected": EXPECTED,
            "database": database,
            "arms": arms,
        }
        RESULTS.mkdir(parents=True, exist_ok=True)
        path = RESULTS / "compute_large_data.json"
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0
    finally:
        admin = await asyncpg.connect(
            os.environ.get("MACHINA_BENCH_DATABASE_URL") or os.environ["DATABASE_URL"]
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{database}"')
        await admin.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", default="opencode-go")
    parser.add_argument("--model", default="muse-ember-1.1-free")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=900)
    return asyncio.run(main_async(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
