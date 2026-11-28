"""Resident work receipts should release the companion while workers run."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from types import SimpleNamespace

import pytest

from machina.resident import store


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
    assert not resident.dynamic_tools
    assert regular.allowed_tools is None


@pytest.mark.asyncio
async def test_maki_workers_return_receipts_while_harness_retains_inline_wait(
    disposable_postgres, monkeypatch
):
    modules = ("machina.db.connection", "machina.resident.store", "machina.tools.agents")
    for module in modules:
        monkeypatch.setattr(importlib.import_module(module), "db", disposable_postgres)
    from machina.core.agent_factory import parent_authority_var
    from machina.core.orchestrator import orchestrator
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

    async def worker(name, task, *, on_started, authority, **_kwargs):
        child = uuid.uuid4()
        authorities[task] = authority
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
        with pytest.raises(agents.ToolError, match="Maki"):
            await delegate_as(harness, "restricted task", connector_only=True)
    finally:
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
