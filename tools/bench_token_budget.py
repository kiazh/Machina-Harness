"""Deterministic offline benchmark for Machina's resident token surfaces.

Measures the prompt pieces Machina keeps paying for and the fixed compaction
path that shrinks a transcript, using the repository's canonical counter
(:func:`machina.core.assembler.get_token_count`) and no provider, database,
network, or keyring access.

Measured metrics:

* ``core_system_prompt`` — ``machina.core.agent_prompts.SYSTEM_PROMPT``
* ``capability_compact`` — ``compact_capability_context`` at default flags
* ``capability_index_full`` — ``capability_index`` with every offered tool
* ``capability_catalog_all`` — ``catalog("all")`` wire JSON
* ``tool_schema_default`` — default agent's active (dynamic) tool surface
* ``tool_schema_full`` — every registered tool, compacted for the wire
* ``transcript_50_before`` — a fixed 50-turn synthetic transcript
* ``transcript_50_after`` — the same transcript after deterministic
  truncation compaction with a structured checkpoint (including the verbatim
  task brief)
* ``memory_digest_sample`` — a fixed query-conditioned memory digest

Run from the repository root (``PYTHONPATH=.`` is convenient but the script
adds the checkout root itself)::

    python tools/bench_token_budget.py
    python tools/bench_token_budget.py --format json --check
    python tools/bench_token_budget.py --write-budget

``--check`` compares measurements with ``tools/token_budget.json`` and exits
nonzero on a ceiling breach, a missing/extra metric, or a tokenizer-basis
mismatch. Baseline drift alone is reported, not failed; the pytest gate pins
the exact baseline so any change is deliberate.

The optional ``--external-json PATH`` / ``--external-command CMD`` hooks attach
a user-supplied external harness figure to the report. They never run as part
of the test gate and never produce a head-to-head claim.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import shlex
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BUDGET_PATH = Path(__file__).with_name("token_budget.json")

BENCHMARK_VERSION = 1
DEFAULT_HEADROOM_RATIO = 0.03
CANONICAL_TOKENIZER = "tiktoken:cl100k_base"

# Default-install snapshot. ``compact_capability_context`` normally reads the
# live configuration and the runtime workspace; both would make a checked-in
# budget depend on the machine. The benchmark measures the real text builder
# with these default values pinned (no connectors, no workspace).
PINNED_CONFIGURATION: dict[str, Any] = {
    "memory": True,
    "growth": True,
    "rsi": True,
    "persona_lenses": True,
    "default_emotion": "trust",
    "persona_set": False,
    "learning_review": False,
    "rag": True,
    "compaction": True,
    "mode": "ask",
    "workspace": "none",
}

METRICS: dict[str, str] = {
    "core_system_prompt": "machina.core.agent_prompts.SYSTEM_PROMPT",
    "capability_compact": "compact_capability_context at default-install flags",
    "capability_index_full": "capability_index with every offered tool",
    "capability_catalog_all": "catalog('all') returned as compact wire JSON",
    "tool_schema_default": "default agent's active tool schema surface",
    "tool_schema_full": "every registered tool, compacted for the wire",
    "transcript_50_before": "fixed 50-turn synthetic transcript before compaction",
    "transcript_50_after": "same transcript after deterministic truncation + checkpoint",
    "memory_digest_sample": "fixed query-conditioned memory digest text",
    "playbook_bug_fix": "deterministic bug-fix checklist",
    "playbook_feature": "deterministic feature checklist",
    "playbook_refactor": "deterministic refactor checklist",
    "playbook_perf": "deterministic performance checklist",
    "playbook_review": "deterministic review checklist",
    "playbook_research": "deterministic research checklist",
    "playbook_explore": "deterministic exploration checklist",
    "playbook_complex": "deterministic complex-work checklist",
    "playbook_design": "deterministic design/UI checklist",
    "playbook_web": "deterministic web-task routing checklist",
    "playbook_self_config": "deterministic Machina self-configuration checklist",
}


class _DefaultSession:
    """Minimal session surface needed by ``compact_capability_context``."""

    execution_mode = "ask"


def _install_repo_root() -> None:
    """Make ``python tools/bench_token_budget.py`` work without PYTHONPATH."""
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


@contextmanager
def _offline_environment() -> Iterator[None]:
    """Keep the measurement off the developer's config, .env, and secret backends.

    Machina's import graph reads configuration lazily. An empty temporary
    ``MACHINA_HOME``/``MACHINA_ENV_FILE`` plus cleared Vault/AWS selectors
    means no user config or secret backend can influence the run or be
    contacted while the benchmark modules import.
    """
    keys = (
        "MACHINA_HOME",
        "MACHINA_ENV_FILE",
        "MACHINA_SECRET_BACKEND",
        "MACHINA_VAULT_PATH",
        "MACHINA_VAULT_ADDR",
        "MACHINA_AWS_SECRET_ID",
    )
    saved = {key: os.environ.pop(key, None) for key in keys}
    with tempfile.TemporaryDirectory(prefix="machina-token-budget-") as tmp:
        root = Path(tmp)
        (root / "config.yaml").write_text("{}\n", encoding="utf-8")
        (root / "empty.env").write_text("", encoding="utf-8")
        os.environ["MACHINA_HOME"] = str(root)
        os.environ["MACHINA_ENV_FILE"] = str(root / "empty.env")
        try:
            yield
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def _tokenizer_basis() -> str:
    """Report the actual counting basis without a provider or network call."""
    from machina.core import assembler

    if not getattr(assembler, "_TIKTOKEN_AVAILABLE", False):
        return "fallback:documented-heuristic"
    try:
        encoding = assembler._token_counter._get_encoding()
    except Exception:
        encoding = None
    return CANONICAL_TOKENIZER if encoding is not None else "fallback:documented-heuristic"


def _wire_json(payload: Any) -> str:
    """Provider-style compact JSON (matches ``harness_catalog``/tools payload)."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _measure_capability() -> tuple[dict[str, int], dict[str, Any]]:
    from machina.core import capability_catalog, self_knowledge
    from machina.core.assembler import get_token_count
    from machina.tools.base import registry

    offered = set(registry.visible_tools)
    index_text = capability_catalog.capability_index(offered=offered)
    catalog_text = _wire_json(capability_catalog.catalog("all"))

    original_configuration = self_knowledge.configuration
    original_workspace = self_knowledge._workspace_summary
    original_mcp = self_knowledge._mcp_connector_summary
    try:
        self_knowledge.configuration = lambda session: dict(PINNED_CONFIGURATION)
        self_knowledge._workspace_summary = lambda: "none"
        self_knowledge._mcp_connector_summary = lambda tool_names: ""
        compact_text = self_knowledge.compact_capability_context(
            _DefaultSession(),
            tool_names=offered,
            growth_state="none",
        )
    finally:
        self_knowledge.configuration = original_configuration
        self_knowledge._workspace_summary = original_workspace
        self_knowledge._mcp_connector_summary = original_mcp

    metrics = {
        "capability_compact": get_token_count(compact_text),
        "capability_index_full": get_token_count(index_text),
        "capability_catalog_all": get_token_count(catalog_text),
    }
    details = {
        "offered_tools": len(offered),
        "compact_chars": len(compact_text),
        "index_chars": len(index_text),
        "catalog_chars": len(catalog_text),
    }
    return metrics, details


