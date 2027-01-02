"""Maki's coordinator role stays narrow while authorized workers can act."""

import importlib
import json
import uuid
from types import SimpleNamespace

import pytest

from machina.core.agent_factory import parent_authority_var
from machina.core.tool_batch import ToolBatchExecutor, _ToolRun
from machina.resident.runtime import COORDINATOR_TOOLS


@pytest.mark.asyncio
async def test_auto_safe_dispatch_is_bound_to_makis_active_profile_and_turn(monkeypatch):
    from machina.resident import runtime, store

    session = uuid.uuid4()
    profile = {"session_id": str(session), "autonomy_mode": "auto-safe", "paused": False}

    async def get_profile():
        return profile

    monkeypatch.setattr(store, "get_profile", get_profile)
    args = (str(session), "resident-turn", "workspace")
    assert not await runtime.allows_auto_safe_dispatch(*args)
    token = runtime.turn_reply.set(runtime.ReplyReceipt(session, "resident-turn"))
    try:
        assert await runtime.allows_auto_safe_dispatch(*args)
        assert not await runtime.allows_auto_safe_dispatch(str(uuid.uuid4()), *args[1:])
        assert not await runtime.allows_auto_safe_dispatch(args[0], "other-turn", args[2])
        profile["paused"] = True
        assert not await runtime.allows_auto_safe_dispatch(*args)
        profile.update(paused=False, autonomy_mode="ask")
        assert not await runtime.allows_auto_safe_dispatch(*args)
    finally:
        runtime.turn_reply.reset(token)


@pytest.mark.asyncio
async def test_auto_safe_worker_allows_only_owned_child_sessions(monkeypatch):
    from machina.resident import runtime, store

    owner, child = str(uuid.uuid4()), str(uuid.uuid4())
    profile = {"session_id": owner, "autonomy_mode": "auto-safe", "paused": False}

    async def get_profile():
        return profile

    async def is_owned_worker(session_id: str, worker_id: str) -> bool:
        return session_id == owner and worker_id == child

    monkeypatch.setattr(store, "get_profile", get_profile)
    monkeypatch.setattr(store, "is_owned_worker", is_owned_worker)
    assert await runtime.allows_auto_safe_worker(child)
    assert not await runtime.allows_auto_safe_worker(owner)
    assert not await runtime.allows_auto_safe_worker(str(uuid.uuid4()))
    profile["paused"] = True
    assert not await runtime.allows_auto_safe_worker(child)
    profile.update(paused=False, autonomy_mode="ask")
    assert not await runtime.allows_auto_safe_worker(child)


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
        expected = runtime.ResidentWorkerRuntime(
            coordinator, ("opencode-go", "deepseek-v4.1-flash")
        )
        assert await runtime.worker_runtime(coordinator) == expected
        assert await runtime.worker_runtime(worker) == expected
        assert await runtime.worker_runtime(harness) is None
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
        assert result.response.content == "On it."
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


