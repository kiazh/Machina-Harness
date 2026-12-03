"""Intent classification must use the worker assignment, not shared context."""

from machina.core.delegation_gate import assignment_text, is_research_task
from machina.core.task_run import ExplorationPolicy, TaskRunPolicy
from machina.core.turn_state import TurnBudget

DESKTOP = (
    'Open Google Chrome and search YouTube for "yoga". Use resident_desktop_run '
    "on bundle identifier com.google.Chrome with one reviewable sequence: "
    "navigate to https://www.youtube.com/results?search_query=yoga, read the "
    "page with waitMs 2500, and report the exact receipt. Do not click or type."
)


def test_desktop_action_is_not_research() -> None:
    assert not is_research_task(DESKTOP)
    assert not is_research_task("Use resident_desktop_press on Chrome, click Send")


def test_hotel_comparison_is_still_research() -> None:
    assert is_research_task(
        "Find five real hotels in Tokyo for 2 adults and compare live prices, "
        "taxes, and cancellation terms with links."
    )


def test_assignment_text_strips_shared_context_and_contract() -> None:
    prompt = (
        "# Delegation Prompt v3\n\n## Agent\nharness\n\n"
        f"## Assignment\n{DESKTOP}\n\n"
        "## Shared Project Context (read-only)\nThe operator said: fix the bug.\n\n"
        "## Research Standard\nDo not stop at the first page.\n"
    )
    assert assignment_text(prompt) == DESKTOP
    assert not TaskRunPolicy(prompt).active
    assert not ExplorationPolicy(prompt).active


def test_turn_budget_uses_the_assignment_not_shared_context() -> None:
    prompt = (
        "# Delegation Prompt v3\n\n## Agent\nharness\n\n"
        f"## Assignment\n{DESKTOP}\n\n"
        "## Shared Project Context (read-only)\nThe operator said: fix the bug.\n\n"
        "## Research Standard\nDo not stop at the first page.\n"
    )
    budget = TurnBudget.for_turn(prompt)

    assert budget.user_message == DESKTOP
    assert budget.token_budget_exceeded(2_000_000) is False


def test_turn_budget_still_sees_a_real_repair_assignment() -> None:
    prompt = (
        "# Delegation Prompt v3\n\n## Assignment\n"
        "Fix the failing tests in tests/test_foo.py.\n\n"
        "## Shared Project Context\nUnrelated notes.\n"
    )
    budget = TurnBudget.for_turn(prompt)

    assert budget.token_budget_exceeded(2_000_000) is True


def test_real_repair_assignment_still_activates_repair() -> None:
    prompt = (
        "# Delegation Prompt v3\n\n## Assignment\n"
        "Fix the failing tests in tests/test_foo.py.\n\n"
        "## Shared Project Context\nUnrelated notes.\n"
    )
    assert TaskRunPolicy(prompt).active
    assert not TaskRunPolicy(prompt).exploration_loop
