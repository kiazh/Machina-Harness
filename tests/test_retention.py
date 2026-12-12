"""Operational retention prunes only age-bounded tables."""

from __future__ import annotations

import pytest

from machina.core import retention


class _Db:
    connected = True

    def __init__(self):
        self.calls: list[tuple[str, int]] = []

    async def execute(self, sql: str, days: int):
        assert "DELETE FROM" in sql
        self.calls.append((sql.split()[2], days))
        return "DELETE 2"


class _Settings:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


@pytest.mark.asyncio
async def test_prunes_each_configured_table(monkeypatch):
    fake = _Db()
    monkeypatch.setattr(retention, "db", fake)

    removed = await retention.prune_expired(
        config=_Settings(
            {
                "audit_retention_days": 30,
                "usage_retention_days": 90,
                "artifact_retention_days": 7,
            }
        )
    )

    assert removed == {"audit_events": 2, "llm_usage": 2, "tool_artifacts": 2}
    assert fake.calls == [
        ("audit_events", 30),
        ("llm_usage", 90),
        ("tool_artifacts", 7),
    ]


@pytest.mark.asyncio
async def test_optimization_shadow_rows_follow_their_retention(monkeypatch):
    fake = _Db()
    monkeypatch.setattr(retention, "db", fake)

    removed = await retention.prune_expired(
        config=_Settings({"optimization_shadow_retention_days": 30})
    )

    assert removed == {"optimization_shadow_events": 2}
    assert fake.calls == [("optimization_shadow_events", 30)]


@pytest.mark.asyncio
async def test_optional_session_retention_deletes_inactive_roots(monkeypatch):
    class _SessionDb(_Db):
        async def fetch(self, sql, days):
            assert "last_activity" in sql
            assert days == 30
            return [{"id": object()}]

    fake = _SessionDb()
    deleted: list[object] = []
    monkeypatch.setattr(retention, "db", fake)

    from machina.core import session as session_module

    async def delete(session_id, **_kwargs):
        deleted.append(session_id)
        return True

    monkeypatch.setattr(session_module.session_manager, "delete", delete)

    removed = await retention.prune_expired(config=_Settings({"session_retention_days": 30}))

    assert removed == {"sessions": 1}
    assert len(deleted) == 1


@pytest.mark.asyncio
async def test_context_retention_prunes_only_cold_non_summary_rows(monkeypatch):
    class _SqlDb(_Db):
        def __init__(self):
            super().__init__()
            self.sqls: list[str] = []

        async def execute(self, sql: str, days: int):
            self.sqls.append(sql)
            return await super().execute(sql, days)

    fake = _SqlDb()
    monkeypatch.setattr(retention, "db", fake)

    removed = await retention.prune_expired(
        config=_Settings(
            {
                "context_retention_days": 30,
                "context_archive_retention_days": 90,
            }
        )
    )

    assert removed == {"context_chunks": 2, "context_archive": 2}
    assert fake.calls == [("context_chunks", 30), ("context_archive", 90)]
    sql = " ".join(fake.sqls)
    assert "compression_summary" in sql and "document" in sql
    assert "LIMIT 1000" in sql


@pytest.mark.asyncio
async def test_zero_disables_the_pruner(monkeypatch):
    fake = _Db()
    monkeypatch.setattr(retention, "db", fake)

    removed = await retention.prune_expired(
        config=_Settings({"audit_retention_days": 0, "usage_retention_days": 0})
    )

    assert removed == {}
    assert fake.calls == []


@pytest.mark.asyncio
async def test_one_failure_does_not_block_others(monkeypatch):
    class _Flaky(_Db):
        async def execute(self, sql, days):
            if "audit_events" in sql:
                raise RuntimeError("locked")
            return await super().execute(sql, days)

    fake = _Flaky()
    monkeypatch.setattr(retention, "db", fake)

    removed = await retention.prune_expired(
        config=_Settings(
            {
                "audit_retention_days": 30,
                "usage_retention_days": 90,
            }
        )
    )

    assert "audit_events" not in removed
    assert removed["llm_usage"] == 2
