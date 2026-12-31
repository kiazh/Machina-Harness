"""Registries for fire-and-forget agent tasks + bounded shutdown joins.

Memory consolidation and learning-review tasks are asyncio tasks the agent
schedules after a turn. Every shutdown or turn-close path that closes the DB
pool or the provider must let them finish first: without a join the task
races ``db.close()`` (asyncpg InterfaceError) or dies on a closed provider
client — CLI-session memories then never consolidate, and the same failure
class would hit gateway/REST/scheduler/delegated close paths.

The containers live here rather than in ``core.agent`` so shutdown paths can
drain without importing the agent stack. ``core.agent`` imports them back
(same live objects), so ``agent._consolidation_inflight`` keeps resolving.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

#: Narrow, transport-owned sink for turn-path work that outlives its join.
#: A transport installs ``engine.register_retirement`` for the turn so claim
#: release and provider close cannot race still-running owned work. Core never
#: imports the engine; a missing sink keeps the strong-reference quarantine.
TurnRetirementSink = Callable[[asyncio.Future], None]
_turn_retirement_sink: ContextVar[TurnRetirementSink | None] = ContextVar(
    "turn_retirement_sink", default=None
)


def set_turn_retirement_sink(sink: TurnRetirementSink) -> Any:
    """Attach the active turn's retirement sink; returns a reset token."""
    return _turn_retirement_sink.set(sink)


def reset_turn_retirement_sink(token: Any) -> None:
    _turn_retirement_sink.reset(token)


def report_quarantined_retirement(task: asyncio.Future, label: str) -> None:
    """Hand a quarantined join to the active turn engine, or report pending."""
    sink = _turn_retirement_sink.get()
    if sink is None:
        # No engine is attached (CLI/headless/offline): keep the strong
        # reference below and make the unowned pending work observable.
        record_failure(
            "turn.retirement_pending",
            RuntimeError(f"quarantined join {label} has no attached turn engine"),
        )
        return
    try:
        sink(task)
    except asyncio.CancelledError:
        raise
    except Exception as error:
        record_failure("turn.retirement_sink", error)


# Strong references so scheduled tasks are never garbage-collected mid-flight.
pending_learning_reviews: set[asyncio.Task] = set()
# Shared per-session consolidation single-flight (LP-14): concurrent agent
# instances working one session never re-extract the same range.
consolidation_inflight: dict[str, asyncio.Task] = {}


def _live_tasks() -> list[asyncio.Task]:
    return [
        task
        for group in (consolidation_inflight.values(), tuple(pending_learning_reviews))
        for task in group
        if isinstance(task, asyncio.Task) and not task.done()
    ]


async def _cancel_and_settle(tasks: list[asyncio.Task], grace: float = 1.0) -> None:
    """Cancel leftovers and wait (bounded) until they stop touching the DB.

    A re-delivered cancellation (the caller cancelled more than once) must not
    abandon the settle early: the bounded wait resumes until the grace
    deadline, so a provider close can never race a still-unwinding task. The
    caller's original CancelledError still propagates after this returns.
    """
    for task in tasks:
        task.cancel()
    if not tasks:
        return
    deadline = time.monotonic() + grace
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        try:
            await asyncio.wait(tasks, timeout=remaining)
            return
        except asyncio.CancelledError:
            continue


async def drain_background_tasks(timeout: float = 5.0) -> int:
    """Await pending consolidation/learning tasks; bounded, never leaves strays.

    Cancellation-safe: if the caller is cancelled mid-wait, pending tasks are
    still cancelled and given a bounded settle window before the exception
    propagates, so a cancelled shutdown never closes the pool under a live
    writer. A second bounded pass catches tasks scheduled while draining.
    Returns how many tasks were awaited.
    """
    from machina.core.shell_jobs import shell_jobs

    await shell_jobs.close()
    scheduled = _live_tasks()
    if not scheduled:
        return 0
    late: list[asyncio.Task] = []
    try:
        await asyncio.wait(scheduled, timeout=timeout)
        late = [task for task in _live_tasks() if task not in scheduled]
        if late:
            await asyncio.wait(late, timeout=min(1.0, max(0.0, timeout)))
    finally:
        await _cancel_and_settle([task for task in _live_tasks() if not task.done()])
    unsettled = [task for task in (*scheduled, *late) if not task.done()]
    if unsettled:
        logger.warning("background drain timed out; cancelled %d task(s)", len(unsettled))
    return len(scheduled) + len(late)


