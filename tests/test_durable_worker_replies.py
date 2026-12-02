from __future__ import annotations

import asyncio
import importlib
import json
import uuid

import pytest
import pytest_asyncio

from machina.core.orchestrator import Orchestrator
from machina.core.turn_lifecycle import TurnLifecycle
from machina.core.turns import end_turn
from machina.gateway.features.history import resident_reply_entry
from machina.gateway.server import Gateway
from machina.resident import runtime, store, worker_updates


@pytest_asyncio.fixture
async def resident(disposable_postgres, monkeypatch):
    for name in (
        "machina.db.connection",
        "machina.core.orchestrator",
        "machina.core.session",
        "machina.gateway.server",
        "machina.gateway.features.history",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(name), "db", disposable_postgres)
    monkeypatch.setattr(worker_updates, "WORKER_REPORT_COALESCE_SECONDS", 0)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,title) VALUES ('harness','Maki') RETURNING id"
    )
    await store.update_profile(session_id=str(session))
    return session


async def finish_worker(parent, task, result, status="complete"):
    runner = Orchestrator()
    attempt = await runner._record_start(
        parent, "harness", "researcher", task, child_session_id=uuid.uuid4()
    )
    await runner._record_end(attempt, status=status, response=result, tokens=3)
    return attempt


@pytest.mark.asyncio
async def test_worker_reply_survives_gateway_restart_and_is_saved_once(resident, monkeypatch):
    await finish_worker(resident, "Find a candidate", "Found a verified candidate")
    await finish_worker(resident, "Check a second source", "Second source was unavailable", "error")
    await finish_worker(resident, "Commitment: background work", "Keep this in Work")
    await finish_worker(resident, "Wait for review", "Needs approval", "waiting_approval")
    delivered = []

    async def run_reply(gateway, session, turn_id, text, **_):
        delivered.append((turn_id, text))
        assert worker_updates.report_only.get()
        claim = gateway._turn_tokens[str(session)]
        try:
            await runtime.record_turn_reply(session, claim, "I found a candidate.", failed=False)
        finally:
            await end_turn(session, claim)

    monkeypatch.setattr(Gateway, "_run_turn_with_timeout", run_reply)
    first = Gateway(lambda _: None, owns_db=False)
    first.db_ready = True
    operator = await TurnLifecycle.acquire_claim(resident, turn_id="operator")
    assert operator
    try:
        assert not await worker_updates.deliver_once(first)
    finally:
        await end_turn(resident, operator)
        await first.close()

    second = Gateway(lambda _: None, owns_db=False)
    third = Gateway(lambda _: None, owns_db=False)
    second.db_ready = third.db_ready = True
    try:
        accepted = await asyncio.gather(
            worker_updates.deliver_once(second), worker_updates.deliver_once(third)
        )
        assert sum(accepted) == 1
        winning = second if accepted[0] else third
        await winning._turns[str(resident)]
        assert len(delivered) == 1
        turn_id, prompt = delivered[0]
        assert "Found a verified candidate" in prompt
        assert "Second source was unavailable" in prompt
        assert "Keep this in Work" not in prompt
        assert "Needs approval" not in prompt
        assert (await resident_reply_entry(resident, turn_id))["entry"]["content"] == (
            "I found a candidate."
        )
        # This gateway sees a saved reply even if the reporting gateway never acknowledged it.
        recovering = third if winning is second else second
        assert not await worker_updates.deliver_once(recovering)
        assert len(delivered) == 1
    finally:
        await second.close()
        await third.close()


@pytest.mark.asyncio
async def test_resident_workers_tool_reports_finished_and_failed_tracks(resident):
    from machina.tools.agents import current_session_id
    from machina.tools.resident import resident_workers

    await finish_worker(resident, "Find a candidate", "Found a verified candidate")
    await finish_worker(resident, "Check a second source", "Provider timed out", "error")
    token = current_session_id.set(resident)
    try:
        payload = json.loads((await resident_workers()).split("\n", 1)[1])
    finally:
        current_session_id.reset(token)

    statuses = {worker["status"] for worker in payload["recent"]}
    assert {"complete", "error"} <= statuses
    assert all(worker["sessionId"] for worker in payload["recent"])


def test_worker_status_context_reports_actual_status() -> None:
    context = store.render_worker_status(
        [
            {
                "sessionId": "worker-1",
                "agent": "researcher",
                "status": "complete",
                "task": "Find a candidate",
                "response": "Found a verified candidate",
            },
            {
                "sessionId": "worker-2",
                "agent": "researcher",
                "status": "error",
                "task": "Check a second source",
                "response": "Provider timed out",
            },
            {
                "sessionId": "worker-3",
                "agent": "researcher",
                "status": "running",
                "task": "Still working",
                "response": "",
            },
        ]
    )

    assert "Delegated worker status" in context
    assert '"status": "complete"' in context
    assert '"status": "error"' in context
    assert '"status": "running"' in context
