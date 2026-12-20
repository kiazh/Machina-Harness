"""Resident channel service: pairing, scoped inbound actions, approved outbox.

Flow guarantees:
- Channel shared secrets live only in the encrypted vault; DB rows hold an
  opaque ``secretRef`` and the config validator rejects secret-looking keys.
- Inbound requests are authenticated by HMAC-SHA256 over the exact raw body.
- Pairing codes are one-use, channel-bound, sender-bound, expiring, revocable,
  stored only as SHA-256 hashes.
- Every authenticated inbound message is idempotent by ``(channel, external_id)``;
  duplicates return the stored outcome without re-executing or emitting again.
- Sender scopes separate read / prompt / approve; operator-only actions are
  always denied from channels, even with every channel scope.
- Inbound actions and outbound sends pass the same durable budget envelope,
  cooldown, pause and vault gates as the rest of Maki, and emit receipts.
- Outbound sends require an explicit human approval bound to the exact digest
  and recorded on the outbox (``approved_by``); a claimed send that crashes or
  whose transport outcome is uncertain becomes ``unknown`` and is never retried.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import secrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from machina.resident import budgets, receipts, vault
from machina.resident.channels import adapters, policy, store
from machina.resident.channels.adapters import (
    ChannelDenied,
    ChannelUnavailable,
    InboundMessage,
    OutboundMessage,
)

PROFILE_KEY = "default"
CHANNEL_PROMPT_TOKEN_ALLOWANCE = 2_000
MAX_SUBJECT_CHARS = 200
MAX_PAIRING_LABEL_CHARS = 80
DEFAULT_OUTBOX_STALE_SECONDS = 120

PromptDispatcher = Callable[..., Awaitable[dict[str, Any] | None]]

#: Optional process-wide prompt hook registered by the running Gateway / API.
_DEFAULT_DISPATCHER: PromptDispatcher | None = None


def set_default_dispatcher(dispatcher: PromptDispatcher | None) -> None:
    global _DEFAULT_DISPATCHER
    _DEFAULT_DISPATCHER = dispatcher


def default_dispatcher() -> PromptDispatcher | None:
    return _DEFAULT_DISPATCHER


# ─── Small helpers ──────────────────────────────────────────────────────────


def _json_load(value: Any, fallback: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _row_channel(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["config"] = _json_load(item.get("config"), {})
    return item


def _sender_digest(sender: str) -> str:
    return hashlib.sha256(str(sender).encode("utf-8")).hexdigest()[:16]


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _new_vault() -> vault.Vault:
    return vault.Vault()


def _channel_vault_ready() -> bool:
    try:
        return _new_vault().available()
    except Exception:
        return False


def _ready_channel_vault() -> vault.Vault:
    """Open or initialize the vault; raise ChannelUnavailable fail-closed."""
    handle = _new_vault()
    try:
        state = handle.state()
        if state == "uninitialized":
            handle.init()
            state = handle.state()
        if state != "ready":
            handle.require_ready()
            raise vault.VaultUnavailable("vault is not ready")
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault.vault_failure(error)}", status_code=503
        ) from error
    return handle


def _seal_transport_credentials(
    handle: vault.Vault,
    *,
    kind: str,
    name: str,
    transport: str,
    credentials: dict[str, str],
    channel_id: str | None = None,
) -> str:
    """Store validated transport credentials as AES-256-GCM ciphertext in the vault."""
    try:
        stored = handle.put(
            "token",
            f"channel-transport:{kind}:{name}",
            {"credentials": credentials, "transport": transport, "kind": kind},
            provenance={
                "source": "operator",
                "channelKind": kind,
                "channelName": name,
                "channelId": str(channel_id or ""),
                "transport": transport,
            },
            redaction={"mode": "encrypted"},
            tags=["channel", "transport", kind, transport],
        )
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault.vault_failure(error)}", status_code=503
        ) from error
    return stored["record"]["id"]


def _read_transport_credentials(ref: str) -> dict[str, Any]:
    try:
        record = _new_vault().get(ref)
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault.vault_failure(error)}", status_code=503
        ) from error
    value = record.get("value") if isinstance(record, dict) else None
    if not isinstance(value, dict):
        raise ChannelUnavailable("transport_credentials_missing", status_code=503)
    return value


def _transport_mode(channel: dict[str, Any]) -> str:
    config = channel.get("config") if isinstance(channel.get("config"), dict) else {}
    return str(config.get("transport") or policy.DEFAULT_CHANNEL_TRANSPORT)


def _receipts_error(error: BaseException) -> ChannelUnavailable:
    return ChannelUnavailable("receipt_store_unavailable", status_code=503)


def _emit_kwargs(channel: dict[str, Any], *, action: str) -> dict[str, Any]:
    return {
        "surface": f"channel:{channel.get('kind', 'webhook')}",
        "extra": {"channelId": str(channel.get("id") or ""), "channelAction": action},
    }


async def _emit(
    channel: dict[str, Any],
    action: str,
    *,
    outcome: str,
    subject: str = "",
    session_id: str | None = None,
    approval_id: str | None = None,
    approval_digest: str = "",
    budget_snapshot: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    artifact_hash: str = "",
    artifact_size: int = 0,
    limits_disclosed: list[str] | None = None,
    action_detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try:
        return await receipts.emit(
            "channel",
            action,
            subject=subject,
            session_id=session_id,
            approval_id=approval_id,
            approval_digest=approval_digest,
            budget_snapshot=budget_snapshot,
            action_detail=action_detail,
            artifact_hash=artifact_hash,
            artifact_size=artifact_size,
            outcome=outcome,
            payload={
                "channelId": str(channel.get("id") or ""),
                "channelName": channel.get("name"),
                "channelKind": channel.get("kind"),
                **(payload or {}),
            },
            limits_disclosed=limits_disclosed,
            provenance=_emit_kwargs(channel, action=action),
            profile_key=PROFILE_KEY,
            source_ref=f"channel:{channel.get('id')}:{action}",
        )
    except receipts.ReceiptError as error:
        raise _receipts_error(error) from error


async def _deny(
    channel: dict[str, Any],
    action: str,
    reason: str,
    *,
    status_code: int = 403,
    budget_snapshot: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    subject: str = "",
    limits_disclosed: list[str] | None = None,
) -> ChannelDenied:
    extra_limits = [f"Channel action denied: {reason}."]
    if limits_disclosed:
        extra_limits.extend(limits_disclosed)
    try:
        document = await _emit(
            channel,
            action,
            outcome="denied",
            subject=subject,
            budget_snapshot=budget_snapshot,
            payload={"reason": reason, **(payload or {})},
            limits_disclosed=extra_limits,
        )
    except ChannelUnavailable:
        raise
    return ChannelDenied(reason, status_code=status_code, receipt=document)


def _resolve_pairing_code(code: Any) -> str:
    try:
        return policy.normalize_pairing_code(code)
    except ValueError:
        raise ChannelDenied("invalid_pairing_code", status_code=400) from None


# ─── Channel CRUD ───────────────────────────────────────────────────────────


async def resolve_channel(reference: str) -> dict[str, Any]:
    """Resolve a channel by UUID or name; raises ChannelDenied(404)."""
    text = str(reference or "").strip()
    if not text or len(text) > 128:
        raise ChannelDenied("unknown_channel", status_code=404)
    try:
        uuid.UUID(text)
        is_uuid = True
    except ValueError:
        is_uuid = False
    row = await (store.get_channel(text) if is_uuid else store.get_channel_by_name(text))
    if row is None:
        raise ChannelDenied("unknown_channel", status_code=404)
    return _row_channel(row)


async def create_channel(
    kind: str,
    name: str,
    *,
    config: dict[str, Any] | None = None,
    rate_limit_per_minute: int = 20,
    max_message_bytes: int = 4096,
    max_attachment_bytes: int = 0,
    cooldown_seconds: int = 0,
    secret: str | None = None,
    transport_credentials: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Operator-only channel creation. Returns the inbound shared secret exactly once.

    The default outbound transport is the safe local spool. Choosing a
    production transport at creation requires ``transport_credentials`` (also
    sealed in the encrypted vault); credentials are never returned or stored
    in config. Operators normally create a local channel and then call
    ``configure_channel_transport`` / ``channels transport`` instead.
    """
    if kind not in policy.CHANNEL_KINDS:
        raise ValueError("channel kind must be email|slack|telegram|webhook")
    clean_name = policy.validate_channel_name(name)
    limits = policy.validate_channel_limits(
        rate_limit_per_minute=rate_limit_per_minute,
        max_message_bytes=max_message_bytes,
        max_attachment_bytes=max_attachment_bytes,
        cooldown_seconds=cooldown_seconds,
    )
    clean_config = policy.validate_channel_config(kind, config or {})
    mode = policy.normalize_transport(kind, clean_config.get("transport") or "local")
    clean_transport_credentials: dict[str, str] = {}
    if policy.transport_requires_credentials(mode):
        clean_transport_credentials = policy.validate_transport_credentials(
            mode, transport_credentials
        )
    elif transport_credentials not in (None, {}):
        raise ValueError("local transport does not use transport credentials")
    if secret is None:
        channel_secret = secrets.token_urlsafe(32)
    else:
        if (
            not isinstance(secret, str)
            or not 16 <= len(secret) <= 256
            or not secret.isprintable()
            or any(ord(ch) < 32 for ch in secret)
        ):
            raise ValueError("channel secret must be 16..256 printable characters")
        channel_secret = secret
    handle = _ready_channel_vault()
    try:
        stored = handle.put(
            "token",
            f"channel-secret:{kind}:{clean_name}",
            {"secret": channel_secret, "kind": kind, "name": clean_name},
            provenance={"source": "operator", "channelKind": kind, "channelName": clean_name},
            redaction={"mode": "encrypted"},
            tags=["channel", "secret", kind],
        )
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault.vault_failure(error)}", status_code=503
        ) from error
    secret_ref = stored["record"]["id"]
    transport_ref = None
    db_config = {**clean_config, "secretRef": secret_ref}
    try:
        if policy.transport_requires_credentials(mode):
            transport_ref = _seal_transport_credentials(
                handle,
                kind=kind,
                name=clean_name,
                transport=mode,
                credentials=clean_transport_credentials,
            )
            db_config["transportRef"] = transport_ref
        row = await store.create_channel(
            kind=kind,
            name=clean_name,
            config=db_config,
            rate_limit_per_minute=limits["rateLimitPerMinute"],
            max_message_bytes=limits["maxMessageBytes"],
            max_attachment_bytes=limits["maxAttachmentBytes"],
            cooldown_seconds=limits["cooldownSeconds"],
        )
    except Exception:
        with contextlib.suppress(Exception):
            handle.delete_many([ref for ref in (secret_ref, transport_ref) if ref])
        raise
    channel = _row_channel(row)
    await _emit(
        channel,
        "channel.create",
        outcome="ok",
        payload={
            "kind": kind,
            "name": clean_name,
            "transport": mode,
            "transportConfigured": bool(transport_ref),
            "rateLimitPerMinute": limits["rateLimitPerMinute"],
            "maxMessageBytes": limits["maxMessageBytes"],
            "cooldownSeconds": limits["cooldownSeconds"],
            "secretStoredInVault": True,
        },
        limits_disclosed=[
            "Channel shared secret and any transport credentials are stored only as AES-256-GCM ciphertext in the local vault; config/db/receipts omit them."
        ],
    )
    return {"channel": store.channel_view(row), "secret": channel_secret}


