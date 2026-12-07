"""Canonical platform contract: versioned resources, events, and errors.

Every surface (HTTP, JSON-RPC, MCP, ACP, SSE, SDK) is expected to adapt to
these shapes. Transport-specific envelopes stay at the edge; domain data does
not fork per transport.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

CONTRACT_VERSION = "1.0"

RESOURCE_KINDS = frozenset(
    {
        "agent",
        "approval",
        "artifact",
        "event",
        "grant",
        "job",
        "memory",
        "message",
        "model",
        "permission",
        "plugin",
        "provider",
        "session",
        "skill",
        "tool",
        "turn",
        "workspace",
    }
)

#: Core operations every client may rely on. Domain-specific additions are
#: versioned separately; transports may expose more, never less.
CORE_OPERATIONS = frozenset(
    {
        "agent.get",
        "agent.list",
        "approval.get",
        "approval.list",
        "approval.reply",
        "artifact.get",
        "artifact.list",
        "config.get",
        "config.set",
        "model.list",
        "permission.evaluate",
        "plugin.list",
        "provider.list",
        "session.create",
        "session.get",
        "session.list",
        "session.prompt",
        "session.interrupt",
        "session.compact",
        "session.delete",
        "skill.list",
        "tool.list",
        "workspace.get",
    }
)

EVENT_TYPES = frozenset(
    {
        "permission.asked",
        "permission.replied",
        "plugin.updated",
        "session.created",
        "session.deleted",
        "session.idle",
        "session.compaction.ended",
        "session.compaction.failed",
        "session.compaction.started",
        "session.execution.failed",
        "session.execution.interrupted",
        "session.execution.started",
        "session.execution.succeeded",
        "session.text.delta",
        "session.text.ended",
        "session.text.started",
        "session.tool.called",
        "session.tool.failed",
        "session.tool.progress",
        "session.tool.success",
        "session.usage.recorded",
    }
)


class ContractError(ValueError):
    """A payload does not match the canonical platform contract."""


def canonical_operation(name: str) -> str:
    value = str(name or "").strip()
    if not value:
        raise ContractError("operation name is required")
    return value


def is_core_operation(name: str) -> bool:
    return canonical_operation(name) in CORE_OPERATIONS


@dataclass(frozen=True)
class ErrorBody:
    code: str
    message: str
    retryable: bool = False
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
                "details": dict(self.details),
            }
        }


@dataclass(frozen=True)
class EventEnvelope:
    """One durable or live session event."""

    type: str
    session_id: str
    seq: int
    data: Mapping[str, Any] = field(default_factory=dict)
    turn_id: str = ""
    event_id: str = ""
    version: str = CONTRACT_VERSION
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_wire(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "id": self.event_id,
            "type": self.type,
            "sessionId": self.session_id,
            "turnId": self.turn_id,
            "seq": self.seq,
            "createdAt": self.created_at,
            "data": dict(self.data),
        }


def validate_event(event: Mapping[str, Any]) -> None:
    """Reject events a client cannot safely handle."""
    if not isinstance(event, Mapping):
        raise ContractError("event must be an object")
    if str(event.get("version") or "") != CONTRACT_VERSION:
        raise ContractError(f"event version must be {CONTRACT_VERSION}")
    if str(event.get("type") or "") not in EVENT_TYPES:
        raise ContractError(f"unknown event type: {event.get('type')!r}")
    if not str(event.get("sessionId") or "").strip():
        raise ContractError("event sessionId is required")
    if not isinstance(event.get("seq"), int) or int(event["seq"]) < 1:
        raise ContractError("event seq must be a positive integer")
    if not isinstance(event.get("data", {}), Mapping):
        raise ContractError("event data must be an object")


def event_envelope(
    event_type: str,
    session_id: str,
    *,
    seq: int,
    data: Mapping[str, Any] | None = None,
    turn_id: str = "",
    event_id: str = "",
    created_at: str | None = None,
) -> dict[str, Any]:
    envelope = EventEnvelope(
        type=event_type,
        session_id=session_id,
        seq=seq,
        data=dict(data or {}),
        turn_id=turn_id,
        event_id=event_id,
        created_at=created_at or datetime.now(UTC).isoformat(),
    )
    wire = envelope.to_wire()
    validate_event(wire)
    return wire
