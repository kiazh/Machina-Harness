"""A2A requests are bounded and message ids are idempotent."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.api.routes import a2a


class _HugeRequest:
    async def stream(self):
        yield b"x" * (a2a._MAX_A2A_BODY_BYTES + 1)


@pytest.mark.asyncio
async def test_dispatch_rejects_an_oversized_body_before_parsing():
    response = await a2a.a2a_dispatch(_HugeRequest())
    assert response["error"]["code"] == -32600
    assert "too large" in response["error"]["message"]


@pytest.mark.asyncio
async def test_duplicate_message_id_returns_the_existing_task_without_a_turn(
    monkeypatch,
):
    session_id = uuid.uuid4()

    class Gateway:
        async def call(self, *args, **kwargs):
            raise AssertionError("duplicate message must not start a turn")

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(gateway=Gateway())))

    async def existing(_message_id):
        return session_id

    async def current(sid):
        return {"id": str(sid), "status": {"state": "completed"}}

    monkeypatch.setattr(a2a, "_message_session", existing)
    monkeypatch.setattr(a2a, "_current_task", current)

    task = await a2a._send(
        request,
        {
            "message": {
                "messageId": "message-1",
                "parts": [{"kind": "text", "text": "hello"}],
            }
        },
    )

    assert task["id"] == str(session_id)


@pytest.mark.asyncio
async def test_failed_prompt_releases_the_message_claim(monkeypatch):
    session_id = uuid.uuid4()

    class Gateway:
        async def call(self, method, params):
            if method == "session.create":
                return {"session": {"id": str(session_id)}}
            raise RuntimeError("prompt failed")

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(gateway=Gateway())))
    released: list[tuple[str, uuid.UUID]] = []

    async def no_existing(_message_id):
        return None

    async def claim(_message_id, _session_id):
        return True

    async def marker(_session_id, _state, _message_id=""):
        return None

    async def release(message_id, sid):
        released.append((message_id, sid))

    monkeypatch.setattr(a2a, "_message_session", no_existing)
    monkeypatch.setattr(a2a, "_claim_message", claim)
    monkeypatch.setattr(a2a, "_update_marker", marker)
    monkeypatch.setattr(a2a, "_release_message", release)

    with pytest.raises(RuntimeError, match="prompt failed"):
        await a2a._send(
            request,
            {
                "message": {
                    "messageId": "message-fail",
                    "parts": [{"kind": "text", "text": "hello"}],
                }
            },
        )

    assert released == [("message-fail", session_id)]


@pytest.mark.asyncio
async def test_message_claim_is_unique(disposable_postgres, monkeypatch):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    first = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    second = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )

    assert await a2a._claim_message("m-1", first) is True
    assert await a2a._claim_message("m-1", second) is False
    assert await a2a._message_session("m-1") == first
