"""Durable detached mobile turns, restart reconciliation, Web Push, and PWA shell."""

from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

import machina.api.auth as auth_module
from machina.api import device_tokens
from machina.api.app import create_app
from machina.api.routes import mobile as mobile_routes
from machina.control_plane import durable_turns
from machina.control_plane.push import (
    PushConfigError,
    PushError,
    _b64url_encode,
    build_vapid_header,
    decrypt_web_push,
    encrypt_web_push,
    endpoint_hash,
    failure_action,
    load_vapid_config,
    notification_action,
    notification_dedupe_key,
    notification_expired,
    push_service,
    redact_push_payload,
    validate_endpoint,
    validate_subscription_input,
)
from machina.core import turn_events
from machina.core.session import session_manager
from machina.db.connection import db as shared_db

OPERATOR_KEY = "isolated-durable-operator-key"


# ─── Pure kernels ────────────────────────────────────────────────────────────


def test_durable_turn_claim_recovery_and_cancel_kernels() -> None:
    assert durable_turns.can_claim_row(
        "queued", claim_expired=False, holder_dead=False, holder_is_self=False
    )
    assert durable_turns.can_claim_row(
        "running", claim_expired=True, holder_dead=False, holder_is_self=False
    )
    assert durable_turns.can_claim_row(
        "running", claim_expired=False, holder_dead=True, holder_is_self=False
    )
    assert not durable_turns.can_claim_row(
        "running", claim_expired=True, holder_dead=True, holder_is_self=True
    )
    assert not durable_turns.can_claim_row(
        "completed", claim_expired=True, holder_dead=True, holder_is_self=False
    )
    assert (
        durable_turns.recovery_action(
            "queued", claim_expired=False, holder_dead=False, holder_is_self=False
        )
        == "keep_queued"
    )
    assert (
        durable_turns.recovery_action(
            "running", claim_expired=True, holder_dead=False, holder_is_self=False
        )
        == "mark_interrupted"
    )
    assert (
        durable_turns.recovery_action(
            "running", claim_expired=False, holder_dead=True, holder_is_self=False
        )
        == "mark_interrupted"
    )
    assert (
        durable_turns.recovery_action(
            "running", claim_expired=True, holder_dead=True, holder_is_self=True
        )
        == "noop"
    )
    assert (
        durable_turns.recovery_action(
            "completed", claim_expired=True, holder_dead=True, holder_is_self=False
        )
        == "noop"
    )
    assert durable_turns.row_status_for_terminal("completed") == "completed"
    assert durable_turns.row_status_for_terminal("cancelled") == "cancelled"
    assert (
        durable_turns.row_status_for_terminal("aborted", "turn interrupted by server restart")
        == "interrupted"
    )
    assert durable_turns.row_status_for_terminal("failed", "boom") == "failed"
    assert durable_turns.can_cancel_status("queued") and durable_turns.can_cancel_status("running")
    assert not durable_turns.can_cancel_status("cancelled")
    assert durable_turns.normalize_idempotency_key("  key-1  ") == "key-1"
    assert durable_turns.normalize_idempotency_key("") is None
    with pytest.raises(durable_turns.DurableTurnError):
        durable_turns.normalize_idempotency_key("bad key with spaces")
    with pytest.raises(durable_turns.DurableTurnError):
        durable_turns.validate_submit_text("   ")
    with pytest.raises(durable_turns.DurableTurnError):
        durable_turns.validate_submit_text("x" * 20_001)


def _subscription_keys() -> tuple[object, str, str]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    auth = os.urandom(16)
    return private_key, _b64url_encode(public), _b64url_encode(auth)


def _vapid_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    numbers = private_key.private_numbers()
    public = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    private_bytes = numbers.private_value.to_bytes(32, "big")
    public_b64 = _b64url_encode(public)
    private_b64 = _b64url_encode(private_bytes)
    monkeypatch.setenv("MACHINA_VAPID_PUBLIC_KEY", public_b64)
    monkeypatch.setenv("MACHINA_VAPID_PRIVATE_KEY", private_b64)
    monkeypatch.setenv("MACHINA_VAPID_SUBJECT", "mailto:ops@example.com")
    return {"public": public_b64, "private": private_b64}