async def join_agent_background_tasks(
    agent: object, timeout: float = 2.0, settle_grace: float = 1.0
) -> int:
    """Bounded join of one agent's consolidation/learning tasks before close.

    Turn-close paths (gateway, API streaming, scheduler jobs, delegated
    children) close the session provider at turn end; consolidation shares
    that provider, so without this join its extraction calls a closed client
    and the session silently never consolidates. Bounded and never raises
    beyond cancellation: on cancellation the leftovers are cancelled and given
    ``settle_grace`` seconds to stop touching the DB before the exception
    propagates. Turn-close callers keep ``timeout + settle_grace`` under the
    turn-completion deadline even for cancellation-resistant tasks.
    """
    tasks = [
        task
        for group in (
            getattr(agent, "_consolidation_tasks", ()),
            getattr(agent, "_learning_tasks", ()),
        )
        for task in group
        if isinstance(task, asyncio.Task) and not task.done()
    ]
    if not tasks:
        return 0
    try:
        await asyncio.wait(tasks, timeout=timeout)
    finally:
        await _cancel_and_settle([task for task in tasks if not task.done()], grace=settle_grace)
    return len(tasks)


class CompletedOnCancellation(asyncio.CancelledError):
    """Cancellation carrying the result of an operation that finished."""

    def __init__(self, result):
        super().__init__()
        self.result = result


# Turn-path teardown/persistence joins must retire in bounded time: a provider
# ``aclose()`` against a half-open socket or a DB write stuck on a recycled pool
# must not hold the turn claim forever. Quarantined work stays strongly
# referenced and is observed, never reported as retired.
TURN_JOIN_TIMEOUT_SECONDS = 30.0

# Strong references so a quarantined join is never GC'd mid-flight and its
# eventual failure is observed instead of silently lost.
_quarantined_joins: set[asyncio.Task] = set()


def _quarantine_join(task: asyncio.Task, label: str) -> None:
    """Cancel an unsettled join, keep it referenced, observe its outcome."""
    _quarantined_joins.add(task)
    # Feed the active turn engine before cancelling: its deferred close must
    # see this task as an outstanding retirement until it actually settles.
    report_quarantined_retirement(task, label)
    task.cancel()

    def retired(done: asyncio.Task) -> None:
        _quarantined_joins.discard(done)
        if not done.cancelled():
            error = done.exception()
            if error is not None:
                logger.warning(
                    "Quarantined join failed label=%s error_type=%s",
                    label,
                    type(error).__name__,
                )

    task.add_done_callback(retired)


