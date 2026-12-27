"""Deterministic auto-delegation routing over the full bundled roster.

The router is token-free and must stay explainable: every bundled specialist
has curated family/trigger metadata, every task in the matrix has one intended
owner, and generic work still falls back to a core role instead of a random
specialist.
"""

from __future__ import annotations

import pytest

from machina.core.agent_def import BUILTIN_AGENTS
from machina.core.agent_routing import AGENT_ROUTES, CORE_ROUTER_AGENTS
from machina.skills.search import project_declared_family
from machina.tools.agents import _auto_route_agent


def test_every_bundled_specialist_has_route_metadata():
    bundled = {name for name, definition in BUILTIN_AGENTS.items() if definition.source == "ecc"}
    assert len(bundled) == 71
    assert bundled <= set(AGENT_ROUTES)
    assert set(AGENT_ROUTES) <= set(BUILTIN_AGENTS)
    # Core roles may also carry trigger vocabulary; they remain the fallback.
    assert CORE_ROUTER_AGENTS <= set(BUILTIN_AGENTS)


def test_yaml_agents_can_declare_task_families(tmp_path, monkeypatch):
    from machina.core.agent_def import AgentRegistry

    monkeypatch.setenv("MACHINA_AGENTS_DIR", str(tmp_path))
    (tmp_path / "deploy-bot.yaml").write_text(
        "name: deploy-bot\n"
        "description: Deploys services\n"
        "system_prompt: Deploy carefully.\n"
        "tools: [terminal]\n"
        "task_families: [deploying]\n",
        encoding="utf-8",
    )
    definition = AgentRegistry()._file_definitions()["deploy-bot"]
    assert definition.task_families == ["deploying"]


def test_route_families_and_triggers_are_canonical():
    for name, route in AGENT_ROUTES.items():
        for family in route.families:
            assert project_declared_family(family) == family, (name, family)
        assert route.triggers, name
        for trigger in route.triggers:
            assert trigger == trigger.casefold() and trigger.strip(), (name, trigger)


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ("fix the failing auth test", "coder"),
        ("build a React dashboard", "coder"),
        ("review security of the auth flow", "security-reviewer"),
        ("audit accessibility on the checkout", "a11y-architect"),
        ("review the React dashboard", "react-reviewer"),
        ("review this Python code", "python-reviewer"),
        ("fix a React build error", "react-build-resolver"),
        ("fix a Rust borrow checker error", "rust-build-resolver"),
        ("review a Django migration", "django-reviewer"),
        ("migrate Postgres to v16", "coder"),
        ("review a RAG retrieval pipeline", "rag-pipeline-reviewer"),
        ("audit SEO meta tags", "seo-specialist"),
        ("write a changelog entry", "doc-updater"),
        ("write documentation for the CLI", "doc-updater"),
        ("write tests for the parser", "tdd-guide"),
        ("review test coverage on this PR", "pr-test-analyzer"),
        ("write a commit message", "commit-reviewer"),
        ("optimize the slow query", "performance-optimizer"),
        ("make it faster", "performance-optimizer"),
        ("remove dead code", "refactor-cleaner"),
        ("review the router config", "network-config-reviewer"),
        ("diagnose a DNS failure", "network-troubleshooter"),
        ("network connectivity is down", "network-troubleshooter"),
        ("triage my email inbox", "chief-of-staff"),
        ("sanitize the repo for public release", "opensource-sanitizer"),
        ("create a marketing campaign", "marketing-agent"),
        ("plan this change into an OpenSpec proposal", "spec-planner"),
        ("research vector databases", "researcher"),
        ("run e2e checkout tests", "e2e-runner"),
        ("evaluate this agent output", "agent-evaluator"),
        ("analyze this conversation transcript", "conversation-analyzer"),
        ("extract specs from this brownfield codebase", "spec-miner"),
        ("library docs for react", "docs-lookup"),
        ("hi there", "harness"),
    ],
)
def test_auto_route_picks_the_intended_owner(task, expected):
    assert _auto_route_agent(task) == expected


def test_generic_build_and_deploy_stay_with_core_roles():
    assert _auto_route_agent("build a settings page") == "coder"
    assert _auto_route_agent("deploy the service") in {"harness", "coder"}
    assert _auto_route_agent("") == "harness"


def test_routing_is_deterministic():
    task = "review security of the auth flow"
    assert _auto_route_agent(task) == "security-reviewer"
    assert _auto_route_agent(task) != _auto_route_agent("build a settings page")


def test_bundled_adaptation_header_is_compact_and_keeps_the_tool_map():
    from machina.core.assembler import get_token_count

    for name, definition in BUILTIN_AGENTS.items():
        if definition.source != "ecc":
            continue
        prompt = definition.system_prompt
        assert prompt.startswith("Machina tool map:"), name
        assert "Read=read_file" in prompt and "Bash=terminal" in prompt, name
        assert "Available:" in prompt, name
        assert get_token_count(prompt) < 5200, name
