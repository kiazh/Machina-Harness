"""Operator CLI for Maki's verifiable boundaries: receipts, vault, budgets, channels, voice."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import typer

from machina.cli import output
from machina.cli.common import _run

app = typer.Typer(
    name="resident",
    help="Maki private resident: receipts, encrypted vault, budgets, channels, and voice.",
    no_args_is_help=True,
)
receipts_app = typer.Typer(
    help="List, export, and verify tamper-evident resident receipts.", no_args_is_help=True
)
vault_app = typer.Typer(
    help="Inspect and control the encrypted local private data vault.", no_args_is_help=True
)
budget_app = typer.Typer(
    help="Inspect or change the hard daily resident budget envelope.", no_args_is_help=True
)
channels_app = typer.Typer(
    help="Pairing-gated Email/Slack/Telegram/webhook channels.", no_args_is_help=True
)
voice_app = typer.Typer(
    help="Local voice capabilities, preferences, and TTS.", no_args_is_help=True
)
app.add_typer(receipts_app, name="receipts")
app.add_typer(vault_app, name="vault")
app.add_typer(budget_app, name="budget")
app.add_typer(channels_app, name="channels")
app.add_typer(voice_app, name="voice")


def _echo(payload: Any) -> None:
    typer.echo(json.dumps(payload, indent=2, sort_keys=True, default=str, ensure_ascii=False))


async def _with_db(coro_factory):
    from machina.cli.common import _db_connected
    from machina.db.connection import db

    async with _db_connected():
        await db.initialize_runtime_schema()
        return await coro_factory()


def _fail(error: BaseException) -> None:
    output.error(str(error))
    raise typer.Exit(1)


# ─── Receipts ───────────────────────────────────────────────────────────────


@receipts_app.command("list")
def receipts_list(
    limit: int = typer.Option(20, "--limit", min=1, max=500),
    kind: str | None = typer.Option(None, "--kind"),
    after: int = typer.Option(0, "--after", min=0),
) -> None:
    """List recent redacted receipts (newest first)."""

    async def work():
        from machina.resident import receipts

        rows = await receipts.list_receipts(kind=kind, limit=limit, after_seq=after, summaries=True)
        return {"receipts": rows, "count": await receipts.count_receipts()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@receipts_app.command("export")
def receipts_export(
    out: Path | None = typer.Option(
        None, "--out", help="Write the verified bundle to this private file (0600 on POSIX)."
    ),
    limit: int | None = typer.Option(None, "--limit", min=1, max=10_000),
) -> None:
    """Export a redacted, independently verifiable receipt bundle."""

    async def work():
        from machina.resident import receipts

        bundle = await receipts.export_bundle(limit=limit)
        verification = receipts.verify_bundle(bundle)
        result: dict[str, Any] = {
            "format": receipts.BUNDLE_FORMAT,
            "count": bundle["count"],
            "head": bundle["head"],
            "verification": verification,
        }
        if out is not None:
            written = receipts.export_bundle_to_file(bundle, out)
            result["written"] = written
        else:
            result["bundle"] = bundle
        return result

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@receipts_app.command("verify")
def receipts_verify(
    path: Path | None = typer.Argument(
        None, help="Exported bundle file. Omit to verify the stored chain."
    ),
) -> None:
    """Verify a receipt bundle file or the durable stored chain."""
    from machina.resident import receipts

    if path is not None:
        result = receipts.verify_bundle_file(path)
        if not result.get("valid"):
            typer.echo(json.dumps(result, indent=2, sort_keys=True, default=str))
            raise typer.Exit(1)
        _echo(result)
        return

    async def work():
        return await receipts.verify_stored_chain()

    try:
        result = _run(_with_db(work))
    except Exception as error:
        _fail(error)
    typer.echo(json.dumps(result, indent=2, sort_keys=True, default=str))
    if not result.get("valid"):
        raise typer.Exit(1)


# ─── Vault ──────────────────────────────────────────────────────────────────


@vault_app.command("status")
def vault_status_command() -> None:
    """Show encryption state, key id, item counts, and retention (no secrets)."""
    from machina.resident import vault

    _echo(vault.Vault().status())


@vault_app.command("init")
def vault_init_command() -> None:
    """Create the encrypted vault key and empty index if absent."""

    async def work():
        from machina.resident import vault

        created = vault.Vault().init()
        return {"created": created, "vault": vault.Vault().status()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@vault_app.command("export")
def vault_export_command(
    out: Path | None = typer.Option(
        None, "--out", help="Write decrypted export to this private file (0600 on POSIX)."
    ),
    ids: str | None = typer.Option(None, "--ids", help="Comma-separated item ids (default: all)."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm decrypted export."),
) -> None:
    """Export decrypted vault items to the local operator only."""
    if not confirm:
        output.error("Pass --confirm to export decrypted private data.")
        raise typer.Exit(1)

    async def work():
        from machina.resident import receipts, vault

        handle = vault.Vault()
        selected = [part.strip() for part in ids.split(",") if part.strip()] if ids else None
        if out is not None:
            written = handle.export_to_file(out, ids=selected)
            payload: dict[str, Any] = {"written": written}
        else:
            payload = {"export": handle.export(ids=selected)}
        await receipts.emit(
            "vault",
            "vault.export",
            outcome="exported",
            payload={
                "itemCount": payload.get("written", {}).get(
                    "itemCount", payload.get("export", {}).get("itemCount", 0)
                )
            },
            provenance={"surface": "cli"},
        )
        return payload

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@vault_app.command("delete")
def vault_delete_command(
    all_items: bool = typer.Option(
        False, "--all", help="Delete every item, the index, and the key."
    ),
    ids: str | None = typer.Option(None, "--ids", help="Comma-separated item ids."),
    confirm: bool = typer.Option(False, "--confirm", help="Confirm deletion."),
) -> None:
    """Delete selected vault items or everything (all-or-nothing)."""
    if not confirm:
        output.error("Pass --confirm to delete vault data.")
        raise typer.Exit(1)
    selected = [part.strip() for part in (ids or "").split(",") if part.strip()]
    if not all_items and not selected:
        output.error("Pass --all or --ids.")
        raise typer.Exit(1)

    async def work():
        from machina.resident import receipts, vault

        handle = vault.Vault()
        if all_items:
            result = handle.nuke(confirm=True)
            payload = {"all": True, "removedItems": result["removedItems"]}
        else:
            removed = handle.delete_many(selected)
            payload = {"all": False, "removedItems": len(removed), "removedIds": removed}
        await receipts.emit(
            "vault",
            "vault.delete",
            outcome="deleted",
            payload=payload,
            provenance={"surface": "cli"},
        )
        return {"deleted": True, **payload, "vault": handle.status()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@vault_app.command("retention")
def vault_retention_command(
    days: int | None = typer.Option(None, "--days", min=0, max=3650),
    max_items: int | None = typer.Option(None, "--max-items", min=1, max=1_000_000),
    max_bytes: int | None = typer.Option(None, "--max-bytes", min=1, max=10_737_418_240),
) -> None:
    """Set retention limits and purge expired items."""

    async def work():
        from machina.resident import receipts, vault

        handle = vault.Vault()
        retention = handle.configure_retention(days=days, max_items=max_items, max_bytes=max_bytes)
        purged = handle.purge_expired()
        await receipts.emit(
            "vault",
            "vault.retention",
            outcome="updated",
            payload={"retention": retention, "purgedExpired": len(purged)},
            provenance={"surface": "cli"},
        )
        return {"retention": retention, "purgedExpired": len(purged), "vault": handle.status()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@vault_app.command("rotate")
def vault_rotate_command(
    confirm: bool = typer.Option(
        False, "--confirm", help="Confirm re-encrypting all items with a new key."
    ),
) -> None:
    """Rotate the vault key; every item is re-encrypted without data loss."""
    if not confirm:
        output.error("Pass --confirm to rotate the vault key.")
        raise typer.Exit(1)

    async def work():
        from machina.resident import receipts, vault

        result = vault.Vault().rotate_key()
        await receipts.emit(
            "vault",
            "vault.rotate",
            outcome="rotated",
            payload={key: result[key] for key in ("keyId", "reencrypted", "prunedKeys")},
            provenance={"surface": "cli"},
        )
        return {**result, "vault": vault.Vault().status()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


# ─── Budget ─────────────────────────────────────────────────────────────────


@budget_app.command("status")
def budget_status_command() -> None:
    """Show today's hard budget envelope and usage."""

    async def work():
        from machina.resident import budgets

        return {"budget": await budgets.get_status()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@budget_app.command("set")
def budget_set_command(
    tokens: int | None = typer.Option(None, "--tokens", min=0),
    cost_micros: int | None = typer.Option(None, "--cost-micros", min=0),
    actions: int | None = typer.Option(None, "--actions", min=0),
    storage_bytes: int | None = typer.Option(None, "--storage-bytes", min=0),
    cooldown_seconds: int | None = typer.Option(None, "--cooldown-seconds", min=0, max=86400),
    enabled: bool | None = typer.Option(None, "--enabled/--disabled"),
) -> None:
    """Change the operator-owned daily envelope (never callable from channels)."""

    async def work():
        from machina.resident import budgets, receipts

        limits = await budgets.set_limits(
            daily_tokens=tokens,
            daily_cost_micros=cost_micros,
            daily_actions=actions,
            daily_storage_bytes=storage_bytes,
            cooldown_seconds=cooldown_seconds,
            enabled=enabled,
        )
        status = await budgets.get_status()
        await receipts.emit(
            "budget",
            "budget.set",
            outcome="updated",
            budget_snapshot=status,
            payload={"limits": limits, "operatorSurface": "cli"},
            provenance={"surface": "budget"},
        )
        return {"budget": status}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


# ─── Channels ───────────────────────────────────────────────────────────────


@channels_app.command("list")
def channels_list_command() -> None:
    """List channels with pairing/sender/outbox counts (never secrets)."""

    async def work():
        from machina.resident.channels import service

        return {"channels": await service.list_channels()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("status")
def channels_status_command(channel: str = typer.Argument(..., help="Channel id or name.")) -> None:
    """Show one channel's scopes, senders, pairings, and outbox state."""
    try:
        _echo(_run(_with_db(lambda: _channel_status(channel))))
    except Exception as error:
        _fail(error)


async def _channel_status(channel: str) -> dict[str, Any]:
    from machina.resident.channels import service

    return await service.channel_status(channel)


@channels_app.command("create")
def channels_create_command(
    kind: str = typer.Argument(..., help="email|slack|telegram|webhook"),
    name: str = typer.Argument(..., help="Short local channel name."),
    config: str = typer.Option("{}", "--config", help="Non-secret JSON addressing config."),
    rate_limit: int = typer.Option(20, "--rate-limit", min=1, max=600),
    max_message_bytes: int = typer.Option(4096, "--max-message-bytes", min=1, max=65536),
    max_attachment_bytes: int = typer.Option(0, "--max-attachment-bytes", min=0, max=8_388_608),
    cooldown: int = typer.Option(0, "--cooldown", min=0, max=86400),
) -> None:
    """Create a channel; prints the generated shared secret exactly once."""
    try:
        parsed = json.loads(config)
    except ValueError:
        output.error("--config must be valid JSON")
        raise typer.Exit(1) from None

    async def work():
        from machina.resident.channels import service

        return await service.create_channel(
            kind,
            name,
            config=parsed,
            rate_limit_per_minute=rate_limit,
            max_message_bytes=max_message_bytes,
            max_attachment_bytes=max_attachment_bytes,
            cooldown_seconds=cooldown,
        )

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("transport")
def channels_transport_command(
    channel: str = typer.Argument(..., help="Channel id or name."),
    transport: str = typer.Option(
        ..., "--transport", help="local|smtp|slack_api|telegram_api|https"
    ),
    options: str = typer.Option(
        "{}",
        "--options",
        help="Non-secret JSON transport options: smtpHost, smtpPort, smtpTls, url, transportTimeoutSeconds, spoolDir.",
    ),
    credentials_stdin: bool = typer.Option(
        False,
        "--credentials-stdin",
        help="Read a JSON credentials object from stdin; never pass secrets as arguments.",
    ),
) -> None:
    """Choose the outbound transport and seal its credentials in the encrypted vault."""
    try:
        parsed_options = json.loads(options)
    except ValueError:
        output.error("--options must be valid JSON")
        raise typer.Exit(1) from None
    if not isinstance(parsed_options, dict):
        output.error("--options must be a JSON object")
        raise typer.Exit(1)
    from machina.resident.channels import policy

    mode = transport.strip().lower()
    required = policy.TRANSPORT_CREDENTIAL_FIELDS.get(mode, ())
    credentials: dict[str, str] | None = None
    if credentials_stdin:
        if mode not in policy.PRODUCTION_TRANSPORTS:
            output.error("--credentials-stdin is only used for production transports")
            raise typer.Exit(1)
        raw = sys.stdin.read(8192)
        try:
            parsed_credentials = json.loads(raw)
        except ValueError:
            output.error("credential stdin must be a JSON object")
            raise typer.Exit(1) from None
        if not isinstance(parsed_credentials, dict):
            output.error("credential stdin must be a JSON object")
            raise typer.Exit(1)
        credentials = {str(key): str(value) for key, value in parsed_credentials.items()}
    elif required:
        credentials = {
            field: typer.prompt(f"{field} (hidden)", hide_input=True, confirmation_prompt=False)
            for field in required
        }

    async def work():
        from machina.resident.channels import service

        return await service.configure_transport(
            channel,
            mode,
            options=parsed_options,
            credentials=credentials,
        )

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("revoke")
def channels_revoke_command(channel: str = typer.Argument(...)) -> None:
    """Revoke a channel, its senders, and unused pairing codes."""

    async def work():
        from machina.resident.channels import service

        return await service.revoke_channel(channel)

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("pair")
def channels_pair_command(
    channel: str = typer.Argument(..., help="Channel id or name."),
    sender: str = typer.Option(..., "--sender", help="Exact sender identity bound to the code."),
    scopes: str = typer.Option("read", "--scopes", help="Comma-separated: read,prompt,approve"),
    ttl_minutes: int = typer.Option(10, "--ttl-minutes", min=1, max=1440),
    label: str = typer.Option("", "--label"),
) -> None:
    """Mint a one-use, revocable pairing code for a sender (printed once)."""

    async def work():
        from machina.resident.channels import service

        return await service.create_pairing(
            channel,
            sender,
            scopes,
            ttl_minutes=ttl_minutes,
            label=label,
        )

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("pairing-revoke")
def channels_pairing_revoke_command(pairing: str = typer.Argument(...)) -> None:
    """Revoke an unused pairing code."""

    async def work():
        from machina.resident.channels import service

        return await service.revoke_pairing(pairing)

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("sender-revoke")
def channels_sender_revoke_command(
    channel: str = typer.Argument(...), sender: str = typer.Argument(...)
) -> None:
    """Revoke one paired sender immediately."""

    async def work():
        from machina.resident.channels import service

        return await service.revoke_sender(channel, sender)

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("outbox-request")
def channels_outbox_request_command(
    channel: str = typer.Argument(..., help="Channel id or name."),
    recipient: str = typer.Option(..., "--to", help="Recipient address/chat/channel id."),
    body: str = typer.Option(..., "--body", help="Exact message body to approve and send."),
    subject: str = typer.Option("", "--subject"),
    idempotency_key: str = typer.Option("", "--idempotency-key"),
) -> None:
    """Create a pending outbound send + exact-digest approval card (does not send)."""

    async def work():
        from machina.resident.channels import service

        return await service.request_outbound(
            channel,
            recipient,
            body,
            subject=subject,
            idempotency_key=idempotency_key,
            requested_by="operator",
        )

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("outbox-resolve")
def channels_outbox_resolve_command(
    identifier: str = typer.Argument(..., help="Outbox id or approval request id."),
    approve: bool = typer.Option(False, "--approve", help="Approve this exact digest."),
    deny: bool = typer.Option(False, "--deny", help="Deny this exact digest."),
    digest: str | None = typer.Option(None, "--digest", help="Expected approval digest."),
) -> None:
    """Explicit human approval/denial for one outbound send (does not send)."""
    if approve == deny:
        output.error("Pass exactly one of --approve or --deny.")
        raise typer.Exit(1)

    async def work():
        from machina.resident.channels import service

        return await service.resolve_outbound_approval(
            identifier,
            "approved" if approve else "denied",
            principal="cli",
            digest_expected=digest,
        )

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("outbox-execute")
def channels_outbox_execute_command(outbox: str = typer.Argument(..., help="Outbox id.")) -> None:
    """Execute one approved outbound send exactly once with the configured transport."""

    async def work():
        from machina.resident.channels import service

        return await service.execute_outbound(outbox)

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@channels_app.command("reconcile")
def channels_reconcile_command(
    stale_seconds: int = typer.Option(120, "--stale-seconds", min=1, max=86400),
) -> None:
    """Mark stale in-flight sends as unknown without retrying them."""

    async def work():
        from machina.resident.channels import service

        return await service.reconcile_outbox(stale_seconds=stale_seconds)

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


# ─── Voice ──────────────────────────────────────────────────────────────────


@voice_app.command("status")
def voice_status_command() -> None:
    """Show local STT/TTS capabilities, preferences, and privacy state."""

    async def work():
        from machina.resident import voice

        return await voice.status()

    try:
        _echo(_run(work()))
    except Exception as error:
        _fail(error)


@voice_app.command("set")
def voice_set_command(
    output_enabled: bool | None = typer.Option(None, "--output/--no-output"),
    push_to_talk: bool | None = typer.Option(None, "--push-to-talk/--tap-to-talk"),
    reduced_motion: bool | None = typer.Option(None, "--reduced-motion/--full-motion"),
    privacy_indicator: bool | None = typer.Option(None, "--privacy-indicator/--no-indicator"),
    voice_id: str | None = typer.Option(None, "--voice-id"),
    rate: float | None = typer.Option(None, "--rate"),
) -> None:
    """Update local voice preferences (no audio is stored)."""
    update = {
        key: value
        for key, value in (
            ("outputEnabled", output_enabled),
            ("pushToTalk", push_to_talk),
            ("reducedMotion", reduced_motion),
            ("privacyIndicator", privacy_indicator),
            ("voiceId", voice_id),
            ("rate", rate),
        )
        if value is not None
    }
    if not update:
        output.error("No voice setting selected.")
        raise typer.Exit(1)

    async def work():
        from machina.resident import voice

        settings = await voice.set_settings(update)
        return {"settings": settings, "voice": await voice.status()}

    try:
        _echo(_run(_with_db(work)))
    except Exception as error:
        _fail(error)


@voice_app.command("speak")
def voice_speak_command(text: str = typer.Argument(..., help="Text to speak locally.")) -> None:
    """Speak locally via macOS say or Windows SAPI; unsupported hosts fall back to text-only."""

    async def work():
        from machina.resident import voice

        return await voice.synthesize(text, settings=await voice.get_settings())

    try:
        _echo(_run(work()))
    except Exception as error:
        _fail(error)
