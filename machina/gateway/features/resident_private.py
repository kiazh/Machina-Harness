"""Local operator RPCs for Maki's private boundaries.

Covers receipts (list/export/verify), the encrypted local vault (status/init/
export/delete/retention/rotate), daily budget envelopes, pairing-gated channels
(status/create/pair/revoke/outbox/approve/execute), and local voice
(status/settings/speak). Every handler is local-transport only (stdio terminal
or authenticated notch); paired devices reach only the narrow mobile facade.
Channel senders can never reach these methods.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from machina.gateway.errors import INVALID_PARAMS, RpcError
from machina.gateway.features._common import _require_local_transport

if TYPE_CHECKING:
    from machina.gateway.server import Gateway


def _int_param(params: dict[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = params.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise RpcError(INVALID_PARAMS, f"{key} must be an integer in {minimum}..{maximum}")
    return value


def _bool_param(params: dict[str, Any], key: str, default: bool = False) -> bool:
    value = params.get(key, default)
    if type(value) is not bool:
        raise RpcError(INVALID_PARAMS, f"{key} must be a boolean")
    return value


def _str_param(
    params: dict[str, Any],
    key: str,
    *,
    required: bool = True,
    max_len: int = 2_000,
    default: str = "",
) -> str:
    value = params.get(key, None if required else default)
    if value is None:
        if required:
            raise RpcError(INVALID_PARAMS, f"{key} is required")
        return default
    if not isinstance(value, str):
        raise RpcError(INVALID_PARAMS, f"{key} must be a string")
    if len(value) > max_len:
        raise RpcError(INVALID_PARAMS, f"{key} is too long (max {max_len})")
    if required and not value.strip():
        raise RpcError(INVALID_PARAMS, f"{key} must be non-empty")
    return value


# ─── Receipts ───────────────────────────────────────────────────────────────


async def resident_receipt_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.receipt.list")
    gw.require_db()
    from machina.resident import receipts

    limit = _int_param(params, "limit", 50, 1, 200)
    after_seq = params.get("afterSeq", 0)
    if type(after_seq) is not int or after_seq < 0:
        raise RpcError(INVALID_PARAMS, "afterSeq must be a non-negative integer")
    kind = _str_param(params, "kind", required=False, max_len=40) or None
    if kind is not None and kind not in receipts.RECEIPT_KINDS:
        raise RpcError(INVALID_PARAMS, "unknown receipt kind")
    action = _str_param(params, "action", required=False, max_len=120) or None
    documents = await receipts.list_receipts(
        kind=kind, action=action, limit=limit, after_seq=after_seq, summaries=True
    )
    return {
        "receipts": documents,
        "count": await receipts.count_receipts(),
        "redactedByDefault": True,
    }


async def resident_receipt_export(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.receipt.export")
    gw.require_db()
    from machina.resident import receipts

    limit = params.get("limit")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 10_000):
        raise RpcError(INVALID_PARAMS, "limit must be an integer in 1..10000")
    bundle = await receipts.export_bundle(limit=limit)
    return {
        "bundle": bundle,
        "verification": receipts.verify_bundle(bundle),
        "format": receipts.BUNDLE_FORMAT,
    }


async def resident_receipt_verify(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.receipt.verify")
    from machina.resident import receipts

    bundle = params.get("bundle")
    if bundle is not None:
        if not isinstance(bundle, dict):
            raise RpcError(INVALID_PARAMS, "bundle must be an object")
        return receipts.verify_bundle(bundle)
    gw.require_db()
    return await receipts.verify_stored_chain()


# ─── Vault ──────────────────────────────────────────────────────────────────


async def resident_vault_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.vault.status")
    from machina.resident import vault

    return vault.Vault().status()


async def resident_vault_init(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.vault.init")
    from machina.resident import receipts, vault

    result = vault.Vault().init()
    if gw is not None and getattr(gw, "db_connected", lambda: True)():
        try:
            await receipts.emit(
                "vault",
                "vault.init",
                outcome="ready",
                payload={"created": bool(result.get("created")), "encryption": vault.CIPHER},
                provenance={"surface": "vault"},
            )
        except Exception:
            pass
    return {"vault": vault.Vault().status(), "created": bool(result.get("created"))}


async def resident_vault_export(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.vault.export")
    if not _bool_param(params, "confirm", False):
        raise RpcError(INVALID_PARAMS, "confirm: true is required to export decrypted private data")
    ids = params.get("ids")
    if ids is not None and (
        not isinstance(ids, list)
        or len(ids) > 500
        or not all(isinstance(item, str) for item in ids)
    ):
        raise RpcError(INVALID_PARAMS, "ids must be a bounded list of strings")
    from machina.resident import receipts, vault

    try:
        handle = vault.Vault()
        exported = handle.export(ids=ids)
    except vault.VaultError as error:
        raise RpcError(INVALID_PARAMS, f"vault unavailable: {vault.vault_failure(error)}") from None
    await receipts.emit(
        "vault",
        "vault.export",
        outcome="exported",
        payload={
            "itemCount": exported["itemCount"],
            "kinds": sorted({item["record"]["kind"] for item in exported["items"]}),
        },
        limits_disclosed=[
            "Export returns decrypted private items to the local operator only and is recorded as a receipt without item values."
        ],
        provenance={"surface": "vault"},
    )
    return {"export": exported}


async def resident_vault_delete(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.vault.delete")
    if not _bool_param(params, "confirm", False):
        raise RpcError(INVALID_PARAMS, "confirm: true is required to delete vault data")
    from machina.resident import receipts, vault

    handle = vault.Vault()
    delete_all = _bool_param(params, "all", False)
    ids = params.get("ids")
    if delete_all and ids is not None:
        raise RpcError(INVALID_PARAMS, "pass either all: true or ids, not both")
    if not delete_all:
        if (
            not isinstance(ids, list)
            or not ids
            or len(ids) > 500
            or not all(isinstance(item, str) and item for item in ids)
        ):
            raise RpcError(INVALID_PARAMS, "ids must be a non-empty bounded list of strings")
    try:
        if delete_all:
            result = handle.nuke(confirm=True)
            payload: dict[str, Any] = {"all": True, "removedItems": result["removedItems"]}
        else:
            removed = handle.delete_many(ids)
            payload = {"all": False, "removedItems": len(removed), "removedIds": removed[:100]}
    except (vault.VaultError, ValueError) as error:
        reason = vault.vault_failure(error) if isinstance(error, vault.VaultError) else str(error)
        raise RpcError(INVALID_PARAMS, f"vault delete refused: {reason}") from None
    await receipts.emit(
        "vault",
        "vault.delete",
        outcome="deleted",
        payload=payload,
        limits_disclosed=[
            "Deletion removes vault item files and index entries atomically; receipts record only counts/ids."
        ],
        provenance={"surface": "vault"},
    )
    return {"deleted": True, **payload, "vault": handle.status()}


async def resident_vault_retention(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.vault.retention")
    from machina.resident import receipts, vault

    kwargs: dict[str, int] = {}
    for key, target in (("days", "days"), ("maxItems", "max_items"), ("maxBytes", "max_bytes")):
        if key in params:
            value = params[key]
            if type(value) is not int:
                raise RpcError(INVALID_PARAMS, f"{key} must be an integer")
            kwargs[target] = value
    try:
        handle = vault.Vault()
        retention = handle.configure_retention(**kwargs)
        purged = handle.purge_expired()
    except (vault.VaultError, ValueError) as error:
        raise RpcError(INVALID_PARAMS, f"vault retention refused: {error}") from None
    await receipts.emit(
        "vault",
        "vault.retention",
        outcome="updated",
        payload={"retention": retention, "purgedExpired": len(purged)},
        provenance={"surface": "vault"},
    )
    return {"retention": retention, "purgedExpired": len(purged), "vault": handle.status()}


async def resident_vault_rotate(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.vault.rotate")
    if not _bool_param(params, "confirm", False):
        raise RpcError(INVALID_PARAMS, "confirm: true is required to rotate the vault key")
    from machina.resident import receipts, vault

    try:
        result = vault.Vault().rotate_key()
    except vault.VaultError as error:
        raise RpcError(
            INVALID_PARAMS, f"vault rotation refused: {vault.vault_failure(error)}"
        ) from None
    await receipts.emit(
        "vault",
        "vault.rotate",
        outcome="rotated",
        payload={
            "keyId": result["keyId"],
            "reencrypted": result["reencrypted"],
            "prunedKeys": result["prunedKeys"],
        },
        limits_disclosed=[
            "Rotation re-encrypts index and every item with a fresh AES-256-GCM key; old keys are pruned only after every envelope uses the new key."
        ],
        provenance={"surface": "vault"},
    )
    return {**result, "vault": vault.Vault().status()}


# ─── Budgets ────────────────────────────────────────────────────────────────


async def resident_budget_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.budget.status")
    gw.require_db()
    from machina.resident import budgets

    try:
        return {"budget": await budgets.get_status()}
    except budgets.BudgetUnavailable as error:
        raise RpcError(INVALID_PARAMS, f"budget unavailable: {error}") from None


async def resident_budget_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.budget.set")
    gw.require_db()
    from machina.resident import budgets, receipts

    mapping = {
        "dailyTokens": "daily_tokens",
        "dailyCostMicros": "daily_cost_micros",
        "dailyActions": "daily_actions",
        "dailyStorageBytes": "daily_storage_bytes",
        "cooldownSeconds": "cooldown_seconds",
        "enabled": "enabled",
    }
    unknown = sorted(set(params) - set(mapping) - {"token"})
    if unknown:
        raise RpcError(INVALID_PARAMS, f"Unexpected budget field(s): {', '.join(unknown)}")
    kwargs = {target: params[key] for key, target in mapping.items() if key in params}
    if not kwargs:
        raise RpcError(INVALID_PARAMS, "no budget fields to update")
    try:
        limits = await budgets.set_limits(**kwargs)
    except (ValueError, budgets.BudgetUnavailable) as error:
        raise RpcError(INVALID_PARAMS, f"budget update refused: {error}") from None
    status = await budgets.get_status()
    await receipts.emit(
        "budget",
        "budget.set",
        outcome="updated",
        budget_snapshot=status,
        payload={"limits": limits, "operatorSurface": "rpc"},
        limits_disclosed=[
            "Budget envelope changes are operator-only; channel senders, devices, and the resident itself cannot change or widen these limits."
        ],
        provenance={"surface": "budget"},
    )
    return {"budget": status}


# ─── Channels ───────────────────────────────────────────────────────────────


def _channel_error(error: BaseException) -> RpcError:
    from machina.resident.channels.adapters import ChannelDenied, ChannelUnavailable

    if isinstance(error, ChannelDenied):
        return RpcError(INVALID_PARAMS, f"{error.reason}")
    if isinstance(error, ChannelUnavailable):
        return RpcError(INVALID_PARAMS, f"{error.reason}")
    return RpcError(INVALID_PARAMS, str(error))


async def resident_channels_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.list")
    gw.require_db()
    from machina.resident.channels import service

    return {"channels": await service.list_channels()}


async def resident_channels_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.status")
    gw.require_db()
    from machina.resident.channels import service
    from machina.resident.channels.adapters import ChannelDenied

    reference = _str_param(params, "channelId", max_len=128)
    try:
        return await service.channel_status(reference)
    except ChannelDenied as error:
        raise _channel_error(error) from None


async def resident_channels_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.create")
    gw.require_db()
    from machina.resident.channels import service
    from machina.resident.channels.adapters import ChannelUnavailable

    kind = _str_param(params, "kind", max_len=20)
    name = _str_param(params, "name", max_len=64)
    config = params.get("config", {})
    if not isinstance(config, dict):
        raise RpcError(INVALID_PARAMS, "config must be an object")
    limits: dict[str, int] = {}
    for key, target, default, minimum, maximum in (
        ("rateLimitPerMinute", "rate_limit_per_minute", 20, 1, 600),
        ("maxMessageBytes", "max_message_bytes", 4096, 1, 65536),
        ("maxAttachmentBytes", "max_attachment_bytes", 0, 0, 8 * 1024 * 1024),
        ("cooldownSeconds", "cooldown_seconds", 0, 0, 86400),
    ):
        value = params.get(key, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise RpcError(INVALID_PARAMS, f"{key} must be an integer in {minimum}..{maximum}")
        limits[target] = value
    secret = params.get("secret")
    if secret is not None and not isinstance(secret, str):
        raise RpcError(INVALID_PARAMS, "secret must be a string")
    transport_credentials = params.get("transportCredentials")
    if transport_credentials is not None and not isinstance(transport_credentials, dict):
        raise RpcError(INVALID_PARAMS, "transportCredentials must be an object")
    try:
        return await service.create_channel(
            kind,
            name,
            config=config,
            secret=secret,
            transport_credentials=transport_credentials,
            **limits,
        )
    except ChannelUnavailable as error:
        raise _channel_error(error) from None
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None


async def resident_channels_transport_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Operator-only transport selection; secrets are sealed in the encrypted vault."""
    _require_local_transport(gw, "resident.channels.transport.set")
    gw.require_db()
    from machina.resident.channels import service

    channel_id = _str_param(params, "channelId", max_len=128)
    transport = _str_param(params, "transport", max_len=32)
    options = params.get("options", {})
    if options is not None and not isinstance(options, dict):
        raise RpcError(INVALID_PARAMS, "options must be an object")
    credentials = params.get("credentials")
    if credentials is not None and not isinstance(credentials, dict):
        raise RpcError(INVALID_PARAMS, "credentials must be an object")
    try:
        return await service.configure_transport(
            channel_id,
            transport,
            options=options or {},
            credentials=credentials,
        )
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_revoke(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.revoke")
    gw.require_db()
    from machina.resident.channels import service

    try:
        return await service.revoke_channel(_str_param(params, "channelId", max_len=128))
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_pause(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.pause")
    gw.require_db()
    from machina.resident.channels import service

    try:
        return await service.set_channel_paused(
            _str_param(params, "channelId", max_len=128), _bool_param(params, "paused", True)
        )
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_pairing_create(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.pairing.create")
    gw.require_db()
    from machina.resident.channels import service

    scopes = params.get("scopes", ["read"])
    try:
        return await service.create_pairing(
            _str_param(params, "channelId", max_len=128),
            _str_param(params, "sender", max_len=254),
            scopes,
            ttl_minutes=params.get("ttlMinutes", 10),
            label=_str_param(params, "label", required=False, max_len=80),
            max_uses=params.get("maxUses", 1),
        )
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_pairing_revoke(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.pairing.revoke")
    gw.require_db()
    from machina.resident.channels import service

    try:
        return await service.revoke_pairing(_str_param(params, "pairingId", max_len=64))
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_sender_revoke(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.sender.revoke")
    gw.require_db()
    from machina.resident.channels import service

    try:
        return await service.revoke_sender(
            _str_param(params, "channelId", max_len=128), _str_param(params, "sender", max_len=254)
        )
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_outbox_request(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.outbox.request")
    gw.require_db()
    from machina.resident.channels import service

    try:
        return await service.request_outbound(
            _str_param(params, "channelId", max_len=128),
            _str_param(params, "recipient", max_len=254),
            _str_param(params, "body", max_len=65_536),
            subject=_str_param(params, "subject", required=False, max_len=200),
            idempotency_key=_str_param(params, "idempotencyKey", required=False, max_len=120),
            requested_by="operator",
        )
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_outbox_resolve(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.outbox.resolve")
    gw.require_db()
    from machina.resident.channels import service

    identifier = _str_param(params, "outboxId", required=False, max_len=128) or _str_param(
        params, "requestId", max_len=128
    )
    verdict = _str_param(params, "verdict", max_len=16).lower()
    if verdict not in ("approved", "denied"):
        raise RpcError(INVALID_PARAMS, "verdict must be approved or denied")
    principal = "tui"
    try:
        digest_expected = params.get("expectedDigest")
        if digest_expected is not None and not isinstance(digest_expected, str):
            raise RpcError(INVALID_PARAMS, "expectedDigest must be a string")
        return await service.resolve_outbound_approval(
            identifier, verdict, principal=principal, digest_expected=digest_expected
        )
    except ValueError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_outbox_execute(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.outbox.execute")
    gw.require_db()
    from machina.resident.channels import service

    try:
        return await service.execute_outbound(_str_param(params, "outboxId", max_len=64))
    except Exception as error:
        raise _channel_error(error) from None


async def resident_channels_reconcile(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.channels.reconcile")
    gw.require_db()
    from machina.resident.channels import service

    return await service.reconcile_outbox()


# ─── Voice ──────────────────────────────────────────────────────────────────


async def resident_voice_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.voice.status")
    from machina.resident import voice

    report = params.get("clientReport")
    if report is not None and not isinstance(report, dict):
        raise RpcError(INVALID_PARAMS, "clientReport must be an object")
    return await voice.status(client_report=report)


async def resident_voice_set(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.voice.set")
    gw.require_db()
    from machina.resident import voice

    update = params.get("settings", params)
    if not isinstance(update, dict):
        raise RpcError(INVALID_PARAMS, "settings must be an object")
    update = {key: value for key, value in update.items() if key != "token"}
    try:
        settings = await voice.set_settings(update)
    except voice.VoiceError as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None
    return {"settings": settings, "voice": await voice.status()}


async def resident_voice_speak(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    _require_local_transport(gw, "resident.voice.speak")
    from machina.resident import voice

    text = _str_param(params, "text", max_len=voice.MAX_SPEAK_CHARS)
    # get_settings reads the durable preference row when the database is
    # connected and falls back to defaults otherwise; no audio is captured.
    settings = await voice.get_settings()
    return await voice.synthesize(text, settings=settings)