def test_web_push_validation_redaction_dedupe_and_failure_kernels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert validate_endpoint("https://push.example.test/send/abc") == (True, "")
    for bad in (
        "http://push.example.test/send",
        "https://user:pass@push.example.test/send",
        "https://push.example.test/send#frag",
        "https://push.example.test/send\nX",
        "not a url",
        "",
        "https://" + "a" * 3000 + ".test/x",
    ):
        assert validate_endpoint(bad)[0] is False, bad
    _key, p256dh, auth = _subscription_keys()
    assert validate_subscription_input("https://push.example.test/x", p256dh, auth) == (True, "")
    assert validate_subscription_input("https://push.example.test/x", "bad", auth)[0] is False
    assert validate_subscription_input("https://push.example.test/x", p256dh, "bad")[0] is False
    short_key = _b64url_encode(
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    )
    assert (
        validate_subscription_input("https://push.example.test/x", short_key[:20], auth)[0] is False
    )
    payload = redact_push_payload(
        {
            "kind": "approval_needed",
            "sessionId": "session-1",
            "turnId": "turn-1",
            "approvalId": "req-1",
            "status": "completed",
            "content": "top secret assistant text",
            "text": "secret",
            "prompt": "secret prompt",
            "token": "ghp_leak",
            "title": "evil title override",
        }
    )
    assert payload["title"] == "Approval needed"
    assert payload["body"] == "Open Machina to review an action."
    encoded = json.dumps(payload)
    assert (
        "top secret" not in encoded and "ghp_leak" not in encoded and "secret prompt" not in encoded
    )
    assert "evil title" not in encoded
    assert notification_dedupe_key(payload) == notification_dedupe_key(dict(payload))
    assert notification_dedupe_key(payload) != notification_dedupe_key(
        {**payload, "turnId": "turn-2"}
    )
    assert redact_push_payload({"kind": "unknown-kind"})["kind"] == "test"
    assert notification_dedupe_key({"kind": "unknown-kind"}) == notification_dedupe_key(
        {"kind": "test"}
    )
    assert (
        notification_action(expired=False, duplicate=False, subscription_disabled=False)
        == "deliver"
    )
    assert (
        notification_action(expired=True, duplicate=False, subscription_disabled=False)
        == "suppress_expired"
    )
    assert (
        notification_action(expired=False, duplicate=True, subscription_disabled=False)
        == "suppress_duplicate"
    )
    assert (
        notification_action(expired=False, duplicate=False, subscription_disabled=True)
        == "suppress_disabled"
    )
    assert failure_action(201, 0) == "ok"
    assert failure_action(410, 0) == "delete" and failure_action(404, 4) == "delete"
    assert failure_action(429, 0) == "retry"
    assert failure_action(500, 4, max_failures=5) == "disable"
    assert failure_action(400, 0) == "disable"
    assert failure_action(None, 0, exception=True) == "retry"
    assert failure_action(None, 4, exception=True, max_failures=5) == "disable"
    assert notification_expired(datetime.now(UTC) - timedelta(seconds=1)) is True
    assert notification_expired(datetime.now(UTC) + timedelta(hours=1)) is False
    assert notification_expired(None) is True
    assert endpoint_hash("https://push.example.test/x") == endpoint_hash(
        "https://push.example.test/x "
    )


