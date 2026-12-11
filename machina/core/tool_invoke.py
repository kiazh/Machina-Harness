"""Expand the stable ``tool_invoke`` wrapper to a searched target tool.

``tool_search`` keeps deferred schemas out of the provider tool list so the
cached prefix stays byte-identical. The model invokes those tools through the
stable ``tool_invoke`` schema; this module validates the target before the
normal tool pipeline applies the target's permission effects.
"""

from __future__ import annotations

from typing import Any

from machina.core.tool_projection import is_deferred_tool, searchable_tool_names
from machina.tools.base import registry

_META_TOOLS = frozenset({"tool_invoke", "tool_search"})


def expand_tool_invoke(
    agent: Any, tool_name: str, tool_args: dict[str, Any]
) -> tuple[str, dict[str, Any], str | None]:
    """Return ``(target, arguments, error)`` for a ``tool_invoke`` call."""
    if tool_name != "tool_invoke":
        return tool_name, tool_args, None
    target = tool_args.get("name")
    arguments = tool_args.get("arguments", {})
    if not isinstance(target, str) or not target.strip():
        return tool_name, tool_args, "Error: tool_invoke requires a non-empty tool name"
    target = target.strip()
    if target in _META_TOOLS:
        return tool_name, tool_args, f"Error: {target} cannot be invoked through tool_invoke"
    available = set(searchable_tool_names()) or set(registry.visible_tools)
    if target not in available:
        return tool_name, tool_args, f"Error: unknown tool '{target}'"
    allowed = getattr(agent, "allowed_tools", None)
    if allowed is not None and target not in allowed:
        return (
            tool_name,
            tool_args,
            f"Error: tool '{target}' is not allowed for agent '{agent.agent_id}'",
        )
    if not is_deferred_tool(target):
        return (
            tool_name,
            tool_args,
            f"Error: tool '{target}' was not discovered by tool_search in this turn",
        )
    if not isinstance(arguments, dict):
        return tool_name, tool_args, "Error: tool_invoke arguments must be an object"
    return target, arguments, None


__all__ = ["expand_tool_invoke"]
