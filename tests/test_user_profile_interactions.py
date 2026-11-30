"""Focused tests for user profile interaction stats (F10)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from machina.memory.user_profile import UserProfile, UserProfileStore


def test_user_profile_record_interaction_updates_counts_and_topics() -> None:
    profile = UserProfile(
        id=uuid.uuid4(),
        user_id="alice",
        display_name="Alice",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    profile.record_interaction("python")
    profile.record_interaction("python")
    profile.record_interaction("rust")

    assert profile.interaction_count == 3
    assert profile.topics["python"] == 2
    assert profile.topics["rust"] == 1
    assert profile.last_topics[:2] == ["rust", "python"]


@pytest.mark.asyncio
async def test_user_profile_store_record_interaction_persists(
    disposable_postgres, monkeypatch
) -> None:
    monkeypatch.setattr("machina.memory.user_profile.db", disposable_postgres)
    monkeypatch.setattr(
        "machina.memory.user_profile._core_symbol", lambda *_args, **_kwargs: lambda *a, **k: None
    )

    store = UserProfileStore()
    profile = await store.create("alice", "Alice")
    assert profile is not None

    updated = await store.record_interaction(profile.id, topic="python")
    assert updated is not None
    assert updated.interaction_count == 1
    assert updated.topics.get("python") == 1
    assert updated.last_topics[0] == "python"

    again = await store.record_interaction(profile.id)
    assert again is not None
    assert again.interaction_count == 2
