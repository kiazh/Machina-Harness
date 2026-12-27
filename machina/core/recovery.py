"""Crash/restart reconciliation and durable runtime-restart requests.

On startup, on ``/reload``, and before accepting a prompt blocked by a stale
claim, Machina reconciles durable state that a dead process could not finish:

* release claims owned by a provably dead instance or already past their TTL
  (owner-matched, under a row lock, so a live successor is never disturbed);
* append exactly one honest interruption marker for an interrupted top-level
  turn whose transcript has no reply yet;
* cancel pending approval rows bound to the dead turn (no card can execute
  after the turn that owns it is gone);
* mark interrupted worker/delegation rows and blocked plan tasks truthfully;
* preserve queued steering rows (the UI exposes them as retained input) and
  report the recovery summary so callers can surface it.

It also owns the durable cooldown/rate-limit guard for model/RPC-requested
in-terminal restarts so a restart request cannot loop.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import msgpack

from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

__all__ = [
    "INTERRUPTION_MARKER_TEXT",
    "MAX_RESTART_REQUESTS_PER_HOUR",
    "RESTART_COOLDOWN_SECONDS",
    "RestartRequestError",
    "reconcile_restart_state",
    "recover_stale_session_claim",
    "request_runtime_restart",
]

INTERRUPTION_MARKER_TEXT = (
    "[interrupted] Turn interrupted by a gateway restart before completion; "
    "partial effects above are retained. Review before continuing."
)
WORKER_INTERRUPTED_TEXT = (
    "Interrupted by a gateway restart before completion. Review the transcript; "
    "effects may be uncertain."
)

RESTART_COOLDOWN_SECONDS = 120
MAX_RESTART_REQUESTS_PER_HOUR = 3

_memory_restart_lock = threading.Lock()
_memory_restart_times: list[float] = []


class RestartRequestError(ValueError):
    """A restart request was refused (validation or loop guard)."""


def _database() -> Any:
    from machina.db.connection import db

    return db


def _clean_reason(reason: object) -> str:
    text = str(reason or "").strip()
    if not text:
        raise RestartRequestError("a non-empty reason is required to restart the runtime")
    if len(text) > 500:
        text = text[:500].rstrip()
    try:
        from machina.memory.redaction import redact_secrets

        text = redact_secrets(text).text
    except Exception:
        # Restart reasons can quote user/tool text; fail closed if the
        # redactor is unavailable instead of persisting or exposing it raw.
        return "runtime restart requested"
    return text.strip() or "runtime restart requested"


def _needs_interruption_marker(chunk_type: str | None, payload: dict[str, Any]) -> bool:
    """True when the durable transcript ends mid-turn with no honest reply marker."""
    if chunk_type in ("user_message", "tool_call"):
        return True
    if chunk_type == "assistant_message":
        content = str(payload.get("content") or "")
        if payload.get("interrupted") is True:
            return False
        lowered = content.lower()
        if "turn interrupted" in lowered or "[interrupted]" in lowered:
            return False
        # A persisted assistant reply is either a final answer or intermediate
        # tool-call text; do not append a duplicate marker over a completed answer.
        return False
    return False


async def _latest_transcript_chunk(
    connection: Any, session_id: uuid.UUID
) -> tuple[str | None, dict]:
    row = await connection.fetchrow(
        """
        SELECT chunk_type, payload_msgpack
        FROM context_chunks
        WHERE session_id = $1
          AND chunk_type IN ('user_message', 'assistant_message', 'tool_call', 'compression_summary')
        ORDER BY created_at DESC NULLS LAST, event_seq DESC NULLS LAST, id DESC
        LIMIT 1
        """,
        session_id,
    )
    if row is None:
        return None, {}
    payload: dict[str, Any] = {}
    raw = row["payload_msgpack"]
    if raw:
        try:
            decoded = msgpack.unpackb(raw, raw=False)
            if isinstance(decoded, dict):
                payload = decoded
        except Exception:
            payload = {}
    return str(row["chunk_type"]), payload


def _claim_reclaimable(
    *,
    owner: str | None,
    instance: str | None,
    expires_at: Any,
    db_now: Any,
    dead_ids: set[str],
) -> bool:
    if not owner:
        return False
    from machina.core import instances

    if instance and instance == instances.INSTANCE_ID:
        # This live process still owns the claim; never self-reap while alive.
        return False
    if instance and instance in dead_ids:
        return True
    if expires_at is not None and db_now is not None and expires_at <= db_now:
        return True
    return False


async def _reconcile_one(
    session_id: uuid.UUID, dead_ids: set[str], db: Any
) -> dict[str, Any] | None:
    async with db.acquire() as connection:
        async with connection.transaction():
            row = await connection.fetchrow(
                """
                SELECT id, agent_id, claim_owner, claim_kind, claim_instance,
                       claim_expires_at, clock_timestamp() AS db_now
                FROM sessions
                WHERE id = $1
                FOR UPDATE
                """,
                session_id,
            )
            if row is None:
                return None
            owner = str(row["claim_owner"] or "")
            kind = str(row["claim_kind"] or "")
            instance = str(row["claim_instance"] or "")
            if not _claim_reclaimable(
                owner=owner,
                instance=instance,
                expires_at=row["claim_expires_at"],
                db_now=row["db_now"],
                dead_ids=dead_ids,
            ):
                return None
            released = await connection.fetchval(
                """
                UPDATE sessions
                SET claim_owner = NULL, claim_kind = NULL,
                    claim_instance = NULL, claim_expires_at = NULL
                WHERE id = $1 AND claim_owner = $2
                RETURNING id
                """,
                session_id,
                owner,
            )
            if not released:
                return None
            turn_id = ""
            if kind == "turn":
                parts = owner.split(":", 2)
                if len(parts) >= 2 and parts[0] == "turn":
                    turn_id = parts[1]
            marker_written = False
            if kind == "turn":
                chunk_type, payload = await _latest_transcript_chunk(connection, session_id)
                if _needs_interruption_marker(chunk_type, payload):
                    from machina.core.context import context_manager

                    marker_id = str(uuid.uuid4())
                    await context_manager.add_chunks_batch(
                        [
                            {
                                "id": marker_id,
                                "session_id": session_id,
                                "agent_id": str(row["agent_id"] or "harness"),
                                "chunk_type": "assistant_message",
                                "payload": {
                                    "content": INTERRUPTION_MARKER_TEXT,
                                    "recovery": "restart",
                                    "turn_id": turn_id,
                                },
                                "token_count": 24,
                            }
                        ],
                        connection=connection,
                    )
                    marker_written = True
            approvals = await connection.fetch(
                """
                UPDATE permission_approvals
                SET status = 'cancelled', resolved_at = now()
                WHERE session_id = $1 AND status = 'pending'
                RETURNING request_id
                """,
                session_id,
            )
            workers = await connection.fetch(
                """
                UPDATE agent_messages
                SET status = 'interrupted',
                    response = COALESCE(NULLIF(response, ''), $2),
                    completed_at = now()
                WHERE child_session_id = $1
                  AND status IN ('running', 'queued', 'pending', 'waiting_approval')
                RETURNING id
                """,
                session_id,
                WORKER_INTERRUPTED_TEXT,
            )
            await connection.execute(
                """
                UPDATE plan_tasks t
                SET status = 'blocked', updated_at = now()
                FROM resident_goals g
                WHERE t.goal_id = g.id
                  AND g.heartbeat_worker_id = $1
                  AND t.status = 'running'
                """,
                session_id,
            )
            steering = await connection.fetchval(
                "SELECT count(*) FROM session_steering WHERE session_id = $1", session_id
            )
            return {
                "sessionId": str(session_id),
                "claimKind": kind,
                "turnId": turn_id,
                "interrupted": kind == "turn",
                "markerWritten": marker_written,
                "cancelledApprovals": len(approvals),
                "workersInterrupted": len(workers),
                "queuedSteering": int(steering or 0),
            }


async def _close_orphaned_worker_rows(db: Any) -> int:
    try:
        rows = await db.fetch(
            """
            UPDATE agent_messages AS m
            SET status = 'interrupted',
                response = COALESCE(NULLIF(m.response, ''), $1),
                completed_at = now()
            WHERE m.status IN ('running', 'queued', 'pending', 'waiting_approval')
              AND m.created_at < clock_timestamp() - interval '2 seconds'
              AND NOT EXISTS (
                  SELECT 1 FROM sessions s
                  WHERE s.id = m.child_session_id
                    AND s.claim_owner IS NOT NULL
                    AND s.claim_expires_at > clock_timestamp()
              )
              AND NOT EXISTS (
                  SELECT 1 FROM sessions p
                  WHERE p.id = m.session_id
                    AND p.claim_owner IS NOT NULL
                    AND p.claim_expires_at > clock_timestamp()
              )
            RETURNING m.id
            """,
            WORKER_INTERRUPTED_TEXT,
        )
        return len(rows)
    except Exception as error:
        record_failure("recovery.orphaned_workers", error)
        return 0


async def reconcile_restart_state(
    *,
    session_id: uuid.UUID | str | None = None,
    max_sessions: int = 200,
) -> dict[str, Any]:
    """Reconcile durable state left by a dead/restarted process.

    Safe and idempotent: live claims and already-reconciled turns are left
    untouched. Returns a bounded, redaction-safe report for the caller.
    """
    db = _database()
    base: dict[str, Any] = {
        "database": "ready" if getattr(db, "connected", False) else "unavailable",
        "deadInstances": 0,
        "sessions": [],
        "counts": {
            "sessions": 0,
            "interrupted": 0,
            "markersWritten": 0,
            "approvalsCancelled": 0,
            "workersInterrupted": 0,
            "orphanedWorkers": 0,
            "turnEventsReconciled": 0,
        },
    }
    if not getattr(db, "connected", False):
        return base
    from machina.core import instances

    try:
        dead = await instances.dead_instance_ids(db)
    except Exception as error:
        record_failure("recovery.dead_instances", error)
        dead = []
    base["deadInstances"] = len(dead)
    dead_set = set(dead)

    identifiers: list[uuid.UUID] = []
    try:
        if session_id is not None:
            identifiers = [uuid.UUID(str(session_id))]
        else:
            rows = await db.fetch(
                """
                SELECT id
                FROM sessions
                WHERE claim_owner IS NOT NULL
                  AND (
                      (claim_instance IS NOT NULL AND claim_instance = ANY($1::text[]))
                      OR (claim_expires_at IS NOT NULL
                          AND claim_expires_at <= clock_timestamp())
                  )
                ORDER BY last_activity DESC NULLS LAST, id
                LIMIT $2
                """,
                dead,
                max(1, int(max_sessions)),
            )
            identifiers = [row["id"] for row in rows]
    except Exception as error:
        record_failure("recovery.scan_sessions", error)
        identifiers = []

    entries: list[dict[str, Any]] = []
    for identifier in identifiers:
        try:
            entry = await _reconcile_one(identifier, dead_set, db)
        except Exception as error:
            record_failure("recovery.reconcile_session", error)
            continue
        if entry is not None:
            entries.append(entry)

    orphaned = 0
    turn_events_reconciled = 0
    if session_id is None:
        orphaned = await _close_orphaned_worker_rows(db)
        try:
            from machina.core.turn_events import reconcile_interrupted_turns

            turn_events_reconciled = await reconcile_interrupted_turns()
        except Exception:
            turn_events_reconciled = 0
        try:
            await instances.prune_old_instances(db)
        except Exception:
            pass
    counts = base["counts"]
    counts["sessions"] = len(entries)
    counts["interrupted"] = sum(1 for item in entries if item["interrupted"])
    counts["markersWritten"] = sum(1 for item in entries if item["markerWritten"])
    counts["approvalsCancelled"] = sum(item["cancelledApprovals"] for item in entries)
    counts["workersInterrupted"] = sum(item["workersInterrupted"] for item in entries)
    counts["orphanedWorkers"] = orphaned
    counts["turnEventsReconciled"] = turn_events_reconciled
    base["sessions"] = entries
    return base


async def recover_stale_session_claim(session_id: uuid.UUID | str) -> dict[str, Any] | None:
    """Reconcile one session before retrying claim acquisition; None if live/free."""
    try:
        report = await reconcile_restart_state(session_id=session_id, max_sessions=1)
    except Exception as error:
        record_failure("recovery.recover_session", error)
        return None
    sessions = report.get("sessions") or []
    return sessions[0] if sessions else None


def _guard_memory_request(now: float) -> None:
    cutoff_hour = now - 3600.0
    recent = [stamp for stamp in _memory_restart_times if stamp > cutoff_hour]
    if len(recent) >= MAX_RESTART_REQUESTS_PER_HOUR:
        raise RestartRequestError(
            f"runtime restart limit reached ({MAX_RESTART_REQUESTS_PER_HOUR} per hour); "
            "fix the underlying issue before requesting another restart"
        )
    if recent:
        elapsed = now - max(recent)
        if elapsed < RESTART_COOLDOWN_SECONDS:
            remaining = max(1, int(RESTART_COOLDOWN_SECONDS - elapsed) + 1)
            raise RestartRequestError(
                f"runtime restart requested moments ago; {remaining}s cooldown remains "
                "to prevent restart loops"
            )
    recent.append(now)
    _memory_restart_times[:] = recent


async def request_runtime_restart(
    *,
    session_id: uuid.UUID | str | None = None,
    turn_id: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Record and return a durable restart request after loop-guard checks."""
    text = _clean_reason(reason)
    request_id = uuid.uuid4().hex
    db = _database()
    if getattr(db, "connected", False):
        sid: uuid.UUID | None = None
        if session_id is not None:
            try:
                sid = uuid.UUID(str(session_id))
            except (TypeError, ValueError):
                raise RestartRequestError("sessionId must be a UUID") from None
        try:
            async with db.acquire() as connection:
                async with connection.transaction():
                    await connection.execute(
                        "SELECT pg_advisory_xact_lock(hashtext('machina:runtime_restart_request'))"
                    )
                    row = await connection.fetchrow(
                        """
                        SELECT
                            count(*) FILTER (
                                WHERE created_at > clock_timestamp() - interval '1 hour'
                            ) AS hour_count,
                            max(created_at) AS last_at,
                            EXTRACT(EPOCH FROM (clock_timestamp() - max(created_at))) AS since_last
                        FROM runtime_restart_requests
                        """
                    )
                    hour_count = int((row or {}).get("hour_count") or 0)
                    since = (row or {}).get("since_last")
                    if hour_count >= MAX_RESTART_REQUESTS_PER_HOUR:
                        raise RestartRequestError(
                            f"runtime restart limit reached ({MAX_RESTART_REQUESTS_PER_HOUR} "
                            "per hour); fix the underlying issue before requesting another restart"
                        )
                    if since is not None and float(since) < RESTART_COOLDOWN_SECONDS:
                        remaining = max(1, int(RESTART_COOLDOWN_SECONDS - float(since)) + 1)
                        raise RestartRequestError(
                            f"runtime restart requested moments ago; {remaining}s cooldown "
                            "remains to prevent restart loops"
                        )
                    await connection.execute(
                        "DELETE FROM runtime_restart_requests "
                        "WHERE created_at < clock_timestamp() - interval '7 days'"
                    )
                    created = await connection.fetchval(
                        """
                        INSERT INTO runtime_restart_requests
                            (request_id, session_id, turn_id, reason, status)
                        VALUES ($1, $2, $3, $4, 'pending')
                        RETURNING created_at
                        """,
                        request_id,
                        sid,
                        str(turn_id or "")[:64],
                        text,
                    )
            return {
                "requestId": request_id,
                "reason": text,
                "status": "pending",
                "createdAt": created.isoformat() if created else datetime.now(UTC).isoformat(),
                "cooldownSeconds": RESTART_COOLDOWN_SECONDS,
            }
        except RestartRequestError:
            raise
        except Exception as error:
            record_failure("recovery.restart_request", error)
    with _memory_restart_lock:
        _guard_memory_request(time.monotonic())
    return {
        "requestId": request_id,
        "reason": text,
        "status": "pending",
        "createdAt": datetime.now(UTC).isoformat(),
        "cooldownSeconds": RESTART_COOLDOWN_SECONDS,
    }
