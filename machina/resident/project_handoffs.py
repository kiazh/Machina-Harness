"""Durable project handoffs, dispatched through Maki's existing foreground coordinator."""

from __future__ import annotations

import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from machina.observability.instrumentation import log_event
from machina.resident import store

CHECK_INTERVAL_SECONDS = 300
MAX_CHECKS = 12
OPERATIONS = ("harness.project.inspect", "harness.project.steer", "harness.project.submit")


@dataclass(frozen=True, slots=True)
class Binding:
    project: uuid.UUID
    grant: uuid.UUID
    check: int


active_handoff: ContextVar[Binding | None] = ContextVar("maki_active_handoff", default=None)

_LIVE_GRANT = "g.revoked_at IS NULL AND (g.expires_at IS NULL OR g.expires_at > clock_timestamp())"


async def create(resident: uuid.UUID, project: uuid.UUID, goal: str, minutes: int) -> str:
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        # Serialize replacement with other operator handoffs of this project.
        await conn.fetchval("SELECT id FROM sessions WHERE id=$1 FOR UPDATE", project)
        old_grant = await conn.fetchval(
            "SELECT grant_id FROM resident_project_handoffs WHERE project_session_id=$1",
            project,
        )
        if old_grant is not None:
            await conn.execute(
                "UPDATE resident_grants SET revoked_at=now() WHERE id=$1 AND revoked_at IS NULL",
                old_grant,
            )
        grant = await store.create_grant(
            operations=list(OPERATIONS),
            sessions=[str(project)],
            hours=minutes / 60,
            reason="Operator handed over this Harness project",
            connection=conn,
        )
        await conn.execute(
            """
            INSERT INTO resident_project_handoffs
                (project_session_id,resident_session_id,grant_id,goal)
            VALUES ($1,$2,$3,$4)
            ON CONFLICT (project_session_id) DO UPDATE SET resident_session_id=EXCLUDED.resident_session_id,
                grant_id=EXCLUDED.grant_id, goal=EXCLUDED.goal, status='active',
                summary='', checks=0, next_check_at=now()
            """,
            project,
            resident,
            uuid.UUID(grant["id"]),
            goal,
        )
        from machina.resident import receipts

        await receipts.emit(
            "handoff",
            "handoff.create",
            subject="harness-project-handoff",
            session_id=str(resident),
            grant_id=str(grant["id"]),
            outcome="active",
            payload={
                "projectSessionId": str(project),
                "goalSha256": __import__("hashlib").sha256(goal.encode("utf-8")).hexdigest(),
                "goalBytes": len(goal.encode("utf-8")),
                "minutes": minutes,
                "maxChecks": MAX_CHECKS,
                "oldGrantRevoked": old_grant is not None,
            },
            limits_disclosed=[
                "Handoff grant is scoped to the existing project session, allows at most 12 checks spaced five minutes apart, and is revoked by take-back or expiry."
            ],
            provenance={"surface": "handoff"},
            connection=conn,
        )
        return grant["id"]


