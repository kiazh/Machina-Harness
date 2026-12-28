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
    r"allowing|declining|accepting|rejecting|approving|denying|clicking|pressing|"
    r"reading|confirming|dismissing|closing|quitting|scrolling|selecting|choosing|"
    r"answering|responding|continuing|finishing|completing|taking|counting|listing|"
    r"computing|calculating|adding|subtracting|multiplying|dividing|summing|"
    r"gathering|scanning|reviewing|inspecting|fetching|pulling|getting|grabbing|"
    r"working on|taking care of)\b|"
    r"(?:open|launch|look|search|find|check|message|text|send|play|watch|draw|"
    r"sketch|paint|create|make|write|edit|fix|run|install|download|navigate|"
    r"start|handle|allow|decline|accept|reject|approve|deny|click|press|read|"
    r"confirm|dismiss|close|quit|scroll|select|choose|answer|respond|continue|"
    r"finish|complete|take|count|list|compute|calculate|add|subtract|multiply|"
    r"divide|sum|gather|scan|review|inspect|fetch|pull|get|grab|"
    r"work on|take care of)\b)",
    re.IGNORECASE,
)
# Any present-participle opener ("Counting what's in Downloads now") promises
# progress. The coordinator cannot act without delegate, so treat it as a claim.
_COORDINATOR_GERUND_PROMISE = re.compile(
    r"^\s*(?:(?:on it|got it|sure|ok(?:ay)?|alright|will do)\b[\s—–\-:,.]*)?"
    r"(?:(?:i'?m|i am)\s+)?(?!nothing\b|no\b)[a-z]{3,}ing\b",
    re.IGNORECASE,
)
_COORDINATOR_DESKTOP_ACTION = re.compile(
    r"\b(?:open|launch|click|type|press|scroll|drag|select|choose|navigate|compute|calculate|"
    r"work\s+out|reject|accept|decline|allow|screenshot|draw|sketch)\b",
    re.IGNORECASE,
)
_COORDINATOR_ACTION_START = re.compile(
    r"^\s*(?:please\s+|can you\s+|could you\s+|go\s+ahead\s+and\s+)?(?:open|launch|click|"
    r"type|press|scroll|drag|select|choose|navigate|compute|calculate|work\s+out|reject|"
    r"accept|decline|allow|screenshot|draw|sketch)\b",
    re.IGNORECASE,
)
_COORDINATOR_URL_REQUEST = re.compile(r"https?://", re.IGNORECASE)
_COORDINATOR_APP_CONTEXT = re.compile(
    r"\b(?:app|application|calculator|finder|discord|messages|settings|browser|"
    r"web\s?page|page|tab|window|screen|dialog|prompt|cookie|banner|folder|downloads|"
    r"file)\b",
    re.IGNORECASE,
)
_COORDINATOR_LIVE_STATE_CLAIM = re.compile(
    r"\b(?:window title|page title|title is|window is|is open|already open|now open|"
    r"show(?:s|ing)?|display(?:s|ing)?|clicked|rejected|accepted|declined|allowed|"
    r"dismissed|frontmost|on screen|already there|already exists?|already present|"
    r"already set up|still there|contains exactly|is deleted|was deleted)\b",
    re.IGNORECASE,
)
_COORDINATOR_BLOCKER_REPLY = re.compile(
    r"\b(?:can't|cannot|unable|couldn't|failed|blocked|not running|not installed|"
    r"need(?:s)? you|please|which|would you|should i)\b",
    re.IGNORECASE,
)

# A progress clause with a subject ("Calculator's working out 84 ÷ 7 now",
# "Xbox is loading ... with the cookie banner rejected") is also an unbacked
# action promise. "showing/displaying" are deliberately absent: they state a
# visible fact rather than promise work.
_COORDINATOR_PROGRESS_PROMISE = re.compile(
    r"(?:'s|’s|\bis|\bare)\s+(?:(?:now|already|currently|just|still|busy)\s+)*"
    r"(?:loading|opening|working|checking|counting|adding|subtracting|multiplying|"
    r"dividing|computing|calculating|reading|looking|searching|finding|sending|"
    r"clicking|pressing|allowing|declining|accepting|rejecting|handling|continuing|"
    r"launching|starting|running|installing|downloading|navigating|drawing|writing|"
    r"editing|fixing|making|creating|playing|watching|updating|processing|fetching|"
    r"grabbing|pulling|scanning|reviewing|inspecting|testing|trying|getting|going)\b",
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
    progress = _COORDINATOR_PROGRESS_PROMISE.search(reply)
    if progress and re.match(r"^\s*(?:no|nothing|none|nobody)\b", reply, re.IGNORECASE):
        progress = None
    desktop_request = bool(
        _COORDINATOR_DESKTOP_ACTION.search(request)
        and (_COORDINATOR_ACTION_START.search(request) or _COORDINATOR_APP_CONTEXT.search(request))
    )
    url_request = bool(
        _COORDINATOR_URL_REQUEST.search(request) and _COORDINATOR_ACTION_START.search(request)
    )
    live_state_claim = bool(
        ((desktop_request and _COORDINATOR_LIVE_STATE_CLAIM.search(reply)) or url_request)
        and not reply.rstrip().endswith("?")
        and not _COORDINATOR_BLOCKER_REPLY.search(reply)
    )
    return bool(
        _COORDINATOR_ACK_PREFIX.search(reply)
        or _COORDINATOR_ACTION_PROMISE.search(reply)
        or _COORDINATOR_GERUND_PROMISE.search(reply)
        or progress
        or live_state_claim
    )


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
