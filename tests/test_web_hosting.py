"""Hosted web app: sandbox policy, multi-session mobile controls, and ``machina web``."""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest
import pytest_asyncio
from fastapi.responses import StreamingResponse
from typer.testing import CliRunner

import machina.api.auth as auth_module
from machina.api import turn_control
from machina.api.app import create_app
from machina.api.routes import mobile as mobile_routes
from machina.api.routes import webapp as webapp_routes
from machina.api.routes.devices import pairing_registry
from machina.cli import app as cli_app
from machina.core import agent_factory, turn_events, turns
from machina.core.hosted_workspace import normalize_hosted_workspace
from machina.core.models import AgentResponse, StreamEvent
from machina.core.sandbox_mode import (
    SandboxReadiness,
    current_sandbox_readiness,
    evaluate_sandbox_readiness,
)
from machina.core.session import session_manager
from machina.core.session_mode import set_session_mode
from machina.core.steering import apply_steering, pending_steering, steering_inbox
from machina.db.connection import db as shared_db
from machina.permissions import store as approval_store
from machina.permissions.policy import build_request

OPERATOR_KEY = "isolated-operator-key"
web_cli = __import__("machina.cli.web", fromlist=["web"])


# ─── pure sandbox + workspace policy ────────────────────────────────────────


def test_sandbox_readiness_fails_closed_without_isolated_backend() -> None:
    for backend in ("disabled", "local", "none", "bogus"):
        readiness = evaluate_sandbox_readiness(backend, docker_state="ready")
        assert readiness.ready is False
        assert readiness.isolation == "none"
        assert readiness.backend == (backend if backend != "bogus" else "bogus")


def test_sandbox_readiness_requires_ready_docker_for_container_backends() -> None:
    for backend in ("docker", "gvisor", "kata", "firecracker"):
        unavailable = evaluate_sandbox_readiness(backend, docker_state="unavailable")
        degraded = evaluate_sandbox_readiness(
            backend, docker_state="degraded", docker_reason="daemon unreachable"
        )
        ready = evaluate_sandbox_readiness(backend, docker_state="ready")
        assert unavailable.ready is False and unavailable.state == "unavailable"
        assert "Docker" in unavailable.reason
        assert degraded.ready is False and degraded.state == "degraded"
        assert degraded.reason == "daemon unreachable"
        assert ready.ready is True and ready.isolation == "container"
        assert ready.backend == backend


def test_sandbox_readiness_wasm_requires_module_and_wasmtime() -> None:
    missing_module = evaluate_sandbox_readiness("wasm")
    assert missing_module.ready is False
    assert "terminal_wasm_module" in missing_module.reason
    missing_file = evaluate_sandbox_readiness(
        "wasm", wasm_module="/nope/mod.wasm", wasm_module_exists=False, wasmtime_available=True
    )
    assert missing_file.ready is False and "not found" in missing_file.reason
    missing_cli = evaluate_sandbox_readiness(
        "wasm", wasm_module="/ok/mod.wasm", wasm_module_exists=True, wasmtime_available=False
    )
    assert missing_cli.ready is False and "wasmtime" in missing_cli.reason
    ready = evaluate_sandbox_readiness(
        "wasm", wasm_module="/ok/mod.wasm", wasm_module_exists=True, wasmtime_available=True
    )
    assert ready.ready is True and ready.isolation == "wasm"


@pytest.mark.asyncio
async def test_current_sandbox_readiness_uses_configured_backend_and_runtime_report(
    monkeypatch, tmp_path
) -> None:
    from machina.core.config import config
    from machina.core.runtime import runtime_services

    values = {"terminal_sandbox": "gvisor", "terminal_wasm_module": ""}
    monkeypatch.setattr(config, "get", lambda key: values.get(key))
    monkeypatch.setattr(runtime_services, "status", lambda: {"sandbox": "ready"})
    readiness = await current_sandbox_readiness()
    assert readiness.ready is True and readiness.backend == "gvisor"

    monkeypatch.setattr(
        runtime_services,
        "status",
        lambda: {"sandbox": "degraded", "sandbox_reason": "docker daemon unreachable"},
    )
    readiness = await current_sandbox_readiness()
    assert readiness.ready is False and readiness.state == "degraded"

    monkeypatch.setattr(runtime_services, "status", lambda: {})
    readiness = await current_sandbox_readiness()
    assert readiness.ready is False and "not been probed" in readiness.reason

    values["terminal_sandbox"] = "local"
    readiness = await current_sandbox_readiness()
    assert readiness.ready is False and "isolated terminal backend" in readiness.reason

    values["terminal_sandbox"] = "wasm"
    module = tmp_path / "tool.wasm"
    module.write_bytes(b"\0asm")
    values["terminal_wasm_module"] = str(module)
    monkeypatch.setattr("machina.core.sandbox_mode.shutil.which", lambda name: "/usr/bin/wasmtime")
    readiness = await current_sandbox_readiness()
    assert readiness.ready is True and readiness.isolation == "wasm"


