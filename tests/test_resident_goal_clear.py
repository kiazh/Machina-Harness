from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI

from machina.api.routes.rpc import router
from machina.gateway import features
from machina.gateway.errors import RpcError
from machina.gateway.features import resident as feature
from machina.gateway.server import Gateway
from machina.resident import store


class _Gateway:
    _local_only = True

    def require_db(self) -> None:
        pass


class _FakeDB:
    def __init__(self, result: int) -> None:
        self.result = result
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def fetchval(self, sql: str, *args: object) -> int:
        self.calls.append((sql, args))
        return self.result


@pytest.mark.asyncio
async def test_clear_goals_targets_only_terminal_statuses(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeDB(3)
    monkeypatch.setattr(store, "db", fake)

    assert await store.clear_goals() == 3

    sql, args = fake.calls[-1]
    assert "DELETE FROM resident_goals" in sql
    assert "status = ANY" in sql
    assert set(args[0]) == {"done", "cancelled"}  # type: ignore[arg-type]

    fake.calls.clear()
    assert await store.clear_goals(("done",)) == 3
    assert fake.calls[-1][1][0] == ["done"]

    fake.calls.clear()
    with pytest.raises(store.ResidentError):
        await store.clear_goals(("active",))
    assert fake.calls == []


@pytest.mark.asyncio
async def test_goal_clear_rpc_requires_explicit_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[bool] = []

    async def fake_clear() -> int:
        calls.append(True)
        return 4

    monkeypatch.setattr(store, "clear_goals", fake_clear)
    monkeypatch.setattr(feature, "notch_local", lambda: False)

    for params in ({}, {"confirm": False}, {"confirm": "true"}):
        with pytest.raises(RpcError):
            await feature.resident_goal_clear(_Gateway(), params)
    assert calls == []

    class RemoteGateway(_Gateway):
        _local_only = False

    with pytest.raises(RpcError):
        await feature.resident_goal_clear(RemoteGateway(), {"confirm": True})
    assert calls == []

    assert await feature.resident_goal_clear(_Gateway(), {"confirm": True}) == {"cleared": 4}
    assert calls == [True]
    assert features.METHODS["resident.goal.clear"] is feature.resident_goal_clear


@pytest.mark.asyncio
async def test_clear_goals_counts_rows_in_disposable_database(
    disposable_postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A DELETE without RETURNING reports None through asyncpg, so the count
    must come from an explicit CTE. This is the real database path the UI uses."""
    monkeypatch.setattr(store, "db", disposable_postgres)
    await disposable_postgres.execute(
        """
        INSERT INTO resident_goals (title, detail, status) VALUES
            ('qa done', '', 'done'),
            ('qa cancelled', '', 'cancelled'),
            ('qa active', '', 'active')
        """
    )

    assert await store.clear_goals() == 2
    statuses = await disposable_postgres.fetch(
        "SELECT status, count(*) AS count FROM resident_goals GROUP BY status"
    )
    counts = {row["status"]: row["count"] for row in statuses}
    assert counts == {"active": 1}


@pytest.mark.asyncio
async def test_clear_all_hides_finished_workers_but_keeps_their_history(
    disposable_postgres, monkeypatch
):
    monkeypatch.setattr(store, "db", disposable_postgres)
    session, other = uuid.uuid4(), uuid.uuid4()
    await disposable_postgres.executemany(
        "INSERT INTO sessions (id, agent_id) VALUES ($1, 'harness')",
        [(session,), (other,)],
    )
    await store.update_profile(session_id=str(session))
    worker_ids = [uuid.uuid4() for _ in range(4)]
    archived_worker_id = uuid.uuid4()
    async with disposable_postgres.acquire() as conn:
        await conn.executemany(
            "INSERT INTO sessions (id, agent_id) VALUES ($1, 'harness')",
            [(worker,) for worker in worker_ids],
        )
        await conn.executemany(
            """
            INSERT INTO agent_messages
                (session_id, child_session_id, from_agent, to_agent, task, status)
            VALUES ($1, $2, 'harness', 'harness', $3, $4)
            """,
            [
                (session, worker_ids[0], "finished", "complete"),
                (session, worker_ids[1], "pending consent", "waiting_approval"),
                (other, worker_ids[2], "other session", "complete"),
                (session, worker_ids[3], "active", "running"),
                (session, archived_worker_id, "finished without a live session", "complete"),
            ],
        )
        await conn.execute(
            "UPDATE sessions SET claim_expires_at = now() + interval '1 hour' WHERE id = $1",
            worker_ids[3],
        )
    token = "isolated-clear-tasks-token"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN", token)
    app = FastAPI()
    app.include_router(router)
    gateway = Gateway(lambda _: None, owns_db=False, local_only=False, inherit_env_token=False)
    app.state.gateway = gateway
    gateway.db_ready = True
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers={"X-Machina-Notch": token},
    ) as client:
        reply = await client.post(
            "/rpc",
            json={
                "method": "resident.goal.clear",
                "params": {"confirm": True, "includeWorkers": True},
            },
        )
    assert reply.raise_for_status().json() == {"result": {"cleared": 2}}
    assert await store.clear_goals(include_workers=True) == 0
    assert {w["task"] for w in await store.worker_history(str(session), visible_only=True)} == {
        "pending consent",
        "active",
    }
    assert len(await store.worker_history(str(session))) == 4
    assert len(await store.worker_history(str(other), visible_only=True)) == 1


@pytest.mark.asyncio
async def test_clear_all_schema_upgrades_the_previous_runtime(disposable_postgres):
    await disposable_postgres.execute(
        "ALTER TABLE agent_messages DROP COLUMN resident_work_hidden_at; "
        "UPDATE schema_meta SET value='2026-12-02.2' WHERE key='runtime_schema_version'"
    )

    await disposable_postgres.initialize_runtime_schema()

    assert await disposable_postgres.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'agent_messages' "
        "AND column_name = 'resident_work_hidden_at')"
    )
