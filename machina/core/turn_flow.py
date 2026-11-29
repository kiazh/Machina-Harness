"""Shared batch-tail helpers for the ReAct loops (A5-min extraction).

``BaseReActAgent.run`` and ``.run_stream`` used to carry near-identical
post-batch tails: pause collection from ``tool_calls_made[batch_start:]``,
the S3.1(d) stagnation hook, and the failed-stop response shape. FM8 fixed
the state-write honesty on BOTH copies at once; this module removes the
copy so the two loops cannot drift again.

Interface shape (documented choice, behavior-preserving):

- ``collect_pauses`` is the exact pause-finder the loops inlined.
- ``stagnation_step`` owns the guarded controller-wiring access, the
  progress fold and the truthful stop text. The session-state write is
  performed here through the ``session_manager`` the caller passes (the
  agent module global, so tests that patch it keep observing the write),
  with the caller's ``flush`` awaited first so the original
  write-after-flush ordering is preserved. ``audit`` is injected so the
  event keeps using the agent's own ``audit_log`` object.
- ``stopped_response`` builds the single failed-stop ``AgentResponse``.

Import discipline: stdlib plus ``AgentResponse`` (a core-layer model) at
module level; the controller dependency is imported lazily inside
``stagnation_step`` under the same guarded try/except the agent loops
used — any failure skips the hook silently and the turn proceeds.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from machina.core.models import AgentResponse
from machina.core.session import session_manager

logger = logging.getLogger(__name__)


def collect_pauses(batch: list[dict]) -> list[dict]:
    """Typed pause records from one tool batch (exact previous semantics).

    An entry contributes its approval-list field when truthy, else its
    single approval record; only dict pauses carrying a ``request_id``
    count.
    """
    return [
        pause
        for entry in batch
        for pause in (entry.get("needs_approvals") or [entry.get("needs_approval")])
        if isinstance(pause, dict) and pause.get("request_id")
    ]


async def stagnation_step(
    history: Any,
    batch: Any,
    tool_calls_made: Any,
    *,
    session_id: Any = None,
    session_manager: Any = None,
    audit: Callable[..., Any] | None = None,
    flush: Callable[[], Any] | None = None,
) -> tuple[Any, str | None]:
    """Fold the batch into progress history; on a stop, log and persist it.

    Returns ``(history, stop_text)``; ``stop_text`` is None unless the fold
    reports K consecutive stagnant rounds. On a stop the original order is
    kept: warning -> audit -> caller flush -> truthful session-state write
    via the passed ``session_manager`` (the wiring payload builder). A
    wiring-import or progress-fold failure returns ``(history, None)``: the
    turn proceeds, exactly like the guarded block this replaced.
    """
    try:
        from machina.controller import wiring as _wiring

        history, stop = _wiring.check_stagnation(history, batch)
        if stop is None:
            return history, None
        text = _wiring.stagnation_content(stop, len(tool_calls_made), tool_calls_made)
    except Exception:
        return history, None
    logger.warning("s3 stagnation stop: %s", stop)
    if audit is not None:
        audit("agent_stagnation_stop", session_id=str(session_id), reason=stop)
    if flush is not None:
        await flush()
    if session_manager is not None:
        await _wiring.record_stagnation_state(
            session_manager, session_id, stop, text, tool_calls_made
        )
    return history, text


def stopped_response(
    stop_text: str,
    tool_calls: list[dict[str, Any]],
    tokens: int,
    iterations: int,
) -> AgentResponse:
    """The shared failed-stop response shape for a stagnation halt."""
    return AgentResponse(
        content=stop_text,
        outcome="failed",
        tool_calls=tool_calls,
        tokens_used=tokens,
        iterations=iterations,
    )


def provider_failure_detail(error: Exception, provider: Any) -> str:
    """One bounded, redaction-safe line naming the HTTP status and route."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    model = str(getattr(provider, "model", "") or "")
    name = str(
        getattr(getattr(provider, "spec", None), "name", "")
        or getattr(provider, "name", "")
        or type(provider).__name__
    )
    message = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
    parts: list[str] = []
    if status is not None:
        parts.append(f"HTTP {status}")
    parts.append(message[:180])
    where = "/".join(part for part in (name, model) if part)
    if where:
        parts.append(f"({where})")
    if status in (401, 403):
        parts.append("Check the provider credential.")
    elif status == 402:
        parts.append("Add credits or switch provider/model.")
    return " ".join(parts)[:320]


