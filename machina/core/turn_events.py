"""Durable, ordered turn events for reconnect/replay.

The mobile facade (and any future thin client) needs to catch up after losing
a connection without replaying an entire turn through the agent. This module
owns the small persistence surface:

- :func:`append` writes one semantic wire event and returns its per-session
  sequence number, or raises :class:`TurnEventStoreError`.
- :func:`read` returns events strictly after a cursor.
- :func:`latest_seq` returns the newest cursor for a session.
- :func:`reconcile_interrupted_turns` writes exactly one terminal row for
  persisted turns that were interrupted by a process restart.

Ordering is guaranteed by the per-session cursor row in
``turn_event_cursors``; appends do not lock the hot sessions row or scan
``MAX(seq)``. A persistence failure is never reported as sequence ``0``:
callers either observe the typed error or receive a real sequence number.
Events are retained to a bounded window per session; replay is a convenience
layer, not an audit log (audit events remain authoritative).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any

import asyncpg

from machina.db.connection import db

logger = logging.getLogger(__name__)

#: Newest N events kept per session. Older rows are pruned opportunistically.
MAX_EVENTS_PER_SESSION = 5_000
_PRUNE_EVERY = 500
#: Replay page bound so one reconnect cannot request an unbounded response.
MAX_READ_LIMIT = 1_000
#: Small bounded retry for transient store failures (pool timeout, deadlock).
_APPEND_ATTEMPTS = 2
_APPEND_RETRY_DELAY_S = 0.05


class TurnEventStoreError(RuntimeError):
    """A turn event could not be persisted.

    Replay is the only transport for detached mobile turns, so callers must
    treat this as an observable gap (log/retry/mark), never as "no event".
    """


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


async def _append_on(
    connection: Any,
    sid: uuid.UUID,
    turn_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> int:
    """Append one event on an open connection/transaction."""
    allocate = """INSERT INTO turn_event_cursors (session_id, next_seq)
                  SELECT $1, COALESCE(MAX(seq) + 2, 2)
                  FROM turn_events WHERE session_id = $1
                  ON CONFLICT (session_id) DO UPDATE
                      SET next_seq = GREATEST(
                          turn_event_cursors.next_seq,
                          COALESCE(
                              (SELECT MAX(seq) + 1 FROM turn_events WHERE session_id = $1),
                              1
                          )
                      ) + 1
                  RETURNING next_seq - 1"""
    insert = """INSERT INTO turn_events (session_id, seq, turn_id, type, payload)
                VALUES ($1, $2, $3, $4, $5::jsonb)"""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    last_error: BaseException | None = None
    for _attempt in range(3):
        # A savepoint makes a sequence collision recoverable: an old-version
        # writer (or a partial restore) can advance turn_events past the
        # cursor. Roll back just this allocation and retry above the new max.
        try:
            async with connection.transaction():
                seq = await connection.fetchval(allocate, sid)
                if seq is None:
                    raise TurnEventStoreError(f"session {sid} no longer exists")
                seq = int(seq)
                await connection.execute(
                    insert,
                    sid,
                    seq,
                    str(turn_id or "")[:64],
                    str(event_type or "event")[:80],
                    encoded,
                )
                if seq % _PRUNE_EVERY == 0:
                    await connection.execute(
                        "DELETE FROM turn_events WHERE session_id = $1 AND seq <= $2",
                        sid,
                        seq - MAX_EVENTS_PER_SESSION,
                    )
            return seq
        except asyncpg.UniqueViolationError as error:
            last_error = error
            continue
    raise TurnEventStoreError(
        f"turn event sequence could not be allocated: {type(last_error).__name__}"
    ) from last_error


async def append(
    session_id: str | uuid.UUID,
    turn_id: str,
    event_type: str,
    payload: dict[str, Any],
    *,
    attempts: int = _APPEND_ATTEMPTS,
) -> int:
    """Append one event and return its sequence number.

    Raises :class:`TurnEventStoreError` when the event could not be stored.
    A missing database and a transient write failure are never reported as a
    successful append with sequence ``0``. Transient failures get a small
    bounded retry so a pool blip does not silently drop an event.
    """
    if not db.connected:
        raise TurnEventStoreError("turn event store is unavailable")
    sid = _session_id(session_id)
    last_error: BaseException | None = None
    for attempt in range(max(1, int(attempts))):
        try:
            async with db.acquire() as connection, connection.transaction():
                return await _append_on(connection, sid, turn_id, event_type, payload)
        except asyncio.CancelledError:
            raise
        except TurnEventStoreError:
            raise
        except Exception as error:
            last_error = error
            if attempt + 1 < max(1, int(attempts)):
                await asyncio.sleep(_APPEND_RETRY_DELAY_S * (attempt + 1))
    logger.error(
        "turn event append failed for session %s (%s)",
        session_id,
        type(last_error).__name__,
    )
    raise TurnEventStoreError(
        f"turn event append failed: {type(last_error).__name__}"
    ) from last_error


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


# ─── restart reconciliation ────────────────────────────────────────────────

_UNFINISHED_TURN_SQL = """
SELECT turn_id,
       MAX(seq) FILTER (WHERE type = 'turn.started') AS started_seq,
       MAX(seq) FILTER (WHERE type = 'done') AS done_seq
