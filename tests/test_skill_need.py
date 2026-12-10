"""Deterministic skill-need gate: rank only when the turn can use a skill."""

from __future__ import annotations

import pytest

from machina.skills.runtime import automatic_skill_context, detect_skill_need


def _forbid_ranking(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("skill registry ranking must not run for this turn")

    monkeypatch.setattr("machina.skills.workflow.plan_workflow", fail)


def test_greeting_does_not_scan_skills(monkeypatch) -> None:
    _forbid_ranking(monkeypatch)
    need = detect_skill_need("hello")
    assert need.needed is False
    assert need.reason == "conversational"


def test_plain_read_does_not_scan_skills(monkeypatch) -> None:
    _forbid_ranking(monkeypatch)
    need = detect_skill_need("Read README.md and reply with its first heading")
    assert need.needed is False
    assert need.reason == "no_domain_or_code"


def test_bare_topic_is_not_authorization(monkeypatch) -> None:
    _forbid_ranking(monkeypatch)
    need = detect_skill_need("react")
    assert need.needed is False
    assert need.reason == "no_action"


def test_bare_skill_word_does_not_scan(monkeypatch) -> None:
    _forbid_ranking(monkeypatch)
    need = detect_skill_need("skills")
    assert need.needed is False
    assert need.reason == "no_action"


def test_skill_catalog_question_does_not_rank(monkeypatch) -> None:
    _forbid_ranking(monkeypatch)
    need = detect_skill_need("what skills do you have?")
    assert need.needed is False
    assert need.reason == "skill_catalog_question"


def test_why_question_does_not_rank(monkeypatch) -> None:
    _forbid_ranking(monkeypatch)
    need = detect_skill_need("why is the API slow?")
    assert need.needed is False
    assert need.reason == "explain"


def test_domain_and_action_selects_a_skill() -> None:
    need = detect_skill_need("Build a React dashboard")
    assert need.needed is True
    assert need.reason == "domain_match"
    assert "react" in need.domains
    assert need.matches


def test_code_task_selects_a_skill() -> None:
    need = detect_skill_need("Fix the failing test in src/app.py")
    assert need.needed is True
    assert need.reason == "domain_match"
    assert "testing" in need.domains
    assert need.matches


def test_generic_code_task_does_not_route_process_skills() -> None:
    need = detect_skill_need("Fix the failing test in src/app.py")
    assert need.needed is True
    assert not (
        set(need.matches) & {"ecc-search-first", "ecc-tdd-workflow", "ecc-verification-loop"}
    )


def test_explicit_process_skill_is_kept() -> None:
    need = detect_skill_need("Use the ecc-tdd-workflow skill to fix this")
    assert need.needed is True
    assert "ecc-tdd-workflow" in need.matches


def test_explicit_skill_request_selects_a_skill() -> None:
    need = detect_skill_need("use the docs-communication skill for this")
    assert need.needed is True
    assert need.reason == "explicit_skill"
    assert "docs-communication" in need.matches


def test_research_request_selects_a_skill() -> None:
    need = detect_skill_need("Research the best approach and cite sources")
    assert need.needed is True
    assert need.reason in {"domain_match", "research_match"}
    assert need.matches


def test_web_build_routes_to_frontend_not_search() -> None:
    need = detect_skill_need("Build a website")
    assert need.needed is True
    assert "web-frontend" in need.matches
    assert "web-search" not in need.matches


def test_research_routes_away_from_web_build() -> None:
    need = detect_skill_need("Research the best React library and cite sources")
    assert need.needed is True
    assert "web-frontend" not in need.matches


def test_pointer_context_is_empty_without_a_need() -> None:
    assert (
        automatic_skill_context("Read README.md and reply with its first heading", mode="pointer")
        == ""
    )


def test_skill_list_page_ends_with_next_offset() -> None:
    from machina.tools.skills import _skill_list_impl

    first = _skill_list_impl("")
    # Paged callers read the continuation straight off the final line; the
    # read-one hint must not trail the pagination line.
    assert first.splitlines()[-1].startswith("Next offset: ")
    assert "Read one with skill_read" in first


def test_pointer_context_names_a_needed_skill() -> None:
    text = automatic_skill_context("Build a React dashboard", mode="pointer")
    assert text.startswith("\n\nSkills: ")
    assert "skill_read" in text