def test_web_push_encryption_vapid_and_config(monkeypatch: pytest.MonkeyPatch) -> None:
    private_key, p256dh, auth = _subscription_keys()
    payload = json.dumps({"kind": "test", "title": "Test"}).encode()
    body = encrypt_web_push(
        payload,
        p256dh,
        auth,
        ephemeral_private_key=ec.generate_private_key(ec.SECP256R1()),
        salt=b"s" * 16,
    )
    assert decrypt_web_push(body, ua_private_key=private_key, auth=auth) == payload
    with pytest.raises(Exception):
        decrypt_web_push(body[:-1] + bytes([body[-1] ^ 1]), ua_private_key=private_key, auth=auth)
    with pytest.raises(PushError):
        encrypt_web_push(payload, "bad", auth)
    # VAPID configuration fails closed.
    for name in ("MACHINA_VAPID_PUBLIC_KEY", "MACHINA_VAPID_PRIVATE_KEY", "MACHINA_VAPID_SUBJECT"):
        monkeypatch.delenv(name, raising=False)
    assert load_vapid_config() is None
    monkeypatch.setenv("MACHINA_VAPID_PUBLIC_KEY", "abc")
    with pytest.raises(PushConfigError):
        load_vapid_config()
    monkeypatch.setenv("MACHINA_VAPID_PRIVATE_KEY", "def")
    with pytest.raises(PushConfigError):
        load_vapid_config()
    monkeypatch.delenv("MACHINA_VAPID_PUBLIC_KEY")
    monkeypatch.delenv("MACHINA_VAPID_PRIVATE_KEY")
    _vapid_env(monkeypatch)
    vapid = load_vapid_config()
    assert vapid is not None
    header = build_vapid_header("https://push.example.test/send/abc", vapid, now=1_800_000_000)
    assert header.startswith("vapid t=") and ", k=" in header
    token = header.split("t=", 1)[1].split(",", 1)[0]
    head_b64, claims_b64, sig_b64 = token.split(".")
    assert json.loads(base64.urlsafe_b64decode(head_b64 + "=="))["alg"] == "ES256"
    claims = json.loads(base64.urlsafe_b64decode(claims_b64 + "=="))
    assert claims["aud"] == "https://push.example.test"
    assert claims["sub"] == "mailto:ops@example.com"
    assert claims["exp"] == 1_800_000_000 + 12 * 3600
    signing_input = f"{head_b64}.{claims_b64}".encode()
    raw_sig = base64.urlsafe_b64decode(sig_b64 + "==")
    r = int.from_bytes(raw_sig[:32], "big")
    s = int.from_bytes(raw_sig[32:], "big")
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    public_key = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), base64.urlsafe_b64decode(vapid["public"] + "==")
    )
    public_key.verify(encode_dss_signature(r, s), signing_input, ec.ECDSA(hashes.SHA256()))


# ─── DB + HTTP fixtures ─────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def api_env(disposable_postgres, monkeypatch):
    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    monkeypatch.setattr(auth_module, "configured_key", lambda: OPERATOR_KEY)
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    for name in ("MACHINA_VAPID_PUBLIC_KEY", "MACHINA_VAPID_PRIVATE_KEY", "MACHINA_VAPID_SUBJECT"):
        monkeypatch.delenv(name, raising=False)
    try:
        yield disposable_postgres
    finally:
        for task in list(mobile_routes._DETACHED_TURNS):
            if not task.done():
                task.cancel()
        if mobile_routes._DETACHED_TURNS:
            await asyncio.gather(*list(mobile_routes._DETACHED_TURNS), return_exceptions=True)
            mobile_routes._DETACHED_TURNS.clear()
        shared_db._pool = previous


