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


@pytest.mark.asyncio
@pytest.mark.parametrize("coordinator", [True, False])
async def test_queued_worker_leaves_a_single_acknowledgement_step(coordinator):
    from machina.core.models import LLMResponse
    from machina.core.react_phases import ModelPlan, ModelResult, prepare_model_step, run_model_step
    from machina.core.request_gate import RequestGate
    from machina.core.task_run import TaskRunPolicy
    from machina.core.tool_results import ToolResultRecorder
    from machina.core.turn_state import TurnBudget, TurnState

    prompt = "Please queue this task."
    delegate_status = SimpleNamespace(name="delegate_status")

    async def call_provider(*, tools, **_kwargs):
        assert tools == ([] if coordinator else [delegate_status])
        return LLMResponse(content="", model="test", tool_calls=[{"id": "poll"}])

    agent = SimpleNamespace(
        agent_id="harness",
        resident_coordinator=coordinator,
        provider=object(),
        _tool_defs=lambda: [delegate_status],
        _condense_history=lambda *_, **__: None,
        _call_llm_with_retry=call_provider,
    )
    state = TurnState(
        session_id=uuid.uuid4(),
        messages=[{"role": "user", "content": prompt}],
        pending_chunks=[],
        task_run=TaskRunPolicy(prompt),
        budget=TurnBudget.for_turn(prompt),
    )
    recorder = ToolResultRecorder(agent)
    state.tool_calls_made.append(
        recorder.tool_entry(
            {
                "name": "delegate",
                "args": {},
                "result": "Worker queued",
                "_delegation_status": "queued",
            }
        )
    )
    state.tool_calls_made.append(
        recorder.tool_entry(
            {
                "name": "delegate",
                "args": {},
                "result": "Worker completed",
                "_delegation_status": "complete",
            }
        )
    )

    async def gate(messages, **_kwargs):
        return RequestGate(messages=messages, effective_budget=10000, request_tokens=50)

    plan = ModelPlan()
    async for _ in prepare_model_step(
        agent,
        state,
        None,
        user_message=prompt,
        verbose=False,
        gate_fn=gate,
        audit=lambda *_, **__: None,
        result=plan,
    ):
        pass
    assert plan.queued_workers == (1 if coordinator else 0)
    result = ModelResult()
    async for _ in run_model_step(
        agent,
        state,
        plan,
        stream=False,
        metrics=SimpleNamespace(record_tokens=lambda *_: None),
        audit=lambda *_, **__: None,
        result=result,
    ):
        pass
    if coordinator:
        assert not result.response.tool_calls
        assert "handed that to a worker" in result.response.content
    else:
        assert result.response.tool_calls == [{"id": "poll"}]


@pytest.mark.asyncio
async def test_worker_archive_requires_the_current_turn_owner(disposable_postgres, monkeypatch):
    from machina.core.session import session_manager

    monkeypatch.setattr("machina.core.session.db", disposable_postgres)
    worker = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,claim_owner,claim_kind,claim_expires_at) "
        "VALUES ('coder','owner','turn',now()+interval '1 minute') RETURNING id"
    )
    await session_manager.archive(worker, claim_token="another-owner")
    assert (await session_manager.get_fresh(worker)).status == "active"
    await session_manager.archive(worker, claim_token="owner")
    assert (await session_manager.get_fresh(worker)).status == "archived"


@pytest.mark.asyncio
async def test_notch_worker_history_scope_includes_only_its_own_archived_worker(
    disposable_postgres, monkeypatch
):
    from fastapi import HTTPException

    from machina.api.routes.models import RpcRequest
    from machina.api.routes.rpc import _authorize_notch_session_read
    from machina.resident import store

    monkeypatch.setattr(store, "db", disposable_postgres)
    parent, unrelated = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(parent))
    worker = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,parent_session_id,status) VALUES ('coder',$1,'archived') RETURNING id",
        parent,
    )
    await disposable_postgres.execute(
        "INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,task,status) "
        "VALUES ($1,$2,'harness','coder','Check work','complete')",
        parent,
        worker,
    )
    request = SimpleNamespace(headers={})
    grantee = RpcRequest(method="session.history", params={"sessionId": str(worker)})
    await _authorize_notch_session_read(grantee, request)
    other_session = RpcRequest(method="session.history", params={"sessionId": str(unrelated)})
    with pytest.raises(HTTPException) as denied:
        await _authorize_notch_session_read(other_session, request)
    assert denied.value.status_code == 403
