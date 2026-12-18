"""Post-response accounting and steering for one model step.

``record_stream_usage`` is the exact billed-usage event builder the stream phase
used. ``finish_model_response`` owns the shared tail after a provider response:
persist assistant text when remote steering is pending, apply step steering,
and replace tool calls with the queued-worker acknowledgement when the turn
already handed work off.
"""

from __future__ import annotations

from typing import Any

from machina.core.models import LLMResponse, StreamEvent
from machina.core.request_gate import RequestGate
from machina.core.turn_state import TurnState

__all__ = ["finish_model_response", "record_stream_usage"]


def record_stream_usage(
    state: TurnState,
    response: LLMResponse,
    gate: RequestGate,
    metrics: Any,
) -> StreamEvent:
    """Record one billed stream response and build its token-usage event."""
    usage = response.usage
    state.record_usage(usage)
    prompt_tokens = usage.get("prompt_tokens", 0) or 0
    completion_tokens = usage.get("completion_tokens", 0) or 0
    metrics.record_tokens(str(state.session_id), prompt_tokens, completion_tokens)
    context_tokens = int(usage.get("context_tokens", 0) or 0)
    if not context_tokens:
        context_tokens = prompt_tokens + completion_tokens if prompt_tokens else gate.request_tokens
    context_percent: float | int | None = usage.get("context_usage_percentage")
    if not isinstance(context_percent, (int, float)) or isinstance(context_percent, bool):
        context_percent = (
            100 * context_tokens / gate.effective_budget if gate.effective_budget > 0 else None
        )
    credits = response.usage.get("credits_used")
    return StreamEvent(
        type="token_usage",
        tokens_used=usage.get("total_tokens", 0),
        completion_tokens=completion_tokens,
        context_tokens=context_tokens,
        context_usage_percentage=context_percent,
        credits_used=(
            float(credits)
            if isinstance(credits, (int, float)) and not isinstance(credits, bool)
            else None
        ),
    )


async def finish_model_response(
    agent: Any,
    state: TurnState,
    response: LLMResponse,
    queued_workers: int,
) -> bool:
    """Apply the post-response steering tail; return True when replanning."""
    from machina.core.steering import apply_steering, pending_remote_steering, pending_steering

    if response.content and (
        pending_steering(state.session_id) or await pending_remote_steering(state.session_id)
    ):
        await agent._append_assistant_content(
            state.session_id, response.content, state.pending_chunks
        )
        await agent._flush_pending_chunks(state.pending_chunks)
    if await apply_steering(state.session_id, agent.agent_id, state.messages):
        return True
    if queued_workers:
        response.tool_calls = []
        if not (response.content or "").strip():
            response.content = (
                "I’ve handed that to a worker. You can keep talking to me while it runs."
                if queued_workers == 1
                else f"I’ve queued {queued_workers} workers. You can keep talking to me while they run."
            )
    return False
