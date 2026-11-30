"""Gateway reporter for finished resident workers."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.gateway import server as server_module
from machina.gateway.errors import INTERNAL_ERROR, TURN_IN_PROGRESS, RpcError
from machina.gateway.server import Gateway
from machina.resident.worker_updates import WorkerCompletion


def completion(
    *,
    child: uuid.UUID | None = None,
    task: str = "task",
    status: str = "complete",
    response: str = "result",
) -> WorkerCompletion:
    return WorkerCompletion(child or uuid.uuid4(), task, status, response)


class FakeGateway:
    db_ready = True

    def __init__(self, *, busy: int = 0, error: Exception | None = None) -> None:
        self.busy = busy
        self.error = error
        self.submitted: list[tuple[dict, bool]] = []

    def turn_running(self, _session_id) -> bool:
        if self.busy > 0:
            self.busy -= 1
            return True
        return False

    async def _prompt_submit(self, params, *, resident_receipt=False):
        self.submitted.append((params, resident_receipt))
        if self.error is not None:
            raise self.error
        return {"turnId": "fixture"}


@pytest.fixture
def coordinator(monkeypatch):
    async def is_coordinator(_session_id):
        return True

    async def get_fresh(_session_id):
        return SimpleNamespace(id=_session_id)

    monkeypatch.setattr("machina.resident.runtime.is_coordinator", is_coordinator)
    monkeypatch.setattr(server_module.session_manager, "get_fresh", get_fresh)
    return coordinator


@pytest.mark.asyncio
async def test_reporter_builds_a_bounded_talk_prompt(monkeypatch, coordinator):
    gateway = FakeGateway()
    text = await Gateway._report_worker_complete(
        gateway,
        uuid.uuid4(),
        [completion(task="task " * 2_000, response="result " * 2_000)],
    )
    assert text is None
    assert len(gateway.submitted) == 1
    params, resident_receipt = gateway.submitted[0]
    assert resident_receipt is True
    prompt = params["text"]
    assert params["sessionId"]
    assert len(prompt) <= 6_000
    assert prompt.startswith("[internal:worker-report] One worker finished")
    assert "Report the final result to the operator in Talk now" in prompt
    assert "Do not re-delegate, do not use tools, and do not ask whether to continue" in prompt
    assert "Status: complete" in prompt


@pytest.mark.asyncio
async def test_reporter_builds_one_combined_prompt_for_a_batch(monkeypatch, coordinator):
    gateway = FakeGateway()
    children = [uuid.uuid4() for _ in range(3)]
    await Gateway._report_worker_complete(
        gateway,
        uuid.uuid4(),
        [
            completion(child=child, task=f"assignment {index}", response=f"result {index}")
            for index, child in enumerate(children, start=1)
        ],
    )
    assert len(gateway.submitted) == 1
    prompt = gateway.submitted[0][0]["text"]
    assert "3 workers finished for this assignment" in prompt
    assert "Report one combined result" in prompt
    for index, child in enumerate(children, start=1):
        assert str(child) in prompt
        assert f"assignment {index}" in prompt
        assert f"result {index}" in prompt


@pytest.mark.asyncio
async def test_reporter_skips_a_non_coordinator_parent(monkeypatch):
    async def not_coordinator(_session_id):
        return False

    async def get_fresh(_session_id):
        return SimpleNamespace(id=_session_id)

    monkeypatch.setattr("machina.resident.runtime.is_coordinator", not_coordinator)
    monkeypatch.setattr(server_module.session_manager, "get_fresh", get_fresh)
    gateway = FakeGateway()
    await Gateway._report_worker_complete(gateway, uuid.uuid4(), [completion()])
    assert gateway.submitted == []


@pytest.mark.asyncio
async def test_reporter_skips_a_missing_parent(monkeypatch, coordinator):
    async def get_fresh(_session_id):
        return None

    monkeypatch.setattr(server_module.session_manager, "get_fresh", get_fresh)
    gateway = FakeGateway()
    await Gateway._report_worker_complete(gateway, uuid.uuid4(), [completion()])
    assert gateway.submitted == []


@pytest.mark.asyncio
async def test_reporter_skips_its_own_session(monkeypatch, coordinator):
    gateway = FakeGateway()
    parent = uuid.uuid4()
    await Gateway._report_worker_complete(gateway, parent, [completion(child=parent)])
    assert gateway.submitted == []


@pytest.mark.asyncio
async def test_reporter_waits_for_a_busy_turn(monkeypatch, coordinator):
    monkeypatch.setattr(server_module, "WORKER_REPORT_WAIT_SECONDS", 0.05)
    gateway = FakeGateway(busy=1)
    await Gateway._report_worker_complete(gateway, uuid.uuid4(), [completion()])
    assert len(gateway.submitted) == 1


@pytest.mark.asyncio
async def test_reporter_skips_when_the_parent_never_frees(monkeypatch, coordinator):
    monkeypatch.setattr(server_module, "WORKER_REPORT_WAIT_SECONDS", 0)
    gateway = FakeGateway(busy=10)
    await Gateway._report_worker_complete(gateway, uuid.uuid4(), [completion()])
    assert gateway.submitted == []


@pytest.mark.asyncio
async def test_reporter_swallows_rpc_error(monkeypatch, coordinator):
    gateway = FakeGateway(error=RpcError(INTERNAL_ERROR, "boom"))
    await Gateway._report_worker_complete(
        gateway, uuid.uuid4(), [completion(status="error", response="boom")]
    )
    assert len(gateway.submitted) == 1


@pytest.mark.asyncio
async def test_reporter_retries_turn_in_progress_then_drops(monkeypatch, coordinator):
    monkeypatch.setattr(server_module, "WORKER_REPORT_RETRIES", 2)
    monkeypatch.setattr(server_module, "WORKER_REPORT_RETRY_SECONDS", 0)
    gateway = FakeGateway(error=RpcError(TURN_IN_PROGRESS, "busy"))
    await Gateway._report_worker_complete(gateway, uuid.uuid4(), [completion()])
    assert len(gateway.submitted) == 2


@pytest.mark.asyncio
async def test_reporter_retries_turn_in_progress_then_succeeds(monkeypatch, coordinator):
    monkeypatch.setattr(server_module, "WORKER_REPORT_RETRIES", 3)
    monkeypatch.setattr(server_module, "WORKER_REPORT_RETRY_SECONDS", 0)
    gateway = FakeGateway()

    async def submit(params, *, resident_receipt=False):
        gateway.submitted.append((params, resident_receipt))
        if len(gateway.submitted) == 1:
            raise RpcError(TURN_IN_PROGRESS, "busy")
        return {"turnId": "fixture"}

    gateway._prompt_submit = submit
    await Gateway._report_worker_complete(gateway, uuid.uuid4(), [completion()])
    assert len(gateway.submitted) == 2
