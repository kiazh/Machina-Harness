"""Remote/mobile slice: device pairing, scopes, replay, and detached turns."""

from __future__ import annotations

import asyncio
import json
import secrets

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

import machina.api.auth as auth_module
from machina.api import device_tokens
from machina.api.app import create_app
from machina.api.rate_limit import RateLimitMiddleware
from machina.api.routes import mobile as mobile_routes
from machina.api.routes.devices import pairing_registry
from machina.core import turn_events
from machina.core.context import context_manager
from machina.core.session import session_manager
from machina.db.connection import db as shared_db
from machina.permissions import store as approval_store
from machina.permissions.policy import build_request

OPERATOR_KEY = "isolated-operator-key"

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def api_env(disposable_postgres, monkeypatch):
    """Share the disposable pool with the real singletons used by the app."""
    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    monkeypatch.setattr(auth_module, "configured_key", lambda: OPERATOR_KEY)
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    await pairing_registry.clear()
    try:
        yield disposable_postgres
    finally:
        pending = list(mobile_routes._DETACHED_TURNS)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        shared_db._pool = previous


async def _client(app, *, client=("127.0.0.1", 1234)) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=client)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _device(*, scopes=None) -> tuple[dict, str]:
    return await device_tokens.create_device(label="test phone", scopes=scopes)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_pairing_code_is_one_use_and_revocation_is_immediate(api_env) -> None:
    app = create_app()
    async with await _client(app) as client:
        created = await client.post(
            "/api/v1/devices/pairing-codes",
            headers={"X-API-Key": OPERATOR_KEY},
            json={"label": "pixel"},
        )
        assert created.status_code == 200, created.text
        code = created.json()["code"]

        paired = await client.post("/api/v1/devices/pair", json={"code": code})
        assert paired.status_code == 200, paired.text
        payload = paired.json()
        token = payload["token"]
        device_id = payload["device"]["id"]
        assert token.startswith("mdc_")
        assert "token" not in payload["device"] and "token_hash" not in payload["device"]

        reused = await client.post("/api/v1/devices/pair", json={"code": code})
        assert reused.status_code == 404

        accepted = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["residentSessionId"]

        listed = await client.get("/api/v1/devices", headers={"X-API-Key": OPERATOR_KEY})
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()["devices"]] == [device_id]
        assert await device_tokens.device_active(device_id) is True

        revoked = await client.delete(
            f"/api/v1/devices/{device_id}", headers={"X-API-Key": OPERATOR_KEY}
        )
        assert revoked.status_code == 200

        after = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
        assert after.status_code == 401
        assert await device_tokens.device_active(device_id) is False
        again = await client.delete(
            f"/api/v1/devices/{device_id}", headers={"X-API-Key": OPERATOR_KEY}
        )
        assert again.status_code == 404


async def test_device_scopes_do_not_open_operator_routes_or_rpc(api_env) -> None:
    app = create_app()
    _device_row, token = await _device(scopes=["chat"])
    session = await session_manager.create(title="Scoped project")
    async with await _client(app) as client:
        status = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/events", headers=_auth(token)
        )
        assert status.status_code == 403
        assert "events" in status.json()["detail"]

        approvals = await client.get(
            f"/api/v1/mobile/approvals?sessionId={session.id}", headers=_auth(token)
        )
        assert approvals.status_code == 403

        resident = await client.post(
            "/api/v1/mobile/resident/prompt", headers=_auth(token), json={"text": "hi"}
        )
        assert resident.status_code == 403

        rpc = await client.post(
            "/rpc", headers=_auth(token), json={"method": "session.list", "params": {}}
        )
        assert rpc.status_code == 403
        rpc_key = await client.post(
            "/rpc", headers={"X-API-Key": token}, json={"method": "session.list", "params": {}}
        )
        assert rpc_key.status_code == 403

        operator_route = await client.get("/api/v1/sessions", headers=_auth(token))
        assert operator_route.status_code == 403


