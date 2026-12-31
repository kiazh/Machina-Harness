"""Tool schemas offered to the model for one agent and step.

The registry owns complete schemas; this module applies the agent's role,
growth/memory switches, ambient RSI weights, and dynamic surface to produce the
wire definitions. It is the body the executor's ``definitions`` seam exposes.
"""

from __future__ import annotations

from typing import Any

from machina.core.config import config
from machina.core.models import ToolDefinition
from machina.core.rsi_context import rsi_choice as _rsi_choice
from machina.tools.base import registry

__all__ = ["visible_tool_definitions"]


def visible_tool_definitions(agent: Any) -> list[ToolDefinition]:
    """Tool definitions offered to the model, honoring the allow-list."""
    defs = registry.get_tool_definitions()
    if agent.delegated:
        hidden = {
            "learn_personality",
            "delegate",
            "delegate_status",
            "list_agents",
            "harness_team",
        }
        defs = [definition for definition in defs if definition.name not in hidden]
    elif not config.get("personality_growth_enabled") or not config.get("memory_enabled"):
        defs = [definition for definition in defs if definition.name != "learn_personality"]
    if not agent.delegated:
        defs = [definition for definition in defs if definition.name != "peer_message"]
    if not getattr(agent, "resident_coordinator", False):
        defs = [definition for definition in defs if definition.name != "resident_reply_worker"]
    if agent.allowed_tools is not None:
        allowed = set(agent.allowed_tools)
        defs = [definition for definition in defs if definition.name in allowed]
    from machina.memory.rsi import enabled

    weights = (_rsi_choice.get() or {}).get("tool_weights", {}) if enabled() else {}
    ordered = sorted(
        defs,
        key=lambda tool: -max(0.8, min(1.2, weights.get(tool.name, 1))),
    )
    from machina.core.tool_projection import (
        active_tool_definitions,
        compact_tool_definitions,
        set_dynamic_allowed_tools,
        set_searchable_tool_names,
    )

    set_searchable_tool_names({definition.name for definition in ordered})
    if getattr(agent, "dynamic_tools", False):
        set_dynamic_allowed_tools(agent.allowed_tools)
        ordered = active_tool_definitions(ordered)
    return compact_tool_definitions(ordered)