async def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://test",
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ─── Durable detached turns ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_mobile_durable_turn_idempotency_cancel_and_claim_boundary(
    api_env, monkeypatch
) -> None:
    session = await session_manager.create(title="Durable mobile")
    gate = asyncio.Event()
    calls: list[dict] = []

    async def fake_stream(
        session_id,
        req,
        *,
        resume=None,
        persist=False,
        authority=None,
        turn_id=None,
    ):
        from fastapi.responses import StreamingResponse

        calls.append(
            {"session": str(session_id), "text": req.text, "persist": persist, "turn_id": turn_id}
        )

        async def body():
            row_id = turn_id or "abcdef123456"
            for kind, payload in (
                (
                    "turn.started",
                    {"type": "turn.started", "sessionId": str(session_id), "turnId": row_id},
                ),
                ("text", {"type": "text", "content": "working"}),
            ):
                await turn_events.append(str(session_id), row_id, kind, payload)
                yield f"data: {json.dumps(payload)}\n\n"
            try:
                await gate.wait()
            except asyncio.CancelledError:
                raise
            done = {"type": "done", "status": "completed", "content": "working"}
            await turn_events.append(str(session_id), row_id, "done", done)
            yield f"data: {json.dumps(done)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    app = create_app()
    _device, token = await device_tokens.create_device(label="phone", scopes=["chat"])
    async with await _client(app) as client:
        first = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers={**_auth(token), "Idempotency-Key": "turn-key-1"},
            json={"text": "run durable"},
        )
        assert first.status_code == 202, first.text
        accepted = first.json()
        turn_id = accepted["turnId"]
        assert calls and calls[0]["persist"] is True and calls[0]["turn_id"] == turn_id
        # Duplicate submit with the same idempotency key returns the same turn, no second run.
        duplicate = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers={**_auth(token), "Idempotency-Key": "turn-key-1"},
            json={"text": "run durable"},
        )
        assert duplicate.status_code == 202, duplicate.text
        assert duplicate.json()["turnId"] == turn_id
        assert len(calls) == 1
        # A different key while busy is refused (409) rather than interleaving.
        busy = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers={**_auth(token), "Idempotency-Key": "turn-key-2"},
            json={"text": "second"},
        )
        assert busy.status_code == 409
        assert busy.json()["detail"]["type"] == "turn.busy"
        # Invalid idempotency key rejected.
        bad_key = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers={**_auth(token), "Idempotency-Key": "bad key with spaces"},
            json={"text": "x"},
        )
        assert bad_key.status_code == 400
        # Turn status/list endpoints expose durable state.
        listed = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/turns", headers=_auth(token)
        )
        assert listed.status_code == 200
        assert listed.json()["turns"][0]["turnId"] == turn_id
        status = await client.get(f"/api/v1/mobile/turns/{turn_id}", headers=_auth(token))
        assert status.status_code == 200 and status.json()["turn"]["status"] == "running"
        assert (
            "authority" not in status.json()["turn"]
            or status.json()["turn"].get("authority") is None
        )
        # Cancel the running turn: one cancelled terminal, task cancellation, 409 after.
        cancelled = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns/{turn_id}/cancel", headers=_auth(token)
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["turn"]["status"] == "cancelled"
        assert "cancelled" in cancelled.json()["turn"]["reason"]
        events = await turn_events.read(session.id)
        terminals = [event for event in events if event["type"] == "done"]
        assert len(terminals) == 1 and terminals[0]["payload"]["status"] == "cancelled"
        again = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns/{turn_id}/cancel", headers=_auth(token)
        )
        assert again.status_code == 409
        # Wrong session id cannot cancel another session's turn.
        other = await session_manager.create(title="Other")
        wrong = await client.post(
            f"/api/v1/mobile/sessions/{other.id}/turns/{turn_id}/cancel", headers=_auth(token)
        )
        assert wrong.status_code in (404, 409)
        # A live session claim blocks submit even with no detached row.
        session2 = await session_manager.create(title="Claimed")
        async with shared_db.acquire() as conn:
            await conn.execute(
                """UPDATE sessions SET claim_owner='turn:live:token', claim_kind='turn',
                       claim_expires_at=now() + interval '1 hour' WHERE id=$1""",
                session2.id,
            )
        claimed = await client.post(
            f"/api/v1/mobile/sessions/{session2.id}/turns",
            headers=_auth(token),
            json={"text": "blocked"},
        )
        assert claimed.status_code == 409


