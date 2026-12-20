"""Durable storage for per-turn receipt capture and finalized receipts."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from machina.db.lazy import LazyDb

logger = logging.getLogger(__name__)

db = LazyDb()

__all__ = [
    "append_event",
    "begin_capture_row",
    "finalize_capture_row",
    "get_capture",
    "get_receipt",
    "last_finalized_at",
    "latest_receipt",
    "list_receipts",
    "mark_capture_failed",
    "upsert_event",
]


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, str):
        return value
    return str(value)


def _decode_json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return default
    return value


def _row_to_capture(row: Any) -> dict[str, Any]:
    result = {key: row[key] for key in row.keys()}
    for key in ("receipt", "limits_disclosed", "coverage_gaps"):
        if key in result:
            default = {} if key == "receipt" else []
            result[key] = _decode_json(result[key], default)
    for key in ("started_at", "finalized_at", "created_at", "updated_at"):
        if key in result:
            result[key] = _iso(result[key])
    if "session_id" in result:
        result["session_id"] = str(result["session_id"])
    if "id" in result:
        result["id"] = str(result["id"])
    return result


def _uuid(value: str | uuid.UUID | None) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def db_available() -> bool:
    try:
        return bool(db.connected)
    except Exception:
        return False


async def begin_capture_row(
    *,
    session_id: str | uuid.UUID,
    turn_id: str,
    agent_id: str = "",
    surface: str = "gateway",
    workspace_root: str = "",
    prompt_sha256: str = "",
    prompt_excerpt: str = "",
    base_commit: str = "",
    base_ref: str = "",
    workspace_hash: str = "",
) -> dict[str, Any] | None:
    """Insert an open capture row idempotently and return the stored row."""
    if not db_available():
        return None
    sid = _uuid(session_id)
    if sid is None or not str(turn_id or "").strip():
        return None
    row = await db.fetchrow(
        """
        INSERT INTO turn_receipts
            (session_id, turn_id, agent_id, surface, workspace_root, status,
             prompt_sha256, prompt_excerpt, base_commit, base_ref, workspace_hash)
        VALUES ($1, $2, $3, $4, $5, 'open', $6, $7, $8, $9, $10)
        ON CONFLICT (session_id, turn_id) DO UPDATE
        SET agent_id = CASE WHEN turn_receipts.agent_id = '' THEN EXCLUDED.agent_id ELSE turn_receipts.agent_id END,
            surface = CASE WHEN turn_receipts.surface = '' THEN EXCLUDED.surface ELSE turn_receipts.surface END,
            workspace_root = CASE WHEN turn_receipts.workspace_root = '' THEN EXCLUDED.workspace_root ELSE turn_receipts.workspace_root END,
            prompt_sha256 = CASE WHEN turn_receipts.prompt_sha256 = '' THEN EXCLUDED.prompt_sha256 ELSE turn_receipts.prompt_sha256 END,
            prompt_excerpt = CASE WHEN turn_receipts.prompt_excerpt = '' THEN EXCLUDED.prompt_excerpt ELSE turn_receipts.prompt_excerpt END,
            base_commit = CASE WHEN turn_receipts.base_commit = '' THEN EXCLUDED.base_commit ELSE turn_receipts.base_commit END,
            base_ref = CASE WHEN turn_receipts.base_ref = '' THEN EXCLUDED.base_ref ELSE turn_receipts.base_ref END,
            workspace_hash = CASE WHEN turn_receipts.workspace_hash = '' THEN EXCLUDED.workspace_hash ELSE turn_receipts.workspace_hash END,
            updated_at = now()
        RETURNING *
        """,
        sid,
        str(turn_id)[:128],
        str(agent_id or "")[:128],
        str(surface or "gateway")[:32],
        str(workspace_root or "")[:2048],
        str(prompt_sha256 or "")[:64],
        str(prompt_excerpt or "")[:2000],
        str(base_commit or "")[:128],
        str(base_ref or "")[:256],
        str(workspace_hash or "")[:64],
    )
    return _row_to_capture(row) if row is not None else None


async def get_capture(session_id: str | uuid.UUID, turn_id: str) -> dict[str, Any] | None:
    if not db_available():
        return None
    sid = _uuid(session_id)
    if sid is None:
        return None
    row = await db.fetchrow(
        "SELECT * FROM turn_receipts WHERE session_id = $1 AND turn_id = $2",
        sid,
        str(turn_id),
    )
    return _row_to_capture(row) if row is not None else None


async def get_receipt(session_id: str | uuid.UUID, turn_id: str) -> dict[str, Any] | None:
    capture = await get_capture(session_id, turn_id)
    if capture is None or capture.get("status") != "final":
        return None
    return capture


async def latest_receipt(session_id: str | uuid.UUID) -> dict[str, Any] | None:
    if not db_available():
        return None
    sid = _uuid(session_id)
    if sid is None:
        return None
    row = await db.fetchrow(
        """
        SELECT * FROM turn_receipts
        WHERE session_id = $1
        ORDER BY (status = 'final') DESC,
                 COALESCE(finalized_at, started_at) DESC,
                 created_at DESC
        LIMIT 1
        """,
        sid,
    )
    return _row_to_capture(row) if row is not None else None


async def list_receipts(
    session_id: str | uuid.UUID | None = None, *, limit: int = 20
) -> list[dict[str, Any]]:
    if not db_available():
        return []
    bounded = max(1, min(int(limit or 20), 200))
    if session_id is not None:
        sid = _uuid(session_id)
        if sid is None:
            return []
        rows = await db.fetch(
            """
            SELECT * FROM turn_receipts
            WHERE session_id = $1
            ORDER BY COALESCE(finalized_at, started_at) DESC, created_at DESC
            LIMIT $2
            """,
            sid,
            bounded,
        )
    else:
        rows = await db.fetch(
            """
            SELECT * FROM turn_receipts
            ORDER BY COALESCE(finalized_at, started_at) DESC, created_at DESC
            LIMIT $1
            """,
            bounded,
        )
    return [_row_to_capture(row) for row in rows]


async def last_finalized_at(session_id: str | uuid.UUID) -> str | None:
    if not db_available():
        return None
    sid = _uuid(session_id)
    if sid is None:
        return None
    value = await db.fetchval(
        "SELECT MAX(finalized_at) FROM turn_receipts WHERE session_id = $1 AND status = 'final'",
        sid,
    )
    return _iso(value) if value is not None else None


async def append_event(
    session_id: str | uuid.UUID,
    turn_id: str,
    event_key: str,
    kind: str,
    payload: dict[str, Any],
) -> bool:
    """Insert one idempotent journal row; returns True only when newly stored."""
    if not db_available():
        return False
    sid = _uuid(session_id)
    if sid is None or not str(turn_id or "").strip():
        return False
    encoded = json.dumps(payload or {}, default=str, ensure_ascii=False, separators=(",", ":"))
    result = await db.execute(
        """
        INSERT INTO turn_receipt_events (session_id, turn_id, event_key, kind, payload)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        ON CONFLICT (session_id, turn_id, event_key) DO NOTHING
        """,
        sid,
        str(turn_id)[:128],
        str(event_key)[:200],
        str(kind)[:16],
        encoded,
    )
    return str(result).strip().endswith(" 1")


async def upsert_event(
    session_id: str | uuid.UUID,
    turn_id: str,
    event_key: str,
    kind: str,
    payload: dict[str, Any],
) -> bool:
    """Replace an event row (used for latest context-projection summaries)."""
    if not db_available():
        return False
    sid = _uuid(session_id)
    if sid is None or not str(turn_id or "").strip():
        return False
    encoded = json.dumps(payload or {}, default=str, ensure_ascii=False, separators=(",", ":"))
    await db.execute(
        """
        INSERT INTO turn_receipt_events (session_id, turn_id, event_key, kind, payload)
        VALUES ($1, $2, $3, $4, $5::jsonb)
        ON CONFLICT (session_id, turn_id, event_key) DO UPDATE
        SET payload = EXCLUDED.payload, created_at = now()
        """,
        sid,
        str(turn_id)[:128],
        str(event_key)[:200],
        str(kind)[:16],
        encoded,
    )
    return True


async def list_events(session_id: str | uuid.UUID, turn_id: str) -> list[dict[str, Any]]:
    if not db_available():
        return []
    sid = _uuid(session_id)
    if sid is None:
        return []
    rows = await db.fetch(
        """
        SELECT event_key, kind, payload, created_at
        FROM turn_receipt_events
        WHERE session_id = $1 AND turn_id = $2
        ORDER BY id ASC
        LIMIT 5000
        """,
        sid,
        str(turn_id),
    )
    events: list[dict[str, Any]] = []
    for row in rows:
        events.append(
            {
                "event_key": str(row["event_key"]),
                "kind": str(row["kind"]),
                "payload": _decode_json(row["payload"], {}),
                "created_at": _iso(row["created_at"]),
            }
        )
    return events


async def finalize_capture_row(
    *,
    session_id: str | uuid.UUID,
    turn_id: str,
    receipt: dict[str, Any],
    receipt_hash: str,
    limits_disclosed: list[str],
    coverage_gaps: list[dict[str, Any]],
    outcome: str = "",
    finalized_at: datetime | None = None,
) -> dict[str, Any] | None:
    """Persist the finalized receipt JSON and hash on the existing capture row."""
    if not db_available():
        return None
    sid = _uuid(session_id)
    if sid is None:
        return None
    row = await db.fetchrow(
        """
        UPDATE turn_receipts
        SET status = 'final',
            receipt = $3::jsonb,
            receipt_hash = $4,
            limits_disclosed = $5::jsonb,
            coverage_gaps = $6::jsonb,
            outcome = $7,
            finalized_at = COALESCE(finalized_at, $8::timestamptz, now()),
            updated_at = now()
        WHERE session_id = $1 AND turn_id = $2 AND status = 'open'
        RETURNING *
        """,
        sid,
        str(turn_id),
        json.dumps(receipt, default=str, ensure_ascii=False),
        receipt_hash,
        json.dumps(limits_disclosed, ensure_ascii=False),
        json.dumps(coverage_gaps, default=str, ensure_ascii=False),
        str(outcome or "")[:64],
        finalized_at,
    )
    return _row_to_capture(row) if row is not None else None


async def mark_capture_failed(session_id: str | uuid.UUID, turn_id: str, reason: str = "") -> None:
    if not db_available():
        return
    sid = _uuid(session_id)
    if sid is None:
        return
    try:
        await db.execute(
            """
            UPDATE turn_receipts
            SET status = 'failed', outcome = $3, updated_at = now()
            WHERE session_id = $1 AND turn_id = $2 AND status = 'open'
            """,
            sid,
            str(turn_id),
            str(reason or "failed")[:64],
        )
    except Exception:
        logger.debug("could not mark receipt capture failed", exc_info=True)