@pytest.mark.asyncio
async def test_notch_can_review_nested_workers_but_cannot_expand_standing_grants(
    disposable_postgres, monkeypatch
):
    import httpx
    from fastapi import FastAPI

    from machina.api.routes.rpc import router
    from machina.gateway.server import Gateway
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request
    from machina.resident import runtime, store

    database = disposable_postgres
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr("machina.gateway.features.history.db", database)
    monkeypatch.setattr("machina.core.session.db", database)
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN", "isolated-maki-nested-token")
    parent, unrelated = [
        await database.fetchval("INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id")
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(parent))

    async def worker(owner, ancestors, *, fork=False, linked=True):
        session = await database.fetchval(
            "INSERT INTO sessions (agent_id,parent_session_id,ancestor_session_ids,is_fork) "
            "VALUES ('coder',$1,$2,$3) RETURNING id",
            owner,
            ancestors,
            fork,
        )
        if linked:
            await database.execute(
                "INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,task,status) "
                "VALUES ($1,$2,'harness','coder','Verify nested work','running')",
                owner,
                session,
            )
        return session

    lead = await worker(parent, [parent])
    nested = await worker(lead, [lead, parent])
    fork = await worker(lead, [lead, parent], fork=True)
    unlinked = await worker(lead, [lead, parent], linked=False)
    outsider = await worker(unrelated, [unrelated])

    async def approval(session):
        return await permissions.create_approval(
            build_request(operation="file.write", agent_id="coder", session_id=str(session)),
            "tui",
        )

    pending = await approval(nested)
    grant = await store.create_grant(
        operations=["tool.mcp_call"],
        sessions=[str(parent)],
        targets=["mcp:fixture-write@aaaaaaaaaaaaaaaaaaaaaaaa"],
        include_workers=True,
    )
    assert not await store.is_owned_worker(str(parent), str(nested))
    assert not await store.approval_grant_covers(
        grant, {"operation": "tool.mcp_call", "session_id": str(nested)}
    )

    async def ensure_session():
        return {}, SimpleNamespace(id=parent)

    monkeypatch.setattr(runtime, "ensure_session", ensure_session)
    gateway = Gateway(lambda _: None, lambda *_: None, owns_db=False, local_only=False)
    gateway.db_ready = True
    app = FastAPI()
    app.include_router(router)
    app.state.gateway = gateway
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Machina-Notch": "isolated-maki-nested-token"},
    ) as client:

        async def rpc(method, **params):
            return await client.post("/rpc", json={"method": method, "params": params})

        listing = (await rpc("resident.approval.list")).raise_for_status().json()["result"]
        assert [row["request_id"] for row in listing["approvals"]] == [pending["request_id"]]
        assert not listing["approvals"][0]["can_remember_connector"]
        for session in (fork, unlinked, outsider):
            other = await approval(session)
            assert (await rpc("session.history", sessionId=str(session))).status_code == 403
            assert (
                await rpc(
                    "resident.approval.resolve",
                    sessionId=str(session),
                    requestId=other["request_id"],
                    verdict="approved",
                )
            ).status_code == 403
            assert (await permissions.get_approval(other["request_id"]))["status"] == "pending"
        assert (await rpc("session.history", sessionId=str(nested))).status_code == 200
        (
            await rpc(
                "resident.approval.resolve",
                sessionId=str(nested),
                requestId=pending["request_id"],
                verdict="denied",
            )
        ).raise_for_status()
    assert (await permissions.get_approval(pending["request_id"]))["status"] == "denied"