def _measure_tool_surfaces() -> tuple[dict[str, int], dict[str, Any]]:
    from machina.core.assembler import get_token_count
    from machina.core.provider.transport import _tools_payload
    from machina.core.tool_projection import (
        active_tool_definitions,
        compact_tool_definitions,
        reset_dynamic_tool_state,
    )
    from machina.tools.base import registry

    definitions = compact_tool_definitions(registry.get_tool_definitions())
    # Mirror ``visible_tool_definitions`` for the default non-delegated agent:
    # peer_message is parent-only, and default growth/memory settings keep
    # learn_personality. Dynamic loading starts with the core surface.
    default_candidates = [
        definition for definition in definitions if definition.name != "peer_message"
    ]
    reset_dynamic_tool_state()
    default_definitions = active_tool_definitions(default_candidates)
    default_text = _wire_json(_tools_payload(default_definitions))
    full_text = _wire_json(_tools_payload(definitions))

    metrics = {
        "tool_schema_default": get_token_count(default_text),
        "tool_schema_full": get_token_count(full_text),
    }
    details = {
        "registered_tools": len(definitions),
        "default_tools": len(default_definitions),
        "default_tool_names": [definition.name for definition in default_definitions],
        "default_chars": len(default_text),
        "full_chars": len(full_text),
    }
    return metrics, details