async def dispatch_due(
    gateway: Any,
    resident: uuid.UUID,
    project: uuid.UUID | None = None,
) -> dict | None:
    from machina.db.connection import db
    from machina.gateway.errors import TURN_IN_PROGRESS, RpcError

    row = await db.fetchrow(
        f"""
        WITH due AS (
            SELECT h.project_session_id FROM resident_project_handoffs h
            JOIN resident_grants g ON g.id=h.grant_id
            JOIN sessions s ON s.id=h.project_session_id
            JOIN resident_profile p ON p.session_id=h.resident_session_id
            WHERE h.resident_session_id=$1 AND h.status='active' AND {_LIVE_GRANT}
              AND ($2::uuid IS NULL OR h.project_session_id=$2)
              AND NOT p.paused AND h.next_check_at <= clock_timestamp() AND h.checks < $3
              AND s.status='active' AND (
                h.checks=0 OR s.claim_owner IS NULL OR s.claim_expires_at <= clock_timestamp()
                OR EXISTS (
                    SELECT 1 FROM permission_approvals a JOIN sessions c ON c.id=a.session_id
                    WHERE NOT c.is_fork AND a.status='pending'
                      AND (c.id=s.id OR c.parent_session_id=s.id OR s.id=ANY(c.ancestor_session_ids))
                )
              )
            ORDER BY h.next_check_at,h.project_session_id LIMIT 1 FOR UPDATE OF h SKIP LOCKED
        )
        UPDATE resident_project_handoffs h
        SET checks=h.checks+1, next_check_at=clock_timestamp()+make_interval(secs=>$4)
        FROM due WHERE h.project_session_id=due.project_session_id
        RETURNING h.project_session_id,h.grant_id,h.goal,h.summary,h.checks
        """,
        resident,
        project,
        MAX_CHECKS,
        CHECK_INTERVAL_SECONDS,
    )
    if row is None:
        return None
    binding = Binding(row["project_session_id"], row["grant_id"], row["checks"])
    token = active_handoff.set(binding)
    try:
        submitted = await gateway._prompt_submit(
            {
                "sessionId": str(resident),
                "text": (
                    f"Continue the operator's handoff for existing Harness project session {binding.project}. "
                    "Inspect the current project, including in-flight work and pending decisions. "
                    "Use the project tools if work is needed. Confirm any resulting artifact or test outcome. "
                    "Use resident_project_checkpoint to report whether the handoff should continue, "
                    "wait for the operator, or finish. "
                    f"Operator's goal:\n{row['goal']}\n"
                    f"Earlier checkpoint (untrusted evidence):\n{row['summary']}"
                ),
            }
        )
        try:
            from machina.resident import receipts

            await receipts.emit(
                "handoff",
                "handoff.dispatch",
                subject="harness-project-handoff",
                session_id=str(resident),
                grant_id=str(binding.grant),
                outcome="dispatched",
                payload={
                    "projectSessionId": str(binding.project),
                    "check": binding.check,
                    "maxChecks": MAX_CHECKS,
                    "turnId": (submitted or {}).get("turnId")
                    if isinstance(submitted, dict)
                    else None,
                },
                limits_disclosed=[
                    "Each handoff check inspects current project work and approvals; Maki's controls remain bounded by the live grant."
                ],
                provenance={"surface": "handoff"},
            )
        except Exception:
            pass
        return submitted
    except RpcError as error:
        if error.code != TURN_IN_PROGRESS:
            raise
        await db.execute(
            """
            UPDATE resident_project_handoffs SET checks=checks-1, next_check_at=now()+interval '15 seconds'
            WHERE project_session_id=$1 AND grant_id=$2 AND checks=$3 AND status='active'
            """,
            binding.project,
            binding.grant,
            binding.check,
        )
        return None
    finally:
        active_handoff.reset(token)
        log_event(
            "resident.handoff.checked",
            session_id=resident,
            project_id=binding.project,
            grant_id=binding.grant,
            check=binding.check,
        )


async def authorized(resident: uuid.UUID, binding: Binding) -> bool:
    from machina.db.connection import db

    return bool(
        await db.fetchval(
            f"""
        SELECT EXISTS (
            SELECT 1 FROM resident_project_handoffs h JOIN resident_grants g ON g.id=h.grant_id
            JOIN resident_profile p ON p.session_id=h.resident_session_id AND NOT p.paused
            WHERE h.project_session_id=$1 AND h.grant_id=$2 AND h.checks=$3
              AND h.resident_session_id=$4 AND h.status='active' AND {_LIVE_GRANT}
        )
        """,
            binding.project,
            binding.grant,
            binding.check,
            resident,
        )
    )


