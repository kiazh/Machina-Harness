"""Fenced delivery of Maki's project guidance across gateway processes."""

from __future__ import annotations

import uuid

from machina.resident import store

OPERATION = "harness.project.steer"

_LOCKED_TURN = """
    SELECT claim_owner FROM sessions WHERE id=$1 AND claim_kind='turn'
        AND claim_expires_at > clock_timestamp() FOR UPDATE
"""


async def enqueue(resident_session: uuid.UUID, project: uuid.UUID, text: str) -> str:
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        owner = await conn.fetchval(_LOCKED_TURN, project)
        if not owner:
            raise store.ResidentError("The project changed turns. Inspect it again.")
        profile = await conn.fetchrow(
            "SELECT session_id, paused FROM resident_profile WHERE profile_key=$1 FOR SHARE",
            store.DEFAULT_PROFILE_KEY,
        )
        if not profile or profile["paused"] or profile["session_id"] != resident_session:
            raise store.ResidentError("Maki is paused or its session changed.")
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
        grants = await conn.fetch(
            """
            SELECT * FROM resident_grants
            WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > clock_timestamp())
              AND (scope->'operations') ? $1 AND (scope->'sessions') ? $2
            ORDER BY created_at DESC FOR UPDATE
            """,
            OPERATION,
            str(project),
        )
        grant = next(
            (
                row
                for row in grants
                if store.grant_allows(dict(row), operation=OPERATION, session_id=str(project))
            ),
            None,
        )
        if grant is None:
            raise store.ResidentError("No active grant covers steering this Harness project.")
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
            grant["id"],
            owner,
            text.strip(),
        )
        await conn.execute(
            "UPDATE resident_grants SET actions_used=actions_used+1 WHERE id=$1", grant["id"]
        )
        await store.log_action(
            OPERATION,
            grant_id=str(grant["id"]),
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
            "SELECT TRUE FROM resident_grants WHERE id=$1 AND revoked_at IS NULL "
            "AND (expires_at IS NULL OR expires_at > clock_timestamp()) FOR SHARE",
            row["grant_id"],
        )
        if (
            not grant_live
            or not profile
            or profile["paused"]
            or profile["session_id"] != row["resident_session_id"]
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
