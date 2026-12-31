"""Web Push notifications: scoped subscriptions, redacted payloads, dedupe.

Pure kernels (modeled in ``ControlPlane.lean``):

* subscription validation (HTTPS endpoint, bounded lengths, uncompressed
  P-256 key + auth secret shape);
* payload allowlisting/redaction (only ids/kind/status survive; message or
  transcript content is never accepted, and copy is derived from the kind);
* notification dedupe by ``(subscription, dedupe key)`` and expiry;
* delivery failure classification (404/410 delete subscription, 429/5xx bounded
  retry then disable, permanent 4xx disable) with cleanup.

Runtime: RFC 8291 ``aes128gcm`` payload encryption + RFC 8292 VAPID JWT
(ES256) built with ``cryptography`` and delivered over injectable HTTPS
transport (httpx by default).  VAPID keys come from ``MACHINA_VAPID_PUBLIC_KEY``,
``MACHINA_VAPID_PRIVATE_KEY`` and ``MACHINA_VAPID_SUBJECT``; when they are not
configured, sending fails closed and the API reports push as unconfigured —
payloads are never sent unencrypted.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import ssl
import struct
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from machina.core.config import config
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

PUSH_KINDS = (
    "approval_needed",
    "turn_completed",
    "turn_failed",
    "turn_interrupted",
    "trigger_pending",
    "test",
)
MAX_SUBSCRIPTIONS_PER_PRINCIPAL = 10
MAX_ENDPOINT_CHARS = 2048
MAX_P256DH_CHARS = 256
MAX_AUTH_CHARS = 128
NOTIFICATION_TTL_SECONDS = 24 * 3600
NOTIFICATION_EXPIRY_HOURS = 24
MAX_FAILURES = 5
MAX_ATTEMPTS = 3
SUBSCRIPTION_TTL_DAYS = 180
MAX_PAYLOAD_BYTES = 2048
VAPID_JWT_TTL_SECONDS = 12 * 3600
_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,96}$")
_STATUS_RE = re.compile(r"^[a-z_]{1,32}$")
_KIND_COPY = {
    "approval_needed": ("Approval needed", "Open Machina to review an action."),
    "turn_completed": ("Turn complete", "Open Machina to view the result."),
    "turn_failed": ("Turn stopped", "Open Machina for details."),
    "turn_interrupted": ("Turn interrupted", "Open Machina to review what happened."),
    "trigger_pending": ("Event needs approval", "Open Machina to approve or reject it."),
    "test": ("Test notification", "Push notifications are working."),
}
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")


class PushError(ValueError):
    """A push subscription/notification request was refused."""

    def __init__(self, message: str, *, http_status: int = 400, code: str = "push.error"):
        super().__init__(message)
        self.http_status = http_status
        self.code = code


class PushConfigError(PushError):
    """VAPID configuration is missing/invalid (fail closed)."""

    def __init__(self, message: str = "web push is not configured"):
        super().__init__(message, http_status=503, code="push.unconfigured")


class PushDeliveryError(RuntimeError):
    """A push service rejected one delivery with an HTTP status."""

    def __init__(self, status_code: int, message: str = ""):
        super().__init__(message or f"push service returned {status_code}")
        self.status_code = int(status_code)


# ─── Pure kernels (Lean-modeled) ────────────────────────────────────────────


def _b64url_decode(value: str) -> bytes:
    text = str(value or "").strip()
    if not text or not _BASE64URL_RE.fullmatch(text):
        raise ValueError("invalid base64url")
    padding = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def validate_endpoint(endpoint: str) -> tuple[bool, str]:
    """HTTPS-only, bounded push endpoint URL (no userinfo/control chars)."""
    text = str(endpoint or "").strip()
    if not text or len(text) > MAX_ENDPOINT_CHARS:
        return False, "endpoint must be 1-2048 characters"
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in text):
        return False, "endpoint contains control characters"
    try:
        parts = urlsplit(text)
    except ValueError:
        return False, "endpoint is not a valid URL"
    if parts.scheme != "https":
        return False, "endpoint must use https"
    if not parts.hostname:
        return False, "endpoint must include a host"
    if parts.username or parts.password:
        return False, "endpoint must not include credentials"
    if parts.fragment:
        return False, "endpoint must not include a fragment"
    try:
        parts.port
    except ValueError:
        return False, "endpoint has an invalid port"
    host = parts.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        return False, "endpoint must not target localhost"
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and (literal.is_multicast or not literal.is_global):
        return False, "endpoint must target a public address"
    return True, ""


def validate_subscription_input(endpoint: str, p256dh: str, auth: str) -> tuple[bool, str]:
    """Validate a browser PushSubscription JSON payload."""
    ok, reason = validate_endpoint(endpoint)
    if not ok:
        return False, reason
    key = str(p256dh or "").strip()
    secret = str(auth or "").strip()
    if not key or len(key) > MAX_P256DH_CHARS:
        return False, "p256dh key must be a bounded base64url string"
    if not secret or len(secret) > MAX_AUTH_CHARS:
        return False, "auth secret must be a bounded base64url string"
    try:
        key_bytes = _b64url_decode(key)
        secret_bytes = _b64url_decode(secret)
    except (ValueError, TypeError):
        return False, "subscription keys must be base64url"
    if len(key_bytes) != 65 or key_bytes[0] != 0x04:
        return False, "p256dh must be an uncompressed P-256 public key"
    if len(secret_bytes) < 16 or len(secret_bytes) > 64:
        return False, "auth secret must be 16-64 bytes"
    return True, ""


def notification_copy(kind: str) -> tuple[str, str]:
    """Static, non-sensitive title/body copy for a notification kind."""
    return _KIND_COPY.get(str(kind), _KIND_COPY["test"])


def redact_push_payload(payload: Any) -> dict[str, Any]:
    """Allowlist-only notification payload; free text/content never survives."""
    source = payload if isinstance(payload, dict) else {}
    kind = str(source.get("kind") or "test")
    if kind not in PUSH_KINDS:
        kind = "test"
    title, body = notification_copy(kind)
    safe: dict[str, Any] = {"kind": kind, "title": title, "body": body}
    for key in ("sessionId", "turnId", "approvalId", "eventType", "triggerId"):
        value = source.get(key)
        if isinstance(value, str) and _ID_RE.fullmatch(value.strip()):
            safe[key] = value.strip()
    status = source.get("status")
    if isinstance(status, str) and _STATUS_RE.fullmatch(status.strip()):
        safe["status"] = status.strip()
    tag_parts = [kind]
    for key in ("sessionId", "turnId", "approvalId"):
        if key in safe:
            tag_parts.append(safe[key])
    safe["tag"] = ":".join(tag_parts)[:120]
    return safe


def notification_dedupe_key(payload: dict[str, Any]) -> str:
    """Stable dedupe key derived from allowlisted payload identity fields."""
    safe = redact_push_payload(payload)
    parts = [
        str(safe.get("kind") or "test"),
        str(safe.get("sessionId") or ""),
        str(safe.get("turnId") or ""),
        str(safe.get("approvalId") or ""),
        str(safe.get("status") or ""),
    ]
    raw = "|".join(parts)
    if len(raw) <= 160:
        return raw
    return "h:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:48]


def notification_action(*, expired: bool, duplicate: bool, subscription_disabled: bool) -> str:
    """Decide what to do with a queued notification before delivery."""
    if duplicate:
        return "suppress_duplicate"
    if subscription_disabled:
        return "suppress_disabled"
    if expired:
        return "suppress_expired"
    return "deliver"


def failure_action(
    status_code: int | None,
    failure_count: int = 0,
    *,
    exception: bool = False,
    max_failures: int = MAX_FAILURES,
) -> str:
    """Classify one delivery result: ok/delete/disable/retry.

    ``status_code`` is None for a transport exception (retry with bounded
    failures). Permanent 4xx responses disable the subscription; 404/410 mean
    the subscription is gone and is deleted; 429/5xx retry until the failure
    threshold disables it.
    """
    if exception or status_code is None:
        return "disable" if failure_count + 1 >= max(1, int(max_failures)) else "retry"
    code = int(status_code)
    if 200 <= code < 300:
        return "ok"
    if code in (404, 410):
        return "delete"
    if code == 429 or 500 <= code < 600:
        return "disable" if failure_count + 1 >= max(1, int(max_failures)) else "retry"
    return "disable"


def notification_expired(expires_at: datetime | None, now: datetime | None = None) -> bool:
    if expires_at is None:
        return True
    current = now or datetime.now(UTC)
    try:
        target = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
    except AttributeError:
        return True
    return target <= current


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(str(endpoint or "").strip().encode("utf-8")).hexdigest()


# ─── RFC 8291 encryption + RFC 8292 VAPID ───────────────────────────────────


def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    output = b""
    block = b""
    counter = 1
    while len(output) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        output += block
        counter += 1
    return output[:length]


def encrypt_web_push(
    payload: bytes,
    p256dh: str,
    auth: str,
    *,
    ephemeral_private_key: Any | None = None,
    salt: bytes | None = None,
    record_size: int = 4096,
) -> bytes:
    """Encrypt one payload per RFC 8291 ``aes128gcm`` content coding."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    ua_public_bytes = _b64url_decode(p256dh)
    auth_secret = _b64url_decode(auth)
    if len(ua_public_bytes) != 65 or ua_public_bytes[0] != 0x04:
        raise PushError("invalid subscription public key", code="push.invalid_key")
    ua_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public_bytes)
    if ephemeral_private_key is None:
        ephemeral_private_key = ec.generate_private_key(ec.SECP256R1())
    as_public_bytes = ephemeral_private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    shared = ephemeral_private_key.exchange(ec.ECDH(), ua_public)
    prk_key = hmac.new(auth_secret, shared, hashlib.sha256).digest()
    key_info = b"WebPush: info\x00" + ua_public_bytes + as_public_bytes
    ikm = hmac.new(prk_key, key_info + b"\x01", hashlib.sha256).digest()
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    prk = _hkdf_extract(salt_bytes, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00\x01", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00\x01", 12)
    padded = bytes(payload) + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, padded, None)
    header = (
        salt_bytes + struct.pack("!I", max(18, int(record_size))) + bytes([len(as_public_bytes)])
    )
    return header + as_public_bytes + ciphertext


