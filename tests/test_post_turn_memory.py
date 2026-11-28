import asyncio
import uuid
from types import SimpleNamespace

import pytest

from machina.core import post_turn
from machina.core.background_tasks import join_agent_background_tasks
from machina.memory.consolidator import MemoryConsolidator


@pytest.mark.asyncio
async def test_memory_extraction_owns_its_provider_after_foreground_close(monkeypatch):
    waiting = asyncio.Event()
    release = asyncio.Event()
    closed = asyncio.Event()

    class Provider:
        async def close(self):
            closed.set()

    provider = Provider()
    foreground = object()
    session_id = uuid.uuid4()
    open_calls = []

    def create_provider():
        open_calls.append(provider)
        return provider

    async def complete(active_provider, active_session, agent_id, **kwargs):
        assert active_provider is provider
        assert active_session == session_id
        assert agent_id == "harness"
        assert kwargs["purpose"] == "memory_consolidation"
        waiting.set()
        await release.wait()
        return SimpleNamespace(content="[]")

    monkeypatch.setattr("machina.core.usage.usage_store.complete_call", complete)
    monkeypatch.setattr(post_turn.config, "get", lambda _: True)
    consolidator = MemoryConsolidator(provider_factory=create_provider)

    async def consolidate(*, session_id, agent_id, **_kwargs):
        return await consolidator._extract_memories(
            "A completed conversation", session_id, agent_id
        )

    monkeypatch.setattr(consolidator, "consolidate_session", consolidate)
    turn = SimpleNamespace(_consolidation_tasks=set(), _learning_tasks=set())
    workflow = post_turn.PostTurn(
        agent_id="harness",
        consolidator=consolidator,
        provider=foreground,
        delegated=False,
        consolidation_tasks=turn._consolidation_tasks,
        learning_tasks=turn._learning_tasks,
    )
    assert not open_calls
    workflow.schedule_consolidation(session_id)
    background = post_turn.consolidation_inflight[str(session_id)]
    try:
        await asyncio.wait_for(waiting.wait(), 1)
        assert await join_agent_background_tasks(turn, timeout=0) == 0
        assert not background.done()
        assert not closed.is_set()
        workflow.schedule_consolidation(session_id)
        assert post_turn.consolidation_inflight[str(session_id)] is background
    finally:
        release.set()
        await asyncio.wait_for(background, 1)
    assert closed.is_set()
    assert len(open_calls) == 1