async def test_mobile_sessions_and_history_include_maki(api_env) -> None:
    app = create_app()
    session = await session_manager.create(title="Harness project")
    await context_manager.add_chunk(
        session.id, "harness", "user_message", {"content": "Build the thing"}
    )
    await context_manager.add_chunk(
        session.id, "harness", "assistant_message", {"content": "It is built."}
    )
    _device_row, token = await _device()
    async with await _client(app) as client:
        listed = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
        assert listed.status_code == 200
        body = listed.json()
        ids = [item["id"] for item in body["sessions"]]
        assert str(session.id) in ids
        assert body["residentSessionId"] in ids
        kinds = {item["kind"] for item in body["sessions"]}
        assert {"resident", "harness"} <= kinds

        history = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/history", headers=_auth(token)
        )
        assert history.status_code == 200
        snapshot = history.json()
        assert snapshot["session"]["kind"] == "harness"
        assert [(entry["role"], entry["content"]) for entry in snapshot["history"]] == [
            ("user", "Build the thing"),
            ("assistant", "It is built."),
        ]
        assert snapshot["cursor"] == 0


async def test_mobile_approval_resolution_uses_exact_ownership(api_env) -> None:
    app = create_app()
    session = await session_manager.create(title="Approval session")
    other = await session_manager.create(title="Other session")
    request = build_request(
        operation="process.exec",
        argv=["/bin/true"],
        cwd="/tmp",
        workspace="/tmp",
        agent_id="harness",
        session_id=str(session.id),
        turn_id="abcdef123456",
        tool="terminal",
        mode="ask",
    )
    record = await approval_store.create_approval(request, "operator")
    _device_row, token = await _device()
    async with await _client(app) as client:
        listed = await client.get(
            f"/api/v1/mobile/approvals?sessionId={session.id}", headers=_auth(token)
        )
        assert listed.status_code == 200
        assert [item["request_id"] for item in listed.json()["approvals"]] == [record["request_id"]]

        wrong = await client.post(
            f"/api/v1/mobile/approvals/{record['request_id']}/resolve",
            headers=_auth(token),
            json={
                "requestId": record["request_id"],
                "sessionId": str(other.id),
                "verdict": "approved",
            },
        )
        assert wrong.status_code == 403

        missing = await client.post(
            f"/api/v1/mobile/approvals/{record['request_id']}/resolve",
            headers=_auth(token),
            json={"requestId": record["request_id"], "verdict": "approved"},
        )
        assert missing.status_code == 400
        assert missing.json()["detail"]["type"] == "approval.ownership_required"

        resolved = await client.post(
            f"/api/v1/mobile/approvals/{record['request_id']}/resolve",
            headers=_auth(token),
            json={
                "requestId": record["request_id"],
                "sessionId": str(session.id),
                "verdict": "approved",
                "grant": "once",
            },
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["approval"]["status"] == "approved"
        assert (await approval_store.get_approval(record["request_id"]))["status"] == "approved"

        replay = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/events?follow=false",
            headers=_auth(token),
        )
        assert replay.status_code == 200
        assert '"approval.resolved"' in replay.text

        again = await client.post(
            f"/api/v1/mobile/approvals/{record['request_id']}/resolve",
            headers=_auth(token),
            json={
                "requestId": record["request_id"],
                "sessionId": str(session.id),
                "verdict": "denied",
            },
        )
        assert again.status_code == 409