def test_hosted_workspace_is_confined_to_the_host_root(tmp_path) -> None:
    root = tmp_path / "work"
    inner = root / "project"
    inner.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    assert normalize_hosted_workspace(None, base=root) is None
    assert normalize_hosted_workspace("", base=root) is None
    assert normalize_hosted_workspace(".", base=root) is None
    assert normalize_hosted_workspace("project", base=root) == "project"
    with pytest.raises(ValueError, match="stay inside"):
        normalize_hosted_workspace("../outside", base=root)
    with pytest.raises(ValueError, match="relative folder"):
        normalize_hosted_workspace(str(outside), base=root)
    with pytest.raises(ValueError, match="does not exist"):
        normalize_hosted_workspace("missing", base=root)
    # Operator absolute pins must still be inside the configured host root.
    assert normalize_hosted_workspace(str(inner), base=root, allow_absolute=True) == "project"
    with pytest.raises(ValueError, match="stay inside"):
        normalize_hosted_workspace(str(outside), base=root, allow_absolute=True)
    link = root / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        return
    with pytest.raises(ValueError, match="stay inside"):
        normalize_hosted_workspace("link", base=root)


# ─── machina web command + static shell ─────────────────────────────────────


def test_web_command_helpers_and_scopes() -> None:
    assert web_cli.web_url(8000) == "http://127.0.0.1:8000"
    assert web_cli.pair_url("http://127.0.0.1:8000/", "ABCD") == "http://127.0.0.1:8000/#pair=ABCD"
    assert set(web_cli.WEB_PAIRING_SCOPES) == {
        "chat",
        "approve",
        "resident:read",
        "resident:write",
        "events",
        "sandbox",
    }


def test_web_command_refuses_sandbox_mode_when_backend_unavailable(tmp_path, monkeypatch) -> None:
    async def not_ready(**_kwargs):
        return SandboxReadiness(
            False, "docker", "degraded", "Docker daemon unreachable", "container"
        )

    monkeypatch.setattr(web_cli, "probe_health", lambda *_a, **_k: None)
    monkeypatch.setattr(web_cli, "current_sandbox_readiness", not_ready)
    result = CliRunner().invoke(
        cli_app,
        ["web", "--workspace", str(tmp_path), "--port", "8123", "--mode", "sandbox", "--no-open"],
    )
    assert result.exit_code == 1
    assert "Sandbox mode is unavailable" in result.output
    assert "Docker daemon unreachable" in result.output


def test_web_command_pairs_browser_and_phone_when_server_already_running(
    tmp_path, monkeypatch
) -> None:
    offered: list[tuple[str, str]] = []

    def fake_mint(base_url, *, api_key, label, scopes):
        offered.append((label, api_key))
        assert "sandbox" in scopes
        return "LOCAL-CODE" if label == "This browser" else "PHONE-CODE"

    monkeypatch.setattr(
        web_cli, "probe_health", lambda *_a, **_k: {"status": "ok", "service": "machina"}
    )
    monkeypatch.setattr(web_cli, "mint_pairing_code_http", fake_mint)
    monkeypatch.setattr(web_cli, "_configured_api_key", lambda: "operator-secret")
    monkeypatch.setattr(web_cli, "_open_later", lambda *_a, **_k: None)
    monkeypatch.setattr(
        web_cli,
        "fetch_running_meta",
        lambda *_a, **_k: {
            "workspace": {"root": "/srv/actual-workspace"},
            "modes": {"default": "ask"},
            "sandbox": {
                "ready": True,
                "backend": "gvisor",
                "state": "ready",
                "reason": "",
                "isolation": "container",
            },
        },
    )
    monkeypatch.setattr(
        web_cli,
        "current_sandbox_readiness",
        lambda **_k: _async_value(SandboxReadiness(True, "docker", "ready", "", "container")),
    )
    result = CliRunner().invoke(
        cli_app,
        ["web", "--workspace", str(tmp_path), "--port", "8123", "--no-open"],
    )
    assert result.exit_code == 0, result.output
    assert "already running" in result.output
    assert "http://127.0.0.1:8123/#pair=LOCAL-CODE" in result.output
    assert "PHONE-CODE" in result.output
    assert "tailscale serve --bg 8123" in result.output
    assert "/srv/actual-workspace" in result.output
    assert "gvisor/container" in result.output
    assert "operator-secret" not in result.output
    assert [label for label, _key in offered] == ["This browser", "Phone or other browser"]


