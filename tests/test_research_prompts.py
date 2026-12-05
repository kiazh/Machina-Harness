"""The research standard and coordinator stance are part of the shipped prompts."""

from __future__ import annotations

from machina.core.agent_def import BUILTIN_AGENTS
from machina.core.delegation_gate import (
    RESEARCH_STANDARD,
    is_research_task,
)
from machina.core.orchestrator import Orchestrator

RESEARCH_TASK = (
    "Find the five cheapest real hotels in Tokyo for 2026-12-12 to 2026-12-14, "
    "2 adults, 1 room. Open the actual booking pages."
)
CODING_TASK = "Fix the failing parser test and run the focused pytest."


def test_research_assignment_carries_the_depth_contract() -> None:
    prompt = Orchestrator._with_research_contract(RESEARCH_TASK)
    assert is_research_task(RESEARCH_TASK)
    assert "## Research Standard" in prompt
    assert "at least three query variants" in prompt
    assert "AI overviews" in prompt
    assert "at least five candidates or both pages" in prompt
    assert "cancellation policy" in prompt
    assert "what I could not verify" in prompt
    assert "Never ask the parent or user whether to continue" in prompt


def test_coding_assignment_does_not_carry_the_contract() -> None:
    prompt = Orchestrator._with_research_contract(CODING_TASK)
    assert not is_research_task(CODING_TASK)
    assert prompt == CODING_TASK
    assert "## Research Standard" not in prompt


def test_researcher_agent_def_uses_the_same_standard() -> None:
    researcher = BUILTIN_AGENTS["researcher"]
    assert RESEARCH_STANDARD in researcher.system_prompt
    assert {"web_browse", "web_crawl", "web_search"} <= set(researcher.tools)
    assert "write_file" not in researcher.tools
    assert "terminal" not in researcher.tools


def test_research_contract_starts_static_then_escalates() -> None:
    assert "Start with a fast static fetch" in RESEARCH_STANDARD
    assert "terminal/curl or web_extract" in RESEARCH_STANDARD
    assert "Record which route (tool and URL) produced each number" in RESEARCH_STANDARD
