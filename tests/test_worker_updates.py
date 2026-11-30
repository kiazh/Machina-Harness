"""Resident worker completion reports are bounded and fire-and-forget."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.resident import worker_updates


@pytest.fixture(autouse=True)
def _clear_reporter():
    worker_updates.register_worker_reporter(None)
    yield
    worker_updates.register_worker_reporter(None)


@pytest.mark.asyncio
async def test_notify_without_reporter_is_a_no_op() -> None:
    assert (
        worker_updates.notify_worker_complete(
            uuid.uuid4(), uuid.uuid4(), "task", "complete", "result"
        )
        is None
    )


@pytest.mark.asyncio
async def test_notify_schedules_the_registered_reporter() -> None:
    seen: list[tuple] = []

    async def reporter(*args) -> None:
        seen.append(args)

    worker_updates.register_worker_reporter(reporter)
    parent, child = uuid.uuid4(), uuid.uuid4()
    task = worker_updates.notify_worker_complete(parent, child, "task", "complete", "result")
    assert task is not None
    await task
    assert seen == [(parent, child, "task", "complete", "result")]


@pytest.mark.asyncio
async def test_duplicate_completion_is_not_reported_twice() -> None:
    seen: list[tuple] = []

    async def reporter(*args) -> None:
        seen.append(args)

    worker_updates.register_worker_reporter(reporter)
    parent, child = uuid.uuid4(), uuid.uuid4()
    first = worker_updates.notify_worker_complete(parent, child, "task", "complete", "same")
    assert first is not None
    await first
    assert worker_updates.notify_worker_complete(parent, child, "task", "complete", "same") is None
    assert len(seen) == 1

    # A different result on a resumed worker is still reportable.
    second = worker_updates.notify_worker_complete(parent, child, "task", "complete", "new")
    assert second is not None
    await second
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_reporter_exception_does_not_propagate() -> None:
    async def reporter(*_args) -> None:
        raise RuntimeError("report failed")

    worker_updates.register_worker_reporter(reporter)
    task = worker_updates.notify_worker_complete(
        uuid.uuid4(), uuid.uuid4(), "task", "error", "boom"
    )
    assert task is not None
    await task
    assert task.exception() is None


@pytest.mark.asyncio
async def test_daemon_restore_registers_the_gateway_reporter(monkeypatch) -> None:
    from machina.resident import daemon

    async def no_profiles(*_args, **_kwargs):
        return False

    monkeypatch.delenv("MACHINA_GATEWAY_NO_SCHEDULER", raising=False)
    monkeypatch.setattr(
        "machina.db.connection.db",
        SimpleNamespace(connected=True, fetchval=no_profiles),
    )

    async def reporter(*_args) -> None:
        return None

    gateway = SimpleNamespace(_report_worker_complete=reporter)
    await daemon.restore(gateway)
    assert worker_updates.registered_worker_reporter() is reporter


def test_completion_prompt_is_bounded_and_has_the_report_contract() -> None:
    text = worker_updates.worker_completion_prompt(
        uuid.uuid4(), "task " * 2_000, "complete", "result " * 2_000
    )
    assert len(text) <= 6_000
    assert text.startswith(worker_updates.INTERNAL_WORKER_REPORT_MARKER)
    assert "task task task" in text
    assert "result result result" in text
    assert "Report the final result to the operator in Talk now" in text
    assert "Do not re-delegate, do not use tools, and do not ask whether to continue" in text
    assert "If the result names an evidence gap or blocker, state it plainly" in text
    assert "[truncated]" in text
