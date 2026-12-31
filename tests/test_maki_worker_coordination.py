"""Resident work receipts should release the companion while workers run."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from types import SimpleNamespace

import pytest

from machina.resident import store


@pytest.mark.asyncio
async def test_detached_worker_keeps_its_approval_after_maki_answers(
    disposable_postgres, monkeypatch
):
    from machina.core.models import AgentResponse, StreamEvent
    from machina.core.turn_lifecycle import TurnLifecycle
    from machina.gateway.errors import RpcError
    from machina.gateway.server import Gateway
    from machina.permissions import store as permissions
    from machina.permissions.broker import PermissionBroker
    from machina.permissions.policy import build_request
    from machina.resident.runtime import prompt_receipt, turn_images

    database = disposable_postgres
    monkeypatch.setattr(TurnLifecycle, "schedule_auto_compact", lambda *_args: None)
    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.session",
        "machina.gateway.server",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    await database.execute(
        """DROP TABLE resident_prompt_receipts;
           UPDATE schema_meta SET value='2026-11-28.2' WHERE key='runtime_schema_version';"""
    )
    await database.initialize_runtime_schema()
    parent = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    worker = await database.fetchval(
        """INSERT INTO sessions(agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('harness',$1,'fixture-owner','turn',now()+interval '1 minute') RETURNING id""",
        parent,
    )
    await store.update_profile(session_id=str(parent))
    assert (
        await prompt_receipt(
            parent, uuid.uuid4(), "fixture", turn_id="abandoned", turn_owner="stale"
        )
        is None
    )
    await database.execute(
        """INSERT INTO agent_messages(session_id,child_session_id,from_agent,to_agent,status,task)
           VALUES ($1,$2,'harness','harness','running','Test one tool review')""",
        parent,
        worker,
    )
    delegated = []
    observed_images = []
    image = {"mediaType": "image/gif", "data": "R0lGODlhAQABAIAAAAUEBA==", "name": "fixture.gif"}
    broker = PermissionBroker()
    request = build_request(
        operation="process.exec",
        tool="terminal",
        argv=["printf", "fixture"],
        mode="ask",
        agent_id="harness",
        session_id=str(worker),
    )

    async def await_review():
        permitted = await broker.guard(request)
        assert permitted.approval_id == request.request_id
        assert await broker.complete(request.request_id, "completed")

    class Coordinator:
        agent_id = "harness"

        async def run_stream(self, _session, _text, **_kwargs):
            observed_images.append(turn_images.get())
            if not delegated:
                delegated.append(asyncio.create_task(await_review()))
                async with asyncio.timeout(2):
                    while request.request_id not in gateway._pending_approvals:
                        await asyncio.sleep(0.01)
            yield StreamEvent(type="done", response=AgentResponse(content="I’m here."))

    gateway = Gateway(lambda _: None, lambda *_: Coordinator(), owns_db=False)
    gateway.db_ready = True
    try:
        first_request = {
            "text": "Start the fixture",
            "images": [image],
            "clientRequestId": str(uuid.uuid4()),
        }
        first_receipt = await gateway.call("resident.prompt", first_request)
        assert await gateway.call("resident.prompt", first_request) == first_receipt
        for text in ("Start the fixture", "Are you still there?"):
            if text != first_request["text"]:
                await gateway.call("resident.prompt", {"text": text})
            async with asyncio.timeout(5):
                while gateway.turn_running(parent):
                    await asyncio.sleep(0.01)
            assert delegated and not delegated[0].done()
        assert observed_images == [(parent, [image]), None]

        reconnected = Gateway(lambda _: None, owns_db=False)
        reconnected.db_ready = True
        try:
            assert await reconnected.call("resident.prompt", first_request) == first_receipt
            with pytest.raises(RpcError, match="different message"):
                await reconnected.call("resident.prompt", {**first_request, "text": "New text"})
        finally:
            await reconnected.close()
        assert observed_images == [(parent, [image]), None]
        assert (await permissions.get_approval(request.request_id))["status"] == "pending"
        assert await gateway.call(
            "resident.approval.resolve",
            {"requestId": request.request_id, "sessionId": str(worker), "verdict": "approved"},
        ) == {"approval": {"requestId": request.request_id, "status": "approved"}}
        await asyncio.wait_for(delegated[0], 5)
        assert (await permissions.get_approval(request.request_id))["status"] == "completed"
    finally:
        for task in delegated:
            task.cancel()
        if delegated:
            await asyncio.gather(*delegated, return_exceptions=True)
        await gateway.close()


@pytest.mark.asyncio
async def test_factory_only_restricts_the_resident_coordinator(disposable_postgres, monkeypatch):
    from machina.core import agent_factory
    from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
    from machina.core.models import Session
    from machina.resident.runtime import COORDINATOR_TOOLS

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.core.provider.get_provider", lambda **_: SimpleNamespace())
    monkeypatch.setattr(agent_factory, "_memory_enabled", lambda: False)

    async def no_pipeline():
        return None

    async def definition(name):
        return BUILTIN_AGENTS[name]

    monkeypatch.setattr(agent_factory, "_shared_rag_pipeline", no_pipeline)
    monkeypatch.setattr(agent_registry, "get", definition)
    sid = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(sid))
    resident = await agent_factory.build_agent_for_session(Session(id=sid, agent_id="harness"))
    regular = await agent_factory.build_agent_for_session(
        Session(id=uuid.uuid4(), agent_id="harness")
    )
    assert resident.allowed_tools == list(COORDINATOR_TOOLS)
    assert "resident_remember" in resident.allowed_tools
    assert "resident_learn" in resident.allowed_tools
    assert "resident_contact_email" in resident.allowed_tools
    offered = {tool.name for tool in resident._tool_defs()}
    assert "resident_reply_worker" in offered
    assert "resident_learn" in offered
    assert not resident.dynamic_tools
    assert regular.allowed_tools is None
    assert "resident_reply_worker" not in {tool.name for tool in regular._tool_defs()}


@pytest.mark.asyncio
async def test_resident_reads_the_saved_contact_only_through_its_local_tool(
    disposable_postgres, monkeypatch
):
    from machina.core.exceptions import ToolError
    from machina.tools.agents import current_session_id
    from machina.tools.resident import resident_contact_email, resident_remember

    monkeypatch.setattr(store, "db", disposable_postgres)
    sid = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(sid), shared_memory=True)
    await store.upsert_core_memory("operator_name", "Fixture operator", source="maki-setup")
    await store.upsert_core_memory("contact_email", "fixture@example.test", source="maki-setup")
    assert "Fixture operator" in await store.core_memory_block(str(sid))
    assert "fixture@example.test" not in await store.core_memory_block(str(sid))
    assert await store.core_memory_block(str(uuid.uuid4())) == ""
    with pytest.raises(ToolError, match="only to the resident"):
        await resident_contact_email()

    token = current_session_id.set(sid)
    try:
        assert "fixture@example.test" in await resident_contact_email()
        assert "Remembered" in await resident_remember("writing_style", "Short paragraphs")
        assert "Short paragraphs" in await store.core_memory_block(str(sid))
        with pytest.raises(ToolError, match="profile setup"):
            await resident_remember("contact_email", "somebody-else@example.test")
        with pytest.raises(ToolError, match="profile setup"):
            await resident_remember("operator_name", "Replaced from chat")
        assert (await store.operator_profile())["operatorName"] == "Fixture operator"
        assert await store.forget_core_memory("contact_email")
        assert "fixture@example.test" not in await resident_contact_email()
    finally:
        current_session_id.reset(token)


@pytest.mark.asyncio
async def test_operator_profile_setup_saves_atomically_and_omits_the_contact_from_its_reply(
    disposable_postgres, monkeypatch
):
    from machina.gateway.errors import RpcError
    from machina.gateway.features.resident import resident_profile_setup

    monkeypatch.setattr(store, "db", disposable_postgres)
    gateway = SimpleNamespace(require_db=lambda: None, _emit=None)
    shared_gateway = SimpleNamespace(_local_only=False)
    with pytest.raises(RpcError, match="local terminal"):
        await resident_profile_setup(shared_gateway, {})
    assert await resident_profile_setup(gateway, {}) == {
        "operatorName": None,
        "hasContactEmail": False,
    }
    saved = await resident_profile_setup(
        gateway,
        {
            "operatorName": "Alex",
            "contactEmail": "fixture@example.test",
        },
    )
    assert saved == {"operatorName": "Alex", "hasContactEmail": True}
    with pytest.raises(RpcError, match="email address"):
        await resident_profile_setup(
            gateway, {"operatorName": "Other", "contactEmail": "incomplete"}
        )
    with pytest.raises(RpcError, match="operatorName is required"):
        await resident_profile_setup(gateway, {"contactEmail": "other@example.test"})

    upsert = store.upsert_core_memory

    async def fail_to_save_name(key, *args, **kwargs):
        if key == "operator_name":
            raise RuntimeError("fixture write interrupted")
        return await upsert(key, *args, **kwargs)

    with monkeypatch.context() as failure:
        failure.setattr(store, "upsert_core_memory", fail_to_save_name)
        with pytest.raises(RuntimeError, match="interrupted"):
            await resident_profile_setup(
                gateway,
                {
                    "operatorName": "Other",
                    "contactEmail": "other@example.test",
                },
            )
    assert await store.saved_contact_email() == "fixture@example.test"
    assert await resident_profile_setup(gateway, {}) == saved
    renamed = await resident_profile_setup(gateway, {"operatorName": "Alex R."})
    assert renamed == {"operatorName": "Alex R.", "hasContactEmail": True}
    assert await store.saved_contact_email() == "fixture@example.test"


@pytest.mark.asyncio
async def test_contact_tool_value_stays_out_of_events_hooks_and_history(monkeypatch):
    from unittest.mock import AsyncMock

    from machina.core.agent import ReActAgent
    from machina.core.models import LLMResponse
    from machina.core.tool_batch import plugin_registry
    from machina.core.tool_results import ToolResultRecorder
    from machina.tools import base

    email = "fixture@example.test"
    result = f'{{"contactEmail": "{email}"}}'
    monkeypatch.setattr(base.registry, "execute", AsyncMock(return_value=result))
    hooks = AsyncMock()
    monkeypatch.setattr(plugin_registry, "dispatch", hooks)
    agent = SimpleNamespace(agent_id="harness", allowed_tools=["resident_contact_email"])
    recorder = ToolResultRecorder(agent)
    agent._ensure_artifact_view = recorder.ensure_artifact_view
    agent._record_tool_action = recorder.record_action
    agent._finalize_completed_tools = recorder.finalize_completed
    agent._append_tool_messages = recorder.append_tool_messages
    response = LLMResponse(
        model="scripted",
        content="",
        tool_calls=[
            {
                "id": "email",
                "function": {"name": "resident_contact_email", "arguments": "{}"},
            }
        ],
    )
    messages, calls, pending = [], [], []
    events = [
        event
        async for event in ReActAgent._execute_tool_calls_stream(
            agent, response, messages, calls, uuid.uuid4(), pending
        )
    ]
    assert result in str(messages)
    assert email not in str(calls)
    assert email not in str(pending)
    assert all(email not in (event.tool_result or "") for event in events)
    assert email not in str(hooks.await_args_list)


@pytest.mark.asyncio
async def test_maki_workers_return_receipts_while_harness_retains_inline_wait(
    disposable_postgres, monkeypatch
):
    modules = ("machina.db.connection", "machina.resident.store", "machina.tools.agents")
    for module in modules:
        monkeypatch.setattr(importlib.import_module(module), "db", disposable_postgres)
    from machina.core.agent_factory import parent_authority_var
    from machina.core.orchestrator import orchestrator
    from machina.resident.runtime import turn_images
    from machina.tools import agents

    async def new_session():
        return await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )

    resident, harness = await asyncio.gather(new_session(), new_session())
    await store.update_profile(session_id=str(resident))
    started = asyncio.Queue()
    release = asyncio.Event()
    finished = set()
    authorities = {}
    images_received = {}
    image = [{"mediaType": "image/gif", "data": "R0lGODlhAQABAIAAAAUEBA==", "name": "fixture.gif"}]

    async def worker(name, task, *, on_started, authority, **_kwargs):
        child = uuid.uuid4()
        authorities[task] = authority
        images_received[task] = _kwargs.get("images")
        on_started(child)
        started.put_nowait(child)
        await release.wait()
        finished.add(child)
        return SimpleNamespace(
            status="complete", session_id=child, response="done", tokens=1, needs_approval=[]
        )

    monkeypatch.setattr(orchestrator, "delegate", worker)

    async def delegate_as(session, task, *, connector_only=False):
        session_token = agents.current_session_id.set(session)
        agent_token = agents.current_agent_id.set("harness")
        authority = {"tools": ["mcp_call", "terminal"]} if connector_only else None
        authority_token = parent_authority_var.set(authority)
        try:
            return await agents.delegate(
                "harness", task, wait_seconds=0, connector_only=connector_only
            )
        finally:
            parent_authority_var.reset(authority_token)
            agents.current_agent_id.reset(agent_token)
            agents.current_session_id.reset(session_token)

    ordinary = asyncio.create_task(delegate_as(harness, "regular task"))
    image_token = turn_images.set((resident, image))
    try:
        receipts = await asyncio.wait_for(
            asyncio.gather(
                delegate_as(resident, "first task"),
                delegate_as(resident, "connected account task", connector_only=True),
            ),
            5,
        )
        children = [await asyncio.wait_for(started.get(), 5) for _ in range(3)]
        assert len(set(children)) == 3
        assert all(receipt.delegation_status == "queued" for receipt in receipts)
        assert not finished
        assert not ordinary.done()
        assert authorities["connected account task"]["tools"] == ["mcp_call"]
        assert authorities["regular task"] is None
        assert images_received["first task"] == image
        assert images_received["connected account task"] == image
        assert images_received["regular task"] is None
        with pytest.raises(agents.ToolError, match="Maki"):
            await delegate_as(harness, "restricted task", connector_only=True)
    finally:
        turn_images.reset(image_token)
        release.set()
        await asyncio.wait_for(ordinary, 5)
    assert ordinary.result().delegation_status == "complete"
    assert finished == set(children)


@pytest.mark.asyncio
async def test_worker_receipts_and_approvals_belong_to_resident_family(
    disposable_postgres, monkeypatch
):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(store, "db", disposable_postgres)
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request

    parent = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    owned = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id, parent_session_id) VALUES ('coder', $1) RETURNING id",
        parent,
    )
    stray = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id, parent_session_id) VALUES ('coder', $1) RETURNING id",
        parent,
    )
    nested = await disposable_postgres.fetchval(
        """INSERT INTO sessions (agent_id,parent_session_id,ancestor_session_ids)
           VALUES ('coder',$1,ARRAY[$1,$2]::uuid[]) RETURNING id""",
        owned,
        parent,
    )
    await disposable_postgres.execute(
        """INSERT INTO agent_messages
           (session_id, from_agent, to_agent, task, status, child_session_id, response)
           VALUES ($1, 'harness', 'coder', 'check fixture', 'complete', $2, 'fixture verified')""",
        parent,
        owned,
    )
    await disposable_postgres.execute(
        """INSERT INTO agent_messages
           (session_id, from_agent, to_agent, task, status, child_session_id, response)
           VALUES ($1, 'coder', 'coder', 'check nested fixture', 'complete', $2, 'nested verified')""",
        owned,
        nested,
    )
    for session in (owned, stray, nested):
        request = build_request(operation="file.write", agent_id="coder", session_id=str(session))
        await permissions.create_approval(request, "tui")
    assert await store.is_owned_worker(str(parent), str(owned))
    assert not await store.is_owned_worker(str(parent), str(stray))
    assert {row["response"] for row in await store.worker_history(str(parent))} == {
        "fixture verified",
        "nested verified",
    }
    assert {row["session_id"] for row in await store.family_pending_approvals(str(parent))} == {
        str(owned),
        str(nested),
    }
