"""Paired-device bearer credentials for the narrow mobile surface.

Device tokens are high-entropy opaque strings. Only a SHA-256 hash is stored;
``token_prefix`` exists so authentication can find the candidate row with one
indexed read before the constant-time hash comparison. A leaked database row
therefore cannot be replayed as a bearer token.

The module deliberately knows nothing about routes. Authentication
(:mod:`machina.api.auth`) and the devices router share it.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from machina.db.connection import db

logger = logging.getLogger(__name__)

TOKEN_PREFIX = "mdc_"
_TOKEN_RE = re.compile(r"^mdc_([0-9a-f]{16})_([A-Za-z0-9_-]{32,128})$")
#: Paired device tokens expire unless the operator explicitly configures a
#: different lifetime. A lost device stops working without manual revocation.
DEVICE_TTL_DAYS = 30

#: The only scopes a paired device may hold. Anything outside this set is
#: rejected at pairing time so a typo can never become a privilege.
MOBILE_SCOPES: tuple[str, ...] = (
    "chat",
    "approve",
    "resident:read",
    "resident:write",
    "events",
    "push",
    # Opt-in: drive sessions whose execution mode is isolated ``sandbox``.
    # Never granted implicitly by the API default pairing request or implied
    # by ``chat``; the hosted web command requests it explicitly for its
    # short-lived pairing codes, and every sandbox turn still requires a
    # ready isolated backend server-side.
    "sandbox",
)
#: Backwards-compatible default for ``POST /api/v1/devices/pairing-codes``
#: when the operator omits scopes. ``machina web`` mints codes with the
#: explicit web set (including ``sandbox``).
DEFAULT_SCOPES: tuple[str, ...] = (
    "chat",
    "approve",
    "resident:read",
    "resident:write",
    "events",
    "push",
)

#: Mutating authority that must stay on the local/operator surface. Kept
#: explicit for testability and documentation; these are never assignable.
DENIED_SCOPES: frozenset[str] = frozenset(
    {
        "resident.grant",
        "resident.grant.kill",
        "resident.kill",
        "resident.setup",
        "resident_desktop",
        "host",
        "host.*",
        "interop.run",
        "secrets",
        "secrets.*",
        "config.set",
        "providers",
        "providers.*",
        "rpc",
    }
)


class DeviceTokenRejected(ValueError):
    """A credential with device-token shape failed validation."""


class DeviceStoreUnavailable(RuntimeError):
    """The database is not available to validate/resolve devices."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class DeviceAuth:
    device_id: str
    principal: str
    scopes: frozenset[str]
    owner_user_id: str | None = None
    team_id: str | None = None


def is_device_token(value: str | None) -> bool:
    """True only for a well-formed ``mdc_<prefix>_<secret>`` credential."""
    return bool(value and _TOKEN_RE.fullmatch(value.strip()))


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.strip().encode("utf-8")).hexdigest()


def normalize_scopes(scopes: Any) -> tuple[str, ...]:
    """Validate/return a canonical scope tuple (raises ``ValueError``)."""
    if scopes is None:
        return DEFAULT_SCOPES
    if isinstance(scopes, str):
        raw = [part.strip() for part in scopes.split(",") if part.strip()]
    elif isinstance(scopes, (list, tuple, set, frozenset)):
        raw = [str(part).strip() for part in scopes if str(part).strip()]
    else:
        raise ValueError("scopes must be a list of strings")
    denied = sorted(set(raw) & DENIED_SCOPES)
    if denied:
        raise ValueError(f"scope(s) never available to devices: {', '.join(denied)}")
    unknown = sorted(set(raw) - set(MOBILE_SCOPES))
    if unknown:
        raise ValueError(f"unsupported device scope(s): {', '.join(unknown)}")
    if not raw:
        raise ValueError("at least one scope is required")
    return tuple(sorted(set(raw)))


def _ttl_days() -> int:
    import os

    raw = os.environ.get("MACHINA_DEVICE_TTL_DAYS")
    if raw is None:
        return DEVICE_TTL_DAYS
    try:
        return max(1, min(int(raw), 3650))
    except (TypeError, ValueError):
        return DEVICE_TTL_DAYS