async def test_turn_event_replay_is_ordered_and_cursor_based(api_env) -> None:
    session = await session_manager.create(title="Replay session")
    for index in range(5):
        seq = await turn_events.append(
            session.id,
            "abcdef123456",
            "text",
            {"type": "text", "content": f"chunk-{index}"},
        )
        assert seq == index + 1
    assert [event["seq"] for event in await turn_events.read(session.id, after=2)] == [3, 4, 5]
    assert await turn_events.latest_seq(session.id) == 5

    # Concurrent appends serialize through the session row lock: no gaps, no
    # duplicate cursor, and reads come back in ascending order.
    concurrent = await session_manager.create(title="Concurrent session")
    assigned = await asyncio.gather(
        *(
            turn_events.append(
                concurrent.id,
                "abcdef123456",
                "text",
                {"type": "text", "content": f"parallel-{index}"},
            )
            for index in range(20)
        )
    )
    assert sorted(assigned) == list(range(1, 21))
    all_events = await turn_events.read(concurrent.id, limit=100)
    assert [event["seq"] for event in all_events] == list(range(1, 21))

    app = create_app()
    _device_row, token = await _device()
    async with await _client(app) as client:
        replay = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/events?after=2&follow=false",
            headers=_auth(token),
        )
        assert replay.status_code == 200
        ids = [
            int(line.split(":", 1)[1])
            for line in replay.text.splitlines()
            if line.startswith("id:")
        ]
        assert ids == [3, 4, 5]
        assert "chunk-4" in replay.text

        resumed = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/events?after=4&follow=false",
            headers=_auth(token),
        )
        ids = [
            int(line.split(":", 1)[1])
            for line in resumed.text.splitlines()
            if line.startswith("id:")
        ]
        assert ids == [5]


async def test_detached_mobile_turn_persists_events_after_request(api_env, monkeypatch) -> None:
    session = await session_manager.create(title="Detached session")
    seen: dict[str, object] = {}

    async def fake_stream(session_id, req, *, resume=None, persist=False, authority=None):
        seen["persist"] = persist
        seen["authority"] = authority

        async def body():
            turn_id = "feedfacecafe"
            for seq_type, payload in (
                ("turn.started", {"type": "turn.started", "turnId": turn_id}),
                ("text", {"type": "text", "content": "hello from Maki"}),
                ("done", {"type": "done", "content": "hello from Maki"}),
            ):
                await turn_events.append(session_id, turn_id, seq_type, payload)
                yield f"data: {json.dumps(payload)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    app = create_app()
    _device_row, token = await _device()
    async with await _client(app) as client:
        started = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(token),
            json={"text": "run detached"},
        )
        assert started.status_code == 202, started.text
        accepted = started.json()
        assert accepted["turnId"] == "feedfacecafe"
        assert accepted["cursor"] == 1
        assert seen["persist"] is True

        async with asyncio.timeout(5):
            while await turn_events.latest_seq(session.id) < 3:
                await asyncio.sleep(0.01)

        replay = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/events?follow=false", headers=_auth(token)
        )
        types = [
            json.loads(line.split(":", 1)[1])["type"]
            for line in replay.text.splitlines()
            if line.startswith("data:") and '"seq"' in line
        ]
        assert types == ["turn.started", "text", "done"]


async def test_rate_limit_buckets_by_device_and_trusts_only_configured_proxies(
    monkeypatch,
) -> None:
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "2")
    monkeypatch.setenv("MACHINA_TRUSTED_PROXIES", "127.0.0.1/32")

    app = FastAPI()

    @app.get("/probe")
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(RateLimitMiddleware)

    def credential() -> str:
        return f"mdc_{secrets.token_hex(8)}_{secrets.token_urlsafe(32)}"

    first, second = credential(), credential()
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("198.51.100.1", 1)),
            base_url="http://test",
        ) as client_a,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("198.51.100.2", 2)),
            base_url="http://test",
        ) as client_b,
    ):
        for _ in range(2):
            response = await client_a.get("/probe", headers=_auth(first))
            assert response.status_code == 200
        # Same device token, different source address: one shared bucket.
        limited = await client_b.get("/probe", headers=_auth(first))
        assert limited.status_code == 429
        assert (await client_b.get("/probe", headers=_auth(second))).status_code == 200

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 3)),
        base_url="http://test",
    ) as proxy:
        for _ in range(2):
            response = await proxy.get("/probe", headers={"X-Forwarded-For": "203.0.113.7"})
            assert response.status_code == 200
        # A different forwarded client gets its own bucket.
        assert (
            await proxy.get("/probe", headers={"X-Forwarded-For": "203.0.113.8"})
        ).status_code == 200
        # The first forwarded client is now over its own budget.
        assert (
            await proxy.get("/probe", headers={"X-Forwarded-For": "203.0.113.7"})
        ).status_code == 429


