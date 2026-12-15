"""Deterministic harness playbooks and their required prompt tail."""

from __future__ import annotations

import asyncio
import uuid

from machina.core.assembler import PromptAssembler
from machina.core.continuity import build_context_messages
from machina.core.models import Session
from machina.core.playbooks import PLAYBOOKS, task_playbook, task_playbook_name
from machina.core.prompt import build_system_prompt
from machina.soulspec.schema import SoulSpec


def _soul_spec() -> SoulSpec:
    return SoulSpec(
        name="t",
        persona=SoulSpec.Persona(name="t", system_prompt="CORE IDENTITY"),
    )


def _build(message: str) -> str:
    session = Session(id=uuid.uuid4())
    session.context_budget = 8000
    return build_system_prompt(
        _soul_spec(),
        None,
        session,
        message,
        [],
        None,
        "skipped",
        {},
        [],
        set(),
    )


def test_bug_fix_playbook_is_selected_for_a_code_issue() -> None:
    protocol = task_playbook("Fix the failing test in src/app.py")
    assert "Harness playbook: bug fix" in protocol
    assert "first wrong decision" in protocol
    assert "smallest source change" in protocol
    assert "evidence" in protocol
    assert len(protocol) < 1200


def test_coarse_debug_triage_does_not_override_a_design_build() -> None:
    from machina.core.playbooks import task_playbook_name

    prompt = (
        "Build a landing page for a coffee shop. Verify at 390px and 1440px and fix issues. "
        "Deliver index.html and styles.css."
    )
    assert task_playbook_name(prompt, triage="debug") == "design"
    assert task_playbook_name("Fix the failing test in src/app.py", triage="debug") == "bug-fix"


def test_playbooks_are_small_and_distinct() -> None:
    assert all(text and len(text) < 1200 for text in PLAYBOOKS.values())
    assert len(set(PLAYBOOKS.values())) == len(PLAYBOOKS)


def test_no_playbook_for_greeting_or_plain_read() -> None:
    assert task_playbook("hello") == ""
    assert task_playbook("Read README.md and reply with its first heading") == ""


def test_playbook_is_added_to_issue_prompts() -> None:
    assert "Harness playbook: feature" in _build("pytest --collect-only needs a shortcut")
    assert "Harness playbook: bug fix" in _build("Fix the traceback in src/app.py")


def test_self_configuration_requests_route_deterministically() -> None:
    from machina.core.capability_router import route_prompt
    from machina.core.playbooks import is_self_configuration_request

    for prompt in (
        "add qwen-home provider",
        "change the theme",
        "add an MCP server",
        "install a skill",
        "update config",
        "add a provider to your config",
    ):
        assert is_self_configuration_request(prompt), prompt
        assert task_playbook_name(prompt) == "self-config", prompt
        route = route_prompt(prompt)
        assert route.playbook == "self-config", prompt
        assert "config_get" in route.tools, prompt

    for prompt in (
        "add provider interface to the app",
        "add a provider abstraction",
        "fix provider bug",
        "change model architecture",
        "read config file",
        "review the provider code",
        "Add a provider option to the CLI parser",
    ):
        assert not is_self_configuration_request(prompt), prompt
        assert task_playbook_name(prompt) != "self-config", prompt

    playbook = task_playbook("add qwen-home provider")
    assert "Harness playbook: self configuration" in playbook
    assert "machina providers add" in playbook
    assert "never edit ~/.config/opencode/opencode.json" in playbook.lower()
    assert len(playbook) < 1200


def test_playbook_selection_is_deterministic() -> None:
    assert "bug fix" in task_playbook("Fix the crash in app.py")
    assert "feature" in task_playbook("Add a --json flag to export")
    assert "refactor" in task_playbook("Refactor the session store")
    assert "performance" in task_playbook("Make the export 50% faster")
    assert "review" in task_playbook("Review this PR for correctness")
    assert "research" in task_playbook("Research the best approach and cite sources")
    assert "complex" in task_playbook("Plan a multi-phase migration across the codebase")
    assert "design and UI" in task_playbook("Review the settings screen for accessibility")
    assert "web task" in task_playbook("Scrape the product pages and extract prices")


def test_harness_playbook_tool_lists_and_returns_a_playbook() -> None:
    from machina.tools.harness import harness_playbook
    from machina.tools.tool_loader import tool_load

    assert "harness_playbook" in tool_load()
    listed = asyncio.run(harness_playbook())
    assert "bug-fix:" in listed
    text = asyncio.run(harness_playbook("bug-fix"))
    assert "Harness playbook: bug fix" in text


