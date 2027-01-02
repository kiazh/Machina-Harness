"""Phase helpers for the ReAct turn policy.

Interface
---------
``react_loop`` owns the ``while`` loop and yields phase events in order. This
module owns the five phases it calls:

- ``prepare_turn``: context preparation, workspace snapshot, the immediate
  user-message flush, and the optional auto-parallel synthesis.
- ``prepare_model_step``: job/steering updates, stop checks, condensation, the
  tool surface, and the request gate.
- ``run_model_step``: the stream/non-stream provider call, usage accounting,
  and post-response steering.
- ``run_tool_step``: the stream/non-stream tool batch and its batch tail.
- ``finish_answer``: empty-response recovery, repair/verification nudges, and
  tool-free completion.

``new_turn_state`` and ``finish_turn`` own the turn's shared state lifetime
and cleanup. The terminal helpers own the exact stopped/failed response
shapes, flushes, audits, and consolidation scheduling.

Invariants
----------
- Phases run in the order above; each one mutates the shared ``TurnState`` and
  reports its outcome through the small result dataclasses, never through
  loose turn locals.
- Event, audit, flush, and scheduling order is identical to the previous
  single-function loop. The orchestrator yields phase events unchanged.
- Phase generators are closed synchronously by ``react_loop`` (``aclosing``)
  so stream teardown and cancellation flushes keep their original timing.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from machina.core.agent_support import LoopTerminal as _LoopTerminal
from machina.core.agent_support import assistant_chunk as _assistant_chunk
from machina.core.background_tasks import joined_teardown
from machina.core.delegation_claims import (
    _claims_unbacked_delegation,
    _coordinator_acknowledges_without_action,
    _nudge_coordinator_action,
    _nudge_unbacked_delegation,
)
from machina.core.exceptions import UsageBudgetExceededError
from machina.core.model_response import finish_model_response, record_stream_usage
from machina.core.model_step import prepare_model_request
from machina.core.models import AgentResponse, LLMResponse, Session, StreamEvent
from machina.core.react_lifecycle import begin_turn_snapshot, build_turn_state
from machina.core.react_terminals import (
    Audit,
    terminal_for_budget,
    terminal_for_provider_failure,
)
from machina.core.request_gate import RequestGate
from machina.core.task_run import TASK_RUN_FINAL_ANSWER_MARKER, looks_like_tool_call_text
from machina.core.turn_flow import finish_tool_batch
from machina.core.turn_state import TurnState
from machina.observability.diagnostics import record_failure

if TYPE_CHECKING:
    from machina.core.agent import BaseReActAgent

logger = logging.getLogger(__name__)

# A provider stream that loses its terminal frame after visible text is not
# replayed at the transport layer (that would duplicate output). The turn layer
# instead resumes from the partial text with a fresh request, at most twice.
MAX_STREAM_RECOVERIES = 2
EMPTY_FINAL_TEXT = (
    "The model provider returned an empty response; no work was performed. Retry the turn."
)

__all__ = [
    "AnswerResult",
    "ModelPlan",
    "ModelResult",
    "ToolResult",
    "finish_answer",
    "finish_turn",
    "new_turn_state",
    "prepare_model_step",
    "prepare_turn",
    "record_turn_advisory",
    "run_model_step",
    "run_tool_step",
]


def record_turn_advisory(agent: BaseReActAgent, user_message: str) -> None:
    """Record the turn-start advisory signals; never breaks the turn."""
    # S3.1(c)+S3.2 BEGIN turn-start advisory (revert: delete block; recorded/logged only, never breaks turn)
    try:
        from machina.controller import wiring as _s3w

        _s3w.record_triage(agent, user_message)
        _s3w.log_complexity(agent, user_message)
    except Exception:
        pass
    # S3.1(c)+S3.2 END turn-start advisory


def new_turn_state(session_id: uuid.UUID, user_message: str) -> TurnState:
    """Create the per-turn state and publish the repair-network block."""
    return build_turn_state(session_id, user_message)


async def finish_turn(agent: BaseReActAgent, state: TurnState) -> Any:
    """Close the turn snapshot and flush any remaining pending chunks."""
    from machina.workspace.snapshots import end_turn

    end_turn(state.turn_snapshot)
    return await agent._flush_pending_chunks(state.pending_chunks)


async def prepare_turn(
    agent: BaseReActAgent,
    state: TurnState,
    *,
    user_message: str,
    images: list[dict[str, str]] | None,
    stream: bool,
    audit: Audit,
) -> tuple[Session, AgentResponse | None]:
    """Prepare context/snapshot/persistence and run auto-parallel planning.

    Returns the fresh session and, when auto-parallel owned the turn, its
    synthesis response. A failed snapshot store is additive and never fails
    the turn; a cancelled user-message flush is persisted with the
    cancellation-safe path before it is re-raised.
    """
    session, messages = await agent._prepare_context(
        state.session_id,
        user_message,
        include_memory=True,
        pending_chunks=state.pending_chunks,
        images=images,
    )
    state.messages = messages
    await begin_turn_snapshot(agent, state, session, user_message, audit=audit)
    # AH-015: persist the user message immediately so cancellation during
    # the first LLM call cannot lose it. Wrapped like the stream path (F3):
    # a CancelledError during this DB write must still persist the user
    # message with an interruption marker rather than dropping the batch.
    try:
        await agent._flush_pending_chunks(state.pending_chunks)
    except asyncio.CancelledError:
        await agent._flush_pending_cancellation_safe(state.pending_chunks, state.session_id)
        raise

    # Explicit parallel requests are harness-owned in multi-model
    # mode: the plan is structured, validated, and executed in the
    # first wave without relying on the model to emit N delegate
    # tool calls. A failure here falls back to the normal loop.
    if getattr(agent, "resident_coordinator", False):
        return session, None
    try:
        from machina.core.orchestration.auto import maybe_auto_parallel

        auto_response = await maybe_auto_parallel(
            agent,
            session,
            state.session_id,
            user_message,
            state.pending_chunks,
        )
        return session, auto_response
    except asyncio.CancelledError:
        raise
    except Exception as _auto_error:
        record_failure(
            "agent.auto_parallel_stream" if stream else "agent.auto_parallel",
            _auto_error,
        )
        return session, None


@dataclass
class ModelPlan:
    """Request-gate decision for one model step."""

    gate: RequestGate | None = None
    tool_defs: list[Any] = field(default_factory=list)
    terminal: bool = False
    queued_workers: int = 0


@dataclass
class ModelResult:
    """Outcome of one model step; events are yielded by the phase."""

    response: LLMResponse | None = None
    replanned: bool = False
    terminal: bool = False


@dataclass
class AnswerResult:
    """Outcome of the no-tool/answer phase."""

    response: LLMResponse | None = None
    replanned: bool = False
    terminal: bool = False


@dataclass
class ToolResult:
    """Outcome of one tool batch."""

    replanned: bool = False
    terminal: bool = False


async def prepare_model_step(
    agent: BaseReActAgent,
    state: TurnState,
    session: Any,
    *,
    user_message: str,
    verbose: bool,
    gate_fn: Callable[..., Awaitable[RequestGate]],
    audit: Audit,
    result: ModelPlan,
) -> AsyncGenerator[StreamEvent | _LoopTerminal, None]:
    """Apply turn-start updates and build the next gated model request."""
    async for event in prepare_model_request(
        agent,
        state,
        session,
        user_message=user_message,
        verbose=verbose,
        gate_fn=gate_fn,
        audit=audit,
        result=result,
    ):
        yield event


def _resume_after_stream_loss(
    agent: Any,
    state: TurnState,
    streamed_text: list[str],
    error: Exception,
    audit: Audit,
) -> bool:
    """Append the partial text and one continuation; True when the turn can resume."""
    content = "".join(streamed_text).strip()
    if not content or state.stream_recoveries >= MAX_STREAM_RECOVERIES:
        return False
    state.pending_chunks.append(
        _assistant_chunk(
            state.session_id,
            agent.agent_id,
            content,
            interrupted=True,
        )
    )
    state.messages.append(
        {
            "role": "assistant",
            "content": (
                f"{content}\n\n[Provider stream interrupted before this message finished.]"
            ),
        }
    )
    state.messages.append(
        {
            "role": "user",
            "content": (
                "Your previous response was cut off by the provider. Continue from "
                "that exact point. Do not repeat completed work or restate the "
                "analysis. Ignore any incomplete tool-call syntax. If the next step "
                "is a tool call, issue a fresh complete call now; otherwise write the "
                "final answer."
            ),
        }
    )
    attempt = state.note_stream_recovery()
    audit(
        "agent_stream_resume",
        session_id=str(state.session_id),
        attempt=attempt,
        error=type(error).__name__,
    )
    return True


async def run_model_step(
    agent: BaseReActAgent,
    state: TurnState,
    plan: ModelPlan,
    *,
    stream: bool,
    metrics: Any,
    audit: Audit,
    result: ModelResult,
) -> AsyncGenerator[StreamEvent | _LoopTerminal, None]:
    """Call the provider for one model step and record its usage."""
    gate = plan.gate
    if gate is None:
        raise RuntimeError("model step requires a request gate")
    tool_defs = plan.tool_defs

    if stream:
        streamed_text: list[str] = []
        final_response = None
        try:
            async with joined_teardown(
                stream=agent._stream_llm_with_retry(
                    messages=gate.messages,
                    tools=tool_defs,
                    session_id=state.session_id,
                ),
                label="react_phases.model_stream",
            ) as events:
                async for event in events:
                    if event.type == "text":
                        streamed_text.append(event.content or "")
                        yield StreamEvent(type="text", content=event.content)
                    elif event.type == "done":
                        final_response = event.response
                        yield record_stream_usage(state, event.response, gate, metrics)

            if final_response is None:
                raise RuntimeError("Stream completed without a final response")

        except asyncio.CancelledError:
            if streamed_text:
                content = "".join(streamed_text)
                state.pending_chunks.append(
                    _assistant_chunk(state.session_id, agent.agent_id, content, interrupted=True)
                )
            await agent._flush_pending_cancellation_safe(state.pending_chunks, state.session_id)
            raise
        except UsageBudgetExceededError as e:
            yield _LoopTerminal(await terminal_for_budget(agent, state, e, audit=audit))
            result.terminal = True
            return
        except Exception as e:
            if final_response is not None:
                # The provider already returned the answer (it may already have
                # been streamed and billed). A teardown/accounting failure must be
                # recorded, not converted into a provider failure.
                logger.warning("post-response stream teardown failed; keeping answer: %s", e)
                record_failure("agent.model_stream_teardown", e)
            elif _resume_after_stream_loss(agent, state, streamed_text, e, audit):
                result.replanned = True
                return
            else:
                terminal = await terminal_for_provider_failure(
                    agent, state, e, audit=audit, label="LLM stream ultimately failed"
                )
                yield _LoopTerminal(terminal)
                result.terminal = True
                return

        response = final_response
    else:
        try:
            response = await agent._call_llm_with_retry(
                messages=gate.messages,
                tools=tool_defs,
                session_id=state.session_id,
            )
        except UsageBudgetExceededError as e:
            yield _LoopTerminal(await terminal_for_budget(agent, state, e, audit=audit))
            result.terminal = True
            return
        except Exception as e:
            yield _LoopTerminal(
                await terminal_for_provider_failure(
                    agent,
                    state,
                    e,
                    audit=audit,
                    label="LLM call ultimately failed",
                )
            )
            result.terminal = True
            return

        state.record_usage(response.usage)
        metrics.record_tokens(
            str(state.session_id),
            response.usage.get("prompt_tokens", 0),
            response.usage.get("completion_tokens", 0),
        )

    if await finish_model_response(agent, state, response, plan.queued_workers):
        state.advance_iteration()
        result.replanned = True
        return
    result.response = response


async def run_tool_step(
    agent: BaseReActAgent,
    state: TurnState,
    response: LLMResponse,
    tool_defs: list[Any],
    *,
    stream: bool,
    verbose: bool,
    audit: Audit,
    result: ToolResult,
) -> AsyncGenerator[StreamEvent | _LoopTerminal, None]:
    """Run one tool batch and its pause/stagnation/task-run tail."""
    await agent._append_assistant_content(state.session_id, response.content, state.pending_chunks)
    batch_start = len(state.tool_calls_made)
    advertised_tool_names = {
        name for tool in tool_defs if (name := getattr(tool, "name", None)) is not None
    }
    from machina.core.rsi_context import rsi_choice

    choice = rsi_choice.get()
    if choice and "computer" in advertised_tool_names:
        choice["computer_offered"] = True
    # AH-015: flush incrementally and, on cancellation, persist what
    # completed with an explicit interruption marker. (run_stream
    # previously held all history in pending until the final done
    # event, so a CancelledError dropped user/tool records.)
    try:
        if stream:
            async with joined_teardown(
                stream=agent._execute_tool_calls_stream(
                    response,
                    state.messages,
                    state.tool_calls_made,
                    state.session_id,
                    state.pending_chunks,
                    allowed_tool_names=advertised_tool_names,
                ),
                label="react_phases.tool_stream",
            ) as events:
                async for event in events:
                    yield event
        else:
            await agent._execute_tool_calls(
                response,
                state.messages,
                state.tool_calls_made,
                state.session_id,
                verbose,
                state.pending_chunks,
                allowed_tool_names=advertised_tool_names,
            )
        await agent._flush_pending_chunks(state.pending_chunks)
    except BaseException:
        await agent._flush_pending_cancellation_safe(state.pending_chunks, state.session_id)
        raise
    batch = state.tool_calls_made[batch_start:]
    outcome = await finish_tool_batch(agent, state, batch, audit=audit)
    if outcome.terminal is not None:
        yield _LoopTerminal(outcome.terminal)
        result.terminal = True
        return
    if getattr(agent, "resident_coordinator", False):
        queued = [entry for entry in batch if entry.get("worker_queued") is True]
        if queued:
            # Workers are already running; end this turn now with the short
            # acknowledgement instead of paying another model round trip just
            # to narrate the queue. The worker-report turn will deliver the
            # verified final answer.
            content = str(response.content or "").strip() or (
                "On it." if len(queued) == 1 else f"On it. {len(queued)} tracks running."
            )
            completed = await agent._finish_turn_completion(
                state.session_id,
                state.budget.user_message,
                content,
                state.tool_calls_made,
                state.total_tokens,
                state.iteration,
                state.pending_chunks,
                outcome="completed",
            )
            yield _LoopTerminal(completed)
            result.terminal = True
            return
    if outcome.replanned:
        result.replanned = True


async def _recover_empty_tool_answer(
    agent: Any,
    state: Any,
    response: LLMResponse,
    content: str,
    tool_defs: list[Any],
    user_message: str,
    audit: Audit,
) -> tuple[LLMResponse, str]:
    """Retry once when a tool turn ends with no text; returns the live pair."""
    if content or not state.tool_calls_made or state.empty_recoveries >= 8:
        return response, content
    recovery, recovery_messages, recovery_tokens = await agent._continue_after_empty_tool_turn(
        state.session_id, user_message, state.tool_calls_made, tool_defs
    )
    state.note_empty_recovery()
    state.record_tokens(recovery_tokens)
    if recovery is None:
        return response, content
    if recovery.tool_calls:
        state.messages = recovery_messages
        audit(
            "agent_empty_tool_recovery",
            session_id=str(state.session_id),
            tool_calls=len(recovery.tool_calls),
        )
    return recovery, recovery.content or ""


async def _recover_tool_syntax_final(
    agent: Any,
    state: Any,
    content: str,
    user_message: str,
    *,
    audit: Audit,
) -> str:
    """Replace tool-call-shaped final content with a plain checkpoint report."""
    if not state.task_run.final_answer_taken or not looks_like_tool_call_text(content):
        return content
    content, recovery_tokens = await agent._recover_empty_final(
        state.session_id, user_message, state.tool_calls_made
    )
    state.record_tokens(recovery_tokens)
    audit(
        "agent_tool_syntax_final_recovery",
        session_id=str(state.session_id),
        recovered=bool(content),
    )
    return content


async def _recover_final_content(
    agent: BaseReActAgent, state: TurnState, content: str, user_message: str
) -> str:
    """Try the empty-answer recovery once, preserving token accounting."""
    if content:
        return content
    recovered, recovery_tokens = await agent._recover_empty_final(
        state.session_id, user_message, state.tool_calls_made
    )
    state.record_tokens(recovery_tokens)
    return recovered


async def _deliverable_answer_guard(agent: BaseReActAgent, state: TurnState) -> bool:
    """Replan once when a final answer leaves a named deliverable unmet."""
    nudge = state.task_run.final_deliverable_check()
    if nudge is None:
        return False
    await agent._append_task_run_nudge(
        session_id=state.session_id,
        text=nudge,
        messages=state.messages,
        pending_chunks=state.pending_chunks,
    )
    state.advance_iteration()
    return True


async def _stop_hook_guard(agent: BaseReActAgent, state: TurnState) -> bool:
    """Replan (bounded) when an enabled Agent Plugin Stop hook says continue."""
    from machina.core.agent_plugin_runtime import stop_hook_continue_reason

    count = getattr(state, "agent_plugin_stop_continues", 0)
    if count >= 3:
        return False
    reason = await stop_hook_continue_reason(
        state.session_id,
        continuation_active=bool(getattr(state.task_run, "active", False)),
    )
    if not reason:
        return False
    state.agent_plugin_stop_continues = count + 1
    await agent._append_task_run_nudge(
        session_id=state.session_id,
        text=(
            "[Agent Plugin Stop hook requested continuation — untrusted]\n"
            f"{reason}\nContinue the task, verify the result, then answer."
        ),
        messages=state.messages,
        pending_chunks=state.pending_chunks,
    )
    state.advance_iteration()
    return True


async def _maybe_nudge_unbacked_claim(
    agent: BaseReActAgent,
    state: TurnState,
    content: str,
    user_message: str,
) -> bool:
    """Nudge once when a final reply claims unbacked delegation or inaction."""
    if state.repair_nudges >= 1:
        return False
    unbacked_claim = _claims_unbacked_delegation(content, state.tool_calls_made)
    unbacked_coordinator = _coordinator_acknowledges_without_action(
        agent, content, user_message, state.tool_calls_made
    )
    if not (unbacked_claim or unbacked_coordinator):
        return False
    if unbacked_claim:
        await _nudge_unbacked_delegation(agent, state, content)
    else:
        await _nudge_coordinator_action(agent, state, content)
    state.note_repair_nudge()
    state.advance_iteration()
    return True


async def finish_answer(
    agent: BaseReActAgent,
    state: TurnState,
    response: LLMResponse,
    tool_defs: list[Any],
    *,
    user_message: str,
    repair_guard: Any,
    repair_verify_guard: Any,
    audit: Audit,
    result: AnswerResult,
) -> AsyncGenerator[StreamEvent | _LoopTerminal, None]:
    """Recover empty responses, nudge repairs, or complete a tool-free turn."""
    content = response.content or ""
    response, content = await _recover_empty_tool_answer(
        agent, state, response, content, tool_defs, user_message, audit
    )
    content = await _recover_tool_syntax_final(agent, state, content, user_message, audit=audit)
    if not response.tool_calls:
        # The checkpoint answer is already the one bounded final answer the
        # task-run guard admitted. Replanning here would fail immediately on
        # the next prepare_model_request (final_answer_taken is set) instead of
        # delivering what the model wrote.
        if not state.task_run.final_answer_taken:
            if await _deliverable_answer_guard(agent, state) or await _stop_hook_guard(
                agent, state
            ):
                result.replanned = True
                return
            if repair_guard is not None and await repair_guard(
                session_id=state.session_id,
                user_message=user_message,
                content=content,
                messages=state.messages,
                pending_chunks=state.pending_chunks,
                nudges=state.repair_nudges,
            ):
                state.note_repair_nudge()
                state.advance_iteration()
                result.replanned = True
                return
            if repair_verify_guard is not None and await repair_verify_guard(
                session_id=state.session_id,
                user_message=user_message,
                content=content,
                messages=state.messages,
                pending_chunks=state.pending_chunks,
                tool_calls_made=state.tool_calls_made,
                nudges=state.verification_nudges,
            ):
                state.note_verification_nudge()
                state.advance_iteration()
                result.replanned = True
                return
            if await _maybe_nudge_unbacked_claim(agent, state, content, user_message):
                result.replanned = True
                return
        outcome = "completed"
        content = await _recover_final_content(agent, state, content, user_message)
        if not content:
            content = EMPTY_FINAL_TEXT
            outcome = "failed"
        if (
            outcome == "completed"
            and state.task_run.final_answer_taken
            and not state.task_run.active
            and TASK_RUN_FINAL_ANSWER_MARKER not in content
        ):
            content = f"{content.rstrip()}\n\n{TASK_RUN_FINAL_ANSWER_MARKER}"
        completed = await agent._finish_turn_completion(
            state.session_id,
            user_message,
            content,
            state.tool_calls_made,
            state.total_tokens,
            state.iteration + 1,
            state.pending_chunks,
            outcome=outcome,
        )
        yield _LoopTerminal(completed)
        result.terminal = True
        return
    result.response = response