async def await_joined_bounded(operation, *, timeout: float, label: str) -> bool:
    """Join *operation* before propagating caller cancellation, with a deadline.

    Owned variant of :func:`await_joined` for shutdown paths whose operation
    can be cancellation-resistant (H01): the join can never outlive
    ``timeout``. A cancellation delivered while joining is consumed once and
    the same operation gets the bound again (mirrors the claim-release
    contract); when the bound expires the operation is quarantined — cancelled,
    strongly referenced, and its eventual failure observed — and ``False`` is
    returned so the caller can return a pending outcome. It is not proof of
    retirement: owners must defer resource/claim release until the task ends. ``True`` means the operation settled; a
    settled failure is raised (or logged when the caller's cancellation is
    already propagating).
    """
    task = asyncio.ensure_future(operation)
    caller_cancelled: asyncio.CancelledError | None = None
    for attempt in range(2):
        try:
            await asyncio.wait({task}, timeout=timeout)
            break
        except asyncio.CancelledError as exc:
            if attempt:
                # A second cancellation is uncertainty too, like the claim
                # release: bound the wait by quarantining and let it through.
                _quarantine_join(task, label)
                raise
            caller_cancelled = exc
    if not task.done():
        _quarantine_join(task, label)
        logger.warning("join deadline exceeded label=%s; work quarantined", label)
        if caller_cancelled is not None:
            raise caller_cancelled
        return False
    if task.cancelled():
        if caller_cancelled is not None:
            raise caller_cancelled
        # Self-cancelled work did not settle; never report it as retired.
        record_failure("join.cancelled", asyncio.CancelledError(label))
        return False
    error = task.exception()
    if error is not None:
        if caller_cancelled is not None:
            logger.warning("Joined operation failed during cancellation: %s", error)
            raise caller_cancelled
        raise error
    if caller_cancelled is not None:
        raise caller_cancelled
    return True


async def await_joined(
    operation,
    *,
    capture_result: bool = False,
    timeout: float | None = None,
    label: str = "join",
):
    """Finish an operation before propagating caller cancellation.

    ``timeout=None`` keeps the historical transport behavior (wait for the
    operation, consuming repeated cancellations). Turn teardown and
    persistence seams pass a deadline so cancellation-resistant work cannot
    hold the claim forever: on expiry the operation is quarantined (cancelled,
    strongly referenced, outcome observed), ``False`` is returned when the
    caller is not cancelled, and caller cancellation is re-raised when it is.
    A settled failure is raised/logged exactly like the unbounded path. An
    operation that cancels itself is never reported as successful: it returns
    ``False`` and records a ``join.cancelled`` failure.
    """
    task = asyncio.ensure_future(operation)
    caller_cancelled: asyncio.CancelledError | None = None
    retried_cancellation = False
    while True:
        try:
            await asyncio.wait({task}, timeout=timeout)
            break
        except asyncio.CancelledError as exc:
            caller_cancelled = exc
            if timeout is None:
                # Historical transport behavior: an unbounded join waits for
                # the operation through repeated cancellations. Claim release
                # depends on retirement, not on the caller stopping.
                continue
            if retried_cancellation:
                # A second cancellation is uncertainty, not proof of
                # retirement: quarantine the work and let the caller stop.
                if not task.done():
                    _quarantine_join(task, label)
                raise
            retried_cancellation = True
    if not task.done():
        _quarantine_join(task, label)
        logger.warning("join deadline exceeded label=%s; work quarantined", label)
        if caller_cancelled is not None:
            raise caller_cancelled
        return False
    if task.cancelled():
        if caller_cancelled is not None:
            raise caller_cancelled
        # The operation cancelled itself: it did not settle. A settlement
        # that lands here must never look successful — observe it and report
        # "pending" to the caller instead.
        record_failure("join.cancelled", asyncio.CancelledError(label))
        return False
    error = task.exception()
    if error is not None:
        if caller_cancelled is not None:
            logger.warning("Joined operation failed during cancellation: %s", error)
            raise caller_cancelled
        raise error
    if caller_cancelled is not None:
        if capture_result:
            raise CompletedOnCancellation(task.result()) from None
        raise caller_cancelled
    return task.result()


@asynccontextmanager
async def joined_teardown(
    *,
    stream=None,
    cleanup=None,
    timeout: float = TURN_JOIN_TIMEOUT_SECONDS,
    label: str = "joined_teardown",
):
    try:
        yield stream
    finally:

        async def finish():
            try:
                if stream is not None:
                    await stream.aclose()
            finally:
                if cleanup is not None:
                    await cleanup()

        await await_joined(finish(), timeout=timeout, label=label)