_TRANSCRIPT_TOPICS = (
    "context projection",
    "approval broker",
    "session routing",
    "artifact paging",
    "memory consolidation",
    "terminal jobs",
    "skill disclosure",
    "checkpoint validation",
    "usage accounting",
    "capability catalog",
)

_TRANSCRIPT_SESSION = uuid.UUID("00000000-0000-0000-0000-00000000b001")
_TRANSCRIPT_START = datetime(2025, 1, 6, 9, 0, tzinfo=UTC)


def _turn_text(index: int, role: str, topic: str) -> str:
    if role == "user":
        return (
            f"Turn {index:02d} user: I am reviewing the {topic} path. Keep the change "
            "minimal, preserve existing behavior, and include the exact verification "
            "command you ran. Do not widen permissions or change memory retrieval. If "
            "a shared helper is involved, cite the file and line you inspected before "
            "editing, then stop after the focused check."
        )
    return (
        f"Turn {index:02d} assistant: I inspected the {topic} module, found the "
        "bounded retry helper, and confirmed the focused tests cover the failure "
        "path. Next I will update the helper, rerun the focused test, and report the "
        "result with the remaining caveats. I also checked the fallback branch where "
        "the bounded value is zero, and recorded the exact command in the turn notes."
    )


def _chunk_text(chunk: Any) -> str:
    payload = chunk.payload if isinstance(chunk.payload, dict) else {}
    parts: list[str] = []
    for key in ("content", "result", "result_preview"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            parts.append(value)
    return "\n".join(parts)


def _synthetic_transcript() -> list[Any]:
    """Fixed 50-turn transcript, chronological (caller reverses for the store)."""
    from machina.core.assembler import get_token_count
    from machina.core.models import ContextChunk

    chunks: list[Any] = []
    for index in range(50):
        topic = _TRANSCRIPT_TOPICS[index % len(_TRANSCRIPT_TOPICS)]
        kind = index % 7
        if kind == 0:
            chunk_type = "user_message"
            payload: dict[str, Any] = {"content": _turn_text(index, "user", topic)}
        elif kind == 1:
            chunk_type = "assistant_message"
            payload = {"content": _turn_text(index, "assistant", topic)}
        elif kind == 2:
            chunk_type = "tool_call"
            payload = {
                "tool": "read_file",
                "args": {"path": f"machina/core/{topic.replace(' ', '_')}.py"},
                "call_id": f"call-{index:02d}",
                "result_preview": (
                    f"read {topic}: helper, fallback branch, and focused tests are present"
                ),
            }
        elif kind == 3:
            chunk_type = "result"
            payload = {
                "tool": "read_file",
                "call_id": f"call-{index - 1:02d}",
                "status": "ok",
                "result": (
                    f"def _bounded_{index}(value):\n"
                    '    """Return the {topic} value within its documented bound."""\n'
                    f"    candidate = max(0, min(value, {index + 1}))\n"
                    "    return candidate if candidate else None\n\n\n"
                    f"def test_bounded_{index}_clamps_high_and_low():\n"
                    f"    assert _bounded_{index}({index + 99}) == {index + 1}\n"
                    f"    assert _bounded_{index}(-1) is None\n"
                    f"# focused test: tests/test_{topic.replace(' ', '_')}_{index}.py"
                ),
            }
        elif kind == 4:
            chunk_type = "assistant_message"
            payload = {
                "content": (
                    f"Turn {index:02d} assistant: The {topic} change is scoped to one "
                    "helper. The regression test fails before the edit and passes "
                    "after it; no unrelated files were touched."
                )
            }
        elif kind == 5:
            chunk_type = "memory"
            payload = {
                "content": (
                    f"Project decision: the {topic} path stays bounded and "
                    "deterministic; verification is a focused pytest run."
                ),
                "category": "decision",
            }
        else:
            chunk_type = "user_message"
            payload = {
                "content": (
                    f"Turn {index:02d} user: Continue with the {topic} verification "
                    "and summarize the evidence. Do not rerun the same test without "
                    "a change."
                )
            }
        content = "\n".join(
            value
            for value in (
                payload.get("content"),
                payload.get("result"),
                payload.get("result_preview"),
            )
            if isinstance(value, str) and value
        )
        chunk = ContextChunk(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"token-budget-turn-{index}"),
            session_id=_TRANSCRIPT_SESSION,
            agent_id="harness",
            chunk_type=chunk_type,
            payload=payload,
            token_count=get_token_count(content),
            created_at=_TRANSCRIPT_START + timedelta(minutes=index),
        )
        chunks.append(chunk)
    return chunks