def test_web_command_reports_missing_operator_key_when_pairing_existing_server(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        web_cli, "probe_health", lambda *_a, **_k: {"status": "ok", "service": "machina"}
    )
    monkeypatch.setattr(web_cli, "_configured_api_key", lambda: "")
    monkeypatch.setattr(web_cli, "fetch_running_meta", lambda *_a, **_k: None)
    monkeypatch.setattr(
        web_cli,
        "current_sandbox_readiness",
        lambda **_k: _async_value(
            SandboxReadiness(False, "disabled", "unavailable", "isolated backend required", "none")
        ),
    )
    result = CliRunner().invoke(
        cli_app,
        ["web", "--workspace", str(tmp_path), "--port", "8123", "--no-open"],
    )
    assert result.exit_code == 1
    assert "MACHINA_API_KEY" in result.output


def test_web_command_starts_server_with_minted_codes_and_workspace_env(
    tmp_path, monkeypatch
) -> None:
    calls: dict[str, object] = {}

    monkeypatch.setattr(web_cli, "probe_health", lambda *_a, **_k: None)
    monkeypatch.setattr(
        web_cli,
        "current_sandbox_readiness",
        lambda **_k: _async_value(
            SandboxReadiness(False, "disabled", "unavailable", "isolated backend required", "none")
        ),
    )

    async def fake_codes():
        return "LOCAL-CODE", "REMOTE-CODE"

    monkeypatch.setattr(web_cli, "_mint_local_codes", fake_codes)
    monkeypatch.setattr(web_cli, "_open_later", lambda *_a, **_k: calls.update(opened=True))

    import uvicorn

    import machina.api.app as api_app
    import machina.db.lifecycle as lifecycle

    monkeypatch.setattr(api_app, "create_app", lambda: calls.update(app=True) or object())
    monkeypatch.setattr(lifecycle, "acquire", lambda role: calls.update(role=role) or None)
    monkeypatch.setattr(lifecycle, "release", lambda lease: None)

    def fake_run(target, *, host, port, factory):
        calls["uvicorn"] = (target, host, port, factory)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.delenv("MACHINA_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("MACHINA_EXECUTION_MODE", raising=False)
    result = CliRunner().invoke(
        cli_app,
        ["web", "--workspace", str(tmp_path), "--port", "8124", "--no-open"],
    )
    assert result.exit_code == 0, result.output
    assert "http://127.0.0.1:8124/#pair=LOCAL-CODE" in result.output
    assert "REMOTE-CODE" in result.output
    assert calls["uvicorn"] == ("machina.api.app:create_app", "127.0.0.1", 8124, True)
    assert calls["role"] == "serve"
    import os

    assert os.environ["MACHINA_WORKSPACE_ROOT"] == str(tmp_path.resolve())
    assert os.environ["MACHINA_EXECUTION_MODE"] == "ask"


@pytest.mark.asyncio
async def test_web_shell_serves_static_assets_with_csp_and_rejects_traversal(
    tmp_path, monkeypatch
) -> None:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>Machina</title>", encoding="utf-8")
    (static / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (static / "sw.js").write_text("self.addEventListener('fetch', () => {})", encoding="utf-8")
    (static / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    monkeypatch.setattr(webapp_routes, "static_dir", lambda: static)
    monkeypatch.setattr(auth_module, "configured_key", lambda: "test-key")
    app = create_app()
    async with _client(app) as client:
        root = await client.get("/")
        assert root.status_code == 200
        assert "Machina" in root.text
        assert root.headers["content-type"].startswith("text/html")
        assert "default-src 'self'" in root.headers["content-security-policy"]
        assert root.headers["x-content-type-options"] == "nosniff"
        assert root.headers["cache-control"] == "no-store"
        asset = await client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "javascript" in asset.headers["content-type"]
        worker = await client.get("/sw.js")
        assert worker.status_code == 200
        assert worker.headers["service-worker-allowed"] == "/"
        missing = await client.get("/assets/../secret.txt")
        assert missing.status_code == 404
        missing_icon = await client.get("/icons/nope.svg")
        assert missing_icon.status_code == 404
        assert webapp_routes._static_file("../secret.txt") is None
        health = await client.get("/health")
        assert health.status_code == 200


async def _async_value(value):
    return value


async def _wait_for_done(session_id, timeout: float = 8.0, minimum: int = 1) -> list[dict]:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        events = await turn_events.read(session_id, limit=500)
        if len([event for event in events if event["type"] == "done"]) >= minimum:
            return events
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"timed out waiting for terminal in {session_id}: {events}")
        await asyncio.sleep(0.02)


# ─── mobile API: meta, sessions, mode, steering, cancel, sandbox ────────────


@pytest_asyncio.fixture
async def api_env(disposable_postgres, monkeypatch):
    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    monkeypatch.setattr(auth_module, "configured_key", lambda: OPERATOR_KEY)
    monkeypatch.setenv("MACHINA_HTTP_RATE_LIMIT", "10000")
    monkeypatch.delenv("MACHINA_TRUSTED_PROXIES", raising=False)
    await pairing_registry.clear()
    turn_control.reset_for_tests()
    try:
        yield disposable_postgres
    finally:
        pending = list(mobile_routes._DETACHED_TURNS)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        turn_control.reset_for_tests()
        shared_db._pool = previous


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://test",
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _device(*, scopes=None, label="test phone"):
    from machina.api import device_tokens

    return await device_tokens.create_device(label=label, scopes=scopes)


def _ready(ready: bool = True, *, reason: str = "", state: str = "") -> SandboxReadiness:
    return SandboxReadiness(
        ready=ready,
        backend="docker",
        state=state or ("ready" if ready else "degraded"),
        reason="" if ready else (reason or "Docker daemon unreachable"),
        isolation="container",
    )


def test_turn_control_cancel_unregisters_only_matching_control() -> None:
    async def run() -> None:
        session_id = str(uuid.uuid4())
        gate = asyncio.Event()
        control = turn_control.ActiveTurn(session_id, "turn-a", "turn:turn-a:nonce")
        turn_control.register(control)
        assert turn_control.active_snapshot()[session_id] == {
            "turnId": "turn-a",
            "cancelled": False,
        }
        assert "owner" not in json.dumps(turn_control.active_snapshot()).lower()

        async def waiter() -> None:
            control.attach_task(asyncio.current_task())
            await control.cancel_event.wait()

        task = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert (await turn_control.request_cancel(session_id, turn_id="other"))[
            "cancelled"
        ] is False
        outcome = await turn_control.request_cancel(session_id, turn_id="turn-a")
        assert outcome == {"cancelled": True, "turnId": "turn-a"}
        await asyncio.wait({task}, timeout=1)
        assert task.done()
        # A stale handle cannot unregister the replacement.
        replacement = turn_control.ActiveTurn(session_id, "turn-b", "turn:turn-b:nonce")
        turn_control.register(replacement)
        turn_control.unregister(control)
        assert turn_control.get_active(session_id) is replacement
        turn_control.unregister(replacement)
        assert turn_control.get_active(session_id) is None
        gate.set()

    asyncio.run(run())


@pytest.mark.asyncio
async def test_meta_reports_scoped_modes_and_strips_mcp_secrets(api_env, monkeypatch) -> None:
    async def ready():
        return _ready(True)

    monkeypatch.setattr(mobile_routes, "current_sandbox_readiness", ready)

    class FakeConnectors:
        async def list(self):
            return [
                {
                    "id": "github",
                    "display_name": "GitHub",
                    "kind": "mcp",
                    "enabled": True,
                    "transport": "streamable_http",
                    "state": "connected",
                    "endpoint": "https://user:secret@example.invalid/mcp?token=abc",
                    "header_refs": {"Authorization": "GITHUB_TOKEN"},
                    "command": "/bin/secret",
                }
            ]

    from machina.core.runtime import runtime_services

    monkeypatch.setattr(runtime_services, "get_connector_service", lambda: FakeConnectors())
    app = create_app()
    _row, default_token = await _device(label="Phone")
    _row2, sandbox_token = await _device(scopes=["chat", "sandbox", "approve"], label="Laptop")
    async with _client(app) as client:
        default_meta = await client.get("/api/v1/mobile/meta", headers=_auth(default_token))
        assert default_meta.status_code == 200, default_meta.text
        body = default_meta.json()
        assert body["operator"] is False
        assert body["modes"] == {"allowed": ["ask"], "default": "ask"}
        assert body["sandbox"]["ready"] is True
        assert body["device"]["label"] == "Phone"
        assert "sandbox" not in body["scopes"]
        text = default_meta.text
        assert "secret" not in text
        assert "GITHUB_TOKEN" not in text
        assert "header_refs" not in text
        assert body["mcp"] == [
            {
                "id": "github",
                "displayName": "GitHub",
                "kind": "mcp",
                "enabled": True,
                "transport": "streamable_http",
                "state": "connected",
                "serverName": "",
                "error": "",
            }
        ]

        sandbox_meta = await client.get("/api/v1/mobile/meta", headers=_auth(sandbox_token))
        assert sandbox_meta.json()["modes"]["allowed"] == ["ask", "sandbox"]
        assert "sandbox" in sandbox_meta.json()["scopes"]

        operator_meta = await client.get("/api/v1/mobile/meta", headers={"X-API-Key": OPERATOR_KEY})
        assert operator_meta.status_code == 200
        assert operator_meta.json()["operator"] is True
        assert operator_meta.json()["modes"]["allowed"] == ["ask", "workspace", "sandbox", "full"]
        assert "principal" in operator_meta.json()


@pytest.mark.asyncio
async def test_device_session_creation_and_mode_switching_are_fail_closed(
    api_env, monkeypatch
) -> None:
    not_ready = _ready(False)
    calls = {"ready": not_ready}

    async def readiness():
        return calls["ready"]

    monkeypatch.setattr(mobile_routes, "current_sandbox_readiness", readiness)
    app = create_app()
    _row, plain = await _device(label="Phone")  # legacy default scopes, no sandbox
    _row2, sandbox_device = await _device(scopes=["chat", "sandbox"], label="Laptop")
    async with _client(app) as client:
        for mode, expected in (("full", 403), ("workspace", 403), ("sandbox", 403)):
            denied = await client.post(
                "/api/v1/mobile/sessions",
                headers=_auth(plain),
                json={"title": "Nope", "executionMode": mode},
            )
            assert denied.status_code == expected, (mode, denied.text)
        # Even with the scope, sandbox creation is refused while isolation is unavailable.
        blocked = await client.post(
            "/api/v1/mobile/sessions",
            headers=_auth(sandbox_device),
            json={"title": "Leaked?", "executionMode": "sandbox"},
        )
        assert blocked.status_code == 409, blocked.text
        detail = blocked.json()["detail"]
        assert detail["type"] == "sandbox.unavailable"
        assert "Docker" in detail["reason"]
        listed = await client.get("/api/v1/mobile/sessions", headers=_auth(sandbox_device))
        assert all(item["title"] != "Leaked?" for item in listed.json()["sessions"])

        created = await client.post(
            "/api/v1/mobile/sessions",
            headers=_auth(sandbox_device),
            json={"title": "Sandbox work", "executionMode": "sandbox"},
        )
        assert created.status_code == 409
        calls["ready"] = _ready(True)
        created = await client.post(
            "/api/v1/mobile/sessions",
            headers=_auth(sandbox_device),
            json={"title": "Sandbox work", "executionMode": "sandbox"},
        )
        assert created.status_code == 201, created.text
        session_body = created.json()["session"]
        assert session_body["executionMode"] == "sandbox"
        assert session_body["kind"] == "harness"
        assert session_body["running"] is False
        assert created.json()["sandbox"]["ready"] is True
        sid = session_body["id"]

        # Switch it down to ask and back; mode changes are checked server-side.
        to_ask = await client.post(
            f"/api/v1/mobile/sessions/{sid}/mode",
            headers=_auth(sandbox_device),
            json={"mode": "ask"},
        )
        assert to_ask.status_code == 200, to_ask.text
        assert to_ask.json()["session"]["executionMode"] == "ask"
        calls["ready"] = _ready(False)
        refused = await client.post(
            f"/api/v1/mobile/sessions/{sid}/mode",
            headers=_auth(sandbox_device),
            json={"mode": "sandbox"},
        )
        assert refused.status_code == 409
        assert refused.json()["detail"]["type"] == "sandbox.unavailable"
        refreshed = await session_manager.get_fresh(uuid.UUID(sid))
        assert refreshed is not None and refreshed.execution_mode == "ask"

        # Plain device cannot switch to sandbox; nobody via this route can enable full.
        calls["ready"] = _ready(True)
        no_scope = await client.post(
            f"/api/v1/mobile/sessions/{sid}/mode",
            headers=_auth(plain),
            json={"mode": "sandbox"},
        )
        assert no_scope.status_code == 403 and "sandbox" in no_scope.text
        no_full = await client.post(
            f"/api/v1/mobile/sessions/{sid}/mode",
            headers=_auth(sandbox_device),
            json={"mode": "full"},
        )
        assert no_full.status_code == 403
        # An ask session created by a device stays ask even when full is requested.
        ask_created = await client.post(
            "/api/v1/mobile/sessions",
            headers=_auth(plain),
            json={"title": "Ask work"},
        )
        assert ask_created.status_code == 201
        assert ask_created.json()["session"]["executionMode"] == "ask"


@pytest.mark.asyncio
async def test_sandbox_turn_admission_is_enforced_for_devices_and_operators(
    api_env, monkeypatch
) -> None:
    calls: dict[str, object] = {}

    async def fake_stream(session_id, req, *, resume=None, persist=False, authority=None):
        calls["authority"] = authority
        calls["persist"] = persist

        async def body():
            yield 'data: {"type": "turn.started", "turnId": "abc123abc123"}\n\n'
            yield "data: [DONE]\n\n"

        return StreamingResponse(body(), media_type="text/event-stream")

    monkeypatch.setattr(mobile_routes, "_stream_session", fake_stream)
    session = await session_manager.create(title="Sandboxed")
    await session_manager.set_execution_mode(session.id, "sandbox")
    set_session_mode(str(session.id), "sandbox")
    # Start each scenario from a clean claim so the fake stream can be accepted.
    from machina.core.session_mode import reset_for_tests as reset_modes

    app = create_app()
    _row, plain = await _device(scopes=["chat"])
    _row2, sandbox_device = await _device(scopes=["chat", "sandbox"])
    async with _client(app) as client:
        calls["ready"] = _ready(False)

        async def not_ready():
            return _ready(False)

        monkeypatch.setattr(mobile_routes, "current_sandbox_readiness", not_ready)
        for headers in (_auth(sandbox_device), {"X-API-Key": OPERATOR_KEY}):
            rejected = await client.post(
                f"/api/v1/mobile/sessions/{session.id}/turns",
                headers=headers,
                json={"text": "run in sandbox"},
            )
            assert rejected.status_code == 409, rejected.text
            assert rejected.json()["detail"]["type"] == "sandbox.unavailable"
        assert "authority" not in calls

        no_scope = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(plain),
            json={"text": "run anyway"},
        )
        assert no_scope.status_code == 403
        assert "sandbox scope" in no_scope.text

    async def ready():
        return _ready(True)

    monkeypatch.setattr(mobile_routes, "current_sandbox_readiness", ready)
    app = create_app()
    async with _client(app) as client:
        accepted = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(sandbox_device),
            json={"text": "run in sandbox"},
        )
        assert accepted.status_code == 202, accepted.text
        assert calls["authority"] == {"max_mode": "sandbox", "terminal_backend": "sandbox"}
        assert calls["persist"] is True
    reset_modes()
    await session_manager.set_execution_mode(session.id, "ask")


