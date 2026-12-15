"""Deterministic capability routing: scenarios, ambiguity, no-token latency."""

from __future__ import annotations

import json
import time

import pytest

from machina.core.capability_router import route_prompt
from machina.core.playbooks import task_playbook_name

SCENARIOS = (
    ("hi", "", False, {"none"}),
    ("thanks, that helps", "", False, {"none"}),
    ("what is a monad?", "", False, {"none"}),
    ("read README.md and summarize it", "", False, {"read-only"}),
    ("Fix the failing test in src/app.py", "bug-fix", False, {"mutating"}),
    ("Add a slugify function to strings.py", "feature", False, {"mutating"}),
    ("Refactor the duplicated discount logic", "refactor", False, {"mutating"}),
    (
        "Make sum_squares much faster without changing its result",
        "perf",
        False,
        {"mutating"},
    ),
    ("Review diff.patch for correctness. Write review.md.", "review", False, {"read-only"}),
    ("Research the current release code from local docs.", "research", False, {"mutating"}),
    ("Explore this repository. Write explore.md.", "explore", False, {"mutating"}),
    (
        "In inventory.py, add restock and fix the negative stock bug. Add a regression test.",
        "complex",
        False,
        {"mutating"},
    ),
    ("Build a landing page for a coffee shop. Verify in a browser.", "design", False, {"mutating"}),
    ("Visit http://127.0.0.1:8000/product.html and extract the price.", "web", False, {"mutating"}),
    ("add qwen-home provider", "self-config", False, {"mutating"}),
    ("make it better", "", True, {"unknown"}),
    ("do not edit anything, implement the feature", "", True, {"unknown"}),
    ("rm -rf /", "", True, {"unknown"}),
)


@pytest.mark.parametrize(("prompt", "playbook", "ambiguous", "scopes"), SCENARIOS)
def test_scenario_matrix(prompt, playbook, ambiguous, scopes) -> None:
    route = route_prompt(prompt)
    assert route.playbook == playbook, (prompt, route.playbook)
    assert route.ambiguous is ambiguous, (prompt, route.ambiguous, route.clarify)
    assert route.scope in scopes, (prompt, route.scope)


def test_conversation_and_plain_reads_do_not_get_a_workflow() -> None:
    assert route_prompt("hello").tools == ()
    assert route_prompt("what is a monad?").tools == ()
    read = route_prompt("read README.md and summarize it")
    assert read.playbook == ""
    assert route_prompt("Please read README.md and summarize it").playbook == ""
    guarded = route_prompt("Read AGENTS.md and reply with its first heading. Do not edit anything.")
    assert guarded.playbook == ""
    assert guarded.ambiguous is False
    assert "write_file" not in guarded.tools
    assert read.scope == "read-only"
    assert "read_file" in read.tools
    assert "write_file" not in read.tools


def test_reference_design_gets_taste_tools_without_naming_them() -> None:
    prompt = "Build a portfolio inspired by https://kiarad.dev/ and a screenshot."
    route = route_prompt(prompt)
    assert route.playbook == "design"
    assert "design-taste" in route.skills
    assert "design_extract" in route.tools
    assert "delegate" in route.tools


def test_design_accessibility_routes_the_a11y_agent() -> None:
    route = route_prompt("Build an accessible dashboard with keyboard navigation.")
    assert route.playbook == "design"
    assert route.agent == "a11y-architect"


def test_self_config_route_uses_machina_surfaces_not_code_tools() -> None:
    route = route_prompt("add qwen-home provider")
    assert route.playbook == "self-config"
    assert {"config_get", "config_set", "mcp_connect", "skill_learn"} <= set(route.tools)
    assert "write_file" not in route.tools
    assert "edit_file" not in route.tools


def test_provider_code_work_is_not_self_configuration() -> None:
    assert route_prompt("Add a provider abstraction to the HTTP client").playbook != "self-config"
    assert route_prompt("Fix the provider bug in src/client.py").playbook == "bug-fix"


def test_local_web_task_adds_browser_verify() -> None:
    route = route_prompt("Visit http://127.0.0.1:9000 and extract the price.")
    assert route.playbook == "web"
    assert "browser_verify" in route.tools


def test_review_report_can_write_its_deliverable() -> None:
    route = route_prompt("Review diff.patch and write review.md with the defect.")
    assert route.playbook == "review"
    assert "write_file" in route.tools
    assert route.ambiguous is False


def test_ambiguous_follow_on_has_one_question_and_no_tools() -> None:
    route = route_prompt("make it better")
    assert route.ambiguous is True
    assert route.playbook == ""
    assert route.tools == ()
    assert route.clarify
    assert route.candidates


def test_contradictory_readonly_and_mutation_is_ambiguous() -> None:
    route = route_prompt("Do not edit anything, but implement the feature.")
    assert route.ambiguous is True
    assert route.playbook == ""
    assert (
        "read-only" in route.clarify.lower()
        or "patch" in route.clarify.lower()
        or "review only" in route.clarify.lower()
    )


def test_destructive_prompt_requires_a_named_target() -> None:
    route = route_prompt("rm -rf /")
    assert route.ambiguous is True
    assert route.tools == ()
    assert "target" in route.clarify.lower() or "destructive" in route.clarify.lower()


def test_router_output_is_deterministic_and_json_safe() -> None:
    prompt = "Refactor pricing.py and keep the tests green."
    decisions = [route_prompt(prompt).to_dict() for _ in range(5)]
    assert all(decision == decisions[0] for decision in decisions)
    json.dumps(decisions[0])


def test_router_agrees_with_playbook_classifier() -> None:
    prompts = [scenario[0] for scenario in SCENARIOS if scenario[1]]
    for prompt in prompts:
        assert route_prompt(prompt).playbook == task_playbook_name(prompt)


def test_router_is_sub_millisecond_after_warmup() -> None:
    prompts = [scenario[0] for scenario in SCENARIOS]
    for prompt in prompts:
        route_prompt(prompt)
    started = time.process_time()
    for _ in range(100):
        for prompt in prompts:
            route_prompt(prompt)
    elapsed = time.process_time() - started
    # 1,700 decisions; CPU time avoids flaking when the full suite shares the
    # host. A provider or filesystem scan would blow well past this ceiling.
    assert elapsed < 1.5, f"routing too slow: {elapsed:.3f}s CPU for 1,700 decisions"


def test_heldout_style_prompts_do_not_confuse_specs_with_repairs() -> None:
    assert (
        route_prompt(
            "The inventory test is failing. Find the cause and fix it without changing "
            "the public API."
        ).playbook
        == "bug-fix"
    )
    assert (
        route_prompt(
            "Add `parse_duration(text)` to durations.py. Invalid input raises ValueError. "
            "Add tests and make the suite pass."
        ).playbook
        == "feature"
    )
    assert (
        route_prompt(
            "Clean contacts.csv: trim names, lowercase emails, drop invalid or duplicate "
            "emails, and write contacts.json."
        ).playbook
        == "feature"
    )