def _row_optional(row: Any, name: str) -> Any:
    try:
        value = row[name]
    except Exception:
        return None
    return str(value) if value is not None else None


def _view(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "principal": str(row["principal"]),
        "label": str(row["label"] or ""),
        "scopes": list(row["scopes"] or []),
        "createdAt": row["created_at"].isoformat() if row["created_at"] else None,
        "lastUsedAt": row["last_used_at"].isoformat() if row["last_used_at"] else None,
        "revokedAt": row["revoked_at"].isoformat() if row["revoked_at"] else None,
        "expiresAt": row["expires_at"].isoformat() if row["expires_at"] else None,
        "ownerUserId": getattr(row, "get", lambda *_: None)("owner_user_id")
        if isinstance(row, dict)
        else _row_optional(row, "owner_user_id"),
    }


def _new_credential() -> tuple[str, str, str]:
    prefix = secrets.token_hex(8)
    token = f"{TOKEN_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"
    return token, prefix, _hash_token(token)


async def create_device(
    *,
    label: str = "",
    scopes: Any = None,
    principal: str | None = None,
    owner_user_id: str | uuid.UUID | None = None,
    team_id: str | uuid.UUID | None = None,
) -> tuple[dict[str, Any], str]:
    """Create a device row and return ``(public device view, one-time token)``."""
    if not db.connected:
        raise DeviceStoreUnavailable("database is not connected")
    normalized = normalize_scopes(scopes)
    device_id = uuid.uuid4()
    identity = (principal or f"device:{device_id}").strip()[:200]
    clean_label = (label or "").strip()[:120]
    owner_uuid = uuid.UUID(str(owner_user_id)) if owner_user_id else None
    team_uuid = uuid.UUID(str(team_id)) if team_id else None
    for _ in range(3):
        token, prefix, token_hash = _new_credential()
        try:
            row = await db.fetchrow(
                """INSERT INTO client_devices
                       (id, principal, token_hash, token_prefix, label, scopes, expires_at,
                        owner_user_id, team_id)
                   VALUES ($1, $2, $3, $4, $5, $6,
                           now() + make_interval(days => $7), $8, $9)
                   RETURNING id, principal, label, scopes, created_at,
                             last_used_at, revoked_at, expires_at, owner_user_id, team_id""",
                device_id,
                identity,
                token_hash,
                prefix,
                clean_label,
                list(normalized),
                _ttl_days(),
                owner_uuid,
                team_uuid,
            )
        except Exception as error:
            # token_prefix collision is astronomically unlikely; retry a few
            # times only for that unique violation, never for real outages.
            if "client_devices_token_prefix_key" in str(
                error
            ) or "idx_client_devices_prefix" in str(error):
                continue
            raise DeviceStoreUnavailable(
                f"device store write failed: {type(error).__name__}"
            ) from error
        if row is not None:
            return _view(row), token
    raise DeviceStoreUnavailable("could not allocate a unique device token prefix")


async def resolve_device_token(token: str) -> DeviceAuth:
    """Resolve a well-formed device token or raise ``DeviceTokenRejected``.

    Revoked, unknown, and hash-mismatched tokens are indistinguishable to the
    caller (401) so the endpoint never confirms whether a prefix exists.
    """
    match = _TOKEN_RE.fullmatch((token or "").strip())
    if match is None:
        raise DeviceTokenRejected("not a device token")
    prefix = match.group(1)
    if not db.connected:
        raise DeviceStoreUnavailable("database is not connected")
    try:
        row = await db.fetchrow(
            """SELECT id, principal, scopes, token_hash, revoked_at, expires_at,
                      owner_user_id, team_id
               FROM client_devices WHERE token_prefix = $1""",
            prefix,
        )
    except Exception as error:
        raise DeviceStoreUnavailable(f"device store read failed: {type(error).__name__}") from error
    if (
        row is None
        or row["revoked_at"] is not None
        or row["expires_at"] is None
        or row["expires_at"] <= _utcnow()
    ):
        raise DeviceTokenRejected("unknown or revoked device")
    if not hmac.compare_digest(str(row["token_hash"]), _hash_token(token)):
        raise DeviceTokenRejected("device token mismatch")
    scopes = frozenset(str(scope) for scope in (row["scopes"] or [])) & set(MOBILE_SCOPES)
    # Touch at most once a minute: authentication stays one indexed read on the
    # hot path while operators still see a useful "last used" value.
    try:
        await db.execute(
            """UPDATE client_devices SET last_used_at = now()
               WHERE id = $1
                 AND (last_used_at IS NULL OR last_used_at < now() - interval '60 seconds')""",
            row["id"],
        )
    except Exception as error:  # observability only; never reject a valid token
        logger.warning("device last-used update failed (%s)", type(error).__name__)
    return DeviceAuth(
        device_id=str(row["id"]),
        principal=str(row["principal"]),
        scopes=scopes,
        owner_user_id=str(row["owner_user_id"]) if row["owner_user_id"] else None,
        team_id=str(row["team_id"]) if row["team_id"] else None,
    )


