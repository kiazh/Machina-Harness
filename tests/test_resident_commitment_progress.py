"""Commitment progress follows its own durable worker attempt."""

import pytest

from machina.resident import store


@pytest.mark.asyncio
async def test_commitment_progress_survives_worker_completion_and_retry(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    monkeypatch.setattr(store, "db", database)
    parent = await database.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(parent), heartbeat_enabled=True)
    goal = await store.create_goal("Verify progress")
    first = await store.claim_heartbeat_goal(parent)

    worker = await database.fetchval(
        "INSERT INTO sessions(agent_id,parent_session_id,claim_owner,claim_expires_at) "
        "VALUES ('harness',$1,'running',now()+interval '1 minute') RETURNING id",
        parent,
    )
    await database.execute(
        "INSERT INTO agent_messages(session_id,child_session_id,from_agent,to_agent,task,status) "
        "VALUES ($1,$2,'harness','harness','fixture assignment','running')",
        parent,
        worker,
    )
    assert await store.link_heartbeat_worker(parent, first, worker)
    row = (await store.list_goals())[0]
    assert row["worker_status"] == "running" and row["worker_session_id"] == str(worker)

    finished_at = await database.fetchval(
        """UPDATE agent_messages SET status='complete', response='Fixture result',
            completed_at=clock_timestamp()+interval '1 second' WHERE child_session_id=$1
            RETURNING completed_at""",
        worker,
    )
    row = (await store.list_goals())[0]
    assert row["status"] == "active" and row["worker_status"] == "complete"
    assert row["worker_response"] == "Fixture result"
    assert row["updated_at"] == finished_at

    assert await store.set_goal_status(goal["id"], "paused")
    assert await store.set_goal_status(goal["id"], "active")
    assert not await store.link_heartbeat_worker(parent, first, worker)
    row = (await store.list_goals())[0]
    assert row["worker_status"] is None and row["heartbeat_dispatched_at"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["paused", "done", "cancelled"])
async def test_stopping_a_commitment_immediately_fences_only_its_worker_family(
    disposable_postgres, monkeypatch, status
):
    database = disposable_postgres
    monkeypatch.setattr(store, "db", database)
    parent = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(parent), heartbeat_enabled=True)
    goal = await store.create_goal("Test the worker cancellation")
    claim = await store.claim_heartbeat_goal(parent)

    async def worker_for(root, ancestors):
        return await database.fetchval(
            """
            INSERT INTO sessions
                (agent_id,parent_session_id,ancestor_session_ids,claim_owner,claim_kind,claim_expires_at)
            VALUES ('harness',$1,$2,'worker','turn',clock_timestamp()+interval '2 minutes')
            RETURNING id
            """,
            root,
            ancestors,
        )

    lead = await worker_for(parent, [parent])
    child = await worker_for(lead, [parent, lead])
    sibling = await worker_for(parent, [parent])
    await database.execute(
        """
        INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,task,status)
        VALUES ($1,$2,'harness','harness','fixture','running')
        """,
        parent,
        lead,
    )
    assert await store.link_heartbeat_worker(parent, claim, lead)

    for request, worker in (("lead", lead), ("child", child), ("sibling", sibling)):
        await database.execute(
            """
            INSERT INTO permission_approvals
                (request_id,session_id,agent_id,principal,operation,target,digest,status)
            VALUES ($1,$2,'harness','notch','file.write','','fixture','pending')
            """,
            request,
            worker,
        )
    assert await store.set_goal_status(goal["id"], status)
    assert not await store.heartbeat_goal_current(parent, claim)
    assert await database.fetchval(
        "SELECT array_agg(id) FROM sessions WHERE id=ANY($1) AND claim_expires_at>clock_timestamp()",
        [lead, child, sibling],
    ) == [sibling]
    approvals = await database.fetch(
        "SELECT request_id,status FROM permission_approvals ORDER BY request_id"
    )
    assert {row["request_id"]: row["status"] for row in approvals} == {
        "lead": "cancelled",
        "child": "cancelled",
        "sibling": "pending",
    }
    assert not (await store.get_profile())["paused"]
    row = (await store.list_goals())[0]
    assert row["status"] == status and row["worker_status"] == "interrupted"


