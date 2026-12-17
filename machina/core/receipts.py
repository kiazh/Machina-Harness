"""Deterministic receipt-backed context compaction.

The receipts path replaces older conversation chunks with compact, typed
receipts derived only from the stored chunks and the validated checkpoint. It
never calls a model: the same input chunks, checkpoint, and target budget
produce the same rendered content and deterministic chunk id.

Receipts keep exact source pointers (chunk ids for tool/results and artifact
handles) so the model can restore archived evidence through the existing
``context_search``/``context_read`` and artifact tools instead of receiving a
lossy narrative rewrite. Repeated compactions merge prior structured receipts
rather than summarizing a summary.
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
    "build_receipt_chunk",
    "build_receipts",
    "render_compaction_payload",
    "render_checkpoint_lines",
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


def _compact_args(args: Any) -> str:
    """Render the useful, deterministic subset of tool arguments."""
    if not isinstance(args, dict) or not args:
        return ""
    parts: list[str] = []
    used: set[str] = set()
    for key in _ARG_PRIORITY:
        if key not in args:
            continue
        value = _excerpt(_scalar_arg(args[key]), max_chars=_MAX_ARG_VALUE_CHARS)
        if not value:
            continue
        part = f"{key}={value}"
        if len(", ".join([*parts, part])) > _ARGS_MAX_CHARS:
            break
        parts.append(part)
        used.add(key)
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
                break
            parts.append(part)
            used.add(key)
    if not parts:
        try:
            raw = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            raw = str(args)
        return _excerpt(raw, max_chars=_ARGS_MAX_CHARS)
    return ", ".join(parts)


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
    status: str = "",
    artifact: str = "",
    agent: str = "",
) -> dict[str, str]:
    entry = {"kind": kind, "chunk_id": chunk_id}
    if text:
        entry["text"] = text
    if tool:
        entry["tool"] = tool
    if args:
        entry["args"] = args
    if status:
        entry["status"] = status
    if artifact:
        entry["artifact"] = artifact
    if agent:
        entry["agent"] = agent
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
    for field in ("text", "tool", "args", "status", "artifact", "agent"):
        value = raw.get(field)
        if isinstance(value, str) and value.strip():
            entry[field] = value
    return entry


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
        tool = payload.get("tool")
        tool_name = tool if isinstance(tool, str) and tool.strip() else "unknown"
        result = payload.get("result")
        if not isinstance(result, str) or not result.strip():
            result = payload.get("result_preview", "")
        artifact = payload.get("artifact_handle")
        return [
            _receipt(
                "tool",
                chunk_id,
                tool=_excerpt(tool_name, max_chars=60),
                args=_compact_args(payload.get("args")),
                status=_tool_status(payload),
                text=_excerpt(result),
                artifact=(
                    artifact.strip() if isinstance(artifact, str) and artifact.strip() else ""
                ),
            )
        ]

    if chunk_type == "result":
        result = payload.get("result", payload.get("content", ""))
        agent = payload.get("agent")
        tool = payload.get("tool")
        if isinstance(result, dict):
            result = json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)
        elif not isinstance(result, str):
            result = "" if result is None else str(result)
        text = _excerpt(result)
        if not text:
            return []
        return [
            _receipt(
                "result",
                chunk_id,
                text=text,
                tool=(
                    _excerpt(tool, max_chars=60) if isinstance(tool, str) and tool.strip() else ""
                ),
                status=_tool_status(payload),
                agent=(
                    _excerpt(agent, max_chars=60)
                    if isinstance(agent, str) and agent.strip()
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

    Prior structured receipts carried by an earlier receipt summary are
    merged forward; legacy free-form summaries become one bounded ``summary``
    receipt. Duplicate ``(kind, chunk_id)`` entries are dropped.
    """
    ordered = list(chunks)[:MAX_RECEIPT_CHUNKS]
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for chunk in reversed(ordered):
        for entry in _receipt_from_chunk(chunk):
            key = (entry["kind"], entry["chunk_id"])
            if key in seen:
                continue
            seen.add(key)
            out.append(entry)
    if len(out) > _MAX_RECEIPTS:
        out = out[-_MAX_RECEIPTS:]
    return out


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
        pointer = f" [chunk {chunk_id}]" if chunk_id else ""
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
    can be produced, so the caller can fall back to the truncation ladder.
    """
    validated = validate_checkpoint(checkpoint) if checkpoint is not None else None
    receipts = build_receipts(chunks)
    if not receipts and validated is None:
        return None

    header = "Receipts (oldest -> newest):"
    # Match the existing deterministic path: target_ratio bounds the
    # replacement of the old chunks, while the validated checkpoint is the
    # always-on anchor rendered beside it (never silently dropped for size).
    budget = max(0, int(target_tokens)) if target_tokens > 0 else 0
    available = budget - (count_tokens(header) if receipts else 0)

    selected: list[dict[str, str]] = []
    used = 0
    if available > 0:
        for entry in reversed(receipts):
            line = render_receipt(entry)
            cost = count_tokens(line) + 1
            if used + cost > available:
                continue
            selected.append(entry)
            used += cost
            if len(selected) >= _MAX_RECEIPTS:
                break
    selected.reverse()
    content = ""
    if selected:
        content = header + "\n" + "\n".join(render_receipt(entry) for entry in selected)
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
