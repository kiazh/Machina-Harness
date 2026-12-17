#!/usr/bin/env python3
"""Deterministic compaction-chain benchmark: legacy truncation vs receipts.

The benchmark replays synthetic long-horizon coding sessions through the
actual production receipt compressor and the frozen legacy truncation
baseline. It measures what the model would actually see after repeated
compactions: prompt tokens, probe retention (task anchor, constraints, file
paths, artifacts, commands, failures, decisions, memory facts), provenance
pointer validity, determinism, and zero provider calls.

Usage:
    .venv/bin/python tools/bench_compaction_chains.py
    .venv/bin/python tools/bench_compaction_chains.py --json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from machina.core.assembler import get_token_count  # noqa: E402
from machina.core.checkpoint import render_compaction_payload  # noqa: E402
from machina.core.compression import CompressionConfig, ContextCompressor  # noqa: E402
from machina.core.models import ContextChunk  # noqa: E402
from machina.services import _checkpoint_for_session  # noqa: E402
from tools.legacy_compaction import LegacyTruncateCompressor  # noqa: E402

BENCHMARK_VERSION = 1
SESSION_ID = uuid.UUID("00000000-0000-0000-0000-0000000c0a01")
START = datetime(2026, 2, 2, 9, 0, tzinfo=UTC).replace(tzinfo=None)
PHASES = 6

TASK_BRIEF = (
    "Refactor parser modules phase by phase; keep each edit minimal and "
    "deterministic without touching production config."
)
CONSTRAINTS = ["do not touch production config", "no network"]
READ_ONLY_SCOPE = "docs/ notes only"
UNRESOLVED = ["should the final docs page mention the new phase order?"]
EXPECTED_ARTIFACT = "focused tests for every refactored module green"
NEXT_ACTION = "Continue through the final phase and verify the focused suites"


@dataclass
class Probe:
    category: str
    token: str


@dataclass
class Scenario:
    name: str
    phases: int
    probes: list[Probe] = field(default_factory=list)


def _chunk(
    index: int,
    chunk_type: str,
    payload: dict[str, Any],
    *,
    seconds: int,
) -> ContextChunk:
    content = "\n".join(
        value
        for value in (
            payload.get("content"),
            payload.get("result"),
            payload.get("result_preview"),
        )
        if isinstance(value, str) and value
    )
    return ContextChunk(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"compaction-chain-{index}"),
        session_id=SESSION_ID,
        agent_id="harness",
        chunk_type=chunk_type,
        payload=payload,
        token_count=get_token_count(content),
        created_at=START + timedelta(seconds=seconds),
    )


def _phase_chunks(phase: int) -> list[ContextChunk]:
    """Five deterministic chunks for one phase of long-horizon work."""
    base = phase * 10
    file_path = f"src/module_{phase:02d}.py"
    command = f"pytest -q tests/test_module_{phase:02d}.py"
    verify_token = f"VERIFY-{phase:02d}"
    failed = phase == 2
    result_text = (
        f"Error: tests/test_module_{phase:02d}.py::test_edge failed; {verify_token}"
        if failed
        else f"{verify_token} passed: focused module tests are green"
    )
    return [
        _chunk(
            base + 0,
            "user_message",
            {
                "content": (
                    (f"{TASK_BRIEF} " if phase == 0 else "")
                    + f"PHASE-{phase:02d}: continue the refactor for module_{phase:02d}. "
                    "Keep the change minimal, preserve existing behavior, and report the "
                    "exact verification command you ran."
                )
            },
            seconds=phase * 60 + 0,
        ),
        _chunk(
            base + 1,
            "assistant_message",
            {
                "content": (
                    f"DECISION-{phase:02d}: module_{phase:02d} stays scoped to one helper; "
                    "the focused test fails before the edit and passes after it."
                )
            },
            seconds=phase * 60 + 10,
        ),
        _chunk(
            base + 2,
            "memory",
            {
                "content": (
                    f"MEMFACT-{phase:02d}: module_{phase:02d} keeps deterministic bounded "
                    "behavior and focused pytest verification."
                ),
                "category": "decision",
            },
            seconds=phase * 60 + 20,
        ),
        _chunk(
            base + 3,
            "tool_call",
            {
                "tool": "read_file",
                "args": {"path": file_path},
                "call_id": f"call-read-{phase:02d}",
                "result_preview": f"read {file_path}",
                "artifact_handle": f"artifact-{phase:02d}",
            },
            seconds=phase * 60 + 30,
        ),
        _chunk(
            base + 4,
            "result",
            {
                "tool": "read_file",
                "call_id": f"call-read-{phase:02d}",
                "status": "ok",
                "result": (
                    f"def helper_{phase:02d}(value): return max(0, value)\n"
                    f"# focused test: tests/test_module_{phase:02d}.py"
                ),
            },
            seconds=phase * 60 + 40,
        ),
        _chunk(
            base + 5,
            "tool_call",
            {
                "tool": "terminal",
                "args": {"command": command},
                "call_id": f"call-verify-{phase:02d}",
                "result_preview": f"run {verify_token}",
            },
            seconds=phase * 60 + 50,
        ),
        _chunk(
            base + 6,
            "result",
            {
                "tool": "terminal",
                "call_id": f"call-verify-{phase:02d}",
                "status": "failed" if failed else "ok",
                "result": result_text,
            },
            seconds=phase * 60 + 60,
        ),
    ]


def _session() -> SimpleNamespace:
    return SimpleNamespace(
        goal="Refactor parser modules across phases",
        state={
            "constraints": CONSTRAINTS,
            "read_only_scope": READ_ONLY_SCOPE,
            "unresolved_questions": UNRESOLVED,
            "expected_artifact": EXPECTED_ARTIFACT,
            "next_action": NEXT_ACTION,
        },
    )


def _render_chunk(chunk: ContextChunk) -> str:
    if chunk.chunk_type == "compression_summary":
        return render_compaction_payload(chunk.payload)
    payload = chunk.payload if isinstance(chunk.payload, dict) else {}
    if chunk.chunk_type in ("tool_call", "result"):
        parts = [f"[{chunk.chunk_type}]"]
        for key in ("tool", "call_id", "status", "path", "command"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                parts.append(f"{key}={value}")
        args = payload.get("args")
        if isinstance(args, dict):
            for key in ("path", "command"):
                value = args.get(key)
                if isinstance(value, str) and value:
                    parts.append(f"{key}={value}")
        for key in ("result", "result_preview", "artifact_handle"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
        return " ".join(parts)
    content = payload.get("content", payload.get("message", ""))
    return str(content)


def _render_context(chunks: list[ContextChunk]) -> str:
    ordered = sorted(
        chunks,
        key=lambda c: (c.created_at or START, str(c.id)),
    )
    return "\n".join(_render_chunk(chunk) for chunk in ordered)


def _sorted_newest_first(chunks: list[ContextChunk]) -> list[ContextChunk]:
    return sorted(chunks, key=lambda c: (c.created_at or START, str(c.id)), reverse=True)


def _compressor_for(name: str, target_ratio: float, preserve_recent: int):
    config = CompressionConfig(target_ratio=target_ratio, preserve_recent=preserve_recent)
    if name == "receipts":
        return ContextCompressor(config=config)
    if name == "legacy_truncate":
        return LegacyTruncateCompressor(config=config)
    raise ValueError(f"unknown strategy: {name}")


def _points_from_receipts(chunks: list[ContextChunk]) -> list[str]:
    pointers: list[str] = []
    for chunk in chunks:
        if chunk.chunk_type != "compression_summary":
            continue
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        for receipt in (
            payload.get("receipts", []) if isinstance(payload.get("receipts"), list) else []
        ):
            if not isinstance(receipt, dict):
                continue
            for key in ("chunk_id", "result_chunk_id"):
                value = receipt.get(key)
                if isinstance(value, str) and value:
                    pointers.append(value)
        ledger = payload.get("ledger")
        if isinstance(ledger, dict):
            for item in (
                ledger.get("artifacts", []) if isinstance(ledger.get("artifacts"), list) else []
            ):
                if isinstance(item, dict) and isinstance(item.get("chunk_id"), str):
                    pointers.append(item["chunk_id"])
            for item in (
                ledger.get("failures", []) if isinstance(ledger.get("failures"), list) else []
            ):
                if isinstance(item, dict) and isinstance(item.get("chunk_id"), str):
                    pointers.append(item["chunk_id"])
    return pointers


def run_strategy(
    name: str,
    *,
    phases: int = PHASES,
    target_ratio: float = 0.5,
    preserve_recent: int = 3,
    probes: list[Probe] | None = None,
) -> dict[str, Any]:
    from unittest.mock import patch

    from machina.core import provider as provider_module
    from machina.core.usage import usage_store

    compressor = _compressor_for(name, target_ratio, preserve_recent)
    session = _session()
    live: list[ContextChunk] = []
    archive: dict[str, ContextChunk] = {}
    phase_tokens: list[int] = []
    cumulative_prompt_tokens = 0
    provider_calls = 0

    def _forbidden_provider(*_args, **_kwargs):
        nonlocal provider_calls
        provider_calls += 1
        raise AssertionError("compaction must not resolve a provider")

    async def _forbidden_complete(*_args, **_kwargs):
        nonlocal provider_calls
        provider_calls += 1
        raise AssertionError("compaction must not call a provider")

    with (
        patch.object(provider_module, "get_provider", _forbidden_provider),
        patch.object(usage_store, "complete_call", _forbidden_complete),
    ):
        for phase in range(phases):
            incoming = _phase_chunks(phase)
            for chunk in incoming:
                archive[str(chunk.id)] = chunk
            live = _sorted_newest_first(live + incoming)
            checkpoint = _checkpoint_for_session(session, live)
            live_tokens_before = get_token_count(_render_context(live))
            cumulative_prompt_tokens += live_tokens_before
            result = asyncio.run(
                compressor.acompress(
                    list(live),
                    SESSION_ID,
                    "harness",
                    checkpoint=checkpoint,
                )
            )
            if result.method != "none":
                live = _sorted_newest_first(list(result.compressed_chunks))
            phase_tokens.append(get_token_count(_render_context(live)))

    rendered = _render_context(live)
    final_tokens = get_token_count(rendered)
    probe_rows: dict[str, dict[str, Any]] = {}
    total_hits = 0
    for probe in probes or []:
        hit = probe.token in rendered
        total_hits += int(hit)
        row = probe_rows.setdefault(probe.category, {"hits": 0, "total": 0})
        row["total"] += 1
        row["hits"] += int(hit)
    pointers = _points_from_receipts(live)
    live_ids = {str(chunk.id) for chunk in live}
    recoverable_ids = set(archive) | live_ids
    valid_pointers = sum(1 for pointer in pointers if pointer in recoverable_ids)
    summary_live = [chunk for chunk in live if chunk.chunk_type == "compression_summary"]
    digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    return {
        "strategy": name,
        "phases": phases,
        "final_tokens": final_tokens,
        "cumulative_prompt_tokens": cumulative_prompt_tokens,
        "phase_tokens": phase_tokens,
        "live_chunks": len(live),
        "final_summary_chunks": len(summary_live),
        "final_summary_tokens": sum(
            get_token_count(_render_chunk(chunk)) for chunk in summary_live
        ),
        "probe_retention": (total_hits / len(probes)) if probes else 1.0,
        "probe_categories": {
            category: round(row["hits"] / row["total"], 4)
            for category, row in sorted(probe_rows.items())
        },
        "pointer_count": len(pointers),
        "pointer_valid_rate": (valid_pointers / len(pointers)) if pointers else 1.0,
        "deterministic_digest": digest,
        "provider_calls": provider_calls,
    }


def _chain_scenario() -> Scenario:
    probes: list[Probe] = [
        Probe("task", "Refactor parser modules phase by phase"),
        Probe("constraints", "do not touch production config"),
        Probe("constraints", "no network"),
        Probe("open_questions", "should the final docs page mention the new phase order?"),
        Probe("expected_artifact", "focused tests for every refactored module green"),
        Probe("next_action", "Continue through the final phase and verify the focused suites"),
    ]
    for phase in range(PHASES):
        probes.extend(
            [
                Probe("file_paths", f"src/module_{phase:02d}.py"),
                Probe("commands", f"pytest -q tests/test_module_{phase:02d}.py"),
                Probe("artifacts", f"artifact-{phase:02d}"),
                Probe("decisions", f"DECISION-{phase:02d}"),
                Probe("memory", f"MEMFACT-{phase:02d}"),
                Probe("verification", f"VERIFY-{phase:02d}"),
                Probe("requests", f"PHASE-{phase:02d}"),
            ]
        )
    probes.append(Probe("failures", "tests/test_module_02.py::test_edge failed"))
    return Scenario(name="long_horizon_6_phases", phases=PHASES, probes=probes)


def run_benchmark() -> dict[str, Any]:
    chain = _chain_scenario()
    strategies: dict[str, dict[str, Any]] = {}
    for name in ("receipts", "legacy_truncate"):
        strategies[name] = run_strategy(
            name,
            phases=chain.phases,
            target_ratio=0.5,
            preserve_recent=3,
            probes=chain.probes,
        )
    repeat = run_strategy(
        "receipts",
        phases=chain.phases,
        target_ratio=0.5,
        preserve_recent=3,
        probes=chain.probes,
    )
    receipts = strategies["receipts"]
    legacy = strategies["legacy_truncate"]
    receipts["deterministic"] = receipts["deterministic_digest"] == repeat["deterministic_digest"]
    return {
        "version": BENCHMARK_VERSION,
        "scenario": chain.name,
        "probes": len(chain.probes),
        "strategies": strategies,
        "comparison": {
            "token_delta": receipts["final_tokens"] - legacy["final_tokens"],
            "token_ratio": (
                round(receipts["final_tokens"] / legacy["final_tokens"], 4)
                if legacy["final_tokens"]
                else 0.0
            ),
            "probe_delta": round(receipts["probe_retention"] - legacy["probe_retention"], 4),
            "receipts_deterministic": receipts["deterministic"],
            "receipts_pointers_valid": receipts["pointer_valid_rate"] == 1.0,
            "receipts_provider_calls": receipts["provider_calls"],
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = run_benchmark()
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    print(f"Compaction chain benchmark: {report['scenario']} ({report['probes']} probes)")
    for name, row in report["strategies"].items():
        print(
            f"- {name}: final={row['final_tokens']} tokens, "
            f"cumulative={row['cumulative_prompt_tokens']}, "
            f"chunks={row['live_chunks']}, retention={row['probe_retention']:.1%}, "
            f"pointers={row['pointer_valid_rate']:.1%}, "
            f"deterministic={row.get('deterministic', 'n/a')}"
        )
        categories = ", ".join(
            f"{category}={value:.0%}" for category, value in row["probe_categories"].items()
        )
        print(f"  probes: {categories}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