@pytest.mark.asyncio
async def test_restart_reconciliation_interrupts_running_keeps_queued_and_runs_after(
    api_env, monkeypatch
) -> None:
    session = await session_manager.create(title="Restart durable")
    running_id = "aaa111bbb222"
    completed_race_id = "ccc333ddd444"
    queued_id = "eee555fff666"
    for row_id, status, turn_id in (
        (running_id, "running", running_id),
        (completed_race_id, "running", completed_race_id),
        (queued_id, "queued", queued_id),
    ):
        await shared_db.execute(
            """INSERT INTO detached_turns
                   (id, session_id, text, status, claim_owner, claim_instance, claim_expires_at,
                    started_at, protocol_version, event_format)
               VALUES ($1, $2, 'do work', $3, $4, 'dead-instance-x',
                       now() - interval '5 minutes', now() - interval '1 minute', 1, 'native')""",
            row_id,
            session.id,
            status,
            f"detached:{row_id}:token" if status == "running" else None,
        )
    await turn_events.append(
        session.id, running_id, "turn.started", {"type": "turn.started", "turnId": running_id}
    )
    await turn_events.append(session.id, running_id, "text", {"type": "text", "content": "partial"})
    await turn_events.append(
        session.id,
        completed_race_id,
        "turn.started",
        {"type": "turn.started", "turnId": completed_race_id},
    )
    await turn_events.append(
        session.id,
        completed_race_id,
        "done",
        {"type": "done", "status": "completed", "content": "already done"},
    )
    await shared_db.execute(
        """INSERT INTO permission_approvals
               (request_id, session_id, turn_id, agent_id, principal, operation, target, digest, status)
           VALUES ('req-orphan', $1, $2, 'harness', 'http', 'process.exec', 'pytest', 'digest', 'pending')""",
        session.id,
        running_id,
    )
    report = await durable_turns.reconcile_detached_turns()
    assert report["interrupted"] == 2
    assert report["keptQueued"] == 1
    assert report["terminalsAppended"] == 1  # the already-terminal turn is not duplicated
    assert report["approvalsCancelled"] == 1
    running_row = await durable_turns.get_turn(running_id)
    assert running_row["status"] == "interrupted"
    assert "restart" in running_row["reason"]
    queued_row = await durable_turns.get_turn(queued_id)
    assert queued_row["status"] == "queued"
    events = await turn_events.read(session.id)
    done_events = [event for event in events if event["type"] == "done"]
    by_turn: dict[str, list[dict]] = {}
    for event in done_events:
        by_turn.setdefault(event["turnId"], []).append(event)
    assert len(by_turn[running_id]) == 1
    assert by_turn[running_id][0]["payload"]["status"] == "aborted"
    assert len(by_turn[completed_race_id]) == 1
    assert by_turn[completed_race_id][0]["payload"]["status"] == "completed"
    approval = await shared_db.fetchrow(
        "SELECT status FROM permission_approvals WHERE request_id = 'req-orphan'"
    )
    assert approval["status"] == "cancelled"
    # Reconciliation is idempotent.
    second = await durable_turns.reconcile_detached_turns()
    assert (
        second["interrupted"] == 0
        and second["keptQueued"] == 1
        and second["terminalsAppended"] == 0
    )
    # The queued row survives the restart and executes after the restart.
    calls: list[str] = []

    async def fake_stream(
        session_id, req, *, resume=None, persist=False, authority=None, turn_id=None
    ):
        from fastapi.responses import StreamingResponse

        async def body():
            row_id = turn_id or "unknown"
            calls.append(row_id)
            for kind, payload in (
                (
                    "turn.started",
                    {"type": "turn.started", "sessionId": str(session_id), "turnId": row_id},
                ),
                ("text", {"type": "text", "content": "after restart"}),
                ("done", {"type": "done", "status": "completed", "content": "after restart"}),
            ):
                await turn_events.append(str(session_id), row_id, kind, payload)
                yield f"data: {json.dumps(payload)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    processed = await durable_turns.drain_queued(max_turns=5)
    assert processed == 1
    assert calls == [queued_id]
    finished = await durable_turns.get_turn(queued_id)
    assert finished["status"] == "completed"
    events = await turn_events.read(session.id)
    queued_done = [
        event for event in events if event["type"] == "done" and event["turnId"] == queued_id
    ]
    assert len(queued_done) == 1 and queued_done[0]["payload"]["status"] == "completed"


# ─── Push subscriptions/notifications + PWA ─────────────────────────────────


