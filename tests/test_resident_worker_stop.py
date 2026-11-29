"""Emergency stop fences resident workers across gateways."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from machina.core.turns import owns_claim, renew_turn
from machina.gateway.features.resident import resident_kill
from machina.permissions.broker import ApprovalDenied, PermissionBroker
from machina.permissions.policy import build_request
from machina.permissions.store import live_execution_claim
from machina.resident import desktop, store


@pytest.mark.asyncio
@pytest.mark.parametrize("natural_expiry", [False, True], ids=["fenced", "expired"])
async def test_renewal_already_waiting_for_the_row_cannot_undo_a_fence(
    disposable_postgres, monkeypatch, natural_expiry
):
    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    saved = await database.fetchrow(
        """
        INSERT INTO sessions (agent_id,claim_owner,claim_kind,claim_expires_at)
        VALUES ('harness','worker-token','turn',clock_timestamp()+make_interval(secs=>$1))
        RETURNING id,claim_expires_at
        """,
        2 if natural_expiry else 120,
    )
    session = saved["id"]
    renewal = None
    try:
        async with database.acquire() as conn, conn.transaction():
            await conn.fetchval("SELECT id FROM sessions WHERE id=$1 FOR UPDATE", session)
            async with database.acquire() as waiting_connection:
                waiting_pid = await waiting_connection.fetchval("SELECT pg_backend_pid()")
            renewal = asyncio.create_task(renew_turn(session, "worker-token"))
            async with asyncio.timeout(3):
                while not await conn.fetchval(
                    "SELECT pg_backend_pid()=ANY(pg_blocking_pids($1))", waiting_pid
                ):
                    assert not renewal.done(), "The renewal did not wait for the session row"
                    await asyncio.sleep(0.01)
            if natural_expiry:
                await conn.execute(
                    "SELECT pg_sleep_until($1::timestamptz)", saved["claim_expires_at"]
                )
            else:
                await conn.execute(
                    "UPDATE sessions SET claim_expires_at=clock_timestamp() WHERE id=$1", session
                )
        assert not await renewal
        assert not await owns_claim(session, "worker-token")
    finally:
        if renewal is not None and not renewal.done():
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)


@pytest.mark.asyncio
async def test_emergency_stop_fences_only_maki_descendants(disposable_postgres, monkeypatch):
    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr("machina.core.session.db", database)
    monkeypatch.setattr(store, "db", database)

    async def session(parent=None):
        return await database.fetchval(
            """INSERT INTO sessions(agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
               VALUES ('harness',$1,'worker-token','turn',now()+interval '1 minute') RETURNING id""",
            parent,
        )

    maki, harness = await session(), await session()
    child, ordinary = await session(maki), await session(harness)
    await database.execute(
        """INSERT INTO permission_approvals
               (request_id,session_id,agent_id,principal,operation,target,digest,status)
           VALUES ('maki-preview',$1,'harness','tui','process.exec','','digest','approved'),
                  ('maki-claimed',$1,'harness','tui','process.exec','','digest','claimed'),
                  ('harness-preview',$2,'harness','tui','process.exec','','digest','approved')""",
        child,
        ordinary,
    )
    await store.update_profile(session_id=str(maki), autonomy_mode="full")
    gateway = MagicMock(_maki_daemon=None, _prompt_cancel=AsyncMock())
    assert (await resident_kill(gateway, {}))["paused"]
    gateway._prompt_cancel.assert_awaited_once_with({"sessionId": str(maki)})
    assert (await store.get_profile())["autonomy_mode"] == "ask"
    assert not await owns_claim(child, "worker-token")
    assert await owns_claim(ordinary, "worker-token")
    decisions = await database.fetch("SELECT request_id,status FROM permission_approvals")
    assert {row["request_id"]: row["status"] for row in decisions} == {
        "maki-preview": "cancelled",
        "maki-claimed": "claimed",
        "harness-preview": "approved",
    }

    token = desktop.worker_turn.set((child, "worker-token"))
    try:
        req = build_request(
            operation="context.read",
            agent_id="harness",
            tool="list_agents",
            session_id=str(child),
            mode="ask",
        )
        req.digest = "digest"
        assert not await live_execution_claim("maki-claimed", req)
        with pytest.raises(ApprovalDenied, match="no longer owns"):
            await PermissionBroker().guard(req)
    finally:
        desktop.worker_turn.reset(token)
