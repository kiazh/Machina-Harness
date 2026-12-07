"""A2A cancellation never reports a terminal state the claim contradicts."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.api.routes import a2a
from machina.gateway.errors import RpcError


def _request(cancelled: bool):
    class Gateway:
        async def call(self, method, params):
            assert method == "prompt.cancel"
            return {"cancelled": cancelled}

    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(gateway=Gateway())))


@pytest.mark.asyncio
async def test_cancel_rejects_when_the_durable_claim_is_still_live(monkeypatch):
    session_id = uuid.uuid4()
    monkeypatch.setattr(a2a, "turn_active", lambda _sid: _true())
    markers: list[str] = []

    async def record_marker(_sid, state):
        markers.append(state)

    monkeypatch.setattr(a2a, "_update_marker", record_marker)

    with pytest.raises(RpcError, match="still working"):
        await a2a._cancel(_request(False), {"id": str(session_id)})
    assert markers == []


@pytest.mark.asyncio
async def test_cancel_waits_for_claim_release_before_reporting_canceled(monkeypatch):
    session_id = uuid.uuid4()
    states = iter([True, True, False])

    async def active(_sid):
        return next(states, False)

    monkeypatch.setattr(a2a, "turn_active", active)
    markers: list[str] = []

    async def record_marker(_sid, state):
        markers.append(state)

    async def task_state(_sid):
        return "completed", {"updatedAt": "now"}

    async def no_history(_sid):
        return []

    monkeypatch.setattr(a2a, "_update_marker", record_marker)
    monkeypatch.setattr(a2a, "_task_state", task_state)
    monkeypatch.setattr(a2a, "_history", no_history)

    task = await a2a._cancel(_request(True), {"id": str(session_id)})

    assert markers == ["canceled"]
    assert task["status"]["state"] == "canceled"


async def _true():
    return True
