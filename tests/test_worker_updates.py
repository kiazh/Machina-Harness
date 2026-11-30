"""Resident worker completion reports are bounded, coalesced, fire-and-forget."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.resident import worker_updates
from machina.resident.worker_updates import WorkerCompletion


@pytest.fixture(autouse=True)
def _clear_reporter(monkeypatch):
    monkeypatch.setattr(worker_updates, "WORKER_REPORT_COALESCE_SECONDS", 0.02)
    worker_updates.register_worker_reporter(None)
    worker_updates._pending.clear()
    worker_updates._flush_tasks.clear()
    worker_updates._seen.clear()
    yield
    worker_updates.register_worker_reporter(None)
    worker_updates._pending.clear()
    worker_updates._flush_tasks.clear()
    worker_updates._seen.clear()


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
    assert len(seen) == 1
    reported_parent, completions = seen[0]
    assert reported_parent == parent
    assert completions == [WorkerCompletion(child, "task", "complete", "result")]


@pytest.mark.asyncio
async def test_parallel_completions_are_coalesced_into_one_report() -> None:
    seen: list[tuple] = []

    async def reporter(*args) -> None:
        seen.append(args)

    worker_updates.register_worker_reporter(reporter)
    parent = uuid.uuid4()
    children = [uuid.uuid4() for _ in range(3)]
    tasks = [
        worker_updates.notify_worker_complete(
            parent, child, f"task {index}", "complete", f"result {index}"
        )
        for index, child in enumerate(children)
    ]
    assert all(task is not None for task in tasks)
    await tasks[0]
    assert len(seen) == 1
    reported_parent, completions = seen[0]
    assert reported_parent == parent
    assert [completion.child_session_id for completion in completions] == children
    assert [completion.response for completion in completions] == [
        "result 0",
        "result 1",
        "result 2",
    ]


@pytest.mark.asyncio
async def test_late_completion_outside_the_window_reports_again() -> None:
    seen: list[tuple] = []

    async def reporter(*args) -> None:
        seen.append(args)

    worker_updates.register_worker_reporter(reporter)
    parent = uuid.uuid4()
    first = worker_updates.notify_worker_complete(parent, uuid.uuid4(), "first", "complete", "one")
    assert first is not None
    await first
    second = worker_updates.notify_worker_complete(
        parent, uuid.uuid4(), "second", "complete", "two"
    )
    assert second is not None
    await second
    assert len(seen) == 2
    assert [len(completions) for _, completions in seen] == [1, 1]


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
        [
            WorkerCompletion(
                uuid.uuid4(),
                "task " * 2_000,
                "complete",
                "result " * 2_000,
            )
        ]
    )
    assert len(text) <= 6_000
    assert text.startswith(worker_updates.INTERNAL_WORKER_REPORT_MARKER)
    assert "task task task" in text
    assert "result result result" in text
    assert "Report the final result to the operator in Talk now" in text
    assert "Do not re-delegate, do not use tools, and do not ask whether to continue" in text
    assert "If any result names an evidence gap or blocker, state it plainly" in text
    assert "[truncated]" in text


def test_combined_prompt_contains_every_worker_and_asks_for_one_report() -> None:
    children = [uuid.uuid4() for _ in range(3)]
    text = worker_updates.worker_completion_prompt(
        [
            WorkerCompletion(child, f"assignment {index}", "complete", f"result {index}")
            for index, child in enumerate(children, start=1)
        ]
    )
    assert len(text) <= 6_000
    assert text.startswith(worker_updates.INTERNAL_WORKER_REPORT_MARKER)
    assert "3 workers finished for this assignment" in text
    assert "Report one combined result" in text
    for index, child in enumerate(children, start=1):
        assert str(child) in text
        assert f"assignment {index}" in text
        assert f"result {index}" in text