def test_explicit_subclass_beats_design_noun_on_implement_tasks() -> None:
    # ``implement`` routing owns the research > perf > web > refactor >
    # complex > design priority; a design noun must not reroute an explicit
    # research/perf/refactor request to the design-review checklist.
    assert "research" in task_playbook("Research website builders and cite sources")
    assert "performance" in task_playbook("Make the website 50% faster")
    assert "refactor" in task_playbook("Refactor the dashboard component")


def test_plain_website_build_and_debug_or_review_design_still_route_design() -> None:
    assert "design and UI" in task_playbook("Build a website")
    assert "design and UI" in task_playbook("Fix the layout in src/app.py")
    assert "design and UI" in task_playbook("Review the settings screen for accessibility")


def test_ambiguous_non_ui_phrase_with_design_word_gets_no_design_playbook() -> None:
    # The non-UI guard applies on the ambiguous path too, not only implement.
    assert task_playbook("visual algorithm") == ""
    assert "design and UI" not in task_playbook("screen the database queries")


def test_system_prompt_keeps_delegation_and_agent_phrases() -> None:
    from machina.core.agent_prompts import SYSTEM_PROMPT

    assert "general-purpose agent" in SYSTEM_PROMPT
    assert "Independent calls run concurrently up to the configured limit" in SYSTEM_PROMPT
    assert "Workers inherit restrictions and cannot approve actions" in SYSTEM_PROMPT


def test_design_review_skill_parses_and_is_compact() -> None:
    from pathlib import Path

    from machina.core.assembler import get_token_count
    from machina.skills.registry import SkillParser

    skill = SkillParser.parse(Path(__file__).resolve().parents[1] / "skills/design-review/SKILL.md")
    assert "design-review" in skill.skill_metadata.task_families
    assert get_token_count(skill.content) < 1200


def test_playbook_survives_system_prompt_truncation() -> None:
    protocol = task_playbook("Fix the failing test in src/app.py")
    messages = build_context_messages(
        "PERSONA " * 10000,
        None,
        [],
        PromptAssembler(),
        None,
        [],
        [],
        "q",
        0,
        [],
        8000,
        required_tail=protocol,
    )
    assert "Harness playbook: bug fix" in messages[0]["content"]
    assert "first wrong decision" in messages[0]["content"]


def test_design_reference_selects_design_and_names_taste_and_delegation() -> None:
    from machina.core.playbooks import task_playbook_name

    name = task_playbook_name("Build a portfolio site inspired by https://kiarad.dev/")
    assert name == "design"
    text = PLAYBOOKS["design"]
    assert "design_extract" in text
    assert "design-taste" in text
    assert "delegate_task" in text


def test_design_reference_routes_the_taste_skill_automatically() -> None:
    from machina.skills.registry import SkillRegistry
    from machina.skills.workflow import plan_workflow

    registry = SkillRegistry()
    registry.load_all()
    workflow = plan_workflow(
        "Redesign the dashboard using this screenshot as a visual reference",
        skills=registry,
    )
    assert "design-taste" in [skill.name for skill in workflow.skills]


def test_reference_build_prompt_carries_the_design_playbook() -> None:
    prompt = _build("Build a portfolio site inspired by https://kiarad.dev/")
    assert "Harness playbook: design and UI" in prompt
    assert "design_extract" in prompt
    assert "delegate_task" in prompt


def test_benchmark_task_prompts_route_to_their_intended_playbook() -> None:
    from machina.core.playbooks import task_playbook_name

    cases = {
        "bug-fix": "The test suite is failing. Reproduce it, find the root cause, make the smallest source fix, and run the focused test again.",
        "refactor": "Refactor the duplicated discount logic into a discount_for(total) helper. Do not change behavior. Keep the tests green.",
        "perf": "Make sum_squares much faster without changing its result. Keep the tests green and measure before/after.",
        "review": "Review diff.patch for correctness. Write review.md with the defect, severity, and a file:line reference. Do not edit the source.",
        "research": "Research the current release code from the local docs and cite the source path.",
        "explore": "Explore this repository. Write explore.md with the entry point, the call flow, and file:line references.",
        "complex": "Add a restock method, fix the negative-stock bug, and remove duplicated validation. Keep tests green and add a regression test.",
        "design": "Build a small landing page for a fictional coffee shop with a hero, menu, and contact section. Verify it in a browser.",
        "web": "Visit https://example.com/product and extract the product price into answer.md.",
    }
    for expected, prompt in cases.items():
        assert task_playbook_name(prompt) == expected, (expected, prompt)
