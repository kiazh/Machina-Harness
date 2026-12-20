"""Canonical platform contract: versioned resources, events, and errors.

Every surface (HTTP, JSON-RPC, MCP, ACP, SSE, SDK) is expected to adapt to
these shapes. The event vocabulary is not redefined here: it is the live
protocol schema in ``machina/protocol/events.json`` that SSE already emits and
the UI already consumes. Transport-specific envelopes stay at the edge; domain
data does not fork per transport.
"""

from __future__ import annotations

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
        "acp_session",
        "fleet",
        "ship",
        "team",
        "trigger",
        "worktree",
    }
)

#: Canonical public operation -> live gateway method. Every entry is a real,
#: callable operation. Clients may call either name; the gateway resolves
#: canonical names at the dispatch boundary.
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
    "acp.approval.resolve": "acp.resolvePermission",
    "acp.cancel": "acp.cancel",
    "acp.close": "acp.close",
    "acp.connect": "acp.connect",
    "acp.discover": "acp.discover",
    "acp.prompt": "acp.prompt.start",
    "fleet.overview": "fleet.overview",
    "ship.execute": "ship.execute",
    "ship.plan": "ship.plan",
    "team.me": "team.me",
    "trigger.approve": "triggers.approve",
    "trigger.list": "triggers.list",
    "trigger.reject": "triggers.reject",
    "worktree.list": "worktrees.list",
}

#: Core operations every client may rely on. This is exactly the set that
#: resolves to a live gateway method; the contract cannot advertise a call
#: that returns METHOD_NOT_FOUND.
CORE_OPERATIONS = frozenset(CORE_OPERATION_METHODS)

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


def resolve_operation(name: str) -> str:
    """Resolve a canonical operation name to its live gateway method.

    Unknown names pass through unchanged so transport-native methods keep
    working and an actual typo still fails with METHOD_NOT_FOUND.
    """
    value = canonical_operation(name)
    return CORE_OPERATION_METHODS.get(value, value)