def decrypt_web_push(
    body: bytes,
    *,
    ua_private_key: Any,
    auth: str,
) -> bytes:
    """Inverse of :func:`encrypt_web_push` (used by tests and local fixtures)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(body) < 16 + 4 + 1 + 65 + 17:
        raise PushError("ciphertext too short", code="push.invalid_ciphertext")
    salt = body[:16]
    idlen = body[20]
    if idlen != 65:
        raise PushError("unsupported key id length", code="push.invalid_ciphertext")
    as_public_bytes = body[21 : 21 + idlen]
    ciphertext = body[21 + idlen :]
    as_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public_bytes)
    ua_public_bytes = ua_private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    auth_secret = _b64url_decode(auth)
    shared = ua_private_key.exchange(ec.ECDH(), as_public)
    prk_key = hmac.new(auth_secret, shared, hashlib.sha256).digest()
    key_info = b"WebPush: info\x00" + ua_public_bytes + as_public_bytes
    ikm = hmac.new(prk_key, key_info + b"\x01", hashlib.sha256).digest()
    prk = _hkdf_extract(salt, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00\x01", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00\x01", 12)
    padded = AESGCM(cek).decrypt(nonce, ciphertext, None)
    if not padded or padded[-1] != 0x02:
        raise PushError("invalid padding delimiter", code="push.invalid_ciphertext")
    return padded[:-1]


def load_vapid_config() -> dict[str, Any] | None:
    """Return VAPID config from the environment, or None when unconfigured."""
    public = (
        os.environ.get("MACHINA_VAPID_PUBLIC_KEY", "").strip()
        or os.environ.get("MACHINA_PUSH_VAPID_PUBLIC_KEY", "").strip()
    )
    private = os.environ.get("MACHINA_VAPID_PRIVATE_KEY", "").strip()
    subject = os.environ.get("MACHINA_VAPID_SUBJECT", "").strip()
    if not public and not private:
        return None
    if not public or not private:
        raise PushConfigError(
            "both MACHINA_VAPID_PUBLIC_KEY and MACHINA_VAPID_PRIVATE_KEY are required"
        )
    if not subject or not (subject.startswith("mailto:") or subject.startswith("https://")):
        raise PushConfigError("MACHINA_VAPID_SUBJECT must be a mailto: or https:// URL")
    try:
        public_bytes = _b64url_decode(public)
        private_bytes = _b64url_decode(private)
    except (ValueError, TypeError) as error:
        raise PushConfigError("VAPID keys must be base64url") from error
    if len(public_bytes) != 65 or public_bytes[0] != 0x04 or len(private_bytes) != 32:
        raise PushConfigError(
            "VAPID keys must be an uncompressed P-256 public key and 32-byte private key"
        )
    return {
        "public": public,
        "private": private,
        "subject": subject,
        "public_bytes": public_bytes,
        "private_bytes": private_bytes,
    }


def build_vapid_header(endpoint: str, vapid: dict[str, Any], *, now: int | None = None) -> str:
    """Build the ``Authorization: vapid t=..., k=...`` header value."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    parts = urlsplit(endpoint)
    audience = f"{parts.scheme}://{parts.netloc}"
    issued = int(now if now is not None else time.time())
    header = {"typ": "JWT", "alg": "ES256"}
    claims = {
        "aud": audience,
        "exp": issued + VAPID_JWT_TTL_SECONDS,
        "sub": str(vapid["subject"]),
    }
    signing_input = (
        _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    ).encode("ascii")
    private_key = ec.derive_private_key(
        int.from_bytes(vapid["private_bytes"], "big"), ec.SECP256R1()
    )
    der = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    token = signing_input.decode("ascii") + "." + _b64url_encode(raw)
    return f"vapid t={token}, k={vapid['public']}"


