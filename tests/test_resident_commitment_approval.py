"""A scheduled commitment can continue after the operator reviews its action."""

import asyncio
from types import SimpleNamespace

import pytest

from machina.permissions import store as permissions
from machina.permissions.broker import PermissionBroker
from machina.permissions.policy import build_request
from machina.resident import daemon, store


@pytest.mark.asyncio
async def test_heartbeat_status_reports_and_clears_a_safe_failure(monkeypatch):
    service = daemon.ResidentDaemon(SimpleNamespace())
    failed = asyncio.Event()
    recovered = asyncio.Event()

    async def tick():
        if not failed.is_set():
            raise RuntimeError("raw provider response with a private document")
        recovered.set()

    def observe(event, **details):
        if event == "resident.heartbeat.tick_failed":
            assert details["error"] == "RuntimeError"
            failed.set()

    monkeypatch.setattr(service, "tick", tick)
    monkeypatch.setattr(daemon, "log_event", observe)
    service.start()
    try:
        async with asyncio.timeout(2):
            await failed.wait()
            assert (
                service.status()["lastError"]
                == "Couldn’t check for scheduled work. Maki will retry."
            )
            service.start()
            await recovered.wait()
            assert service.status()["lastError"] == ""
    finally:
        await asyncio.gather(service.stop())


@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.asyncio
async def test_heartbeat_worker_waits_for_and_uses_operator_approval(
    disposable_postgres, monkeypatch, approve
):
    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(daemon, "COMMITMENT_POLL_SECONDS", 0.02)
    current_time = 0.0
    monkeypatch.setattr(daemon, "monotonic", lambda: current_time)
    session = SimpleNamespace(
        id=await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        provider="deepseek",
        model="deepseek-chat",
    )
    await store.update_profile(session_id=str(session.id), heartbeat_enabled=True)
    await store.create_goal("Prepare the requested deliverable")
    goal = await store.claim_heartbeat_goal(session.id)
    attempted = asyncio.Event()
    completed = asyncio.Event()

    async def delegate(*_args, **_kwargs):
        broker = PermissionBroker()
        request = build_request(
            operation="tool.fixture_delivery",
            content="review this harmless test action",
            capabilities=["mutating-tool"],
            mode="ask",
            agent_id=session.agent_id,
            session_id=str(session.id),
        )
        attempted.set()
        request = await broker.guard(request)
        assert request.approval_id
        assert await broker.complete(request.approval_id, "completed")
        completed.set()
        return SimpleNamespace(status="complete", session_id=session.id)

    monkeypatch.setattr("machina.core.orchestrator.orchestrator.delegate", delegate)
    worker = asyncio.create_task(
        daemon.ResidentDaemon(SimpleNamespace())._run_commitment(session, goal)
    )
    try:
        async with asyncio.timeout(4):
            await attempted.wait()
            while not (approvals := await permissions.list_pending(str(session.id))):
                if worker.done():
                    worker.result()
                await asyncio.sleep(0.01)
            assert not completed.is_set()
            request_id = approvals[0]["request_id"]
            current_time += daemon.COMMITMENT_TIMEOUT_SECONDS + 1
            await asyncio.sleep(0.05)
            assert not worker.done()
            assert (await permissions.get_approval(request_id))["status"] == "pending"
            if approve:
                assert await permissions.resolve_decision(request_id, "approved", "tui")
            else:
                assert await store.set_goal_status(goal["id"], "paused")
            await worker
        assert completed.is_set() == approve
        record = await permissions.get_approval(request_id)
        assert record["status"] == ("completed" if approve else "cancelled")
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.asyncio
async def test_waiting_for_an_answer_does_not_use_commitment_compute_budget(
    disposable_postgres, monkeypatch
):
    from machina.core.questions import question_broker

    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(daemon, "COMMITMENT_POLL_SECONDS", 0.01)
    now = 0.0
    monkeypatch.setattr(daemon, "monotonic", lambda: now)
    session = SimpleNamespace(
        id=await database.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        ),
        agent_id="harness",
        provider="deepseek",
        model="deepseek-chat",
    )
    await store.update_profile(session_id=str(session.id), heartbeat_enabled=True)
    await store.create_goal("Prepare the requested file")
    goal = await store.claim_heartbeat_goal(session.id)
    completed = asyncio.Event()

    async def delegate(*_args, **_kwargs):
        question_broker.bind(session.id, None)
        try:
            answer = await question_broker.ask(session.id, "Choose a format", ["HTML", "Text"])
        finally:
            question_broker.unbind(session.id)
        assert answer == "Text"
        completed.set()
        return SimpleNamespace(status="complete", session_id=session.id)

    monkeypatch.setattr("machina.core.orchestrator.orchestrator.delegate", delegate)
    service = daemon.ResidentDaemon(SimpleNamespace())
    worker = asyncio.create_task(service._run_commitment(session, goal))
    try:
        async with asyncio.timeout(4):
            while not (questions := question_broker.pending_for(session.id)):
                if worker.done():
                    worker.result()
                await asyncio.sleep(0.01)
            now = daemon.COMMITMENT_TIMEOUT_SECONDS + 1
            await asyncio.sleep(0.05)
            assert not worker.done()
            assert question_broker.answer(session.id, questions[0]["requestId"], "Text")
            await worker
        assert completed.is_set()
        assert service.last_error == ""
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
