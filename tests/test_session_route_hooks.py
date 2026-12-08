"""HTTP session routes emit the same observational hooks as the gateway."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.api.routes.models import CreateSessionRequest
from machina.api.routes.sessions import create_session, delete_session
from machina.core.models import Session
from machina.platform.plugin_runtime import HOOK_SESSION_END, HOOK_SESSION_START


def _install_session_creation(monkeypatch) -> None:
    """Replace shared session creation with an in-memory session."""
    import machina.core.session_service as session_service_module
    import machina.gateway.features.mode as mode

    async def create(**kwargs):
        return Session(
            id=uuid.uuid4(),
            title=kwargs.get("title"),
            agent_id=kwargs.get("agent_id") or "harness",
            state=kwargs.get("state") or {},
            goal=kwargs.get("goal"),
            model=kwargs.get("model"),
            provider=kwargs.get("provider"),
        )

    monkeypatch.setattr(
        session_service_module,
        "session_manager",
        SimpleNamespace(create=AsyncMock(side_effect=create)),
    )
    monkeypatch.setattr(
        session_service_module,
        "agent_registry",
        SimpleNamespace(get=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        session_service_module,
        "config",
        SimpleNamespace(get=lambda key: 4321 if key == "context_budget" else None),
    )
    monkeypatch.setattr(mode, "grant_full_default", AsyncMock(return_value=True))


def _record_emissions(monkeypatch) -> list[tuple[str, dict]]:
    import machina.platform.plugin_runtime as plugin_runtime

    calls: list[tuple[str, dict]] = []

    def emit(event: str, payload: dict) -> int:
        calls.append((event, payload))
        return 1

    monkeypatch.setattr(plugin_runtime, "emit_plugin_hook", emit)
    return calls


def _break_plugin_host(monkeypatch) -> list[tuple[str, dict]]:
    """Make the real helper hit a broken host; the route must still succeed."""
    import machina.platform.plugin_runtime as plugin_runtime

    calls: list[tuple[str, dict]] = []

    class BrokenHost:
        def emit(self, event: str, payload: dict) -> int:
            calls.append((event, payload))
            raise RuntimeError("plugin host is unavailable")

    monkeypatch.setattr(plugin_runtime, "plugin_host", BrokenHost())
    return calls


@pytest.mark.asyncio
async def test_http_session_create_emits_session_start_once(monkeypatch) -> None:
    _install_session_creation(monkeypatch)
    emitted = _record_emissions(monkeypatch)

    result = await create_session(
        CreateSessionRequest(title="HTTP Hooked", model="test-model", provider="openrouter")
    )

    assert result["session"]["title"] == "HTTP Hooked"
    assert emitted == [
        (
            HOOK_SESSION_START,
            {
                "sessionId": result["session"]["id"],
                "agentId": "harness",
                "title": "HTTP Hooked",
            },
        )
    ]


@pytest.mark.asyncio
async def test_http_session_create_survives_hook_failure(monkeypatch) -> None:
    _install_session_creation(monkeypatch)
    attempted = _break_plugin_host(monkeypatch)

    result = await create_session(
        CreateSessionRequest(title="Still Created", model="test-model", provider="openrouter")
    )

    assert result["session"]["title"] == "Still Created"
    assert len(attempted) == 1
    assert attempted[0][0] == HOOK_SESSION_START


@pytest.mark.asyncio
async def test_http_session_delete_emits_session_end_once(monkeypatch) -> None:
    import machina.core.session_service as session_service_module
    import machina.core.turns as turns

    session_id = uuid.uuid4()
    delete = AsyncMock(return_value=True)
    monkeypatch.setattr(
        session_service_module,
        "session_manager",
        SimpleNamespace(delete=delete),
    )
    monkeypatch.setattr(turns, "turn_active", AsyncMock(return_value=False))
    monkeypatch.setattr(turns, "begin_mutation", AsyncMock(return_value="token"))
    monkeypatch.setattr(turns, "end_mutation", AsyncMock(return_value=None))
    emitted = _record_emissions(monkeypatch)

    result = await delete_session(session_id)

    assert result == {"deleted": True}
    delete.assert_awaited_once_with(session_id)
    assert emitted == [(HOOK_SESSION_END, {"sessionId": str(session_id), "deleted": True})]


@pytest.mark.asyncio
async def test_http_session_delete_survives_hook_failure(monkeypatch) -> None:
    import machina.core.session_service as session_service_module
    import machina.core.turns as turns

    session_id = uuid.uuid4()
    monkeypatch.setattr(
        session_service_module,
        "session_manager",
        SimpleNamespace(delete=AsyncMock(return_value=True)),
    )
    monkeypatch.setattr(turns, "turn_active", AsyncMock(return_value=False))
    monkeypatch.setattr(turns, "begin_mutation", AsyncMock(return_value="token"))
    monkeypatch.setattr(turns, "end_mutation", AsyncMock(return_value=None))
    attempted = _break_plugin_host(monkeypatch)

    result = await delete_session(session_id)

    assert result == {"deleted": True}
    assert attempted == [(HOOK_SESSION_END, {"sessionId": str(session_id), "deleted": True})]