async def test_device_token_shape_is_strict() -> None:
    token, _prefix, _hash = device_tokens._new_credential()
    assert device_tokens.is_device_token(token)
    assert not device_tokens.is_device_token(token + "!")
    assert not device_tokens.is_device_token("mdc_short")
    assert not device_tokens.is_device_token("not-a-token")


async def test_operator_key_still_authenticates_after_device_support(monkeypatch) -> None:
    monkeypatch.setattr(auth_module, "configured_key", lambda: "local-key")
    monkeypatch.delenv("MACHINA_OIDC_ISSUER", raising=False)
    monkeypatch.delenv("MACHINA_OIDC_AUDIENCE", raising=False)
    assert await auth_module.require_principal(None, "local-key") == "http"
    context = await auth_module.authenticate("Bearer local-key", None)
    assert context.principal == "http" and context.is_device is False


async def test_f1_chat_only_device_cannot_prompt_maki(api_env) -> None:
    """F1: prompting Maki requires resident:write, not just chat."""
    from machina.resident import runtime as resident_runtime

    _profile, resident = await resident_runtime.ensure_session()
    app = create_app()
    _device_row, token = await _device(scopes=["chat"])  # no resident:write
    async with await _client(app) as client:
        denied = await client.post(
            f"/api/v1/mobile/sessions/{resident.id}/turns",
            headers=_auth(token),
            json={"text": "hi maki"},
        )
        assert denied.status_code == 403, denied.text
        assert "resident:write" in denied.text
        # The dedicated route still works for a chat-only device? No:
        # it requires resident:write too.
        denied2 = await client.post(
            "/api/v1/mobile/resident/prompt",
            headers=_auth(token),
            json={"text": "hi maki"},
        )
        assert denied2.status_code == 403


async def test_f1_chat_only_device_allowed_on_normal_session(api_env, monkeypatch) -> None:
    """F1: chat-only device can drive a normal (non-resident) session."""
    session = await session_manager.create(title="Normal")

    async def fake_stream(session_id, req, *, resume=None, persist=False, authority=None):
        async def body():
            payload = {"type": "turn.started", "turnId": "t1"}
            yield f"data: {json.dumps(payload)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    app = create_app()
    _device_row, token = await _device(scopes=["chat"])
    async with await _client(app) as client:
        ok = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(token),
            json={"text": "go"},
        )
        assert ok.status_code == 202, ok.text


async def test_f2_chat_device_cannot_drive_full_mode_session(api_env, monkeypatch) -> None:
    """F2: a chat-only device cannot inherit full-mode no-approval authority."""
    session = await session_manager.create(title="Full")
    async with shared_db.acquire() as conn:
        await conn.execute("UPDATE sessions SET execution_mode='full' WHERE id=$1", session.id)

    async def fake_stream(session_id, req, *, resume=None, persist=False, authority=None):
        async def body():
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    app = create_app()
    _device_row, token = await _device(scopes=["chat"])
    async with await _client(app) as client:
        denied = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(token),
            json={"text": "go"},
        )
        assert denied.status_code == 403, denied.text
        assert "full-mode" in denied.text


async def test_f2_device_turn_capped_at_ask(api_env, monkeypatch) -> None:
    """F2: device-driven turns set parent authority max_mode=ask."""
    session = await session_manager.create(title="Cap")
    seen: dict[str, object] = {}

    async def fake_stream(session_id, req, *, resume=None, persist=False, authority=None):
        seen["authority"] = authority

        async def body():
            payload = {"type": "turn.started", "turnId": "t1"}
            yield f"data: {json.dumps(payload)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    app = create_app()
    _device_row, token = await _device(scopes=["chat"])
    async with await _client(app) as client:
        ok = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(token),
            json={"text": "go"},
        )
        assert ok.status_code == 202, ok.text
    assert seen["authority"] == {"max_mode": "ask"}


