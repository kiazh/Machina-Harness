"""Translate existing gateway stream events into the canonical envelope.

This is the first adapter over the canonical contract. Transports may keep
their wire framing during migration; domain event identity is shared.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from machina.platform.contract import event_envelope


def from_gateway_event(
    event: Mapping[str, Any],
    *,
    session_id: str,
    turn_id: str,
    seq: int,
) -> dict[str, Any] | None:
    """Return the canonical event, or None when the event is presentation-only."""
    kind = str(event.get("type") or "")
    if kind == "message.start":
        return event_envelope("session.execution.started", session_id, seq=seq, turn_id=turn_id)
    if kind == "text":
        return event_envelope(
            "session.text.delta",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={"text": str(event.get("content") or "")},
        )
    if kind == "tool_call":
        return event_envelope(
            "session.tool.called",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={
                "id": str(event.get("id") or ""),
                "name": str(event.get("tool") or ""),
                "args": event.get("args") or {},
            },
        )
    if kind == "tool_result":
        failed = bool(event.get("isError"))
        return event_envelope(
            "session.tool.failed" if failed else "session.tool.success",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={
                "id": str(event.get("id") or ""),
                "name": str(event.get("tool") or ""),
                "result": event.get("result"),
                "isError": failed,
            },
        )
    if kind == "token_usage":
        return event_envelope(
            "session.usage.recorded",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={"tokens": int(event.get("tokens") or 0)},
        )
    if kind == "needs_approval":
        return event_envelope(
            "permission.asked",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={
                "requestId": str(event.get("requestId") or ""),
                "operation": str(event.get("operation") or ""),
                "proposal": event.get("proposal") or {},
            },
        )
    if kind == "done":
        cancelled = bool(event.get("cancelled"))
        return event_envelope(
            "session.execution.interrupted" if cancelled else "session.execution.succeeded",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={
                "text": str(event.get("content") or ""),
                "tokens": int(event.get("tokens") or 0),
                "iterations": int(event.get("iterations") or 0),
                "toolCalls": int(event.get("toolCalls") or 0),
                "cancelled": cancelled,
            },
        )
    if kind in {"error", "turn.ownership_lost"}:
        return event_envelope(
            "session.execution.failed" if kind == "error" else "session.execution.interrupted",
            session_id,
            seq=seq,
            turn_id=turn_id,
            data={"message": str(event.get("message") or "")},
        )
    return None
