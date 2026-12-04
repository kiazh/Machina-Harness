"""A truncated provider stream resumes from its partial text at the turn layer."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core.models import StreamEvent
from machina.core.provider.transport import TruncatedStreamError
from machina.core.react_phases import (
    MAX_STREAM_RECOVERIES,
    ModelPlan,
    ModelResult,
    run_model_step,
)
from machina.core.task_run import TaskRunPolicy
from machina.core.turn_state import TurnBudget, TurnState


def _state() -> TurnState:
    return TurnState(
        session_id=uuid.uuid4(),
        messages=[{"role": "user", "content": "Write eval.scm"}],
        pending_chunks=[],
        task_run=TaskRunPolicy(""),
        budget=TurnBudget.for_turn(""),
    )


def _plan(state: TurnState) -> ModelPlan:
    return ModelPlan(
        gate=SimpleNamespace(messages=state.messages),
        tool_defs=[],
    )


@pytest.mark.asyncio
async def test_truncated_stream_resumes_from_partial_text() -> None:
    state = _state()

    async def stream(**_kwargs):
        yield StreamEvent(
            type="text", content="I now have the full picture. Let me write the file."
        )
        raise TruncatedStreamError("stream ended without a terminal frame")

    agent = SimpleNamespace(
        agent_id="harness",
        _stream_llm_with_retry=stream,
    )
    result = ModelResult()

    events = [
        event
        async for event in run_model_step(
            agent,
            state,
            _plan(state),
            stream=True,
            metrics=SimpleNamespace(),
            audit=lambda *args, **kwargs: None,
            result=result,
        )
    ]

    assert result.replanned is True
    assert result.terminal is False
    assert state.stream_recoveries == 1
    assert events[0].type == "text"
    assert state.messages[-2]["role"] == "assistant"
    assert "Let me write the file" in state.messages[-2]["content"]
    assert state.messages[-1]["role"] == "user"
    assert "cut off" in state.messages[-1]["content"]
    assert state.pending_chunks[-1]["payload"]["interrupted"] is True


@pytest.mark.asyncio
async def test_truncated_stream_fails_after_the_recovery_bound() -> None:
    state = _state()
    state.stream_recoveries = MAX_STREAM_RECOVERIES

    async def stream(**_kwargs):
        yield StreamEvent(type="text", content="partial")
        raise TruncatedStreamError("stream ended without a terminal frame")

    agent = SimpleNamespace(
        agent_id="harness",
        provider=object(),
        _stream_llm_with_retry=stream,
        _flush_pending_chunks=AsyncMock(),
        _schedule_memory_consolidation=lambda *args: None,
    )
    result = ModelResult()

    _ = [
        event
        async for event in run_model_step(
            agent,
            state,
            _plan(state),
            stream=True,
            metrics=SimpleNamespace(),
            audit=lambda *args, **kwargs: None,
            result=result,
        )
    ]

    assert result.terminal is True
    assert state.stream_recoveries == MAX_STREAM_RECOVERIES
    assert agent._flush_pending_chunks.await_count == 1