async def configure_transport(
    channel_reference: str,
    transport: str,
    *,
    options: dict[str, Any] | None = None,
    credentials: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Operator-only transport selection with vault-sealed credentials.

    ``options`` carries non-secret transport settings only (SMTP host/port/TLS,
    webhook URL, timeout). ``credentials`` is required when switching to a
    production transport (or when rotating them); it is validated, stored in
    the encrypted vault, and referenced by an opaque ``transportRef``. Secrets
    are never returned, logged, or written to config, DB, or receipts.
    """
    channel = await resolve_channel(channel_reference)
    if channel.get("status") == "revoked":
        raise ChannelDenied("channel_revoked", status_code=409)
    kind = str(channel["kind"])
    mode = policy.normalize_transport(kind, transport)
    raw_options = options if options is not None else {}
    if not isinstance(raw_options, dict):
        raise ValueError("transport options must be an object")
    if "transport" in raw_options:
        raise ValueError("use the transport argument instead of options.transport")
    unknown_options = sorted(set(raw_options) - set(policy.TRANSPORT_OPTION_KEYS))
    if unknown_options:
        raise ValueError(f"unexpected transport option(s): {', '.join(unknown_options)}")
    if credentials is not None and not isinstance(credentials, dict):
        raise ValueError("transport credentials must be an object")
    validated_options = policy.validate_transport_options(
        kind, mode, {"transport": mode, **raw_options}
    )
    old_config = channel.get("config") if isinstance(channel.get("config"), dict) else {}
    old_ref = (
        old_config.get("transportRef") if isinstance(old_config.get("transportRef"), str) else None
    )
    old_secret_ref = (
        old_config.get("secretRef") if isinstance(old_config.get("secretRef"), str) else None
    )
    old_mode = str(old_config.get("transport") or policy.DEFAULT_CHANNEL_TRANSPORT)
    new_ref: str | None = None
    credentials_updated = False
    clean_credentials: dict[str, str] = {}
    if policy.transport_requires_credentials(mode):
        if credentials is None:
            if not old_ref or old_mode != mode:
                raise ValueError(
                    f"transport credentials are required for {mode}; provide them via the encrypted operator surface"
                )
            existing = _read_transport_credentials(old_ref)
            if existing.get("transport") != mode or existing.get("kind") != kind:
                raise ChannelUnavailable("transport_credentials_mismatch", status_code=503)
            clean_credentials = policy.validate_transport_credentials(
                mode, existing.get("credentials")
            )
            new_ref = old_ref
        else:
            clean_credentials = policy.validate_transport_credentials(mode, credentials)
            handle = _ready_channel_vault()
            new_ref = _seal_transport_credentials(
                handle,
                kind=kind,
                name=str(channel["name"]),
                transport=mode,
                credentials=clean_credentials,
                channel_id=channel["id"],
            )
            credentials_updated = True
    else:
        policy.validate_transport_credentials("local", credentials)
    # Preserve non-secret, non-transport channel config (address, allowed
    # senders, etc.), strip old transport options/refs, restore the inbound
    # secret reference, and apply the validated new settings. Never copy
    # unknown secret-looking keys.
    public_old = policy.public_channel_config(old_config)
    preserved = {
        key: value for key, value in public_old.items() if key not in policy.TRANSPORT_OPTION_KEYS
    }
    new_config: dict[str, Any] = {**preserved, **validated_options}
    if old_secret_ref:
        new_config["secretRef"] = old_secret_ref
    if new_ref is not None:
        new_config["transportRef"] = new_ref
    try:
        updated_row = await store.update_channel_config(channel["id"], new_config)
    except Exception:
        if new_ref is not None and new_ref != old_ref:
            with contextlib.suppress(Exception):
                _new_vault().delete(new_ref)
        raise
    if updated_row is None:
        if new_ref is not None and new_ref != old_ref:
            with contextlib.suppress(Exception):
                _new_vault().delete(new_ref)
        raise ChannelDenied("unknown_channel", status_code=404)
    old_ref_to_delete = old_ref if old_ref and old_ref != new_ref else None
    if old_ref_to_delete:
        with contextlib.suppress(Exception):
            _new_vault().delete(old_ref_to_delete)
    updated_channel = _row_channel(updated_row)
    configured = policy.transport_requires_credentials(mode) and bool(new_ref)
    await _emit(
        updated_channel,
        "channel.transport.configure",
        outcome="configured",
        payload={
            "channelId": str(channel["id"]),
            "transport": mode,
            "transportConfigured": configured,
            "credentialsUpdated": credentials_updated,
            "options": {
                key: value for key, value in validated_options.items() if key != "transport"
            },
            "previousTransport": old_mode,
        },
        limits_disclosed=[
            "Production transports load credentials only from the encrypted local vault; explicit human approval, single-claim execution, budgets, and receipts still apply to every outbound send."
        ],
    )
    return {
        "channel": store.channel_view(updated_row),
        "transport": mode,
        "transportConfigured": configured,
        "credentialsUpdated": credentials_updated,
    }


async def list_channels() -> list[dict[str, Any]]:
    rows = await store.list_channels()
    result = []
    for row in rows:
        channel = _row_channel(row)
        counts = await store.status_counts(channel["id"])
        view = store.channel_view(row)
        view.update(counts)
        result.append(view)
    return result


async def _channel_secret(channel: dict[str, Any]) -> str:
    config = channel.get("config") if isinstance(channel.get("config"), dict) else {}
    ref = config.get("secretRef")
    if not isinstance(ref, str) or not ref:
        raise ChannelUnavailable("channel_secret_missing", status_code=503)
    try:
        record = _new_vault().get(ref)
    except (
        vault.VaultLocked,
        vault.VaultCorrupt,
        vault.VaultPermissionError,
        vault.VaultUnavailable,
        vault.VaultNotFound,
    ) as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault.vault_failure(error)}", status_code=503
        ) from error
    value = record.get("value")
    secret = value.get("secret") if isinstance(value, dict) else None
    if not isinstance(secret, str) or not secret:
        raise ChannelUnavailable("channel_secret_missing", status_code=503)
    return secret


async def channel_status(reference: str, *, include_history: bool = True) -> dict[str, Any]:
    channel = await resolve_channel(reference)
    row = await store.get_channel(channel["id"])
    if row is None:  # pragma: no cover
        raise ChannelDenied("unknown_channel", status_code=404)
    counts = await store.status_counts(channel["id"])
    view = store.channel_view(row)
    view.update(counts)
    result: dict[str, Any] = {
        "channel": view,
        "senders": [store.sender_view(item) for item in await store.list_senders(channel["id"])],
        "pairings": [store.pairing_view(item) for item in await store.list_pairings(channel["id"])],
        "vaultReady": _channel_vault_ready(),
    }
    if include_history:
        result["recentMessages"] = await store.list_messages(channel["id"], limit=10)
        result["outbox"] = [
            store.outbox_view(item) for item in await store.list_outbox(channel["id"], limit=20)
        ]
    return result


async def revoke_channel(reference: str) -> dict[str, Any]:
    channel = await resolve_channel(reference)
    row = await store.set_channel_status(channel["id"], "revoked")
    if row is None:
        raise ChannelDenied("unknown_channel", status_code=404)
    config = channel.get("config") if isinstance(channel.get("config"), dict) else {}
    refs = [
        ref
        for ref in (config.get("secretRef"), config.get("transportRef"))
        if isinstance(ref, str) and ref
    ]
    if refs:
        with contextlib.suppress(Exception):
            _new_vault().delete_many(refs)
    await _emit(channel, "channel.revoke", outcome="revoked", payload={"status": "revoked"})
    return {"revoked": True, "channel": store.channel_view(row)}


async def set_channel_paused(reference: str, paused: bool) -> dict[str, Any]:
    channel = await resolve_channel(reference)
    status = "paused" if paused else "active"
    if channel.get("status") == "revoked":
        raise ChannelDenied("channel_revoked", status_code=409)
    row = await store.set_channel_status(channel["id"], status)
    if row is None:
        raise ChannelDenied("unknown_channel", status_code=404)
    await _emit(channel, "channel.pause" if paused else "channel.resume", outcome=status)
    return {"channel": store.channel_view(row)}


# ─── Pairing & senders ──────────────────────────────────────────────────────


async def create_pairing(
    reference: str,
    sender: str,
    scopes: Any = ("read",),
    *,
    ttl_minutes: int = 10,
    label: str = "",
    max_uses: int = 1,
) -> dict[str, Any]:
    channel = await resolve_channel(reference)
    if channel.get("status") != "active":
        raise ChannelDenied("channel_inactive", status_code=409)
    clean_scopes = policy.normalize_scopes(scopes)
    clean_sender = policy.normalize_sender(sender, channel["kind"])
    ttl = policy.validate_pairing_ttl(ttl_minutes)
    if type(max_uses) is not int or not 1 <= max_uses <= 10:
        raise ValueError("max_uses must be an integer in 1..10")
    if not isinstance(label, str) or len(label) > MAX_PAIRING_LABEL_CHARS:
        raise ValueError("label must be at most 80 characters")
    code = policy.generate_pairing_code()
    code_hash = policy.hash_pairing_code(code)
    expires = _utcnow() + timedelta(minutes=ttl)
    row = await store.create_pairing(
        channel_id=channel["id"],
        code_hash=code_hash,
        sender=clean_sender,
        scopes=clean_scopes,
        label=label.strip(),
        max_uses=max_uses,
        expires_at=expires,
    )
    await _emit(
        channel,
        "channel.pairing.create",
        outcome="pending",
        payload={
            "pairingId": str(row["id"]),
            "senderDigest": _sender_digest(clean_sender),
            "scopes": clean_scopes,
            "maxUses": max_uses,
            "ttlMinutes": ttl,
            "codeHashPrefix": code_hash[:12],
        },
        limits_disclosed=[
            "Pairing code is shown once, stored only as a hash, single-use up to maxUses, expiring, and revocable."
        ],
    )
    return {
        "pairing": store.pairing_view(row),
        "code": code,
        "expiresAt": expires.isoformat(),
    }


async def revoke_pairing(
    pairing_id: str, *, channel_reference: str | None = None
) -> dict[str, Any]:
    if not await store.revoke_pairing(pairing_id):
        raise ChannelDenied("unknown_pairing", status_code=404)
    channel: dict[str, Any] = {}
    if channel_reference:
        with contextlib.suppress(ChannelDenied):
            channel = await resolve_channel(channel_reference)
    await receipts.emit(
        "channel",
        "channel.pairing.revoke",
        outcome="revoked",
        payload={"pairingId": str(pairing_id), "channelId": str(channel.get("id") or "")},
        provenance={"surface": "channel", "extra": {"channelId": str(channel.get("id") or "")}},
        limits_disclosed=["Revoked pairing code cannot be redeemed again."],
    )
    return {"revoked": True, "pairingId": str(pairing_id)}


async def revoke_sender(reference: str, sender: str) -> dict[str, Any]:
    channel = await resolve_channel(reference)
    clean_sender = policy.normalize_sender(sender, channel["kind"])
    changed = await store.revoke_sender(channel["id"], clean_sender)
    await _emit(
        channel,
        "channel.sender.revoke",
        outcome="revoked" if changed else "noop",
        payload={"senderDigest": _sender_digest(clean_sender), "changed": changed},
    )
    return {
        "revoked": changed,
        "channelId": channel["id"],
        "senderDigest": _sender_digest(clean_sender),
    }


async def redeem_pairing(
    reference: str,
    sender: str,
    code: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    channel = await resolve_channel(reference)
    clean_sender = policy.normalize_sender(sender, channel["kind"])
    normalized = _resolve_pairing_code(code)
    code_hash = policy.hash_pairing_code(normalized)
    pairing_row, sender_row, reason = await store.redeem_pairing_tx(
        channel_id=channel["id"],
        sender=clean_sender,
        code_hash=code_hash,
        now=now or _utcnow(),
    )
    if reason != "ok" or sender_row is None:
        denied = await _deny(
            channel,
            "channel.pairing.redeem",
            reason,
            status_code=403 if reason not in ("unknown_channel",) else 404,
            payload={
                "pairingId": str(pairing_row.get("id") or ""),
                "senderDigest": _sender_digest(clean_sender),
            },
            limits_disclosed=[
                "Only a valid unrevoked unexpired code redeemed by its bound sender pairs a sender."
            ],
        )
        raise denied
    scopes = store.sender_view(sender_row)["scopes"]
    await _emit(
        channel,
        "channel.pairing.redeem",
        outcome="paired",
        payload={
            "pairingId": str(pairing_row.get("id") or ""),
            "senderDigest": _sender_digest(clean_sender),
            "scopes": scopes,
            "readOnly": policy.read_only(scopes),
        },
        limits_disclosed=[
            "Paired sender can only perform actions allowed by these channel scopes; no channel scope grants operator authority."
        ],
    )
    return {"paired": True, "channelId": channel["id"], "sender": store.sender_view(sender_row)}


async def send_pairing_redeem(
    reference: str, sender: str, code: str, *, now: datetime | None = None
) -> dict[str, Any]:
    return await redeem_pairing(reference, sender, code, now=now)


# ─── Inbound handling ───────────────────────────────────────────────────────


def _scoped_help(scopes: list[str]) -> str:
    lines = ["Maki channel commands:"]
    if "read" in scopes:
        lines.append("/status, /receipts [1-20], /help")
    if "prompt" in scopes:
        lines.append("/prompt <text> or plain text (sends a prompt to Maki)")
    if "approve" in scopes:
        lines.append("/approvals, /approve <requestId> <digest>, /deny <requestId> <digest>")
    lines.append(
        "Operator actions (grants, budgets, channels, vault, kill) are unavailable from channels."
    )
    return "\n".join(lines)


async def _status_payload(
    channel: dict[str, Any], *, budget_snapshot: dict[str, Any] | None
) -> dict[str, Any]:
    from machina.resident import store as resident_store

    profile_name = "Maki"
    paused = True
    session_id = None
    pending = 0
    try:
        profile = await resident_store.get_profile()
        if profile is not None:
            profile_name = str(profile.get("name") or "Maki")
            paused = bool(profile.get("paused"))
            session_id = profile.get("session_id")
            if session_id:
                pending = await resident_store.pending_approval_count(session_id=str(session_id))
    except Exception:
        pending = -1
    vault_state = _new_vault().state()
    return {
        "resident": {"name": profile_name, "paused": paused, "pendingApprovals": pending},
        "channel": {"id": channel["id"], "name": channel["name"], "kind": channel["kind"]},
        "budget": {
            "day": (budget_snapshot or {}).get("day"),
            "remaining": (budget_snapshot or {}).get("remaining"),
            "limits": (budget_snapshot or {}).get("limits"),
        },
        "vault": {"state": vault_state, "encryption": vault.CIPHER},
        "sessionAvailable": bool(session_id),
    }


async def _approvals_payload() -> list[dict[str, Any]]:
    from machina.resident import store as resident_store

    profile = await resident_store.get_profile()
    if profile is None or not profile.get("session_id"):
        return []
    from machina.resident import runtime as resident_runtime

    if await resident_runtime.is_coordinator(profile["session_id"]):
        rows = await resident_store.family_pending_approvals(str(profile["session_id"]))
    else:
        rows = await resident_store.pending_approvals(session_id=str(profile["session_id"]))
    out = []
    for item in rows[:20]:
        out.append(
            {
                "requestId": item.get("request_id"),
                "operation": item.get("operation"),
                "target": item.get("target"),
                "digest": item.get("digest"),
                "createdAt": item.get("created_at"),
                "canApprove": bool(item.get("can_approve", True)),
            }
        )
    return out


async def handle_inbound(
    channel_reference: str,
    raw_body: bytes,
    signature: str,
    *,
    dispatcher: PromptDispatcher | None = None,
    transport: adapters.ChannelTransport | None = None,
    now: datetime | None = None,
    reconcile: bool = False,
) -> dict[str, Any]:
    """Authenticate, gate, execute, and receipt one inbound channel payload.

    Raises ``ChannelDenied`` for policy denials (with the denied receipt in
    ``error.receipt``) and ``ChannelUnavailable`` for fail-closed dependency
    failures (vault, budget store, receipt store, dispatcher).
    """
    if not isinstance(raw_body, (bytes, bytearray)):
        raise ChannelDenied("invalid_payload", status_code=400)
    body = bytes(raw_body)
    channel = await resolve_channel(channel_reference)
    if not channel.get("status") == "active":
        raise ChannelDenied("channel_inactive", status_code=403)
    # Secret verification happens before parsing or any state change.
    secret = await _channel_secret(channel)
    if len(body) > channel["max_message_bytes"] + 65_536:
        raise ChannelDenied("message_too_large", status_code=413)
    if not policy.verify_signature(secret, body, signature):
        raise ChannelDenied("invalid_signature", status_code=401)
    adapter = adapters.adapter_for(channel["kind"])
    try:
        parsed_body = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ChannelDenied("invalid_payload", status_code=400) from None

    if (
        channel["kind"] == "slack"
        and isinstance(parsed_body, dict)
        and parsed_body.get("type") == "url_verification"
    ):
        event_challenge = parsed_body.get("challenge")
        if not isinstance(event_challenge, str) or not 0 < len(event_challenge) <= 512:
            raise ChannelDenied("invalid_payload", status_code=400)
        return {"challenge": event_challenge}

    try:
        inbound: InboundMessage = adapter.parse_inbound(channel["id"], parsed_body)
    except ChannelDenied:
        raise
    except ValueError:
        raise ChannelDenied("invalid_sender", status_code=400) from None
    if inbound.challenge is not None and channel["kind"] == "slack":
        if not inbound.challenge or len(inbound.challenge) > 512:
            raise ChannelDenied("invalid_payload", status_code=400)
        return {"challenge": inbound.challenge}
    sender = inbound.sender
    sender_digest = _sender_digest(sender)
    message_text = inbound.text if isinstance(inbound.text, str) else ""
    text_bytes = len(message_text.encode("utf-8", errors="replace"))
    attachment_bytes = 0
    for item in inbound.attachments:
        raw_size = item.get("size") if isinstance(item, dict) else 0
        if isinstance(raw_size, int) and raw_size > 0:
            attachment_bytes += raw_size
    size_ok, size_reason = policy.message_size_ok(
        body_bytes=len(body),
        text_bytes=text_bytes,
        max_message_bytes=channel["max_message_bytes"],
        attachment_bytes=attachment_bytes,
        max_attachment_bytes=channel["max_attachment_bytes"],
    )
    if not size_ok:
        raise await _deny(
            channel,
            "channel.inbound",
            size_reason,
            status_code=413,
            payload={
                "senderDigest": sender_digest,
                "bodyBytes": len(body),
                "textBytes": text_bytes,
            },
            limits_disclosed=[
                f"Channel message bounds: max {channel['max_message_bytes']} bytes, attachments {channel['max_attachment_bytes']} bytes."
            ],
        )
    external_id = inbound.external_id or f"{channel['kind']}:{_hash_text(message_text)[:40]}"
    body_hash = _hash_text(message_text)
    config = channel.get("config") or {}

    # Pairing redemption is a channel command before sender authorization.
    stripped = message_text.strip()
    pair_match = None
    if stripped.startswith("/pair ") or stripped.startswith("pair "):
        pair_match = stripped.split(None, 1)[1].strip() if len(stripped.split(None, 1)) > 1 else ""
    if pair_match is not None:
        fresh, row = await store.insert_inbound_message(
            channel_id=channel["id"],
            external_id=external_id,
            sender=sender,
            recipient=inbound.recipient,
            body_hash=body_hash,
            bytes_count=text_bytes,
            status="received",
            detail={"action": "pair"},
        )
        if not fresh:
            return {
                "duplicate": True,
                "status": row.get("status"),
                "receiptId": str(row["receipt_id"]) if row.get("receipt_id") else None,
                "result": _json_load(row.get("detail"), {}).get("result"),
            }
        try:
            paired = await redeem_pairing(channel["id"], sender, pair_match, now=now)
        except ChannelDenied as error:
            await store.update_inbound_message(
                row["id"],
                status="denied",
                detail={"action": "pair", "reason": error.reason},
                receipt_id=(error.receipt or {}).get("payload", {}).get("receiptId"),
            )
            raise
        await store.update_inbound_message(
            row["id"],
            status="processed",
            detail={"action": "pair", "result": {"paired": True}},
        )
        return {"ok": True, "action": "pair", "paired": True, "sender": paired["sender"]}

    sender_row = await store.get_sender(channel["id"], sender)
    allowed = policy.allowed_senders_from_config(config)
    if not policy.sender_allowlisted(sender, sender_row=sender_row, allowed=allowed):
        raise await _deny(
            channel,
            "channel.inbound",
            "sender_not_paired",
            status_code=403,
            payload={"senderDigest": sender_digest},
            limits_disclosed=[
                "Only paired, active, allowlisted senders on an active channel can act."
            ],
        )
    scopes = store.sender_view(sender_row)["scopes"]

    fresh, row = await store.insert_inbound_message(
        channel_id=channel["id"],
        external_id=external_id,
        sender=sender,
        recipient=inbound.recipient,
        body_hash=body_hash,
        bytes_count=text_bytes,
        status="received",
        detail={"scopes": scopes},
    )
    if not fresh:
        return {
            "duplicate": True,
            "status": row.get("status"),
            "receiptId": str(row["receipt_id"]) if row.get("receipt_id") else None,
            "result": _json_load(row.get("detail"), {}).get("result"),
        }
    message_row_id = str(row["id"])

    recent_count = await store.recent_inbound_count(channel["id"], sender=sender)
    if not policy.rate_limit_ok(recent_count, int(channel["rate_limit_per_minute"])):
        error = await _deny(
            channel,
            "channel.inbound",
            "rate_limited",
            status_code=429,
            payload={"senderDigest": sender_digest, "recentCount": recent_count},
            limits_disclosed=[
                f"Channel rate limit: {channel['rate_limit_per_minute']} inbound messages per minute per sender."
            ],
        )
        await store.update_inbound_message(
            message_row_id,
            status="denied",
            detail={"reason": "rate_limited"},
            receipt_id=(error.receipt or {}).get("payload", {}).get("receiptId"),
        )
        raise error

    command = policy.parse_command(message_text)
    action = command.get("action", "prompt")
    parsed_payload_base = {
        "senderDigest": sender_digest,
        "externalId": external_id[:120],
        "bodyHash": body_hash,
        "textBytes": text_bytes,
    }

    async def _finish_denied(
        reason: str,
        *,
        status_code: int = 403,
        extra: dict[str, Any] | None = None,
        limits_disclosed: list[str] | None = None,
        budget_snapshot: dict[str, Any] | None = None,
    ) -> ChannelDenied:
        error = await _deny(
            channel,
            f"channel.{action}",
            reason,
            status_code=status_code,
            budget_snapshot=budget_snapshot,
            payload={**parsed_payload_base, **(extra or {})},
            limits_disclosed=limits_disclosed,
        )
        await store.update_inbound_message(
            message_row_id,
            status="denied",
            detail={"action": action, "reason": reason},
            receipt_id=(error.receipt or {}).get("payload", {}).get("receiptId"),
        )
        return error

    if command.get("error"):
        raise await _finish_denied(str(command["error"]), status_code=400)

    if action == "operator_only":
        raise await _finish_denied(
            "operator_only_action",
            status_code=403,
            extra={"requestedCommand": str(command.get("requested") or "")[:40]},
            limits_disclosed=[
                "Channel senders cannot create/revoke grants, widen scopes, change budgets, kill the resident, or manage the vault/channels."
            ],
        )

    if action == "prompt" and not str(command.get("text") or "").strip():
        raise await _finish_denied("empty_prompt", status_code=400)

    if action == "prompt":
        active_dispatcher = dispatcher if dispatcher is not None else _DEFAULT_DISPATCHER
        if active_dispatcher is None:
            raise ChannelUnavailable("prompt_dispatcher_unavailable", status_code=503)

    allowed_scope, scope_reason = policy.channel_action_allowed(scopes, action)
    if not allowed_scope:
        raise await _finish_denied(
            scope_reason,
            status_code=403,
            extra={"requiredScope": scope_reason.removeprefix("scope_").removesuffix("_required")},
            limits_disclosed=[
                "Channel scopes are capability-separated: read, prompt, and approve never imply each other or operator authority."
            ],
        )

    # Durable budget/cooldown/pause/vault gate for every channel action.
    cooldown = channel["cooldown_seconds"] if action in ("prompt", "approve", "deny") else 0
    try:
        admission = await budgets.reserve(
            "channel",
            action_key=f"channel.{action}:{channel['id']}",
            tokens=CHANNEL_PROMPT_TOKEN_ALLOWANCE if action == "prompt" else 0,
            cost_micros=0,
            actions=1,
            storage_bytes=0,
            cooldown_seconds=cooldown,
            profile_key=PROFILE_KEY,
            require_unpaused=True,
            require_vault=True,
            now=now,
        )
    except budgets.BudgetUnavailable:
        raise ChannelUnavailable("budget_store_unavailable", status_code=503) from None
    except Exception:
        raise ChannelUnavailable("budget_store_unavailable", status_code=503) from None
    if not admission.get("allowed"):
        reason = str(admission.get("reason") or "budget_denied")
        raise await _finish_denied(
            reason,
            status_code=403,
            budget_snapshot=admission.get("snapshot"),
            limits_disclosed=[
                f"Resident budget/cooldown/pause/vault gate denied the action: {reason}."
            ],
        )
    reservation_id = admission.get("reservationId")
    snapshot = admission.get("snapshot")
    limits_extra = [
        f"Channel action charged 1 action and {CHANNEL_PROMPT_TOKEN_ALLOWANCE if action == 'prompt' else 0} token allowance against the daily resident envelope.",
        f"Channel limits: {channel['rate_limit_per_minute']}/min, {channel['max_message_bytes']} bytes, cooldown {channel['cooldown_seconds']}s.",
    ]

    try:
        result, outcome, receipt_action, extra_payload = await _execute_inbound_action(
            channel=channel,
            action=action,
            command=command,
            scopes=scopes,
            sender=sender,
            sender_digest=sender_digest,
            channel_secret=secret,
            dispatcher=dispatcher if dispatcher is not None else _DEFAULT_DISPATCHER,
            transport=transport,
            snapshot=snapshot,
            base_payload=parsed_payload_base,
        )
    except ChannelDenied as error:
        error_with = await _finish_denied(
            error.reason,
            status_code=error.status_code,
            budget_snapshot=snapshot,
            extra={"innerReason": error.reason},
            limits_disclosed=limits_extra,
        )
        error_with.receipt = error_with.receipt or error.receipt
        raise error_with from error
    except ChannelUnavailable:
        # Dependency failed after the reservation: keep the reservation counted
        # (conservative crash-safe accounting) and fail closed.
        raise
    except Exception as error:
        await budgets.settle(reservation_id)
        document = await _emit(
            channel,
            f"channel.{action}",
            outcome="failed",
            budget_snapshot=snapshot,
            payload={**parsed_payload_base, "errorType": type(error).__name__},
            limits_disclosed=[
                *limits_extra,
                "Channel action failed after budget admission; reservation remains counted.",
            ],
        )
        await store.update_inbound_message(
            message_row_id,
            status="failed",
            detail={"action": action, "errorType": type(error).__name__},
            receipt_id=document["payload"]["receiptId"],
        )
        return {
            "ok": False,
            "action": action,
            "status": "failed",
            "error": "action_failed",
            "receiptId": document["payload"]["receiptId"],
        }
    await budgets.settle(reservation_id)
    document = await _emit(
        channel,
        receipt_action,
        outcome=outcome,
        approval_id=extra_payload.pop("approvalId", None),
        approval_digest=str(extra_payload.pop("approvalDigest", "") or ""),
        budget_snapshot=snapshot,
        payload={**parsed_payload_base, **extra_payload},
        limits_disclosed=limits_extra,
        artifact_hash=str(extra_payload.get("artifactHash") or ""),
        artifact_size=int(extra_payload.pop("artifactSize", 0) or 0),
    )
    await store.update_inbound_message(
        message_row_id,
        status="processed"
        if outcome in ("ok", "accepted", "approved", "denied_approval")
        else outcome,
        detail={"action": action, "result": _safe_result_for_message(result)},
        receipt_id=document["payload"]["receiptId"],
    )
    return {
        "ok": True,
        "action": action,
        "status": outcome,
        "result": result,
        "receiptId": document["payload"]["receiptId"],
        "duplicate": False,
    }


def _safe_result_for_message(value: Any) -> Any:
    """Bound result stored in the message detail (still JSON, no secrets)."""
    try:
        encoded = json.dumps(value, default=str)
    except (TypeError, ValueError):
        return {"truncated": True}
    if len(encoded) > 4_000:
        return {"truncated": True, "preview": encoded[:2_000]}
    return value


async def _execute_inbound_action(
    *,
    channel: dict[str, Any],
    action: str,
    command: dict[str, Any],
    scopes: list[str],
    sender: str,
    sender_digest: str,
    channel_secret: str,
    dispatcher: PromptDispatcher | None,
    transport: adapters.ChannelTransport | None,
    snapshot: dict[str, Any] | None,
    base_payload: dict[str, Any],
) -> tuple[Any, str, str, dict[str, Any]]:
    """Run one scope-authorized action. Returns (result, outcome, receipt_action, extra)."""
    if action == "help":
        return {"help": _scoped_help(scopes)}, "ok", "channel.help", {}
    if action == "status":
        return await _status_payload(channel, budget_snapshot=snapshot), "ok", "channel.status", {}
    if action == "receipts":
        limit = int(command.get("limit") or 5)
        documents = await receipts.list_receipts(limit=limit, summaries=True)
        return {"receipts": documents}, "ok", "channel.receipts", {"requestedLimit": limit}
    if action == "approvals":
        rows = await _approvals_payload()
        return {"approvals": rows}, "ok", "channel.approvals", {}
    if action == "prompt":
        text = str(command.get("text") or "").strip()
        if dispatcher is None:
            raise ChannelUnavailable("prompt_dispatcher_unavailable", status_code=503)
        try:
            outcome_result = await dispatcher(text, sender=sender, channel_id=channel["id"])
        except ChannelDenied:
            raise
        except Exception as error:
            # The reservation stays counted (conservative crash-safe
            # accounting) and the failure is recorded with its own receipt.
            return (
                {"accepted": False, "errorType": type(error).__name__},
                "failed",
                "channel.prompt",
                {
                    "textHash": _hash_text(text),
                    "textBytes": len(text.encode("utf-8")),
                    "errorType": type(error).__name__,
                },
            )
        result_dict = (
            outcome_result
            if isinstance(outcome_result, dict)
            else {"accepted": bool(outcome_result is not False)}
        )
        if result_dict.get("accepted") is False:
            return (
                {
                    "accepted": False,
                    **{
                        k: v
                        for k, v in result_dict.items()
                        if k in {"reason", "turnId", "sessionId"}
                    },
                },
                "rejected",
                "channel.prompt",
                {
                    "textHash": _hash_text(text),
                    "textBytes": len(text.encode("utf-8")),
                    **{
                        k: result_dict.get(k) for k in ("turnId", "sessionId") if result_dict.get(k)
                    },
                },
            )
        return (
            {k: result_dict.get(k) for k in ("accepted", "turnId", "sessionId") if k in result_dict}
            or {"accepted": True},
            "accepted",
            "channel.prompt",
            {
                "textHash": _hash_text(text),
                "textBytes": len(text.encode("utf-8")),
                "turnId": result_dict.get("turnId"),
                "sessionId": result_dict.get("sessionId"),
            },
        )
    if action in ("approve", "deny"):
        request_id = str(command.get("requestId") or "")
        digest = str(command.get("digest") or "").strip()
        if not request_id:
            raise ChannelDenied("missing_request_id", status_code=400)
        if not digest:
            raise ChannelDenied("digest_required", status_code=400)
        from machina.permissions import store as permissions

        record = await permissions.get_approval(request_id)
        if record is None:
            raise ChannelDenied("unknown_approval", status_code=404)
        if str(record.get("digest") or "") != digest:
            raise ChannelDenied("approval_digest_mismatch", status_code=409)
        verdict = "approved" if action == "approve" else "denied"
        principal = f"channel:{channel['id']}:{sender_digest}"
        outbox = await store.get_outbox_by_approval(request_id)
        if outbox is not None:
            # Outbound channel send: only the dedicated human resolution path
            # may mark the outbox approved and allow later execution.
            resolved = await resolve_outbound_approval(
                outbox["id"],
                verdict,
                principal=principal,
                digest_expected=digest,
                budget_snapshot=snapshot,
                sender_digest=sender_digest,
            )
            execution: dict[str, Any] | None = None
            if verdict == "approved":
                try:
                    execution = await execute_outbound(outbox["id"], transport=transport)
                except ChannelDenied as error:
                    execution = {"sent": False, "status": "blocked", "reason": error.reason}
                except ChannelUnavailable as error:
                    execution = {"sent": False, "status": "blocked", "reason": error.reason}
            result = {
                "requestId": request_id,
                "verdict": verdict,
                "outbox": store.outbox_view(await store.get_outbox(outbox["id"]) or outbox),
                "execution": execution,
            }
            return (
                result,
                "approved" if verdict == "approved" else "denied_approval",
                f"channel.{action}",
                {
                    "requestId": request_id,
                    "approvalId": request_id,
                    "approvalDigest": digest,
                    "outboxId": outbox["id"],
                    "executionStatus": (execution or {}).get("status") if execution else None,
                },
            )
        resolved = await permissions.resolve_decision(request_id, verdict, principal=principal)
        if resolved is None:
            raise ChannelDenied("approval_already_resolved", status_code=409)
        return (
            {"requestId": request_id, "verdict": verdict},
            "approved" if verdict == "approved" else "denied_approval",
            f"channel.{action}",
            {
                "requestId": request_id,
                "approvalId": request_id,
                "approvalDigest": digest,
                "operation": record.get("operation"),
            },
        )
    raise ChannelDenied("unsupported_action", status_code=400)


# ─── Outbound send: request → explicit human approval → single execution ────


def _bound_content(channel: dict[str, Any], recipient: str, subject: str, body: str) -> str:
    return json.dumps(
        {
            "channelId": str(channel["id"]),
            "channelKind": channel["kind"],
            "recipient": recipient,
            "subject": subject,
            "body": body,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


async def request_outbound(
    channel_reference: str,
    recipient: str,
    body: str,
    *,
    subject: str = "",
    idempotency_key: str = "",
    requested_by: str = "operator",
) -> dict[str, Any]:
    """Create a pending outbound send + exact-digest approval card. Never sends."""
    channel = await resolve_channel(channel_reference)
    if channel.get("status") != "active":
        raise ChannelDenied("channel_inactive", status_code=409)
    clean_recipient = str(recipient or "").strip()
    if channel["kind"] == "email":
        clean_recipient = clean_recipient.lower()
    if not policy.recipient_ok(channel["kind"], clean_recipient):
        raise ValueError("recipient is invalid for this channel kind")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("message body is required")
    body_bytes = body.encode("utf-8")
    if len(body_bytes) > channel["max_message_bytes"]:
        raise ValueError("message body exceeds the channel size limit")
    if (
        not isinstance(subject, str)
        or len(subject) > MAX_SUBJECT_CHARS
        or any(ord(ch) < 32 and ch not in "\n\t" for ch in subject)
    ):
        raise ValueError("subject must be a short printable string")
    if idempotency_key:
        if not isinstance(idempotency_key, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:\-]{1,120}", idempotency_key
        ):
            raise ValueError("idempotency_key is malformed")
    else:
        idempotency_key = uuid.uuid4().hex
    if not isinstance(requested_by, str) or requested_by not in ("operator", "resident"):
        raise ValueError("requested_by must be operator or resident")
    body_hash = hashlib.sha256(body_bytes).hexdigest()
    existing = await store.get_outbox_by_idempotency(channel["id"], idempotency_key)
    if existing is not None:
        return {
            "duplicate": True,
            "outbox": store.outbox_view(existing),
            "requestId": existing["approval_id"],
            "digest": existing["approval_digest"],
        }
    # The message body is stored only as vault ciphertext; the approval digest
    # binds the exact payload while the approval row stores only a digest.
    handle = _new_vault()
    try:
        stored = handle.put(
            "outbox",
            f"outbox:{channel['id']}:{idempotency_key[:24]}",
            {"body": body, "subject": subject, "recipient": clean_recipient},
            provenance={
                "source": requested_by,
                "channelId": channel["id"],
                "channelKind": channel["kind"],
                "idempotencyKey": idempotency_key,
            },
            redaction={"mode": "encrypted"},
            tags=["outbox", channel["kind"], channel["id"]],
        )
    except vault.VaultError as error:
        raise ChannelUnavailable(
            f"vault_unavailable:{vault.vault_failure(error)}", status_code=503
        ) from error
    body_ref = stored["record"]["id"]
    try:
        from machina.permissions import store as permissions
        from machina.permissions.policy import build_request
        from machina.resident import runtime as resident_runtime

        _profile, session = await resident_runtime.ensure_session()
        recipient_digest = _hash_text(clean_recipient)[:24]
        request = build_request(
            operation="channel.send",
            tool="channel_send",
            session_id=str(session.id),
            agent_id="resident-channel",
            mode="ask",
            backend="host",
            targets=[f"channel:{channel['id']}:{recipient_digest}"],
            content=_bound_content(channel, clean_recipient, subject, body),
            capabilities=["channel-send"],
            timeout=60,
        )
        approval = await permissions.create_approval(
            request, principal=f"resident-channel:{requested_by}"
        )
        row = await store.create_outbox(
            channel_id=channel["id"],
            recipient=clean_recipient,
            subject=subject,
            body_hash=body_hash,
            body_ref=body_ref,
            approval_id=approval["request_id"],
            approval_digest=request.digest,
            idempotency_key=idempotency_key,
        )
    except Exception:
        with contextlib.suppress(Exception):
            handle.delete(body_ref)
        raise
    snapshot = await budgets.snapshot_or_unavailable()
    document = await _emit(
        channel,
        "channel.outbound.request",
        outcome="pending_approval",
        session_id=str(session.id),
        approval_id=approval["request_id"],
        approval_digest=request.digest,
        budget_snapshot=snapshot,
        payload={
            "outboxId": str(row["id"]),
            "recipientDigest": recipient_digest,
            "bodyHash": body_hash,
            "bodyBytes": len(body_bytes),
            "idempotencyKey": idempotency_key,
            "requestedBy": requested_by,
            "executionState": "not_sent",
        },
        limits_disclosed=[
            "Irreversible outbound send: no transport call occurs until an explicit human approval bound to this exact digest is recorded and executed once.",
            "Body and recipient are stored encrypted in the local vault; approval card and receipts expose only hashes and digests.",
        ],
    )
    approval_after = await permissions.get_approval(approval["request_id"])
    return {
        "outbox": store.outbox_view(row),
        "requestId": approval["request_id"],
        "digest": request.digest,
        "approval": permissions.public_view(approval_after),
        "receiptId": document["payload"]["receiptId"],
        "sent": False,
    }


async def resolve_outbound_approval(
    identifier: str,
    verdict: str,
    *,
    principal: str,
    digest_expected: str | None = None,
    budget_snapshot: dict[str, Any] | None = None,
    sender_digest: str | None = None,
) -> dict[str, Any]:
    """Human-only approval of an outbound send. Marks the outbox ready to execute."""
    if verdict not in ("approved", "denied"):
        raise ValueError("verdict must be approved or denied")
    outbox = await store.get_outbox(identifier)
    if outbox is None:
        outbox = await store.get_outbox_by_approval(identifier)
    if outbox is None:
        raise ChannelDenied("unknown_outbox", status_code=404)
    channel = _row_channel(await store.get_channel(outbox["channel_id"]) or {})
    if not channel:
        raise ChannelDenied("unknown_channel", status_code=404)
    if outbox["status"] != "pending_approval":
        raise ChannelDenied("outbox_not_pending_approval", status_code=409)
    if not policy.human_approval_principal_ok(principal, channel_id=channel["id"]):
        raise await _deny(
            channel,
            "channel.outbound.approve",
            "human_approval_required",
            status_code=403,
            budget_snapshot=budget_snapshot,
            payload={"outboxId": str(outbox["id"])},
            limits_disclosed=[
                "Irreversible sends require an explicit human approval principal; agents/residents/policies are rejected."
            ],
        )
    digest = str(outbox["approval_digest"])
    if digest_expected is not None and str(digest_expected) != digest:
        raise await _deny(
            channel,
            "channel.outbound.approve",
            "approval_digest_mismatch",
            status_code=409,
            budget_snapshot=budget_snapshot,
            payload={"outboxId": str(outbox["id"])},
        )
    request_id = str(outbox["approval_id"])
    from machina.permissions import store as permissions

    async def authorize(conn: Any, current: dict[str, Any]) -> None:
        if str(current.get("digest") or "") != digest:
            raise ChannelDenied("approval_digest_mismatch", status_code=409)
        locked = await conn.fetchrow(
            "SELECT status, approval_digest FROM resident_channel_outbox WHERE id=$1 FOR UPDATE",
            uuid.UUID(str(outbox["id"])),
        )
        if locked is None or locked["status"] != "pending_approval":
            raise ChannelDenied("outbox_not_pending_approval", status_code=409)
        if str(locked["approval_digest"]) != digest:
            raise ChannelDenied("approval_digest_mismatch", status_code=409)

    resolved = await permissions.resolve_decision(
        request_id, verdict, principal=principal, authorize=authorize
    )
    if resolved is None:
        raise ChannelDenied("approval_already_resolved", status_code=409)
    if verdict == "approved":
        updated = await store.mark_outbox_approved(outbox["id"], approved_by=principal)
        if updated is None:
            raise ChannelDenied("outbox_not_pending_approval", status_code=409)
    else:
        updated = await store.mark_outbox_denied(outbox["id"], status="denied")
        if updated is None:  # pragma: no cover - locked above
            raise ChannelDenied("outbox_not_pending_approval", status_code=409)
    document = await _emit(
        channel,
        "channel.outbound.approve",
        outcome="approved" if verdict == "approved" else "denied_approval",
        session_id=str(resolved.get("session_id") or "") or None,
        approval_id=request_id,
        approval_digest=digest,
        budget_snapshot=budget_snapshot,
        payload={
            "outboxId": str(outbox["id"]),
            "verdict": verdict,
            "resolvedBy": principal,
            "senderDigest": sender_digest,
            "executionState": "not_sent",
        },
        limits_disclosed=[
            "Approval permits at most one execution claim bound to this exact digest; approval alone performs no send."
        ],
    )
    approval_after = await permissions.get_approval(request_id)
    return {
        "resolved": True,
        "verdict": verdict,
        "outbox": store.outbox_view(updated),
        "approval": permissions.public_view(approval_after),
        "receiptId": document["payload"]["receiptId"],
    }


def _outbox_terminal(status: str) -> bool:
    return status in ("sent", "failed", "unknown", "denied", "cancelled")


async def execute_outbound(
    outbox_id: str,
    *,
    transport: adapters.ChannelTransport | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Execute one human-approved outbound send. Single claim; never auto-retries."""
    outbox = await store.get_outbox(outbox_id)
    if outbox is None:
        raise ChannelDenied("unknown_outbox", status_code=404)
    channel = _row_channel(await store.get_channel(outbox["channel_id"]) or {})
    if not channel:
        raise ChannelDenied("unknown_channel", status_code=404)
    if outbox["status"] == "sent":
        return {
            "sent": True,
            "already": True,
            "status": "sent",
            "outbox": store.outbox_view(outbox),
            "transportId": outbox.get("transport_id") or "",
        }
    if outbox["status"] == "sending":
        return {
            "sent": False,
            "already": False,
            "status": "sending",
            "outbox": store.outbox_view(outbox),
            "inProgress": True,
        }
    if _outbox_terminal(outbox["status"]):
        return {
            "sent": False,
            "already": True,
            "status": outbox["status"],
            "outbox": store.outbox_view(outbox),
            "error": outbox.get("error") or "",
            "unknown": outbox["status"] == "unknown",
        }
    if channel.get("status") != "active":
        raise ChannelDenied("channel_inactive", status_code=409)
    if outbox["status"] == "pending_approval":
        # Approval not resolved yet: report state without error or side effect.
        from machina.permissions import store as permissions

        record = await permissions.get_approval(outbox["approval_id"])
        if record is not None and record.get("status") in ("denied", "cancelled", "expired"):
            mapped = "denied" if record.get("status") in ("denied", "expired") else "cancelled"
            updated = await store.mark_outbox_denied(outbox["id"], status=mapped)
            document = await _emit(
                channel,
                "channel.outbound.send",
                outcome=mapped,
                approval_id=outbox["approval_id"],
                approval_digest=outbox["approval_digest"],
                payload={
                    "outboxId": str(outbox["id"]),
                    "reason": f"approval_{record.get('status')}",
                    "sent": False,
                },
            )
            return {
                "sent": False,
                "status": mapped,
                "outbox": store.outbox_view(updated or outbox),
                "receiptId": document["payload"]["receiptId"],
            }
        return {
            "sent": False,
            "status": "pending_approval",
            "approvalRequired": True,
            "outbox": store.outbox_view(outbox),
        }
    if outbox["status"] != "approved":
        raise ChannelDenied("outbox_not_ready", status_code=409)
    approved_by = str(outbox.get("approved_by") or "")
    if not policy.human_approval_principal_ok(approved_by, channel_id=channel["id"]):
        error = await _deny(
            channel,
            "channel.outbound.send",
            "human_approval_required",
            status_code=403,
            payload={"outboxId": str(outbox["id"]), "sent": False},
            limits_disclosed=["Irreversible sends require a recorded explicit human approval."],
        )
        raise error
    from machina.permissions import store as permissions

    record = await permissions.get_approval(outbox["approval_id"])
    if record is None:
        raise ChannelUnavailable("approval_unavailable", status_code=503)
    if str(record.get("digest") or "") != str(outbox["approval_digest"]):
        raise await _deny(
            channel,
            "channel.outbound.send",
            "approval_digest_mismatch",
            status_code=409,
            payload={"outboxId": str(outbox["id"]), "sent": False},
        )
    if record.get("status") != "approved":
        if record.get("status") in ("denied", "cancelled", "expired"):
            raw_status = str(record.get("status"))
            mapped = "denied" if raw_status in ("denied", "expired") else "cancelled"
            updated = await store.mark_outbox_denied(
                outbox["id"], status=mapped, error=f"approval_{raw_status}"
            )
            document = await _emit(
                channel,
                "channel.outbound.send",
                outcome=mapped,
                approval_id=outbox["approval_id"],
                approval_digest=outbox["approval_digest"],
                payload={
                    "outboxId": str(outbox["id"]),
                    "reason": f"approval_{raw_status}",
                    "sent": False,
                },
                limits_disclosed=["Approval was not valid at execution time; nothing was sent."],
            )
            return {
                "sent": False,
                "status": mapped,
                "reason": f"approval_{raw_status}",
                "outbox": store.outbox_view(updated or outbox),
                "receiptId": document["payload"]["receiptId"],
            }
        if record.get("status") == "claimed":
            # Someone claimed execution earlier and the outbox never advanced
            # to a terminal state: mark unknown, never resend.
            latest = await store.get_outbox(outbox["id"]) or outbox
            if latest["status"] == "approved":
                document = await _emit(
                    channel,
                    "channel.outbound.send",
                    outcome="unknown",
                    approval_id=outbox["approval_id"],
                    approval_digest=outbox["approval_digest"],
                    payload={
                        "outboxId": str(outbox["id"]),
                        "reason": "approval_claimed_without_execution",
                        "sent": False,
                        "unknown": True,
                    },
                    limits_disclosed=[
                        "The one-shot approval was already claimed without a recorded outbox outcome; the send is marked unknown and never retried automatically."
                    ],
                )
                updated = await store.transition_outbox(
                    outbox["id"],
                    expected_statuses=["approved"],
                    status="unknown",
                    error="outcome_unknown:approval_claimed_without_execution",
                    finished=True,
                    receipt_id=document["payload"]["receiptId"],
                )
                with contextlib.suppress(Exception):
                    await permissions.complete_execution(outbox["approval_id"], "failed")
                return {
                    "sent": False,
                    "status": "unknown",
                    "unknown": True,
                    "reason": "approval_claimed_without_execution",
                    "outbox": store.outbox_view(updated or latest),
                    "receiptId": document["payload"]["receiptId"],
                }
            await reconcile_outbox(only_ids=[str(outbox["id"])])
            latest = await store.get_outbox(outbox["id"]) or outbox
            return {
                "sent": False,
                "status": latest["status"],
                "unknown": latest["status"] == "unknown",
                "outbox": store.outbox_view(latest),
            }
        return {
            "sent": False,
            "status": "pending_approval",
            "approvalRequired": True,
            "outbox": store.outbox_view(outbox),
        }
    if record.get("status") == "approved" and not permissions.approval_live(record):
        updated = await store.mark_outbox_denied(
            outbox["id"], status="denied", error="approval_expired"
        )
        document = await _emit(
            channel,
            "channel.outbound.send",
            outcome="denied",
            approval_id=outbox["approval_id"],
            approval_digest=outbox["approval_digest"],
            payload={
                "outboxId": str(outbox["id"]),
                "reason": "approval_expired",
                "sent": False,
                "expired": True,
            },
            limits_disclosed=[
                "Approval expired before execution; nothing was sent and a fresh approval is required."
            ],
        )
        return {
            "sent": False,
            "status": "denied",
            "reason": "approval_expired",
            "expired": True,
            "outbox": store.outbox_view(updated or outbox),
            "receiptId": document["payload"]["receiptId"],
        }
    # Load the message from the vault before claiming the approval.
    try:
        stored = _new_vault().get(outbox["body_ref"])
    except vault.VaultError as error:
        failure = await _deny(
            channel,
            "channel.outbound.send",
            f"vault_unavailable:{vault.vault_failure(error)}",
            status_code=503,
            payload={"outboxId": str(outbox["id"]), "sent": False},
            limits_disclosed=[
                "Outbound body could not be opened from the encrypted vault; approval was not claimed and nothing was sent."
            ],
        )
        raise ChannelUnavailable(failure.reason, status_code=503) from error
    value = stored.get("value") if isinstance(stored, dict) else None
    if not isinstance(value, dict) or not isinstance(value.get("body"), str):
        raise ChannelUnavailable("outbox_body_missing", status_code=503)
    body = value["body"]
    subject = str(value.get("subject") or "")
    recipient = str(outbox.get("recipient") or "")
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    if body_hash != outbox["body_hash"]:
        raise await _deny(
            channel,
            "channel.outbound.send",
            "body_hash_mismatch",
            status_code=409,
            payload={"outboxId": str(outbox["id"]), "sent": False},
        )
    # Resolve the configured transport (including vault credentials) before
    # the budget gate or approval claim: a missing/invalid transport fails
    # closed without consuming the one-shot approval or charging the budget.
    try:
        selected_transport = adapters.transport_for(channel, override=transport)
    except (ChannelUnavailable, ValueError) as error:
        failure_reason = (
            error.reason if isinstance(error, ChannelUnavailable) else "invalid_transport_config"
        )
        failure = await _deny(
            channel,
            "channel.outbound.send",
            failure_reason,
            status_code=503,
            payload={
                "outboxId": str(outbox["id"]),
                "sent": False,
                "approvalId": outbox["approval_id"],
            },
            limits_disclosed=[
                "Configured transport is unavailable or invalid; the approval stays unclaimed and nothing was sent."
            ],
        )
        raise ChannelUnavailable(failure.reason, status_code=503) from error
    # Durable budget/cooldown/pause/vault gate before claiming the approval.
    try:
        admission = await budgets.reserve(
            "channel",
            action_key=f"channel.send:{channel['id']}",
            tokens=0,
            cost_micros=0,
            actions=1,
            storage_bytes=len(body.encode("utf-8")),
            cooldown_seconds=int(channel["cooldown_seconds"]),
            profile_key=PROFILE_KEY,
            require_unpaused=True,
            require_vault=True,
            now=now,
        )
    except budgets.BudgetUnavailable:
        raise ChannelUnavailable("budget_store_unavailable", status_code=503) from None
    if not admission.get("allowed"):
        reason = str(admission.get("reason") or "budget_denied")
        error = await _deny(
            channel,
            "channel.outbound.send",
            reason,
            status_code=403,
            budget_snapshot=admission.get("snapshot"),
            payload={
                "outboxId": str(outbox["id"]),
                "sent": False,
                "approvalId": outbox["approval_id"],
            },
            limits_disclosed=[
                f"Resident budget/cooldown/pause/vault gate denied the send: {reason}. Approval stays unclaimed."
            ],
        )
        raise error
    reservation_id = admission.get("reservationId")
    snapshot = admission.get("snapshot")
    send_limits = [
        "Irreversible outbound send executed at most once under an explicit human approval claim bound to the exact digest.",
        "Transport outcome is recorded honestly: sent, failed, or unknown; unknown outcomes are never retried automatically.",
    ]
    # Atomically claim the one-shot approval; only the claim winner may send.
    claimed = await permissions.claim_execution(
        outbox["approval_id"],
        digest=outbox["approval_digest"],
        session_id=str(record.get("session_id") or ""),
        agent_id=str(record.get("agent_id") or ""),
    )
    if not claimed:
        # Lost race or approval expired/consumed. Refund the reservation only
        # if no concurrent sender claimed it; otherwise leave it counted.
        latest = await store.get_outbox(outbox["id"]) or outbox
        if latest["status"] != "sending":
            with contextlib.suppress(Exception):
                await budgets.release(reservation_id)
        if latest["status"] == "sending":
            return {
                "sent": False,
                "status": "sending",
                "inProgress": True,
                "outbox": store.outbox_view(latest),
            }
        if latest["status"] in ("sent", "failed", "unknown"):
            return {
                "sent": False,
                "already": True,
                "status": latest["status"],
                "outbox": store.outbox_view(latest),
            }
        fresh_record = await permissions.get_approval(outbox["approval_id"])
        if latest["status"] == "approved" and fresh_record is not None:
            if fresh_record.get("status") == "approved" and not permissions.approval_live(
                fresh_record
            ):
                document = await _emit(
                    channel,
                    "channel.outbound.send",
                    outcome="denied",
                    approval_id=outbox["approval_id"],
                    approval_digest=outbox["approval_digest"],
                    budget_snapshot=snapshot,
                    payload={
                        "outboxId": str(outbox["id"]),
                        "reason": "approval_expired",
                        "sent": False,
                        "expired": True,
                    },
                    limits_disclosed=[
                        "Approval expired before the execution claim; nothing was sent and a fresh approval is required."
                    ],
                )
                updated = await store.mark_outbox_denied(
                    outbox["id"], status="denied", error="approval_expired"
                )
                with contextlib.suppress(Exception):
                    await budgets.release(reservation_id)
                return {
                    "sent": False,
                    "status": "denied",
                    "reason": "approval_expired",
                    "expired": True,
                    "outbox": store.outbox_view(updated or latest),
                    "receiptId": document["payload"]["receiptId"],
                }
            if fresh_record.get("status") == "claimed":
                document = await _emit(
                    channel,
                    "channel.outbound.send",
                    outcome="unknown",
                    approval_id=outbox["approval_id"],
                    approval_digest=outbox["approval_digest"],
                    budget_snapshot=snapshot,
                    payload={
                        "outboxId": str(outbox["id"]),
                        "reason": "approval_claimed_without_execution",
                        "sent": False,
                        "unknown": True,
                    },
                    limits_disclosed=[
                        *send_limits,
                        "The one-shot approval was claimed by another attempt; this outbox is marked unknown and never resent automatically.",
                    ],
                )
                updated = await store.transition_outbox(
                    outbox["id"],
                    expected_statuses=["approved"],
                    status="unknown",
                    error="outcome_unknown:approval_claimed_without_execution",
                    finished=True,
                    receipt_id=document["payload"]["receiptId"],
                )
                with contextlib.suppress(Exception):
                    await permissions.complete_execution(outbox["approval_id"], "failed")
                return {
                    "sent": False,
                    "status": "unknown",
                    "unknown": True,
                    "reason": "approval_claimed_without_execution",
                    "outbox": store.outbox_view(updated or latest),
                    "receiptId": document["payload"]["receiptId"],
                }
        error = await _deny(
            channel,
            "channel.outbound.send",
            "approval_already_claimed",
            status_code=409,
            budget_snapshot=snapshot,
            payload={"outboxId": str(outbox["id"]), "sent": False},
            limits_disclosed=["One-shot approval was already claimed; no second send occurs."],
        )
        raise error
    sending = await store.transition_outbox(
        outbox["id"], expected_statuses=["approved"], status="sending"
    )
    if sending is None:
        # Approval is claimed but the outbox moved concurrently; reconcile.
        await reconcile_outbox(only_ids=[str(outbox["id"])])
        latest = await store.get_outbox(outbox["id"]) or outbox
        return {"sent": False, "status": latest["status"], "outbox": store.outbox_view(latest)}
    adapter = adapters.adapter_for(channel["kind"])
    idempotency_key = str(outbox["idempotency_key"])
    envelope = adapter.format_outbound(
        OutboundMessage(
            channel_id=channel["id"],
            channel_kind=channel["kind"],
            recipient=recipient,
            body=body,
            subject=subject,
            sender=str((channel.get("config") or {}).get("address") or ""),
            idempotency_key=idempotency_key,
        )
    )
    transport_mode = _transport_mode(channel)
    try:
        delivery = selected_transport.send(
            channel["kind"], envelope, idempotency_key=idempotency_key
        )
        transport_id = str((delivery or {}).get("transportId") or "")
    except adapters.TransportRejected as error:
        failure_reason = error.reason
        with contextlib.suppress(Exception):
            await permissions.complete_execution(outbox["approval_id"], "failed")
        with contextlib.suppress(Exception):
            await budgets.settle(reservation_id, actual_storage_bytes=0)
        document = await _emit(
            channel,
            "channel.outbound.send",
            outcome="failed",
            session_id=str(record.get("session_id") or "") or None,
            approval_id=outbox["approval_id"],
            approval_digest=outbox["approval_digest"],
            budget_snapshot=snapshot,
            payload={
                "outboxId": str(outbox["id"]),
                "recipientDigest": _hash_text(recipient)[:24],
                "bodyHash": body_hash,
                "sent": False,
                "transport": transport_mode,
                "reason": failure_reason,
                "errorType": type(error).__name__,
            },
            limits_disclosed=[
                *send_limits,
                "Transport definitively rejected the message before delivery; provider responses are mapped to fixed reasons and never include credentials or body content.",
            ],
        )
        updated = await store.transition_outbox(
            outbox["id"],
            expected_statuses=["sending"],
            status="failed",
            error=f"transport_rejected:{failure_reason}"[:200],
            finished=True,
            receipt_id=document["payload"]["receiptId"],
        )
        return {
            "sent": False,
            "status": "failed",
            "error": "transport_rejected",
            "reason": failure_reason,
            "receiptId": document["payload"]["receiptId"],
            "outbox": store.outbox_view(updated or sending),
        }
    except adapters.TransportUncertain as error:
        failure_reason = error.reason
        with contextlib.suppress(Exception):
            await permissions.complete_execution(outbox["approval_id"], "failed")
        with contextlib.suppress(Exception):
            await budgets.settle(reservation_id)
        document = await _emit(
            channel,
            "channel.outbound.send",
            outcome="unknown",
            session_id=str(record.get("session_id") or "") or None,
            approval_id=outbox["approval_id"],
            approval_digest=outbox["approval_digest"],
            budget_snapshot=snapshot,
            payload={
                "outboxId": str(outbox["id"]),
                "recipientDigest": _hash_text(recipient)[:24],
                "bodyHash": body_hash,
                "sent": False,
                "transport": transport_mode,
                "reason": failure_reason,
                "errorType": type(error).__name__,
            },
            limits_disclosed=[
                *send_limits,
                "Transport outcome is unknown (timeout or ambiguous failure); the send is not retried automatically. Check the destination before creating a new approval.",
            ],
        )
        updated = await store.transition_outbox(
            outbox["id"],
            expected_statuses=["sending"],
            status="unknown",
            error=f"outcome_unknown:{failure_reason}"[:200],
            finished=True,
            receipt_id=document["payload"]["receiptId"],
        )
        return {
            "sent": False,
            "status": "unknown",
            "unknown": True,
            "reason": failure_reason,
            "errorType": type(error).__name__,
            "receiptId": document["payload"]["receiptId"],
            "outbox": store.outbox_view(updated or sending),
        }
    except Exception as error:
        # Delivery outcome unknown: never auto-retry. Never include exception
        # text (it could contain provider URLs or secrets).
        with contextlib.suppress(Exception):
            await permissions.complete_execution(outbox["approval_id"], "failed")
        with contextlib.suppress(Exception):
            await budgets.settle(reservation_id)
        document = await _emit(
            channel,
            "channel.outbound.send",
            outcome="unknown",
            session_id=str(record.get("session_id") or "") or None,
            approval_id=outbox["approval_id"],
            approval_digest=outbox["approval_digest"],
            budget_snapshot=snapshot,
            payload={
                "outboxId": str(outbox["id"]),
                "recipientDigest": _hash_text(recipient)[:24],
                "bodyHash": body_hash,
                "sent": False,
                "transport": transport_mode,
                "reason": "transport_error",
                "errorType": type(error).__name__,
            },
            limits_disclosed=[
                *send_limits,
                "Transport outcome is unknown; the send is not retried automatically. Check the destination before creating a new approval.",
            ],
        )
        updated = await store.transition_outbox(
            outbox["id"],
            expected_statuses=["sending"],
            status="unknown",
            error=f"outcome_unknown:{type(error).__name__}"[:200],
            finished=True,
            receipt_id=document["payload"]["receiptId"],
        )
        return {
            "sent": False,
            "status": "unknown",
            "unknown": True,
            "reason": "transport_error",
            "errorType": type(error).__name__,
            "receiptId": document["payload"]["receiptId"],
            "outbox": store.outbox_view(updated or sending),
        }
    permissions_ok = await permissions.complete_execution(outbox["approval_id"], "completed")
    await budgets.settle(reservation_id)
    if transport_mode == "local":
        delivery_limit = "Local spool transport records the exact envelope on disk; external delivery beyond that boundary is not attested."
    else:
        delivery_limit = f"Transport '{transport_mode}' returned a definite acceptance response; provider delivery, rendering, or later changes beyond that response are not attested."
    document = await _emit(
        channel,
        "channel.outbound.send",
        outcome="sent",
        session_id=str(record.get("session_id") or "") or None,
        approval_id=outbox["approval_id"],
        approval_digest=outbox["approval_digest"],
        budget_snapshot=snapshot,
        artifact_hash=body_hash,
        artifact_size=len(body.encode("utf-8")),
        payload={
            "outboxId": str(outbox["id"]),
            "recipientDigest": _hash_text(recipient)[:24],
            "bodyHash": body_hash,
            "bodyBytes": len(body.encode("utf-8")),
            "transportId": transport_id,
            "idempotencyKey": idempotency_key,
            "approvedBy": approved_by,
            "transport": transport_mode,
            "sent": True,
            "approvalCompletionRecorded": bool(permissions_ok),
        },
        limits_disclosed=[*send_limits, delivery_limit],
    )
    updated = await store.transition_outbox(
        outbox["id"],
        expected_statuses=["sending"],
        status="sent",
        transport_id=transport_id,
        finished=True,
        receipt_id=document["payload"]["receiptId"],
    )
    return {
        "sent": True,
        "status": "sent",
        "transportId": transport_id,
        "receiptId": document["payload"]["receiptId"],
        "outbox": store.outbox_view(updated or sending),
    }


async def record_external_approval_decision(
    request_id: str, verdict: str, *, principal: str
) -> dict[str, Any] | None:
    """Attach a human approval already resolved through the shared approval service.

    Operator HTTP/mobile approval surfaces resolve the underlying
    ``permission_approvals`` row via ``ApprovalService``. For an outbound
    channel send that decision must still be reflected on the outbox with the
    human principal recorded, or execution stays fail-closed. Non-human
    principals are ignored (the outbox remains pending and unsendable).
    """
    outbox = await store.get_outbox_by_approval(request_id)
    if outbox is None:
        return None
    if verdict not in ("approved", "denied", "cancelled", "expired"):
        return store.outbox_view(outbox)
    if outbox["status"] != "pending_approval":
        return store.outbox_view(outbox)
    channel = _row_channel(await store.get_channel(outbox["channel_id"]) or {})
    if not channel:
        return store.outbox_view(outbox)
    if not policy.human_approval_principal_ok(principal, channel_id=channel["id"]):
        return store.outbox_view(outbox)
    if verdict == "approved":
        updated = await store.mark_outbox_approved(outbox["id"], approved_by=principal)
    else:
        mapped = "denied" if verdict in ("denied", "expired") else "cancelled"
        updated = await store.mark_outbox_denied(outbox["id"], status=mapped)
    if updated is None:
        return store.outbox_view(await store.get_outbox(outbox["id"]) or outbox)
    document = await _emit(
        channel,
        "channel.outbound.approve",
        outcome="approved" if verdict == "approved" else "denied_approval",
        approval_id=request_id,
        approval_digest=str(outbox["approval_digest"]),
        payload={
            "outboxId": str(outbox["id"]),
            "verdict": verdict,
            "resolvedBy": principal,
            "executionState": "not_sent",
            "via": "shared_approval_service",
        },
        limits_disclosed=[
            "Approval permits at most one execution claim bound to this exact digest; approval alone performs no send."
        ],
    )
    return {**store.outbox_view(updated), "receiptId": document["payload"]["receiptId"]}


async def reconcile_outbox(
    *, only_ids: list[str] | None = None, stale_seconds: int = DEFAULT_OUTBOX_STALE_SECONDS
) -> dict[str, Any]:
    """Mark stale ``sending`` outbox rows as unknown (never resend)."""
    from machina.permissions import store as permissions

    db = None
    try:
        from machina.resident.channels import store as channel_store

        db = channel_store._database()
    except Exception:
        db = None
    if db is None or not getattr(db, "connected", True):
        raise ChannelUnavailable("channel_store_unavailable", status_code=503)
    ids = [uuid.UUID(str(item)) for item in (only_ids or []) if str(item)]
    async with db.acquire() as conn:
        if ids:
            rows = await conn.fetch(
                "SELECT * FROM resident_channel_outbox WHERE status='sending' AND id = ANY($1::uuid[])",
                ids,
            )
        else:
            rows = await conn.fetch(
                "SELECT * FROM resident_channel_outbox WHERE status='sending' "
                "AND updated_at <= now() - make_interval(secs => $1)",
                max(1, int(stale_seconds)),
            )
    reconciled = []
    for row in rows:
        item = dict(row)
        channel = _row_channel(await store.get_channel(item["channel_id"]) or {})
        updated = await store.transition_outbox(
            item["id"],
            expected_statuses=["sending"],
            status="unknown",
            error="outcome_unknown:stale_or_crashed_send",
            finished=True,
        )
        if updated is None:
            continue
        with contextlib.suppress(Exception):
            await permissions.complete_execution(item["approval_id"], "failed")
        if channel:
            document = await _emit(
                channel,
                "channel.outbound.reconcile",
                outcome="unknown",
                approval_id=item["approval_id"],
                approval_digest=item["approval_digest"],
                payload={
                    "outboxId": str(item["id"]),
                    "bodyHash": item["body_hash"],
                    "sent": False,
                    "reason": "stale_or_crashed_send",
                },
                limits_disclosed=[
                    "Send was claimed but did not reach a recorded outcome (crash or timeout); it is marked unknown and never retried automatically."
                ],
            )
            with contextlib.suppress(Exception):
                await store.transition_outbox(
                    item["id"],
                    expected_statuses=["unknown"],
                    status="unknown",
                    receipt_id=document["payload"]["receiptId"],
                )
        reconciled.append(store.outbox_view(updated))
    return {"reconciled": reconciled, "count": len(reconciled)}


async def list_outbox_status(*, reconcile: bool = True) -> dict[str, Any]:
    """Redacted outbox rows for operator/device surfaces with execution state.

    Stale ``sending`` rows are reconciled to ``unknown`` first (never resent).
    No message body, recipient address, or transport credential is returned.
    """
    if reconcile:
        with contextlib.suppress(Exception):
            await reconcile_outbox()
    from machina.permissions import store as permissions

    rows = await store.list_outbox(limit=50)
    channels = {str(item["id"]): _row_channel(item) for item in await store.list_channels()}
    items: list[dict[str, Any]] = []
    for row in rows:
        channel_id = str(row.get("channel_id") or "")
        channel = channels.get(channel_id, {})
        view = store.outbox_view(row)
        approved_by = str(row.get("approved_by") or "")
        can_execute = (
            row.get("status") == "approved"
            and bool(channel)
            and channel.get("status") == "active"
            and policy.human_approval_principal_ok(approved_by, channel_id=channel_id)
        )
        approval_expired = False
        approval_status = ""
        if row.get("status") == "approved":
            record = await permissions.get_approval(str(row["approval_id"]))
            approval_status = str((record or {}).get("status") or "missing")
            if record is None or approval_status != "approved":
                can_execute = False
            elif not permissions.approval_live(record):
                approval_expired = True
                can_execute = False
        channel_config = channel.get("config") if isinstance(channel.get("config"), dict) else {}
        view.update(
            {
                "channelName": str(channel.get("name") or ""),
                "channelKind": str(channel.get("kind") or ""),
                "channelStatus": str(channel.get("status") or ""),
                "transport": str(
                    channel_config.get("transport") or policy.DEFAULT_CHANNEL_TRANSPORT
                ),
                "transportConfigured": bool(channel_config.get("transportRef")),
                "canExecute": can_execute,
                "approvalExpired": approval_expired,
                "approvalStatus": approval_status,
            }
        )
        items.append(view)
    return {"outbox": items, "count": len(items)}