@pytest.mark.asyncio
async def test_push_subscription_auth_isolation_and_delivery_cleanup(api_env, monkeypatch) -> None:
    app = create_app()
    # Device without push scope is refused; push-scoped device works.
    _row, chat_token = await device_tokens.create_device(
        label="chat", scopes=["chat"], principal="http"
    )
    device_a, token_a = await device_tokens.create_device(
        label="a", scopes=["push"], principal="http"
    )
    device_b, token_b = await device_tokens.create_device(
        label="b", scopes=["push"], principal="http"
    )
    ua_private, p256dh, auth_secret = _subscription_keys()
    endpoint_a = "https://push.example.test/a"
    endpoint_b = "https://push.example.test/b"
    async with await _client(app) as client:
        denied = await client.get("/api/v1/mobile/push/vapid", headers=_auth(chat_token))
        assert denied.status_code == 403
        # VAPID unconfigured -> configured false (fail closed, never invents keys).
        unconfigured = await client.get("/api/v1/mobile/push/vapid", headers=_auth(token_a))
        assert unconfigured.status_code == 200 and unconfigured.json()["configured"] is False
        bad = await client.post(
            "/api/v1/mobile/push/subscriptions",
            headers=_auth(token_a),
            json={
                "endpoint": "http://push.example.test/a",
                "keys": {"p256dh": p256dh, "auth": auth_secret},
            },
        )
        assert bad.status_code == 400
        bad_keys = await client.post(
            "/api/v1/mobile/push/subscriptions",
            headers=_auth(token_a),
            json={"endpoint": endpoint_a, "keys": {"p256dh": "bad", "auth": auth_secret}},
        )
        assert bad_keys.status_code == 400
        created_a = await client.post(
            "/api/v1/mobile/push/subscriptions",
            headers=_auth(token_a),
            json={"endpoint": endpoint_a, "keys": {"p256dh": p256dh, "auth": auth_secret}},
        )
        assert created_a.status_code == 200, created_a.text
        sub_a = created_a.json()["subscription"]
        assert "endpoint" not in sub_a and "p256dh" not in sub_a and "auth" not in sub_a
        created_b = await client.post(
            "/api/v1/mobile/push/subscriptions",
            headers=_auth(token_b),
            json={"endpoint": endpoint_b, "keys": {"p256dh": p256dh, "auth": auth_secret}},
        )
        assert created_b.status_code == 200
        sub_b = created_b.json()["subscription"]
        # Scoped listing/delete: device B cannot see or delete device A's subscription.
        list_a = await client.get("/api/v1/mobile/push/subscriptions", headers=_auth(token_a))
        assert [row["id"] for row in list_a.json()["subscriptions"]] == [sub_a["id"]]
        list_b = await client.get("/api/v1/mobile/push/subscriptions", headers=_auth(token_b))
        assert [row["id"] for row in list_b.json()["subscriptions"]] == [sub_b["id"]]
        steal = await client.delete(
            f"/api/v1/mobile/push/subscriptions/{sub_a['id']}", headers=_auth(token_b)
        )
        assert steal.status_code == 404
        # Operator sees both subscriptions for principal http.
        operator_list = await client.get(
            "/api/v1/mobile/push/subscriptions", headers={"X-API-Key": OPERATOR_KEY}
        )
        assert {row["id"] for row in operator_list.json()["subscriptions"]} == {
            sub_a["id"],
            sub_b["id"],
        }
        # Another principal cannot overwrite the endpoint.
        other_row, other_token = await device_tokens.create_device(
            label="other", scopes=["push"], principal="someone-else"
        )
        conflict = await client.post(
            "/api/v1/mobile/push/subscriptions",
            headers=_auth(other_token),
            json={"endpoint": endpoint_a, "keys": {"p256dh": p256dh, "auth": auth_secret}},
        )
        assert conflict.status_code == 409
        # Configure VAPID keys and enqueue deduped, redacted notifications.
        _vapid_env(monkeypatch)
        configured = await client.get("/api/v1/mobile/push/vapid", headers=_auth(token_a))
        assert configured.json()["configured"] is True and "publicKey" in configured.json()
        # Add a second subscription for device B with different keys for failure tests.
        _priv_b, p256dh_b, auth_b = _subscription_keys()
        sub_b2 = (
            await client.post(
                "/api/v1/mobile/push/subscriptions",
                headers=_auth(token_b),
                json={
                    "endpoint": "https://push.example.test/b2",
                    "keys": {"p256dh": p256dh_b, "auth": auth_b},
                },
            )
        ).json()["subscription"]
        # Enqueue a notification containing forbidden content fields directly via the service.
        queued = await push_service.enqueue(
            "approval_needed",
            principal="http",
            device_id=str(device_a["id"]),
            session_id="session-xyz",
            turn_id="turn-xyz",
            approval_id="req-xyz",
            status="pending_approval",
        )
        assert queued == 1
        dup = await push_service.enqueue(
            "approval_needed",
            principal="http",
            device_id=str(device_a["id"]),
            session_id="session-xyz",
            turn_id="turn-xyz",
            approval_id="req-xyz",
            status="pending_approval",
        )
        assert dup == 0
        row = await shared_db.fetchrow(
            "SELECT payload, expires_at, status FROM push_notifications WHERE subscription_id = $1",
            sub_a["id"],
        )
        assert row["status"] == "pending"
        stored = row["payload"] if isinstance(row["payload"], dict) else json.loads(row["payload"])
        assert stored["kind"] == "approval_needed"
        assert "content" not in stored and "text" not in stored
        assert row["expires_at"] is not None
        # Send with injectable transport: payload is encrypted, decrypts to redacted JSON,
        # VAPID header carries ES256 credentials, delivery marks sent.
        delivered: list[dict] = []

        async def ok_transport(
            endpoint: str, body: bytes, headers: dict[str, str], timeout: float
        ) -> int:
            assert timeout > 0
            assert headers["Content-Encoding"] == "aes128gcm"
            assert headers["Authorization"].startswith("vapid t=")
            assert headers["TTL"] == "86400"
            plain = decrypt_web_push(body, ua_private_key=ua_private, auth=auth_secret)
            delivered.append(
                {"endpoint": endpoint, "payload": json.loads(plain), "headers": headers}
            )
            return 201

        sent = await push_service.send_pending(sender=ok_transport)
        assert sent["sent"] == 1
        assert delivered[0]["endpoint"] == endpoint_a
        assert delivered[0]["payload"]["kind"] == "approval_needed"
        assert "session-xyz" not in json.dumps(delivered[0]["payload"]) or (
            delivered[0]["payload"]["sessionId"] == "session-xyz"
        )
        assert "secret" not in json.dumps(delivered[0]["payload"]).lower()
        sent_row = await shared_db.fetchrow(
            "SELECT status, attempts, sent_at FROM push_notifications WHERE subscription_id = $1",
            sub_a["id"],
        )
        assert sent_row["status"] == "sent" and sent_row["attempts"] == 1 and sent_row["sent_at"]
        sub_row = await shared_db.fetchrow(
            "SELECT last_success_at, failure_count FROM push_subscriptions WHERE id = $1",
            sub_a["id"],
        )
        assert sub_row["last_success_at"] is not None and sub_row["failure_count"] == 0
        # 410 Gone deletes the subscription and cascades its notifications.
        assert (
            await push_service.enqueue(
                "test", principal="http", device_id=str(device_b["id"]), status="one"
            )
            == 2
        )

        async def gone_transport(
            endpoint: str, body: bytes, headers: dict[str, str], timeout: float
        ) -> int:
            if endpoint == endpoint_b:
                return 410
            return 201

        cleaned = await push_service.send_pending(sender=gone_transport)
        assert cleaned["deleted"] == 1 and cleaned["sent"] == 1
        gone = await shared_db.fetchrow(
            "SELECT 1 FROM push_subscriptions WHERE id = $1", sub_b["id"]
        )
        assert gone is None
        assert (
            await shared_db.fetchval(
                "SELECT count(*) FROM push_notifications WHERE subscription_id = $1", sub_b["id"]
            )
            == 0
        )
        # Expired notifications are suppressed without calling the transport.
        await shared_db.execute(
            """INSERT INTO push_notifications
                   (subscription_id, dedupe_key, kind, payload, status, expires_at)
               VALUES ($1, 'expired-key', 'test', '{}'::jsonb, 'pending', now() - interval '1 minute')""",
            sub_b2["id"],
        )
        # sub_b2 belongs to device B (principal http); expired pending is flushed.
        expired = await push_service.send_pending(sender=gone_transport)
        assert expired["expired"] >= 1
        # Test-notification endpoint queues for caller's device only.
        queued_test = await client.post("/api/v1/mobile/push/test", headers=_auth(token_a))
        assert queued_test.status_code == 200 and queued_test.json()["queued"] == 1
        await asyncio.sleep(0.05)
        test_row = await shared_db.fetchrow(
            """SELECT kind, payload, status FROM push_notifications
               WHERE subscription_id = $1 AND kind = 'test'
               ORDER BY created_at DESC LIMIT 1""",
            sub_a["id"],
        )
        assert test_row is not None and test_row["kind"] == "test"
        test_payload = (
            test_row["payload"]
            if isinstance(test_row["payload"], dict)
            else json.loads(test_row["payload"])
        )
        assert test_payload["title"] == "Test notification"
        # Delete own subscription works and is 404 afterwards.
        deleted = await client.delete(
            f"/api/v1/mobile/push/subscriptions/{sub_a['id']}", headers=_auth(token_a)
        )
        assert deleted.status_code == 200
        assert (
            await client.delete(
                f"/api/v1/mobile/push/subscriptions/{sub_a['id']}", headers=_auth(token_a)
            )
        ).status_code == 404
        assert other_row["id"] and other_token


