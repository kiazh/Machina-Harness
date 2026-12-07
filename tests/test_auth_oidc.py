"""OIDC resource-server fallback alongside the local API key."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from machina.api import auth, oidc


def _run(coro):
    return asyncio.run(coro)


def _keypair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return private, private_pem, private.public_key()


def test_oidc_is_off_unless_issuer_and_audience_are_both_set(monkeypatch) -> None:
    monkeypatch.delenv(oidc.OIDC_ISSUER_ENV, raising=False)
    monkeypatch.delenv(oidc.OIDC_AUDIENCE_ENV, raising=False)
    assert oidc.settings() is None
    assert oidc.configured() is False
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    assert oidc.configured() is False


def test_oidc_without_an_operator_allowlist_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(auth, "configured_key", lambda: None)
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    monkeypatch.setenv(oidc.OIDC_AUDIENCE_ENV, "machina-api")
    monkeypatch.delenv(oidc.OIDC_ALLOWED_SUBJECTS_ENV, raising=False)
    with pytest.raises(HTTPException) as raised:
        _run(auth.require_principal("Bearer alice", None))
    assert raised.value.status_code == 503


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/oidc",
        "https://192.168.1.10/oidc",
        "https://0.0.0.0/oidc",
        "https://224.0.0.1/oidc",
        "https://metadata.google.internal/oidc",
    ],
)
def test_oidc_endpoint_policy_rejects_metadata_and_private_addresses(monkeypatch, url) -> None:
    monkeypatch.delenv(oidc.OIDC_ALLOW_PRIVATE_ENV, raising=False)
    assert oidc._safe_endpoint(url) is False


def test_oidc_endpoint_policy_allows_public_and_loopback(monkeypatch) -> None:
    monkeypatch.delenv(oidc.OIDC_ALLOW_PRIVATE_ENV, raising=False)
    assert oidc._safe_endpoint("https://issuer.example/oidc") is True
    assert oidc._safe_endpoint("http://localhost:8080/oidc") is True
    assert oidc._safe_endpoint("http://127.0.0.1:8080/oidc") is True
    assert oidc._safe_endpoint("http://[::1]:8080/oidc") is True


def test_oidc_endpoint_policy_rejects_hostname_that_resolves_to_metadata(monkeypatch) -> None:
    monkeypatch.delenv(oidc.OIDC_ALLOW_PRIVATE_ENV, raising=False)
    monkeypatch.setattr(oidc, "_host_addresses", lambda _host: ("169.254.169.254",))
    assert oidc._safe_endpoint("https://rebind.example/oidc") is False


def test_oidc_endpoint_policy_allows_private_resolution_with_opt_in(monkeypatch) -> None:
    monkeypatch.setattr(oidc, "_host_addresses", lambda _host: ("10.0.0.5",))
    monkeypatch.delenv(oidc.OIDC_ALLOW_PRIVATE_ENV, raising=False)
    assert oidc._safe_endpoint("https://idp.internal.example/oidc") is False
    monkeypatch.setenv(oidc.OIDC_ALLOW_PRIVATE_ENV, "1")
    assert oidc._safe_endpoint("https://idp.internal.example/oidc") is True


def test_oidc_refuses_multiple_operators_without_explicit_opt_in(monkeypatch) -> None:
    monkeypatch.delenv(oidc.OIDC_MULTI_OPERATOR_ENV, raising=False)
    with pytest.raises(oidc.OIDCError, match="no per-user isolation"):
        oidc.validate_operator_scope(("alice", "bob"))
    oidc.validate_operator_scope(("alice",))

    monkeypatch.setenv(oidc.OIDC_MULTI_OPERATOR_ENV, "1")
    oidc.validate_operator_scope(("alice", "bob"))


def test_multi_operator_startup_refusal_is_actionable(monkeypatch) -> None:
    from machina.api.app import create_app

    monkeypatch.setattr(auth, "configured_key", lambda: "local-key")
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    monkeypatch.setenv(oidc.OIDC_AUDIENCE_ENV, "machina-api")
    monkeypatch.setenv(oidc.OIDC_ALLOWED_SUBJECTS_ENV, "alice,bob")
    monkeypatch.delenv(oidc.OIDC_MULTI_OPERATOR_ENV, raising=False)
    with pytest.raises(RuntimeError, match="MACHINA_OIDC_MULTI_OPERATOR=1"):
        create_app()


def test_oidc_discovery_never_requests_a_metadata_issuer(monkeypatch) -> None:
    calls: list[str] = []

    def fail_if_called(url, **kwargs):
        calls.append(url)
        raise AssertionError("discovery must not run for an unsafe issuer")

    monkeypatch.setattr(oidc.httpx, "get", fail_if_called)
    with pytest.raises(oidc.OIDCError, match="issuer"):
        oidc._discover_jwks_url("https://169.254.169.254/latest/meta-data", "")
    assert calls == []


def test_principal_accepts_the_local_api_key(monkeypatch) -> None:
    monkeypatch.setattr(auth, "configured_key", lambda: "local-key")
    monkeypatch.delenv(oidc.OIDC_ISSUER_ENV, raising=False)
    monkeypatch.delenv(oidc.OIDC_AUDIENCE_ENV, raising=False)
    assert _run(auth.require_principal(None, "local-key")) == "http"
    with pytest.raises(HTTPException) as raised:
        _run(auth.require_principal("Bearer wrong", None))
    assert raised.value.status_code == 401


def test_unconfigured_auth_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(auth, "configured_key", lambda: None)
    monkeypatch.delenv(oidc.OIDC_ISSUER_ENV, raising=False)
    monkeypatch.delenv(oidc.OIDC_AUDIENCE_ENV, raising=False)
    with pytest.raises(HTTPException) as raised:
        _run(auth.require_principal(None, None))
    assert raised.value.status_code == 503


def test_principal_uses_oidc_when_the_local_key_is_absent(monkeypatch) -> None:
    monkeypatch.setattr(auth, "configured_key", lambda: None)
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    monkeypatch.setenv(oidc.OIDC_AUDIENCE_ENV, "machina-api")
    monkeypatch.setenv(oidc.OIDC_ALLOWED_SUBJECTS_ENV, "alice")
    monkeypatch.setattr(oidc, "verify_token", lambda token: f"oidc:{token}")
    assert _run(auth.require_principal("Bearer alice", None)) == "oidc:alice"
    with pytest.raises(HTTPException) as raised:
        _run(auth.require_principal(None, None))
    assert raised.value.status_code == 401


def test_oidc_verifies_signature_audience_issuer_and_returns_subject(monkeypatch) -> None:
    jwt = pytest.importorskip("jwt")
    private, _, public = _keypair()
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    monkeypatch.setenv(oidc.OIDC_AUDIENCE_ENV, "machina-api")
    monkeypatch.setenv(oidc.OIDC_JWKS_ENV, "https://issuer.example/jwks.json")
    monkeypatch.setenv(oidc.OIDC_SUBJECT_ENV, "sub")
    monkeypatch.setenv(oidc.OIDC_ALLOWED_SUBJECTS_ENV, "user-123")
    oidc.reset_cache()
    monkeypatch.setattr(
        oidc,
        "_jwk_client",
        lambda _url: SimpleNamespace(
            get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public)
        ),
    )
    token = jwt.encode(
        {
            "sub": "user-123",
            "iss": "https://issuer.example",
            "aud": "machina-api",
            "exp": int(time.time()) + 60,
        },
        private,
        algorithm="RS256",
        headers={"kid": "test"},
    )
    assert oidc.verify_token(token) == "oidc:user-123"


def test_oidc_rejects_a_subject_outside_the_operator_allowlist(monkeypatch) -> None:
    jwt = pytest.importorskip("jwt")
    private, _, public = _keypair()
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    monkeypatch.setenv(oidc.OIDC_AUDIENCE_ENV, "machina-api")
    monkeypatch.setenv(oidc.OIDC_JWKS_ENV, "https://issuer.example/jwks.json")
    monkeypatch.setenv(oidc.OIDC_ALLOWED_SUBJECTS_ENV, "someone-else")
    oidc.reset_cache()
    monkeypatch.setattr(
        oidc,
        "_jwk_client",
        lambda _url: SimpleNamespace(
            get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public)
        ),
    )
    token = jwt.encode(
        {
            "sub": "user-123",
            "iss": "https://issuer.example",
            "aud": "machina-api",
            "exp": int(time.time()) + 60,
        },
        private,
        algorithm="RS256",
        headers={"kid": "test"},
    )
    with pytest.raises(oidc.OIDCError, match="not an authorized operator"):
        oidc.verify_token(token)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"aud": "other-api"}, "bearer token rejected"),
        ({"exp": 1}, "bearer token rejected"),
        ({"sub": ""}, "token has no sub claim"),
    ],
)
def test_oidc_rejects_bad_claims(monkeypatch, overrides, message) -> None:
    jwt = pytest.importorskip("jwt")
    private, _, public = _keypair()
    monkeypatch.setenv(oidc.OIDC_ISSUER_ENV, "https://issuer.example")
    monkeypatch.setenv(oidc.OIDC_AUDIENCE_ENV, "machina-api")
    monkeypatch.setenv(oidc.OIDC_JWKS_ENV, "https://issuer.example/jwks.json")
    monkeypatch.setenv(oidc.OIDC_ALLOWED_SUBJECTS_ENV, "user-123")
    oidc.reset_cache()
    monkeypatch.setattr(
        oidc,
        "_jwk_client",
        lambda _url: SimpleNamespace(
            get_signing_key_from_jwt=lambda _token: SimpleNamespace(key=public)
        ),
    )
    claims = {
        "sub": "user-123",
        "iss": "https://issuer.example",
        "aud": "machina-api",
        "exp": int(time.time()) + 60,
        **overrides,
    }
    token = jwt.encode(claims, private, algorithm="RS256", headers={"kid": "test"})
    with pytest.raises(oidc.OIDCError, match=message):
        oidc.verify_token(token)
