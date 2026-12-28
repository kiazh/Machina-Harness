"""Prose cannot claim a queued worker unless the turn called delegate."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from machina.core.models import LLMResponse
from machina.core.react_phases import (
    AnswerResult,
    _claims_unbacked_delegation,
    _coordinator_acknowledges_without_action,
    finish_answer,
)
from machina.core.task_run import TaskRunPolicy
from machina.core.turn_state import TurnBudget, TurnState


def test_queued_claim_without_delegate_is_flagged() -> None:
    assert _claims_unbacked_delegation("Queued (`7c1d4bc4`) — Chrome is opening.", [])


def test_queued_claim_with_delegate_is_not_flagged() -> None:
    content = "Queued (`7c1d4bc4`) — Chrome is opening."
    assert not _claims_unbacked_delegation(content, [{"tool": "delegate"}])


def test_normal_replies_are_not_flagged() -> None:
    assert not _claims_unbacked_delegation("Nothing is running yet.", [])
    assert not _claims_unbacked_delegation("That worker finished earlier.", [])
    assert not _claims_unbacked_delegation("", [])


def test_other_tools_do_not_count_as_delegation() -> None:
    content = "Queued (`7c1d4bc4`) — Chrome is opening."
    assert _claims_unbacked_delegation(content, [{"tool": "resident_desktop_run"}])


def _coordinator():
    return SimpleNamespace(resident_coordinator=True)


def test_coordinator_acknowledgement_without_delegate_is_flagged() -> None:
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "On it — opening Discord and finding bloofi.",
        "open discord go look for bloofi and tell him hi",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "I'll open Chrome and search YouTube for that.",
        "open chrome and search youtube for mc mod",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "On it.",
        "open TextEdit",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Allowing that prompt now.",
        "A permission prompt is on screen. Click Allow and tell me what happened.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Declining that prompt and checking what it was.",
        "A permission prompt is on screen. Decline it and tell me what happened.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Accepting the cookie banner now.",
        "Open the site, accept the cookie banner, and tell me the page title.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Counting what's in Downloads now.",
        "Open Finder, go to the Downloads folder, and tell me how many items are in it.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Adding those numbers up.",
        "Open Calculator and add 123 and 456. Tell me the result.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Calculator's working out 84 ÷ 7 now.",
        "Use Calculator to work out 84 divided by 7 and tell me what it displays.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Xbox is loading in the private browser with the cookie banner rejected.",
        "Open https://www.xbox.com/en-CA/ in Machina's private browser, reject the cookie banner, and tell me the page title.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Wikipedia's Canada page is loading in the private browser.",
        "Open https://en.wikipedia.org/wiki/Canada in Machina's private browser and tell me what the page is about in one sentence.",
        [],
    )


def test_coordinator_acknowledgement_guard_allows_real_delegation() -> None:
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "On it — opening Discord and finding bloofi.",
        "open discord go look for bloofi and tell him hi",
        [{"tool": "delegate"}],
    )
    assert not _coordinator_acknowledges_without_action(
        SimpleNamespace(resident_coordinator=False),
        "On it — opening Discord.",
        "open discord",
        [],
    )


def test_coordinator_acknowledgement_guard_skips_internal_and_questions() -> None:
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "On it.",
        "[internal:worker-report] 1 worker result is ready.",
        [],
    )
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "Opening Discord requires you to sign in first.",
        "how do I open Discord?",
        [],
    )
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "No worker is running.",
        "open Discord",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Calculator is showing 17 × 23 = 391.",
        "open Calculator",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        'Activity Monitor\'s window title is "Activity Monitor".',
        "Launch Activity Monitor and tell me its window title.",
        [],
    )
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "A SQL query walks into a bar and orders a join.",
        "Tell me a joke.",
        [],
    )
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "The market shows growth across cloud providers.",
        "Tell me about the browser market.",
        [],
    )
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "I can't open Discord because it isn't installed.",
        "Open Discord and tell me Bloofi's latest message.",
        [],
    )
    assert _coordinator_acknowledges_without_action(
        _coordinator(),
        "Hacker News.",
        "Open https://news.ycombinator.com/ in Machina's private browser and tell me the page title.",
        [],
    )
    assert not _coordinator_acknowledges_without_action(
        _coordinator(),
        "It is an example page.",
        "What is at https://example.com/?",
        [],
    )


def test_finish_answer_replans_when_coordinator_only_acknowledges() -> None:
    import uuid

    async def run() -> None:
        agent = SimpleNamespace(
            agent_id="harness",
            resident_coordinator=True,
            _append_repair_nudge=AsyncMock(),
        )
        message = "open discord go look for bloofi and tell him hi"
        state = TurnState(
            session_id=uuid.uuid4(),
            messages=[{"role": "user", "content": message}],
            pending_chunks=[],
            task_run=TaskRunPolicy(message),
            budget=TurnBudget.for_turn(message),
        )
        response = LLMResponse(
            content="On it — opening Discord and finding bloofi.",
            model="test",
            tool_calls=[],
        )
        result = AnswerResult()
        stream = finish_answer(
            agent,
            state,
            response,
            [SimpleNamespace(name="delegate")],
            user_message=message,
            repair_guard=None,
            repair_verify_guard=None,
            audit=lambda *_, **__: None,
            result=result,
        )
        async for _ in stream:
            pass
        assert result.replanned is True
        assert result.terminal is False
        assert state.repair_nudges == 1
        agent._append_repair_nudge.assert_awaited_once()
        assert (
            agent._append_repair_nudge.await_args.kwargs["event"]
            == "agent_unbacked_coordinator_action"
        )

    asyncio.run(run())
