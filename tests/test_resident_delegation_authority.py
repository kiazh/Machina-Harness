"""Maki's coordinator role stays narrow while authorized workers can act."""

import uuid
from types import SimpleNamespace

import pytest

from machina.core.agent_factory import parent_authority_var
from machina.core.tool_batch import ToolBatchExecutor, _ToolRun
from machina.resident.runtime import COORDINATOR_TOOLS


@pytest.mark.parametrize(
    ("coordinator", "tool", "ambient", "expected"),
    [
        (True, "delegate", {}, None),
        (True, "delegate", {"tools": ["delegate", "write_file"]}, ["delegate", "write_file"]),
        (True, "resident_project_inspect", {}, list(COORDINATOR_TOOLS)),
        (False, "delegate", {}, list(COORDINATOR_TOOLS)),
    ],
)
def test_maki_worker_inherits_actual_authority(coordinator, tool, ambient, expected):
    host = SimpleNamespace(
        resident_coordinator=coordinator,
        resident_worker_tools=None,
        allowed_tools=list(COORDINATOR_TOOLS),
        _authority={"max_mode": "workspace"},
    )
    executor = ToolBatchExecutor(host)
    run = _ToolRun({}, uuid.uuid4(), tool, {}, 0, 60)
    token = parent_authority_var.set(ambient)
    try:
        executor._publish_authority(run)
        assert parent_authority_var.get()["tools"] == expected
        assert parent_authority_var.get()["max_mode"] == "workspace"
        assert host.allowed_tools == list(COORDINATOR_TOOLS)
    finally:
        if run.authority_token is not None:
            parent_authority_var.reset(run.authority_token)
        parent_authority_var.reset(token)


@pytest.mark.asyncio
async def test_worker_family_uses_the_live_harness_route(disposable_postgres, monkeypatch):
    from machina.resident import runtime, store

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(store, "db", disposable_postgres)
    coordinator, harness = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(coordinator))
    worker = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id, parent_session_id, ancestor_session_ids) "
        "VALUES ('coder',$1,ARRAY[$1::uuid]) RETURNING id",
        coordinator,
    )
    gateway = runtime.turn_gateway.set(
        SimpleNamespace(provider="opencode-go", model="deepseek-v4.1-flash")
    )
    try:
        expected = ("opencode-go", "deepseek-v4.1-flash")
        assert await runtime.worker_model_route(coordinator) == expected
        assert await runtime.worker_model_route(worker) == expected
        assert await runtime.worker_model_route(harness) is None
    finally:
        runtime.turn_gateway.reset(gateway)
