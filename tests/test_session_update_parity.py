"""REST session edits and gateway rename/set-goal share one mutation service."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

import machina.core.session_service as session_service_module
import machina.core.turns as turns
from machina.api.routes.models import UpdateSessionRequest
from machina.api.routes.sessions import update_session
from machina.core.models import Session
from machina.gateway.errors import INVALID_PARAMS, TURN_IN_PROGRESS, RpcError
from machina.gateway.features.sessions import session_rename, session_set_goal


class _Manager:
    """In-memory session manager with the write methods the service calls."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.calls: list[tuple[str, str | dict | None]] = []

    async def get(self, _session_id: uuid.UUID) -> Session:
        return self.session

    async def update_state_fields(self, _session_id: uuid.UUID, fields: dict) -> None:
        self.calls.append(("emotion", fields["emotion"]))
        self.session.state.update(fields)

    async def set_title(self, _session_id: uuid.UUID, title: str) -> None:
        self.calls.append(("title", title))
        self.session.title = title

    async def set_goal(self, _session_id: uuid.UUID, goal: str) -> None:
        self.calls.append(("goal", goal))
        self.session.goal = goal


class _Gateway:
    def __init__(self, session: Session) -> None:
        self._session = session

    def require_db(self) -> None:
        return None

    async def get_session(self, _params: dict) -> Session:
        return self._session


@pytest.fixture
def manager(monkeypatch):
    import machina.api.routes.sessions as sessions_route

    session = Session(id=uuid.uuid4(), title="Before", goal="old goal", agent_id="harness")
    manager = _Manager(session)
    monkeypatch.setattr(session_service_module, "session_manager", manager)
    monkeypatch.setattr(sessions_route, "session_manager", manager)
    return manager


@pytest.fixture
def mutation(monkeypatch):
    """A free mutation claim; tests flip the token to simulate a live turn."""

    @asynccontextmanager
    async def scope(_session_id: uuid.UUID):
        yield scope.token

    scope.token = "mutation-token"
    monkeypatch.setattr(turns, "mutation_scope", scope)
    return scope


@pytest.mark.asyncio
async def test_rest_update_keeps_emotion_title_goal_order(manager, mutation) -> None:
    result = await update_session(
        manager.session.id,
        UpdateSessionRequest(title="After", goal="new goal", emotion="joy"),
    )

    assert manager.calls == [("emotion", "joy"), ("title", "After"), ("goal", "new goal")]
    assert result["session"]["id"] == str(manager.session.id)
    assert result["session"]["title"] == "After"
    assert manager.session.goal == "new goal"
    assert manager.session.state["emotion"] == "joy"


@pytest.mark.asyncio
async def test_gateway_rename_and_set_goal_use_the_same_mutation_claim(manager, mutation) -> None:
    renamed = await session_rename(_Gateway(manager.session), {"title": " Renamed "})
    goal = await session_set_goal(_Gateway(manager.session), {"goal": "ship it"})

    assert manager.calls == [("title", "Renamed"), ("goal", "ship it")]
    assert renamed["session"]["title"] == "Renamed"
    assert goal == {"goal": "ship it"}


@pytest.mark.asyncio
async def test_live_turn_keeps_each_transports_conflict_envelope(manager, mutation) -> None:
    mutation.token = None
    session_id = manager.session.id

    with pytest.raises(HTTPException) as rest_error:
        await update_session(session_id, UpdateSessionRequest(title="After"))
    with pytest.raises(RpcError) as rename_error:
        await session_rename(_Gateway(manager.session), {"title": "After"})
    with pytest.raises(RpcError) as goal_error:
        await session_set_goal(_Gateway(manager.session), {"goal": "after"})

    assert rest_error.value.status_code == 409
    assert rest_error.value.detail == "stop the running reply before changing this session"
    assert rename_error.value.code == TURN_IN_PROGRESS
    assert goal_error.value.code == TURN_IN_PROGRESS
    assert (
        rename_error.value.message
        == goal_error.value.message
        == "stop the running reply before changing this session"
    )
    assert manager.calls == []


@pytest.mark.asyncio
async def test_gateway_payload_validation_keeps_its_position_after_the_claim(
    manager, mutation
) -> None:
    mutation.token = None
    with pytest.raises(RpcError) as busy:
        await session_rename(_Gateway(manager.session), {"title": ""})
    assert busy.value.code == TURN_IN_PROGRESS

    mutation.token = "mutation-token"
    with pytest.raises(RpcError) as invalid:
        await session_rename(_Gateway(manager.session), {"title": ""})
    assert invalid.value.code == INVALID_PARAMS
    assert manager.calls == []


@pytest.mark.asyncio
async def test_unknown_emotion_stays_a_400_after_the_claim(manager, mutation) -> None:
    with pytest.raises(HTTPException) as error:
        await update_session(
            manager.session.id, UpdateSessionRequest(title="After", emotion="angry")
        )

    assert error.value.status_code == 400
    assert error.value.detail == "unknown emotion"
    assert manager.calls == []


@pytest.mark.asyncio
async def test_empty_emotion_clears_the_field(manager, mutation, monkeypatch) -> None:
    clearing = AsyncMock(return_value=None)
    monkeypatch.setattr(manager, "update_state_fields", clearing)

    await update_session(manager.session.id, UpdateSessionRequest(emotion=""))

    clearing.assert_awaited_once_with(manager.session.id, {"emotion": None})