@pytest.mark.asyncio
async def test_push_unconfigured_fails_closed_and_purge_zeroes(api_env) -> None:
    _row, token = await device_tokens.create_device(label="p", scopes=["push"], principal="http")
    _priv, p256dh, auth_secret = _subscription_keys()
    app = create_app()
    async with await _client(app) as client:
        created = await client.post(
            "/api/v1/mobile/push/subscriptions",
            headers=_auth(token),
            json={
                "endpoint": "https://push.example.test/x",
                "keys": {"p256dh": p256dh, "auth": auth_secret},
            },
        )
        assert created.status_code == 200
    assert await push_service.enqueue("test", principal="http", status="unconfigured") == 1
    # Without VAPID keys send_pending never sends; the notification stays pending.
    result = await push_service.send_pending(sender=None)
    assert result["sent"] == 0
    status = await shared_db.fetchval("SELECT status FROM push_notifications LIMIT 1")
    assert status == "pending"
    # Expired subscriptions are removed by purge.
    await shared_db.execute("UPDATE push_subscriptions SET expires_at = now() - interval '1 day'")
    purged = await push_service.purge_expired()
    assert purged["subscriptions"] == 1


@pytest.mark.asyncio
async def test_pwa_shell_is_static_scoped_and_installable(api_env) -> None:
    app = create_app()
    async with await _client(app) as client:
        index = await client.get("/pwa/")
        assert index.status_code == 200
        assert "text/html" in index.headers["content-type"]
        assert "script-src 'self'" in index.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in index.headers["content-security-policy"]
        assert '<script src="/pwa/app.js" defer></script>' in index.text
        assert "inline" not in index.text
        manifest_resp = await client.get("/pwa/manifest.webmanifest")
        assert manifest_resp.status_code == 200
        manifest = manifest_resp.json()
        assert manifest["start_url"] == "/pwa/" and manifest["scope"] == "/pwa/"
        assert manifest["display"] == "standalone"
        assert any(icon["sizes"] == "512x512" for icon in manifest["icons"])
        sw = await client.get("/pwa/sw.js")
        assert sw.status_code == 200
        assert sw.headers["service-worker-allowed"] == "/pwa/"
        assert "showNotification" in sw.text and "notificationclick" in sw.text
        assert "caches.match" in sw.text and 'url.pathname.startsWith("/pwa/")' in sw.text
        app_js = await client.get("/pwa/app.js")
        assert app_js.status_code == 200 and "serviceWorker.register" in app_js.text
        assert "MACHINA_API_KEY" not in app_js.text and "mdc_" not in app_js.text
        icon = await client.get("/pwa/icon-192.png")
        assert icon.status_code == 200 and icon.content.startswith(b"\x89PNG")
        assert (await client.get("/pwa/icon-512-maskable.png")).status_code == 200
        assert (await client.get("/pwa/nope.js")).status_code == 404
        assert (await client.get("/pwa/..%2f..%2fetc/passwd")).status_code == 404
        # The shell never embeds credentials or opens a generic RPC route.
        assert "api/v1/mobile" in app_js.text
        assert "/pwa/" in manifest["icons"][0]["src"]
