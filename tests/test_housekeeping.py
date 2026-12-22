"""Self-cleaning context, memory and delegated workers preserve durable state."""

from __future__ import annotations

import uuid

import pytest


class _Settings:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def test_self_cleanup_defaults_are_bounded_and_documented():
    from machina.core.config import DEFAULTS

    assert DEFAULTS["context_retention_days"] == 90
    assert DEFAULTS["context_archive_retention_days"] == 180
    assert DEFAULTS["subagent_retention_minutes"] == 1440
    assert DEFAULTS["subagent_max_retained"] == 4
    assert DEFAULTS["session_retention_days"] == 0, "user sessions stay until explicit delete"


@pytest.mark.asyncio
async def test_run_housekeeping_combines_context_memory_and_subagent_cleanup(monkeypatch):
    from machina.core import retention

    calls = []

    async def prune(*, config=None):
        calls.append(("context", config))
        return {"context_chunks": 2}

    async def cleanup(**kwargs):
        calls.append(("memory", kwargs))
        return {"duplicates": 1}

    async def subagents(*, config=None):
        calls.append(("subagents", config))
        return {"deleted": 1}

    class FakeDb:
        connected = True

    class FakeStore:
        pass

    FakeStore.cleanup = staticmethod(cleanup)

    import machina.core.worker_lifecycle as work_module
    import machina.memory.store as memory_store_module

    monkeypatch.setattr(retention, "db", FakeDb())
    monkeypatch.setattr(retention, "prune_expired", prune)
    monkeypatch.setattr(memory_store_module, "memory_store", FakeStore())
    monkeypatch.setattr(work_module, "cleanup_delegated_children", subagents)
    cfg = _Settings({"memory_max_per_agent": 1234, "subagent_retention_minutes": 60})
    result = await retention.run_housekeeping(config=cfg)
    assert result == {
        "expired": {"context_chunks": 2},
        "memory": {"duplicates": 1},
        "subagents": {"deleted": 1},
    }
    assert calls == [
        ("context", cfg),
        ("memory", {"keep_per_agent": 1234}),
        ("subagents", cfg),
    ]


@pytest.mark.asyncio
async def test_context_and_archive_retention_prune_cold_derived_rows_only(
    disposable_postgres, monkeypatch
):
    from machina.core import context as context_module
    from machina.core import retention
    from machina.core import session as session_module
    from machina.core.session import session_manager

    monkeypatch.setattr(retention, "db", disposable_postgres)
    monkeypatch.setattr(context_module, "db", disposable_postgres)
    monkeypatch.setattr(session_module, "db", disposable_postgres)

    session = await session_manager.create(title="Chat", agent_id="harness")
    resident = await session_manager.create(title="Maki", agent_id="harness")
    await disposable_postgres.execute(
        """INSERT INTO resident_profile (profile_key, session_id) VALUES ('default', $1)
           ON CONFLICT (profile_key) DO UPDATE SET session_id = EXCLUDED.session_id""",
        resident.id,
    )

    async def seed(session_id, chunk_type, sql_age, *, archive: str | None = None):
        chunk_id = uuid.uuid4()
        await disposable_postgres.execute(
            f"""INSERT INTO context_chunks
                    (id, session_id, agent_id, chunk_type, payload_msgpack, token_count, created_at)
                VALUES ($1, $2, 'harness', $3, $4, 5, now() - interval '{sql_age}')""",
            chunk_id,
            session_id,
            chunk_type,
            b"\x80",
        )
        if archive:
            await disposable_postgres.execute(
                f"""INSERT INTO context_archive
                        (session_id, chunk_id, payload_msgpack, archived_at, chunk_type)
                    VALUES ($1, $2, $3, now() - interval '{sql_age}', $4)""",
                session_id,
                chunk_id,
                b"\x80",
                archive,
            )
        return chunk_id

    old_user = await seed(session.id, "user_message", "100 days", archive="user_message")
    await seed(session.id, "tool_call", "100 days", archive="user_message")
    summary = await seed(
        session.id, "compression_summary", "100 days", archive="compression_summary"
    )
    document = await seed(session.id, "document", "100 days", archive="document")
    recent = await seed(session.id, "user_message", "2 days")
    resident_old = await seed(resident.id, "user_message", "100 days", archive="user_message")

    removed = await retention.prune_expired(
        config=_Settings({"context_retention_days": 30, "context_archive_retention_days": 30})
    )
    assert removed == {"context_chunks": 2, "context_archive": 2}

    live = {row["id"] for row in await disposable_postgres.fetch("SELECT id FROM context_chunks")}
    assert live == {summary, document, recent, resident_old}
    archived = {
        row["chunk_id"]
        for row in await disposable_postgres.fetch("SELECT chunk_id FROM context_archive")
    }
    assert archived == {summary, document, resident_old}
    assert old_user not in live and old_user not in archived