def _measure_transcript() -> tuple[dict[str, int], dict[str, Any]]:
    from machina.core.assembler import get_token_count
    from machina.core.checkpoint import build_checkpoint
    from machina.core.compression import CompressionConfig, ContextCompressor

    chronological = _synthetic_transcript()
    newest_first = list(reversed(chronological))
    checkpoint = build_checkpoint(
        task_brief=(
            "Make deterministic compaction keep the exact user request. The anchor "
            "must start with the original ask, carry the plan and completion "
            "criteria, and survive repeated compactions without becoming a "
            "paraphrase."
        ),
        objective="Harden deterministic compaction without changing behavior.",
        expected_artifact="A passing focused test and an updated token budget.",
        constraints=[
            "Do not change prompt, compaction, or memory behavior",
            "No network, database, or provider calls",
        ],
        read_only_scope="machina/core/compression.py is read-only for this measurement",
        findings=[
            {
                "finding": "deterministic truncation exercised on the synthetic transcript",
                "count": len(chronological),
            }
        ],
        unresolved_questions=["Should ceilings include provider chat-template overhead?"],
        next_action="Record the compacted transcript size and enforce its ceiling.",
    )
    compressor = ContextCompressor(
        config=CompressionConfig(
            enabled=True,
            threshold=0.8,
            target_ratio=0.5,
            preserve_recent=3,
            llm_summarize=False,
        )
    )
    result = asyncio.run(
        compressor.acompress(
            chunks=newest_first,
            session_id=_TRANSCRIPT_SESSION,
            agent_id="harness",
            llm_provider=None,
            checkpoint=checkpoint,
        )
    )
    if result.method != "truncate":
        raise RuntimeError(f"expected deterministic truncation, got {result.method!r}")

    before = result.original_tokens
    after = result.compressed_tokens
    checkpoint_tokens = sum(
        get_token_count(_chunk_text(chunk))
        for chunk in result.compressed_chunks
        if chunk.chunk_type == "compression_summary"
    )
    metrics = {
        "transcript_50_before": before,
        "transcript_50_after": after,
    }
    details = {
        "turns": len(chronological),
        "chunks_before": len(newest_first),
        "chunks_after": len(result.compressed_chunks),
        "compressed_old_chunks": result.original_count,
        "preserved_recent": compressor.config.preserve_recent,
        "method": result.method,
        "retained_ratio": round(after / before, 4) if before else 0.0,
        "checkpoint_tokens": checkpoint_tokens,
    }
    return metrics, details


_MEMORY_SAMPLE: tuple[tuple[str, float, str, str | None], ...] = (
    ("User has a family history of type 2 diabetes.", 0.94, "fact", None),
    ("User prefers Greek yogurt with chia seeds for breakfast.", 0.90, "preference", None),
    ("User avoids sugary cereal in the morning.", 0.84, "preference", None),
    ("User keeps decaf beans for evenings.", 0.61, "preference", None),
    ("User has a strict travel budget this quarter.", 0.57, "preference", None),
    ("User prefers train travel over flying.", 0.54, "preference", None),
    (
        "User mentioned a stressful airport connection last winter.",
        0.48,
        "event",
        "Travel planning should reduce airport stress.",
    ),
    ("User owns a blue bicycle.", 0.22, "fact", None),
)


