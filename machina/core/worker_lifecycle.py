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
* user top-level sessions and user-created forks;
* active/paused workers (only ``status = 'archived'`` children qualify).
"""

from __future__ import annotations

from machina.core.session import session_manager
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

__all__ = ["purge_archived_workers", "reconcile_stale_delegations"]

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


async def reconcile_stale_delegations(*, max_age_minutes: int = 10) -> int:
    """Close delegation rows whose worker claim is gone or long expired.

    A process restart (or a killed worker) can leave ``agent_messages`` in a
    running state after its child session's claim expired. The Work surface
    would then show a task that cannot make progress. The ledger row is marked
    interrupted; the child session and its transcript are kept for inspection.
    """
    rows = await db.fetch(
        """
        UPDATE agent_messages AS m
        SET status = 'interrupted',
            response = COALESCE(NULLIF(m.response, ''),
                                'Interrupted after its worker claim was lost.'),
            completed_at = now()
        FROM sessions AS s
        WHERE s.id = m.child_session_id
          AND m.status IN ('running', 'queued', 'waiting_approval')
          AND m.created_at < now() - ($1 * interval '1 minute')
          AND (s.claim_kind IS NULL
               OR s.claim_expires_at IS NULL
               OR s.claim_expires_at < now())
        RETURNING m.id
        """,
        max(1, int(max_age_minutes)),
    )
    return len(rows)
