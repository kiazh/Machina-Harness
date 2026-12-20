"""Turn-lifecycle helpers for the ReAct policy.

``build_turn_state`` creates the shared per-turn state and publishes the repair
network block; ``begin_turn_snapshot`` opens the workspace snapshot and treats
a failed snapshot store as additive. Both keep the exact call order the phase
module used, so event/audit ordering is unchanged.
"""

from __future__ import annotations

import uuid
from typing import Any

from machina.core.react_terminals import Audit
from machina.core.task_run import ExplorationPolicy, TaskRunPolicy
from machina.core.turn_state import TurnBudget, TurnState

__all__ = ["begin_turn_snapshot", "build_turn_state"]


def build_turn_state(session_id: uuid.UUID, user_message: str) -> TurnState:
    """Create the per-turn state and publish the repair-network block."""
    from machina.core.tool_projection import reset_dynamic_tool_state

    # Start every turn from the core schema surface. Context preparation also
    # resets this for factory agents, but doing it here guarantees that a
    # dynamic tool load executed in a child task always mutates a set the
    # parent loop can see, even when a transport substitutes context prep.
    reset_dynamic_tool_state()
    budget = TurnBudget.for_turn(user_message)
    state = TurnState(
        session_id=session_id,
        # Context preparation populates messages before the first model step.
        messages=[],
        pending_chunks=[],
        task_run=TaskRunPolicy(user_message),
        exploration=ExplorationPolicy(user_message),
        budget=budget,
    )
    from machina.core.task_run import set_repair_network_blocked

    set_repair_network_blocked(state.task_run.active and state.task_run.lean_tools)
    return state


async def begin_turn_snapshot(
    agent: Any,
    state: TurnState,
    session: Any,
    user_message: str,
    *,
    audit: Audit,
) -> None:
    """Open the turn snapshot; a failed snapshot store never fails the turn."""
    try:
        from machina.core.execution_context import resolve_execution_context
        from machina.workspace.snapshots import begin_turn

        context = await resolve_execution_context(str(state.session_id), "terminal")
        state.task_run.deliverables.use_workspace(context.workspace)
        try:
            from machina.permissions.broker import get_current_turn

            _turn_id = str(get_current_turn() or "")
        except Exception:
            _turn_id = ""
        state.turn_snapshot = begin_turn(
            session_id=str(state.session_id),
            workspace=context.workspace,
            prompt=user_message,
            provider=str(getattr(session, "provider", "") or ""),
            model=str(getattr(session, "model", "") or ""),
            turn_id=_turn_id,
        )
    except Exception as snapshot_error:
        # Snapshot support is additive; a failed store must not fail
        # the turn. The file tool remains authoritative.
        state.turn_snapshot = None
        audit(
            "agent_snapshot_error",
            session_id=str(state.session_id),
            error=str(snapshot_error),
        )
