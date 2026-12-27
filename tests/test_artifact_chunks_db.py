"""Ranked artifact search, structural chunks, ACL/expiry reuse, and backfill."""

from __future__ import annotations

import pytest

from machina.core import artifacts, session
from machina.core.chunking import chunk_text


@pytest.mark.asyncio
async def test_store_indexes_structural_chunks_with_exact_spans(disposable_postgres, monkeypatch):
    database = disposable_postgres
    monkeypatch.setattr(artifacts, "db", database)
    monkeypatch.setattr(session, "db", database)
    owner = await session.session_manager.create()
    content = (
        "# Receipt\n\nJOURNEY-7462 north total is 410.25.\n\n```\nraw line one\nraw line two\n```\n"
    )
    stored = await artifacts.artifact_store.store(
        "tool:test", content, session_id=owner.id, agent_id=owner.agent_id
    )
    rows = await database.fetch(
        "SELECT chunk_index, char_start, char_end, heading_path, content "
        "FROM tool_artifact_chunks WHERE artifact_id = $1::text::uuid ORDER BY chunk_index",
        stored["artifact_id"],
    )
    assert rows
    assert rows[0]["heading_path"] == "Receipt"
    for row in rows:
        assert content[row["char_start"] : row["char_end"]] == row["content"]
    assert "".join(row["content"] for row in rows) == content


@pytest.mark.asyncio
async def test_ranked_search_matches_heading_and_trigram_fallback(disposable_postgres, monkeypatch):
    database = disposable_postgres
    monkeypatch.setattr(artifacts, "db", database)
    monkeypatch.setattr(session, "db", database)
    owner = await session.session_manager.create()
    other = await session.session_manager.create()
    content = (
        "# Calibration Notes\n\n"
        "The juniper reference code is JOURNEY-7462 and the sensor drifted by 0.004.\n"
    )
    stored = await artifacts.artifact_store.store(
        "tool:test", content, session_id=owner.id, agent_id=owner.agent_id
    )
    ranked = await artifacts.artifact_store.search_page(
        "calibration juniper drift",
        session_id=owner.id,
        agent_id=owner.agent_id,
        mode="auto",
    )
    assert ranked["mode"] == "ranked"
    assert ranked["matches"]
    assert ranked["matches"][0]["artifact_id"] == stored["artifact_id"]
    assert ranked["matches"][0]["heading"] == "Calibration Notes"
    assert len(ranked["matches"][0]["excerpt"]) <= 1000
    assert ranked["matches"][0]["position"] >= 0

    literal = await artifacts.artifact_store.search_page(
        "JOURNEY-7462",
        session_id=owner.id,
        agent_id=owner.agent_id,
        mode="literal",
    )
    assert literal["mode"] == "literal"
    assert literal["matches"]
    assert literal["matches"][0]["position"] == content.index("JOURNEY-7462")

    outsider = await artifacts.artifact_store.search_page(
        "calibration juniper", session_id=other.id, agent_id=other.agent_id
    )
    assert outsider["matches"] == []


@pytest.mark.asyncio
async def test_ranked_search_cursor_pages_stably(disposable_postgres, monkeypatch):
    database = disposable_postgres
    monkeypatch.setattr(artifacts, "db", database)
    monkeypatch.setattr(session, "db", database)
    owner = await session.session_manager.create()
    content = "\n\n".join(
        f"# Section {index}\n\nneedle marker {index} " + ("filler " * 120) for index in range(6)
    )
    stored = await artifacts.artifact_store.store(
        "tool:test", content, session_id=owner.id, agent_id=owner.agent_id
    )
    first = await artifacts.artifact_store.search_page(
        "needle marker",
        session_id=owner.id,
        agent_id=owner.agent_id,
        limit=1,
        mode="auto",
    )
    assert first["matches"] and first["next_cursor"]
    second = await artifacts.artifact_store.search_page(
        "needle marker",
        session_id=owner.id,
        agent_id=owner.agent_id,
        limit=1,
        cursor=first["next_cursor"],
        mode="auto",
    )
    assert second["matches"]
    assert second["matches"][0]["artifact_id"] == stored["artifact_id"]
    assert second["matches"][0]["position"] != first["matches"][0]["position"]


