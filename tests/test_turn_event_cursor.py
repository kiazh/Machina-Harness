"""Per-session event sequences are allocated atomically from a cursor row."""

from __future__ import annotations

import asyncio

import pytest


@pytest.mark.asyncio
async def test_event_sequences_are_contiguous_and_cursor_stays_ahead(
    disposable_postgres, monkeypatch
):
    from machina.core import turn_events

    monkeypatch.setattr(turn_events, "db", disposable_postgres)
    sid = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )

    seqs = [
        await turn_events.append(str(sid), "turn-1", "text", {"type": "text", "content": str(i)})
        for i in range(3)
    ]

    assert seqs == [1, 2, 3]
    next_seq = await disposable_postgres.fetchval(
        "SELECT next_seq FROM turn_event_cursors WHERE session_id = $1", sid
    )
    assert next_seq == 4


@pytest.mark.asyncio
async def test_concurrent_appends_do_not_duplicate_sequences(disposable_postgres, monkeypatch):
    from machina.core import turn_events

    monkeypatch.setattr(turn_events, "db", disposable_postgres)
    sid = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )

    seqs = await asyncio.gather(
        *[
            turn_events.append(str(sid), "turn-1", "text", {"type": "text", "content": str(i)})
            for i in range(20)
        ]
    )

    assert sorted(seqs) == list(range(1, 21))


@pytest.mark.asyncio
async def test_missing_or_behind_cursor_recovers_above_existing_events(
    disposable_postgres, monkeypatch
):
    from machina.core import turn_events

    monkeypatch.setattr(turn_events, "db", disposable_postgres)
    sid = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await disposable_postgres.execute(
        "INSERT INTO turn_events (session_id, seq, turn_id, type) VALUES ($1, 10, 'old', 'text')",
        sid,
    )

    # Missing cursor: the allocator must resume above the existing event.
    seq = await turn_events.append(str(sid), "turn-2", "text", {"type": "text"})
    assert seq == 11

    # Behind cursor: a mixed-version writer moved events past the cursor.
    await disposable_postgres.execute(
        "UPDATE turn_event_cursors SET next_seq = 2 WHERE session_id = $1", sid
    )
    seq = await turn_events.append(str(sid), "turn-3", "text", {"type": "text"})
    assert seq == 12

    rows = await disposable_postgres.fetch(
        "SELECT seq FROM turn_events WHERE session_id = $1 ORDER BY seq", sid
    )
    assert [row["seq"] for row in rows] == [10, 11, 12]
