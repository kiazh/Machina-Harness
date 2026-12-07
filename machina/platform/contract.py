"""Canonical platform contract: versioned resources, events, and errors.

Every surface (HTTP, JSON-RPC, MCP, ACP, SSE, SDK) is expected to adapt to
these shapes. The event vocabulary is not redefined here: it is the live
protocol schema in ``machina/protocol/events.json`` that SSE already emits and
the UI already consumes. Transport-specific envelopes stay at the edge; domain
data does not fork per transport.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from machina.protocol import PROTOCOL_VERSION, SCHEMA

CONTRACT_VERSION = "1.0"
EVENT_CONTRACT_VERSION = PROTOCOL_VERSION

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

#: The canonical event vocabulary is the live protocol schema. Keeping one
#: source means `platform.contract` can never advertise event names the SSE
#: stream does not emit or the clients cannot parse.
EVENT_TYPES = frozenset(SCHEMA["events"])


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