@pytest.mark.asyncio
async def test_workspace_pin_is_confined_for_devices(api_env, monkeypatch, tmp_path) -> None:
    from machina.core.config import config

    root = tmp_path / "work"
    (root / "sub").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setitem(config._session_overrides, "workspace_root", str(root))
    app = create_app()
    _row, token = await _device(scopes=["chat"], label="Phone")
    async with _client(app) as client:
        ok = await client.post(
            "/api/v1/mobile/sessions",
            headers=_auth(token),
            json={"title": "Scoped", "workspace": "sub"},
        )
        assert ok.status_code == 201, ok.text
        assert ok.json()["session"]["workspaceRoot"] == "sub"
        for bad in ("../work", str(outside), "missing"):
            rejected = await client.post(
                "/api/v1/mobile/sessions",
                headers=_auth(token),
                json={"title": "Bad", "workspace": bad},
            )
            assert rejected.status_code == 400, (bad, rejected.text)
        renamed = await client.patch(
            f"/api/v1/mobile/sessions/{ok.json()['session']['id']}",
            headers=_auth(token),
            json={"title": "Renamed"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["session"]["title"] == "Renamed"


@pytest.mark.asyncio
async def test_session_activity_counts_approvals_events_and_ownership_scoping(api_env) -> None:
    app = create_app()
    first = await session_manager.create(title="First")
    second = await session_manager.create(title="Second")
    # Seed independent data per session; neither may bleed into the other.
    await turn_events.append(first.id, "t1", "text", {"type": "text", "content": "a"})
    await turn_events.append(first.id, "t1", "text", {"type": "text", "content": "b"})
    await turn_events.append(second.id, "t2", "text", {"type": "text", "content": "c"})
    request = build_request(
        operation="process.exec",
        argv=["/bin/true"],
        cwd="/tmp",
        workspace="/tmp",
        agent_id="harness",
        session_id=str(first.id),
        turn_id="turn00000001",
        tool="terminal",
        mode="ask",
    )
    await approval_store.create_approval(request, "operator")
    _row, token = await _device(scopes=["chat", "events", "approve"])
    async with _client(app) as client:
        listed = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
        assert listed.status_code == 200
        by_id = {item["id"]: item for item in listed.json()["sessions"]}
        assert by_id[str(first.id)]["pendingApprovals"] == 1
        assert by_id[str(first.id)]["lastEventSeq"] == 2
        assert by_id[str(first.id)]["running"] is False
        assert by_id[str(second.id)]["pendingApprovals"] == 0
        assert by_id[str(second.id)]["lastEventSeq"] == 1
        assert by_id[str(first.id)]["activeTurnId"] is None
        # History carries the same activity plus a snapshot cursor.
        history = await client.get(
            f"/api/v1/mobile/sessions/{first.id}/history", headers=_auth(token)
        )
        snapshot = history.json()
        assert snapshot["cursor"] == 2
        assert snapshot["session"]["pendingApprovals"] == 1
        # Unscoped approval listing still groups both sessions cleanly.
        approvals = await client.get(
            f"/api/v1/mobile/approvals?sessionId={first.id}", headers=_auth(token)
        )
        assert len(approvals.json()["approvals"]) == 1
        assert approvals.json()["approvals"][0]["session_id"] == str(first.id)


@pytest.mark.asyncio
async def test_steer_endpoint_queues_for_active_turn_and_engine_delivers(
    api_env, monkeypatch
) -> None:
    from machina.core.context import context_manager

    session = await session_manager.create(title="Steerable")
    started = asyncio.Event()
    proceed = asyncio.Event()
    delivered: dict[str, list[str]] = {}

    class SteeringAgent:
        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            inbox = steering_inbox.get()
            delivered["owner"] = [getattr(inbox, "owner_token", "")[:5]]
            yield StreamEvent(type="text", content="working")
            started.set()
            await proceed.wait()
            messages: list[dict[str, str]] = []
            assert pending_steering(uuid.UUID(str(session_id))) is True
            assert await apply_steering(uuid.UUID(str(session_id)), "harness", messages) is True
            delivered["messages"] = [message["content"] for message in messages]
            yield StreamEvent(type="done", response=AgentResponse(content="finished"))

    async def build(_session):
        return SteeringAgent()

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    app = create_app()
    _row, token = await _device(scopes=["chat", "events", "approve"])
    async with _client(app) as client:
        accepted = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/turns",
            headers=_auth(token),
            json={"text": "start"},
        )
        assert accepted.status_code == 202, accepted.text
        await asyncio.wait_for(started.wait(), timeout=5)
        deadline = asyncio.get_running_loop().time() + 5
        while turn_control.get_active(session.id) is None:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.01)
        active = turn_control.get_active(session.id)
        assert active is not None and active.turn_id == accepted.json()["turnId"]

        steering = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/steering", headers=_auth(token)
        )
        assert steering.status_code == 200 and steering.json()["items"] == []
        queued = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/steer",
            headers=_auth(token),
            json={"text": "focus on the failing test"},
        )
        assert queued.status_code == 200, queued.text
        payload = queued.json()
        assert payload["queued"] is True and payload["id"]
        assert [item["text"] for item in payload["items"]] == ["focus on the failing test"]
        listed = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/steering", headers=_auth(token)
        )
        assert [item["text"] for item in listed.json()["items"]] == ["focus on the failing test"]
        # Another queued item can be withdrawn before delivery.
        second = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/steer",
            headers=_auth(token),
            json={"text": "withdraw me"},
        )
        assert second.status_code == 200
        removed = await client.delete(
            f"/api/v1/mobile/sessions/{session.id}/steering/{second.json()['id']}",
            headers=_auth(token),
        )
        assert removed.status_code == 200 and removed.json()["removed"] is True
        assert [item["text"] for item in removed.json()["items"]] == ["focus on the failing test"]
        proceed.set()
        await _wait_for_done(session.id)
        deadline = asyncio.get_running_loop().time() + 8
        while await turns.turn_active(session.id):
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.05)
        assert delivered["messages"] == ["focus on the failing test"]
        assert delivered["owner"] != [""]
        remaining = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/steering", headers=_auth(token)
        )
        assert remaining.json()["items"] == []
        replay = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/events?follow=false", headers=_auth(token)
        )
        types = [
            json.loads(line[6:])["type"]
            for line in replay.text.splitlines()
            if line.startswith("data: {")
        ]
        assert "steering.queued" in types
        assert "done" in types
        chunks = await context_manager.get_recent_context(session.id)
        assert any(row["payload"].get("content") == "focus on the failing test" for row in chunks)
        # No active turn: steering is refused with an explicit conflict.
        idle = await client.post(
            f"/api/v1/mobile/sessions/{session.id}/steer",
            headers=_auth(token),
            json={"text": "late"},
        )
        assert idle.status_code == 409


