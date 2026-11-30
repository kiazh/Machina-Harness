"""Bounded turn-teardown joins (audit F4)."""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest

from machina.core import background_tasks
from machina.core.background_tasks import (
    CompletedOnCancellation,
    await_joined,
    joined_teardown,
)


@pytest.mark.asyncio
async def test_joined_teardown_awaits_normal_cleanup() -> None:
    cleaned = asyncio.Event()

    async def cleanup() -> None:
        await asyncio.sleep(0)
        cleaned.set()

    before = set(background_tasks._quarantined_joins)
    async with joined_teardown(cleanup=cleanup, timeout=1.0):
        pass

    assert cleaned.is_set()
    assert set(background_tasks._quarantined_joins) == before


@pytest.mark.asyncio
async def test_joined_teardown_quarantines_never_finishing_cleanup() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def cleanup() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Resist the quarantine cancellation until the test releases it.
            await release.wait()

    before = set(background_tasks._quarantined_joins)
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    async with joined_teardown(cleanup=cleanup, timeout=0.05):
        pass
    elapsed = loop.time() - started_at

    assert elapsed < 1.0
    await asyncio.wait_for(started.wait(), 1.0)
    quarantined = set(background_tasks._quarantined_joins) - before
    assert any(not task.done() for task in quarantined)

    release.set()
    for _ in range(100):
        if all(task.done() for task in quarantined):
            break
        await asyncio.sleep(0.01)
    assert all(task.done() for task in quarantined)


@pytest.mark.asyncio
async def test_quarantined_turn_join_is_registered_as_engine_retirement() -> None:
    """A resistant finish_turn join defers claim release until it settles."""
    from machina.core.turn_engine import TurnEngine, TurnSpec

    engine = TurnEngine(TurnSpec(session_id=uuid.uuid4(), turn_id="turn-1", text="", verbose=False))
    engine.close = AsyncMock()  # observe release without touching claim/provider
    started = asyncio.Event()
    release = asyncio.Event()

    async def resistant_cleanup() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # Resist quarantine cancellation until the test releases it.
            await release.wait()

    token = background_tasks.set_turn_retirement_sink(engine.register_retirement)
    try:
        async with joined_teardown(
            cleanup=resistant_cleanup, timeout=0.05, label="react_loop.finish_turn"
        ):
            pass
        await asyncio.wait_for(started.wait(), 1.0)

        pending = engine._pending_retirements()
        assert pending
        assert any(not task.done() for task in pending)

        # Deferred close keeps ownership while the retirement is outstanding.
        engine._defer_close(cancelled=False, timed_out=False)
        await asyncio.sleep(0)
        engine.close.assert_not_awaited()

        release.set()
        for _ in range(100):
            if not engine._pending_retirements():
                break
            await asyncio.sleep(0.01)
        assert not engine._pending_retirements()
        for _ in range(100):
            deferred = engine._deferred_close_task
            if deferred is None or deferred.done():
                break
            await asyncio.sleep(0.01)
        engine.close.assert_awaited_once()
    finally:
        background_tasks.reset_turn_retirement_sink(token)


@pytest.mark.asyncio
async def test_await_joined_deadline_reports_pending_not_success() -> None:
    release = asyncio.Event()

    async def operation() -> None:
        await release.wait()

    before = set(background_tasks._quarantined_joins)
    settled = await await_joined(operation(), timeout=0.05, label="test.deadline")

    assert settled is False
    assert set(background_tasks._quarantined_joins) - before
    release.set()


@pytest.mark.asyncio
async def test_internal_cancellation_is_observed_and_not_reported_as_success(monkeypatch) -> None:
    boundaries: list[str] = []
    monkeypatch.setattr(
        background_tasks,
        "record_failure",
        lambda boundary, _error: boundaries.append(boundary),
    )

    async def operation() -> None:
        raise asyncio.CancelledError()

    settled = await await_joined(operation(), timeout=1.0, label="test.internal_cancel")

    assert settled is False
    assert boundaries == ["join.cancelled"]


@pytest.mark.asyncio
async def test_unbounded_await_joined_keeps_claim_release_contract() -> None:
    """Non-turn callers still wait through repeated cancellation (F4)."""
    release = asyncio.Event()
    settled = asyncio.Event()

    async def operation() -> str:
        await release.wait()
        settled.set()
        return "retired"

    joiner = asyncio.create_task(await_joined(operation(), capture_result=True))
    await asyncio.sleep(0)
    joiner.cancel()
    await asyncio.sleep(0)
    joiner.cancel()
    await asyncio.sleep(0)

    assert not joiner.done()
    assert not settled.is_set()
    release.set()
    with pytest.raises(CompletedOnCancellation) as caught:
        await joiner

    assert caught.value.result == "retired"
    assert settled.is_set()
