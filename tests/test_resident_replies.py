from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from uuid import uuid4

import pytest

from machina.gateway.errors import RpcError
from machina.gateway.server import Gateway
from machina.resident import runtime, store


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["accept", "reply"])
async def test_expired_turn_cannot_write_a_resident_receipt_after_waiting_for_a_lock(
    disposable_postgres, monkeypatch, operation
):
    database = disposable_postgres
    for module in ("machina.db.connection", "machina.core.context", "machina.resident.store"):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    session_id = await database.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(session_id))
    turn_id = uuid4().hex[:12]
    owner = f"turn:{turn_id}:{uuid4().hex}"
    request_id = uuid4()
    cutoff = await database.fetchval(
        """UPDATE sessions SET claim_owner=$2, claim_kind='turn',
           claim_expires_at=clock_timestamp()+interval '2 seconds' WHERE id=$1
           RETURNING claim_expires_at""",
        session_id,
        owner,
    )

    async def write():
        if operation == "accept":
            return await runtime.prompt_receipt(
                session_id,
                request_id,
                "fixture",
                turn_id=turn_id,
                turn_owner=owner,
            )
        mark = runtime.turn_reply.set(runtime.ReplyReceipt(session_id, turn_id))
        try:
            await runtime.record_turn_reply(session_id, owner, "An expired reply", failed=True)
        finally:
            runtime.turn_reply.reset(mark)

    task = None
    try:
        async with database.acquire() as blocker, blocker.transaction():
            await blocker.fetchval("SELECT id FROM sessions WHERE id=$1 FOR UPDATE", session_id)
            async with database.acquire() as waiting:
                waiting_pid = await waiting.fetchval("SELECT pg_backend_pid()")
            task = asyncio.create_task(write())
            async with asyncio.timeout(3):
                while not await blocker.fetchval(
                    "SELECT pg_backend_pid()=ANY(pg_blocking_pids($1))", waiting_pid
                ):
                    assert not task.done()
                    await asyncio.sleep(0.01)
            await blocker.execute("SELECT pg_sleep_until($1::timestamptz)", cutoff)
        assert await task is None
        assert (
            await database.fetchval(
                "SELECT count(*) FROM context_chunks WHERE session_id=$1", session_id
            )
            == 0
        )
        assert await runtime.prompt_receipt(session_id, request_id, "fixture") is None
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_resident_cancel_is_bound_to_the_session_and_exact_reply(
    disposable_postgres, monkeypatch
):
    from machina.core.turn_lifecycle import TurnLifecycle

    db = disposable_postgres
    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.session",
        "machina.gateway.server",
        "machina.gateway.features.history",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", db)
    monkeypatch.setattr(TurnLifecycle, "schedule_auto_compact", lambda *_: None)
    session_id = await db.fetchval("INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id")
    await store.update_profile(session_id=str(session_id))
    waiting = asyncio.Event()

    class WaitingAgent:
        async def run_stream(self, *_args, **_kwargs):
            waiting.set()
            await asyncio.Event().wait()
            if False:
                yield

    gateway = Gateway(lambda _: None, lambda *_: WaitingAgent(), owns_db=False)
    gateway.db_ready = True
    try:
        accepted = await gateway._prompt_submit(
            {"sessionId": str(session_id), "text": "Wait for a fixture"},
            resident_receipt=True,
        )
        await asyncio.wait_for(waiting.wait(), 3)
        exact = {"sessionId": str(session_id), "turnId": accepted["turnId"]}
        with pytest.raises(RpcError, match="session changed"):
            await gateway.call("resident.prompt.cancel", {**exact, "sessionId": str(uuid4())})
        assert await gateway.call("resident.prompt.cancel", {**exact, "turnId": "0" * 12}) == {
            "cancelled": False,
        }
        assert gateway.turn_running(session_id)
        assert await gateway.call("resident.prompt.cancel", exact) == {"cancelled": True}
        result = await gateway.call("resident.reply", exact)
        assert result["state"] == "finished"
        assert result["entry"]["content"] == "I stopped this turn."
        assert not gateway.turn_running(session_id)
        assert await gateway.call("resident.prompt.cancel", exact) == {"cancelled": False}
    finally:
        await gateway.close()


