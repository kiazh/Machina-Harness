"""RSI treats a budget/deadline checkpoint as neutral, not a success."""

from __future__ import annotations

from types import SimpleNamespace

from machina.memory.rsi import operational_reward, summarize_outcome


def _response(content: str):
    return SimpleNamespace(
        content=content,
        tool_calls=[{"tool": "terminal", "outcome": "completed"}],
        tokens_used=10,
        iterations=2,
        outcome="completed",
    )


def test_budget_checkpoint_is_neutral_for_rsi() -> None:
    outcome = summarize_outcome(
        _response("[Budget checkpoint: this report was finalized at the per-turn limit.]")
    )

    assert outcome["checkpoint"] is True
    assert operational_reward(outcome) == 0.0


def test_normal_completed_tool_turn_keeps_positive_reward() -> None:
    outcome = summarize_outcome(_response("Done."))

    assert outcome["checkpoint"] is False
    assert operational_reward(outcome) == 0.2
