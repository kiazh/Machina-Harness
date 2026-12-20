"""Durable PostgreSQL state for resident channels, pairing, senders, and outbox."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from machina.resident.channels import policy

DEFAULT_PROFILE_KEY = "default"


def _database() -> Any:
    from machina.db.connection import db

    return db


def _conn(connection: Any = None) -> Any:
    conn = connection if connection is not None else _database()
    if conn is None or not getattr(conn, "connected", True):
        raise RuntimeError("channel store is unavailable")
    return conn


def _json(value: Any, fallback: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return fallback
    return value if isinstance(value, (dict, list)) else fallback


def _uid(value: Any) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


def channel_view(row: Any, *, include_config: bool = True) -> dict[str, Any]:
    item = dict(row)
    config = _json(item.get("config"), {})
    safe = policy.public_channel_config(config)
    return {
        "id": str(item["id"]),
        "kind": item["kind"],
        "name": item["name"],
        "status": item["status"],
        "config": safe if include_config else {},
        "transport": str(config.get("transport") or policy.DEFAULT_CHANNEL_TRANSPORT),
        "transportConfigured": bool(config.get("transportRef")),
        "secretConfigured": bool(config.get("secretRef")),
        "rateLimitPerMinute": int(item["rate_limit_per_minute"]),
        "maxMessageBytes": int(item["max_message_bytes"]),
        "maxAttachmentBytes": int(item["max_attachment_bytes"]),
        "cooldownSeconds": int(item["cooldown_seconds"]),
        "createdAt": item.get("created_at"),
        "updatedAt": item.get("updated_at"),
        "revokedAt": item.get("revoked_at"),
    }


def pairing_view(row: Any) -> dict[str, Any]:
    item = dict(row)
    return {
        "id": str(item["id"]),
        "channelId": str(item["channel_id"]),
        "sender": item["sender"],
        "scopes": _json(item.get("scopes"), []),
        "label": item.get("label") or "",
        "maxUses": int(item.get("max_uses") or 1),
        "uses": int(item.get("uses") or 0),
        "expiresAt": item.get("expires_at"),
        "usedAt": item.get("used_at"),
        "revokedAt": item.get("revoked_at"),
        "createdAt": item.get("created_at"),
    }


def sender_view(row: Any) -> dict[str, Any]:
    item = dict(row)
    return {
        "id": str(item["id"]),
        "channelId": str(item["channel_id"]),
        "sender": item["sender"],
        "displayName": item.get("display_name") or "",
        "scopes": _json(item.get("scopes"), []),
        "status": item["status"],
        "readOnly": policy.read_only(_json(item.get("scopes"), [])),
        "pairedAt": item.get("paired_at"),
        "revokedAt": item.get("revoked_at"),
        "updatedAt": item.get("updated_at"),
    }


def outbox_view(row: Any, *, include_recipient: bool = False) -> dict[str, Any]:
    item = dict(row)
    recipient = str(item.get("recipient") or "")
    return {
        "id": str(item["id"]),
        "channelId": str(item["channel_id"]),
        "recipient": recipient if include_recipient else "",
        "recipientDigest": _recipient_digest(recipient),
        "subjectPresent": bool(item.get("subject")),
        "bodyHash": item["body_hash"],
        "bodyRef": item["body_ref"],
        "approvalId": item["approval_id"],
        "approvalDigest": item["approval_digest"],
        "idempotencyKey": item["idempotency_key"],
        "status": item["status"],
        "approvedBy": item.get("approved_by") or "",
        "approvedAt": item.get("approved_at"),
        "error": item.get("error") or "",
        "transportId": item.get("transport_id") or "",
        "receiptId": str(item["receipt_id"]) if item.get("receipt_id") else None,
        "createdAt": item.get("created_at"),
        "updatedAt": item.get("updated_at"),
        "finishedAt": item.get("finished_at"),
    }


def _recipient_digest(recipient: str) -> str:
    import hashlib

    return hashlib.sha256(recipient.encode("utf-8")).hexdigest()[:16] if recipient else ""


async def create_channel(
    *,
    kind: str,
    name: str,
    config: dict[str, Any],
    rate_limit_per_minute: int,
    max_message_bytes: int,
    max_attachment_bytes: int,
    cooldown_seconds: int,
    profile_key: str = DEFAULT_PROFILE_KEY,
    connection: Any = None,
) -> dict[str, Any]:
    conn = _conn(connection)
    async with conn.acquire() as c:
        row = await c.fetchrow(
            """INSERT INTO resident_channels
               (profile_key, kind, name, config, rate_limit_per_minute, max_message_bytes,
                max_attachment_bytes, cooldown_seconds)
               VALUES ($1,$2,$3,$4::jsonb,$5,$6,$7,$8)
               RETURNING *""",
            profile_key,
            kind,
            name,
            json.dumps(config),
            rate_limit_per_minute,
            max_message_bytes,
            max_attachment_bytes,
            cooldown_seconds,
        )
        return dict(row)


async def get_channel(channel_id: str, *, connection: Any = None) -> dict[str, Any] | None:
    identifier = _uid(channel_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow("SELECT * FROM resident_channels WHERE id=$1", identifier)
    return dict(row) if row is not None else None


async def get_channel_by_name(name: str, *, connection: Any = None) -> dict[str, Any] | None:
    conn = _conn(connection)
    row = await conn.fetchrow(
        "SELECT * FROM resident_channels WHERE profile_key=$1 AND lower(name)=lower($2) "
        "AND revoked_at IS NULL",
        DEFAULT_PROFILE_KEY,
        str(name).strip(),
    )
    return dict(row) if row is not None else None


async def list_channels(*, connection: Any = None) -> list[dict[str, Any]]:
    conn = _conn(connection)
    rows = await conn.fetch(
        "SELECT * FROM resident_channels WHERE profile_key=$1 ORDER BY created_at ASC, id ASC",
        DEFAULT_PROFILE_KEY,
    )
    return [dict(row) for row in rows]


async def set_channel_status(
    channel_id: str, status: str, *, connection: Any = None
) -> dict[str, Any] | None:
    identifier = _uid(channel_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    async with conn.acquire() as c, c.transaction():
        row = await c.fetchrow(
            """UPDATE resident_channels SET status=$2, updated_at=now(),
                   revoked_at=CASE WHEN $2='revoked' THEN COALESCE(revoked_at, now()) ELSE revoked_at END
               WHERE id=$1 RETURNING *""",
            identifier,
            status,
        )
        if row is None:
            return None
        if status == "revoked":
            await c.execute(
                "UPDATE resident_channel_senders SET status='revoked', revoked_at=COALESCE(revoked_at, now()), "
                "updated_at=now() WHERE channel_id=$1 AND status='active'",
                identifier,
            )
            await c.execute(
                "UPDATE resident_channel_pairings SET revoked_at=COALESCE(revoked_at, now()) "
                "WHERE channel_id=$1 AND revoked_at IS NULL",
                identifier,
            )
        return dict(row)


async def update_channel_config(
    channel_id: str, config: dict[str, Any], *, connection: Any = None
) -> dict[str, Any] | None:
    identifier = _uid(channel_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow(
        "UPDATE resident_channels SET config=$2::jsonb, updated_at=now() WHERE id=$1 RETURNING *",
        identifier,
        json.dumps(config),
    )
    return dict(row) if row is not None else None


async def create_pairing(
    *,
    channel_id: str,
    code_hash: str,
    sender: str,
    scopes: list[str],
    label: str,
    max_uses: int,
    expires_at: datetime,
    connection: Any = None,
) -> dict[str, Any]:
    conn = _conn(connection)
    row = await conn.fetchrow(
        """INSERT INTO resident_channel_pairings
           (channel_id, code_hash, sender, scopes, label, max_uses, expires_at)
           VALUES ($1,$2,$3,$4::jsonb,$5,$6,$7) RETURNING *""",
        uuid.UUID(str(channel_id)),
        code_hash,
        sender,
        json.dumps(scopes),
        label,
        max_uses,
        expires_at,
    )
    return dict(row)


async def list_pairings(
    channel_id: str | None = None, *, connection: Any = None
) -> list[dict[str, Any]]:
    conn = _conn(connection)
    if channel_id:
        rows = await conn.fetch(
            "SELECT * FROM resident_channel_pairings WHERE channel_id=$1 ORDER BY created_at DESC LIMIT 100",
            uuid.UUID(str(channel_id)),
        )
    else:
        rows = await conn.fetch(
            "SELECT p.* FROM resident_channel_pairings p JOIN resident_channels c ON c.id=p.channel_id "
            "WHERE c.profile_key=$1 ORDER BY p.created_at DESC LIMIT 100",
            DEFAULT_PROFILE_KEY,
        )
    return [dict(row) for row in rows]


async def revoke_pairing(pairing_id: str, *, connection: Any = None) -> bool:
    identifier = _uid(pairing_id)
    if identifier is None:
        return False
    conn = _conn(connection)
    result = await conn.execute(
        "UPDATE resident_channel_pairings SET revoked_at=COALESCE(revoked_at, now()) "
        "WHERE id=$1 AND revoked_at IS NULL",
        identifier,
    )
    return result.endswith(" 1")


async def redeem_pairing_tx(
    *,
    channel_id: str,
    sender: str,
    code_hash: str,
    now: datetime | None = None,
    connection: Any = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    """Atomically validate and redeem a pairing code, then upsert the sender.

    Returns (pairing_row, sender_row, reason). ``reason == "ok"`` on success.
    """
    conn = _conn(connection)
    moment = now or datetime.now(UTC)
    async with conn.acquire() as c, c.transaction():
        channel = await c.fetchrow(
            "SELECT * FROM resident_channels WHERE id=$1 FOR UPDATE", uuid.UUID(str(channel_id))
        )
        if channel is None:
            return {}, None, "unknown_channel"
        pairing = await c.fetchrow(
            "SELECT * FROM resident_channel_pairings WHERE channel_id=$1 AND code_hash=$2 FOR UPDATE",
            channel["id"],
            code_hash,
        )
        if pairing is None:
            return {}, None, "unknown_code"
        row = dict(pairing)
        pairing_dict = {
            "revoked": row.get("revoked_at") is not None,
            "expires_at": row["expires_at"].timestamp()
            if isinstance(row["expires_at"], datetime)
            else row.get("expires_at"),
            "uses": int(row.get("uses") or 0),
            "max_uses": int(row.get("max_uses") or 1),
            "used": row.get("used_at") is not None,
            "sender": row.get("sender"),
        }
        reason = policy.pairing_redeem_denial(
            pairing_dict,
            channel_active=channel["status"] == "active" and channel.get("revoked_at") is None,
            sender=sender,
            now=moment.timestamp(),
        )
        if reason != "ok":
            return row, None, reason
        await c.execute(
            "UPDATE resident_channel_pairings SET uses=uses+1, used_at=$2 WHERE id=$1",
            pairing["id"],
            moment,
        )
        scopes = _json(row.get("scopes"), [])
        sender_row = await c.fetchrow(
            """INSERT INTO resident_channel_senders
               (channel_id, sender, display_name, scopes, status, pairing_id, paired_at, revoked_at, updated_at)
               VALUES ($1,$2,$3,$4::jsonb,'active',$5,$6,NULL,now())
               ON CONFLICT (channel_id, sender) DO UPDATE SET
                   scopes=EXCLUDED.scopes, status='active', pairing_id=EXCLUDED.pairing_id,
                   paired_at=EXCLUDED.paired_at, revoked_at=NULL, updated_at=now()
               RETURNING *""",
            channel["id"],
            sender,
            str(row.get("label") or "")[:80],
            json.dumps(scopes if isinstance(scopes, list) else []),
            pairing["id"],
            moment,
        )
        row_out = dict(pairing)
        row_out["uses"] = int(row_out.get("uses") or 0) + 1
        row_out["used_at"] = moment
        return row_out, dict(sender_row), "ok"


async def get_sender(
    channel_id: str, sender: str, *, connection: Any = None
) -> dict[str, Any] | None:
    conn = _conn(connection)
    row = await conn.fetchrow(
        "SELECT * FROM resident_channel_senders WHERE channel_id=$1 AND sender=$2",
        uuid.UUID(str(channel_id)),
        sender,
    )
    return dict(row) if row is not None else None


async def list_senders(channel_id: str, *, connection: Any = None) -> list[dict[str, Any]]:
    conn = _conn(connection)
    rows = await conn.fetch(
        "SELECT * FROM resident_channel_senders WHERE channel_id=$1 ORDER BY paired_at ASC",
        uuid.UUID(str(channel_id)),
    )
    return [dict(row) for row in rows]


async def revoke_sender(channel_id: str, sender: str, *, connection: Any = None) -> bool:
    conn = _conn(connection)
    result = await conn.execute(
        "UPDATE resident_channel_senders SET status='revoked', revoked_at=COALESCE(revoked_at, now()), "
        "updated_at=now() WHERE channel_id=$1 AND sender=$2 AND status='active'",
        uuid.UUID(str(channel_id)),
        sender,
    )
    return result.endswith(" 1")


async def insert_inbound_message(
    *,
    channel_id: str,
    external_id: str,
    sender: str,
    recipient: str,
    body_hash: str,
    bytes_count: int,
    status: str,
    detail: dict[str, Any] | None = None,
    connection: Any = None,
) -> tuple[bool, dict[str, Any]]:
    """Insert one inbound message keyed by external id; returns (fresh, row)."""
    conn = _conn(connection)
    async with conn.acquire() as c, c.transaction():
        inserted = await c.fetchrow(
            """INSERT INTO resident_channel_messages
               (channel_id, direction, external_id, sender, recipient, body_hash, bytes, status, detail)
               VALUES ($1,'inbound',$2,$3,$4,$5,$6,$7,$8::jsonb)
               ON CONFLICT (channel_id, direction, external_id) DO NOTHING
               RETURNING *""",
            uuid.UUID(str(channel_id)),
            external_id,
            sender[:254],
            recipient[:254],
            body_hash,
            max(0, int(bytes_count)),
            status,
            json.dumps(detail or {}, default=str),
        )
        if inserted is None:
            existing = await c.fetchrow(
                "SELECT * FROM resident_channel_messages WHERE channel_id=$1 AND direction='inbound' "
                "AND external_id=$2",
                uuid.UUID(str(channel_id)),
                external_id,
            )
            return False, dict(existing) if existing is not None else {}
        return True, dict(inserted)


async def update_inbound_message(
    message_id: str,
    *,
    status: str,
    detail: dict[str, Any] | None = None,
    receipt_id: str | None = None,
    connection: Any = None,
) -> None:
    conn = _conn(connection)
    await conn.execute(
        """UPDATE resident_channel_messages SET status=$2,
               detail=COALESCE($3::jsonb, detail), receipt_id=COALESCE($4::uuid, receipt_id)
           WHERE id=$1""",
        uuid.UUID(str(message_id)),
        status,
        json.dumps(detail, default=str) if detail is not None else None,
        _uid(receipt_id),
    )


async def recent_inbound_count(
    channel_id: str, *, sender: str | None = None, connection: Any = None
) -> int:
    conn = _conn(connection)
    if sender is not None:
        value = await conn.fetchval(
            "SELECT count(*) FROM resident_channel_messages WHERE channel_id=$1 "
            "AND direction='inbound' AND sender=$2 AND created_at > now() - interval '60 seconds'",
            uuid.UUID(str(channel_id)),
            sender,
        )
    else:
        value = await conn.fetchval(
            "SELECT count(*) FROM resident_channel_messages WHERE channel_id=$1 "
            "AND direction='inbound' AND created_at > now() - interval '60 seconds'",
            uuid.UUID(str(channel_id)),
        )
    return int(value or 0)


async def list_messages(
    channel_id: str, *, limit: int = 20, connection: Any = None
) -> list[dict[str, Any]]:
    conn = _conn(connection)
    rows = await conn.fetch(
        "SELECT id, direction, external_id, sender, recipient, body_hash, bytes, status, "
        "receipt_id, detail, created_at FROM resident_channel_messages WHERE channel_id=$1 "
        "ORDER BY created_at DESC LIMIT $2",
        uuid.UUID(str(channel_id)),
        max(1, min(int(limit), 100)),
    )
    return [
        {
            "id": str(row["id"]),
            "direction": row["direction"],
            "externalId": row["external_id"],
            "sender": row["sender"],
            "recipient": row["recipient"],
            "bodyHash": row["body_hash"],
            "bytes": int(row["bytes"]),
            "status": row["status"],
            "receiptId": str(row["receipt_id"]) if row["receipt_id"] else None,
            "detail": _json(row["detail"], {}),
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


async def get_outbox(outbox_id: str, *, connection: Any = None) -> dict[str, Any] | None:
    identifier = _uid(outbox_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow("SELECT * FROM resident_channel_outbox WHERE id=$1", identifier)
    return dict(row) if row is not None else None


async def get_outbox_by_approval(
    approval_id: str, *, connection: Any = None
) -> dict[str, Any] | None:
    conn = _conn(connection)
    row = await conn.fetchrow(
        "SELECT * FROM resident_channel_outbox WHERE approval_id=$1", approval_id
    )
    return dict(row) if row is not None else None


async def get_outbox_by_idempotency(
    channel_id: str, idempotency_key: str, *, connection: Any = None
) -> dict[str, Any] | None:
    conn = _conn(connection)
    row = await conn.fetchrow(
        "SELECT * FROM resident_channel_outbox WHERE channel_id=$1 AND idempotency_key=$2",
        uuid.UUID(str(channel_id)),
        idempotency_key,
    )
    return dict(row) if row is not None else None


async def create_outbox(
    *,
    channel_id: str,
    recipient: str,
    subject: str,
    body_hash: str,
    body_ref: str,
    approval_id: str,
    approval_digest: str,
    idempotency_key: str,
    connection: Any = None,
) -> dict[str, Any]:
    conn = _conn(connection)
    row = await conn.fetchrow(
        """INSERT INTO resident_channel_outbox
           (channel_id, recipient, subject, body_hash, body_ref, approval_id, approval_digest,
            idempotency_key, status)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'pending_approval') RETURNING *""",
        uuid.UUID(str(channel_id)),
        recipient,
        subject,
        body_hash,
        body_ref,
        approval_id,
        approval_digest,
        idempotency_key,
    )
    return dict(row)


async def mark_outbox_approved(
    outbox_id: str, *, approved_by: str, connection: Any = None
) -> dict[str, Any] | None:
    identifier = _uid(outbox_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow(
        """UPDATE resident_channel_outbox
           SET status='approved', approved_by=$2, approved_at=now(), updated_at=now()
           WHERE id=$1 AND status='pending_approval' RETURNING *""",
        identifier,
        approved_by[:200],
    )
    return dict(row) if row is not None else None


async def mark_outbox_denied(
    outbox_id: str, *, status: str, error: str = "", connection: Any = None
) -> dict[str, Any] | None:
    identifier = _uid(outbox_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow(
        """UPDATE resident_channel_outbox
           SET status=$2, error=$3, updated_at=now(), finished_at=COALESCE(finished_at, now())
           WHERE id=$1 AND status IN ('pending_approval','approved') RETURNING *""",
        identifier,
        status,
        error[:200],
    )
    return dict(row) if row is not None else None


async def transition_outbox(
    outbox_id: str,
    *,
    expected_statuses: list[str],
    status: str,
    error: str | None = None,
    transport_id: str | None = None,
    receipt_id: str | None = None,
    finished: bool = False,
    connection: Any = None,
) -> dict[str, Any] | None:
    """Compare-and-set outbox transition (one winner under concurrent executes)."""
    identifier = _uid(outbox_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow(
        """UPDATE resident_channel_outbox SET
               status=$3,
               error=COALESCE($4, error),
               transport_id=COALESCE($5, transport_id),
               receipt_id=COALESCE($6::uuid, receipt_id),
               finished_at=CASE WHEN $7 THEN COALESCE(finished_at, now()) ELSE finished_at END,
               updated_at=now()
           WHERE id=$1 AND status = ANY($2::text[]) RETURNING *""",
        identifier,
        list(expected_statuses),
        status,
        error,
        transport_id,
        _uid(receipt_id),
        finished,
    )
    return dict(row) if row is not None else None


async def update_outbox(
    outbox_id: str,
    *,
    status: str | None = None,
    error: str | None = None,
    transport_id: str | None = None,
    receipt_id: str | None = None,
    finished: bool = False,
    connection: Any = None,
) -> dict[str, Any] | None:
    identifier = _uid(outbox_id)
    if identifier is None:
        return None
    conn = _conn(connection)
    row = await conn.fetchrow(
        """UPDATE resident_channel_outbox SET
               status=COALESCE($2, status),
               error=COALESCE($3, error),
               transport_id=COALESCE($4, transport_id),
               receipt_id=COALESCE($5::uuid, receipt_id),
               finished_at=CASE WHEN $6 THEN COALESCE(finished_at, now()) ELSE finished_at END,
               updated_at=now()
           WHERE id=$1 RETURNING *""",
        identifier,
        status,
        error,
        transport_id,
        _uid(receipt_id),
        finished,
    )
    return dict(row) if row is not None else None


async def list_outbox(
    channel_id: str | None = None, *, limit: int = 50, connection: Any = None
) -> list[dict[str, Any]]:
    conn = _conn(connection)
    if channel_id:
        rows = await conn.fetch(
            "SELECT * FROM resident_channel_outbox WHERE channel_id=$1 ORDER BY created_at DESC LIMIT $2",
            uuid.UUID(str(channel_id)),
            max(1, min(int(limit), 200)),
        )
    else:
        rows = await conn.fetch(
            "SELECT o.* FROM resident_channel_outbox o JOIN resident_channels c ON c.id=o.channel_id "
            "WHERE c.profile_key=$1 ORDER BY o.created_at DESC LIMIT $2",
            DEFAULT_PROFILE_KEY,
            max(1, min(int(limit), 200)),
        )
    return [dict(row) for row in rows]


async def status_counts(channel_id: str, *, connection: Any = None) -> dict[str, Any]:
    conn = _conn(connection)
    senders = await conn.fetchrow(
        "SELECT count(*) FILTER (WHERE status='active') AS active, count(*) AS total "
        "FROM resident_channel_senders WHERE channel_id=$1",
        uuid.UUID(str(channel_id)),
    )
    pairings = await conn.fetchrow(
        "SELECT count(*) FILTER (WHERE revoked_at IS NULL AND used_at IS NULL AND expires_at > now()) AS active "
        "FROM resident_channel_pairings WHERE channel_id=$1",
        uuid.UUID(str(channel_id)),
    )
    outbox = await conn.fetchrow(
        "SELECT count(*) AS total, count(*) FILTER (WHERE status='pending_approval') AS pending "
        "FROM resident_channel_outbox WHERE channel_id=$1",
        uuid.UUID(str(channel_id)),
    )
    return {
        "activeSenders": int(senders["active"] or 0),
        "totalSenders": int(senders["total"] or 0),
        "activePairings": int(pairings["active"] or 0),
        "outboxTotal": int(outbox["total"] or 0),
        "outboxPendingApproval": int(outbox["pending"] or 0),
    }
