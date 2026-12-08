"""REST and gateway context reads share one view and one chunk serializer."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.api.routes.sessions import get_context
from machina.core.models import ContextChunk, Session
from machina.gateway.features.sessions import context_get

NOW = datetime(2026, 12, 8, tzinfo=UTC)
SECRET = "sk-" + "a" * 32


class _Gateway:
    def __init__(self, session: Session) -> None:
        self._session = session

    def require_db(self) -> None:
        return None

    async def get_session(self, _params: dict) -> Session:
        return self._session


def _session(session_id: uuid.UUID, goal: str) -> Session:
    return Session(id=session_id, agent_id="harness", goal=goal)


def _chunk(session_id: uuid.UUID, content: str, tokens: int) -> ContextChunk:
    return ContextChunk(
        id=uuid.uuid4(),
        session_id=session_id,
        agent_id="harness",
        chunk_type="assistant_message",
        payload={"content": content},
        token_count=tokens,
        created_at=NOW,
    )


@pytest.fixture
def context_read(monkeypatch):
    import machina.api.routes.sessions as sessions_route
    import machina.core.session_service as session_service_module

    session_id = uuid.uuid4()
    session = _session(session_id, f"ship it {SECRET}")
    chunks = [_chunk(session_id, f"reply with {SECRET}", 12), _chunk(session_id, "older", 3)]
    read_chunks = AsyncMock(return_value=chunks)
    monkeypatch.setattr(
        session_service_module,
        "context_manager",
        SimpleNamespace(
            get_chunks=read_chunks,
            get_token_usage=AsyncMock(return_value=15),
        ),
    )
    monkeypatch.setattr(
        session_service_module,
        "session_context_window",
        AsyncMock(return_value=128_000),
    )
    monkeypatch.setattr(
        sessions_route,
        "session_manager",
        SimpleNamespace(get=AsyncMock(return_value=session)),
    )
    return SimpleNamespace(
        session=session,
        chunks=chunks,
        read_chunks=read_chunks,
        route=sessions_route,
    )


@pytest.mark.asyncio
async def test_chunk_fields_and_totals_are_shared_while_each_shape_is_preserved(
    context_read,
) -> None:
    session = context_read.session

    rest = await get_context(str(session.id), limit=50)
    gateway = await context_get(_Gateway(session), {"sessionId": str(session.id), "limit": 50})

    assert [chunk["id"] for chunk in rest["chunks"]] == [
        str(chunk.id) for chunk in context_read.chunks
    ]
    assert [chunk["type"] for chunk in rest["chunks"]] == [
        chunk["type"] for chunk in gateway["chunks"]
    ]
    assert [
        {key: value for key, value in chunk.items() if key != "id"} for chunk in rest["chunks"]
    ] == gateway["chunks"]
    assert all(SECRET not in chunk["preview"] for chunk in rest["chunks"])
    assert rest["totalTokens"] == gateway["totalTokens"] == 15
    assert rest["budget"] == gateway["budget"] == 128_000
    assert context_read.read_chunks.await_args_list[0].kwargs == {
        "limit": 50,
        "include_embedding": False,
    }


@pytest.mark.asyncio
async def test_goal_redaction_stays_transport_specific(context_read) -> None:
    session = context_read.session

    rest = await get_context(str(session.id), limit=50)
    gateway = await context_get(_Gateway(session), {"sessionId": str(session.id), "limit": 50})

    assert rest["goal"] == "ship it [REDACTED_OPENAI_KEY]"
    assert gateway["goal"] == f"ship it {SECRET}"


@pytest.mark.asyncio
async def test_gateway_zero_limit_skips_the_chunk_read_but_keeps_totals(context_read) -> None:
    session = context_read.session

    result = await context_get(_Gateway(session), {"sessionId": str(session.id), "limit": 0})

    assert result == {"chunks": [], "totalTokens": 15, "budget": 128_000, "goal": session.goal}
    context_read.read_chunks.assert_not_awaited()
