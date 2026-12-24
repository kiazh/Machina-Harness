"""Pre-model-step updates, tool surface, and the gated provider request.

The phase module owns the event stream; this module owns the request that one
model step will make. The order is preserved exactly: job/steering updates,
stop check, history condensation, exploration directives, queued-worker
acknowledgement, the tool schema for this step, dynamic-surface limits, then
the request gate.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any, Protocol

from rich.console import Console

from machina.core.agent_support import LoopTerminal
from machina.core.models import StreamEvent
from machina.core.react_terminals import (
    Audit,
    terminal_for_gate_failure,
    terminal_for_stop,
)
from machina.core.task_run import (
    TASK_RUN_FINAL_ANSWER_FAILED_TEXT,
    TASK_RUN_TOOL_LIMIT_TEXT,
    TASK_RUN_TURN_LIMIT_TEXT,
)
from machina.core.turn_state import STOP_TASK_RUN, TurnState, TurnStop

__all__ = ["prepare_model_request"]

console = Console()


class _ModelPlan(Protocol):
    gate: Any
    tool_defs: list[Any]
    terminal: bool
    queued_workers: int


GateFn = Callable[..., Awaitable[Any]]


def _condense_for_budget(agent: Any, state: TurnState) -> None:
    # Capacity applies to this request, never cumulative billed usage.
    stale_chars = state.budget.stale_chars(state.total_tokens)
    if stale_chars is None:
        agent._condense_history(state.messages)
    else:
        agent._condense_history(state.messages, stale_chars=stale_chars)


def _prime_exploration(agent: Any, state: TurnState) -> bool:
    """Advertise/require the exploration answer step; return its force flag."""
    # Once a repair has both an edit and passing verification
    # evidence, force the answer step: exposing tools again lets a
    # model keep rerunning tests or inspecting the diff, which
    # costs a full provider round trip without adding evidence.
    if state.exploration.active:
        # Explicit whole-repo exploration advertises delegation from the first
        # step instead of making the model discover it through tool_load.
        from machina.tools.base import registry as _registry

        state.exploration.prime_tools(set(_registry._tools))
    force_exploration_answer = state.exploration.force_answer
    if force_exploration_answer:
        # The listing nudge was ignored. Remove tools for one step and require
        # the holistic report; a tool call on this step becomes a terminal stop.
        state.exploration.inject_final_directive(state.messages)
        state.exploration.note_answer_step()
    return force_exploration_answer


def _acknowledge_queued_workers(agent: Any, state: TurnState, result: _ModelPlan) -> int:
    """Append the coordinator acknowledgement and count queued worker receipts."""
    if not getattr(agent, "resident_coordinator", False):
        return 0
    queued_workers = sum(entry.get("worker_queued") is True for entry in state.tool_calls_made)
    if queued_workers:
        state.messages.append(
            {
                "role": "user",
                "content": (
                    "The worker batch is queued. Give the operator a tiny plain-text "
                    "acknowledgement (at most four words, like 'On it.'), never narrate the "
                    "queue or promise to report back, and end this turn. Report only what the "
                    "worker receipts establish."
                ),
            }
        )
    result.queued_workers = queued_workers
    return queued_workers


def _select_tool_defs(
    agent: Any,
    state: TurnState,
    *,
    queued_workers: int,
    force_exploration_answer: bool,
    force_task_run_answer: bool,
) -> list[Any]:
    return (
        []
        if queued_workers
        or force_exploration_answer
        or force_task_run_answer
        or (state.task_run.active and state.task_run.edited and state.task_run.verified)
        else state.task_run.filter_tool_defs(agent._tool_defs())
    )


def _inject_exploration_directive(
    state: TurnState, tool_defs: list[Any], *, force_task_run_answer: bool
) -> None:
    if (
        not force_task_run_answer
        and state.exploration.active
        and not state.exploration.directive_injected
    ):
        delegate_visible = any(getattr(tool, "name", None) == "delegate" for tool in tool_defs)
        state.exploration.inject_directive(state.messages, delegate_visible=delegate_visible)


def _set_dynamic_surface(state: TurnState) -> None:
    # Keep the dynamic loader inside the lean repair surface too.
    # Otherwise tool_load can add web/network tools after the schema
    # filter has already run, and the stale schema can still be
    # executed from the model's context.
    from machina.core.tool_projection import set_dynamic_allowed_tools

    if state.task_run.active and state.task_run.lean_tools:
        set_dynamic_allowed_tools(sorted(state.task_run.allowed_tool_names()))
    else:
        set_dynamic_allowed_tools(None)


async def prepare_model_request(
    agent: Any,
    state: TurnState,
    session: Any,
    *,
    user_message: str,
    verbose: bool,
    gate_fn: GateFn,
    audit: Audit,
    result: _ModelPlan,
) -> AsyncGenerator[StreamEvent | LoopTerminal, None]:
    """Apply turn-start updates and build the next gated model request."""
    from machina.core.shell_jobs import apply_job_updates
    from machina.core.steering import apply_steering

    apply_job_updates(state.session_id, state.messages)
    await apply_steering(state.session_id, agent.agent_id, state.messages)
    # At the hard turn/tool budget edge, grant one tool-free checkpoint step
    # instead of failing the turn. Every other stop (deadline, token budget,
    # repeated action, exploration or recall loop) keeps full precedence.
    stop = state.check_stop()
    if stop is None:
        force_task_run_answer = state.task_run.begin_deadline_answer()
    else:
        force_task_run_answer = (
            stop.kind == STOP_TASK_RUN
            and stop.text in (TASK_RUN_TURN_LIMIT_TEXT, TASK_RUN_TOOL_LIMIT_TEXT)
            and state.task_run.begin_final_answer(
                turns=state.iteration,
                tool_calls=len(state.tool_calls_made),
            )
        )
    if force_task_run_answer:
        state.task_run.inject_final_answer_directive(state.messages)
    elif state.task_run.final_answer_taken and stop is None:
        # The one deadline step was used, but the model called a tool instead
        # of writing the final answer. Do not re-enable normal tools.
        yield LoopTerminal(
            await terminal_for_stop(
                agent,
                state,
                TurnStop(STOP_TASK_RUN, TASK_RUN_FINAL_ANSWER_FAILED_TEXT),
                audit=audit,
            )
        )
        result.terminal = True
        return
    if stop is not None and not force_task_run_answer:
        yield LoopTerminal(await terminal_for_stop(agent, state, stop, audit=audit))
        result.terminal = True
        return
    if verbose:
        console.print(f"[dim]Iteration {state.iteration + 1}[/dim]")

    _condense_for_budget(agent, state)
    force_exploration_answer = False if force_task_run_answer else _prime_exploration(agent, state)
    queued_workers = _acknowledge_queued_workers(agent, state, result)
    tool_defs = _select_tool_defs(
        agent,
        state,
        queued_workers=queued_workers,
        force_exploration_answer=force_exploration_answer,
        force_task_run_answer=force_task_run_answer,
    )
    _inject_exploration_directive(state, tool_defs, force_task_run_answer=force_task_run_answer)
    _set_dynamic_surface(state)
    gate = await gate_fn(
        state.messages,
        session=session,
        provider=agent.provider,
        tool_defs=tool_defs,
        session_id=state.session_id,
        agent_id=agent.agent_id,
        user_message=user_message,
        total_tokens=state.total_tokens,
        iterations=state.iteration,
        tool_calls_made=state.tool_calls_made,
    )
    if gate.failure is not None:
        yield LoopTerminal(await terminal_for_gate_failure(agent, state, gate.failure))
        result.terminal = True
        return
    result.gate = gate
    result.tool_defs = tool_defs
