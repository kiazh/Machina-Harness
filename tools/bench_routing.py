#!/usr/bin/env python3
"""Measure token-free capability routing latency and decision distribution."""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections import Counter

from machina.core.capability_router import route_prompt

CORPUS = (
    "hi",
    "thanks",
    "what is a monad?",
    "read README.md and summarize it",
    "show me the files in this repo",
    "Fix the failing test in src/app.py",
    "debug this traceback",
    "Add a slugify function with tests",
    "build a small CLI flag",
    "Refactor the duplicated discount logic",
    "clean up the session store",
    "Make sum_squares much faster without changing its result",
    "reduce latency on the export path",
    "Review diff.patch for correctness",
    "audit the API for security issues",
    "Research the current release code from local docs",
    "compare these two approaches and cite sources",
    "Explore this repository and map the call flow",
    "where is the entry point",
    "In inventory.py, add restock and fix the negative stock bug; add a regression test",
    "Build a landing page for a coffee shop and verify in a browser",
    "redesign the settings screen",
    "Build a portfolio inspired by https://kiarad.dev/ and a screenshot",
    "Visit http://127.0.0.1:8000/product.html and extract the price",
    "search the web for the latest release",
    "make it better",
    "fix it",
    "do not edit anything, implement the feature",
    "review and fix the code",
    "rm -rf /",
    "delete everything",
    "write a review of diff.patch",
    "read the docs and fix the broken example",
    "research the API and implement a client",
    "refactor and review the result",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=200)
    parser.add_argument("--out")
    args = parser.parse_args()
    for prompt in CORPUS:
        route_prompt(prompt)
    samples: list[float] = []
    playbooks: Counter[str] = Counter()
    ambiguous = 0
    for _ in range(max(1, args.iterations)):
        for prompt in CORPUS:
            started = time.perf_counter_ns()
            route = route_prompt(prompt)
            samples.append((time.perf_counter_ns() - started) / 1000.0)
            playbooks[route.playbook or "(none)"] += 1
            ambiguous += int(route.ambiguous)
    samples.sort()
    total = len(samples)
    payload = {
        "decisions": total,
        "corpus": len(CORPUS),
        "iterations": args.iterations,
        "microseconds": {
            "p50": round(samples[total // 2], 2),
            "p95": round(samples[min(total - 1, int(total * 0.95))], 2),
            "p99": round(samples[min(total - 1, int(total * 0.99))], 2),
            "max": round(samples[-1], 2),
            "mean": round(statistics.fmean(samples), 2),
        },
        "ambiguous": ambiguous,
        "ambiguous_ratio": round(ambiguous / total, 4),
        "playbooks": dict(playbooks.most_common()),
        "provider_calls": 0,
    }
    text = json.dumps(payload, indent=2)
    if args.out:
        from pathlib import Path

        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
