"""REST approvals and the gateway share one approval service and outcome."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from machina.api.routes.approvals import list_approvals, resolve_approval
from machina.api.routes.models import ResolveApprovalRequest
from machina.api.routes.shared import _rpc_http_status
from machina.gateway.errors import INVALID_PARAMS, RpcError
from machina.gateway.features.mode import approvals_list, approvals_resolve
from machina.permissions import store as permissions


class _Gateway:
    def __init__(self, session_id: uuid.UUID | None = None) -> None:
        self._session_id = session_id
        self._pending_approvals: dict[str, object] = {}
        self.writes: list[dict] = []

    def require_db(self) -> None:
        return None

    async def get_session(self, _params: dict) -> SimpleNamespace:
        return SimpleNamespace(id=self._session_id)

    def _write(self, payload: dict) -> None:
        self.writes.append(payload)

    def event_payload(self, event_type: str, session_id: str, turn_id: str, **fields) -> dict:
        return {
            "type": event_type,
            "sessionId": session_id,
            "turnId": turn_id,
            **fields,
        }


def _request(session_id: uuid.UUID, *, request_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        request_id=request_id or f"req-{uuid.uuid4().hex}",
        session_id=str(session_id),
        turn_id="turn-1",
        agent_id="harness",
        operation="tool.exec",
        network=[],
        targets=["workspace"],
        digest=f"digest-{uuid.uuid4().hex}",
        argv=["echo", "hello"],
        backend="host",
        mode="ask",
        workspace_root="/workspace",
        content_preview="echo hello",
    )


@pytest.fixture
def memory_store(monkeypatch):
    async def no_db():
        return None

    monkeypatch.setattr(permissions, "_db", no_db)
    monkeypatch.setattr(permissions, "_mem", permissions._MemoryStore())


@pytest.mark.asyncio
async def test_rest_and_gateway_list_pending_are_identical(memory_store, monkeypatch):
    import machina.api.routes.approvals as approvals_route

    session_id = uuid.uuid4()
    request = _request(session_id)
    await permissions.create_approval(request, "operator")
    monkeypatch.setattr(
        approvals_route,
        "session_manager",
        SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(id=session_id))),
    )

    rest = await list_approvals(session_id)
    gateway = await approvals_list(_Gateway(session_id), {"sessionId": str(session_id)})

    assert rest == gateway
    assert [card["request_id"] for card in rest["approvals"]] == [request.request_id]


@pytest.mark.asyncio
async def test_rest_and_gateway_resolve_apply_the_same_decision(memory_store):
    rest_session = uuid.uuid4()
    gateway_session = uuid.uuid4()
    rest_request = _request(rest_session)
    gateway_request = _request(gateway_session)
    await permissions.create_approval(rest_request, "operator")
    await permissions.create_approval(gateway_request, "operator")

    rest = await resolve_approval(
        rest_request.request_id,
        ResolveApprovalRequest(
            verdict="approved",
            sessionId=rest_session,
            grant="session",
        ),
        principal="operator",
    )
    gateway = await approvals_resolve(
        _Gateway(),
        {
            "requestId": gateway_request.request_id,
            "sessionId": str(gateway_session),
            "verdict": "approved",
            "grant": "session",
        },
    )

    assert rest["approval"]["status"] == gateway["approval"]["status"] == "approved"
    assert rest["continuation"] == f"/api/v1/approvals/{rest_request.request_id}/resume"
    assert (await permissions.get_approval(rest_request.request_id))["status"] == "approved"
    assert (await permissions.get_approval(gateway_request.request_id))["status"] == "approved"
    rest_grants = await permissions.list_grants(str(rest_session))
    gateway_grants = await permissions.list_grants(str(gateway_session))
    assert [grant["capability"] for grant in rest_grants] == [
        grant["capability"] for grant in gateway_grants
    ]


@pytest.mark.asyncio
async def test_cross_session_resolution_is_rejected_on_both_transports(memory_store):
    owner = uuid.uuid4()
    other = uuid.uuid4()
    request = _request(owner)
    await permissions.create_approval(request, "operator")

    with pytest.raises(HTTPException) as rest_error:
        await resolve_approval(
            request.request_id,
            ResolveApprovalRequest(verdict="approved", sessionId=other),
            principal="operator",
        )
    with pytest.raises(RpcError) as gateway_error:
        await approvals_resolve(
            _Gateway(),
            {
                "requestId": request.request_id,
                "sessionId": str(other),
                "verdict": "approved",
            },
        )

    assert rest_error.value.status_code == 403
    assert gateway_error.value.code == INVALID_PARAMS
    assert rest_error.value.detail == gateway_error.value.message
    assert (await permissions.get_approval(request.request_id))["status"] == "pending"


@pytest.mark.asyncio
async def test_invalid_verdict_maps_to_the_same_http_status_on_both_transports(memory_store):
    session_id = uuid.uuid4()
    request = _request(session_id)
    await permissions.create_approval(request, "operator")

    with pytest.raises(HTTPException) as rest_error:
        await resolve_approval(
            request.request_id,
            ResolveApprovalRequest(verdict="maybe", sessionId=session_id),
            principal="operator",
        )
    with pytest.raises(RpcError) as gateway_error:
        await approvals_resolve(
            _Gateway(),
            {
                "requestId": request.request_id,
                "sessionId": str(session_id),
                "verdict": "maybe",
            },
        )

    assert rest_error.value.status_code == _rpc_http_status(gateway_error.value.code) == 400
    assert rest_error.value.detail == gateway_error.value.message