async def list_devices(owner_user_id: str | uuid.UUID | None = None) -> list[dict[str, Any]]:
    if not db.connected:
        raise DeviceStoreUnavailable("database is not connected")
    try:
        if owner_user_id is not None:
            owner_uuid = uuid.UUID(str(owner_user_id))
            rows = await db.fetch(
                """SELECT id, principal, label, scopes, created_at, last_used_at,
                          revoked_at, expires_at, owner_user_id, team_id
                   FROM client_devices WHERE owner_user_id = $1
                   ORDER BY created_at DESC LIMIT 200""",
                owner_uuid,
            )
        else:
            rows = await db.fetch(
                """SELECT id, principal, label, scopes, created_at, last_used_at,
                          revoked_at, expires_at, owner_user_id, team_id
                   FROM client_devices
                   ORDER BY created_at DESC
                   LIMIT 200"""
            )
    except Exception as error:
        raise DeviceStoreUnavailable(f"device store read failed: {type(error).__name__}") from error
    return [_view(row) for row in rows]


async def get_device(device_id: str | uuid.UUID) -> dict[str, Any] | None:
    """Public view of one device for the authenticated device itself."""
    if not db.connected:
        return None
    try:
        identifier = device_id if isinstance(device_id, uuid.UUID) else uuid.UUID(str(device_id))
    except ValueError:
        return None
    try:
        row = await db.fetchrow(
            """SELECT id, principal, label, scopes, created_at, last_used_at,
                      revoked_at, expires_at
               FROM client_devices WHERE id = $1""",
            identifier,
        )
    except Exception as error:
        raise DeviceStoreUnavailable(f"device store read failed: {type(error).__name__}") from error
    return _view(row) if row is not None else None


async def device_active(device_id: str) -> bool:
    """Whether an open stream's device is still valid (fails closed)."""
    if not db.connected:
        return False
    try:
        identifier = uuid.UUID(str(device_id))
    except ValueError:
        return False
    try:
        return bool(
            await db.fetchval(
                "SELECT EXISTS (SELECT 1 FROM client_devices "
                "WHERE id = $1 AND revoked_at IS NULL "
                "AND expires_at IS NOT NULL AND expires_at > now())",
                identifier,
            )
        )
    except Exception as error:
        logger.warning("device liveness check failed (%s)", type(error).__name__)
        return False


async def revoke_device(
    device_id: str | uuid.UUID, *, owner_user_id: str | uuid.UUID | None = None
) -> bool:
    if not db.connected:
        raise DeviceStoreUnavailable("database is not connected")
    try:
        identifier = device_id if isinstance(device_id, uuid.UUID) else uuid.UUID(str(device_id))
    except ValueError:
        return False
    try:
        if owner_user_id is not None:
            result = await db.execute(
                """UPDATE client_devices SET revoked_at = now()
                   WHERE id = $1 AND revoked_at IS NULL AND owner_user_id = $2""",
                identifier,
                uuid.UUID(str(owner_user_id)),
            )
        else:
            result = await db.execute(
                """UPDATE client_devices SET revoked_at = now()
                   WHERE id = $1 AND revoked_at IS NULL""",
                identifier,
            )
    except Exception as error:
        raise DeviceStoreUnavailable(
            f"device store write failed: {type(error).__name__}"
        ) from error
    return bool(result and result.endswith("1"))
