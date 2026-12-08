"""Shared presentation helpers for the gateway and HTTP API."""

from __future__ import annotations

import base64
from typing import Any

from machina.core.models import ContextChunk, Session
from machina.core.provider.aliases import canonical_provider
from machina.core.transcript import TranscriptProjector, is_internal_worker_report


def json_safe_payload(value: Any) -> Any:
    """Preserve MessagePack binary values in JSON-RPC responses."""
    if isinstance(value, bytes):
        return {"$base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, dict):
        return {str(key): json_safe_payload(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe_payload(item) for item in value]
    return value


def session_to_dict(session: Session, *, resident: bool = False) -> dict[str, Any]:
    return {
        "id": str(session.id),
        "title": session.title or "",
        "model": session.model or "",
        "provider": canonical_provider(session.provider),
        "status": session.status,
        # Maki's profile chat lives in the notch, not the Harness session
        # list. The UI hides resident/child/archived rows by default and
        # reveals them only through its explicit debug toggle.
        **({"isResident": True} if resident else {}),
        "lastActivity": session.last_activity.isoformat() if session.last_activity else None,
        # Additive orchestration link: delegated child sessions carry the
        # session that spawned them; root sessions carry null. The UI uses it
        # to build the agent tab strip (parent family grouping).
        "parentSessionId": (
            None
            if getattr(session, "is_fork", False)
            else (
                str(session.parent_session_id)
                if getattr(session, "parent_session_id", None)
                else None
            )
        ),
        "isFork": bool(getattr(session, "is_fork", False)),
        **(
            {"workspaceRoot": session.state["desktop_workspace_root"]}
            if isinstance(getattr(session, "state", None), dict)
            and isinstance(session.state.get("desktop_workspace_root"), str)
            else {}
        ),
        **(
            {"harnessPlatform": session.state["harness_platform"]}
            if isinstance(getattr(session, "state", None), dict)
            and isinstance(session.state.get("harness_platform"), str)
            else {}
        ),
    }


def history_from_chunks(chunks: list[ContextChunk]) -> list[dict[str, Any]]:
    """Turn stored context chunks (newest first) into a chronological transcript."""
    projector = TranscriptProjector()
    history: list[dict[str, Any]] = []
    for chunk in reversed(chunks):
        turn = projector.chunk(chunk)
        if turn is None:
            continue
        content = turn.render_content()
        internal = is_internal_worker_report(chunk.chunk_type, content)
        entry: dict[str, Any] = {
            "role": "system" if internal else turn.role,
            "content": content,
        }
        if internal:
            entry["internal"] = True
        if turn.tool is not None:
            entry["tool"] = turn.tool.name
        history.append(entry)
    return history


def chunk_preview(chunk: ContextChunk) -> str:
    payload = chunk.payload
    for key in ("content", "text", "result_preview"):
        if payload.get(key):
            return str(payload[key])[:200]
    if payload.get("tool"):
        return f"{payload['tool']}({payload.get('args', {})})"[:200]
    return str(payload)[:200]


def context_chunk_to_dict(chunk: ContextChunk, *, include_id: bool = False) -> dict[str, Any]:
    """Serialize one context chunk for a read-only preview.

    The gateway omits the internal chunk id; the REST route keeps it. The
    preview is always redacted before it leaves the process (AH-002).
    """
    from machina.memory.redaction import redact_secrets

    serialized = {
        "type": chunk.chunk_type,
        "agent": chunk.agent_id,
        "tokens": chunk.token_count,
        "createdAt": chunk.created_at.isoformat() if chunk.created_at else None,
        "preview": redact_secrets(chunk_preview(chunk)).text,
    }
    if include_id:
        return {"id": str(chunk.id), **serialized}
    return serialized