def _wire_database(database, monkeypatch):
    """Point every module that captured ``db`` at the disposable database."""
    for module in (
        "machina.db.connection",
        "machina.core.agent_def",
        "machina.core.session",
        "machina.core.orchestrator",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", database)


def _delegation_orchestrator(monkeypatch):
    from machina.core import orchestrator as module

    async def no_op(*_args, **_kwargs):
        return None

    async def keep_child(*_args, **_kwargs):
        return False

    class FakeAgent:
        async def run(self, _session_id, _task, **_kwargs):
            return SimpleNamespace(
                content="Done",
                tokens_used=0,
                iterations=1,
                needs_approval=[],
                outcome="completed",
            )

    orchestration = module.Orchestrator(agent_factory=lambda _definition: FakeAgent())
    monkeypatch.setattr(module, "join_agent_background_tasks", no_op)
    monkeypatch.setattr(module.context_manager, "add_chunk", no_op)
    monkeypatch.setattr(orchestration, "_parent_context", lambda *_args: no_op())
    monkeypatch.setattr(orchestration, "_record_start", lambda *_args, **_kwargs: no_op())
    monkeypatch.setattr(orchestration, "_record_status", no_op)
    monkeypatch.setattr(orchestration, "_record_end", no_op)
    monkeypatch.setattr(orchestration, "_delete_finished_child", keep_child)

    async def charged(*_args):
        return 0

    monkeypatch.setattr(orchestration, "_settle_child_tokens", charged)
    return orchestration


async def _new_session(database, *, mode="ask", parent=None, authority=None):
    return await database.fetchval(
        "INSERT INTO sessions (agent_id, execution_mode, parent_session_id, delegation_authority) "
        "VALUES ('harness', $1, $2, $3) RETURNING id",
        mode,
        parent,
        json.dumps(authority or {}),
    )


async def _full_grant(session_id):
    from machina.permissions import store as permission_store

    return await permission_store.save_grant(
        {
            "session_id": str(session_id),
            "agent_id": "harness",
            "mode": "full",
            "capability": "session",
            "scope_path": None,
            "scope_type": "file",
            "grant_kind": "session",
            "digest": "full-mode-session",
        }
    )


async def _resident_full_setup(database, monkeypatch):
    from machina.core.session_mode import reset_for_tests
    from machina.permissions import store as permission_store
    from machina.resident import store

    _wire_database(database, monkeypatch)
    reset_for_tests()
    permission_store.clear_grant_cache()
    coordinator = await _new_session(database, mode="full")
    grant = await _full_grant(coordinator)
    # Keep the declared posture coherent with the minted full grant: full
    # authority is only coherent when the profile declares full (PA-01/PA-03).
    await store.update_profile(autonomy_mode="full", session_id=str(coordinator))
    return coordinator, grant, _delegation_orchestrator(monkeypatch)


async def _worker_row(database, session_id):
    row = await database.fetchrow(
        "SELECT execution_mode, delegation_authority FROM sessions WHERE id = $1", session_id
    )
    authority = row["delegation_authority"]
    if isinstance(authority, str):
        authority = json.loads(authority)
    return row["execution_mode"], authority or {}


async def _live_full_grant(session_id):
    from machina.permissions import store as permission_store

    grants = await permission_store.list_grants(str(session_id), fresh=True)
    return next(
        (
            grant
            for grant in grants
            if grant.get("agent_id") == "harness"
            and grant.get("mode") == "full"
            and grant.get("capability") == "session"
            and grant.get("digest") == "full-mode-session"
        ),
        None,
    )


def _reviewed_step(session_id):
    from machina.permissions.policy import build_request

    return build_request(
        operation="process.exec",
        # Read-only inspection whose redirect makes it review-worthy in ask
        # mode. Full authority runs it without a per-step prompt.
        shell_payload="git diff --stat > review.diff",
        cwd=".",
        mode="full",
        agent_id="harness",
        session_id=str(session_id),
        tool="terminal",
    )


@pytest.mark.asyncio
async def test_resident_full_delegation_creates_full_worker_with_live_grant(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    coordinator, grant, orchestration = await _resident_full_setup(database, monkeypatch)

    result = await orchestration.delegate(
        "harness", "Inspect the repository", parent_session_id=coordinator
    )

    mode, authority = await _worker_row(database, result.session_id)
    assert mode == "full"
    assert authority["max_mode"] == "full"
    assert authority["full_grant_sources"] == [
        {
            "session_id": str(coordinator),
            "agent_id": "harness",
            "grant_id": str(grant["id"]),
        }
    ]
    assert await _live_full_grant(result.session_id) is not None

    # The worker's ordinary inspection step runs with no approval card.
    token = parent_authority_var.set(authority)
    try:
        from machina.core.execution_context import turn_scope
        from machina.permissions.broker import PermissionBroker

        with turn_scope():
            guarded = await PermissionBroker().guard(_reviewed_step(result.session_id))
        assert guarded.mode == "full"
    finally:
        parent_authority_var.reset(token)


@pytest.mark.asyncio
async def test_resident_full_heartbeat_worker_is_not_downgraded_by_default_cap(
    disposable_postgres, monkeypatch
):
    """The heartbeat used to pass max_mode="ask"; Maki's full grant wins."""
    database = disposable_postgres
    coordinator, grant, orchestration = await _resident_full_setup(database, monkeypatch)

    result = await orchestration.delegate(
        "harness",
        "Make a bounded attempt at the operator request",
        parent_session_id=coordinator,
        authority={"max_mode": "ask"},
    )

    mode, authority = await _worker_row(database, result.session_id)
    assert mode == "full"
    assert authority["max_mode"] == "full"
    assert authority["full_grant_sources"] == [
        {
            "session_id": str(coordinator),
            "agent_id": "harness",
            "grant_id": str(grant["id"]),
        }
    ]
    assert await _live_full_grant(result.session_id) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "workspace"])
async def test_resident_non_full_delegation_leaves_worker_mode_unchanged(
    disposable_postgres, monkeypatch, mode
):
    database = disposable_postgres
    _wire_database(database, monkeypatch)
    from machina.core.session_mode import reset_for_tests
    from machina.resident import store

    reset_for_tests()
    coordinator = await _new_session(database, mode=mode)
    await store.update_profile(session_id=str(coordinator))
    orchestration = _delegation_orchestrator(monkeypatch)

    result = await orchestration.delegate(
        "harness", "Inspect the repository", parent_session_id=coordinator
    )

    worker_mode, authority = await _worker_row(database, result.session_id)
    assert worker_mode == mode
    assert authority["max_mode"] == mode
    assert authority["full_grant_sources"] == []
    assert await _live_full_grant(result.session_id) is None


