"""Presentation helpers for ReAct loop events.

Auto-parallel synthesis used to be stream-only. Both transports now present
the same synthesis: its text once (when non-empty), then token usage. Keeping
the shape here prevents the two loop adapters from drifting again.
"""

from __future__ import annotations

from machina.core.models import AgentResponse, StreamEvent

__all__ = ["auto_response_events"]


def auto_response_events(response: AgentResponse) -> list[StreamEvent]:
    """Events that present an auto-parallel synthesis before its terminal."""
    events: list[StreamEvent] = []
    if response.content:
        # Report the synthesis once as a text event. run() ignores
        # intermediate events and returns the terminal response.
        events.append(StreamEvent(type="text", content=response.content))
    events.append(StreamEvent(type="token_usage", tokens_used=response.tokens_used))
    return events
