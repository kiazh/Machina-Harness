"""Terminal response shapers for the ReAct phases.

Every helper persists/audits the turn's selected outcome before returning the
single terminal ``AgentResponse`` the loop presents. Event/audit/flush order is
the same as the inline phase code: stop audit, flush, consolidation schedule,
then response shape.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from machina.core.models import AgentResponse
from machina.core.session import session_manager
from machina.core.turn_flow import provider_failure_response, stopped_response
from machina.core.turn_state import (
    STOP_REPAIR_DEADLINE,
    STOP_REPAIR_TOKEN_BUDGET,
    STOP_TASK_RUN,
    TurnState,
    TurnStop,
)

Audit = Callable[..., None]

__all__ = [
    "Audit",
    "terminal_for_budget",
    "terminal_for_gate_failure",
    "terminal_for_provider_failure",
    "terminal_for_stop",
]


async def terminal_for_stop(
    agent: Any,
    state: TurnState,
    stop: TurnStop,
    *,
    audit: Audit,
) -> AgentResponse:
    """Persist/audit a selected stop, then shape its failed terminal."""
    state.mark_stop(stop)
    if stop.kind == STOP_REPAIR_DEADLINE:
        audit(
            "agent_repair_deadline",
            session_id=str(state.session_id),
            deadline_seconds=state.budget.deadline_seconds,
        )
    elif stop.kind == STOP_REPAIR_TOKEN_BUDGET:
        audit(
            "agent_repair_token_budget",
            session_id=str(state.session_id),
            token_budget=state.budget.token_budget,
            total_tokens=state.total_tokens,
        )
    else:
        audit(
            "agent_task_run_stop",
            session_id=str(state.session_id),
            phase=state.task_run.phase,
            turns=state.iteration,
            tool_calls=len(state.tool_calls_made),
            reason=str(stop.text)[:240],
        )
        # A repetition stop is a stagnation stop: keep the durable evidence in
        # session state so it survives the turn and never re-enters the model's
        # recent-context window as a chunk (FM8).
        if (
            stop.kind == STOP_TASK_RUN
            and "repeated identical tool action" in str(stop.text).lower()
        ):
            from machina.controller import wiring

            await wiring.record_stagnation_state(
                session_manager,
                state.session_id,
                str(stop.text),
                str(stop.text),
                state.tool_calls_made,
            )
    await agent._flush_pending_chunks(state.pending_chunks)
    agent._schedule_memory_consolidation(state.session_id)
    return stopped_response(
        stop.text,
        state.tool_calls_made,
        state.total_tokens,
        state.iteration + 1,
    )


async def terminal_for_gate_failure(
    agent: Any,
    state: TurnState,
    response: AgentResponse,
) -> AgentResponse:
    """Flush and schedule consolidation before a request-gate failure."""
    await agent._flush_pending_chunks(state.pending_chunks)
    agent._schedule_memory_consolidation(state.session_id)
    return response


async def terminal_for_budget(
    agent: Any,
    state: TurnState,
    error: Exception,
    *,
    audit: Audit,
) -> AgentResponse:
    """Flush and audit a usage-budget failure terminal."""
    await agent._flush_pending_chunks(state.pending_chunks)
    audit("agent_run_budget_exceeded", session_id=str(state.session_id), error=str(error))
    return AgentResponse(
        content=str(error),
        outcome="failed",
        tool_calls=state.tool_calls_made,
        tokens_used=state.total_tokens,
        iterations=state.iteration,
    )


async def terminal_for_provider_failure(
    agent: Any,
    state: TurnState,
    error: Exception,
    *,
    audit: Audit,
    label: str,
) -> AgentResponse:
    """Flush/audit/schedule the shared provider-failure terminal."""
    return await provider_failure_response(
        agent,
        error,
        session_id=state.session_id,
        pending_chunks=state.pending_chunks,
        tool_calls=state.tool_calls_made,
        tokens=state.total_tokens,
        iterations=state.iteration,
        audit=audit,
        label=label,
    )
