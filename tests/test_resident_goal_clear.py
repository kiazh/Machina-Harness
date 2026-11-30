from __future__ import annotations

import pytest

from machina.gateway import features
from machina.gateway.errors import RpcError
from machina.gateway.features import resident as feature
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
