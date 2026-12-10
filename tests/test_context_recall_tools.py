"""Model-facing folded-context search and exact read."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core.exceptions import ToolError
from machina.core.models import ContextChunk
from machina.tools import context_recall


def _chunk(session_id: uuid.UUID, *, agent_id: str = "harness") -> ContextChunk:
    return ContextChunk(
        id=uuid.uuid4(),
        session_id=session_id,
        agent_id=agent_id,
        chunk_type="user_message",
        payload={"content": "deploy the service with rollback"},
    )


@pytest.mark.asyncio
async def test_context_search_returns_ids_and_excerpts(monkeypatch) -> None:
    session_id = uuid.uuid4()
    chunk = _chunk(session_id)
    monkeypatch.setattr(
        context_recall, "active_agent_scope", AsyncMock(return_value=("harness", session_id))
    )
    monkeypatch.setattr(
        "machina.core.session.session_manager.get",
        AsyncMock(return_value=SimpleNamespace(agent_id="harness", state={})),
    )
    monkeypatch.setattr(
        "machina.core.context.context_manager.search_archive_text",
        AsyncMock(return_value=[(chunk, 0.9)]),
    )

    result = await context_recall.context_search("deploy")

    assert str(chunk.id) in result
    assert "rollback" in result
    assert "context_read" in result


@pytest.mark.asyncio
async def test_context_search_no_hits(monkeypatch) -> None:
    session_id = uuid.uuid4()
    monkeypatch.setattr(
        context_recall, "active_agent_scope", AsyncMock(return_value=("harness", session_id))
    )
    monkeypatch.setattr(
        "machina.core.session.session_manager.get",
        AsyncMock(return_value=SimpleNamespace(agent_id="harness", state={})),
    )
    monkeypatch.setattr(
        "machina.core.context.context_manager.search_archive_text",
        AsyncMock(return_value=[]),
    )

    assert await context_recall.context_search("missing") == "No matching folded context."


@pytest.mark.asyncio
async def test_context_read_returns_the_stored_chunk(monkeypatch) -> None:
    session_id = uuid.uuid4()
    chunk = _chunk(session_id)
    monkeypatch.setattr(
        context_recall, "active_agent_scope", AsyncMock(return_value=("harness", session_id))
    )
    monkeypatch.setattr(
        "machina.core.context.context_manager.get_chunk",
        AsyncMock(return_value=chunk),
    )

    result = await context_recall.context_read(str(chunk.id), limit=200)

    assert "rollback" in result
    assert str(chunk.id) in result


@pytest.mark.asyncio
async def test_context_read_rejects_another_agents_chunk(monkeypatch) -> None:
    session_id = uuid.uuid4()
    chunk = _chunk(session_id, agent_id="someone-else")
    monkeypatch.setattr(
        context_recall, "active_agent_scope", AsyncMock(return_value=("harness", session_id))
    )
    monkeypatch.setattr(
        "machina.core.context.context_manager.get_chunk",
        AsyncMock(return_value=chunk),
    )

    with pytest.raises(ToolError, match="not found in this session"):
        await context_recall.context_read(str(chunk.id))
