"""delegate(agent='auto', ...) must route deterministically and token-free.

This is the dispatch half of task-based delegation: list_agents makes
discovery task-aware, and delegate now auto-picks the specialist from the task
text when no explicit target is given. Because every subagent runs the same
ReActAgent with the same delegate tool, this resolver applies to recursive
subagent -> subagent delegation unchanged.
"""

import pytest

from machina.tools.agents import _auto_route_agent, _auto_route_agent_async


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        ("find the bug in the parser and fix it", "coder"),
        ("build the login page like this mockup", "coder"),
        ("implement and port the model into the project", "coder"),
        ("build a React dashboard", "coder"),
        ("research and compare the available libraries", "researcher"),
        ("plan this change into an openspec proposal with tasks", "spec-planner"),
    ],
)
def test_auto_route_picks_the_right_specialist(task, expected):
    assert _auto_route_agent(task) == expected


def test_family_inference_keeps_the_action_verb():
    # Search drops "build"/"review" as noise; routing must not, or a terse
    # build request falls through to the general harness.
    from machina.skills.search import infer_task_families

    assert "implementing" in infer_task_families("build a React dashboard")
    assert "reviewing" in infer_task_families("review the deployment config")


@pytest.mark.asyncio
async def test_async_auto_route_scores_registered_custom_agents(monkeypatch):
    from types import SimpleNamespace

    from machina.core.agent_def import agent_registry

    async def agents():
        return [
            SimpleNamespace(name="deploy-bot", description="", task_families=["deploying"]),
            SimpleNamespace(name="coder", description="", task_families=["implementing"]),
        ]

    monkeypatch.setattr(agent_registry, "list", agents)
    assert await _auto_route_agent_async("deploy the service") == "deploy-bot"


@pytest.mark.asyncio
async def test_async_auto_route_falls_back_when_registry_fails(monkeypatch):
    from machina.core.agent_def import agent_registry

    async def broken():
        raise RuntimeError("db unavailable")

    monkeypatch.setattr(agent_registry, "list", broken)
    assert await _auto_route_agent_async("build a React dashboard") == "coder"


def test_auto_route_falls_back_to_harness_when_no_family():
    # A greeting implies no task family; routing must never fail a delegation.
    assert _auto_route_agent("hi there") == "harness"


def test_auto_route_is_deterministic():
    task = "debug the failing integration test"
    assert _auto_route_agent(task) == _auto_route_agent(task)


@pytest.mark.parametrize("bad", ["", "   ", None, "auto", "ANY", "best"])
def test_auto_route_handles_edge_inputs_without_crashing(bad):
    # Empty / None / sentinel targets must degrade to a valid agent, never raise.
    result = _auto_route_agent(bad if bad not in {"auto", "any", "best"} else "")
    assert isinstance(result, str) and result


def test_infer_families_tolerates_none_and_non_string_recent():
    from machina.skills.search import infer_task_families

    assert infer_task_families(None) == frozenset()
    assert infer_task_families("") == frozenset()
    # Non-string recent entries (ints, None) must not crash the detector.
    fams = infer_task_families("make it faster", [123, None, "profile the hot path"])
    assert "optimizing" in fams
