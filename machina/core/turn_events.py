"""Durable, ordered turn events for reconnect/replay.

The mobile facade (and any future thin client) needs to catch up after losing
a connection without replaying an entire turn through the agent. This module
owns the small persistence surface:

- :func:`append` writes one semantic wire event and returns its per-session
  sequence number.
- :func:`read` returns events strictly after a cursor.
- :func:`latest_seq` returns the newest cursor for a session.

Ordering is guaranteed by allocating ``seq`` under a ``FOR UPDATE`` lock on
the session row. Appends are bounded best-effort: a missing database or a
transient write failure returns ``0``/``[]`` instead of breaking the live
turn. Events are retained to a bounded window per session; replay is a
convenience layer, not an audit log (audit events remain authoritative).
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from machina.db.connection import db

logger = logging.getLogger(__name__)

#: Newest N events kept per session. Older rows are pruned opportunistically.
MAX_EVENTS_PER_SESSION = 5_000
_PRUNE_EVERY = 500
#: Replay page bound so one reconnect cannot request an unbounded response.
MAX_READ_LIMIT = 1_000


def _session_id(value: str | uuid.UUID) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _row_event(row: Any) -> dict[str, Any]:
    payload = row["payload"]
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return {
        "sessionId": str(row["session_id"]),
        "seq": int(row["seq"]),
        "turnId": str(row["turn_id"] or ""),
        "type": str(row["type"]),
        "payload": payload,
        "createdAt": row["created_at"].isoformat() if row["created_at"] else None,
    }


async def append(
    session_id: str | uuid.UUID,
    turn_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> int:
    """Append one event and return its sequence number (0 when not stored).

    Never raises for transport callers: replay is additive and a persistence
    failure must not abort the turn or the approval decision. Failures are
    logged at warning level once per call site without event content.
    """
    if not db.connected:
        return 0
    sid = _session_id(session_id)
    try:
        async with db.acquire() as connection, connection.transaction():
            locked = await connection.fetchval(
                "SELECT id FROM sessions WHERE id = $1 FOR UPDATE", sid
            )
            if locked is None:
                return 0
            seq = int(
                await connection.fetchval(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM turn_events WHERE session_id = $1",
                    sid,
                )
            )
            await connection.execute(
                """INSERT INTO turn_events (session_id, seq, turn_id, type, payload)
                   VALUES ($1, $2, $3, $4, $5::jsonb)""",
                sid,
                seq,
                str(turn_id or "")[:64],
                str(event_type or "event")[:80],
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            )
            if seq % _PRUNE_EVERY == 0:
                await connection.execute(
                    "DELETE FROM turn_events WHERE session_id = $1 AND seq <= $2",
                    sid,
                    seq - MAX_EVENTS_PER_SESSION,
                )
        return seq
    except Exception as error:
        logger.warning(
            "turn event append failed for session %s (%s)", session_id, type(error).__name__
        )
        return 0


async def read(
    session_id: str | uuid.UUID,
    *,
    after: int = 0,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Return events with ``seq > after`` in ascending order."""
    if not db.connected:
        return []
    sid = _session_id(session_id)
    bounded = max(1, min(int(limit), MAX_READ_LIMIT))
    rows = await db.fetch(
        """SELECT session_id, seq, turn_id, type, payload, created_at
           FROM turn_events
           WHERE session_id = $1 AND seq > $2
           ORDER BY seq ASC
           LIMIT $3""",
        sid,
        max(0, int(after)),
        bounded,
    )
    return [_row_event(row) for row in rows]


async def latest_seq(session_id: str | uuid.UUID) -> int:
    """Newest stored sequence for a session (0 when none/unavailable)."""
    if not db.connected:
        return 0
    try:
        value = await db.fetchval(
            "SELECT COALESCE(MAX(seq), 0) FROM turn_events WHERE session_id = $1",
            _session_id(session_id),
        )
        return int(value or 0)
    except Exception as error:
        logger.warning(
            "turn event cursor read failed for session %s (%s)",
            session_id,
            type(error).__name__,
        )
        return 0
