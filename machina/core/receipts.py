"""Deterministic receipt-backed context compaction.

The receipts path replaces older conversation chunks with compact, typed
receipts derived only from the stored chunks and the validated checkpoint. It
never calls a model: the same input chunks, checkpoint, and target budget
produce the same rendered content and deterministic chunk id.

Receipts keep exact source pointers (chunk ids for tool/results and artifact
handles) so the model can restore archived evidence through the existing
``context_search``/``context_read`` and artifact tools instead of receiving a
lossy narrative rewrite. Repeated compactions merge prior structured receipts
and a compact working ledger (artifacts, targets, failures) rather than
summarizing a summary.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from machina.core.checkpoint import (
    CHECKPOINT_VERSION,
    render_checkpoint_lines,
    render_compaction_payload,
    validate_checkpoint,
)
from machina.core.models import ContextChunk
from machina.memory.redaction import redact_secrets

__all__ = [
    "MAX_RECEIPT_CHUNKS",
    "RECEIPTS_VERSION",
    "build_ledger",
    "build_receipt_chunk",
    "build_receipts",
    "render_checkpoint_lines",
    "render_compaction_payload",
    "render_ledger_lines",
    "render_receipt",
]

RECEIPTS_VERSION = 1

# Bounded extraction keeps a huge archive from turning one compaction into an
# unbounded scan; newest chunks are the ones nearest the live window.
MAX_RECEIPT_CHUNKS = 200
_MAX_RECEIPTS = 64
_RECEIPT_EXCERPT_CHARS = 220
_ARGS_MAX_CHARS = 180
_MAX_ARG_VALUE_CHARS = 90
_MAX_LEDGER_ARTIFACTS = 12
_MAX_LEDGER_TARGETS = 12
_MAX_LEDGER_FAILURES = 6
_MAX_LEDGER_OUTCOMES = 12
_MAX_LEDGER_NOTES = 12
_SUMMARY_NAMESPACE = uuid.UUID("0f6a6f2e-3e2f-5c43-9d8c-4b6f6c7f6f11")

_ARG_PRIORITY = (
    "path",
    "file_path",
    "file",
    "command",
    "cmd",
    "query",
    "pattern",
    "url",
    "skill",
    "agent",
    "provider",
    "model",
)

_FAILURE_STATUSES = ("error", "failed", "failure", "denied", "permission denied")
_DECISION_PREFIXES = ("decision", "decided", "plan:", "next:", "todo", "blocker", "constraint")

_WHITESPACE_RE = re.compile(r"\s+")


def _redact(text: str) -> str:
    try:
        return redact_secrets(text).text
    except Exception:
        return text


def _excerpt(value: Any, *, max_chars: int = _RECEIPT_EXCERPT_CHARS) -> str:
    """Collapse whitespace and bound an excerpt deterministically."""
    if value is None:
        return ""
    text = _WHITESPACE_RE.sub(" ", str(value)).strip()
    if len(text) <= max_chars:
        return _redact(text)
    if max_chars <= 8:
        return _redact(text[:max_chars])
    head = (max_chars * 2) // 3
    tail = max_chars - head - 3
    return _redact(f"{text[:head]}...{text[-tail:] if tail > 0 else ''}")


def _leading_excerpt(value: Any, *, max_chars: int = 110) -> str:
    """Bounded prefix excerpt, used for decision/memory ledger notes."""
    if value is None:
        return ""
    text = _WHITESPACE_RE.sub(" ", str(value)).strip()
    if len(text) <= max_chars:
        return _redact(text)
    return _redact(text[: max_chars - 3] + "...")


def _scalar_arg(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _WHITESPACE_RE.sub(" ", value).strip()
    if isinstance(value, (list, tuple)):
        parts = [_scalar_arg(item) for item in list(value)[:4]]
        return "[" + ",".join(part for part in parts if part) + "]"
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)


def _compact_args_and_target(args: Any) -> tuple[str, str]:
    """Render the useful deterministic subset of tool arguments plus a target."""
    if not isinstance(args, dict) or not args:
        return "", ""
    parts: list[str] = []
    target = ""
    for key in _ARG_PRIORITY:
        if key not in args:
            continue
        value = _excerpt(_scalar_arg(args[key]), max_chars=_MAX_ARG_VALUE_CHARS)
        if not value:
            continue
        part = f"{key}={value}"
        if len(", ".join([*parts, part])) > _ARGS_MAX_CHARS:
            continue
        parts.append(part)
        if not target:
            target = part
    if not parts:
        for key in sorted(args):
            value = args[key]
            if isinstance(value, (dict, list, tuple)):
                continue
            text = _excerpt(_scalar_arg(value), max_chars=_MAX_ARG_VALUE_CHARS)
            if not text:
                continue
            part = f"{key}={text}"
            if len(", ".join([*parts, part])) > _ARGS_MAX_CHARS:
                continue
            parts.append(part)
            if not target:
                target = part
    if not parts:
        try:
            raw = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            raw = str(args)
        text = _excerpt(raw, max_chars=_ARGS_MAX_CHARS)
        return text, text
    return ", ".join(parts), target


def _tool_status(payload: dict[str, Any]) -> str:
    status = payload.get("status")
    if isinstance(status, str) and status.strip():
        return _excerpt(status, max_chars=24)
    text = payload.get("result", payload.get("result_preview", ""))
    if isinstance(text, str):
        lowered = text.lstrip().lower()
        if lowered.startswith(("error:", "error ", "traceback", "denied", "permission denied")):
            return "error"
    return ""


def _receipt(
    kind: str,
    chunk_id: str,
    *,
    text: str = "",
    tool: str = "",
    args: str = "",
    target: str = "",
    status: str = "",
    artifact: str = "",
    agent: str = "",
    result_chunk_id: str = "",
) -> dict[str, str]:
    entry = {"kind": kind, "chunk_id": chunk_id}
    if text:
        entry["text"] = text
    if tool:
        entry["tool"] = tool
    if args:
        entry["args"] = args
    if target:
        entry["target"] = target
    if status:
        entry["status"] = status
    if artifact:
        entry["artifact"] = artifact
    if agent:
        entry["agent"] = agent
    if result_chunk_id:
        entry["result_chunk_id"] = result_chunk_id
    return entry


def _coerce_prior_receipt(raw: Any) -> dict[str, str] | None:
    """Validate a structured receipt carried forward by an earlier summary."""
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    chunk_id = raw.get("chunk_id")
    if not isinstance(kind, str) or not kind.strip():
        return None
    if not isinstance(chunk_id, str) or not chunk_id.strip():
        return None
    entry: dict[str, str] = {"kind": kind.strip(), "chunk_id": chunk_id.strip()}
    for field in (
        "text",
        "tool",
        "args",
        "target",
        "status",
        "artifact",
        "agent",
        "result_chunk_id",
    ):
        value = raw.get(field)
        if isinstance(value, str) and value.strip():
            entry[field] = value.strip()
    return entry


def _call_id(payload: dict[str, Any]) -> str:
    for key in ("call_id", "tool_call_id", "id"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    args = payload.get("args")
    if isinstance(args, dict):
        for key in ("call_id", "tool_call_id", "id"):
            value = args.get(key)
            if isinstance(value, str) and value:
                return value
    return ""


def _pair_tool_results(chunks: Sequence[ContextChunk]) -> dict[int, int]:
    """Map tool-call index -> result index for newest-first *chunks*.

    Explicit call IDs win. A result chunk with a tool name and no explicit ID
    pairs with the nearest older unpaired tool call of the same tool/session/
    agent. Delegated result chunks (``agent`` without ``tool``) never pair.
    """
    pairs: dict[int, int] = {}
    paired_results: set[int] = set()
    calls_by_id: dict[str, list[int]] = {}
    for index, chunk in enumerate(chunks):
        if chunk.chunk_type != "tool_call":
            continue
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        cid = _call_id(payload)
        if cid:
            calls_by_id.setdefault(cid, []).append(index)
    consumed_calls: set[int] = set()
    for index, chunk in enumerate(chunks):
        if chunk.chunk_type != "result":
            continue
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        if payload.get("agent") and not payload.get("tool"):
            continue
        cid = _call_id(payload)
        if not cid:
            continue
        for call_index in calls_by_id.get(cid, []):
            if call_index in consumed_calls:
                continue
            consumed_calls.add(call_index)
            pairs[call_index] = index
            paired_results.add(index)
            break
    for index, chunk in enumerate(chunks):
        if chunk.chunk_type != "result" or index in paired_results:
            continue
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        if payload.get("agent") and not payload.get("tool"):
            continue
        if _call_id(payload):
            continue
        tool_name = payload.get("tool")
        if not isinstance(tool_name, str) or not tool_name:
            continue
        for call_index in range(index + 1, len(chunks)):
            if call_index in consumed_calls:
                continue
            candidate = chunks[call_index]
            if candidate.chunk_type != "tool_call":
                continue
            if candidate.session_id != chunk.session_id or candidate.agent_id != chunk.agent_id:
                continue
            call_payload = candidate.payload if isinstance(candidate.payload, dict) else {}
            if call_payload.get("tool") != tool_name or _call_id(call_payload):
                continue
            consumed_calls.add(call_index)
            pairs[call_index] = index
            paired_results.add(index)
            break
    return pairs


def _result_text(payload: dict[str, Any]) -> str:
    result = payload.get("result", payload.get("content", ""))
    if isinstance(result, dict):
        return json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)
    if result is None:
        return ""
    return result if isinstance(result, str) else str(result)


def _tool_receipt(
    call_chunk: ContextChunk,
    result_chunk: ContextChunk | None = None,
) -> dict[str, str]:
    call_payload = call_chunk.payload if isinstance(call_chunk.payload, dict) else {}
    result_payload = (
        result_chunk.payload
        if result_chunk is not None and isinstance(result_chunk.payload, dict)
        else {}
    )
    tool = call_payload.get("tool") or result_payload.get("tool") or "unknown"
    args, target = _compact_args_and_target(call_payload.get("args"))
    text = ""
    if result_payload:
        text = _result_text(result_payload)
    if not text:
        text = call_payload.get("result") or call_payload.get("result_preview") or ""
    artifact = result_payload.get("artifact_handle") or call_payload.get("artifact_handle")
    status = _tool_status(result_payload or call_payload)
    if not status and result_payload:
        status = _tool_status(result_payload)
    return _receipt(
        "tool",
        str(call_chunk.id),
        tool=_excerpt(tool, max_chars=60),
        args=args,
        target=target,
        status=status,
        text=_excerpt(text),
        artifact=(artifact.strip() if isinstance(artifact, str) and artifact.strip() else ""),
        result_chunk_id=str(result_chunk.id) if result_chunk is not None else "",
    )


def _receipt_from_chunk(chunk: ContextChunk) -> list[dict[str, str]]:
    """Convert one stored chunk into zero or more deterministic receipts."""
    payload = chunk.payload if isinstance(chunk.payload, dict) else {}
    chunk_id = str(chunk.id)
    chunk_type = chunk.chunk_type

    if chunk_type == "compression_summary":
        prior = payload.get("receipts")
        if isinstance(prior, list):
            merged: list[dict[str, str]] = []
            for item in prior:
                coerced = _coerce_prior_receipt(item)
                if coerced is not None:
                    merged.append(coerced)
            if merged:
                return merged
        content = payload.get("content")
        if isinstance(content, str) and content.strip():
            return [_receipt("summary", chunk_id, text=_excerpt(content))]
        return []

    if chunk_type == "user_message":
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            return []
        return [_receipt("user", chunk_id, text=_excerpt(content))]

    if chunk_type == "assistant_message":
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            return []
        return [_receipt("assistant", chunk_id, text=_excerpt(content))]

    if chunk_type == "tool_call":
        return [_tool_receipt(chunk)]

    if chunk_type == "result":
        text = _excerpt(_result_text(payload))
        if not text:
            return []
        return [
            _receipt(
                "result",
                chunk_id,
                text=text,
                tool=(
                    _excerpt(payload.get("tool"), max_chars=60)
                    if isinstance(payload.get("tool"), str) and payload.get("tool").strip()
                    else ""
                ),
                status=_tool_status(payload),
                agent=(
                    _excerpt(payload.get("agent"), max_chars=60)
                    if isinstance(payload.get("agent"), str) and payload.get("agent").strip()
                    else ""
                ),
            )
        ]

    if chunk_type == "memory":
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            return []
        return [_receipt("memory", chunk_id, text=_excerpt(content))]

    if chunk_type == "system":
        content = payload.get("message", payload.get("content", ""))
        if not isinstance(content, str) or not content.strip():
            return []
        return [_receipt("system", chunk_id, text=_excerpt(content))]

    # Unknown chunk types still get a bounded deterministic receipt rather
    # than silently dropping content during compaction.
    if not payload:
        return []
    text = payload.get("content", payload.get("text", payload.get("result", "")))
    if not isinstance(text, str) or not text.strip():
        try:
            text = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(payload)
    return [_receipt(_excerpt(chunk_type, max_chars=40) or "chunk", chunk_id, text=_excerpt(text))]


def build_receipts(chunks: Sequence[Any]) -> list[dict[str, str]]:
    """Build oldest-to-newest receipts from newest-first chunks.

    Tool-call/result pairs are merged into one receipt with both chunk
    pointers. Prior structured receipts carried by an earlier summary are
    merged forward; legacy free-form summaries become one bounded ``summary``
    receipt. Duplicate ``(kind, chunk_id)`` entries are dropped.
    """
    ordered = list(chunks)[:MAX_RECEIPT_CHUNKS]
    pairs = _pair_tool_results(ordered)
    paired_results = set(pairs.values())
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for index in range(len(ordered) - 1, -1, -1):
        if index in paired_results:
            continue
        chunk = ordered[index]
        if index in pairs:
            entry = _tool_receipt(chunk, ordered[pairs[index]])
            entries = [entry]
        else:
            entries = _receipt_from_chunk(chunk)
        for entry in entries:
            key = (entry["kind"], entry["chunk_id"])
            if key in seen:
                continue
            seen.add(key)
            out.append(entry)
    if len(out) > _MAX_RECEIPTS:
        out = out[-_MAX_RECEIPTS:]
    return out


def _receipt_target(entry: dict[str, str]) -> str:
    target = entry.get("target", "").strip()
    if target:
        return target
    args = entry.get("args", "").strip()
    if "=" in args:
        return args.split(", ", 1)[0].strip()
    return ""


def build_ledger(
    receipts: Sequence[dict[str, str]],
    *,
    prior: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Derive the compact pinned working ledger from receipts + prior ledgers."""
    artifacts: dict[str, dict[str, str]] = {}
    targets: list[str] = []
    failures: list[dict[str, str]] = []
    outcomes: list[dict[str, str]] = []
    notes: list[dict[str, str]] = []
    tool_count = 0

    def add_target(value: str) -> None:
        value = value.strip()
        if value and value not in targets:
            targets.append(value)

    def add_outcome(entry: dict[str, str]) -> None:
        if entry not in outcomes:
            outcomes.append(entry)

    def add_note(entry: dict[str, str]) -> None:
        if entry not in notes:
            notes.append(entry)

    for raw in prior:
        if not isinstance(raw, dict):
            continue
        for item in raw.get("artifacts", []) if isinstance(raw.get("artifacts"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("artifact"), str):
                artifact = item["artifact"].strip()
                if artifact:
                    artifacts[artifact] = {
                        "artifact": artifact,
                        "tool": str(item.get("tool", "")),
                        "chunk_id": str(item.get("chunk_id", "")),
                    }
        for target in raw.get("targets", []) if isinstance(raw.get("targets"), list) else []:
            if isinstance(target, str):
                add_target(target)
        for item in raw.get("failures", []) if isinstance(raw.get("failures"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("tool"), str):
                failures.append(
                    {
                        "tool": item["tool"],
                        "status": str(item.get("status", "")),
                        "text": str(item.get("text", "")),
                        "chunk_id": str(item.get("chunk_id", "")),
                    }
                )
        for item in raw.get("outcomes", []) if isinstance(raw.get("outcomes"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("tool"), str):
                add_outcome(
                    {
                        "tool": item["tool"],
                        "status": str(item.get("status", "")),
                        "text": str(item.get("text", "")),
                        "chunk_id": str(item.get("chunk_id", "")),
                    }
                )
        for item in raw.get("notes", []) if isinstance(raw.get("notes"), list) else []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                add_note(
                    {
                        "text": str(item.get("text", "")),
                        "chunk_id": str(item.get("chunk_id", "")),
                    }
                )

    for entry in receipts:
        kind = entry.get("kind", "")
        if kind == "memory":
            add_note(
                {
                    "text": _leading_excerpt(entry.get("text", ""), max_chars=110),
                    "chunk_id": entry.get("chunk_id", ""),
                }
            )
            continue
        if kind == "assistant":
            text = entry.get("text", "")
            stripped = text.strip().lower()
            if stripped.startswith(_DECISION_PREFIXES):
                add_note(
                    {
                        "text": _leading_excerpt(text, max_chars=110),
                        "chunk_id": entry.get("chunk_id", ""),
                    }
                )
            continue
        if kind not in ("tool", "result"):
            continue
        tool_count += 1
        pointer = entry.get("result_chunk_id") or entry.get("chunk_id", "")
        tool = entry.get("tool", "") or kind
        artifact = entry.get("artifact", "")
        if artifact:
            artifacts[artifact] = {
                "artifact": artifact,
                "tool": tool,
                "chunk_id": pointer,
            }
        target = _receipt_target(entry)
        if target:
            add_target(target)
        status = entry.get("status", "").strip().lower()
        if status in _FAILURE_STATUSES:
            failure = {
                "tool": tool,
                "status": status,
                "text": _excerpt(entry.get("text", ""), max_chars=90),
                "chunk_id": pointer,
            }
            if failure not in failures:
                failures.append(failure)
        elif entry.get("text", "").strip():
            add_outcome(
                {
                    "tool": tool,
                    "status": status or "ok",
                    "text": _excerpt(entry.get("text", ""), max_chars=90),
                    "chunk_id": pointer,
                }
            )

    artifact_list = list(artifacts.values())[-_MAX_LEDGER_ARTIFACTS:]
    target_list = targets[-_MAX_LEDGER_TARGETS:]
    failure_list = failures[-_MAX_LEDGER_FAILURES:]
    outcome_list = outcomes[-_MAX_LEDGER_OUTCOMES:]
    note_list = notes[-_MAX_LEDGER_NOTES:]
    ledger: dict[str, Any] = {}
    if artifact_list:
        ledger["artifacts"] = artifact_list
    if target_list:
        ledger["targets"] = target_list
    if failure_list:
        ledger["failures"] = failure_list
    if outcome_list:
        ledger["outcomes"] = outcome_list
    if note_list:
        ledger["notes"] = note_list
    if tool_count:
        ledger["tool_count"] = tool_count
    return ledger


def _prior_ledgers(chunks: Sequence[ContextChunk]) -> list[dict[str, Any]]:
    """Collect prior ledger payloads oldest-first from newest-first chunks."""
    out: list[dict[str, Any]] = []
    for chunk in reversed(list(chunks)):
        if chunk.chunk_type != "compression_summary":
            continue
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        ledger = payload.get("ledger")
        if isinstance(ledger, dict):
            out.append(ledger)
    return out


def _prior_receipt_keys(chunks: Sequence[ContextChunk]) -> list[tuple[str, str]]:
    """Return structured receipt keys carried by prior summaries, oldest-first."""
    keys: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for chunk in reversed(list(chunks)):
        if chunk.chunk_type != "compression_summary":
            continue
        payload = chunk.payload if isinstance(chunk.payload, dict) else {}
        prior = payload.get("receipts")
        if not isinstance(prior, list):
            continue
        for item in prior:
            coerced = _coerce_prior_receipt(item)
            if coerced is None:
                continue
            key = (coerced["kind"], coerced["chunk_id"])
            if key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def render_ledger_lines(
    ledger: dict[str, Any],
    *,
    covered_by: Sequence[dict[str, str]] = (),
) -> list[str]:
    """Render uncovered pinned ledger entries compactly.

    Entries already visible in selected receipt lines are omitted from the
    rendered block to avoid duplication; the structured ledger payload still
    carries the full set for folding and later selections. Any entry whose
    receipt fell outside the budget is rendered here so its state survives.
    """
    covered = list(covered_by)
    covered_artifacts = {entry.get("artifact", "") for entry in covered if entry.get("artifact")}
    covered_targets = {
        _receipt_target(entry)
        for entry in covered
        if entry.get("kind") in ("tool", "result") and _receipt_target(entry)
    }
    covered_pointers = {
        entry.get("result_chunk_id") or entry.get("chunk_id", "") for entry in covered
    }
    covered_note_ids = {
        entry.get("chunk_id", "")
        for entry in covered
        if entry.get("kind") in ("memory", "assistant")
    }

    lines: list[str] = []
    artifacts = ledger.get("artifacts")
    if isinstance(artifacts, list) and artifacts:
        parts = []
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            artifact = str(item.get("artifact", "")).strip()
            if not artifact or artifact in covered_artifacts:
                continue
            tool = str(item.get("tool", "")).strip()
            parts.append(f"{artifact} ({tool})" if tool else artifact)
        if parts:
            lines.append("- artifacts: " + "; ".join(parts))
    targets = ledger.get("targets")
    if isinstance(targets, list) and targets:
        clean = [
            str(target).strip()
            for target in targets
            if str(target).strip() and str(target).strip() not in covered_targets
        ]
        if clean:
            lines.append("- targets: " + "; ".join(clean))
    failures = ledger.get("failures")
    if isinstance(failures, list) and failures:
        parts = []
        for item in failures:
            if not isinstance(item, dict):
                continue
            pointer = str(item.get("chunk_id", "")).strip()
            if pointer and pointer in covered_pointers:
                continue
            tool = str(item.get("tool", "")).strip() or "tool"
            status = str(item.get("status", "")).strip() or "failed"
            text = str(item.get("text", "")).strip()
            detail = f": {text}" if text else ""
            parts.append(f"{tool} -> {status}{detail}" + (f" [chunk {pointer}]" if pointer else ""))
        if parts:
            lines.append("- failures: " + "; ".join(parts))
    outcomes = ledger.get("outcomes")
    if isinstance(outcomes, list) and outcomes:
        parts = []
        for item in outcomes:
            if not isinstance(item, dict):
                continue
            pointer = str(item.get("chunk_id", "")).strip()
            if pointer and pointer in covered_pointers:
                continue
            tool = str(item.get("tool", "")).strip() or "tool"
            status = str(item.get("status", "")).strip() or "ok"
            text = str(item.get("text", "")).strip()
            if not text:
                continue
            parts.append(f"{tool} -> {status}: {text}")
        if parts:
            lines.append("- outcomes: " + "; ".join(parts))
    notes = ledger.get("notes")
    if isinstance(notes, list) and notes:
        parts = []
        for item in notes:
            if not isinstance(item, dict):
                continue
            pointer = str(item.get("chunk_id", "")).strip()
            if pointer and pointer in covered_note_ids:
                continue
            text = str(item.get("text", "")).strip()
            if text:
                parts.append(text)
        if parts:
            lines.append("- notes: " + "; ".join(parts))
    return lines


def render_receipt(entry: dict[str, str]) -> str:
    """Render one receipt as a compact deterministic line."""
    kind = entry.get("kind", "")
    chunk_id = entry.get("chunk_id", "")
    text = entry.get("text", "").strip()
    if kind == "user":
        return f"- user: {text}"
    if kind == "assistant":
        return f"- assistant: {text}"
    if kind == "tool":
        tool = entry.get("tool", "unknown")
        args = entry.get("args", "")
        call = f"{tool}({args})" if args else tool
        status = entry.get("status", "")
        outcome = f" -> {status}" if status else ""
        body = f": {text}" if text else ""
        artifact = entry.get("artifact", "")
        artifact_text = f" artifact={artifact}" if artifact else ""
        pointer_id = entry.get("result_chunk_id") or chunk_id
        pointer = f" [chunk {pointer_id}]" if pointer_id else ""
        return f"- tool {call}{outcome}{body}{artifact_text}{pointer}"
    if kind == "result":
        agent = entry.get("agent", "")
        label = f"result[{agent}]" if agent else "result"
        tool = entry.get("tool", "")
        tool_text = f" {tool}" if tool else ""
        status = entry.get("status", "")
        status_text = f" {status}" if status else ""
        pointer = f" [chunk {chunk_id}]" if chunk_id else ""
        return f"- {label}{tool_text}{status_text}: {text}{pointer}"
    if kind == "memory":
        return f"- memory: {text}"
    if kind == "system":
        return f"- system: {text}"
    if kind == "summary":
        pointer = f" [chunk {chunk_id}]" if chunk_id else ""
        return f"- prior summary: {text}{pointer}"
    return f"- {kind}: {text}"


def _summary_digest(
    session_id: uuid.UUID,
    agent_id: str,
    source_ids: Sequence[uuid.UUID],
    content: str,
    checkpoint: dict[str, Any] | None,
) -> str:
    payload = {
        "session_id": str(session_id),
        "agent_id": agent_id,
        "source_ids": [str(item) for item in source_ids],
        "content": content,
        "checkpoint": checkpoint,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(encoded.encode("utf-8", "replace")).hexdigest()


def build_receipt_chunk(
    chunks: Sequence[ContextChunk],
    session_id: uuid.UUID,
    agent_id: str,
    *,
    count_tokens: Callable[[str], int],
    checkpoint: dict[str, Any] | None = None,
    target_tokens: int = 0,
    original_tokens: int | None = None,
) -> ContextChunk | None:
    """Build the single deterministic ``compression_summary`` receipt chunk.

    ``count_tokens`` is injected so this module stays free of a cycle back to
    the prompt assembler. Returns ``None`` when no receipt and no checkpoint
    can be produced.
    """
    validated = validate_checkpoint(checkpoint) if checkpoint is not None else None
    receipts = build_receipts(chunks)
    prior_ledgers = _prior_ledgers(chunks)
    ledger = build_ledger(receipts, prior=prior_ledgers)
    if not receipts and validated is None and not ledger:
        return None

    header = "Receipts (oldest -> newest):"
    # target_ratio bounds the replacement of the old chunks; the validated
    # checkpoint remains the always-on anchor rendered beside the receipts.
    budget = max(0, int(target_tokens)) if target_tokens > 0 else 0

    def assemble(entries: Sequence[dict[str, str]]) -> str:
        parts: list[str] = []
        dropped_ledger = render_ledger_lines(ledger, covered_by=entries)
        if dropped_ledger:
            parts.append("Ledger:\n" + "\n".join(dropped_ledger))
        if entries:
            parts.append(header + "\n" + "\n".join(render_receipt(entry) for entry in entries))
        return "\n".join(parts)

    prior_keys = set(_prior_receipt_keys(chunks))
    full_ledger_lines = render_ledger_lines(ledger, covered_by=())
    full_ledger_text = "Ledger:\n" + "\n".join(full_ledger_lines) if full_ledger_lines else ""
    pinned_tokens = count_tokens(full_ledger_text) if full_ledger_text else 0
    picked_indices: set[int] = set()
    remaining = budget - pinned_tokens
    if remaining > 0 and receipts:
        remaining -= count_tokens(header)
        for index, entry in enumerate(receipts):
            key = (entry["kind"], entry["chunk_id"])
            if key not in prior_keys:
                continue
            line = render_receipt(entry)
            cost = count_tokens(line) + 1
            if cost > remaining:
                continue
            picked_indices.add(index)
            remaining -= cost
            if len(picked_indices) >= _MAX_RECEIPTS:
                break
        if len(picked_indices) < _MAX_RECEIPTS:
            for index in range(len(receipts) - 1, -1, -1):
                if index in picked_indices:
                    continue
                entry = receipts[index]
                key = (entry["kind"], entry["chunk_id"])
                if key in prior_keys:
                    continue
                line = render_receipt(entry)
                cost = count_tokens(line) + 1
                if cost > remaining:
                    continue
                picked_indices.add(index)
                remaining -= cost
                if len(picked_indices) >= _MAX_RECEIPTS:
                    break
    selected = [receipts[index] for index in sorted(picked_indices)]
    content = assemble(selected)
    if not content and receipts and validated is None:
        # Tiny context/budget: keep the newest receipt line so compaction
        # still makes progress instead of becoming a no-op.
        selected = [receipts[-1]]
        content = header + "\n" + render_receipt(selected[0])
    if not content and validated is None:
        return None

    payload: dict[str, Any] = {
        "content": content,
        "original_count": len(chunks),
        "original_tokens": (
            original_tokens if original_tokens is not None else sum(c.token_count for c in chunks)
        ),
        "compaction_mode": "receipts",
        "receipts_version": RECEIPTS_VERSION,
        "receipts": selected,
    }
    if ledger:
        payload["ledger"] = ledger
    if validated is not None:
        payload["checkpoint"] = validated
        payload["checkpoint_version"] = CHECKPOINT_VERSION

    digest = _summary_digest(
        session_id,
        agent_id,
        [c.id for c in chunks],
        content,
        validated,
    )
    stamps = [c.created_at for c in chunks if c.created_at is not None]
    created_at = max(stamps) if stamps else None
    content_text = render_compaction_payload(payload)
    kwargs = {"created_at": created_at} if created_at is not None else {}
    return ContextChunk(
        id=uuid.uuid5(_SUMMARY_NAMESPACE, digest),
        session_id=session_id,
        agent_id=agent_id,
        chunk_type="compression_summary",
        payload=payload,
        token_count=count_tokens(content_text),
        **kwargs,
    )
