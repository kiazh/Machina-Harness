"""Process-instance identity and liveness for crash-safe claim recovery.

Live session claims already carry an opaque owner token with a TTL. A token
alone cannot distinguish a dead local process from a live one during the TTL
window, so every claim also records the process instance that acquired it.
Instances heartbeat in ``runtime_instances`` (and on claim renewal), letting a
freshly started process reclaim claims owned by a provably dead local process
immediately instead of waiting for TTL expiry.

Proof of death is deliberately conservative:

* same host: the recorded PID must be gone or its birth marker must differ
  (PID recycled);
* other host (or an unreadable marker): the heartbeat must be older than
  :data:`HEARTBEAT_STALE_SECONDS`.

Live local processes are never reaped merely because a heartbeat is old.
"""

from __future__ import annotations

import errno
import logging
import os
import socket
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

#: Remote-host instances whose heartbeat is older than this are presumed dead.
HEARTBEAT_STALE_SECONDS = 120
#: Instances with no live claim activity older than this are pruned as debris.
INSTANCE_RETENTION_DAYS = 7

#: Stable identity for this Python process (all gateways/runtimes share it).
INSTANCE_ID = uuid.uuid4().hex
_HOST = ""
_START_MARKER: str | None = None
_START_MARKER_LOADED = False
_LOCK = threading.Lock()


def _hostname() -> str:
    global _HOST
    if not _HOST:
        try:
            _HOST = socket.gethostname() or "unknown"
        except OSError:
            _HOST = "unknown"
    return _HOST


def _start_marker() -> str | None:
    global _START_MARKER, _START_MARKER_LOADED
    with _LOCK:
        if not _START_MARKER_LOADED:
            try:
                from machina.core.child_process import process_start_marker

                _START_MARKER = process_start_marker(os.getpid())
            except Exception:
                _START_MARKER = None
            _START_MARKER_LOADED = True
        return _START_MARKER


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as error:
        return error.errno == errno.EPERM
    return True


def _marker_for_pid(pid: int) -> str | None:
    try:
        from machina.core.child_process import process_start_marker

        return process_start_marker(pid)
    except Exception:
        return None


def identity() -> dict[str, Any]:
    """Stable identity fields for this process instance."""
    return {
        "instance_id": INSTANCE_ID,
        "pid": os.getpid(),
        "host": _hostname(),
        "start_marker": _start_marker() or "",
    }


async def ensure_registered(db: Any | None = None) -> str:
    """Insert/refresh this process instance's heartbeat row; returns its id."""
    if db is None:
        from machina.db.connection import db as _db

        db = _db
    if not getattr(db, "connected", False):
        return INSTANCE_ID
    marker = _start_marker() or ""
    await db.execute(
        """
        INSERT INTO runtime_instances
            (instance_id, kind, pid, host, start_marker, started_at, heartbeat_at)
        VALUES ($1, 'process', $2, $3, $4, now(), now())
        ON CONFLICT (instance_id) DO UPDATE SET
            pid = EXCLUDED.pid,
            host = EXCLUDED.host,
            start_marker = EXCLUDED.start_marker,
            heartbeat_at = now()
        """,
        INSTANCE_ID,
        os.getpid(),
        _hostname(),
        marker,
    )
    return INSTANCE_ID


async def current_instance(db: Any | None = None) -> str | None:
    """Best-effort registration used on claim acquisition."""
    try:
        return await ensure_registered(db)
    except Exception as error:
        logger.debug("runtime instance registration unavailable: %s", type(error).__name__)
        return None


async def touch(db: Any | None = None) -> bool:
    """Refresh this process instance's heartbeat (best-effort)."""
    if db is None:
        from machina.db.connection import db as _db

        db = _db
    if not getattr(db, "connected", False):
        return False
    try:
        await db.execute(
            "UPDATE runtime_instances SET heartbeat_at = now() WHERE instance_id = $1",
            INSTANCE_ID,
        )
        return True
    except Exception:
        return False


async def unregister(db: Any | None = None) -> None:
    """Remove this instance's heartbeat row on orderly shutdown (best-effort)."""
    if db is None:
        from machina.db.connection import db as _db

        db = _db
    if not getattr(db, "connected", False):
        return
    try:
        await db.execute("DELETE FROM runtime_instances WHERE instance_id = $1", INSTANCE_ID)
    except Exception:
        pass


def _row_is_dead(row: Any) -> bool:
    instance_id = str(row["instance_id"] or "")
    if not instance_id or instance_id == INSTANCE_ID:
        return False
    try:
        pid = int(row["pid"] or 0)
    except (TypeError, ValueError):
        pid = 0
    host = str(row["host"] or "")
    stored_marker = str(row["start_marker"] or "")
    if host == _hostname():
        if not _pid_alive(pid):
            return True
        observed_marker = _marker_for_pid(pid)
        if stored_marker and observed_marker and observed_marker != stored_marker:
            return True
        # A live local PID with a matching (or unreadable) marker is alive.
        return False
    heartbeat_at = row["heartbeat_at"]
    db_now = row["db_now"] if "db_now" in row.keys() else None
    if heartbeat_at is None:
        return True
    try:
        now = db_now if isinstance(db_now, datetime) else datetime.now(UTC)
        if heartbeat_at.tzinfo is None:
            heartbeat_at = heartbeat_at.replace(tzinfo=UTC)
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        return (now - heartbeat_at).total_seconds() > HEARTBEAT_STALE_SECONDS
    except Exception:
        return True


async def dead_instance_ids(db: Any | None = None) -> list[str]:
    """Return instance ids that are provably dead or stale; never this one."""
    if db is None:
        from machina.db.connection import db as _db

        db = _db
    if not getattr(db, "connected", False):
        return []
    try:
        rows = await db.fetch(
            """
            SELECT instance_id, pid, host, start_marker, heartbeat_at,
                   clock_timestamp() AS db_now
            FROM runtime_instances
            """
        )
    except Exception as error:
        logger.debug("runtime instance scan unavailable: %s", type(error).__name__)
        return []
    dead = [str(row["instance_id"]) for row in rows if _row_is_dead(row)]
    return dead


async def prune_old_instances(db: Any | None = None) -> int:
    """Delete long-dormant heartbeat rows; never touches live claims."""
    if db is None:
        from machina.db.connection import db as _db

        db = _db
    if not getattr(db, "connected", False):
        return 0
    try:
        result = await db.execute(
            """
            DELETE FROM runtime_instances
            WHERE heartbeat_at < now() - ($1 * interval '1 day')
              AND instance_id <> $2
            """,
            INSTANCE_RETENTION_DAYS,
            INSTANCE_ID,
        )
        tail = str(result).rsplit(" ", 1)[-1]
        return int(tail) if tail.isdigit() else 0
    except Exception:
        return 0