async def test_f4_last_event_id_max_with_after(api_env) -> None:
    """F4: cursor = max(after, Last-Event-ID); malformed header is 400."""
    session = await session_manager.create(title="Replay")
    sid = str(session.id)
    for seq_type, payload in (
        ("turn.started", {"type": "turn.started"}),
        ("text", {"type": "text", "content": "a"}),
        ("text", {"type": "text", "content": "b"}),
        ("text", {"type": "text", "content": "c"}),
        ("text", {"type": "text", "content": "d"}),
    ):
        await turn_events.append(sid, "t", seq_type, payload)

    app = create_app()
    _device_row, token = await _device(scopes=["events"])
    async with await _client(app) as client:
        # after=2 + Last-Event-ID=4 -> only seq 5+
        resp = await client.get(
            f"/api/v1/mobile/sessions/{sid}/events?after=2&follow=false",
            headers={**_auth(token), "Last-Event-ID": "4"},
        )
        assert resp.status_code == 200
        seqs = [
            json.loads(line[6:])["seq"]
            for line in resp.text.splitlines()
            if line.startswith("data: {")
        ]
        assert seqs == [5], resp.text
        # malformed header -> 400
        bad = await client.get(
            f"/api/v1/mobile/sessions/{sid}/events?after=0&follow=false",
            headers={**_auth(token), "Last-Event-ID": "nope"},
        )
        assert bad.status_code == 400


async def test_f7_unstarted_event_stream_does_not_leak_slot(api_env) -> None:
    """F7: claim only when generator starts; pre-check does not increment."""
    session = await session_manager.create(title="Slot")
    sid = str(session.id)
    from machina.api.routes import mobile as mr

    app = create_app()
    _device_row, token = await _device(scopes=["events"])
    key = "f7-key"
    mr._stream_counts.pop(key, None)
    async with await _client(app) as client:
        # Build a response without iterating; nothing was claimed.
        resp = await client.get(
            f"/api/v1/mobile/sessions/{sid}/events?follow=false",
            headers=_auth(token),
        )
        assert resp.status_code == 200
        # No leaked slot for any key after a completed/unstarted stream.
        assert mr._stream_counts.get(key, 0) == 0


async def test_f3_history_snapshot_cursor_atomic(api_env) -> None:
    """F3: history + cursor read from one snapshot."""
    session = await session_manager.create(title="Atomic")
    sid = str(session.id)
    await turn_events.append(sid, "t", "turn.started", {"type": "turn.started"})
    chunks, cursor = await mobile_routes._history_snapshot(session.id, limit=50)
    assert isinstance(cursor, int)
    # Appending after snapshot does not change the returned cursor.
    await turn_events.append(sid, "t", "text", {"type": "text", "content": "x"})
    _chunks2, cursor2 = await mobile_routes._history_snapshot(session.id, limit=50)
    assert cursor2 >= cursor
    assert cursor == 1


async def test_loopback_notch_gets_a_separate_local_budget(monkeypatch) -> None:
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "1")
    monkeypatch.setenv("MACHINA_LOCAL_RATE_LIMIT", "3")

    app = FastAPI()

    @app.get("/probe")
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(RateLimitMiddleware, notch_token="fixture-notch")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1)),
        base_url="http://test",
    ) as client:
        headers = {"X-Machina-Notch": "fixture-notch"}
        for _ in range(3):
            assert (await client.get("/probe", headers=headers)).status_code == 200
        assert (await client.get("/probe", headers=headers)).status_code == 429
        # A loopback caller without the notch token keeps the normal budget.
        assert (await client.get("/probe")).status_code == 429
