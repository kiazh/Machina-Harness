"""Optional OIDC resource-server authentication.

The local API key remains the zero-config path. When
``MACHINA_OIDC_ISSUER`` and ``MACHINA_OIDC_AUDIENCE`` are configured, a
Bearer JWT is verified against the issuer's JWKS and used as the human
principal for approvals. This module is import-safe when the optional
``oidc`` extra is not installed.
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import os
import socket
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

import httpx

OIDC_ISSUER_ENV = "MACHINA_OIDC_ISSUER"
OIDC_AUDIENCE_ENV = "MACHINA_OIDC_AUDIENCE"
OIDC_JWKS_ENV = "MACHINA_OIDC_JWKS_URL"
OIDC_ALGORITHMS_ENV = "MACHINA_OIDC_ALGORITHMS"
OIDC_SUBJECT_ENV = "MACHINA_OIDC_SUBJECT_CLAIM"
OIDC_ALLOWED_SUBJECTS_ENV = "MACHINA_OIDC_ALLOWED_SUBJECTS"
OIDC_ALLOW_PRIVATE_ENV = "MACHINA_OIDC_ALLOW_PRIVATE_ENDPOINTS"
OIDC_MULTI_OPERATOR_ENV = "MACHINA_OIDC_MULTI_OPERATOR"
_MAX_DISCOVERY_BYTES = 1_000_000
_BLOCKED_HOSTNAMES = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
    }
)


class OIDCError(ValueError):
    """A bearer token failed OIDC validation."""


@dataclass(frozen=True)
class OIDCSettings:
    issuer: str
    audience: str
    jwks_url: str = ""
    algorithms: tuple[str, ...] = ("RS256",)
    subject_claim: str = "sub"
    allowed_subjects: tuple[str, ...] = ()


def settings() -> OIDCSettings | None:
    issuer = os.environ.get(OIDC_ISSUER_ENV, "").strip().rstrip("/")
    audience = os.environ.get(OIDC_AUDIENCE_ENV, "").strip()
    if not issuer or not audience:
        return None
    algorithms = tuple(
        part.strip()
        for part in os.environ.get(OIDC_ALGORITHMS_ENV, "RS256").split(",")
        if part.strip()
    )
    allowed = tuple(
        part
        for part in os.environ.get(OIDC_ALLOWED_SUBJECTS_ENV, "").replace(",", " ").split()
        if part
    )
    return OIDCSettings(
        issuer=issuer,
        audience=audience,
        jwks_url=os.environ.get(OIDC_JWKS_ENV, "").strip(),
        algorithms=algorithms or ("RS256",),
        subject_claim=os.environ.get(OIDC_SUBJECT_ENV, "sub").strip() or "sub",
        allowed_subjects=allowed,
    )


def configured() -> bool:
    return settings() is not None


def allowed_subjects() -> tuple[str, ...]:
    config = settings()
    return config.allowed_subjects if config is not None else ()


def multi_operator_enabled() -> bool:
    return os.environ.get(OIDC_MULTI_OPERATOR_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def validate_operator_scope(subjects: tuple[str, ...] | list[str]) -> None:
    """Refuse the vulnerable multi-principal configuration by default.

    Machina has no per-principal session/approval isolation. Every allowlisted
    OIDC subject (and every holder of the shared API key) therefore acts as
    the same operator. A multi-subject allowlist is only accepted when the
    operator explicitly acknowledges that shared workspace by setting
    ``MACHINA_OIDC_MULTI_OPERATOR=1``.
    """
    distinct = {subject for subject in subjects if subject}
    if len(distinct) > 1 and not multi_operator_enabled():
        raise OIDCError(
            "MACHINA_OIDC_ALLOWED_SUBJECTS names multiple operators, but Machina "
            "has no per-user isolation; list one operator, or set "
            f"{OIDC_MULTI_OPERATOR_ENV}=1 to accept a shared workspace"
        )


_ASYMMETRIC_ALGORITHMS = frozenset(
    {
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "PS384",
        "PS512",
        "ES256",
        "ES384",
        "ES512",
        "EdDSA",
    }
)


def _private_endpoints_allowed() -> bool:
    return os.environ.get(OIDC_ALLOW_PRIVATE_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


_DNS_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=2, thread_name_prefix="machina-oidc-dns"
)


@lru_cache(maxsize=128)
def _host_addresses(hostname: str) -> tuple[str, ...]:
    """Resolve a host with a short bound; failures are treated as unknown.

    Resolving at validation time closes the static ``nip.io``-style bypass.
    A determined DNS-rebinding attacker can still change the answer between
    this check and the TLS connection; the residual is documented.
    """
    try:
        future = _DNS_POOL.submit(socket.getaddrinfo, hostname, 443, 0, socket.SOCK_STREAM)
        infos = future.result(timeout=2.0)
    except Exception:
        return ()
    return tuple(sorted({info[4][0] for info in infos if info[4]}))


def _address_allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # Loopback must be checked before reserved: ::1 is flagged reserved by the
    # stdlib even though it is the intended local development endpoint.
    if address.is_loopback:
        return True
    # Link-local covers the cloud metadata addresses (169.254.169.254 and
    # fd00:ec2::254). Unspecified/multicast/reserved are never a reachable
    # identity provider. Private is opt-in so an on-prem IdP stays usable.
    if (
        address.is_link_local
        or address.is_unspecified
        or address.is_multicast
        or address.is_reserved
    ):
        return False
    if address.is_private:
        return _private_endpoints_allowed()
    return address.is_global


def _safe_endpoint(url: str) -> bool:
    parsed = urlparse(url)
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if not hostname or hostname in _BLOCKED_HOSTNAMES:
        return False
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and not _address_allowed(address):
        return False
    if address is None and parsed.scheme == "https":
        for resolved in _host_addresses(hostname):
            try:
                if not _address_allowed(ipaddress.ip_address(resolved)):
                    return False
            except ValueError:
                return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and hostname in {"localhost", "127.0.0.1", "::1"}


@lru_cache(maxsize=8)
def _discover_jwks_url(issuer: str, explicit: str) -> str:
    if explicit:
        if not _safe_endpoint(explicit):
            raise OIDCError("OIDC JWKS URL must use HTTPS or loopback HTTP")
        return explicit
    if not _safe_endpoint(issuer):
        raise OIDCError(
            "OIDC issuer must be an HTTPS URL and must not target a metadata, "
            "link-local, unspecified, or multicast address"
        )
    url = f"{issuer}/.well-known/openid-configuration"
    with (
        httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client,
        client.stream("GET", url) as response,
    ):
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > _MAX_DISCOVERY_BYTES:
                raise OIDCError("issuer discovery document is too large")
    payload = json.loads(body)
    jwks_url = payload.get("jwks_uri")
    if not isinstance(jwks_url, str) or not _safe_endpoint(jwks_url):
        raise OIDCError("issuer did not advertise an HTTPS JWKS URI")
    return jwks_url


@lru_cache(maxsize=8)
def _jwk_client(jwks_url: str) -> Any:
    try:
        from jwt import PyJWKClient
    except ImportError as error:  # pragma: no cover - optional extra
        raise OIDCError("OIDC requires the optional 'oidc' dependency") from error
    return PyJWKClient(jwks_url)


def verify_token(token: str) -> str:
    """Verify *token* and return a human-facing OIDC principal string."""
    config = settings()
    if config is None:
        raise OIDCError("OIDC is not configured")
    try:
        import jwt
    except ImportError as error:  # pragma: no cover - optional extra
        raise OIDCError("OIDC requires the optional 'oidc' dependency") from error
    algorithms = tuple(part for part in config.algorithms if part in _ASYMMETRIC_ALGORITHMS)
    if not algorithms:
        raise OIDCError("OIDC algorithms must be asymmetric signing algorithms")
    try:
        jwks_url = _discover_jwks_url(config.issuer, config.jwks_url)
        signing_key = _jwk_client(jwks_url).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=list(algorithms),
            audience=config.audience,
            issuer=config.issuer,
            options={"require": ["exp", "iss", "aud"]},
        )
    except OIDCError:
        raise
    except Exception as error:
        raise OIDCError("bearer token rejected") from error
    subject = claims.get(config.subject_claim)
    if not isinstance(subject, str) or not subject.strip():
        raise OIDCError(f"token has no {config.subject_claim} claim")
    subject = subject.strip()
    if len(subject) > 200:
        raise OIDCError("token subject claim is too long")
    if not config.allowed_subjects:
        raise OIDCError(
            f"OIDC operator allowlist is not configured; set {OIDC_ALLOWED_SUBJECTS_ENV}"
        )
    if subject not in config.allowed_subjects:
        raise OIDCError("OIDC subject is not an authorized operator")
    validate_operator_scope(config.allowed_subjects)
    return f"oidc:{subject}"


def reset_cache() -> None:
    """Test seam: clear discovery/JWKS caches after env changes."""
    _discover_jwks_url.cache_clear()
    _jwk_client.cache_clear()
