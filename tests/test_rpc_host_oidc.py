"""OIDC identities cannot mutate the host over the generic RPC bridge."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from machina.api.auth import AuthContext
from machina.api.routes.rpc import (
    _OIDC_ALLOW_HOST_ENV,
    reject_oidc_host,
    reject_remote_control_plane,
)


def _context(method: str) -> AuthContext:
    return AuthContext(principal=f"{method}:operator", scopes=frozenset(), method=method)


def test_oidc_cannot_call_host_methods(monkeypatch):
    monkeypatch.delenv(_OIDC_ALLOW_HOST_ENV, raising=False)
    with pytest.raises(HTTPException) as raised:
        reject_oidc_host(_context("oidc"), "host.addKey")
    assert raised.value.status_code == 403


def test_api_key_can_call_host_methods(monkeypatch):
    monkeypatch.delenv(_OIDC_ALLOW_HOST_ENV, raising=False)
    reject_oidc_host(_context("api_key"), "host.addKey")


def test_oidc_can_call_non_host_methods(monkeypatch):
    monkeypatch.delenv(_OIDC_ALLOW_HOST_ENV, raising=False)
    reject_oidc_host(_context("oidc"), "sessions.list")


def test_remote_setup_explicitly_opts_oidc_host_access_in(monkeypatch):
    monkeypatch.setenv(_OIDC_ALLOW_HOST_ENV, "1")
    reject_oidc_host(_context("oidc"), "host.addKey")


@pytest.mark.parametrize(
    "method",
    [
        "host.addKey",
        "host.setup",
        "config.set",
        "mode.set",
        "runtime.selectWorkspace",
        "workspace.open",
        "secrets.set",
        "skills.learn",
        "agents.save",
    ],
)
def test_http_gateway_rejects_control_plane_methods(method):
    with pytest.raises(HTTPException) as raised:
        reject_remote_control_plane(SimpleNamespace(_local_only=False), method)
    assert raised.value.status_code == 403


def test_stdio_gateway_keeps_control_plane_methods():
    reject_remote_control_plane(SimpleNamespace(_local_only=True), "config.set")


def test_http_gateway_keeps_ordinary_session_methods():
    reject_remote_control_plane(SimpleNamespace(_local_only=False), "sessions.list")
