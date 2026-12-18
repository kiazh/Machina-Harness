"""Plan RPC registration, local-only guard, and broker mapping."""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from machina.gateway import features
from machina.gateway.errors import RpcError
from machina.gateway.features import plan as feature
from machina.permissions.tools import action_for_tool


class _Gateway:
    _local_only = True

    def require_db(self) -> None:
        pass


@pytest.mark.asyncio
async def test_plan_methods_are_registered_and_return_shapes(monkeypatch):
    for name in (
        "plan.list",
        "plan.detail",
        "plan.sync",
        "plan.approve",
        "plan.clear",
        "plan.publish",
        "plan.task.start",
        "plan.task.done",
        "plan.archive",
    ):
        assert name in features.METHODS

    monkeypatch.setattr(
        feature.service,
        "list_changes",
        AsyncMock(return_value=[{"change_id": "demo"}]),
    )
    assert await feature.plan_list(_Gateway(), {}) == {"changes": [{"change_id": "demo"}]}

    monkeypatch.setattr(
        feature.service,
        "detail",
        AsyncMock(return_value={"change_id": "demo", "tasks": []}),
    )
    assert await feature.plan_detail(_Gateway(), {"changeId": "demo"}) == {
        "change": {"change_id": "demo", "tasks": []}
    }

    monkeypatch.setattr(
        feature.service,
        "clear_changes",
        AsyncMock(return_value=3),
    )
    assert await feature.plan_clear(_Gateway(), {"confirm": True, "scope": "all"}) == {"cleared": 3}

    monkeypatch.setattr(
        feature.service,
        "archive",
        AsyncMock(return_value={"archived": True, "change_id": "demo", "applied": []}),
    )
    assert await feature.plan_archive(_Gateway(), {"changeId": "demo", "confirm": True}) == {
        "archived": True,
        "change_id": "demo",
        "applied": [],
    }


@pytest.mark.asyncio
async def test_plan_list_passes_the_chat_scope(monkeypatch):
    session_id = uuid4()
    list_changes = AsyncMock(return_value=[])
    monkeypatch.setattr(feature.service, "list_changes", list_changes)
    assert await feature.plan_list(_Gateway(), {"sessionId": str(session_id)}) == {"changes": []}
    assert list_changes.await_args.kwargs["session_id"] == session_id

    with pytest.raises(RpcError, match="sessionId must be a UUID"):
        await feature.plan_list(_Gateway(), {"sessionId": "not-a-uuid"})


@pytest.mark.asyncio
async def test_plan_writes_are_local_only(monkeypatch):
    monkeypatch.setattr(feature, "_require_local_transport", feature._require_local_transport)
    monkeypatch.setattr(
        "machina.gateway.features._common.notch_local",
        lambda: False,
    )

    class Remote(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.plan_approve(Remote(), {"changeId": "demo"})
    with pytest.raises(RpcError):
        await feature.plan_task_start(Remote(), {"taskId": "00000000-0000-0000-0000-000000000000"})


def test_plan_write_binds_the_change_target_and_payload():
    request = action_for_tool(
        "plan_write",
        {
            "change_id": "plan-work-graph",
            "title": "Plan work graph",
            "proposal": "## Why\nWork.",
        },
    )
    assert request["operation"] == "file.write"
    assert request["targets"] == ["openspec/changes/plan-work-graph"]
    assert "Plan work graph" in request["content"]


def test_spec_planner_can_load_its_planning_tools():
    from machina.core.agent_def import BUILTIN_AGENTS

    tools = set(BUILTIN_AGENTS["spec-planner"].tools)
    assert {"plan_write", "openspec_inspect", "tool_load"} <= tools
    assert "write_file" not in tools