def _measure_memory_digest() -> tuple[dict[str, int], dict[str, Any]]:
    from machina.core.assembler import get_token_count
    from machina.memory.digest import build_memory_digest
    from machina.memory.models import MemoryEntry, RetrievedMemory

    query = "What breakfast fits my health, preferences, and travel budget?"
    candidates = []
    for index, (content, score, category, interpretation) in enumerate(_MEMORY_SAMPLE):
        candidates.append(
            RetrievedMemory(
                memory=MemoryEntry(
                    id=uuid.uuid5(uuid.NAMESPACE_URL, f"token-budget-memory-{index}"),
                    session_id=None,
                    agent_id="harness",
                    content=content,
                    category=category,
                    importance=0.5,
                    created_at=datetime(2025, 1, 1, tzinfo=UTC) + timedelta(days=index),
                ),
                score=score,
                persona_interpretation=interpretation,
            )
        )
    digest = build_memory_digest(
        candidates,
        query,
        max_items=6,
        max_chars=1200,
        include_dates=True,
    )
    raw_tokens = sum(get_token_count(memory.memory.content) for memory in candidates)
    metrics = {"memory_digest_sample": get_token_count(digest.text)}
    details = {
        "candidates": len(candidates),
        "selected": len(digest.selected),
        "omitted": digest.omitted,
        "chars": digest.char_count,
        "raw_candidate_tokens": raw_tokens,
    }
    return metrics, details


def measure() -> dict[str, Any]:
    """Run every measurement with local-only configuration and tokenizer state."""
    _install_repo_root()
    with _offline_environment():
        return _measure_local()


def _measure_playbooks() -> dict[str, int]:
    from machina.core.assembler import get_token_count
    from machina.core.playbooks import PLAYBOOKS

    return {
        f"playbook_{name.replace('-', '_')}": get_token_count(text)
        for name, text in PLAYBOOKS.items()
    }


def _measure_local() -> dict[str, Any]:
    from machina.core.agent_prompts import SYSTEM_PROMPT
    from machina.core.assembler import get_token_count

    metrics: dict[str, int] = {"core_system_prompt": get_token_count(SYSTEM_PROMPT)}
    details: dict[str, Any] = {}

    capability_metrics, capability_details = _measure_capability()
    metrics.update(capability_metrics)
    details["capability"] = capability_details

    tool_metrics, tool_details = _measure_tool_surfaces()
    metrics.update(tool_metrics)
    details["tool_surface"] = tool_details

    transcript_metrics, transcript_details = _measure_transcript()
    metrics.update(transcript_metrics)
    details["transcript"] = transcript_details

    memory_metrics, memory_details = _measure_memory_digest()
    metrics.update(memory_metrics)
    details["memory_digest"] = memory_details

    metrics.update(_measure_playbooks())

    details["resident_prefix"] = {
        "tokens": metrics["core_system_prompt"] + metrics["capability_compact"],
        "note": "core system prompt plus compact capability context; excludes skills",
    }
    missing = sorted(set(METRICS) - set(metrics))
    if missing:
        raise RuntimeError(f"benchmark did not measure: {', '.join(missing)}")
    return {
        "benchmark_version": BENCHMARK_VERSION,
        "tokenizer": _tokenizer_basis(),
        "metrics": {name: metrics[name] for name in METRICS},
        "details": details,
        "measurement": {
            "provider_calls": 0,
            "database_calls": 0,
            "network_calls": 0,
            "keyring_calls": 0,
            "note": (
                "Local text construction and the repository's canonical token "
                "counter only. Configuration-derived flags are pinned to the "
                "default install; config, .env, and external secret backends "
                "are isolated for the run."
            ),
        },
    }


def _budget_document(
    metrics: dict[str, int],
    *,
    tokenizer: str,
    headroom_ratio: float,
) -> dict[str, Any]:
    entries: dict[str, Any] = {}
    for name in METRICS:
        baseline = int(metrics[name])
        headroom = max(4, math.ceil(baseline * headroom_ratio))
        entries[name] = {
            "baseline": baseline,
            "ceiling": baseline + headroom,
        }
    return {
        "version": 1,
        "tokenizer": tokenizer,
        "headroom_ratio": headroom_ratio,
        "metrics": entries,
    }


