"""Typed stream events for tool completions and approval pauses.

AH-AUDIT-030: pauses travel beside the result event so SSE/transports can pause
mid-turn with request binding instead of parsing prose. The same constructor is
used by completion-time and provider-order recording paths.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from machina.core.models import StreamEvent

__all__ = ["approval_pause_events"]


def approval_pause_events(
    pauses: Iterable[Any],
    *,
    tool_name: str,
    call_id: str,
    trace: Any = None,
) -> Iterator[StreamEvent]:
    """Yield one ``needs_approval`` event per typed pause carrying an id."""
    for pause in pauses:
        if not isinstance(pause, dict) or not pause.get("request_id"):
            continue
        if trace is not None:
            trace.record_approval_pause(pause)
        yield StreamEvent(
            type="needs_approval",
            content=str(pause.get("request_id", "")),
            tool_name=tool_name,
            tool_args={
                "requestId": str(pause.get("request_id", "")),
                "sessionId": str(pause.get("session_id", "")),
                "operation": str(pause.get("operation", "")),
                "target": str(pause.get("target", "")),
                "status": str(pause.get("status", "pending")),
            },
            tool_call_id=call_id,
        )
