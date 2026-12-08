"""The dedicated session cancel route calls the gateway prompt-cancel seam."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

import machina.api.auth as auth
from machina.api.routes import sessions


class _CancelGateway:
    """Typed fake: the route must call Gateway.call, never open a database."""

    def __init__(self, result: dict[str, Any] | None = None) -> None:
        self.result = result if result is not None else {"cancelled": True}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append((method, params or {}))
        return self.result


def _client(monkeypatch, gateway: _CancelGateway) -> TestClient:
    monkeypatch.setattr(auth, "configured_key", lambda: "test-key")
    app = FastAPI()
    app.router.routes.extend(sessions.router.routes)
    app.state.gateway = gateway
    return TestClient(app)


def test_cancel_route_calls_prompt_cancel_and_returns_its_result(monkeypatch) -> None:
    gateway = _CancelGateway({"cancelled": True, "sessionId": "session-a"})
    client = _client(monkeypatch, gateway)

    response = client.post(
        "/api/v1/sessions/session-a/cancel",
        headers={"X-API-Key": "test-key"},
    )

    assert response.status_code == 200
    assert response.json() == {"cancelled": True, "sessionId": "session-a"}
    assert gateway.calls == [("prompt.cancel", {"sessionId": "session-a"})]


def test_cancel_route_requires_the_session_auth_dependency(monkeypatch) -> None:
    gateway = _CancelGateway()
    client = _client(monkeypatch, gateway)

    response = client.post("/api/v1/sessions/session-a/cancel")

    assert response.status_code == 401
    assert gateway.calls == []
