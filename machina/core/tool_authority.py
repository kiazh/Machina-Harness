"""Compose and publish the authority overlay for one tool call.

LP-08/R-02: inherited authority (``max_mode``, tools) is preserved and
intersected with this agent's definition. The authority belongs to the host,
not to the executor; the run object carries the composed overlay and the
ContextVar reset token back to the caller.
"""

from __future__ import annotations

from typing import Any, Protocol

__all__ = ["publish_authority"]


class AuthorityRun(Protocol):
    tool_name: str
    merged: dict[str, Any]
    authority_token: Any


def publish_authority(agent: Any, run: AuthorityRun) -> None:
    """Compose this agent's authority overlay and publish it for children."""
    from machina.core.agent_factory import check_mode_cap, merge_authority
    from machina.core.agent_factory import parent_authority_var as _pav

    inherited = dict(getattr(agent, "_authority", {}) or {})
    ambient = _pav.get() or {}
    if ambient.get("max_mode") is not None:
        check_mode_cap(inherited, ambient["max_mode"])
    merged = merge_authority(inherited, ambient)
    parent_tools = merged.get("tools")
    tool_limit = agent.allowed_tools
    if run.tool_name == "delegate" and getattr(agent, "resident_coordinator", False):
        # The coordinator's conversation surface limits what it can
        # invoke directly. Its workers still inherit the actual session
        # authority, including any durable or ambient restriction.
        tool_limit = getattr(agent, "resident_worker_tools", tool_limit)
    # Terminal authority includes observing/stopping its own session jobs;
    # this adds no launch capability.
    if (
        parent_tools is not None
        and "terminal" in parent_tools
        and "terminal_job" not in parent_tools
    ):
        parent_tools = [*parent_tools, "terminal_job"]
    if parent_tools is None:
        merged["tools"] = tool_limit
    elif tool_limit is None:
        merged["tools"] = list(parent_tools)
    else:
        merged["tools"] = [tool for tool in tool_limit if tool in parent_tools]
    run.merged = merged
    run.authority_token = _pav.set(merged)
