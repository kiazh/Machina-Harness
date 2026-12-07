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
