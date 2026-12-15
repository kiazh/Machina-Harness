"""Machina answers self-knowledge questions from its canonical catalog."""

from __future__ import annotations

import uuid

from machina.core.capability_router import route_prompt
from machina.core.models import Session
from machina.core.prompt import build_capability_section, build_system_prompt
from machina.core.self_query import is_self_knowledge_question
from machina.soulspec.schema import SoulSpec

QUESTIONS = (
    "Whats machina",
    "what is every feature it has",
    "what can you do",
    "list your tools and providers",
    "tell me about yourself",
    "how do you work",
    "what are your capabilities",
)
NOT_QUESTIONS = (
    "fix the feature flag",
    "implement a feature",
    "what is the feature flag",
    "what is a monad",
    "what is your code doing",
    "read README.md and summarize it",
)


def _session() -> Session:
    session = Session(id=uuid.uuid4())
    session.execution_mode = "ask"
    session.context_budget = 8000
    return session


def test_self_question_detector_matrix() -> None:
    for prompt in QUESTIONS:
        assert is_self_knowledge_question(prompt), prompt
    for prompt in NOT_QUESTIONS:
        assert not is_self_knowledge_question(prompt), prompt


def test_self_questions_route_without_tools_or_playbook() -> None:
    for prompt in QUESTIONS:
        route = route_prompt(prompt)
        assert route.self_knowledge is True, prompt
        assert route.playbook == "", prompt
        assert route.tools == (), prompt
        assert route.ambiguous is False, prompt
        assert route.needs_clarification is False, prompt
        assert route.confidence >= 0.9, prompt


def test_engineering_prompts_do_not_take_the_self_knowledge_path() -> None:
    route = route_prompt("fix the feature flag")
    assert route.self_knowledge is False
    assert route.playbook == "feature"
    assert "write_file" in route.tools


def test_self_capability_section_is_full_and_direct() -> None:
    session = _session()
    role, text = build_capability_section(
        session,
        {"harness_catalog", "harness_status", "read_file"},
        "active",
        "what is every feature it has",
    )
    assert role == "system"
    assert "Machina self-model" in text
    assert "## Identity and scope" in text
    assert "Providers:" in text
    assert "Self-knowledge answer rules" in text
    assert "Do not inspect source files" in text
    assert len(text) > 20_000


def test_normal_capability_section_stays_compact() -> None:
    session = _session()
    _role, text = build_capability_section(
        session,
        {"harness_catalog", "harness_status", "read_file"},
        "active",
        "read README.md and summarize it",
    )
    assert len(text) < 1200
    assert "Machina self-model" not in text
    assert "harness_catalog" in text
    assert "you are Machina (not OpenCode/Codex/Hermes)" in text


def test_provider_configure_request_targets_machina_not_external_harness() -> None:
    from machina.core.agent_prompts import SYSTEM_PROMPT

    session = _session()
    soul = SoulSpec(name="t", persona=SoulSpec.Persona(name="t", system_prompt=SYSTEM_PROMPT))
    prompt = build_system_prompt(
        soul,
        None,
        session,
        "add a qwen-home provider",
        [],
        None,
        "none",
        {},
        [],
        {"config_get", "config_set", "harness_catalog", "harness_status"},
    )
    assert "Own installation" in prompt
    assert "Machina config lives under ~/.machina" in prompt
    assert "not OpenCode/Codex/Hermes" in prompt
    assert "edit another harness's config only when asked" in prompt
    assert "never edit another harness's config unless asked" in prompt


def test_system_prompt_self_answer_has_no_playbook() -> None:
    soul = SoulSpec(name="t", persona=SoulSpec.Persona(name="t", system_prompt="CORE IDENTITY"))
    prompt = build_system_prompt(
        soul,
        None,
        _session(),
        "what is every feature it has",
        [],
        None,
        "skipped",
        {},
        [],
        set(),
    )
    assert "Machina self-model" in prompt
    assert "Self-knowledge answer rules" in prompt
    assert "Harness playbook" not in prompt
    assert "Do not inspect source files" in prompt
