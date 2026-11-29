"""Terminal stop rails for one ReAct turn.

``select_stop`` owns the loop's exact stop precedence: repair deadline, repair
token budget, task-run policy, then whole-repository exploration policy. It is
pure: it reads the supplied state and never mutates the budget, policies, or
counters. ``TurnState.check_stop`` remains the public seam and wraps the
decision in :class:`TurnStop`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from machina.core.repair_gate import REPAIR_DEADLINE_TEXT
from machina.core.token_budget import REPAIR_TOKEN_BUDGET_TEXT

STOP_REPAIR_DEADLINE = "repair_deadline"
STOP_REPAIR_TOKEN_BUDGET = "repair_token_budget"
STOP_TASK_RUN = "task_run"

__all__ = [
    "STOP_REPAIR_DEADLINE",
    "STOP_REPAIR_TOKEN_BUDGET",
    "STOP_TASK_RUN",
    "TurnStop",
    "select_stop",
]


class _Budget(Protocol):
    def deadline_exceeded(self) -> bool: ...

    def token_budget_exceeded(self, total_tokens: int) -> bool: ...


class _TaskRun(Protocol):
    def stop_reason(self, *, turns: int, tool_calls: int) -> str | None: ...


class _Exploration(Protocol):
    def stop_reason(self) -> str | None: ...


@dataclass(frozen=True)
class TurnStop:
    """One terminal stop selected for the turn."""

    kind: str
    text: str


def select_stop(
    *,
    budget: _Budget,
    task_run: _TaskRun,
    exploration: _Exploration,
    total_tokens: int,
    iteration: int,
    tool_calls: int,
) -> TurnStop | None:
    """Apply the deadline -> token -> task-run -> exploration precedence."""
    if budget.deadline_exceeded():
        return TurnStop(STOP_REPAIR_DEADLINE, REPAIR_DEADLINE_TEXT)
    if budget.token_budget_exceeded(total_tokens):
        return TurnStop(STOP_REPAIR_TOKEN_BUDGET, REPAIR_TOKEN_BUDGET_TEXT)
    reason = task_run.stop_reason(turns=iteration, tool_calls=tool_calls)
    if reason is not None:
        return TurnStop(STOP_TASK_RUN, reason)
    reason = exploration.stop_reason()
    if reason is not None:
        return TurnStop(STOP_TASK_RUN, reason)
    return None