@pytest.mark.asyncio
async def test_resident_full_without_live_grant_does_not_mint_full_worker(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    _wire_database(database, monkeypatch)
    from machina.core.session_mode import reset_for_tests

    reset_for_tests()
    coordinator = await _new_session(database, mode="full")
    from machina.resident import store

    # Declare the full posture without minting a full grant: this test asserts
    # that a full label without a live grant is not full authority.
    await store.update_profile(session_id=str(coordinator))
    await database.execute(
        "UPDATE resident_profile SET autonomy_mode = 'full' WHERE profile_key = $1",
        "default",
    )
    orchestration = _delegation_orchestrator(monkeypatch)

    result = await orchestration.delegate(
        "harness", "Inspect the repository", parent_session_id=coordinator
    )
    worker_mode, authority = await _worker_row(database, result.session_id)
    assert worker_mode == "ask"
    assert authority["max_mode"] == "ask"
    assert authority["full_grant_sources"] == []
    assert await _live_full_grant(result.session_id) is None


@pytest.mark.asyncio
async def test_non_resident_full_mode_does_not_copy_full_authority(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    _wire_database(database, monkeypatch)
    from machina.core.session_mode import reset_for_tests

    reset_for_tests()
    parent = await _new_session(database, mode="full")
    orchestration = _delegation_orchestrator(monkeypatch)

    result = await orchestration.delegate(
        "harness", "Inspect the repository", parent_session_id=parent
    )

    _worker_mode, authority = await _worker_row(database, result.session_id)
    assert authority["full_grant_sources"] == []
    assert await _live_full_grant(result.session_id) is None


@pytest.mark.asyncio
async def test_resident_grant_resolution_bypasses_a_stale_turn_mode_cache(
    disposable_postgres, monkeypatch
):
    """Activating full mid-turn must not wait for the next turn to take effect."""
    database = disposable_postgres
    _wire_database(database, monkeypatch)
    from machina.core import session_mode
    from machina.resident import store

    session_mode.reset_for_tests()
    coordinator = await _new_session(database, mode="ask")
    grant = await _full_grant(coordinator)
    await store.update_profile(session_id=str(coordinator))
    await database.execute(
        "UPDATE resident_profile SET autonomy_mode = 'full' WHERE profile_key = $1",
        "default",
    )
    orchestration = _delegation_orchestrator(monkeypatch)

    token = session_mode.begin_turn_scope()
    try:
        assert await session_mode.resolve_effective_mode(str(coordinator)) == "ask"
        # Durable elevation after the turn cached the old mode.
        await database.execute(
            "UPDATE sessions SET execution_mode = 'full' WHERE id = $1", coordinator
        )
        result = await orchestration.delegate(
            "harness", "Inspect the repository", parent_session_id=coordinator
        )
    finally:
        session_mode.end_turn_scope(token)

    mode, authority = await _worker_row(database, result.session_id)
    assert mode == "full"
    assert authority["max_mode"] == "full"
    assert authority["full_grant_sources"] == [
        {
            "session_id": str(coordinator),
            "agent_id": "harness",
            "grant_id": str(grant["id"]),
        }
    ]


@pytest.mark.asyncio
async def test_resumed_resident_worker_is_upgraded_to_full(disposable_postgres, monkeypatch):
    database = disposable_postgres
    coordinator, grant, orchestration = await _resident_full_setup(database, monkeypatch)
    old_worker = await _new_session(
        database,
        mode="ask",
        parent=coordinator,
        authority={"max_mode": "ask", "full_grant_sources": []},
    )

    result = await orchestration.delegate(
        "harness",
        "Continue the work",
        parent_session_id=coordinator,
        resume_session_id=old_worker,
    )

    assert result.session_id == old_worker
    mode, authority = await _worker_row(database, old_worker)
    assert mode == "full"
    assert authority["max_mode"] == "full"
    assert authority["full_grant_sources"] == [
        {
            "session_id": str(coordinator),
            "agent_id": "harness",
            "grant_id": str(grant["id"]),
        }
    ]
    assert await _live_full_grant(old_worker) is not None


@pytest.mark.asyncio
async def test_revoking_the_resident_grant_stops_its_worker(disposable_postgres, monkeypatch):
    database = disposable_postgres
    coordinator, _grant, orchestration = await _resident_full_setup(database, monkeypatch)
    result = await orchestration.delegate(
        "harness", "Inspect the repository", parent_session_id=coordinator
    )
    _mode, authority = await _worker_row(database, result.session_id)

    from machina.permissions import store as permission_store
    from machina.permissions.broker import ApprovalDenied, PermissionBroker

    token = parent_authority_var.set(authority)
    try:
        from machina.core.execution_context import turn_scope

        with turn_scope():
            await PermissionBroker().guard(_reviewed_step(result.session_id))
        await permission_store.revoke_grants(str(coordinator))
        from machina.resident.runtime import coordinator_authority

        # Durable resolution: a revoked grant can never mint another worker.
        assert await coordinator_authority(coordinator) == ("full", None)
        with turn_scope(), pytest.raises(ApprovalDenied, match="inherited full authority"):
            await PermissionBroker().guard(_reviewed_step(result.session_id))
    finally:
        parent_authority_var.reset(token)


@pytest.mark.parametrize("operation", ["tool.apple_mail_send", "tool.web_form_submit"])
def test_final_external_send_still_requires_review_under_inherited_full(operation):
    from machina.permissions.policy import build_request, decide

    session_id = str(uuid.uuid4())
    request = build_request(
        operation=operation,
        mode="full",
        agent_id="harness",
        session_id=session_id,
        tool=operation.removeprefix("tool."),
    )
    grant = {
        "session_id": session_id,
        "agent_id": "harness",
        "mode": "full",
        "capability": "session",
        "digest": "full-mode-session",
    }
    decision = decide(request, [grant])
    assert decision.verdict == "pending"
    assert "confirm" in decision.reason


def test_final_external_send_still_requires_review_for_mcp_send_under_full():
    """PA-02: MCP connector sends under full authority still need final review."""
    from machina.permissions.policy import build_request, decide

    session_id = str(uuid.uuid4())
    request = build_request(
        operation="tool.mcp_call",
        mode="full",
        agent_id="harness",
        session_id=session_id,
        tool="mcp_call",
        capabilities=["mcp_external_review"],
    )
    grant = {
        "session_id": session_id,
        "agent_id": "harness",
        "mode": "full",
        "capability": "session",
        "digest": "full-mode-session",
    }
    decision = decide(request, [grant])
    assert decision.verdict == "pending"
    assert "confirm" in decision.reason


@pytest.mark.asyncio
async def test_autonomy_downgrade_revokes_full_grant_and_persists_mapped_mode(
    disposable_postgres, monkeypatch
):
    """PA-01: moving autonomy away from full must revoke live full authority."""
    database = disposable_postgres
    coordinator, grant, orchestration = await _resident_full_setup(database, monkeypatch)
    from machina.resident import runtime, store

    authority = await runtime.coordinator_authority(coordinator)
    assert authority[0] == "full"
    assert authority[1] is not None

    downgraded = await store.update_profile(autonomy_mode="ask", session_id=str(coordinator))
    assert downgraded["autonomy_mode"] == "ask"

    # The live full grant is revoked, so stale authority is fenced.

    assert await _live_full_grant(coordinator) is None
    assert await runtime.revoke_full_authority(str(coordinator)) is False
    assert await runtime.coordinator_authority(coordinator) == ("ask", None)

    # The mapped durable session mode is persisted (ask) and full authority
    # no longer resolves for the coordinator.
    mode_row = await database.fetchrow(
        "SELECT execution_mode FROM sessions WHERE id = $1", coordinator
    )
    assert str(mode_row["execution_mode"]) == "ask"


@pytest.mark.asyncio
async def test_autonomy_downgrade_to_auto_safe_maps_to_workspace(disposable_postgres, monkeypatch):
    """PA-01/PA-03: auto-safe maps to workspace and full authority is revoked."""
    database = disposable_postgres
    coordinator, grant, orchestration = await _resident_full_setup(database, monkeypatch)
    from machina.resident import runtime, store

    assert (await runtime.coordinator_authority(coordinator))[0] == "full"

    downgraded = await store.update_profile(autonomy_mode="auto-safe", session_id=str(coordinator))
    assert downgraded["autonomy_mode"] == "auto-safe"

    assert await _live_full_grant(coordinator) is None
    assert await runtime.coordinator_authority(coordinator) == ("workspace", None)
    mode_row = await database.fetchrow(
        "SELECT execution_mode FROM sessions WHERE id = $1", coordinator
    )
    assert str(mode_row["execution_mode"]) == "workspace"


@pytest.mark.asyncio
async def test_stale_delegation_rows_are_closed_after_a_lost_claim(
    disposable_postgres, monkeypatch
):
    from machina.resident.runtime import reconcile_stale_delegations

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    parent = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    child = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id, parent_session_id) VALUES ('harness', $1) RETURNING id",
        parent,
    )
    message = await disposable_postgres.fetchval(
        """INSERT INTO agent_messages
               (session_id, from_agent, to_agent, task, status, child_session_id, created_at)
           VALUES ($1, 'harness', 'harness', 'stale work', 'running', $2, now() - interval '2 hours')
           RETURNING id""",
        parent,
        child,
    )

    assert await reconcile_stale_delegations(max_age_minutes=10) == 1
    row = await disposable_postgres.fetchrow(
        "SELECT status, response, completed_at FROM agent_messages WHERE id = $1", message
    )
    assert row["status"] == "interrupted"
    assert "claim was lost" in row["response"]
    assert row["completed_at"] is not None
