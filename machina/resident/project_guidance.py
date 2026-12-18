"""Fenced delivery of Maki's project guidance across gateway processes."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import asyncpg

from machina.resident import store

if TYPE_CHECKING:
    from machina.resident.project_handoffs import Binding

OPERATION = "harness.project.steer"
SUBMIT_OPERATION = "harness.project.submit"

_LOCKED_TURN = """
    WITH owned_turn AS MATERIALIZED (
        SELECT claim_owner,claim_expires_at FROM sessions WHERE id=$1 AND claim_kind='turn'
            AND status='active' AND agent_id='harness' AND NOT is_fork
            AND parent_session_id IS NULL FOR UPDATE
    )
    SELECT claim_owner FROM owned_turn WHERE claim_expires_at > clock_timestamp()
"""


async def _require_profile(conn: asyncpg.Connection, resident_session: uuid.UUID) -> None:
    profile = await conn.fetchrow(
        "SELECT session_id, paused FROM resident_profile WHERE profile_key=$1 FOR SHARE",
        store.DEFAULT_PROFILE_KEY,
    )
    if not profile or profile["paused"] or profile["session_id"] != resident_session:
        raise store.ResidentError("Maki is paused or its session changed.")


async def _grant(
    conn: asyncpg.Connection,
    resident_session: uuid.UUID,
    project: uuid.UUID,
    operation: str,
    binding: Binding | None,
) -> uuid.UUID:
    rows = await conn.fetch(
        """
        SELECT * FROM resident_grants
        WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())
          AND (scope->'operations') ? $1 AND (scope->'sessions') ? $2
          AND ($3::uuid IS NULL OR id=$3)
        ORDER BY created_at DESC FOR UPDATE
        """,
        operation,
        str(project),
        binding.grant if binding else None,
    )
    if binding:
        current = binding.project == project and await conn.fetchval(
            """
            SELECT TRUE FROM resident_project_handoffs
            WHERE project_session_id=$1 AND resident_session_id=$2 AND grant_id=$3
              AND checks=$4 AND status='active' FOR SHARE
            """,
            project,
            resident_session,
            binding.grant,
            binding.check,
        )
        if not current:
            raise store.ResidentError(
                "The scheduled project handoff is no longer active for this session."
            )
    for row in rows:
        if store.grant_allows(dict(row), operation=operation, session_id=str(project)):
            return row["id"]
    raise store.ResidentError("No active grant covers this Harness project action.")


async def _consume(
    conn: asyncpg.Connection, project: uuid.UUID, token: str, grant_id: uuid.UUID
) -> None:
    if await conn.fetchval(_LOCKED_TURN, project) != token:
        raise store.ResidentError("The project changed turns. Inspect it again.")
    used = await conn.fetchval(
        """
        UPDATE resident_grants SET actions_used=actions_used+1
        WHERE id=$1 AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())
          AND (max_actions IS NULL OR actions_used < max_actions) RETURNING TRUE
        """,
        grant_id,
    )
    if not used:
        raise store.ResidentError("No active grant covers this Harness project action.")


async def admit_prompt(
    resident_session: uuid.UUID,
    project: uuid.UUID,
    token: str,
    turn_id: str,
    binding: Binding | None,
) -> None:
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        if await conn.fetchval(_LOCKED_TURN, project) != token:
            raise store.ResidentError("The project changed turns. Inspect it again.")
        await _require_profile(conn, resident_session)
        grant_id = await _grant(conn, resident_session, project, SUBMIT_OPERATION, binding)
        await _consume(conn, project, token, grant_id)
        await store.log_action(
            SUBMIT_OPERATION,
            grant_id=str(grant_id),
            session_id=str(project),
            verdict="accepted",
            detail={"turnId": turn_id},
            connection=conn,
        )


async def enqueue(
    resident_session: uuid.UUID, project: uuid.UUID, text: str, *, binding: Binding | None = None
) -> str:
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        owner = await conn.fetchval(_LOCKED_TURN, project)
        if not owner:
            raise store.ResidentError("The project changed turns. Inspect it again.")
        await _require_profile(conn, resident_session)
        queued = await conn.fetchrow(
            "SELECT turn_owner, grant_id FROM resident_project_guidance WHERE session_id=$1",
            project,
        )
        if queued is not None and queued["turn_owner"] == owner:
            if await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM resident_grants WHERE id=$1 AND revoked_at IS NULL "
                "AND (expires_at IS NULL OR expires_at > clock_timestamp()))",
                queued["grant_id"],
            ):
                raise store.ResidentError("Maki already has guidance queued for this turn.")
        grant_id = await _grant(conn, resident_session, project, OPERATION, binding)
        await _consume(conn, project, owner, grant_id)
        receipt = await conn.fetchval(
            """
            INSERT INTO resident_project_guidance
                (session_id,resident_session_id,grant_id,turn_owner,guidance)
            VALUES ($1,$2,$3,$4,$5)
            ON CONFLICT (session_id) DO UPDATE SET resident_session_id=EXCLUDED.resident_session_id,
                grant_id=EXCLUDED.grant_id, turn_owner=EXCLUDED.turn_owner,
                receipt=EXCLUDED.receipt, guidance=EXCLUDED.guidance, created_at=now()
            RETURNING receipt
            """,
            project,
            resident_session,
            grant_id,
            owner,
            text.strip(),
        )
        await store.log_action(
            OPERATION,
            grant_id=str(grant_id),
            session_id=str(project),
            verdict="queued",
            detail={"receipt": str(receipt)},
            connection=conn,
        )
        return str(receipt)


async def pending(project: uuid.UUID, token: str) -> bool:
    from machina.db.connection import db

    return db.connected and bool(
        await db.fetchval(
            """
        SELECT EXISTS (SELECT 1 FROM resident_project_guidance q
            JOIN resident_grants g ON g.id=q.grant_id
            JOIN resident_profile p ON p.session_id=q.resident_session_id
            WHERE q.session_id=$1 AND q.turn_owner=$2 AND NOT p.paused
              AND g.revoked_at IS NULL AND (g.expires_at IS NULL OR g.expires_at > clock_timestamp()))
        """,
            project,
            token,
        )
    )


async def deliver(project: uuid.UUID, token: str, agent_id: str) -> str | None:
    from machina.core.assembler import get_token_count
    from machina.core.context import context_manager
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        if await conn.fetchval(_LOCKED_TURN, project) != token:
            return None
        profile = await conn.fetchrow(
            "SELECT session_id, paused FROM resident_profile WHERE profile_key=$1 FOR SHARE",
            store.DEFAULT_PROFILE_KEY,
        )
        row = await conn.fetchrow(
            "DELETE FROM resident_project_guidance WHERE session_id=$1 AND turn_owner=$2 "
            "RETURNING *",
            project,
            token,
        )
        if not row:
            return None
        grant_live = await conn.fetchval(
            """
            WITH locked_grant AS MATERIALIZED (
                SELECT expires_at FROM resident_grants
                WHERE id=$1 AND revoked_at IS NULL FOR SHARE
            )
            SELECT TRUE FROM locked_grant WHERE expires_at IS NULL OR expires_at > clock_timestamp()
            """,
            row["grant_id"],
        )
        if (
            not grant_live
            or not profile
            or profile["paused"]
            or profile["session_id"] != row["resident_session_id"]
            or await conn.fetchval(_LOCKED_TURN, project) != token
        ):
            return None
        text = "Maki's guidance under the operator's project handoff:\n" + row["guidance"]
        await context_manager.add_chunk(
            project,
            agent_id,
            "user_message",
            {"content": text, "steering_id": str(row["receipt"])},
            token_count=get_token_count(text),
            connection=conn,
        )
        await store.log_action(
            OPERATION,
            grant_id=str(row["grant_id"]),
            session_id=str(project),
            verdict="delivered",
            detail={"receipt": str(row["receipt"])},
            connection=conn,
        )
        return text
