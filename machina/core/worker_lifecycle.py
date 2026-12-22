"""Ephemeral delegated-worker session lifecycle.

Delegated workers are temporary chats: the durable record of their work is the
``agent_messages`` row (task, status, response, tokens) owned by the parent
session. The child session itself exists only for the running turn and is
deleted by the orchestrator when that turn ends. Older builds archived those
sessions instead, leaving the Harness session list full of worker debris.

``purge_archived_workers`` is the bounded, idempotent cleanup path for that
debris. It deletes archived delegated child sessions (and their context /
archive rows through the normal session delete), while preserving:

* ``agent_messages`` rows (the FK to ``sessions`` was already dropped), so
  Work/task history remains readable;
* the resident coordinator's session;
* user top-level sessions and user-created forks;
* active/paused workers (only ``status = 'archived'`` children qualify).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from machina.core.session import session_manager
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

__all__ = ["cleanup_delegated_children", "purge_archived_workers"]

_DEFAULT_LIMIT = 500


async def purge_archived_workers(*, limit: int = _DEFAULT_LIMIT) -> int:
    """Delete up to ``limit`` archived worker sessions; return the count.

    The query is idempotent: already-deleted rows simply do not appear in the
    next run. Repeated calls eventually drain the backlog without an
    unbounded startup pause. A missing database is a no-op.
    """
    if not getattr(db, "connected", False):
        return 0
    try:
        bounded = max(1, min(int(limit), _DEFAULT_LIMIT))
    except (TypeError, ValueError):
        bounded = _DEFAULT_LIMIT
    try:
        rows = await db.fetch(
            """
            SELECT s.id
            FROM sessions AS s
            WHERE s.status = 'archived'
              AND s.parent_session_id IS NOT NULL
              AND s.is_fork IS NOT TRUE
              AND (
                  s.claim_owner IS NULL
                  OR s.claim_expires_at IS NULL
                  OR s.claim_expires_at < now()
              )
              AND NOT EXISTS (
                  SELECT 1 FROM resident_profile AS p WHERE p.session_id = s.id
              )
            ORDER BY s.last_activity ASC NULLS FIRST, s.id
            LIMIT $1
            """,
            bounded,
        )
    except Exception as error:
        record_failure("workers.purge.select", error)
        return 0

    deleted = 0
    for row in rows:
        try:
            if await session_manager.delete(row["id"]):
                deleted += 1
        except Exception as error:
            # One unreadable/corrupt child must not stop the rest of the batch.
            record_failure("workers.purge.delete", error)
    return deleted


async def cleanup_delegated_children(
    *,
    config=None,
    parent_id=None,
    force: bool = False,
    limit: int = 500,
) -> dict[str, int]:
    """Delete idle delegated child chats after retention, cap, or compaction.

    Running/live children, children with pending approvals, Maki's resident
    session, user top-level chats and forks are never deleted. The parent's
    ``agent_messages`` delegation ledger survives. ``force`` with ``parent_id``
    cleans every idle child of that parent immediately (used after a parent
    compaction); otherwise expired children and excess idle children over the
    per-parent cap are removed. ``subagent_retention_minutes=0`` disables age
    expiry but the cap still applies.
    """
    if not getattr(db, "connected", False):
        return {"deleted": 0}
    try:
        bounded = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        bounded = 500
    from machina.core.config import config as live_config

    settings = config or live_config

    def _int(key: str, default: int) -> int:
        try:
            return int(settings.get(key) or default)
        except (TypeError, ValueError):
            return default

    retention_minutes = max(0, _int("subagent_retention_minutes", 1440))
    max_retained = max(1, _int("subagent_max_retained", 4))
    try:
        rows = await db.fetch(
            """
            SELECT s.id, s.parent_session_id, s.last_activity, s.created_at,
                   latest.status AS last_status,
                   EXISTS (
                       SELECT 1 FROM permission_approvals p
                       WHERE p.session_id = s.id AND p.status = 'pending'
                   ) AS has_pending
            FROM sessions s
            LEFT JOIN LATERAL (
                SELECT m.status
                FROM agent_messages m
                WHERE m.session_id = s.parent_session_id
                  AND m.child_session_id = s.id
                ORDER BY m.created_at DESC, m.id DESC
                LIMIT 1
            ) latest ON TRUE
            WHERE s.parent_session_id IS NOT NULL
              AND NOT s.is_fork
              AND NOT EXISTS (
                  SELECT 1 FROM resident_profile p WHERE p.session_id = s.id
              )
              AND ($1::uuid IS NULL OR s.parent_session_id = $1)
              AND (s.claim_owner IS NULL
                   OR s.claim_expires_at IS NULL
                   OR s.claim_expires_at < now())
            ORDER BY s.last_activity ASC NULLS FIRST, s.id
            LIMIT $2
            """,
            parent_id,
            bounded,
        )
    except Exception as error:
        record_failure("workers.cleanup.select", error)
        return {"deleted": 0}
    try:
        from machina.core.orchestrator import _delegation_is_live

        live_ids = {row["id"] for row in rows if _delegation_is_live(row["id"])}
    except Exception:
        live_ids = set()
    now = datetime.now(UTC)
    age_cutoff = now - timedelta(minutes=retention_minutes) if retention_minutes > 0 else None
    orphan_cutoff = now - timedelta(minutes=10) if retention_minutes > 0 else None
    terminal = {
        "complete",
        "completed",
        "error",
        "failed",
        "cancelled",
        "interrupted",
        "waiting_approval",
    }
    eligible: list[dict] = []
    for row in rows:
        if row["id"] in live_ids or row["has_pending"]:
            continue
        status = str(row["last_status"] or "").lower()
        if status in {"running", "queued", "pending"}:
            # A stale active row after a crash/restart has no live claim or
            # worker task; reap only after a bounded grace period.
            last = row["last_activity"] or row["created_at"]
            if force and parent_id is not None and (last is None or last < orphan_cutoff):
                eligible.append(dict(row))
            elif orphan_cutoff is not None and (last is None or last < orphan_cutoff):
                eligible.append(dict(row))
            continue
        if status and status not in terminal:
            continue
        item = dict(row)
        item["_expired"] = bool(
            force
            and parent_id is not None
            or (
                age_cutoff is not None
                and (row["last_activity"] or row["created_at"] or now) < age_cutoff
            )
        )
        eligible.append(item)
    doomed: dict = {}
    for item in eligible:
        if item["_expired"]:
            doomed[item["id"]] = item
    # Bound retained idle children per parent, keeping the newest chats.
    by_parent: dict = {}
    for item in sorted(
        eligible, key=lambda r: r["last_activity"] or r["created_at"] or now, reverse=True
    ):
        by_parent.setdefault(item["parent_session_id"], []).append(item)
    for items in by_parent.values():
        for item in items[max_retained:]:
            doomed[item["id"]] = item
    deleted = 0
    for child_id in list(doomed)[:bounded]:
        try:
            if await session_manager.delete(child_id):
                deleted += 1
        except Exception as error:
            record_failure("workers.cleanup.delete", error)
    return {"deleted": deleted}
