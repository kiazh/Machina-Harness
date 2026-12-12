"""Deterministic query-conditioned memory digest tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from machina.memory.digest import build_memory_digest, query_needs_dates, select_diverse
from machina.memory.models import MemoryEntry, RetrievedMemory
from machina.memory.retriever import MemoryRetriever


def _memory(
    content: str,
    *,
    score: float,
    category: str = "fact",
    importance: float = 0.5,
    created_at: datetime | None = None,
    session_id: uuid.UUID | None = None,
) -> RetrievedMemory:
    return RetrievedMemory(
        memory=MemoryEntry(
            id=uuid.uuid5(uuid.NAMESPACE_URL, content),
            session_id=session_id,
            agent_id="agent",
            content=content,
            category=category,
            importance=importance,
            created_at=created_at or datetime.now(UTC),
        ),
        score=score,
    )


def test_digest_collapses_duplicates_and_keeps_complementary_facts() -> None:
    memories = [
        _memory("User likes a high-protein breakfast.", score=0.95, category="preference"),
        _memory("User likes a high-protein breakfast.", score=0.94, category="preference"),
        _memory("User has a family history of type 2 diabetes.", score=0.82),
        _memory("User prefers Greek yogurt with chia seeds.", score=0.78, category="preference"),
        _memory("The weather is warm today.", score=0.30),
    ]

    digest = build_memory_digest(
        memories,
        "What breakfast fits my health history and preferences?",
        max_items=3,
        max_chars=700,
    )

    text = digest.text.lower()
    assert "diabetes" in text
    assert "greek yogurt" in text
    assert text.count("high-protein breakfast") == 1
    assert len(digest.selected) == 3
    assert digest.omitted >= 1
    assert digest.char_count == len(digest.text)


def test_digest_respects_character_budget_and_is_deterministic() -> None:
    memories = [
        _memory(f"Fact number {index}: " + ("detail " * 80), score=1.0 - index * 0.01)
        for index in range(10)
    ]

    first = build_memory_digest(memories, "facts", max_items=8, max_chars=500)
    second = build_memory_digest(memories, "facts", max_items=8, max_chars=500)

    assert first.text == second.text
    assert first.char_count <= 500
    assert len(first.selected) >= 1


def test_empty_or_disabled_digest_returns_empty_view() -> None:
    digest = build_memory_digest([], "anything")
    assert digest.text == ""
    assert digest.selected == ()
    assert digest.omitted == 0

    memory = _memory("A fact", score=1.0)
    tiny = build_memory_digest([memory], "anything", max_chars=100)
    assert tiny.text
    assert len(tiny.text) <= 100


def test_select_diverse_prefers_a_new_fact_over_a_near_duplicate() -> None:
    memories = [
        _memory("The deployment uses PostgreSQL with pgvector.", score=1.0),
        _memory("The database deployment uses PostgreSQL with pgvector.", score=0.99),
        _memory("The API is written in Python and FastAPI.", score=0.70),
    ]

    selected = select_diverse(
        memories,
        "Which database and API stack do we use?",
        max_items=2,
        max_chars=500,
    )

    contents = " ".join(item.memory.content.lower() for item in selected)
    assert "pgvector" in contents
    assert "fastapi" in contents


@pytest.mark.asyncio
async def test_retriever_digest_overfetches_then_builds_digest(monkeypatch) -> None:
    retriever = MemoryRetriever()
    candidates = [
        _memory("The project uses PostgreSQL.", score=0.9),
        _memory("The project uses Redis for caching.", score=0.7),
    ]
    seen: dict[str, object] = {}

    async def fake_retrieve(**kwargs):
        seen.update(kwargs)
        return candidates

    monkeypatch.setattr(retriever, "retrieve", fake_retrieve)

    digest = await retriever.retrieve_digest(
        "What database and cache does the project use?",
        max_items=2,
        max_chars=500,
        candidate_limit=12,
    )

    assert seen["limit"] == 12  # explicit candidate_limit wins over top_k=5
    assert "PostgreSQL" in digest.text
    assert "Redis" in digest.text


@pytest.mark.asyncio
async def test_retriever_adaptive_dates_follows_the_query(monkeypatch) -> None:
    retriever = MemoryRetriever()
    candidates = [
        _memory(
            "The project moved to PostgreSQL.",
            score=0.9,
            created_at=datetime(2023, 5, 1, tzinfo=UTC),
        )
    ]

    async def fake_retrieve(**kwargs):
        return candidates

    monkeypatch.setattr(retriever, "retrieve", fake_retrieve)

    static = await retriever.retrieve_digest(
        "What database does the project use?",
        max_items=1,
        adaptive_dates=True,
    )
    temporal = await retriever.retrieve_digest(
        "When did the project move to PostgreSQL?",
        max_items=1,
        adaptive_dates=True,
    )
    always = await retriever.retrieve_digest(
        "What database does the project use?",
        max_items=1,
    )

    assert "2023-05-01" not in static.text
    assert "2023-05-01" in temporal.text
    assert "2023-05-01" in always.text


def test_hybrid_rank_fusion_rewards_agreement_across_score_scales() -> None:
    retriever = MemoryRetriever()
    dense_only = _memory("A different deployment uses SQLite.", score=1).memory
    shared = _memory("The application deploys PostgreSQL on staging.", score=1).memory
    sparse_only = _memory("Staging was rebuilt on Friday.", score=1).memory

    results = retriever._merge_results(
        [(dense_only, 0.99), (shared, 0.32)],
        [(shared, 0.08), (sparse_only, 0.07)],
    )

    assert results[0].memory.id == shared.id
    assert results[0].source == "hybrid"
    assert retriever._merge_results([], [(shared, 0.5)])[0].score == pytest.approx(0.15)


def test_digest_renders_recorded_dates_and_can_omit_them() -> None:
    memory = _memory("Maria got a tattoo in 2021.", score=1.0)
    object.__setattr__(memory.memory, "created_at", datetime(2023, 6, 19, tzinfo=UTC))

    dated = build_memory_digest([memory], "When did Maria get a tattoo?")
    undated = build_memory_digest(
        [memory],
        "When did Maria get a tattoo?",
        include_dates=False,
    )

    assert "2023-06-19" in dated.text
    assert "2023-06-19" not in undated.text
    assert dated.candidates == (memory,)


def test_topk_keeps_near_duplicate_list_items_that_mmr_drops() -> None:
    memories = [
        _memory("Maria visited Paris and London.", score=1.0),
        _memory("Maria visited Paris and London and Rome.", score=0.99),
        _memory("Maria prefers window seats.", score=0.60),
    ]

    topk = select_diverse(
        memories,
        "Which cities did Maria visit?",
        max_items=2,
        max_chars=500,
        selection="topk",
    )
    mmr = select_diverse(
        memories,
        "Which cities did Maria visit?",
        max_items=2,
        max_chars=500,
        diversity=0.9,
    )

    topk_text = " ".join(item.memory.content for item in topk)
    mmr_text = " ".join(item.memory.content for item in mmr)
    assert "London" in topk_text
    assert "window seats" not in topk_text
    assert "window seats" in mmr_text


def test_digest_drops_whole_facts_instead_of_cutting_the_last_line() -> None:
    memories = [
        _memory(f"Fact number {index} is short and complete.", score=1.0 - index * 0.01)
        for index in range(6)
    ]

    digest = build_memory_digest(memories, "facts", max_items=6, max_chars=125)

    fact_lines = [line for line in digest.text.splitlines() if line.startswith("- ")]
    assert fact_lines
    for line in fact_lines:
        assert line.endswith(".")
    assert "…" not in digest.text


@pytest.mark.parametrize(
    "query",
    [
        "When did Jon lose his job?",
        "How long did it take for Jon to open his studio?",
        "What did Jon do in 2022?",
        "What happened before the move?",
        "Which month did Gina visit?",
        "How many years has Jon worked there?",
        "What did they do last week?",
    ],
)
def test_query_needs_dates_detects_temporal_cues(query: str) -> None:
    assert query_needs_dates(query)


@pytest.mark.parametrize(
    "query",
    [
        "What did Jon study?",
        "Who is Gina's friend?",
        "What does Jon prefer for breakfast?",
        "What kind of volunteering have John and Maria both done?",
        "Would John be open to moving to another country?",
    ],
)
def test_query_needs_dates_leaves_static_questions_alone(query: str) -> None:
    assert not query_needs_dates(query)


def test_session_penalty_keeps_a_second_session_in_the_digest() -> None:
    session_a = uuid.uuid5(uuid.NAMESPACE_URL, "session-a")
    session_b = uuid.uuid5(uuid.NAMESPACE_URL, "session-b")
    memories = [
        _memory("PostgreSQL stores the ledger.", score=1.0, session_id=session_a),
        _memory("Redis caches sessions.", score=0.9, session_id=session_a),
        _memory("Python serves the API.", score=0.85, session_id=session_b),
    ]

    without = select_diverse(memories, "project", max_items=2, max_chars=500)
    with_penalty = select_diverse(
        memories, "project", max_items=2, max_chars=500, session_penalty=0.05
    )

    assert {item.memory.session_id for item in without} == {session_a}
    assert {item.memory.session_id for item in with_penalty} == {session_a, session_b}


@pytest.mark.asyncio
async def test_retrieve_digest_can_skip_access_updates(monkeypatch) -> None:
    retriever = MemoryRetriever()
    candidates = [_memory("The project uses PostgreSQL.", score=0.9)]
    seen: dict[str, object] = {}

    async def fake_retrieve(**kwargs):
        seen.update(kwargs)
        return candidates

    monkeypatch.setattr(retriever, "retrieve", fake_retrieve)

    await retriever.retrieve_digest("database", update_access=False)

    assert seen["update_access"] is False