@pytest.mark.asyncio
async def test_commitment_recovers_only_before_worker_admission(disposable_postgres, monkeypatch):
    import uuid

    database = disposable_postgres
    monkeypatch.setattr(store, "db", database)
    await database.execute("ALTER TABLE resident_goals DROP COLUMN heartbeat_admission_deadline")
    await database.execute(
        "UPDATE schema_meta SET value = '2026-11-27.17' WHERE key = 'runtime_schema_version'"
    )
    await database.initialize_runtime_schema()
    parent = await database.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(parent), heartbeat_enabled=True)
    legacy = await store.create_goal("Legacy dispatch may have executed")
    await database.execute(
        "UPDATE resident_goals SET heartbeat_dispatched_at=now()-interval '1 day' WHERE id=$1",
        uuid.UUID(legacy["id"]),
    )
    goal = await store.create_goal("Recover an interruption before work")
    first = await store.claim_heartbeat_goal(parent)
    assert str(first["id"]) == goal["id"]
    assert await store.claim_heartbeat_goal(parent) is None

    worker = await database.fetchval(
        "INSERT INTO sessions(agent_id,parent_session_id) VALUES ('harness',$1) RETURNING id",
        parent,
    )
    await database.execute(
        "INSERT INTO agent_messages(session_id,child_session_id,from_agent,to_agent,task,status) "
        "VALUES ($1,$2,'harness','harness','fixture assignment','pending')",
        parent,
        worker,
    )
    await database.execute(
        "UPDATE resident_goals SET heartbeat_admission_deadline=now()-interval '1 second' WHERE id=$1",
        first["id"],
    )
    assert not await store.link_heartbeat_worker(parent, first, worker)
    recovered = await store.claim_heartbeat_goal(parent)
    assert recovered["id"] == first["id"]
    assert recovered["heartbeat_dispatched_at"] != first["heartbeat_dispatched_at"]
    assert not await store.link_heartbeat_worker(parent, first, worker)
    await store.update_profile(paused=True)
    assert not await store.link_heartbeat_worker(parent, recovered, worker)
    await store.update_profile(paused=False)
    assert await store.link_heartbeat_worker(parent, recovered, worker)
    assert await store.claim_heartbeat_goal(parent) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [None, "before_resume", "after_resume"])
async def test_operator_resume_reuses_saved_worker_without_automatic_replay(
    disposable_postgres, monkeypatch, missing
):
    import importlib
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
    from machina.core.context import context_manager
    from machina.core.models import AgentResponse
    from machina.core.orchestrator import Orchestrator
    from machina.resident.daemon import ResidentDaemon

    database = disposable_postgres
    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.session",
        "machina.core.orchestrator",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    parent = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(parent), heartbeat_enabled=True)
    goal = await store.create_goal("Prepare the handoff")
    first = await store.claim_heartbeat_goal(parent)

    async def worker_session():
        worker = await database.fetchval(
            "INSERT INTO sessions (agent_id,parent_session_id) VALUES ('harness',$1) RETURNING id",
            parent,
        )
        await database.execute(
            "INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,"
            "task,status,response) VALUES ($1,$2,'harness','harness',"
            "'Prepare the handoff','interrupted','Draft saved. Check for a receipt.')",
            parent,
            worker,
        )
        return worker

    saved = await worker_session()
    assert await store.link_heartbeat_worker(parent, first, saved)
    await context_manager.add_chunk(
        saved, "harness", "assistant_message", {"content": "Saved the handoff draft."}
    )
    assert await store.claim_heartbeat_goal(parent) is None
    assert await store.set_goal_status(goal["id"], "paused")
    if missing == "before_resume":
        await database.execute("DELETE FROM sessions WHERE id=$1", saved)
        with pytest.raises(store.ResidentError, match="saved worker"):
            await store.set_goal_status(goal["id"], "active")
        assert await store.claim_heartbeat_goal(parent) is None
        return

    assert await store.set_goal_status(goal["id"], "active")
    if missing:
        await database.execute("DELETE FROM sessions WHERE id=$1", saved)
        assert await store.claim_heartbeat_goal(parent) is None
        visible = (await store.list_goals())[0]
        assert visible["worker_status"] == "interrupted"
        assert "saved worker" in visible["worker_response"]
        return

    resumed = await store.claim_heartbeat_goal(parent)
    assert str(resumed["id"]) == goal["id"]
    assert not await store.link_heartbeat_worker(parent, first, saved)
    assert not await store.link_heartbeat_worker(parent, resumed, await worker_session())

    launched = []

    class Worker:
        async def run(self, session_id, task, **_kwargs):
            assert session_id == saved
            assert "verify" in task and "previous" in task
            prior = await context_manager.get_recent_context(session_id, limit=10)
            assert any(row["payload"]["content"] == "Saved the handoff draft." for row in prior)
            launched.append(session_id)
            return AgentResponse(content="Verified the saved handoff draft.", tokens_used=0)

    monkeypatch.setattr(agent_registry, "get", AsyncMock(return_value=BUILTIN_AGENTS["harness"]))
    monkeypatch.setattr("machina.core.orchestrator.orchestrator", Orchestrator(lambda _: Worker()))
    service = ResidentDaemon(SimpleNamespace())
    session = SimpleNamespace(id=parent, agent_id="harness", model="test", provider="deepseek")
    await service._run_commitment(session, resumed)
    assert launched == [saved]
    assert await store.claim_heartbeat_goal(parent) is None
    outcome = (await store.list_goals())[0]
    assert outcome["worker_session_id"] == str(saved)
    assert outcome["worker_status"] == "complete"
    assert outcome["worker_response"] == "Verified the saved handoff draft."