def load_budget(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or not isinstance(data.get("metrics"), dict):
        raise ValueError(f"{path} is not a token-budget document")
    return data


def evaluate_budget(report: dict[str, Any], budget: dict[str, Any]) -> dict[str, Any]:
    """Compare *report* with *budget*; failures mean the gate must fail."""
    failures: list[str] = []
    drift: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    metrics = report["metrics"]
    entries = budget.get("metrics") if isinstance(budget.get("metrics"), dict) else {}
    expected_tokenizer = str(budget.get("tokenizer") or "")
    actual_tokenizer = str(report.get("tokenizer") or "")
    if expected_tokenizer and expected_tokenizer != actual_tokenizer:
        failures.append(f"tokenizer basis {actual_tokenizer!r} != budget {expected_tokenizer!r}")
    for name in METRICS:
        if name not in entries:
            failures.append(f"{name}: missing from budget")
            continue
        if name not in metrics:
            failures.append(f"{name}: missing from report")
            continue
        entry = entries[name] if isinstance(entries[name], dict) else {}
        baseline = entry.get("baseline")
        ceiling = entry.get("ceiling")
        measured = int(metrics[name])
        if type(baseline) is not int:
            failures.append(f"{name}: baseline must be an integer")
            baseline = None
        if type(ceiling) is not int:
            failures.append(f"{name}: ceiling must be an integer")
            ceiling = None
        status = "ok"
        if ceiling is not None and measured > ceiling:
            failures.append(f"{name}: {measured} > ceiling {ceiling}")
            status = "over ceiling"
        elif baseline is not None and measured != baseline:
            status = "drift"
            drift.append(
                {
                    "metric": name,
                    "baseline": baseline,
                    "measured": measured,
                    "delta": measured - baseline,
                }
            )
        rows.append(
            {
                "metric": name,
                "baseline": baseline,
                "measured": measured,
                "ceiling": ceiling,
                "status": status,
            }
        )
    for name in sorted(set(entries) - set(METRICS)):
        failures.append(f"{name}: budget metric has no benchmark measurement")
    return {
        "checked": True,
        "passed": not failures,
        "failures": failures,
        "drift": drift,
        "rows": rows,
        "tokenizer": actual_tokenizer,
    }


def _read_external(source: str, *, is_command: bool) -> dict[str, Any]:
    """Attach a user-supplied external figure; never invent a comparison."""
    if is_command:
        completed = subprocess.run(
            shlex.split(source),
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"external command exited {completed.returncode}: {completed.stderr.strip()[:500]}"
            )
        raw = completed.stdout.strip()
        origin = f"command: {source}"
    else:
        raw = Path(source).read_text(encoding="utf-8")
        origin = f"file: {source}"
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError(f"external output is not JSON: {error}") from None
    if not isinstance(payload, dict):
        raise ValueError("external JSON must be an object")
    total = None
    for key in ("total_tokens", "tokens", "prompt_tokens", "input_tokens"):
        value = payload.get(key)
        if type(value) is int and value >= 0:
            total = value
            break
    if total is None:
        raise ValueError(
            "external JSON needs an integer total_tokens/tokens/prompt_tokens/input_tokens"
        )
    return {
        "origin": origin,
        "harness": str(payload.get("harness") or payload.get("label") or "external"),
        "reported_total_tokens": total,
        "comparable": False,
        "note": (
            "User-supplied external output. This benchmark did not run that harness "
            "or the same task; no head-to-head result is claimed."
        ),
    }


def _markdown(report: dict[str, Any], budget_result: dict[str, Any] | None) -> str:
    lines = ["## Token budget", "", f"Tokenizer basis: `{report['tokenizer']}`", ""]
    if budget_result:
        lines.append("| Metric | Baseline | Measured | Ceiling | Status |")
        lines.append("|---|---:|---:|---:|---|")
        for row in budget_result["rows"]:
            lines.append(
                "| {metric} | {baseline} | {measured} | {ceiling} | {status} |".format(**row)
            )
    else:
        lines.append("| Metric | Tokens | Source |")
        lines.append("|---|---:|---|")
        for name, value in report["metrics"].items():
            lines.append(f"| {name} | {value} | {METRICS[name]} |")
    transcript = report["details"]["transcript"]
    tool_surface = report["details"]["tool_surface"]
    digest = report["details"]["memory_digest"]
    lines.extend(
        [
            "",
            "### Details",
            "",
            f"- Resident prefix (system prompt + compact capability): "
            f"{report['details']['resident_prefix']['tokens']} tokens",
            f"- Tool surface: {tool_surface['registered_tools']} registered, "
            f"{tool_surface['default_tools']} offered by default",
            f"- 50-turn transcript: {transcript['turns']} turns, "
            f"{transcript['chunks_before']} chunks -> {transcript['chunks_after']} "
            f"chunks, {transcript['retained_ratio']:.1%} of tokens retained",
            f"- Memory digest: {digest['selected']} of {digest['candidates']} facts, "
            f"{digest['omitted']} omitted, {digest['chars']} chars",
        ]
    )
    if report.get("external_comparison"):
        external = report["external_comparison"]
        lines.extend(
            [
                "",
                "### External comparison (user-supplied, not comparable)",
                "",
                f"- Harness: {external['harness']}",
                f"- Reported total tokens: {external['reported_total_tokens']}",
                f"- Origin: {external['origin']}",
                f"- {external['note']}",
            ]
        )
    lines.extend(
        [
            "",
            "Methodology and caveats: `docs/platform/TOKEN_BUDGET.md`.",
            "",
        ]
    )
    return "\n".join(lines)


def _write_budget(path: Path, document: dict[str, Any]) -> None:
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _headroom_ratio(value: str) -> float:
    ratio = float(value)
    if not 0 <= ratio <= 0.25:
        raise argparse.ArgumentTypeError("headroom ratio must be between 0 and 0.25")
    return ratio


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--format",
        choices=("both", "json", "markdown"),
        default="both",
        help="stdout format (default: both)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare with the checked-in budget and fail on regression",
    )
    parser.add_argument(
        "--budget",
        type=Path,
        default=DEFAULT_BUDGET_PATH,
        help=f"budget path (default: {DEFAULT_BUDGET_PATH})",
    )
    parser.add_argument(
        "--write-budget",
        action="store_true",
        help="rewrite the budget from this measurement (deliberate update)",
    )
    parser.add_argument(
        "--headroom-ratio",
        type=_headroom_ratio,
        default=DEFAULT_HEADROOM_RATIO,
        help="ceiling headroom used by --write-budget (default: 0.03)",
    )
    external = parser.add_mutually_exclusive_group()
    external.add_argument(
        "--external-json",
        metavar="PATH",
        help="attach a user-supplied external harness JSON result",
    )
    external.add_argument(
        "--external-command",
        metavar="CMD",
        help="run an external command that prints harness JSON, then attach it",
    )
    args = parser.parse_args(argv)
    if args.write_budget and args.check:
        parser.error("--write-budget and --check are mutually exclusive")

    report = measure()
    if args.write_budget:
        if report["tokenizer"] != CANONICAL_TOKENIZER:
            print(
                "refusing to write a budget without the canonical tokenizer "
                f"({report['tokenizer']}); install tiktoken and rerun",
                file=sys.stderr,
            )
            return 2
        document = _budget_document(
            report["metrics"],
            tokenizer=report["tokenizer"],
            headroom_ratio=args.headroom_ratio,
        )
        _write_budget(args.budget, document)
        report["budget_written"] = str(args.budget)
        budget_result = None
    elif args.check:
        try:
            budget = load_budget(args.budget)
        except (OSError, ValueError) as error:
            print(f"cannot read budget {args.budget}: {error}", file=sys.stderr)
            return 2
        budget_result = evaluate_budget(report, budget)
        report["budget"] = budget_result
    else:
        budget_result = None

    if args.external_json or args.external_command:
        try:
            report["external_comparison"] = _read_external(
                args.external_command or args.external_json,
                is_command=bool(args.external_command),
            )
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
            print(f"external comparison failed: {error}", file=sys.stderr)
            return 2

    if args.format in ("both", "json"):
        print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.format in ("both", "markdown"):
        if args.format == "both":
            print()
        print(_markdown(report, budget_result))

    if budget_result is not None and not budget_result["passed"]:
        for failure in budget_result["failures"]:
            print(f"token budget: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
