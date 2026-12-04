from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

from machina.core import tool_projection, tool_views
from machina.core.assembler import get_token_count
from machina.core.models import ToolDefinition
from machina.core.reducers import terminal_noise_view
from machina.core.rsi_context import rsi_choice
from machina.core.task_run import TaskRunPolicy
from machina.core.terminal_evidence import pytest_evidence
from machina.memory.growth import GrowthStore


@pytest.mark.asyncio
async def test_completed_episodes_adapt_a_new_session_in_only_its_workspace(
    disposable_postgres, monkeypatch
):
    from machina.memory import rsi

    monkeypatch.setattr(rsi, "enabled", lambda: True)
    store = GrowthStore(disposable_postgres)
    workspaces = ("project-a", "project-b")
    for session in [uuid.uuid4() for _ in range(3)] + [uuid.uuid4() for _ in range(2)]:
        decision = await store.begin(
            "harness", session, "fix the Python tests", 8000, workspace_key=workspaces[0]
        )
        await store.complete(
            "harness",
            decision["id"],
            outcome={
                "terminal": "completed",
                "tools": [{"name": "terminal", "ok": True}],
                "iterations": 10,
                "economy": {
                    "pytest": {"pytest": "unavailable", "python -m pytest": "passed"},
                    "verified": True,
                    "computer_offered": True,
                },
            },
        )
    choice = await GrowthStore(disposable_postgres).begin(
        "harness", uuid.uuid4(), "fix the Python tests", 8000, workspace_key=workspaces[0]
    )
    assert choice["rsi"]["economy"] == {
        "pytest_form": "python -m pytest",
        "defer_computer": True,
        "loop_after": 20,
    }
    assert "Earlier runs in this workspace verified python -m pytest" in rsi.strategy_context(
        choice["rsi"]
    )
    for workspace, agent in [(workspaces[1], "harness"), (workspaces[0], "other")]:
        decision = await store.begin(
            agent, uuid.uuid4(), "fix the Python tests", 8000, workspace_key=workspace
        )
        assert decision["rsi"]["economy"] == {}


def test_terminal_evidence_contains_fixed_forms_only():
    result = "====================== 11 passed in 0.20s ======================"
    command = {"command": "python -m pytest tests/private_test.py -q"}
    assert pytest_evidence(command, result, 0) == {"form": "python -m pytest", "outcome": "passed"}
    assert pytest_evidence({**command, "workdir": "subpackage"}, result, 0) is None
    assert pytest_evidence({"command": "pytest; echo success"}, result, 0) is None
    assert pytest_evidence(command, "no tests ran", 0) is None
    assert pytest_evidence(
        {"command": "pytest"}, "Error: Command 'pytest' not found on PATH", None
    ) == {
        "form": "pytest",
        "outcome": "unavailable",
    }


def test_git_status_filter_preserves_paths_and_statuses():
    original = """On branch main
Changes to be committed:
  (use "git restore --staged <file>..." to unstage)
        new file:   staged.py

Changes not staged for commit:
  (use "git add <file>..." to update what will be committed)
  (use "git restore <file>..." to discard changes in working directory)
        modified:   modified.py

Untracked files:
  (use "git add <file>..." to include in what will be committed)
        local.py
"""
    view = terminal_noise_view(original, "git status", "12345678-1234-1234-1234-123456789012")
    assert view is not None
    assert 'use "git' not in view
    for line in original.splitlines():
        if line.strip() and not line.lstrip().startswith('(use "git '):
            assert line in view


def test_deferred_tool_remains_loadable_and_respects_allowlist():
    token = rsi_choice.set({"economy": {"defer_computer": True}})
    try:
        definitions = [
            ToolDefinition(name, "", {}) for name in ("terminal", "computer", "tool_load")
        ]
        tool_projection.reset_dynamic_tool_state()
        assert [tool.name for tool in tool_projection.active_tool_definitions(definitions)] == [
            "terminal",
            "tool_load",
        ]
        assert "computer" not in tool_projection.currently_visible_tool_names()
        tool_projection.set_dynamic_allowed_tools(["terminal", "tool_load"])
        available = {tool.name for tool in definitions}
        assert tool_projection.mark_tools_loaded(["computer"], available) == ([], ["computer"])
        tool_projection.set_dynamic_allowed_tools(None)
        assert tool_projection.mark_tools_loaded(["computer"], available) == (["computer"], [])
        assert tool_projection.active_tool_definitions(definitions) == definitions
    finally:
        tool_projection.reset_dynamic_tool_state()
        rsi_choice.reset(token)


def test_learned_envelope_only_nudges_a_stuck_turn_once():
    token = rsi_choice.set({"economy": {"loop_after": 15}})
    try:
        policy = TaskRunPolicy("fix the Python tests")
        policy.turns = 15
        assert policy.take_nudge() is None
        policy.churn = True
        assert "usual length" in policy.take_nudge()
        assert "usual length" not in (policy.take_nudge() or "")
    finally:
        rsi_choice.reset(token)


@pytest.mark.asyncio
async def test_rtk_style_filter_retains_exact_output_and_preserves_failures(monkeypatch):
    artifact = "c438fc86-fe8e-47bd-b04c-790ebe80ec6f"
    store = AsyncMock(return_value={"artifact_id": artifact})
    monkeypatch.setattr(tool_views.artifact_store, "store", store)
    monkeypatch.setattr(tool_views, "_flags", lambda: (True, True))
    original = ("." * 72 + " [ 30%]\n") * 11 + "sample warning\n792 passed in 5.10s"
    scope = {"session_id": uuid.uuid4(), "agent_id": "harness", "command": "pytest -q"}
    view, handle = await tool_views.bounded_tool_view("terminal", original, returncode=0, **scope)
    assert handle == artifact
    assert store.await_args.args[1] == original
    assert "792 passed" in view and "sample warning" in view and artifact in view
    assert get_token_count(view) < get_token_count(original)
    assert await tool_views.bounded_tool_view("terminal", original, returncode=1, **scope) == (
        original,
        None,
    )
    for unfit in (original + "\x00", original + "\nGITHUB_TOKEN=ghp_" + "a" * 36):
        store.reset_mock()
        assert await tool_views.bounded_tool_view("terminal", unfit, returncode=0, **scope) == (
            unfit,
            None,
        )
        store.assert_not_awaited()
    oversized = ("." * 72 + " [ 30%]\n") * 28 + "2016 passed in 5.10s"
    baseline, _ = await tool_views.bounded_tool_view(
        "terminal", oversized, returncode=0, **{**scope, "command": ""}
    )
    projected, _ = await tool_views.bounded_tool_view("terminal", oversized, returncode=0, **scope)
    assert baseline == projected and "[test run]" in projected
    store.return_value = None
    assert await tool_views.bounded_tool_view("terminal", original, returncode=0, **scope) == (
        original,
        None,
    )
