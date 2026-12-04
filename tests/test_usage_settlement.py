"""Settlement failures must never discard a successful provider answer (F1)."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core import turn_phases as turn_phases_module
from machina.core import usage as usage_module
from machina.core.exceptions import UsageBudgetExceededError
from machina.core.llm_calls import LLMCaller
from machina.core.models import LLMResponse, StreamEvent
from machina.core.turn_phases import TurnPhases


@pytest.mark.asyncio
async def test_rsi_discovery_reserves_at_most_50k_per_session(disposable_postgres, monkeypatch):
    monkeypatch.setattr(usage_module, "db", disposable_postgres)
    monkeypatch.setattr(usage_module, "_limits", dict)
    monkeypatch.setattr(usage_module, "_estimate_tokens", lambda _m, _t, limit: limit)
    session_id = uuid.uuid4()

    async def reserve(limit, purpose, session=session_id):
        return await usage_module.usage_store.reserve(
            session, "harness", "fixture", "fixture", [], [], limit, purpose=purpose
        )

    concurrent = await asyncio.gather(
        reserve(30_000, "skill_learning"),
        reserve(30_000, "skill_learning"),
        return_exceptions=True,
    )
    assert sum(isinstance(value, uuid.UUID) for value in concurrent) == 1
    assert sum(isinstance(value, UsageBudgetExceededError) for value in concurrent) == 1
    assert await reserve(20_000, "skill_learning")
    with pytest.raises(UsageBudgetExceededError, match="RSI discovery.*50000 limit"):
        await reserve(1, "skill_learning")
    assert await reserve(90_000, "agent")
    assert await reserve(50_000, "skill_learning", uuid.uuid4())


def _response() -> LLMResponse:
    return LLMResponse(
        model="fixture-model",
        content="The answer is 42.",
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    )


def _agent(flush: AsyncMock) -> SimpleNamespace:
    return SimpleNamespace(
        agent_id="harness",
        _flush_pending_chunks=flush,
        _schedule_memory_consolidation=lambda *_args: None,
        _schedule_learning_review=lambda *_args: None,
    )


def _patch_ledger(monkeypatch, *, finish_error: Exception | None = None) -> None:
    async def reserve(*_args, **_kwargs):
        return uuid.uuid4()

    async def finish(*_args, **_kwargs):
        if finish_error is not None:
            raise finish_error
        return True

    monkeypatch.setattr(usage_module.usage_store, "reserve", reserve)
    monkeypatch.setattr(usage_module.usage_store, "finish", finish)


def _patch_completion_sinks(
    monkeypatch, *, update_error: Exception | None = None, accepted_error: Exception | None = None
) -> None:
    async def update_activity(_session_id):
        if update_error is not None:
            raise update_error

    async def mark_accepted(*_args, **_kwargs):
        if accepted_error is not None:
            raise accepted_error

    monkeypatch.setattr(
        turn_phases_module,
        "session_manager",
        SimpleNamespace(update_activity=update_activity),
    )
    monkeypatch.setattr(turn_phases_module, "mark_turn_accepted", mark_accepted)
    monkeypatch.setattr(turn_phases_module, "audit_log", lambda *_args, **_kwargs: None)


@pytest.mark.asyncio
async def test_settlement_failure_keeps_a_completed_answer_and_tokens(monkeypatch):
    session_id = uuid.uuid4()
    response = _response()
    provider = SimpleNamespace(
        model="fixture-model",
        complete=AsyncMock(return_value=response),
    )
    _patch_ledger(monkeypatch, finish_error=RuntimeError("ledger unavailable"))
    _patch_completion_sinks(monkeypatch)

    completed_response = await usage_module.usage_store.complete_call(
        provider,
        session_id,
        "harness",
        [{"role": "user", "content": "What is the answer?"}],
    )

    assert completed_response is response
    agent = _agent(AsyncMock(return_value=True))
    completed = await TurnPhases(agent).finish_turn_completion(
        session_id,
        "What is the answer?",
        completed_response.content,
        [],
        completed_response.usage["total_tokens"],
        1,
        [],
    )
    assert completed.outcome == "completed"
    assert completed.content == "The answer is 42."
    assert completed.tokens_used == 15


@pytest.mark.asyncio
async def test_settlement_cancellation_is_recorded_and_answer_kept(monkeypatch):
    boundaries: list[str] = []
    monkeypatch.setattr(
        usage_module, "record_failure", lambda boundary, _error: boundaries.append(boundary)
    )

    async def reserve(*_args, **_kwargs):
        return uuid.uuid4()

    async def cancelled_finish(*_args, **_kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(usage_module.usage_store, "reserve", reserve)
    monkeypatch.setattr(usage_module.usage_store, "finish", cancelled_finish)
    response = _response()
    provider = SimpleNamespace(model=response.model, complete=AsyncMock(return_value=response))

    completed = await usage_module.usage_store.complete_call(
        provider,
        uuid.uuid4(),
        "harness",
        [{"role": "user", "content": "What is the answer?"}],
    )

    assert completed is response
    assert "usage.settle" in boundaries


@pytest.mark.asyncio
async def test_stream_settlement_failure_does_not_break_the_done_event(monkeypatch):
    session_id = uuid.uuid4()
    response = _response()

    class _StreamProvider:
        model = "fixture-model"

        async def stream_complete(self, *_args, **_kwargs):
            yield StreamEvent(type="done", response=response)

    async def prepare_stream(_agent, _session_id, messages, _tools):
        return messages

    _patch_ledger(monkeypatch, finish_error=RuntimeError("ledger unavailable"))
    monkeypatch.setattr(usage_module.usage_store, "prepare_stream", prepare_stream)

    events = [
        event
        async for event in LLMCaller(_StreamProvider(), "harness").stream(
            [{"role": "user", "content": "What is the answer?"}],
            [],
            session_id=session_id,
        )
    ]

    assert [event.type for event in events] == ["done"]
    assert events[0].response is response


@pytest.mark.asyncio
async def test_attribution_failure_still_returns_the_completed_answer(monkeypatch):
    session_id = uuid.uuid4()
    _patch_completion_sinks(
        monkeypatch,
        update_error=RuntimeError("activity write failed"),
        accepted_error=RuntimeError("accepted write failed"),
    )

    completed = await TurnPhases(_agent(AsyncMock(return_value=True))).finish_turn_completion(
        session_id,
        "What is the answer?",
        "The answer is 42.",
        [],
        15,
        1,
        [],
    )

    assert completed.outcome == "completed"
    assert completed.tokens_used == 15
