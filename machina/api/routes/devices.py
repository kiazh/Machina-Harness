"""Paired-device lifecycle: one-time pairing codes, list, revoke.

Pairing codes are short-lived, single-use secrets minted by an authenticated
operator (API key/OIDC) or a local operator action. The exchange endpoint is
public by necessity — the device has no credential yet — but it only accepts
an unexpired, unused code and can never widen the scopes the operator chose.

The code registry is process-local (the Machina API runs one embedded
gateway). A multi-process deployment would need a shared table; that is
documented in ``docs/REMOTE_MOBILE.md`` rather than implied to work.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from machina.api.auth import AuthContext, require_operator
from machina.api.device_tokens import (
    DEFAULT_SCOPES,
    DeviceStoreUnavailable,
    create_device,
    list_devices,
    normalize_scopes,
    revoke_device,
)
from machina.observability.instrumentation import log_event

router = APIRouter()

PAIRING_TTL_SECONDS = 300
MAX_ACTIVE_CODES = 16
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class PairingCodeRequest(BaseModel):
    label: str = Field(default="", max_length=120)
    scopes: list[str] | None = Field(default=None, max_length=16)


class PairRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=64)
    label: str | None = Field(default=None, max_length=120)


@dataclass
class _PairingCode:
    label: str
    scopes: tuple[str, ...]
    expires_at: float
    operator: str


class PairingRegistry:
    """Single-use pairing codes bound to the operator who minted them."""

    def __init__(self) -> None:
        self._codes: dict[str, _PairingCode] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _display(raw: str) -> str:
        return "-".join(raw[index : index + 4] for index in range(0, len(raw), 4))

    @staticmethod
    def _normalize(code: str) -> str:
        # Only the fixed ASCII alphabet can be a valid code. ``str.isalnum``
        # alone accepts non-ASCII, and ``secrets.compare_digest`` raises
        # TypeError on non-ASCII input — an unauthenticated 500.
        return "".join(
            character for character in code.upper() if character.isascii() and character.isalnum()
        )

    async def issue(
        self, *, label: str, scopes: tuple[str, ...], operator: str
    ) -> tuple[str, _PairingCode]:
        async with self._lock:
            now = time.monotonic()
            for key in [key for key, value in self._codes.items() if value.expires_at <= now]:
                self._codes.pop(key, None)
            if len(self._codes) >= MAX_ACTIVE_CODES:
                raise HTTPException(429, "too many active pairing codes; wait for one to expire")
            raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(12))
            record = _PairingCode(
                label=label.strip()[:120],
                scopes=scopes,
                expires_at=now + PAIRING_TTL_SECONDS,
                operator=operator,
            )
            self._codes[raw] = record
            return self._display(raw), record

    async def consume(self, code: str) -> _PairingCode | None:
        normalized = self._normalize(code or "")
        if not normalized:
            return None
        async with self._lock:
            now = time.monotonic()
            # Constant-time scan: do not reveal whether a near-miss prefix
            # exists through early return timing.
            match_key = None
            for key, record in self._codes.items():
                if record.expires_at <= now:
                    continue
                try:
                    matched = secrets.compare_digest(key, normalized)
                except TypeError:
                    # Defense in depth: malformed input can never crash the
                    # public pairing endpoint.
                    return None
                if matched:
                    match_key = key
            if match_key is None:
                return None
            record = self._codes.pop(match_key)
            return record if record.expires_at > now else None

    async def clear(self) -> None:
        async with self._lock:
            self._codes.clear()


pairing_registry = PairingRegistry()


def _unavailable(error: Exception) -> HTTPException:
    return HTTPException(503, f"device store unavailable: {type(error).__name__}")


async def _device_owner_filter(auth: AuthContext) -> str | None:
    """Return the OIDC user id for team-mode device isolation, else None."""
    from machina.control_plane.team_store import team_mode_enabled, team_store

    if not team_mode_enabled() or auth.method != "oidc":
        return None
    user = await team_store.find_user(auth.principal)
    if user is None:
        return "00000000-0000-0000-0000-000000000000"
    return str(user["id"])


@router.post("/api/v1/devices/pairing-codes")
async def create_pairing_code(
    req: PairingCodeRequest,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    """Mint a short-lived one-time code for a phone/browser to exchange."""
    try:
        scopes = normalize_scopes(req.scopes if req.scopes is not None else DEFAULT_SCOPES)
    except ValueError as error:
        raise HTTPException(400, str(error)) from None
    code, record = await pairing_registry.issue(
        label=req.label, scopes=scopes, operator=auth.principal
    )
    return {
        "code": code,
        "label": record.label,
        "scopes": list(record.scopes),
        "expiresIn": PAIRING_TTL_SECONDS,
        "expiresAt": time.time() + PAIRING_TTL_SECONDS,
    }


@router.post("/api/v1/devices/pair")
async def pair_device(req: PairRequest) -> dict[str, Any]:
    """Exchange a one-use pairing code for a device token (shown once)."""
    record = await pairing_registry.consume(req.code)
    if record is None:
        raise HTTPException(404, "pairing code is invalid, used, or expired")
    owner_user_id = None
    try:
        from machina.control_plane.team_store import team_mode_enabled, team_store
    except ImportError:
        raise HTTPException(503, "team store unavailable") from None
    if team_mode_enabled():
        try:
            owner = await team_store.ensure_user(record.operator)
            owner_user_id = owner["id"]
        except Exception as error:
            # In team mode an orphaned device token would bypass per-user
            # ownership, so an owner lookup failure refuses pairing.
            log_event("mobile.device.pair_owner_failed", error=type(error).__name__)
            raise HTTPException(503, f"team owner unavailable: {type(error).__name__}") from None
    try:
        device, token = await create_device(
            label=req.label if req.label is not None else record.label,
            scopes=record.scopes,
            principal=record.operator,
            owner_user_id=owner_user_id,
        )
    except DeviceStoreUnavailable as error:
        raise _unavailable(error) from None
    log_event(
        "mobile.device.paired",
        device_id=device["id"],
        scopes=device["scopes"],
    )
    return {"device": device, "token": token}


@router.get("/api/v1/devices")
async def get_devices(auth: AuthContext = Depends(require_operator)) -> dict[str, Any]:
    """List paired devices (never token hashes or bearer values)."""
    owner = await _device_owner_filter(auth)
    try:
        return {"devices": await list_devices(owner_user_id=owner)}
    except DeviceStoreUnavailable as error:
        raise _unavailable(error) from None


@router.delete("/api/v1/devices/{device_id}")
async def delete_device(
    device_id: str,
    auth: AuthContext = Depends(require_operator),
) -> dict[str, Any]:
    """Revoke a device immediately; subsequent requests receive 401."""
    owner = await _device_owner_filter(auth)
    try:
        revoked = await revoke_device(device_id, owner_user_id=owner)
    except DeviceStoreUnavailable as error:
        raise _unavailable(error) from None
    if not revoked:
        raise HTTPException(404, "device not found or already revoked")
    log_event("mobile.device.revoked", device_id=device_id)
    return {"revoked": True, "id": device_id}