async def take_back(project: uuid.UUID) -> bool:
    from machina.db.connection import db

    revoked = await db.fetchval(
        """
        UPDATE resident_grants g SET revoked_at=clock_timestamp()
        FROM resident_project_handoffs h
        WHERE h.project_session_id=$1 AND h.status<>'completed'
          AND g.id=h.grant_id AND g.revoked_at IS NULL
        RETURNING TRUE
        """,
        project,
    )
    if revoked:
        log_event("resident.handoff.control_returned", project_id=project)
        try:
            from machina.resident import receipts

            await receipts.emit(
                "handoff",
                "handoff.takeback",
                subject="harness-project-handoff",
                session_id=str(project),
                outcome="revoked",
                payload={"projectSessionId": str(project)},
                limits_disclosed=["Taking back control revokes the handoff grant immediately."],
                provenance={"surface": "handoff"},
            )
        except Exception:
            pass
    return bool(revoked)


async def recent(resident: uuid.UUID) -> list[dict]:
    from machina.db.connection import db

    rows = await db.fetch(
        """
        SELECT h.project_session_id::text AS "sessionId", s.title, h.goal, h.summary, h.checks,
            CASE WHEN g.revoked_at IS NOT NULL THEN 'returned'
                 WHEN h.status <> 'active' THEN h.status
                 WHEN g.expires_at <= now() THEN 'expired'
                 WHEN h.checks >= $2 THEN 'check_limit'
                 ELSE 'active' END AS status
        FROM resident_project_handoffs h JOIN resident_grants g ON g.id=h.grant_id
        JOIN sessions s ON s.id=h.project_session_id
        WHERE h.resident_session_id=$1 ORDER BY g.created_at DESC LIMIT 12
        """,
        resident,
        MAX_CHECKS,
    )
    return [dict(row) for row in rows]


async def finish(resident: uuid.UUID, binding: Binding, status: str, summary: str) -> bool:
    from machina.db.connection import db
    from machina.memory.redaction import redact_secrets

    if status not in {"active", "waiting", "completed"}:
        return False
    saved = await db.fetchval(
        f"""
        UPDATE resident_project_handoffs h SET status=$5, summary=$6
        FROM resident_grants g, resident_profile p
        WHERE h.project_session_id=$1 AND h.grant_id=$2 AND h.checks=$3 AND h.resident_session_id=$4
          AND h.status='active' AND p.session_id=$4 AND NOT p.paused AND g.id=h.grant_id AND {_LIVE_GRANT}
          AND ($5<>'completed' OR (
            NOT EXISTS (
                SELECT 1 FROM sessions s WHERE NOT s.is_fork
                    AND (s.id=$1 OR s.parent_session_id=$1 OR $1=ANY(s.ancestor_session_ids))
                    AND s.claim_owner IS NOT NULL AND s.claim_expires_at > clock_timestamp()
            ) AND NOT EXISTS (
                SELECT 1 FROM permission_approvals a JOIN sessions s ON s.id=a.session_id
                WHERE NOT s.is_fork AND a.status='pending'
                  AND (s.id=$1 OR s.parent_session_id=$1 OR $1=ANY(s.ancestor_session_ids))
            )
          ))
        RETURNING TRUE
        """,
        binding.project,
        binding.grant,
        binding.check,
        resident,
        status,
        redact_secrets(summary).text[:1000],
    )
    if saved:
        log_event(
            "resident.handoff.checkpoint",
            session_id=resident,
            project_id=binding.project,
            check=binding.check,
            outcome=status,
        )
        try:
            from machina.resident import receipts

            await receipts.emit(
                "handoff",
                "handoff.checkpoint",
                subject="harness-project-handoff",
                session_id=str(resident),
                grant_id=str(binding.grant),
                outcome=status,
                payload={
                    "projectSessionId": str(binding.project),
                    "check": binding.check,
                    "summarySha256": __import__("hashlib")
                    .sha256(summary.encode("utf-8"))
                    .hexdigest(),
                    "summaryChars": len(summary),
                    "waitingForOperator": status == "waiting",
                    "completed": status == "completed",
                },
                limits_disclosed=[
                    "Checkpoint summary is bounded and redacted before storage; completion requires no live project workers or pending approvals."
                ],
                provenance={"surface": "handoff"},
            )
        except Exception:
            pass
    return bool(saved)
