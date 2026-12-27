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