FROM turn_events
WHERE session_id = $1
GROUP BY turn_id
HAVING MAX(seq) FILTER (WHERE type = 'turn.started') IS NOT NULL
ORDER BY started_seq DESC
LIMIT 1
"""


async def _unfinished_turn_on(connection: Any, sid: uuid.UUID) -> str | None:
    row = await connection.fetchrow(_UNFINISHED_TURN_SQL, sid)
    if row is None:
        return None
    if row["done_seq"] is None or int(row["done_seq"]) < int(row["started_seq"]):
        return str(row["turn_id"] or "")
    return None


def _interrupted_terminal() -> dict[str, Any]:
    return {
        "type": "done",
        "status": "aborted",
        "reason": "turn interrupted by server restart",
        "content": "",
        "tokens": 0,
        "iterations": 0,
        "toolCalls": 0,
    }


async def reconcile_session_turn(session_id: str | uuid.UUID) -> dict[str, Any] | None:
    """Persist exactly one aborted terminal for an unfinished persisted turn.

    Runs under the same session row lock as :func:`append`, and re-checks the
    terminal after acquiring it, so two reconcilers cannot append two rows.
    Returns the stored event when one was written.
    """
    if not db.connected:
        return None
    sid = _session_id(session_id)
    try:
        async with db.acquire() as connection, connection.transaction():
            locked = await connection.fetchval(
                "SELECT id FROM sessions WHERE id = $1 FOR UPDATE", sid
            )
            if locked is None:
                return None
            turn_id = await _unfinished_turn_on(connection, sid)
            if turn_id is None:
                return None
            payload = _interrupted_terminal()
            seq = await _append_on(connection, sid, turn_id, "done", payload)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        logger.error(
            "turn reconciliation failed for session %s (%s)",
            session_id,
            type(error).__name__,
        )
        return None
    logger.warning(
        "reconciled interrupted turn %s for session %s at seq %d", turn_id, session_id, seq
    )
    return {
        "sessionId": str(sid),
        "seq": seq,
        "turnId": turn_id,
        "type": "done",
        "payload": payload,
    }


async def reconcile_interrupted_turns(*, limit: int = 200) -> int:
    """Write one aborted terminal for every turn left unfinished by a restart.

    Intended for API startup, before any new turn can run. Safe to call more
    than once: an already-terminated turn is never given a second terminal.
    """
    if not db.connected:
        return 0
    try:
        rows = await db.fetch(
            """
            SELECT session_id
            FROM (
                SELECT session_id,
                       MAX(seq) FILTER (WHERE type = 'turn.started') AS started_seq,
                       MAX(seq) FILTER (WHERE type = 'done') AS done_seq
                FROM turn_events
                GROUP BY session_id, turn_id
            ) turns
            WHERE started_seq IS NOT NULL
              AND (done_seq IS NULL OR done_seq < started_seq)
            ORDER BY started_seq DESC
            LIMIT $1
            """,
            max(1, int(limit)),
        )
    except Exception as error:
        logger.error("turn reconciliation scan failed (%s)", type(error).__name__)
        return 0
    written = 0
    seen: set[str] = set()
    for row in rows:
        identifier = str(row["session_id"])
        if identifier in seen:
            continue
        seen.add(identifier)
        if await reconcile_session_turn(identifier) is not None:
            written += 1
    return written