@pytest.mark.asyncio
async def test_cancel_endpoint_stops_detached_turn_cleanup_and_terminal_once(
    api_env, monkeypatch
) -> None:
    session = await session_manager.create(title="Cancel me")
    gate = asyncio.Event()
    agent_started = asyncio.Event()

    class SlowAgent:
        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            yield StreamEvent(type="text", content="working")
            agent_started.set()
            await gate.wait()
            yield StreamEvent(type="done", response=AgentResponse(content="late"))

    async def build(_session):
        return SlowAgent()

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    app = create_app()
    _row, token = await _device(scopes=["chat", "events"])
    try:
        async with _client(app) as client:
            accepted = await client.post(
                f"/api/v1/mobile/sessions/{session.id}/turns",
                headers=_auth(token),
                json={"text": "run"},
            )
            assert accepted.status_code == 202, accepted.text
            await asyncio.wait_for(agent_started.wait(), timeout=5)
            listed = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
            target = next(
                item for item in listed.json()["sessions"] if item["id"] == str(session.id)
            )
            assert target["running"] is True
            assert target["activeTurnId"] == accepted.json()["turnId"]

            cancelled = await client.post(
                f"/api/v1/mobile/sessions/{session.id}/cancel",
                headers=_auth(token),
                json={"turnId": accepted.json()["turnId"]},
            )
            assert cancelled.status_code == 200, cancelled.text
            assert cancelled.json() == {
                "sessionId": str(session.id),
                "cancelled": True,
                "turnId": accepted.json()["turnId"],
            }
            events = await _wait_for_done(session.id)
            deadline = asyncio.get_running_loop().time() + 8
            while await turns.turn_active(session.id):
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.05)
            terminals = [event for event in events if event["type"] == "done"]
            assert len(terminals) == 1, events
            assert terminals[0]["payload"]["status"] == "cancelled"
            listed = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
            target = next(
                item for item in listed.json()["sessions"] if item["id"] == str(session.id)
            )
            assert target["running"] is False
            again = await client.post(
                f"/api/v1/mobile/sessions/{session.id}/cancel",
                headers=_auth(token),
                json={},
            )
            assert again.status_code == 200 and again.json()["cancelled"] is False
    finally:
        gate.set()


