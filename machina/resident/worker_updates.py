"""Bounded resident-worker completion notifications.

A resident worker finishes after Maki's turn has already replied ("Queued - I
will report when it lands"). This module carries that result back to the
gateway so Maki can report it in Talk without the operator asking again.

The registry is process-local and owned by the gateway server: the server
registers one reporter at startup and clears it only by registering another
(or ``None``). Scheduling is fire-and-forget: the worker cleanup path never
waits for the report and never sees its exceptions.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TypeAlias

from machina.core.transcript import INTERNAL_WORKER_REPORT_MARKER
from machina.observability.diagnostics import record_failure

__all__ = [
    "INTERNAL_WORKER_REPORT_MARKER",
    "WORKER_REPORT_COALESCE_SECONDS",
    "WorkerCompletion",
    "WorkerReporter",
    "notify_worker_complete",
    "register_worker_reporter",
    "registered_worker_reporter",
    "worker_completion_prompt",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WorkerCompletion:
    """One finished worker's durable result, waiting for a coalesced report."""

    child_session_id: uuid.UUID
    task: str
    status: str
    response: str


WorkerReporter: TypeAlias = Callable[[uuid.UUID, Sequence[WorkerCompletion]], Awaitable[None]]

#: A report is one short follow-up turn. This bound only covers a stuck
#: reporter; it is not the wait for a busy parent turn (the reporter owns
#: that bounded wait).
_REPORT_TIMEOUT_SECONDS = 90.0
#: Workers started by one parallel delegation usually finish within a few
#: seconds of each other. Hold the first completion briefly so one Talk reply
#: can carry the whole batch.
WORKER_REPORT_COALESCE_SECONDS = 10.0
#: Optional DB marker is deliberately deferred: child ids in memory are enough
#: to stop callback retries in one process, and a process restart is allowed to
#: report once more because the durable result is still in Work.
_MAX_SEEN = 512

_reporter: WorkerReporter | None = None
_tasks: set[asyncio.Task] = set()
_flush_tasks: dict[uuid.UUID, asyncio.Task] = {}
_pending: dict[uuid.UUID, list[WorkerCompletion]] = {}
_seen: set[tuple[str, str, str, str]] = set()


def register_worker_reporter(reporter: WorkerReporter | None) -> None:
    """Set (or clear) the process-local completion reporter.

    The gateway server owns this registration. Last registration wins.
    """
    global _reporter
    _reporter = reporter


def registered_worker_reporter() -> WorkerReporter | None:
    """Return the active reporter for diagnostics and tests."""
    return _reporter


def _bounded(text: str, limit: int) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(0, limit - 16)].rstrip() + "\n...[truncated]"


def worker_completion_prompt(completions: Sequence[WorkerCompletion]) -> str:
    """Build one Talk follow-up prompt for a batch, bounded to about 6000 chars."""
    count = len(completions)
    per_worker = max(700, 5_200 // max(1, count))
    sections: list[str] = []
    for index, completion in enumerate(completions, start=1):
        task_budget = min(800, per_worker // 3)
        response_budget = max(300, per_worker - task_budget - 100)
        task = _bounded(completion.task, task_budget) or "(assignment text unavailable)"
        result = _bounded(completion.response, response_budget) or "(no result text recorded)"
        sections.append(
            f"Worker {index} ({completion.child_session_id})\n"
            f"Status: {completion.status}\n"
            f"Assignment: {task}\n"
            f"Result:\n{result}"
        )
    scope = (
        f"{count} workers finished for this assignment."
        if count > 1
        else "One worker finished for this assignment."
    )
    header = (
        f"{INTERNAL_WORKER_REPORT_MARKER} {scope} Report "
        + ("one combined result" if count > 1 else "the final result")
        + " to the operator in Talk now, with the ranked table, evidence, links, and caveats. "
        "Do not re-delegate, do not use tools, and do not ask whether to continue. "
        "If any result names an evidence gap or blocker, state it plainly."
    )
    return _bounded("\n\n".join([header, *sections]), 6_000)


def _notification_key(
    parent_session_id: uuid.UUID,
    child_session_id: uuid.UUID,
    status: str,
    response: str,
) -> tuple[str, str, str, str]:
    digest = hashlib.blake2s((response or "").encode("utf-8", "replace"), digest_size=8).hexdigest()
    return (str(parent_session_id), str(child_session_id), status, digest)


async def _flush(parent_session_id: uuid.UUID) -> None:
    try:
        await asyncio.sleep(WORKER_REPORT_COALESCE_SECONDS)
        completions = _pending.pop(parent_session_id, [])
        _flush_tasks.pop(parent_session_id, None)
        reporter = _reporter
        if not completions or reporter is None:
            return
        await asyncio.wait_for(
            reporter(parent_session_id, completions),
            timeout=_REPORT_TIMEOUT_SECONDS,
        )
    except asyncio.CancelledError:
        raise
    except Exception as error:
        # A report failure is visible in diagnostics; the worker result is
        # still durable in agent_messages/Work.
        record_failure("resident.worker_updates", error)


def notify_worker_complete(
    parent_session_id: uuid.UUID,
    child_session_id: uuid.UUID,
    task: str,
    status: str,
    response: str,
) -> asyncio.Task | None:
    """Queue one resident worker result for a coalesced Talk report.

    Returns the window/flush task (or ``None`` when no reporter is registered
    or the same result was already reported). Never blocks and never raises
    into the worker cleanup path.
    """
    if _reporter is None:
        return None
    key = _notification_key(parent_session_id, child_session_id, status, response)
    if key in _seen:
        return None
    _seen.add(key)
    if len(_seen) > _MAX_SEEN:
        _seen.pop()
    _pending.setdefault(parent_session_id, []).append(
        WorkerCompletion(child_session_id, task, status, response)
    )
    task = _flush_tasks.get(parent_session_id)
    if task is not None and not task.done():
        return task
    try:
        task = asyncio.create_task(
            _flush(parent_session_id),
            name="resident-worker-report",
        )
    except RuntimeError as error:
        # No running loop: the durable result remains in Work.
        _seen.discard(key)
        _pending.pop(parent_session_id, None)
        record_failure("resident.worker_updates.schedule", error)
        return None
    _flush_tasks[parent_session_id] = task
    _tasks.add(task)

    def _done(completed: asyncio.Task) -> None:
        _tasks.discard(completed)
        if _flush_tasks.get(parent_session_id) is completed:
            _flush_tasks.pop(parent_session_id, None)
        if completed.cancelled():
            return
        error = completed.exception()
        if error is not None:
            record_failure("resident.worker_updates.task", error)

    task.add_done_callback(_done)
    return task
