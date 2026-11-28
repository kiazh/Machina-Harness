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
async def test_commitment_recovers_only_before_worker_admission(disposable_postgres, monkeypatch):
    import uuid

    database = disposable_postgres
    monkeypatch.setattr(store, "db", database)
    await database.execute("ALTER TABLE resident_goals DROP COLUMN heartbeat_admission_deadline")
    await database.execute(
        "UPDATE schema_meta SET value = '2026-11-27.17' WHERE key = 'runtime_schema_version'"
    )
    await database.initialize_runtime_schema()
    parent = await database.fetchval("INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id")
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
