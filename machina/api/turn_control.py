"""Process-local control surface for active HTTP/SSE turns.

The gateway transport keeps ``_turns`` / ``_steering`` maps for its own turn
tasks. HTTP SSE turns (foreground prompt streams, approval resumes, and the
detached mobile runner) need the same two operator affordances without a
second agent loop: cancel the active turn and queue steering that the shared
``TurnEngine`` consumes at its next safe boundary.

``_stream_session`` registers one :class:`ActiveTurn` per session once its
generator starts and always unregisters it in ``finally``. Only one turn can
hold a session's claim, so one record per session is exact. The owner token
never leaves this module.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "ActiveTurn",
    "active_snapshot",
    "get_active",
    "register",
    "request_cancel",
    "reset_for_tests",
    "unregister",
]


@dataclass
class ActiveTurn:
    """Control handle for one running HTTP/mobile turn."""

    session_id: str
    turn_id: str
    owner_token: str
    inbox: Any = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    started_at: float = field(default_factory=time.monotonic)

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def attach_task(self, task: asyncio.Task | None) -> None:
        self.task = task

    def request_cancel(self) -> None:
        self.cancel_event.set()


_active: dict[str, ActiveTurn] = {}


def register(control: ActiveTurn) -> ActiveTurn:
    """Publish *control* as the session's active turn (replaces any stale)."""
    _active[str(control.session_id)] = control
    return control


def unregister(control: ActiveTurn) -> None:
    """Remove *control* only if it is still the registered record."""
    key = str(control.session_id)
    if _active.get(key) is control:
        _active.pop(key, None)


def get_active(session_id: Any) -> ActiveTurn | None:
    return _active.get(str(session_id))


def active_snapshot() -> dict[str, dict[str, Any]]:
    """Public view of active turns (never includes owner tokens)."""
    return {
        key: {"turnId": control.turn_id, "cancelled": control.cancelled}
        for key, control in _active.items()
    }


async def request_cancel(
    session_id: Any, *, turn_id: str | None = None, join_timeout: float = 2.0
) -> dict[str, Any]:
    """Ask the session's active turn to stop and wait briefly for cleanup.

    The stream observes ``cancel_event`` at its next wait boundary, cancels
    the in-flight step, runs the shared bounded cleanup, persists one
    ``cancelled`` terminal, and releases the claim. A caller-supplied turn id
    that does not match the active turn is refused (stale UI click).
    """
    control = get_active(session_id)
    if control is None or (turn_id and control.turn_id != str(turn_id)):
        return {"cancelled": False, "turnId": control.turn_id if control else None}
    control.request_cancel()
    task = control.task
    current = asyncio.current_task()
    if task is not None and not task.done() and task is not current:
        try:
            await asyncio.wait({task}, timeout=join_timeout)
        except Exception:  # pragma: no cover - best-effort join only
            logger.debug("cancel join for session %s did not complete", session_id)
    return {"cancelled": True, "turnId": control.turn_id}


def reset_for_tests() -> None:
    """Clear the registry between isolated tests (never called in production)."""
    _active.clear()
