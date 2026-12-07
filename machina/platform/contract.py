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

#: Canonical public operation -> live gateway method. Every entry is a real
#: callable operation; anything not here is listed in ``PLANNED_OPERATIONS``
#: instead of being advertised as core. Clients may call either name; the
#: gateway resolves canonical names at the dispatch boundary.
CORE_OPERATION_METHODS: dict[str, str] = {
    "agent.get": "agents.get",
    "agent.list": "agents.list",
    "approval.get": "approvals.get",
    "approval.list": "approvals.list",
    "approval.reply": "approvals.resolve",
    "artifact.get": "artifacts.get",
    "artifact.list": "artifacts.list",
    "config.get": "config.get",
    "config.set": "config.set",
    "model.list": "models.list",
    "permission.evaluate": "permissions.evaluate",
    "plugin.list": "platform.plugins",
    "provider.list": "providers.list",
    "session.create": "session.create",
    "session.delete": "session.delete",
    "session.get": "session.get",
    "session.interrupt": "prompt.cancel",
    "session.list": "session.list",
    "session.prompt": "prompt.submit",
    "session.compact": "context.compress",
    "skill.list": "skills.list",
    "tool.list": "tools.list",
    "workspace.get": "workspace.get",
}

#: Core operations every client may rely on. This is exactly the set that
#: resolves to a live gateway method; the contract cannot advertise a call
#: that returns METHOD_NOT_FOUND.
CORE_OPERATIONS = frozenset(CORE_OPERATION_METHODS)

#: Canonical operations that are designed but not yet callable. They are
#: reported separately so clients can plan without mistaking them for live.
PLANNED_OPERATIONS = frozenset()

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


def is_planned_operation(name: str) -> bool:
    return canonical_operation(name) in PLANNED_OPERATIONS


def resolve_operation(name: str) -> str:
    """Resolve a canonical operation name to its live gateway method.

    Unknown names pass through unchanged so transport-native methods keep
    working and an actual typo still fails with METHOD_NOT_FOUND.
    """
    value = canonical_operation(name)
    return CORE_OPERATION_METHODS.get(value, value)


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