@pytest.mark.asyncio
async def test_memory_cleanup_dedupes_and_preserves_resident_personality_projects(
    disposable_postgres, monkeypatch
):
    from machina.core import session as session_module
    from machina.core.session import session_manager
    from machina.memory import store as store_module

    monkeypatch.setattr(session_module, "db", disposable_postgres)
    monkeypatch.setattr(store_module, "db", disposable_postgres)
    session = await session_manager.create(title="Chat", agent_id="harness")
    resident = await session_manager.create(title="Maki", agent_id="harness")

    # Maki's durable identity/project/growth tables are separate from memories.
    await disposable_postgres.execute(
        """INSERT INTO resident_profile (profile_key, session_id) VALUES ('default', $1)
           ON CONFLICT (profile_key) DO UPDATE SET session_id = EXCLUDED.session_id""",
        resident.id,
    )
    await disposable_postgres.execute(
        "INSERT INTO resident_life (profile_key, enabled) VALUES ('default', TRUE) ON CONFLICT DO NOTHING"
    )
    project_id = uuid.uuid4()
    await disposable_postgres.execute(
        """INSERT INTO resident_life_projects (id, profile_key, title, interest)
           VALUES ($1, 'default', 'Garden Notes', 'botany')""",
        project_id,
    )
    await disposable_postgres.execute(
        """INSERT INTO resident_self_model (profile_key, voice, version)
           VALUES ('default', 'warm and curious', 3) ON CONFLICT (profile_key) DO NOTHING"""
    )
    await disposable_postgres.execute(
        "INSERT INTO resident_core_memory (key, value, pinned) VALUES ('operator', 'Sam', TRUE)"
    )
    note = uuid.uuid4()
    await disposable_postgres.execute(
        """INSERT INTO agent_growth (agent_id, notes, policy)
           VALUES ('maki-life', '{"preference:style":"concise"}'::jsonb, '{}'::jsonb)
           ON CONFLICT (agent_id) DO NOTHING"""
    )
    await disposable_postgres.execute(
        """INSERT INTO growth_episodes (id, agent_id, action, features, probability)
           VALUES ($1, 'maki-life', 'retrieve', '{}'::jsonb, 0.5)""",
        note,
    )

    async def memory(
        agent_id, content, category, importance, *, age="0 days", accesses=0, explicit=False
    ):
        await disposable_postgres.execute(
            f"""INSERT INTO memories
                    (agent_id, content, category, importance, access_count,
                     created_at, explicitly_important)
                VALUES ($1, $2, $3, $4, $5, now() - interval '{age}', $6)""",
            agent_id,
            content,
            category,
            importance,
            accesses,
            explicit,
        )

    await memory("dupagent", "Prefer tabs over spaces", "preference", 0.4)
    await memory("dupagent", "  prefer   TABS over spaces ", "preference", 0.9)
    await memory("dupagent", "Old transient note", "transient", 0.2, age="20 days")
    await memory("dupagent", "Operator pin", "fact", 0.1, age="400 days", explicit=True)
    for index in range(5):
        await memory("capagent", f"Recent fact {index}", "fact", 0.4, accesses=1)
    await memory("maki-life", "I watered the garden", "event", 0.7)

    cleaned = await store_module.memory_store.cleanup(keep_per_agent=2)
    assert cleaned["duplicates"] == 1
    assert cleaned["stale"] == 1
    assert cleaned["over_cap"] == 3
    kept_dup = await disposable_postgres.fetch(
        "SELECT content, importance FROM memories WHERE agent_id = 'dupagent'"
    )
    assert [(row["content"], row["importance"]) for row in kept_dup if "pin" in row["content"]] == [
        ("Operator pin", 0.1)
    ]
    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM memories WHERE agent_id='capagent'"
        )
        == 2
    )

    # Cleanup never touches Maki's evolving identity, personal projects, core
    # memory or learned growth notes.
    assert (
        await disposable_postgres.fetchval(
            "SELECT voice FROM resident_self_model WHERE profile_key='default'"
        )
        == "warm and curious"
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT title FROM resident_life_projects WHERE id=$1", project_id
        )
        == "Garden Notes"
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT value FROM resident_core_memory WHERE key='operator'"
        )
        == "Sam"
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT notes->>'preference:style' FROM agent_growth WHERE agent_id='maki-life'"
        )
        == "concise"
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM growth_episodes WHERE agent_id='maki-life'"
        )
        == 1
    )
    assert await disposable_postgres.fetchval("SELECT COUNT(*) FROM resident_life") == 1
    assert await disposable_postgres.fetchval("SELECT COUNT(*) FROM resident_profile") == 1
    # Non-memory sessions are untouched.
    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM sessions WHERE id = ANY($1::uuid[])", [session.id, resident.id]
        )
        == 2
    )