@pytest.mark.asyncio
async def test_ranked_search_excludes_expired_and_falls_back_honestly(
    disposable_postgres, monkeypatch
):
    database = disposable_postgres
    monkeypatch.setattr(artifacts, "db", database)
    monkeypatch.setattr(session, "db", database)
    owner = await session.session_manager.create()
    stored = await artifacts.artifact_store.store(
        "tool:test",
        "# Expiring\n\nunique-marker-98765 appears only here.\n",
        session_id=owner.id,
        agent_id=owner.agent_id,
    )
    await database.execute(
        "UPDATE tool_artifacts SET expires_at = now() - interval '1 second' "
        "WHERE id = $1::text::uuid",
        stored["artifact_id"],
    )
    page = await artifacts.artifact_store.search_page(
        "unique-marker-98765",
        session_id=owner.id,
        agent_id=owner.agent_id,
        mode="auto",
    )
    assert page["matches"] == []
    assert page["mode"] == "literal"


@pytest.mark.asyncio
async def test_old_artifact_is_backfilled_lazily(disposable_postgres, monkeypatch):
    database = disposable_postgres
    monkeypatch.setattr(artifacts, "db", database)
    monkeypatch.setattr(session, "db", database)
    owner = await session.session_manager.create()
    content = "# Legacy Evidence\n\nancient-needle-31415 was recorded before chunks existed.\n"
    artifact_id = await database.fetchval(
        "INSERT INTO tool_artifacts "
        "(session_id, agent_id, kind, content, content_bytes, complete) "
        "VALUES ($1::text::uuid, $2, 'tool:legacy', $3, $4, TRUE) RETURNING id",
        str(owner.id),
        owner.agent_id,
        content,
        len(content.encode()),
    )
    before = await database.fetchval(
        "SELECT COUNT(*) FROM tool_artifact_chunks WHERE artifact_id = $1", artifact_id
    )
    assert before == 0
    page = await artifacts.artifact_store.search_page(
        "ancient needle recorded",
        session_id=owner.id,
        agent_id=owner.agent_id,
        mode="auto",
    )
    assert page["matches"]
    assert page["backfilled"] >= 1
    assert page["matches"][0]["artifact_id"] == str(artifact_id)


@pytest.mark.asyncio
async def test_chunk_migration_upgrades_an_old_database_and_is_idempotent(
    disposable_postgres,
):
    database = disposable_postgres
    await database.execute("DROP TABLE tool_artifact_chunks")
    await database.execute(
        "UPDATE schema_meta SET value = 'old' WHERE key = 'runtime_schema_version'"
    )
    await database.initialize_runtime_schema()
    await database.initialize_runtime_schema()
    assert await database.fetchval("SELECT to_regclass('tool_artifact_chunks')") is not None
    assert (
        await database.fetchval(
            "SELECT COUNT(*) FROM pg_indexes WHERE tablename = 'tool_artifact_chunks' "
            "AND indexname IN ('idx_tool_artifact_chunks_fts', "
            "'idx_tool_artifact_chunks_trgm')"
        )
        == 2
    )


def test_chunk_text_is_deterministic_for_the_same_content() -> None:
    content = "# A\n\ntext\n\n## B\n\nmore text\n"
    chunks = chunk_text(content)
    assert [chunk.heading_path for chunk in chunks] == [("A",), ("A", "B")]
    assert [chunk.kind for chunk in chunks] == ["markdown", "markdown"]
    assert "".join(chunk.content for chunk in chunks) == content
    assert chunk_text(content) == chunks
    assert chunk_text("") == []