def _pinned_push_post(
    endpoint: str, body: bytes, headers: dict[str, str], timeout: float
) -> int:
    """POST to a push endpoint over a DNS-pinned, public-address-only socket.

    Push endpoints are user-supplied, so the server must not be steerable to
    loopback, private, link-local, or cloud-metadata addresses (SSRF). The
    hostname is resolved once, every address must be public, and the TCP
    connection opens to the validated IP while TLS verifies the original host.
    """
    from machina.security.fetch import FetchError, _bounded_resolve, _check_ip_public

    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        raise PushDeliveryError(0, "push endpoint must be an https URL")
    hostname = parsed.hostname.encode("idna").decode("ascii")
    if hostname.lower().rstrip(".") in {"localhost", "localhost.localdomain"}:
        raise PushDeliveryError(0, "push endpoint must not target localhost")
    try:
        port = parsed.port or 443
    except ValueError as error:
        raise PushDeliveryError(0, "push endpoint has an invalid port") from error
    try:
        ips = _bounded_resolve(hostname, timeout=min(5.0, max(0.1, timeout)))
        for ip in ips:
            _check_ip_public(ip)
    except FetchError as error:
        raise PushDeliveryError(0, f"push endpoint address rejected: {error}") from error
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    deadline = time.monotonic() + max(0.1, float(timeout))
    authority = hostname if port == 443 else f"{hostname}:{port}"
    payload = bytearray()
    for key, value in headers.items():
        if any(ch in value for ch in "\r\n"):
            raise PushDeliveryError(0, "push header contains a control character")
        payload.extend(f"{key}: {value}\r\n".encode("ascii"))
    payload.extend(f"Host: {authority}\r\nConnection: close\r\n".encode("ascii"))
    payload.extend(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii"))
    payload.extend(body)

    raw: socket.socket | None = None
    connect_error: OSError | None = None
    for target_ip in ips:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PushDeliveryError(0, "push delivery exceeded its deadline")
        candidate: socket.socket | None = None
        try:
            candidate = socket.socket(
                socket.AF_INET6 if ":" in target_ip else socket.AF_INET,
                socket.SOCK_STREAM,
            )
            candidate.settimeout(remaining)
            candidate.connect((target_ip, port))
        except OSError as error:
            connect_error = error
            if candidate is not None:
                with contextlib.suppress(OSError):
                    candidate.close()
            continue
        raw = candidate
        break
    if raw is None:
        raise PushDeliveryError(0, f"push connection failed: {connect_error}")
    sock: socket.socket = raw
    try:
        ctx = ssl.create_default_context()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PushDeliveryError(0, "push delivery exceeded its deadline")
        raw.settimeout(remaining)
        sock = ctx.wrap_socket(raw, server_hostname=hostname)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PushDeliveryError(0, "push delivery exceeded its deadline")
        sock.settimeout(remaining)
        request = f"POST {path} HTTP/1.1\r\n".encode("ascii") + bytes(payload)
        sock.sendall(request)
        pending = b""
        while b"\n" not in pending and len(pending) < 4096:
            chunk = sock.recv(1024)
            if not chunk:
                break
            pending += chunk
        line = pending.split(b"\n", 1)[0].strip()
        parts = line.split(b" ")
        if len(parts) < 2 or not parts[1].isdigit():
            raise PushDeliveryError(0, "push service returned an invalid response")
        return int(parts[1])
    except PushDeliveryError:
        raise
    except (OSError, ssl.SSLError) as error:
        raise PushDeliveryError(0, f"push transport failed: {type(error).__name__}") from error
    finally:
        with contextlib.suppress(OSError):
            sock.close()
        if sock is not raw:
            with contextlib.suppress(OSError):
                raw.close()


async def _default_transport(
    endpoint: str, body: bytes, headers: dict[str, str], timeout: float
) -> int:
    return await asyncio.to_thread(_pinned_push_post, endpoint, body, headers, timeout)


async def send_web_push(
    subscription: dict[str, Any],
    payload: Any,
    *,
    vapid: dict[str, Any] | None = None,
    transport: Any | None = None,
    timeout: float = 10.0,
    now: int | None = None,
) -> dict[str, Any]:
    """Encrypt and deliver one notification; raises ``PushDeliveryError``."""
    safe = redact_push_payload(payload)
    encoded = json.dumps(safe, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise PushError("notification payload is too large", code="push.payload_too_large")
    config_vapid = vapid if vapid is not None else load_vapid_config()
    if config_vapid is None:
        raise PushConfigError("web push is not configured")
    endpoint = str(subscription.get("endpoint") or "")
    ok, reason = validate_endpoint(endpoint)
    if not ok:
        raise PushError(reason, code="push.invalid_endpoint")
    body = encrypt_web_push(
        encoded, str(subscription.get("p256dh") or ""), str(subscription.get("auth") or "")
    )
    headers = {
        "Authorization": build_vapid_header(endpoint, config_vapid, now=now),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(NOTIFICATION_TTL_SECONDS),
        "Urgency": "normal",
    }
    sender = transport or _default_transport
    try:
        status = await sender(endpoint, body, headers, timeout)
    except PushDeliveryError:
        raise
    except Exception as error:
        raise PushDeliveryError(0, f"push transport failed: {type(error).__name__}") from error
    code = int(status)
    if not (200 <= code < 300):
        raise PushDeliveryError(code, f"push service returned {code}")
    return {"statusCode": code, "payload": safe, "bytes": len(body)}


# ─── Durable subscription + notification service ────────────────────────────


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def subscription_public(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "endpointHash": str(row["endpoint_hash"]),
        # Compatibility alias used by earlier clients/tests; still a one-way
        # digest and never the endpoint itself.
        "endpointDigest": str(row["endpoint_hash"]),
        "active": bool(row["disabled_at"] is None),
        "deviceId": str(row["device_id"]) if row["device_id"] else None,
        "userAgent": str(row["user_agent"] or ""),
        "createdAt": _iso(row["created_at"]),
        "updatedAt": _iso(row["updated_at"]),
        "lastSuccessAt": _iso(row["last_success_at"]),
        "lastFailureAt": _iso(row["last_failure_at"]),
        "failureCount": int(row["failure_count"] or 0),
        "disabledAt": _iso(row["disabled_at"]),
        "expiresAt": _iso(row["expires_at"]),
    }


def _require_db() -> None:
    if not db.connected:
        raise PushError("database is not connected", http_status=503, code="push.db")


class PushService:
    """Scoped subscription management and bounded, deduped notification delivery."""

    async def vapid_public_key(self) -> dict[str, Any]:
        try:
            vapid = load_vapid_config()
        except PushConfigError:
            return {"configured": False, "publicKey": None}
        if vapid is None:
            return {"configured": False, "publicKey": None}
        return {"configured": True, "publicKey": vapid["public"]}

    async def subscribe(
        self,
        *,
        principal: str,
        device_id: str | None,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str = "",
    ) -> dict[str, Any]:
        _require_db()
        ok, reason = validate_subscription_input(endpoint, p256dh, auth)
        if not ok:
            raise PushError(reason, code="push.invalid_subscription", http_status=400)
        digest = endpoint_hash(endpoint)
        device_uuid: uuid.UUID | None = None
        if device_id:
            with contextlib.suppress(ValueError):
                device_uuid = uuid.UUID(str(device_id))
        expires_at = datetime.now(UTC) + timedelta(days=SUBSCRIPTION_TTL_DAYS)
        async with db.acquire() as conn, conn.transaction():
            existing = await conn.fetchrow(
                "SELECT * FROM push_subscriptions WHERE endpoint_hash = $1 FOR UPDATE", digest
            )
            if existing is not None:
                # Endpoint ownership cannot be hijacked across principals/devices.
                if str(existing["principal"]) != str(principal):
                    raise PushError(
                        "subscription belongs to another principal",
                        code="push.subscription_conflict",
                        http_status=409,
                    )
                if device_uuid is not None and existing["device_id"] not in (None, device_uuid):
                    raise PushError(
                        "subscription belongs to another device",
                        code="push.subscription_conflict",
                        http_status=409,
                    )
                row = await conn.fetchrow(
                    """UPDATE push_subscriptions
                       SET p256dh = $2, auth = $3, user_agent = $4, device_id = COALESCE($5, device_id),
                           failure_count = 0, disabled_at = NULL, last_failure_at = NULL,
                           expires_at = $6, updated_at = now()
                       WHERE id = $1 RETURNING *""",
                    existing["id"],
                    p256dh,
                    auth,
                    str(user_agent or "")[:200],
                    device_uuid,
                    expires_at,
                )
                return subscription_public(row)
            active = int(
                await conn.fetchval(
                    """SELECT count(*) FROM push_subscriptions
                       WHERE principal = $1 AND disabled_at IS NULL AND expires_at > now()""",
                    str(principal),
                )
                or 0
            )
            if active >= MAX_SUBSCRIPTIONS_PER_PRINCIPAL:
                raise PushError(
                    "too many active push subscriptions",
                    code="push.too_many_subscriptions",
                    http_status=429,
                )
            row = await conn.fetchrow(
                """INSERT INTO push_subscriptions
                       (principal, device_id, endpoint, endpoint_hash, p256dh, auth,
                        user_agent, expires_at)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                   RETURNING *""",
                str(principal)[:200],
                device_uuid,
                endpoint,
                digest,
                p256dh,
                auth,
                str(user_agent or "")[:200],
                expires_at,
            )
        return subscription_public(row)

    async def list_subscriptions(
        self, *, principal: str, device_id: str | None = None, include_disabled: bool = False
    ) -> list[dict[str, Any]]:
        _require_db()
        clauses = ["principal = $1"]
        params: list[Any] = [str(principal)]
        if device_id is not None:
            try:
                params.append(uuid.UUID(str(device_id)))
            except ValueError:
                return []
            clauses.append(f"device_id = ${len(params)}")
        if not include_disabled:
            clauses.append("disabled_at IS NULL AND expires_at > now()")
        rows = await db.fetch(
            f"SELECT * FROM push_subscriptions WHERE {' AND '.join(clauses)} "  # nosec B608
            "ORDER BY created_at DESC LIMIT 100",
            *params,
        )
        return [subscription_public(row) for row in rows]

    async def delete_subscription(
        self, subscription_id: str, *, principal: str, device_id: str | None = None
    ) -> bool:
        _require_db()
        try:
            uid = uuid.UUID(str(subscription_id))
        except ValueError:
            return False
        clauses = ["id = $1", "principal = $2"]
        params: list[Any] = [uid, str(principal)]
        if device_id is not None:
            params.append(uuid.UUID(str(device_id)))
            clauses.append(f"device_id = ${len(params)}")
        result = await db.execute(
            f"DELETE FROM push_subscriptions WHERE {' AND '.join(clauses)}",  # nosec B608
            *params,
        )
        return result.endswith("1") if isinstance(result, str) else bool(result)

    async def enqueue(
        self,
        kind: str,
        *,
        principal: str | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        approval_id: str | None = None,
        status: str | None = None,
        event_type: str | None = None,
        trigger_id: str | None = None,
        device_id: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """Queue one deduped notification per active subscription; returns count."""
        try:
            enabled = bool(config.get("push_notifications_enabled"))
        except Exception:
            enabled = True
        if not enabled:
            return 0
        if not db.connected or kind not in PUSH_KINDS:
            return 0
        safe = redact_push_payload(
            {
                "kind": kind,
                "sessionId": session_id,
                "turnId": turn_id,
                "approvalId": approval_id,
                "status": status,
                "eventType": event_type,
                "triggerId": trigger_id,
                # Any free-text fields are deliberately not forwarded.
                "content": None,
                "text": None,
            }
        )
        dedupe = notification_dedupe_key(safe)
        current = now or datetime.now(UTC)
        expires_at = current + timedelta(hours=NOTIFICATION_EXPIRY_HOURS)
        try:
            clauses = ["disabled_at IS NULL", "expires_at > now()"]
            params: list[Any] = []
            if principal:
                params.append(str(principal))
                clauses.append(f"principal = ${len(params)}")
            if device_id:
                params.append(uuid.UUID(str(device_id)))
                clauses.append(f"device_id = ${len(params)}")
            params.append(dedupe)
            dedupe_idx = len(params)
            params.append(kind)
            kind_idx = len(params)
            params.append(json.dumps(safe))
            payload_idx = len(params)
            params.append(expires_at)
            exp_idx = len(params)
            sql = f"""
                INSERT INTO push_notifications
                    (subscription_id, dedupe_key, kind, payload, status, expires_at)
                SELECT id, ${dedupe_idx}, ${kind_idx}, ${payload_idx}::jsonb, 'pending', ${exp_idx}
                FROM push_subscriptions WHERE {" AND ".join(clauses)}
                ON CONFLICT (subscription_id, dedupe_key) DO NOTHING
                RETURNING id
            """  # nosec B608 - fixed fragments, bound params
            rows = await db.fetch(sql, *params)
            return len(rows)
        except Exception as error:
            record_failure("push.enqueue", error)
            return 0

    async def send_pending(
        self,
        *,
        limit: int = 50,
        sender: Any | None = None,
        now: datetime | None = None,
        timeout: float = 10.0,
    ) -> dict[str, int]:
        """Attempt pending deliveries once with failure classification/cleanup."""
        _require_db()
        counts = {"sent": 0, "retry": 0, "failed": 0, "deleted": 0, "disabled": 0, "expired": 0}
        try:
            vapid = load_vapid_config()
        except PushConfigError:
            vapid = None
        rows = await db.fetch(
            """SELECT n.id, n.dedupe_key, n.payload, n.attempts, n.expires_at,
                      s.id AS subscription_id, s.endpoint, s.p256dh, s.auth,
                      s.failure_count, s.disabled_at
               FROM push_notifications n
               JOIN push_subscriptions s ON s.id = n.subscription_id
               WHERE n.status = 'pending'
               ORDER BY n.created_at ASC LIMIT $1""",
            max(1, min(int(limit), 200)),
        )
        current = now or datetime.now(UTC)
        for row in rows:
            notif_id = row["id"]
            sub_id = row["subscription_id"]
            expired = notification_expired(row["expires_at"], current)
            disabled = row["disabled_at"] is not None
            action = notification_action(
                expired=expired, duplicate=False, subscription_disabled=disabled
            )
            if action == "suppress_expired":
                await db.execute(
                    "UPDATE push_notifications SET status = 'expired' WHERE id = $1", notif_id
                )
                counts["expired"] += 1
                continue
            if action == "suppress_disabled":
                await db.execute(
                    "UPDATE push_notifications SET status = 'suppressed' WHERE id = $1", notif_id
                )
                counts["failed"] += 1
                continue
            if vapid is None:
                # Fail closed: unconfigured VAPID never sends; leave pending
                # until expiry so configuring keys later can deliver.
                break
            payload = row["payload"]
            if isinstance(payload, str):
                with contextlib.suppress(ValueError):
                    payload = json.loads(payload)
            try:
                await send_web_push(
                    {
                        "endpoint": row["endpoint"],
                        "p256dh": row["p256dh"],
                        "auth": row["auth"],
                    },
                    payload,
                    vapid=vapid,
                    transport=sender,
                    timeout=timeout,
                )
            except PushDeliveryError as error:
                status_code = error.status_code or None
                outcome = failure_action(
                    status_code,
                    int(row["failure_count"] or 0),
                    exception=status_code is None,
                )
                if outcome == "delete":
                    await db.execute("DELETE FROM push_subscriptions WHERE id = $1", sub_id)
                    counts["deleted"] += 1
                elif outcome == "disable":
                    await db.execute(
                        """UPDATE push_subscriptions
                           SET disabled_at = now(), failure_count = failure_count + 1,
                               last_failure_at = now(), updated_at = now()
                           WHERE id = $1""",
                        sub_id,
                    )
                    await db.execute(
                        """UPDATE push_notifications
                           SET status = 'failed', attempts = attempts + 1, last_error = $2
                           WHERE id = $1""",
                        notif_id,
                        f"delivery failed ({status_code or 'transport'})"[:200],
                    )
                    counts["disabled"] += 1
                else:
                    attempts = int(row["attempts"] or 0) + 1
                    await db.execute(
                        """UPDATE push_subscriptions
                           SET failure_count = failure_count + 1, last_failure_at = now(),
                               updated_at = now()
                           WHERE id = $1""",
                        sub_id,
                    )
                    if attempts >= MAX_ATTEMPTS:
                        await db.execute(
                            """UPDATE push_notifications
                               SET status = 'failed', attempts = $2, last_error = $3
                               WHERE id = $1""",
                            notif_id,
                            attempts,
                            f"retry attempts exhausted ({status_code or 'transport'})"[:200],
                        )
                        counts["failed"] += 1
                    else:
                        await db.execute(
                            """UPDATE push_notifications
                               SET attempts = $2, last_error = $3
                               WHERE id = $1""",
                            notif_id,
                            attempts,
                            f"retryable failure ({status_code or 'transport'})"[:200],
                        )
                        counts["retry"] += 1
                continue
            except PushConfigError:
                break
            except Exception as error:
                record_failure("push.send_unexpected", error)
                await db.execute(
                    """UPDATE push_notifications
                       SET status = 'failed', attempts = attempts + 1, last_error = $2
                       WHERE id = $1""",
                    notif_id,
                    f"unexpected failure: {type(error).__name__}"[:200],
                )
                counts["failed"] += 1
                continue
            await db.execute(
                """UPDATE push_notifications
                   SET status = 'sent', attempts = attempts + 1, sent_at = now(), last_error = ''
                   WHERE id = $1""",
                notif_id,
            )
            await db.execute(
                """UPDATE push_subscriptions
                   SET last_success_at = now(), failure_count = 0, updated_at = now()
                   WHERE id = $1""",
                sub_id,
            )
            counts["sent"] += 1
        return counts

    async def purge_expired(self) -> dict[str, int]:
        """Expire stale notifications and delete expired subscriptions."""
        if not db.connected:
            return {"notifications": 0, "subscriptions": 0}
        async with db.acquire() as conn, conn.transaction():
            notif = await conn.execute(
                """UPDATE push_notifications SET status = 'expired'
                   WHERE status = 'pending' AND expires_at <= now()"""
            )
            subs = await conn.execute(
                """DELETE FROM push_subscriptions
                   WHERE expires_at IS NOT NULL AND expires_at <= now()"""
            )
            await conn.execute(
                """DELETE FROM push_notifications
                   WHERE created_at < now() - interval '7 days'
                     AND status IN ('sent', 'failed', 'expired', 'suppressed')"""
            )
        return {
            "notifications": int(str(notif).split()[-1]) if notif else 0,
            "subscriptions": int(str(subs).split()[-1]) if subs else 0,
        }


push_service = PushService()


async def notify_turn_terminal(turn_id: str, session_id: str, status: str, reason: str = "") -> int:
    """Fan out a terminal (or approval-pause) notification for a detached turn."""
    try:
        if not db.connected:
            return 0
        principal = ""
        with contextlib.suppress(Exception):
            principal = (
                await db.fetchval(
                    "SELECT principal FROM detached_turns WHERE id = $1", str(turn_id)
                )
                or ""
            )
        # Triggers/automation turns target the operator's subscriptions.
        target_principal = None if not principal or principal.startswith("trigger:") else principal
        approvals = 0
        with contextlib.suppress(Exception):
            approvals = int(
                await db.fetchval(
                    """SELECT count(*) FROM permission_approvals
                       WHERE turn_id = $1 AND status = 'pending'""",
                    str(turn_id),
                )
                or 0
            )
        if approvals:
            return await push_service.enqueue(
                "approval_needed",
                principal=target_principal,
                session_id=str(session_id),
                turn_id=str(turn_id),
                status=status,
            )
        kind = {
            "completed": "turn_completed",
            "failed": "turn_failed",
            "interrupted": "turn_interrupted",
            "cancelled": "turn_completed",
        }.get(status)
        if kind is None:
            return 0
        return await push_service.enqueue(
            kind,
            principal=target_principal,
            session_id=str(session_id),
            turn_id=str(turn_id),
            status=status,
        )
    except Exception as error:
        record_failure("push.turn_terminal", error)
        return 0