@pytest.mark.asyncio
async def test_approvals_list_includes_delegated_child_pending_only_when_requested(
    disposable_postgres, monkeypatch
):
    from types import SimpleNamespace

    import machina.db.connection as connection_module
    from machina.gateway.features.mode import approvals_list

    monkeypatch.setattr(connection_module, "db", disposable_postgres)
    parent = await disposable_postgres.fetchval(
        "INSERT INTO sessions (title, agent_id) VALUES ('parent', 'harness') RETURNING id"
    )
    child = await disposable_postgres.fetchval(
        "INSERT INTO sessions (title, agent_id, parent_session_id) VALUES ('child', 'researcher', $1) RETURNING id",
        parent,
    )
    other = await disposable_postgres.fetchval(
        "INSERT INTO sessions (title, agent_id) VALUES ('other', 'harness') RETURNING id"
    )
    for request_id, session_id in (
        ("req-parent", parent),
        ("req-child", child),
        ("req-other", other),
    ):
        await disposable_postgres.execute(
            """INSERT INTO permission_approvals
                   (request_id, session_id, turn_id, agent_id, principal, operation,
                    target, digest, status)
               VALUES ($1, $2, 't', 'agent', 'tui', 'terminal', 'host', 'd', 'pending')""",
            request_id,
            session_id,
        )

    class Gateway:
        def __init__(self, session_id):
            self.session_id = session_id

        def require_db(self):
            return None

        async def get_session(self, _params):
            return SimpleNamespace(id=self.session_id)

    own = await approvals_list(Gateway(parent), {"sessionId": str(parent)})
    assert [row["request_id"] for row in own["approvals"]] == ["req-parent"]

    scoped = await approvals_list(
        Gateway(parent), {"sessionId": str(parent), "includeChildren": True}
    )
    assert {row["request_id"] for row in scoped["approvals"]} == {"req-parent", "req-child"}

    foreign = await approvals_list(
        Gateway(other), {"sessionId": str(other), "includeChildren": True}
    )
    assert {row["request_id"] for row in foreign["approvals"]} == {"req-other"}


def test_legacy_zero_retention_migrates_once_but_explicit_zero_is_respected(monkeypatch, tmp_path):
    from machina.core.config import Config

    state = tmp_path / "state"
    state.mkdir()
    (state / "config.yaml").write_text(
        "context_retention_days: 0\ncontext_archive_retention_days: 0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MACHINA_HOME", str(state))
    migrated = Config.load()
    assert migrated.context_retention_days == 90
    assert migrated.context_archive_retention_days == 180

    # Migration is durable: a second process/load sees the same defaults even
    # though the legacy file had explicit zeros.
    reloaded = Config.load()
    assert reloaded.context_retention_days == 90
    assert reloaded.context_archive_retention_days == 180

    # After migration, an explicit zero saved by the operator keeps disabling.
    chosen = Config()
    chosen.set("context_retention_days", 0, persist=True)
    loaded = Config.load()
    assert loaded.context_retention_days == 0
    assert loaded.context_archive_retention_days == 180
