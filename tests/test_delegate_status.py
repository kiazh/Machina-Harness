import asyncio
import uuid

import pytest

from machina.core import orchestrator as orch
from machina.core.exceptions import ToolError
from machina.permissions import store as permission_store
from machina.tools import agents


def test_delegate_status_waits_once_for_a_live_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child_id = uuid.uuid4()

    async def scenario() -> tuple[str, asyncio.Task]:
        async def active_scope():
            return "harness", uuid.uuid4()

        async def latest(_parent, _child):
            if task.done():
                return {"status": "complete", "response": "finished the brief"}
            return {"status": "running", "response": ""}

        monkeypatch.setattr(agents, "active_agent_scope", active_scope)
        monkeypatch.setattr(orch.orchestrator, "latest_child_delegation", latest)
        gate = asyncio.Event()

        async def worker():
            await gate.wait()

        task = asyncio.create_task(worker())
        orch._live_delegations[child_id] = task

        async def release():
            await asyncio.sleep(0.01)
            gate.set()

        asyncio.create_task(release())
        text = await agents.delegate_status(str(child_id), wait_seconds=1)
        return str(text), task

    try:
        text, task = asyncio.run(scenario())
        assert task.done(), "the bounded wait finished the live worker"
        assert "Worker complete" in text
        assert "finished the brief" in text
    finally:
        orch._live_delegations.pop(child_id, None)


def test_delegate_status_surfaces_child_pending_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    child_id = uuid.uuid4()

    async def scenario():
        async def active_scope():
            return "harness", uuid.uuid4()

        async def latest(_parent, _child):
            return {"status": "waiting_approval", "response": ""}

        async def pending(session_id):
            assert session_id == str(child_id)
            return [
                {
                    "request_id": "req-1",
                    "session_id": str(child_id),
                    "display": "run the test suite",
                    "proposal": {},
                }
            ]

        monkeypatch.setattr(agents, "active_agent_scope", active_scope)
        monkeypatch.setattr(orch.orchestrator, "latest_child_delegation", latest)
        monkeypatch.setattr(permission_store, "list_pending", pending)
        return await agents.delegate_status(str(child_id))

    result = asyncio.run(scenario())
    assert "Pending approval requests: req-1" in str(result)
    assert result.needs_approval[0]["request_id"] == "req-1"
    assert result.delegation_status == "waiting_approval"


@pytest.mark.parametrize("resident", [False, True])
def test_delegate_status_stops_waiting_when_the_child_pauses_for_approval(
    monkeypatch: pytest.MonkeyPatch,
    resident: bool,
) -> None:
    child_id = uuid.uuid4()

    async def scenario():
        async def active_scope():
            return "harness", uuid.uuid4()

        async def latest(_parent, _child):
            return {"status": "running", "response": ""}

        async def pending(session_id):
            assert session_id == str(child_id)
            return [{"request_id": "req-2", "session_id": str(child_id), "proposal": {}}]

        async def is_coordinator(_session_id):
            return resident

        monkeypatch.setattr(agents, "active_agent_scope", active_scope)
        monkeypatch.setattr(orch.orchestrator, "latest_child_delegation", latest)
        monkeypatch.setattr(permission_store, "list_pending", pending)
        monkeypatch.setattr("machina.resident.runtime.is_coordinator", is_coordinator)

        gate = asyncio.Event()

        async def worker():
            await gate.wait()

        task = asyncio.create_task(worker())
        orch._live_delegations[child_id] = task
        started = asyncio.get_running_loop().time()
        try:
            result = await agents.delegate_status(str(child_id), wait_seconds=30)
            elapsed = asyncio.get_running_loop().time() - started
        finally:
            gate.set()
            await task
            orch._live_delegations.pop(child_id, None)
        return result, elapsed

    result, elapsed = asyncio.run(scenario())
    assert result.delegation_status == "waiting_approval"
    assert "Pending approval requests: req-2" in str(result)
    assert bool(result.needs_approval) is not resident
    assert elapsed < 2.0


@pytest.mark.asyncio
async def test_delegate_status_checks_ownership_before_polling_pending_approvals(monkeypatch):
    child_id = uuid.uuid4()

    async def active_scope():
        return "harness", uuid.uuid4()

    async def latest(_parent, _child):
        return None

    async def pending(_session):
        pytest.fail("Unrelated worker's approvals must never be polled")

    monkeypatch.setattr(agents, "active_agent_scope", active_scope)
    monkeypatch.setattr(orch.orchestrator, "latest_child_delegation", latest)
    monkeypatch.setattr(permission_store, "list_pending", pending)
    worker = asyncio.create_task(asyncio.Event().wait())
    orch._live_delegations[child_id] = worker
    try:
        with pytest.raises(ToolError, match="belongs to this session"):
            await agents.delegate_status(str(child_id), wait_seconds=30)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        orch._live_delegations.pop(child_id, None)