@pytest.mark.asyncio
async def test_resident_reply_is_exact_after_archive_and_claim_change(
    disposable_postgres, monkeypatch
):
    from machina.core.context import context_manager
    from machina.core.turn_phases import TurnPhases
    from machina.core.turns import end_turn, try_begin_turn

    db = disposable_postgres
    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.session",
        "machina.gateway.server",
        "machina.gateway.features.history",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", db)

    session_id = await db.fetchval("INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id")
    await store.update_profile(session_id=str(session_id))
    gateway = Gateway(lambda _: None, owns_db=False)
    gateway.db_ready = True
    turn_id = uuid4().hex[:12]
    key = {"sessionId": str(session_id), "turnId": turn_id}
    owner = await try_begin_turn(session_id, turn_id=turn_id)
    assert owner
    receipt = runtime.ReplyReceipt(session_id, turn_id)

    async def flush(pending):
        return bool(await context_manager.add_chunks_batch(pending))

    writer = TurnPhases(
        SimpleNamespace(
            agent_id="harness",
            _flush_pending_chunks=flush,
            _schedule_memory_consolidation=lambda *_: None,
            _schedule_learning_review=lambda *_: None,
        )
    )
    try:
        assert await gateway.call("resident.reply", key) == {"state": "running"}
        with pytest.raises(RpcError, match="session changed"):
            await gateway.call("resident.reply", {**key, "sessionId": str(uuid4())})
        token = runtime.turn_reply.set(receipt)
        try:
            await writer.finish_turn_completion(
                session_id, "Write a reply", "The verified result.", [], 1, 1, []
            )
        finally:
            runtime.turn_reply.reset(token)
        assert await end_turn(session_id, owner)
        returned = await gateway.call("resident.reply", key)
        assert returned["state"] == "finished"
        assert returned["entry"]["content"] == "The verified result."
        assert returned["entry"]["turnId"] == turn_id
        await db.execute(
            """INSERT INTO context_archive(session_id,chunk_id,payload_msgpack,chunk_type)
                SELECT session_id,id,payload_msgpack,chunk_type FROM context_chunks WHERE id=$1
                """,
            receipt.chunk_id,
        )
        await db.execute("DELETE FROM context_chunks WHERE id=$1", receipt.chunk_id)
        await context_manager.add_chunks_batch(
            [
                {
                    "session_id": session_id,
                    "agent_id": "harness",
                    "chunk_type": "assistant_message",
                    "payload": {"content": f"Newer reply {index}"},
                }
                for index in range(45)
            ]
        )
        assert (await gateway.call("resident.reply", key))["entry"][
            "content"
        ] == "The verified result."

        later_id = uuid4().hex[:12]
        later_owner = await try_begin_turn(session_id, turn_id=later_id)
        assert later_owner
        try:
            assert await gateway.call("resident.reply", {**key, "turnId": "0" * 12}) == {
                "state": "missing"
            }
            assert (await gateway.call("resident.reply", key))["state"] == "finished"
        finally:
            await end_turn(session_id, later_owner)
        assert await gateway.call("resident.reply", {**key, "turnId": later_id}) == {
            "state": "missing"
        }

        failed_id = uuid4().hex[:12]
        failed_owner = await try_begin_turn(session_id, turn_id=failed_id)
        assert failed_owner
        token = runtime.turn_reply.set(runtime.ReplyReceipt(session_id, failed_id))
        try:
            await runtime.record_turn_reply(
                session_id, failed_owner, "The provider stopped.", failed=True
            )
        finally:
            runtime.turn_reply.reset(token)
            await end_turn(session_id, failed_owner)
        failure = await gateway.call("resident.reply", {**key, "turnId": failed_id})
        assert failure["state"] == "finished"
        assert failure["entry"]["failed"]
        assert failure["entry"]["content"] == "The provider stopped."
    finally:
        await end_turn(session_id, owner)
        await gateway.close()
