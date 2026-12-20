"""HTTP authentication: operator credentials and paired mobile devices.

Operator credentials are the local ``MACHINA_API_KEY`` (via ``.env``) or,
when configured, an OIDC bearer token. If neither is configured the server
refuses operator-authenticated requests with 503 rather than silently running
wide open.

Paired devices authenticate with ``Authorization: Bearer mdc_...``. They are
resolved through hashed, revocable rows in ``client_devices`` and carry only
the narrow mobile scopes. Device credentials are intentionally rejected by
the operator surface (``require_principal`` / ``require_api_key`` /
``require_rpc_auth``): a phone must never gain generic ``/rpc``, host, or
provider authority just because it can read its own conversations.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, status

from machina.api import oidc
from machina.api.device_tokens import (
    MOBILE_SCOPES,
    DeviceStoreUnavailable,
    DeviceTokenRejected,
    is_device_token,
    resolve_device_token,
)
from machina.security.secrets import get_secret

logger = logging.getLogger(__name__)

API_KEY_ENV = "MACHINA_API_KEY"
NOTCH_HEADER = "X-Machina-Notch"

#: Operator credentials retain the historical full surface. Device scopes are
#: intersected with MOBILE_SCOPES at resolution time.
ALL_SCOPES = frozenset(MOBILE_SCOPES)


@dataclass(frozen=True)
class AuthContext:
    """Resolved caller identity for one HTTP request."""

    principal: str
    scopes: frozenset[str]
    method: str = "api_key"
    device_id: str | None = None

    @property
    def is_device(self) -> bool:
        return self.method == "device"


def configured_key() -> str | None:
    try:
        return get_secret(API_KEY_ENV)
    except Exception as exc:
        # Fail closed, but leave a non-secret diagnostic for operators:
        # a backend outage must not look identical to a missing setting.
        logger.warning("API key backend unavailable (%s)", type(exc).__name__)
        return None


def _extract(authorization: str | None, x_api_key: str | None) -> str | None:
    if x_api_key:
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def authenticate(
    authorization: str | None,
    x_api_key: str | None,
) -> AuthContext:
    """Resolve any accepted credential to a principal + scope set."""
    # Vault/AWS backends use synchronous HTTP; keep that potentially
    # blocking work off the event loop on cache expiry.
    expected = await asyncio.to_thread(configured_key)
    presented = _extract(authorization, x_api_key)
    if presented is not None and is_device_token(presented):
        try:
            device = await resolve_device_token(presented)
        except DeviceTokenRejected:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "invalid or missing credentials",
                headers={"WWW-Authenticate": "Bearer"},
            ) from None
        except DeviceStoreUnavailable:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "device authentication is unavailable",
            ) from None
        return AuthContext(
            principal=device.principal,
            scopes=device.scopes,
            method="device",
            device_id=device.device_id,
        )
    # Constant-time comparison so a wrong key cannot be guessed by timing.
    if expected and presented is not None:
        try:
            if hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8")):
                return AuthContext(principal="http", scopes=ALL_SCOPES, method="api_key")
        except (TypeError, UnicodeError):
            pass
    if presented is not None and oidc.configured():
        if not oidc.allowed_subjects():
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "OIDC is configured but no operator subjects are allowed; "
                f"set {oidc.OIDC_ALLOWED_SUBJECTS_ENV}",
            )
        try:
            principal = await asyncio.to_thread(oidc.verify_token, presented)
            return AuthContext(principal=principal, scopes=ALL_SCOPES, method="oidc")
        except oidc.OIDCError:
            logger.warning("OIDC bearer token rejected")
    if not expected and not oidc.configured():
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"authentication not configured; set {API_KEY_ENV} or {oidc.OIDC_ISSUER_ENV} "
            f"and {oidc.OIDC_AUDIENCE_ENV}",
        )
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "invalid or missing credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _reject_device(auth: AuthContext, surface: str) -> None:
    if auth.is_device:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"device credentials are scoped to /api/v1/mobile, not {surface}",
        )


async def require_auth(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> AuthContext:
    """FastAPI dependency: any accepted credential, including a device."""
    return await authenticate(authorization, x_api_key)


async def require_mobile_auth(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> AuthContext:
    """FastAPI dependency for the narrow mobile facade."""
    return await authenticate(authorization, x_api_key)


def require_scope(scope: str):
    """Dependency factory enforcing one mobile scope (operators hold all)."""
    if scope not in MOBILE_SCOPES:
        raise ValueError(f"unknown mobile scope: {scope}")

    async def dependency(auth: AuthContext = Depends(require_mobile_auth)) -> AuthContext:
        if scope not in auth.scopes:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"missing required scope: {scope}",
            )
        return auth

    return dependency


async def require_principal(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> str:
    """Authenticate an operator and return the human principal.

    API keys map to the stable ``http`` principal (the historical approval
    identity); OIDC tokens map to ``oidc:<subject>``. Paired devices are
    rejected here even though ``authenticate`` can resolve them.
    """
    auth = await authenticate(authorization, x_api_key)
    _reject_device(auth, "the operator API")
    return auth.principal


async def require_operator(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> AuthContext:
    """FastAPI dependency: operator credential context (never a device)."""
    auth = await authenticate(authorization, x_api_key)
    _reject_device(auth, "the operator API")
    return auth


async def require_api_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> None:
    """FastAPI dependency: operator API key or OIDC token (never a device)."""
    auth = await authenticate(authorization, x_api_key)
    _reject_device(auth, "the operator API")


async def require_rpc_auth(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    x_machina_notch: str | None = Header(default=None, alias="X-Machina-Notch"),
) -> AuthContext:
    """Authenticate /rpc with an operator credential or the local notch token."""
    from machina.resident.token import is_notch_token

    if is_notch_token(x_machina_notch):
        return AuthContext(principal="notch", scopes=ALL_SCOPES, method="notch")
    auth = await authenticate(authorization, x_api_key)
    _reject_device(auth, "/rpc")
    return auth


__all__ = [
    "ALL_SCOPES",
    "API_KEY_ENV",
    "AuthContext",
    "authenticate",
    "configured_key",
    "require_api_key",
    "require_auth",
    "require_mobile_auth",
    "require_operator",
    "require_principal",
    "require_rpc_auth",
    "require_scope",
]
