"""Web Push subscription validation and VAPID configuration for the mobile facade.

This module stores subscriptions and validates payloads only. It never opens
network connections and never sends notifications; a parent push worker can
consume stored subscriptions later. VAPID private keys are never read here.
"""

from __future__ import annotations

import base64
import os
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

VAPID_PUBLIC_KEY_ENV = "MACHINA_PUSH_VAPID_PUBLIC_KEY"
MAX_SUBSCRIPTIONS_PER_DEVICE = 10
_B64URL_RE = re.compile(r"^[A-Za-z0-9_\-]+={0,2}$")


def push_endpoint_ok(endpoint: Any) -> bool:
    """Only https endpoints with a real host and no credentials/controls."""
    if not isinstance(endpoint, str) or not 1 <= len(endpoint) <= 2048:
        return False
    if any(ord(ch) <= 32 or ord(ch) == 127 for ch in endpoint):
        return False
    if not endpoint.startswith("https://"):
        return False
    try:
        parsed = urlsplit(endpoint)
    except ValueError:
        return False
    return bool(
        parsed.scheme == "https"
        and parsed.hostname
        and parsed.username is None
        and parsed.password is None
        and parsed.port != 0
    )


def _subscription_key_ok(value: Any, *, minimum: int, maximum: int) -> bool:
    return (
        isinstance(value, str)
        and minimum <= len(value) <= maximum
        and bool(_B64URL_RE.fullmatch(value))
    )


def validate_subscription(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("subscription must be an object")
    allowed = {"endpoint", "keys", "expirationTime"}
    unknown = set(payload) - allowed
    if unknown:
        raise ValueError("unexpected subscription field(s): " + ", ".join(sorted(unknown)))
    endpoint = payload.get("endpoint")
    if not push_endpoint_ok(endpoint):
        raise ValueError("endpoint must be an https URL with a host and no credentials")
    keys = payload.get("keys")
    if not isinstance(keys, dict) or set(keys) - {"p256dh", "auth"}:
        raise ValueError("subscription keys must contain p256dh and auth")
    p256dh = keys.get("p256dh")
    auth = keys.get("auth")
    if not _subscription_key_ok(p256dh, minimum=16, maximum=256):
        raise ValueError("p256dh is not a valid base64url key")
    if not _subscription_key_ok(auth, minimum=8, maximum=128):
        raise ValueError("auth is not a valid base64url secret")
    expires_at = None
    raw_expiry = payload.get("expirationTime")
    if raw_expiry is not None:
        if type(raw_expiry) not in (int, float) or raw_expiry <= 0:
            raise ValueError("expirationTime must be a positive epoch timestamp")
        try:
            expires_at = datetime.fromtimestamp(float(raw_expiry) / 1000.0, UTC)
        except (OverflowError, OSError, ValueError):
            raise ValueError("expirationTime is out of range") from None
    return {
        "endpoint": endpoint,
        "p256dh": p256dh,
        "auth": auth,
        "expires_at": expires_at,
    }


def vapid_public_key() -> str | None:
    """Return the configured public VAPID key, or None when push signing is off."""
    raw = os.environ.get(VAPID_PUBLIC_KEY_ENV, "").strip()
    if not raw or len(raw) > 256 or not _B64URL_RE.fullmatch(raw):
        return None
    try:
        decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except Exception:
        return None
    return raw if len(decoded) == 65 and decoded[0] == 4 else None
