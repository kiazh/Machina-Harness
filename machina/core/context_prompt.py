"""Prompt-section assembly for one turn.

The composition order is the previous inline order, byte for byte: optional
meta-harness route, OpenSpec hint, delegated/resident/full system prompt,
resident core memory, and the task-critical repair protocol kept outside the
truncatable system prefix. Pure builders stay imported here; audit is injected
so callers can keep their own telemetry seam.
"""

from __future__ import annotations

import asyncio
from typing import Any

from machina.core.config import config
from machina.core.openspec import context_hint as openspec_context_hint
from machina.core.project_instructions import _workspace_root
from machina.core.prompt import (
    build_project_instruction_section,
    build_system_prompt,
)
from machina.core.rsi_context import rsi_choice as _rsi_choice
from machina.core.rsi_context import rsi_skills as _rsi_skills
from machina.observability.diagnostics import record_failure
from machina.skills import query_expansion

__all__ = [
    "append_resident_memory",
    "build_system_prompt_for_turn",
    "collect_meta_route_hint",
    "collect_spec_hint",
    "repair_protocol_tail",
]


def collect_meta_route_hint(
    host: Any,
    session: Any,
    session_id: Any,
    user_message: str,
    recent: Any,
    *,
    audit: Any,
) -> str | None:
    """Route the turn through the local meta-harness and return its hint."""
    meta_route_hint: str | None = None
    if host.delegated:
        return meta_route_hint
    try:
        if bool(config.get("meta_harness_enabled")):
            from machina.core.meta_harness import route_prompt

            triage = getattr(host, "_last_triage", None)
            meta_route = route_prompt(
                user_message,
                task_state=session.state,
                recent=recent,
                goal=session.goal,
                task_class=None if triage == "ambiguous" else triage,
            )
            host._last_meta_route = meta_route
            if meta_route.mode == "external":
                audit(
                    "meta_harness_route",
                    session_id=str(session_id),
                    task_class=meta_route.task_class,
                    primary=meta_route.primary,
                    confidence=round(meta_route.confidence, 3),
                    steps=len(meta_route.steps),
                )
            can_delegate_harness = (
                host.allowed_tools is None or "harness_delegate" in host.allowed_tools
            )
            if bool(config.get("meta_harness_hint")) and can_delegate_harness:
                meta_route_hint = meta_route.prompt_hint() or None
    except Exception as error:
        record_failure("agent.meta_harness.prepare", error)
    return meta_route_hint


async def collect_spec_hint(
    host: Any,
    session: Any,
    user_message: str,
    *,
    resident_context: str,
) -> str:
    """Read the workspace OpenSpec hint when this turn may inspect specs."""
    if resident_context or (
        host.allowed_tools is not None and "openspec_inspect" not in host.allowed_tools
    ):
        return ""
    try:
        return await asyncio.to_thread(
            openspec_context_hint, _workspace_root(session), user_message
        )
    except (OSError, ValueError, RuntimeError) as error:
        record_failure("agent.openspec.context", error)
        return ""


async def build_system_prompt_for_turn(
    host: Any,
    session: Any,
    user_message: str,
    recent: Any,
    growth_notes: Any,
    growth_state: str,
    *,
    meta_route_hint: str | None,
    spec_hint: str,
    resident_context: str,
) -> str:
    """Build the delegated, resident, or full system prompt for this turn."""
    if host.delegated:
        return "\n\n".join(filter(None, (host.system_prompt, spec_hint)))
    if resident_context:
        return resident_context
    await query_expansion.prepare_turn(user_message)
    _project_role, project_instructions = build_project_instruction_section(session)
    if spec_hint:
        project_instructions = "\n\n".join(filter(None, (project_instructions, spec_hint)))
    return build_system_prompt(
        host.soul_spec,
        host.allowed_tools,
        session,
        user_message,
        recent,
        growth_notes,
        growth_state,
        _rsi_choice.get() or {},
        _rsi_skills.get(),
        {tool.name for tool in host._tool_defs()},
        triage=getattr(host, "_last_triage", None),  # advisory; None = unchanged
        meta_route=meta_route_hint,
        project_instructions=project_instructions,
        include_repair=False,
    )


async def append_resident_memory(host: Any, session: Any, system_prompt: str) -> str:
    """Append the resident core-memory block when it exists."""
    if host.delegated:
        return system_prompt
    try:
        from machina.resident.store import core_memory_block

        resident_memory = await core_memory_block(str(session.id))
        if resident_memory:
            return f"{system_prompt}\n\n{resident_memory}"
    except Exception as error:
        # Resident memory is additive; a database hiccup must not
        # prevent the turn from running.
        record_failure("agent.resident.memory", error)
    return system_prompt


def repair_protocol_tail(
    host: Any,
    user_message: str,
    *,
    session_id: Any = None,
    agent_id: str | None = None,
    session: Any | None = None,
    resident_context: str = "",
) -> str:
    """The task-critical playbook kept outside the truncatable prefix."""
    # A long persona/skill section must not silently remove it.
    if host.delegated or resident_context:
        return ""
    from machina.core.capability_router import route_prompt
    from machina.core.playbooks import playbook_text

    triage = getattr(host, "_last_triage", None)
    route = route_prompt(user_message, triage=triage)
    name = route.playbook
    workspace = None
    if session is not None:
        try:
            workspace = _workspace_root(session)
        except (OSError, ValueError):
            workspace = None
    if name or route.ambiguous:
        from machina.core.provider import audit_log

        if name:
            audit_log(
                "playbook_selected",
                playbook=name,
                triage=triage,
                session_id=str(session_id) if session_id is not None else None,
                agent_id=agent_id,
            )
        audit_log(
            "capability_route",
            **route.to_dict(),
            session_id=str(session_id) if session_id is not None else None,
            agent_id=agent_id,
        )
    return playbook_text(name, user_message, workspace=workspace)
