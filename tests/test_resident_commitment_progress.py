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
