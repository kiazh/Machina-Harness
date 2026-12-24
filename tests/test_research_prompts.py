"""The research standard and coordinator stance are part of the shipped prompts."""

from __future__ import annotations

from machina.core.agent import SUBAGENT_SYSTEM_PROMPT, SYSTEM_PROMPT
from machina.core.agent_def import BUILTIN_AGENTS
from machina.core.agent_prompts import RESIDENT_WORKER_SYSTEM_PROMPT
from machina.core.delegation_gate import (
    RESEARCH_STANDARD,
    TOOL_CHOICE_RULE,
    is_research_task,
)
from machina.core.orchestrator import RESIDENT_BROWSER_FALLBACK, Orchestrator
from machina.resident.life import PERSONA
from machina.resident.runtime import COORDINATOR_POLICY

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


def test_coordinator_policy_forbids_relaying_partial_work_and_open_questions() -> None:
    policy = COORDINATOR_POLICY
    assert "Never relay a worker's partial, truncated, or snippet-only result" in policy
    assert "Want me to" in policy
    assert "finish it or name the real blocker" in policy
    assert "check the standing instructions first" in policy
    assert "prepare the exact final step" in policy
    assert "explicit approval card" in policy
    assert "Do not lecture or refuse by default" in policy


def test_tool_choice_rule_is_in_every_research_surface() -> None:
    assert "Choose the fastest reliable route" in TOOL_CHOICE_RULE
    assert "curl, wget, python3" in TOOL_CHOICE_RULE
    assert "pdftotext" in TOOL_CHOICE_RULE
    assert "yt-dlp" in TOOL_CHOICE_RULE
    assert "Never use a browser or desktop control when shell can do the job" in TOOL_CHOICE_RULE

    assert TOOL_CHOICE_RULE in SYSTEM_PROMPT
    assert TOOL_CHOICE_RULE in SUBAGENT_SYSTEM_PROMPT
    assert TOOL_CHOICE_RULE not in COORDINATOR_POLICY
    assert TOOL_CHOICE_RULE not in RESIDENT_WORKER_SYSTEM_PROMPT
    assert TOOL_CHOICE_RULE in BUILTIN_AGENTS["researcher"].system_prompt
    assert TOOL_CHOICE_RULE in RESEARCH_STANDARD
    assert TOOL_CHOICE_RULE in Orchestrator._with_research_contract(RESEARCH_TASK)


def test_research_contract_starts_static_then_escalates() -> None:
    assert "Start with a fast static fetch" in RESEARCH_STANDARD
    assert "terminal/curl or web_extract" in RESEARCH_STANDARD
    assert "Record which route (tool and URL) produced each number" in RESEARCH_STANDARD


def test_resident_fallback_prefers_direct_tools_and_honors_requested_chrome() -> None:
    text = RESIDENT_BROWSER_FALLBACK
    assert "prefer built-in tools before shell commands" in text
    assert "web_form_inspect for public forms" in text
    assert "backend=opencli" in text
    assert "record which route produced each number" in text


def test_coordinator_fans_out_broad_research_and_synthesizes_one_result() -> None:
    assert "2-4 independent workers" in COORDINATOR_POLICY
    assert "one batch" in COORDINATOR_POLICY
    assert "by source or candidate group" in COORDINATOR_POLICY
    assert "synthesize one ranked result" in COORDINATOR_POLICY
    assert "never relay each worker separately" in COORDINATOR_POLICY
    assert "one parallel track" in Orchestrator._with_research_contract("Find hotels in Tokyo")


def test_coordinator_passes_explicit_routes_and_hands_off_the_full_outcome() -> None:
    assert "Keep dependent steps in one worker assignment" in COORDINATOR_POLICY
    assert (
        "Preserve any browser, account, or app the operator explicitly requests"
        in COORDINATOR_POLICY
    )
    assert "call the corresponding brokered send or submit tool" in COORDINATOR_POLICY
    assert "explicit approval card" in COORDINATOR_POLICY
    assert "your first sentence is one short question" in COORDINATOR_POLICY
    assert "whether to lift it" in COORDINATOR_POLICY
    assert "Do not answer with a policy statement or a lecture" in COORDINATOR_POLICY


def test_maki_persona_has_operator_agency_and_no_offer_ending() -> None:
    persona = " ".join(PERSONA.lower().split())
    assert "work like an operator with agency" in persona
    assert "finish authorized work" in persona
    assert "offering to continue" in persona
    assert "want me to" not in persona
    # The screen-native Maki voice: a dry, snarky person living in the machine
    # who acts first and keeps the talk short.
    assert "lives inside the computer" in persona
    assert "snarky" in persona
    assert "act first" in persona
    assert "drawn straight on screen" in persona


def test_coordinator_keeps_chatter_out_of_the_way_of_actions() -> None:
    policy = " ".join(COORDINATOR_POLICY.lower().split())
    assert "actually calling delegate in this turn" in policy
    assert "never answer a work request with only an acknowledgement" in policy
    assert "after a delegate call is queued" in policy
    assert "keep the acknowledgement to one short factual sentence" in policy
    assert "never narrate internal steps" in policy
    assert "never promise to report back" in policy
    assert "computer(action='sketch')" in policy
