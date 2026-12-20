"""Event triggers (signed ingress, dedupe, approval pause, durable turns) and safe hooks."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

import machina.api.auth as auth_module
from machina.api.app import create_app
from machina.api.routes import mobile as mobile_routes
from machina.control_plane import durable_turns
from machina.control_plane.hooks import (
    HookConfigError,
    encode_hook_payload,
    run_hooks,
    scrub_hook_env,
    validate_hook_specs,
)
from machina.control_plane.triggers import (
    TriggerError,
    decide_ingest,
    delivery_key_for,
    event_known_and_allowed,
    normalize_allowed_events,
    payload_digest,
    redact_event_summary,
    render_prompt,
    secret_fingerprint,
    sign_github,
    sign_timestamped,
    verify_signature,
)
from machina.core.config import validate_value
from machina.core.session import session_manager
from machina.db.connection import db as shared_db

OPERATOR_KEY = "isolated-trigger-operator-key"
SECRET = "trigger-signing-secret-value"


# ─── Pure hook validation + execution ────────────────────────────────────────


@pytest.mark.asyncio
async def test_hook_config_validation_rejects_shell_strings_and_bad_events() -> None:
    specs = validate_hook_specs(
        [{"id": "notify", "event": "turn.end", "command": ["python", "hook.py"], "timeout": 2}]
    )
    assert specs[0]["command"] == ["python", "hook.py"]
    with pytest.raises(HookConfigError):
        validate_hook_specs([{"id": "x", "event": "turn.end", "command": "echo hi"}])
    with pytest.raises(HookConfigError):
        validate_hook_specs([{"id": "x", "event": "bogus", "command": ["echo"]}])
    with pytest.raises(HookConfigError):
        validate_hook_specs(
            [
                {"id": "dup", "event": "turn.end", "command": ["echo"]},
                {"id": "dup", "event": "turn.end", "command": ["echo"]},
            ]
        )
    with pytest.raises(HookConfigError):
        validate_hook_specs([{"id": "x", "event": "turn.end", "command": ["echo"], "timeout": 999}])
    with pytest.raises(ValueError):
        validate_value("lifecycle_hooks", [{"id": "x", "event": "turn.end", "command": "echo"}])
    assert (
        validate_value(
            "lifecycle_hooks", [{"id": "x", "event": "turn.start", "command": ["/bin/true"]}]
        )[0]["event"]
        == "turn.start"
    )


@pytest.mark.asyncio
async def test_hook_execution_scrubs_env_contains_failures_and_times_out(tmp_path: Path) -> None:
    env = scrub_hook_env(
        {
            "PATH": "/usr/bin",
            "HOME": "/tmp/h",
            "OPENAI_API_KEY": "sk-secret",
            "MACHINA_API_KEY": "x",
        }
    )
    assert env["PATH"] == "/usr/bin" and env["MACHINA_HOOK_ISOLATED"] == "1"
    assert "OPENAI_API_KEY" not in env and "MACHINA_API_KEY" not in env
    payload = encode_hook_payload("turn.end", {"sessionId": "s1", "text": "x" * 100_000})
    assert len(payload) <= 64 * 1024
    recorded = tmp_path / "payload.json"
    script = tmp_path / "hook.py"
    script.write_text(
        "import json, os, sys\n"
        "data = json.loads(sys.stdin.read())\n"
        "open(sys.argv[1], 'w').write(json.dumps({'data': data, 'leak': os.environ.get('OPENAI_API_KEY'), 'iso': os.environ.get('MACHINA_HOOK_ISOLATED')}))\n",
        encoding="utf-8",
    )
    specs = [
        {"id": "ok", "event": "turn.end", "command": [sys.executable, str(script), str(recorded)]}
    ]
    results = await run_hooks(
        specs,
        "turn.end",
        {"sessionId": "s1"},
        env_base={"PATH": "/usr/bin", "OPENAI_API_KEY": "sk-secret"},
    )
    assert results[0]["status"] == "ok"
    saved = json.loads(recorded.read_text(encoding="utf-8"))
    assert saved["data"]["event"] == "turn.end"
    assert saved["leak"] is None and saved["iso"] == "1"
    # A failing hook is contained; a slow hook is killed at timeout; others still run.
    fail_specs = [
        {
            "id": "fail",
            "event": "turn.end",
            "command": [sys.executable, "-c", "raise SystemExit(3)"],
        },
        {
            "id": "slow",
            "event": "turn.end",
            "command": [sys.executable, "-c", "import time; time.sleep(10)"],
            "timeout": 0.2,
        },
        {"id": "missing", "event": "turn.end", "command": ["definitely-not-a-real-binary-xyz"]},
        {"id": "after", "event": "turn.end", "command": [sys.executable, "-c", "print('ok')"]},
    ]
    started = time.monotonic()
    outcomes = await run_hooks(fail_specs, "turn.end", {})
    elapsed = time.monotonic() - started
    assert [item["status"] for item in outcomes] == ["failed", "timeout", "failed", "ok"]
    assert elapsed < 5.0
    assert "timed out" in outcomes[1]["error"]
    # No matching hooks means no work and no error.
    assert await run_hooks([], "turn.start", {}) == []


# ─── Pure trigger kernels ───────────────────────────────────────────────────


def test_signature_verification_dedupe_redaction_and_ingest_decisions() -> None:
    body = b'{"action":"opened","issue":{"number":7},"comment":{"body":"secret text"}}'
    gh_sig = sign_github(SECRET, body)
    assert gh_sig.startswith("sha256=")
    assert verify_signature("github", SECRET, body, signature=gh_sig) == (True, "")
    assert verify_signature("github", SECRET, body, signature=gh_sig[:-1] + "0")[0] is False
    assert verify_signature("github", SECRET, body, signature=None)[1] == "signature_missing"
    assert verify_signature("github", SECRET, body, signature="md5=abc")[1] == "signature_malformed"
    assert verify_signature("github", "", body, signature=gh_sig) == (False, "secret_missing")
    now = 1_800_000_000
    ts_sig = sign_timestamped(SECRET, now, body)
    assert verify_signature(
        "webhook", SECRET, body, signature=ts_sig, timestamp=str(now), now=now
    ) == (
        True,
        "",
    )
    assert verify_signature(
        "webhook", SECRET, body, signature="sha256=" + ts_sig, timestamp=str(now), now=now
    )[0]
    assert verify_signature(
        "webhook", SECRET, body, signature=ts_sig, timestamp=str(now), now=now + 301
    ) == (
        False,
        "timestamp_out_of_window",
    )
    assert (
        verify_signature("webhook", SECRET, body, signature=ts_sig, timestamp="soon", now=now)[1]
        == "timestamp_missing"
    )
    assert (
        verify_signature("mcp_push", SECRET, body, signature="bad", timestamp=str(now), now=now)[0]
        is False
    )
    # Dedupe keys: explicit delivery id wins; body hash is always included.
    digest = payload_digest(body)
    primary, keys = delivery_key_for("delivery-1", "evt-2", digest)
    assert primary == "delivery:delivery-1" and keys == ["delivery:delivery-1", f"body:{digest}"]
    assert delivery_key_for("", "evt-2", digest)[0] == "event:evt-2"
    assert delivery_key_for("", "", digest)[0] == f"body:{digest}"
    assert delivery_key_for("bad id!", "", digest)[0] == f"body:{digest}"
    # Event vocabulary and allowlists.
    assert event_known_and_allowed("github", "issues", [])
    assert not event_known_and_allowed("github", "bogus_event", [])
    assert event_known_and_allowed("github", "issues", ["issues"])
    assert not event_known_and_allowed("github", "push", ["issues"])
    assert event_known_and_allowed("webhook", "deploy", [])
    assert normalize_allowed_events("issues, push") == ["issues", "push"]
    with pytest.raises(TriggerError):
        normalize_allowed_events(["BAD EVENT"])
    # Summary redaction never copies free-form body/comment content.
    summary = redact_event_summary(
        "github",
        "issues",
        {
            "action": "opened",
            "repository": {"full_name": "owner/repo"},
            "issue": {"number": 7},
            "comment": {"body": "very secret comment"},
            "token": "ghp_secret",
        },
        delivery_id="d-1",
        size=len(body),
    )
    text = json.dumps(summary)
    assert "very secret comment" not in text and "ghp_secret" not in text
    assert summary["repository"] == "owner/repo" and summary["issueNumber"] == 7
    prompt = render_prompt(
        "{{trigger_name}} {{event_type}} {{summary}} {{unknown}}",
        trigger={"id": "t1", "name": "Issue triage"},
        summary=summary,
    )
    assert prompt.startswith("Issue triage issues ") and "{{" not in prompt
    # Ingest decision ordering: verification > enabled > size > event > duplicate > rate > approval.
    base = dict(
        secret_present=True,
        signature_ok=True,
        signature_error="",
        enabled=True,
        payload_size=10,
        max_payload_bytes=100,
        duplicate=False,
        event_allowed=True,
        rate_count=0,
        rate_limit=5,
        require_approval=True,
    )
    assert decide_ingest(**{**base, "secret_present": False})[0] == "reject_secret_missing"
    assert decide_ingest(**{**base, "signature_ok": False})[0] == "reject_signature"
    assert decide_ingest(**{**base, "enabled": False})[0] == "reject_disabled"
    assert decide_ingest(**{**base, "payload_size": 101})[0] == "reject_payload_too_large"
    assert decide_ingest(**{**base, "event_allowed": False})[0] == "reject_unknown_event"
    assert decide_ingest(**{**base, "duplicate": True})[0] == "duplicate"
    assert decide_ingest(**{**base, "rate_count": 5})[0] == "reject_rate_limited"
    assert decide_ingest(**base)[0] == "pending_approval"
    assert decide_ingest(**{**base, "require_approval": False})[0] == "queued"
    assert secret_fingerprint(SECRET) != secret_fingerprint(SECRET + "x")
    assert len(secret_fingerprint(SECRET)) == 32


# ─── HTTP + DB integration ──────────────────────────────────────────────────


@pytest_asyncio.fixture
async def api_env(disposable_postgres, monkeypatch):
    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    monkeypatch.setattr(auth_module, "configured_key", lambda: OPERATOR_KEY)
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("CONTROL_PLANE_TRIGGER_SECRET", SECRET)

    async def no_runner() -> None:
        return None

    monkeypatch.setattr(durable_turns, "start_background_runner", no_runner)
    try:
        yield disposable_postgres
    finally:
        for task in list(mobile_routes._DETACHED_TURNS):
            if not task.done():
                task.cancel()
        shared_db._pool = previous


async def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://test",
    )


def _operator() -> dict[str, str]:
    return {"X-API-Key": OPERATOR_KEY}


def _signed_headers(
    body: bytes,
    *,
    event: str = "webhook",
    delivery: str = "d-1",
    timestamp: int | None = None,
    secret: str = SECRET,
) -> dict[str, str]:
    stamp = int(timestamp if timestamp is not None else time.time())
    headers = {
        "Content-Type": "application/json",
        "X-Machina-Event": event,
        "X-Machina-Delivery": delivery,
        "X-Machina-Timestamp": str(stamp),
        "X-Machina-Signature-256": sign_timestamped(secret, stamp, body),
    }
    if timestamp is not None:
        headers["X-Machina-Timestamp"] = str(timestamp)
    return headers


async def _create_trigger(
    client: httpx.AsyncClient,
    session_id: uuid.UUID,
    *,
    kind: str = "webhook",
    require_approval: bool = True,
    allowed_events: list[str] | None = None,
    rate: int = 30,
    max_payload: int = 1024,
    secret_env: str = "CONTROL_PLANE_TRIGGER_SECRET",
) -> dict:
    response = await client.post(
        "/api/v1/triggers",
        headers=_operator(),
        json={
            "name": "Test trigger",
            "kind": kind,
            "sessionId": str(session_id),
            "secretEnv": secret_env,
            "promptTemplate": "Event {{event_type}} for {{trigger_name}}: {{summary}}",
            "allowedEvents": allowed_events,
            "requireApproval": require_approval,
            "rateLimitPerMinute": rate,
            "maxPayloadBytes": max_payload,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["trigger"]


@pytest.mark.asyncio
async def test_trigger_signed_ingress_replay_malformed_concurrent_and_unknown(
    api_env, monkeypatch
) -> None:
    app = create_app()
    session = await session_manager.create(title="Trigger target")
    async with await _client(app) as client:
        assert (await client.get("/api/v1/triggers", headers=_operator())).json()["triggers"] == []
        # Creating with an unconfigured secret fails closed.
        missing = await client.post(
            "/api/v1/triggers",
            headers=_operator(),
            json={
                "name": "nope",
                "kind": "webhook",
                "sessionId": str(session.id),
                "secretEnv": "MISSING_TRIGGER_SECRET_XYZ",
            },
        )
        assert missing.status_code == 503
        trigger = await _create_trigger(client, session.id, allowed_events=["deploy", "webhook"])
        tid = trigger["id"]
        assert trigger["requireApproval"] is True
        assert (
            "secret" not in json.dumps(trigger).lower()
            or trigger["secretEnv"] == "CONTROL_PLANE_TRIGGER_SECRET"
        )
        assert SECRET not in json.dumps(trigger)
        # Listed in audit/status via GET.
        listed = await client.get(f"/api/v1/triggers/{tid}", headers=_operator())
        assert listed.status_code == 200
        body = json.dumps({"action": "deploy", "id": "e1"}).encode()
        # Unsigned, bad signature, stale timestamp, wrong path -> 401.
        unsigned = await client.post(
            f"/api/v1/triggers/{tid}/webhook", content=body, headers={"X-Machina-Event": "deploy"}
        )
        assert unsigned.status_code == 401
        bad = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=body,
            headers=_signed_headers(body, event="deploy", secret="wrong-secret"),
        )
        assert bad.status_code == 401
        stale = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=body,
            headers=_signed_headers(
                body, event="deploy", delivery="d-stale", timestamp=int(time.time()) - 4000
            ),
        )
        assert stale.status_code == 401
        unknown_path = await client.post(
            "/api/v1/triggers/nonexistent/webhook", content=body, headers=_signed_headers(body)
        )
        assert unknown_path.status_code == 404
        # Disabled trigger rejects.
        await client.patch(f"/api/v1/triggers/{tid}", headers=_operator(), json={"enabled": False})
        disabled = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=body,
            headers=_signed_headers(body, event="deploy", delivery="d-disabled"),
        )
        assert disabled.status_code == 403
        await client.patch(f"/api/v1/triggers/{tid}", headers=_operator(), json={"enabled": True})
        # Malformed JSON with a valid signature -> 400.
        malformed_body = b"{not json"
        malformed = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=malformed_body,
            headers=_signed_headers(malformed_body, event="deploy", delivery="d-malformed"),
        )
        assert malformed.status_code == 400
        # Unknown / disallowed event -> 422.
        unknown_event = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=json.dumps({"event": "other"}).encode(),
            headers=_signed_headers(json.dumps({"event": "other"}).encode(), event="notallowed"),
        )
        assert unknown_event.status_code == 422
        # Oversized payload -> 413.
        big = json.dumps({"pad": "x" * 2000}).encode()
        too_big = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=big,
            headers=_signed_headers(big, event="deploy", delivery="d-big"),
        )
        assert too_big.status_code == 413
        # Valid signed delivery pauses for approval.
        valid_headers = _signed_headers(body, event="deploy", delivery="d-1")
        first = await client.post(
            f"/api/v1/triggers/{tid}/webhook", content=body, headers=valid_headers
        )
        assert first.status_code == 202, first.text
        payload = first.json()
        assert payload["status"] == "pending_approval"
        delivery = payload["delivery"]
        assert delivery["status"] == "pending_approval"
        assert [entry["status"] for entry in delivery["history"]] == [
            "received",
            "pending_approval",
        ]
        # Replay with the same delivery id -> duplicate, no second row.
        replay = await client.post(
            f"/api/v1/triggers/{tid}/webhook", content=body, headers=valid_headers
        )
        assert replay.status_code == 200, replay.text
        assert replay.json()["status"] == "duplicate" and replay.json()["duplicate"] is True
        assert replay.json()["delivery"]["id"] == delivery["id"]
        # Same body with a different delivery id is still deduped by body hash.
        replay_other = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=body,
            headers=_signed_headers(body, event="deploy", delivery="d-other"),
        )
        assert replay_other.status_code == 200
        assert replay_other.json()["delivery"]["id"] == delivery["id"]
        deliveries = await client.get(f"/api/v1/triggers/{tid}/deliveries", headers=_operator())
        assert len(deliveries.json()["deliveries"]) == 1
        # Secret removal/rotation fails closed.
        monkeypatch.delenv("CONTROL_PLANE_TRIGGER_SECRET")
        secret_missing = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=json.dumps({"action": "deploy", "id": "e2"}).encode(),
            headers=_signed_headers(
                json.dumps({"action": "deploy", "id": "e2"}).encode(),
                event="deploy",
                delivery="d-2",
            ),
        )
        assert secret_missing.status_code == 503
        monkeypatch.setenv("CONTROL_PLANE_TRIGGER_SECRET", SECRET + "-rotated")
        rotated = await client.post(
            f"/api/v1/triggers/{tid}/webhook",
            content=json.dumps({"action": "deploy", "id": "e2"}).encode(),
            headers=_signed_headers(
                json.dumps({"action": "deploy", "id": "e2"}).encode(),
                event="deploy",
                delivery="d-2",
            ),
        )
        assert rotated.status_code == 503
        monkeypatch.setenv("CONTROL_PLANE_TRIGGER_SECRET", SECRET)
        # Concurrent distinct deliveries plus concurrent duplicates.
        bodies = [json.dumps({"action": "deploy", "id": f"c{i}"}).encode() for i in range(4)]
        responses = await asyncio.gather(
            *(
                client.post(
                    f"/api/v1/triggers/{tid}/webhook",
                    content=item,
                    headers=_signed_headers(item, event="deploy", delivery=f"c-{i}"),
                )
                for i, item in enumerate(bodies)
            )
        )
        assert sorted(response.status_code for response in responses) == [202, 202, 202, 202]
        identical = json.dumps({"action": "deploy", "id": "same"}).encode()
        same_responses = await asyncio.gather(
            *(
                client.post(
                    f"/api/v1/triggers/{tid}/webhook",
                    content=identical,
                    headers=_signed_headers(identical, event="deploy", delivery="same-1"),
                )
                for _ in range(3)
            )
        )
        assert sorted(response.status_code for response in same_responses) == [200, 200, 202]
        # Rate limit: a low-limit trigger rejects new deliveries with 429.
        limited = await _create_trigger(client, session.id, allowed_events=["deploy"], rate=2)
        codes = []
        for index in range(3):
            item = json.dumps({"action": "deploy", "id": f"r{index}"}).encode()
            response = await client.post(
                f"/api/v1/triggers/{limited['id']}/webhook",
                content=item,
                headers=_signed_headers(item, event="deploy", delivery=f"r-{index}"),
            )
            codes.append(response.status_code)
        assert codes == [202, 202, 429]


@pytest.mark.asyncio
async def test_trigger_github_mcp_push_and_approval_to_durable_turn(api_env, monkeypatch) -> None:
    app = create_app()
    session = await session_manager.create(title="Trigger turn target")
    recorded: list[dict] = []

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

        async def body():
            row_id = turn_id or "feedfacecafe"
            recorded.append(
                {
                    "session_id": str(session_id),
                    "text": req.text,
                    "authority": authority,
                    "turn_id": row_id,
                }
            )
            for kind, payload in (
                (
                    "turn.started",
                    {"type": "turn.started", "sessionId": str(session_id), "turnId": row_id},
                ),
                ("text", {"type": "text", "content": "trigger handled"}),
                ("done", {"type": "done", "status": "completed", "content": "trigger handled"}),
            ):
                from machina.core import turn_events

                await turn_events.append(str(session_id), row_id, kind, payload)
                yield f"data: {json.dumps(payload)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)

    async with await _client(app) as client:
        # GitHub trigger: ping ignored, issues pending, unknown/disallowed rejected.
        gh = await _create_trigger(client, session.id, kind="github", allowed_events=["issues"])
        gh_id = gh["id"]

        def gh_headers(event: str, delivery: str, body: bytes) -> dict[str, str]:
            return {
                "X-GitHub-Event": event,
                "X-GitHub-Delivery": delivery,
                "X-Hub-Signature-256": sign_github(SECRET, body),
                "Content-Type": "application/json",
            }

        ping_body = b'{"zen":"keep it logically awesome"}'
        ping = await client.post(
            f"/api/v1/triggers/{gh_id}/github",
            content=ping_body,
            headers=gh_headers("ping", "p1", ping_body),
        )
        assert ping.status_code == 200 and ping.json()["status"] == "ignored"
        issue_body = json.dumps(
            {"action": "opened", "issue": {"number": 12}, "repository": {"full_name": "owner/repo"}}
        ).encode()
        issues = await client.post(
            f"/api/v1/triggers/{gh_id}/github",
            content=issue_body,
            headers=gh_headers("issues", "gh-1", issue_body),
        )
        assert issues.status_code == 202
        gh_delivery = issues.json()["delivery"]
        assert gh_delivery["status"] == "pending_approval"
        assert gh_delivery["summary"]["issueNumber"] == 12
        assert "comment" not in json.dumps(gh_delivery["summary"])
        bad_event = await client.post(
            f"/api/v1/triggers/{gh_id}/github",
            content=b"{}",
            headers=gh_headers("bogus_event", "gh-2", b"{}"),
        )
        assert bad_event.status_code == 422
        not_allowed = await client.post(
            f"/api/v1/triggers/{gh_id}/github",
            content=b"{}",
            headers=gh_headers("push", "gh-3", b"{}"),
        )
        assert not_allowed.status_code == 422
        # MCP push trigger.
        mcp = await _create_trigger(
            client, session.id, kind="mcp_push", allowed_events=["tool_result"]
        )
        mcp_body = json.dumps({"id": "m1", "tool": "search", "result": "done"}).encode()
        mcp_resp = await client.post(
            f"/api/v1/triggers/{mcp['id']}/mcp",
            content=mcp_body,
            headers=_signed_headers(mcp_body, event="tool_result", delivery="m-1"),
        )
        assert mcp_resp.status_code == 202
        assert mcp_resp.json()["delivery"]["status"] == "pending_approval"
        # Approving the GitHub delivery maps to a durable, ask-capped turn.
        approved = await client.post(
            f"/api/v1/trigger-deliveries/{gh_delivery['id']}/approve", headers=_operator()
        )
        assert approved.status_code == 200, approved.text
        delivery = approved.json()["delivery"]
        assert delivery["status"] == "queued"
        turn_id = delivery["turnId"]
        assert turn_id
        turn = await durable_turns.get_turn(turn_id)
        assert turn is not None
        assert turn["status"] == "queued"
        assert turn["authority"] == {"max_mode": "ask"}
        assert turn["principal"] == f"trigger:{gh_id}"
        assert turn["idempotencyKey"] == f"trigger:{gh_delivery['id']}"
        # Duplicate approve after queueing is idempotent (no second turn).
        again = await client.post(
            f"/api/v1/trigger-deliveries/{gh_delivery['id']}/approve", headers=_operator()
        )
        assert again.status_code == 200
        assert again.json()["delivery"]["turnId"] == turn_id
        # Drain the queued durable turn (fake stream) and observe delivery completion.
        processed = await durable_turns.drain_queued(max_turns=5)
        assert processed == 1
        assert recorded and recorded[0]["session_id"] == str(session.id)
        assert "issues" in recorded[0]["text"] and "Test trigger" in recorded[0]["text"]
        assert recorded[0]["authority"] == {"max_mode": "ask"}
        completed = await client.get(
            f"/api/v1/trigger-deliveries/{gh_delivery['id']}", headers=_operator()
        )
        assert completed.json()["delivery"]["status"] == "completed"
        assert any(
            item["status"] == "completed" for item in completed.json()["delivery"]["history"]
        )
        # Reject flow leaves no turn; approving a rejected delivery is 409.
        rejected = await client.post(
            f"/api/v1/trigger-deliveries/{mcp_resp.json()['delivery']['id']}/reject",
            headers=_operator(),
        )
        assert rejected.status_code == 200 and rejected.json()["delivery"]["status"] == "rejected"
        late = await client.post(
            f"/api/v1/trigger-deliveries/{mcp_resp.json()['delivery']['id']}/approve",
            headers=_operator(),
        )
        assert late.status_code == 409
        # Auto-approved trigger (explicit opt-out) queues a turn at ingest.
        auto = await _create_trigger(
            client,
            session.id,
            allowed_events=["deploy"],
            require_approval=False,
        )
        auto_body = json.dumps({"action": "deploy", "id": "auto-1"}).encode()
        auto_resp = await client.post(
            f"/api/v1/triggers/{auto['id']}/webhook",
            content=auto_body,
            headers=_signed_headers(auto_body, event="deploy", delivery="auto-1"),
        )
        assert auto_resp.status_code == 202, auto_resp.text
        auto_delivery = auto_resp.json()["delivery"]
        assert auto_delivery["status"] == "queued" and auto_delivery["turnId"]
        # Secret rotation after delivery creation blocks approval fail-closed.
        rotated = await _create_trigger(client, session.id, allowed_events=["deploy"])
        rot_body = json.dumps({"action": "deploy", "id": "rot"}).encode()
        rot_resp = await client.post(
            f"/api/v1/triggers/{rotated['id']}/webhook",
            content=rot_body,
            headers=_signed_headers(rot_body, event="deploy", delivery="rot-1"),
        )
        assert rot_resp.status_code == 202
        monkeypatch.setenv("CONTROL_PLANE_TRIGGER_SECRET", "different-secret")
        blocked = await client.post(
            f"/api/v1/trigger-deliveries/{rot_resp.json()['delivery']['id']}/approve",
            headers=_operator(),
        )
        assert blocked.status_code == 409
        # Delete trigger hides deliveries.
        deleted = await client.delete(f"/api/v1/triggers/{rotated['id']}", headers=_operator())
        assert deleted.status_code == 200
        assert (
            await client.get(f"/api/v1/triggers/{rotated['id']}", headers=_operator())
        ).status_code == 404
