"""Paired-device input and credential lifetime are fail-closed."""

from __future__ import annotations

import uuid

import pytest

from machina.api.device_tokens import DeviceTokenRejected
from machina.api.routes.devices import PairingRegistry


@pytest.mark.asyncio
async def test_pairing_code_rejects_non_ascii_without_crashing():
    registry = PairingRegistry()
    code, _record = await registry.issue(label="phone", scopes=("chat",), operator="http")

    assert await registry.consume("éééé") is None
    assert await registry.consume("２３４５") is None
    assert await registry.consume(code) is not None
    # Single use.
    assert await registry.consume(code) is None


@pytest.mark.asyncio
async def test_device_token_has_an_expiry_and_is_rejected_after_it(
    disposable_postgres, monkeypatch
):
    from machina.api import device_tokens

    monkeypatch.setattr(device_tokens, "db", disposable_postgres)
    device, token = await device_tokens.create_device(label="phone", principal="http")

    assert device["expiresAt"] is not None
    resolved = await device_tokens.resolve_device_token(token)
    assert resolved.principal == "http"

    await disposable_postgres.execute(
        "UPDATE client_devices SET expires_at = now() - interval '1 second' WHERE id = $1",
        uuid.UUID(device["id"]),
    )
    with pytest.raises(DeviceTokenRejected):
        await device_tokens.resolve_device_token(token)
    assert await device_tokens.device_active(device["id"]) is False


@pytest.mark.asyncio
async def test_legacy_device_without_expiry_fails_closed(disposable_postgres, monkeypatch):
    from machina.api import device_tokens

    monkeypatch.setattr(device_tokens, "db", disposable_postgres)
    device, token = await device_tokens.create_device(label="legacy", principal="http")
    await disposable_postgres.execute(
        "UPDATE client_devices SET expires_at = NULL WHERE id = $1",
        uuid.UUID(device["id"]),
    )

    with pytest.raises(DeviceTokenRejected):
        await device_tokens.resolve_device_token(token)
    assert await device_tokens.device_active(device["id"]) is False
