"""Durable operator follow-ups for the existing Harness turn inbox."""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg

from machina.core.steering import SteeringItem

# Check the database clock after taking the session lock. An expired turn
# cannot enqueue or consume a message even when it waited on an unchanged row.
_OWNED_TURN = """
    WITH turn AS MATERIALIZED (
        SELECT claim_owner, claim_expires_at FROM sessions WHERE id=$1 AND claim_kind='turn'
        FOR UPDATE
    )
    SELECT TRUE FROM turn WHERE claim_owner=$2 AND claim_expires_at>clock_timestamp()
"""


async def enqueue(
    session_id: uuid.UUID, turn_owner: str, text: str
) -> tuple[str, list[SteeringItem]] | None:
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        if not await conn.fetchval(_OWNED_TURN, session_id, turn_owner):
            return None
        count = await conn.fetchval(
            "SELECT count(*) FROM session_steering WHERE session_id=$1", session_id
        )
        if count >= 32:
            raise ValueError("steering queue is full (32 messages)")
        identifier = await conn.fetchval(
            "INSERT INTO session_steering (session_id,turn_owner,body) VALUES ($1,$2,$3) RETURNING id",
            session_id,
            turn_owner,
            text,
        )
        return identifier.hex, await queued(session_id, connection=conn)


async def queued(
    session_id: uuid.UUID, *, connection: asyncpg.Connection | None = None
) -> list[SteeringItem]:
    from machina.db.connection import db

    rows = await (connection if connection is not None else db).fetch(
        "SELECT id,body,turn_owner FROM session_steering WHERE session_id=$1 ORDER BY position LIMIT 32",
        session_id,
    )
    return [SteeringItem(row["id"].hex, row["body"], row["turn_owner"]) for row in rows]


async def change(session_id: uuid.UUID, identifier: str, text: str | None) -> bool:
    from machina.db.connection import db

    try:
        message_id = uuid.UUID(identifier)
    except ValueError:
        return False
    if text is None:
        return bool(
            await db.fetchval(
                "DELETE FROM session_steering WHERE session_id=$1 AND id=$2 RETURNING TRUE",
                session_id,
                message_id,
            )
        )
    return bool(
        await db.fetchval(
            "UPDATE session_steering SET body=$3 WHERE session_id=$1 AND id=$2 RETURNING TRUE",
            session_id,
            message_id,
            text,
        )
    )


async def has_exact(session_id: uuid.UUID, identifier: uuid.UUID, text: str) -> bool:
    from machina.db.connection import db

    return bool(
        await db.fetchval(
            "SELECT TRUE FROM session_steering WHERE session_id=$1 AND id=$2 AND body=$3",
            session_id,
            identifier,
            text,
        )
    )


async def deliver_turn(session_id: uuid.UUID, turn_owner: str, agent_id: str) -> list[SteeringItem]:
    from machina.core.assembler import get_token_count
    from machina.core.context import context_manager
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        if not await conn.fetchval(_OWNED_TURN, session_id, turn_owner):
            return []
        rows = await conn.fetch(
            """SELECT id,body FROM session_steering
               WHERE session_id=$1 AND turn_owner=$2 ORDER BY position LIMIT 32 FOR UPDATE""",
            session_id,
            turn_owner,
        )
        if not rows or not await conn.fetchval(_OWNED_TURN, session_id, turn_owner):
            return []
        for row in rows:
            await context_manager.add_chunk(
                session_id,
                agent_id,
                "user_message",
                {"content": row["body"], "steering_id": row["id"].hex},
                token_count=get_token_count(row["body"]),
                connection=conn,
            )
        await conn.execute(
            "DELETE FROM session_steering WHERE session_id=$1 AND id=ANY($2::uuid[])",
            session_id,
            [row["id"] for row in rows],
        )
        return [SteeringItem(row["id"].hex, row["body"], turn_owner) for row in rows]


async def record_followup(
    session_id: uuid.UUID,
    turn_owner: str,
    identifier: uuid.UUID,
    agent_id: str,
    payload: dict[str, Any],
    token_count: int,
) -> list[SteeringItem] | None:
    from machina.core.context import context_manager
    from machina.db.connection import db

    async with db.acquire() as conn, conn.transaction():
        if not await conn.fetchval(_OWNED_TURN, session_id, turn_owner):
            return None
        earlier = await conn.fetchrow(
            """SELECT turn_owner,position FROM session_steering
               WHERE session_id=$1 AND id=$2 AND body=$3 FOR UPDATE""",
            session_id,
            identifier,
            payload["content"],
        )
        if earlier is None or not await conn.fetchval(_OWNED_TURN, session_id, turn_owner):
            return None
        await context_manager.add_chunk(
            session_id,
            agent_id,
            "user_message",
            {**payload, "steering_id": identifier.hex},
            token_count=token_count,
            connection=conn,
        )
        await conn.execute(
            "DELETE FROM session_steering WHERE session_id=$1 AND id=$2", session_id, identifier
        )
        await conn.execute(
            """UPDATE session_steering SET turn_owner=$2
               WHERE session_id=$1 AND turn_owner=$3 AND position>$4""",
            session_id,
            turn_owner,
            earlier["turn_owner"],
            earlier["position"],
        )
        return await queued(session_id, connection=conn)
