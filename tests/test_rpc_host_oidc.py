"""OIDC identities cannot mutate the host over the generic RPC bridge."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from machina.api.auth import AuthContext
from machina.api.routes.rpc import _OIDC_ALLOW_HOST_ENV, reject_oidc_host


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
