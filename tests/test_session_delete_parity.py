"""REST and gateway session deletion share one service and one outcome."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from machina.api.routes.sessions import delete_session
from machina.core.session_service import SessionBusyError, session_service
from machina.gateway.errors import SESSION_NOT_FOUND, TURN_IN_PROGRESS, RpcError
from machina.gateway.features.sessions import session_delete
from machina.platform.plugin_runtime import HOOK_SESSION_END


class _Gateway:
    def __init__(self, session_id: uuid.UUID | None = None) -> None:
        self._session_id = session_id

    def require_db(self) -> None:
        return None

    async def get_session(self, _params: dict) -> SimpleNamespace:
        if self._session_id is None:
            raise RpcError(SESSION_NOT_FOUND, "session not found")
        return SimpleNamespace(id=self._session_id)


@pytest.fixture
def claims(monkeypatch):
    import machina.core.turns as turns

    turn_active = AsyncMock(return_value=False)
    begin_mutation = AsyncMock(return_value="mutation-token")
    end_mutation = AsyncMock(return_value=True)
    monkeypatch.setattr(turns, "turn_active", turn_active)
    monkeypatch.setattr(turns, "begin_mutation", begin_mutation)
    monkeypatch.setattr(turns, "end_mutation", end_mutation)
    return SimpleNamespace(
        turn_active=turn_active,
        begin_mutation=begin_mutation,
        end_mutation=end_mutation,
    )


@pytest.fixture
def delete(monkeypatch):
    import machina.core.session_service as session_service_module

    manager = SimpleNamespace(delete=AsyncMock(return_value=True))
    monkeypatch.setattr(session_service_module, "session_manager", manager)
    return manager.delete


@pytest.fixture
def hooks(monkeypatch):
    import machina.platform.plugin_runtime as plugin_runtime

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        plugin_runtime,
        "emit_plugin_hook",
        lambda event, payload: emitted.append((event, payload)),
    )
    return emitted


@pytest.mark.asyncio
async def test_success_returns_the_same_result_and_hook_on_both_transports(
    claims, delete, hooks
) -> None:
    rest_id = uuid.uuid4()
    gateway_id = uuid.uuid4()

    rest = await delete_session(rest_id)
    gateway = await session_delete(_Gateway(gateway_id), {})

    assert rest == gateway == {"deleted": True}
    assert [call.args[0] for call in delete.await_args_list] == [rest_id, gateway_id]
    assert claims.begin_mutation.await_count == 2
    assert claims.end_mutation.await_count == 2
    assert hooks == [
        (HOOK_SESSION_END, {"sessionId": str(rest_id), "deleted": True}),
        (HOOK_SESSION_END, {"sessionId": str(gateway_id), "deleted": True}),
    ]


@pytest.mark.asyncio
async def test_missing_session_keeps_native_not_found_envelopes(claims, delete, hooks) -> None:
    delete.return_value = False
    rest_id = uuid.uuid4()

    with pytest.raises(HTTPException) as rest_error:
        await delete_session(rest_id)
    with pytest.raises(RpcError) as gateway_error:
        await session_delete(_Gateway(None), {})

    assert rest_error.value.status_code == 404
    assert rest_error.value.detail == "session not found"
    assert gateway_error.value.code == SESSION_NOT_FOUND
    assert delete.await_count == 1
    assert hooks == []


@pytest.mark.asyncio
async def test_live_turn_rejects_before_any_delete_on_both_transports(
    claims, delete, hooks
) -> None:
    claims.turn_active.return_value = True
    session_id = uuid.uuid4()

    with pytest.raises(HTTPException) as rest_error:
        await delete_session(session_id)
    with pytest.raises(RpcError) as gateway_error:
        await session_delete(_Gateway(session_id), {})

    assert rest_error.value.status_code == 409
    assert rest_error.value.detail == "a turn is already running for this session"
    assert gateway_error.value.code == TURN_IN_PROGRESS
    assert gateway_error.value.message == "stop the running reply before deleting this session"
    delete.assert_not_awaited()
    claims.begin_mutation.assert_not_awaited()
    assert hooks == []


@pytest.mark.asyncio
async def test_unavailable_mutation_claim_keeps_the_same_conflict_envelopes(
    claims, delete, hooks
) -> None:
    claims.begin_mutation.return_value = None
    session_id = uuid.uuid4()

    with pytest.raises(HTTPException) as rest_error:
        await delete_session(session_id)
    with pytest.raises(RpcError) as gateway_error:
        await session_delete(_Gateway(session_id), {})

    assert rest_error.value.status_code == 409
    assert gateway_error.value.code == TURN_IN_PROGRESS
    delete.assert_not_awaited()
    claims.end_mutation.assert_not_awaited()
    assert hooks == []


@pytest.mark.asyncio
async def test_turn_admitted_after_the_claim_rejects_and_releases_the_claim(
    claims, delete, hooks
) -> None:
    claims.turn_active.side_effect = [False, True]
    session_id = uuid.uuid4()

    with pytest.raises(SessionBusyError):
        await session_service.delete(session_id)

    delete.assert_not_awaited()
    claims.end_mutation.assert_awaited_once_with(session_id, "mutation-token")
    assert hooks == []
