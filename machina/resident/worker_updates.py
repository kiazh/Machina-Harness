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
from collections.abc import Awaitable, Callable
from typing import TypeAlias

from machina.core.transcript import INTERNAL_WORKER_REPORT_MARKER
from machina.observability.diagnostics import record_failure

__all__ = [
    "INTERNAL_WORKER_REPORT_MARKER",
    "WorkerReporter",
    "notify_worker_complete",
    "register_worker_reporter",
    "registered_worker_reporter",
    "worker_completion_prompt",
]

logger = logging.getLogger(__name__)

WorkerReporter: TypeAlias = Callable[[uuid.UUID, uuid.UUID, str, str, str], Awaitable[None]]

#: A report is one short follow-up turn. This bound only covers a stuck
#: reporter; it is not the wait for a busy parent turn (the reporter owns
#: that bounded wait).
_REPORT_TIMEOUT_SECONDS = 90.0
#: Optional DB marker is deliberately deferred: child ids in memory are enough
#: to stop callback retries in one process, and a process restart is allowed to
#: report once more because the durable result is still in Work.
_MAX_SEEN = 512

_reporter: WorkerReporter | None = None
_tasks: set[asyncio.Task] = set()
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


def worker_completion_prompt(
    child_session_id: uuid.UUID,
    task: str,
    status: str,
    response: str,
) -> str:
    """Build the Talk follow-up prompt, bounded to about 6000 characters."""
    bounded_task = _bounded(task, 1_200) or "(assignment text unavailable)"
    bounded_response = _bounded(response, 4_300) or "(no result text recorded)"
    return (
        f"{INTERNAL_WORKER_REPORT_MARKER} Worker {child_session_id} finished assignment "
        f"{bounded_task}. The result is below. "
        "Report the final result to the operator in Talk now, with the evidence, links, and "
        "caveats. Do not re-delegate, do not use tools, and do not ask whether to continue. "
        "If the result names an evidence gap or blocker, state it plainly.\n\n"
        f"Status: {status}\n"
        f"Result:\n{bounded_response}"
    )


def _notification_key(
    parent_session_id: uuid.UUID,
    child_session_id: uuid.UUID,
    status: str,
    response: str,
) -> tuple[str, str, str, str]:
    digest = hashlib.blake2s((response or "").encode("utf-8", "replace"), digest_size=8).hexdigest()
    return (str(parent_session_id), str(child_session_id), status, digest)


async def _invoke(
    reporter: WorkerReporter,
    parent_session_id: uuid.UUID,
    child_session_id: uuid.UUID,
    task: str,
    status: str,
    response: str,
) -> None:
    try:
        await asyncio.wait_for(
            reporter(parent_session_id, child_session_id, task, status, response),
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
    """Schedule one Talk report for a finished resident worker.

    Returns the scheduled task (or ``None`` when no reporter is registered or
    the same result was already reported). Never blocks and never raises into
    the worker cleanup path.
    """
    reporter = _reporter
    if reporter is None:
        return None
    key = _notification_key(parent_session_id, child_session_id, status, response)
    if key in _seen:
        return None
    _seen.add(key)
    if len(_seen) > _MAX_SEEN:
        _seen.pop()
    try:
        task = asyncio.create_task(
            _invoke(
                reporter,
                parent_session_id,
                child_session_id,
                task,
                status,
                response,
            ),
            name="resident-worker-report",
        )
    except RuntimeError as error:
        # No running loop: the durable result remains in Work.
        _seen.discard(key)
        record_failure("resident.worker_updates.schedule", error)
        return None
    _tasks.add(task)

    def _done(completed: asyncio.Task) -> None:
        _tasks.discard(completed)
        if completed.cancelled():
            return
        error = completed.exception()
        if error is not None:
            record_failure("resident.worker_updates.task", error)

    task.add_done_callback(_done)
    return task
