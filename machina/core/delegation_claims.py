"""Guards that keep an acknowledgement or invented worker claim from ending a turn.

The resident coordinator's only acting path is ``delegate``. These guards detect
prose that promises work (or invents a queued worker id) without a delegate call
and ask the agent for one bounded repair step.
"""

from __future__ import annotations

import re
from typing import Any

_QUEUED_WORKER_CLAIM = re.compile(r"\bqueued\b[^\n]{0,80}\b[0-9a-f]{8}\b", re.IGNORECASE)
_COORDINATOR_WORK_REQUEST = re.compile(
    r"\b(?:open|launch|click|type|press|scroll|search|find|look\s+(?:for|up)|"
    r"go\s+(?:to|look)|message|text|send|email|tell|play|watch|draw|sketch|paint|"
    r"make|create|write|edit|fix|run|install|download|navigate|close|quit|show|"
    r"check|call|book|buy|order|set|turn|move|copy|drag|select|delete|remove|"
    r"post|reply|comment|follow|subscribe|browse)\b",
    re.IGNORECASE,
)
_COORDINATOR_QUESTION = re.compile(
    r"^\s*(?:how|what|why|when|where|who|which|does|do|is|are)\b", re.IGNORECASE
)
_COORDINATOR_ACK_PREFIX = re.compile(
    r"^\s*(?:on it|i'?m on it|working on it|got it|doing (?:it|that)(?: now)?|"
    r"sure(?: thing)?|ok(?:ay)?|alright|will do)\b",
    re.IGNORECASE,
)
_COORDINATOR_ACTION_PROMISE = re.compile(
    r"^\s*(?:(?:on it|i'?m on it|working on it|got it|doing (?:it|that)(?: now)?|"
    r"sure(?: thing)?|ok(?:ay)?|alright|will do)\b[\s—–\-:,.]*)?"
    r"(?:(?:i'?m|i am|i'?ll|i will|let me|going to)\s+)?"
    r"(?:(?:opening|launching|looking|searching|finding|checking|messaging|texting|"
    r"sending|playing|watching|drawing|sketching|painting|creating|making|writing|"
    r"editing|fixing|running|installing|downloading|navigating|starting|handling|"
    r"working on|taking care of)\b|"
    r"(?:open|launch|look|search|find|check|message|text|send|play|watch|draw|"
    r"sketch|paint|create|make|write|edit|fix|run|install|download|navigate|"
    r"start|handle|work on|take care of)\b)",
    re.IGNORECASE,
)


def _coordinator_acknowledges_without_action(
    agent: Any,
    content: str,
    user_message: str,
    tool_calls_made: list[dict[str, Any]],
) -> bool:
    """True when the Maki coordinator promises work but called no tool.

    The resident coordinator's only acting path is the delegate tool. A
    progress-style acknowledgement without a delegate call is a silent no-op:
    no worker is running and the operator sees nothing happen.
    """
    if not getattr(agent, "resident_coordinator", False):
        return False
    if any(str(entry.get("tool") or "") == "delegate" for entry in tool_calls_made):
        return False
    request = (user_message or "").strip()
    if not request or request.startswith("[internal:"):
        return False
    if _COORDINATOR_QUESTION.search(request) and "?" in request:
        return False
    if not _COORDINATOR_WORK_REQUEST.search(request):
        return False
    reply = (content or "").strip()
    if not reply or len(reply) > 600:
        return False
    return bool(_COORDINATOR_ACK_PREFIX.search(reply) or _COORDINATOR_ACTION_PROMISE.search(reply))


async def _nudge_unbacked_delegation(agent: Any, state: Any, content: str) -> None:
    """Force one retry when prose claims a worker the turn never queued."""
    await agent._append_repair_nudge(
        session_id=state.session_id,
        content=content,
        text=(
            "You wrote a queued-worker claim but did not call the delegate tool in "
            "this turn. Do not invent a worker id. If the task still needs doing, "
            "call delegate now with the full task. Otherwise say plainly that "
            "nothing is running."
        ),
        messages=state.messages,
        pending_chunks=state.pending_chunks,
        event="agent_unbacked_delegation",
    )


async def _nudge_coordinator_action(agent: Any, state: Any, content: str) -> None:
    """Force one retry when the coordinator acknowledged work without acting."""
    await agent._append_repair_nudge(
        session_id=state.session_id,
        content=content,
        text=(
            "You replied with an acknowledgement or promise but did not call the "
            "delegate tool in this turn, so no work is running. Do not send another "
            "acknowledgement and do not narrate future steps. If the operator asked "
            "you to act, call delegate now with the complete request; if this is only "
            "a direct conversational answer, answer it plainly without promising action."
        ),
        messages=state.messages,
        pending_chunks=state.pending_chunks,
        event="agent_unbacked_coordinator_action",
    )


def _claims_unbacked_delegation(content: str, tool_calls_made: list[dict[str, Any]]) -> bool:
    """True when prose claims a queued worker but no delegate call happened."""
    if not content or not _QUEUED_WORKER_CLAIM.search(content):
        return False
    return not any(str(entry.get("tool") or "") == "delegate" for entry in tool_calls_made)