@pytest.mark.asyncio
async def test_multiple_sessions_run_detached_concurrently_and_scope_streams(
    api_env, monkeypatch
) -> None:
    first = await session_manager.create(title="One")
    second = await session_manager.create(title="Two")
    gates = {str(first.id): asyncio.Event(), str(second.id): asyncio.Event()}
    started = {str(first.id): asyncio.Event(), str(second.id): asyncio.Event()}

    class GatedAgent:
        def __init__(self, key: str) -> None:
            self.key = key

        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            yield StreamEvent(type="text", content=f"working on {text}")
            started[self.key].set()
            await gates[self.key].wait()
            yield StreamEvent(type="done", response=AgentResponse(content=f"done {text}"))

    async def build(session):
        return GatedAgent(str(session.id))

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    app = create_app()
    _row, token = await _device(scopes=["chat", "events"])
    try:
        async with _client(app) as client:
            a = await client.post(
                f"/api/v1/mobile/sessions/{first.id}/turns",
                headers=_auth(token),
                json={"text": "alpha"},
            )
            b = await client.post(
                f"/api/v1/mobile/sessions/{second.id}/turns",
                headers=_auth(token),
                json={"text": "beta"},
            )
            assert a.status_code == 202 and b.status_code == 202
            await asyncio.wait_for(started[str(first.id)].wait(), timeout=5)
            await asyncio.wait_for(started[str(second.id)].wait(), timeout=5)
            busy = await client.post(
                f"/api/v1/mobile/sessions/{first.id}/turns",
                headers=_auth(token),
                json={"text": "second turn on same session"},
            )
            assert busy.status_code == 409
            listed = await client.get("/api/v1/mobile/sessions", headers=_auth(token))
            by_id = {item["id"]: item for item in listed.json()["sessions"]}
            assert by_id[str(first.id)]["running"] is True
            assert by_id[str(second.id)]["running"] is True
            # Finish only the second session; the first keeps running independently.
            gates[str(second.id)].set()
            await _wait_for_done(second.id)
            deadline = asyncio.get_running_loop().time() + 8
            while await turns.turn_active(second.id):
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.05)
            assert await turns.turn_active(first.id) is True
            # While the first turn is live, its replay carries only its own turn.
            live_first = await client.get(
                f"/api/v1/mobile/sessions/{first.id}/events?follow=false", headers=_auth(token)
            )
            live_second = await client.get(
                f"/api/v1/mobile/sessions/{second.id}/events?follow=false", headers=_auth(token)
            )
            assert str(first.id) in live_first.text and str(second.id) not in live_first.text
            assert str(second.id) in live_second.text and str(first.id) not in live_second.text
            gates[str(first.id)].set()
            await _wait_for_done(first.id)
            deadline = asyncio.get_running_loop().time() + 8
            while await turns.turn_active(first.id):
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.05)
            # Completed replay contains each session's own content only.
            first_events = await client.get(
                f"/api/v1/mobile/sessions/{first.id}/events?follow=false", headers=_auth(token)
            )
            second_events = await client.get(
                f"/api/v1/mobile/sessions/{second.id}/events?follow=false", headers=_auth(token)
            )
            assert "alpha" in first_events.text and "beta" not in first_events.text
            assert "beta" in second_events.text and "alpha" not in second_events.text
    finally:
        for gate in gates.values():
            gate.set()


