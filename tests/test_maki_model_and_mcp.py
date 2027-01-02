"""End-to-end tests for Maki model selection and shared Machina MCP access."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from machina.api.routes import rpc
from machina.api.routes.models import RpcRequest
from machina.gateway.features import METHODS
from machina.gateway.features import resident as resident_rpc
from machina.gateway.local_transport import allow_notch_local


@pytest.mark.asyncio
async def test_resident_models_list_and_model_set_round_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Maki can list Machina's shared providers/models and pin a model onto its
    resident session (and optionally save as default) without exposing raw
    session.setModel to the notch token."""
    assert "resident.models.list" in METHODS
    assert "resident.model.set" in METHODS

    sid = uuid.uuid4()
    session_state = SimpleNamespace(
        id=sid, agent_id="harness", provider=None, model=None, execution_mode="workspace"
    )

    async def fake_ensure_session():
        return {"session_id": str(sid), "autonomy_mode": "auto-safe"}, session_state

    async def fake_providers_list(_gw, _params):
        return {
            "selected": "openrouter",
            "providers": [
                {"name": "openrouter", "kind": "builtin", "selected": True},
                {"name": "anthropic", "kind": "builtin", "selected": False},
            ],
        }

    async def fake_models_list(_gw, params):
        prov = params["provider"]
        return {
            "provider": prov,
            "source": "models.dev",
            "models": [
                {"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6"},
                {"id": "gpt-5.4", "name": "GPT-5.4"},
            ],
            "fetchError": None,
        }

    async def fake_set_model(session_id, *, model=None, provider=None):
        assert session_id == sid
        if provider is not None:
            session_state.provider = provider
        if model is not None:
            session_state.model = model

    async def fake_clear_model(session_id):
        assert session_id == sid
        session_state.provider = None
        session_state.model = None

    async def fake_get_fresh(session_id):
        assert session_id == sid
        return session_state

    @asynccontextmanager
    async def fake_mutation_scope(_session_id):
        yield "tok"

    from machina.core import config as cfg_mod
    from machina.core import session as session_mod
    from machina.gateway.features import providers_feature
    from machina.resident import runtime

    saved_cfg: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(runtime, "ensure_session", fake_ensure_session)
    monkeypatch.setattr(providers_feature, "providers_list", fake_providers_list)
    monkeypatch.setattr(providers_feature, "models_list", fake_models_list)
    monkeypatch.setattr(session_mod.session_manager, "set_model", fake_set_model)
    monkeypatch.setattr(session_mod.session_manager, "clear_model", fake_clear_model)
    monkeypatch.setattr(session_mod.session_manager, "get_fresh", fake_get_fresh)
    monkeypatch.setattr("machina.core.turns.mutation_scope", fake_mutation_scope)
    monkeypatch.setattr(
        cfg_mod.config, "set", lambda k, v, persist=False: saved_cfg.append((k, v, persist))
    )

    gw = SimpleNamespace(
        provider="openrouter",
        model="deepseek-v4.1-flash",
        _local_only=False,
        require_db=lambda: None,
    )

    with allow_notch_local():
        listed = await resident_rpc.resident_models_list(gw, {})
        assert listed["provider"] == "openrouter"
        assert listed["model"] == "deepseek-v4.1-flash"
        assert len(listed["providers"]) == 2
        assert [m["id"] for m in listed["models"]] == ["claude-sonnet-4-6", "gpt-5.4"]

        switched = await resident_rpc.resident_model_set(
            gw,
            {"provider": "anthropic", "model": "claude-sonnet-4-6", "saveDefault": True},
        )
        assert switched["provider"] == "anthropic"
        assert switched["model"] == "claude-sonnet-4-6"
        assert switched["pinnedProvider"] == "anthropic"
        assert switched["pinnedModel"] == "claude-sonnet-4-6"
        assert ("provider", "anthropic", True) in saved_cfg
        assert ("model", "claude-sonnet-4-6", True) in saved_cfg

        inherited = await resident_rpc.resident_model_set(gw, {"inherit": True})
        assert inherited["pinnedProvider"] is None
        assert inherited["pinnedModel"] is None
        assert inherited["model"] == "claude-sonnet-4-6"  # inherited from updated gw default


@pytest.mark.asyncio
async def test_notch_token_can_manage_shared_mcp_scoped_to_resident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Maki's notch token has full access to Machina's shared MCP registry
    (list/catalog/configure/connect/disconnect/remove/oauth), while session-bound
    MCP calls stay locked to Maki's own resident session."""
    resident_sid = str(uuid.uuid4())
    foreign_sid = str(uuid.uuid4())
    dispatched: list[tuple[str, dict]] = []

    async def fake_ensure_session():
        return {"session_id": resident_sid}, SimpleNamespace(id=uuid.UUID(resident_sid))

    async def fake_call(method: str, params: dict):
        dispatched.append((method, dict(params)))
        return {"ok": True, "method": method}

    from machina.resident import runtime

    monkeypatch.setattr(runtime, "ensure_session", fake_ensure_session)
    monkeypatch.setattr(rpc, "is_notch_token", lambda val: val == "maki-notch-secret")

    gw = SimpleNamespace(call=fake_call, require_db=lambda: None, _local_only=False)
    request = SimpleNamespace(
        headers={"x-machina-notch": "maki-notch-secret"},
        app=SimpleNamespace(state=SimpleNamespace(gateway=gw)),
    )

    for method, params in (
        ("mcp.list", {}),
        ("mcp.catalog", {}),
        ("mcp.configure", {"config": {"id": "context7"}}),
        ("mcp.preview", {"id": "context7", "sessionId": resident_sid}),
        ("mcp.connect", {"id": "context7", "sessionId": resident_sid, "digest": "abc"}),
        ("mcp.disconnect", {"id": "context7"}),
        ("mcp.remove", {"id": "context7"}),
        ("mcp.oauth.preview", {"id": "linear", "sessionId": resident_sid}),
        (
            "mcp.oauth.start",
            {"id": "linear", "sessionId": resident_sid, "previewId": "p", "digest": "d"},
        ),
        ("mcp.oauth.open", {"id": "linear", "sessionId": resident_sid, "operationId": "op"}),
    ):
        res = await rpc.rpc_dispatch(RpcRequest(method=method, params=params), request)
        assert res["result"]["ok"] is True

    # Session-scoped MCP connect for an unrelated session must stay blocked (403).
    with pytest.raises(HTTPException) as exc:
        await rpc.rpc_dispatch(
            RpcRequest(
                method="mcp.connect",
                params={"id": "context7", "sessionId": foreign_sid, "digest": "abc"},
            ),
            request,
        )
    assert exc.value.status_code == 403

    # Raw session.setModel must remain 403 for notch credentials.
    with pytest.raises(HTTPException) as exc2:
        await rpc.rpc_dispatch(
            RpcRequest(
                method="session.setModel", params={"sessionId": resident_sid, "inherit": True}
            ),
            request,
        )
    assert exc2.value.status_code == 403