def failed_response(
    tool_calls: list[dict[str, Any]],
    tokens: int,
    iterations: int,
    detail: str = "",
) -> AgentResponse:
    """The shared provider-failure response shape for both loops.

    *detail* carries the bounded, already-redaction-safe cause (HTTP status and
    provider/model) so a failed turn says *why* instead of sending the user to
    the server log.
    """
    content = (
        f"LLM provider error: {detail}" if detail else "LLM provider error. Check server logs."
    )
    return AgentResponse(
        content=content,
        outcome="failed",
        tool_calls=tool_calls,
        tokens_used=tokens,
        iterations=iterations,
    )


async def provider_failure_response(
    agent: Any,
    error: Exception,
    *,
    session_id: Any,
    pending_chunks: list,
    tool_calls: list[dict[str, Any]],
    tokens: int,
    iterations: int,
    audit: Callable[..., Any],
    label: str,
) -> AgentResponse:
    """Flush, audit and shape the provider-failure terminal for either loop."""
    await agent._flush_pending_chunks(pending_chunks)
    logger.exception(label)
    audit(
        "agent_run_llm_error",
        session_id=str(session_id),
        error=str(error),
        iteration=iterations,
    )
    agent._schedule_memory_consolidation(session_id)
    return failed_response(
        tool_calls,
        tokens,
        iterations + 1,
        provider_failure_detail(error, getattr(agent, "provider", None)),
    )


def pause_response(
    tool_calls: list[dict[str, Any]],
    tokens: int,
    iterations: int,
    pauses: list[dict],
) -> AgentResponse:
    """The shared approval-pause response shape for both loops."""
    return AgentResponse(
        content="Waiting for approval.",
        tool_calls=tool_calls,
        tokens_used=tokens,
        iterations=iterations,
        needs_approval=pauses,
    )


@dataclass(frozen=True)
class ToolBatchOutcome:
    """What one tool-batch tail decided for the loop."""

    terminal: AgentResponse | None = None
    replanned: bool = False


async def finish_tool_batch(
    agent: Any,
    state: Any,
    batch: list[dict[str, Any]],
    *,
    audit: Callable[..., Any],
) -> ToolBatchOutcome:
    """Fold one executed batch into state, pauses, stagnation, and nudges.

    Ordering is the inline phase tail's: delegated/parent tokens, pause
    collection, stagnation check, policy observation, then at most one nudge
    (task-run first, exploration only when no task nudge was taken).
    """
    state.record_tokens(
        sum(
            entry.get("delegated_tokens", 0) + entry.get("parent_question_tokens", 0)
            for entry in batch
        )
    )
    pauses = collect_pauses(batch)
    if pauses:
        return ToolBatchOutcome(
            terminal=pause_response(
                state.tool_calls_made,
                state.total_tokens,
                state.iteration + 1,
                pauses,
            )
        )
    # S3.1(d stagnation hook: shared batch tail (turn_flow owns the
    # guarded wiring access; stagnation-only, never a cap).
    state.progress_history, stop_text = await stagnation_step(
        state.progress_history,
        batch,
        state.tool_calls_made,
        session_id=state.session_id,
        session_manager=session_manager,
        audit=audit,
        flush=lambda: agent._flush_pending_chunks(state.pending_chunks),
    )
    if stop_text is not None:
        agent._schedule_memory_consolidation(state.session_id)
        return ToolBatchOutcome(
            terminal=stopped_response(
                stop_text,
                state.tool_calls_made,
                state.total_tokens,
                state.iteration + 1,
            )
        )
    state.task_run.observe(batch)
    state.exploration.observe(batch)
    nudge = state.task_run.take_nudge()
    if nudge is None:
        nudge = state.exploration.take_nudge()
    if nudge is not None:
        await agent._append_task_run_nudge(
            session_id=state.session_id,
            text=nudge,
            messages=state.messages,
            pending_chunks=state.pending_chunks,
        )
        state.advance_iteration()
        return ToolBatchOutcome(replanned=True)
    state.advance_iteration()
    return ToolBatchOutcome()