@pytest.mark.asyncio
async def test_context_and_artifacts_endpoints_are_scoped_and_redacted(api_env) -> None:
    from machina.core.context import context_manager

    session = await session_manager.create(title="Inspect", goal="ship token=supersecretvalue")
    await context_manager.add_chunk(session.id, "harness", "user_message", {"content": "hello"})
    other = await session_manager.create(title="Other")
    await context_manager.add_chunk(other.id, "harness", "user_message", {"content": "private"})
    app = create_app()
    _row, token = await _device(scopes=["chat"])
    async with _client(app) as client:
        context = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/context", headers=_auth(token)
        )
        assert context.status_code == 200, context.text
        body = context.json()
        assert body["session"]["id"] == str(session.id)
        assert len(body["chunks"]) == 1
        assert "hello" in body["chunks"][0]["preview"]
        assert "private" not in context.text
        assert "supersecretvalue" not in body["goal"]
        artifacts = await client.get(
            f"/api/v1/mobile/sessions/{session.id}/artifacts", headers=_auth(token)
        )
        assert artifacts.status_code == 200, artifacts.text
        assert artifacts.json()["artifacts"] == []
        missing = await client.get(
            f"/api/v1/mobile/sessions/{uuid.uuid4()}/context", headers=_auth(token)
        )
        assert missing.status_code == 404
