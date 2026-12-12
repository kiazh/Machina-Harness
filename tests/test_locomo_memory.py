"""Pure helpers for the LoCoMo memory replay benchmark."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from machina.research.locomo import (
    Conversation,
    DialogueTurn,
    Question,
    load_locomo,
)
from machina.research.locomo_memory import (
    _parse_judge,
    _select_questions,
    _session_groups,
    format_session,
)


def _turn(dia_id: str, text: str, session: str = "session_1", date: str = "May 7, 2023"):
    return DialogueTurn(dia_id, "Caroline", text, date, session)


def test_format_session_keeps_date_speaker_and_dialogue_id() -> None:
    text = format_session([_turn("D1:1", "I went to the support group.")], "May 7, 2023")

    assert text.startswith("[Recorded date: May 7, 2023]")
    assert "Caroline [D1:1]: I went to the support group." in text


def test_session_groups_keep_session_boundaries() -> None:
    groups = _session_groups(
        [
            _turn("D1:1", "one", "session_1"),
            _turn("D1:2", "two", "session_1"),
            _turn("D2:1", "three", "session_2"),
        ]
    )

    assert [key for key, _ in groups] == ["session_1", "session_2"]
    assert [len(turns) for _, turns in groups] == [2, 1]


def test_question_selection_excludes_adversarial_and_balances_categories() -> None:
    conversation = Conversation(
        (_turn("D1:1", "evidence"),),
        (
            Question("q1", ("D1:1",), 1, "a"),
            Question("q2", ("D1:1",), 2, "b"),
            Question("q3", (), 3, "c"),
            Question("q4", ("D1:1",), 5, "d"),
        ),
    )

    selected = _select_questions(
        [conversation],
        max_questions=2,
        require_evidence=True,
    )

    assert [question.text for _, question in selected] == ["q1", "q2"]
    assert all(question.category != 5 for _, question in selected)


def test_judge_parser_accepts_json_markdown_and_plain_text() -> None:
    assert _parse_judge('{"label": "CORRECT"}') == "CORRECT"
    assert _parse_judge('```json\n{"label": "WRONG"}\n```') == "WRONG"
    assert _parse_judge("Reasoning... CORRECT") == "CORRECT"
    assert _parse_judge("neither label") is None


@pytest.mark.asyncio
async def test_lexical_baseline_uses_same_answer_prompt_and_judge(monkeypatch) -> None:
    from types import SimpleNamespace

    from machina.research.locomo_memory import evaluate_lexical_answers

    captured: list[str] = []

    class FakeProvider:
        async def complete(self, messages, **kwargs):
            captured.append(messages[0]["content"])
            return SimpleNamespace(content="The support group")

    conversation = Conversation(
        (
            DialogueTurn(
                "D1:1",
                "Caroline",
                "I went to the support group.",
                "May 7, 2023",
                "session_1",
            ),
        ),
        (Question("Where did Caroline go?", ("D1:1",), 4, "The support group"),),
    )

    metrics = await evaluate_lexical_answers(
        [conversation],
        FakeProvider(),
        k=1,
        concurrency=1,
    )

    assert metrics.questions == 1
    assert metrics.mean_f1 == 1.0
    assert metrics.scores[0]["evidence_tokens"] > 0
    assert "timestamped factual memories" in captured[0]


@pytest.mark.asyncio
async def test_lexical_baseline_reuses_prior_scores_without_model_calls() -> None:
    from machina.research.locomo_memory import evaluate_lexical_answers

    class ExplodingProvider:
        async def complete(self, *args, **kwargs):
            raise AssertionError("cached score should not call the provider")

    conversation = Conversation(
        (
            DialogueTurn(
                "D1:1",
                "Caroline",
                "I went to the support group.",
                "May 7, 2023",
                "session_1",
            ),
        ),
        (Question("Where did Caroline go?", ("D1:1",), 4, "The support group"),),
    )
    cached = {
        "question": "Where did Caroline go?",
        "category": 4,
        "gold_answer": "The support group",
        "prediction": "The support group",
        "f1": 1.0,
        "exact_match": True,
        "judge_label": "CORRECT",
        "evidence_tokens": 10,
        "evidence_chars": 40,
        "retrieval_ms": 1.0,
    }

    metrics = await evaluate_lexical_answers(
        [conversation],
        ExplodingProvider(),
        k=1,
        concurrency=1,
        prior_scores=[cached],
    )

    assert metrics.mean_f1 == 1.0
    assert metrics.judge_accuracy == 1.0
    assert metrics.scores == [cached]


@pytest.mark.asyncio
async def test_lexical_baseline_checkpoints_each_completed_question() -> None:
    from types import SimpleNamespace

    from machina.research.locomo_memory import evaluate_lexical_answers

    class FakeProvider:
        async def complete(self, messages, **kwargs):
            return SimpleNamespace(content="The support group")

    conversation = Conversation(
        (
            DialogueTurn(
                "D1:1",
                "Caroline",
                "I went to the support group.",
                "May 7, 2023",
                "session_1",
            ),
        ),
        (Question("Where did Caroline go?", ("D1:1",), 4, "The support group"),),
    )
    seen: list[dict] = []

    await evaluate_lexical_answers(
        [conversation],
        FakeProvider(),
        k=1,
        concurrency=1,
        checkpoint=seen.append,
    )

    assert len(seen) == 1
    assert seen[0]["question"] == "Where did Caroline go?"
    assert seen[0]["f1"] == 1.0


def test_memory_index_state_round_trips_for_resume() -> None:
    import uuid

    from machina.research.locomo_memory import MemoryIndex

    session_id = uuid.uuid4()
    index = MemoryIndex(
        variant="new",
        agent_ids={0: "agent-0"},
        session_ids=[session_id],
        dialogue_sessions={(0, "D1:1"): session_id},
        fact_counts={0: 3},
        total_facts=3,
        date_facts=1,
        attributed_facts=2,
        examples=["Caroline attended the support group."],
        empty_sessions=1,
        extraction_provider="copilot",
        extraction_model="gpt-4.1-2025-04-14",
        ingestion="session",
        config_fingerprint="abc123",
        fact_turns={"fact-1": "D1:1", "fact-2": "D1:2", "fact-3": "D1:3"},
    )

    restored = MemoryIndex.from_state(json.loads(json.dumps(index.to_state())))

    assert restored == index
    assert restored.to_dict()["extraction_model"] == "gpt-4.1-2025-04-14"
    assert restored.to_dict()["turn_mapping_coverage"] == 1.0


def test_load_locomo_retains_session_key_and_recorded_date(tmp_path: Path) -> None:
    dataset = [
        {
            "conversation": {
                "speaker_a": "Caroline",
                "speaker_b": "Melanie",
                "session_1_date_time": "May 7, 2023",
                "session_1": [
                    {
                        "dia_id": "D1:1",
                        "speaker": "Caroline",
                        "text": "I went to the support group.",
                    }
                ],
            },
            "qa": [
                {
                    "question": "Where did Caroline go?",
                    "answer": "The support group",
                    "evidence": ["D1:1"],
                    "category": 4,
                }
            ],
        }
    ]
    path = tmp_path / "locomo.json"
    path.write_text(json.dumps(dataset), encoding="utf-8")

    conversations = load_locomo(path)

    assert conversations[0].turns[0].session_key == "session_1"
    assert conversations[0].turns[0].recorded_at == "May 7, 2023"


def test_retriever_rejects_unknown_fusion_mode() -> None:
    from machina.memory.retriever import MemoryRetriever

    with pytest.raises(ValueError):
        MemoryRetriever(fusion_mode="bogus")


def _conversation(categories: list[int]) -> Conversation:
    questions = tuple(
        Question(f"Question {index}", ("D1:1",), category, "answer")
        for index, category in enumerate(categories)
    )
    return Conversation((_turn("D1:1", "I went to the support group."),), questions)


def test_question_selection_stratifies_conversations_and_categories() -> None:
    conversations = [
        _conversation([1, 2, 3, 4] * 5),
        _conversation([1, 3, 4] * 5),
    ]

    selected = _select_questions(conversations, max_questions=16, require_evidence=False)

    counts: dict[int, int] = {}
    for conversation_index, _ in selected:
        counts[conversation_index] = counts.get(conversation_index, 0) + 1
    assert counts == {0: 8, 1: 8}
    categories = [question.category for _, question in selected]
    assert set(categories) == {1, 2, 3, 4}
    # Category 2 exists only in conversation 0, so it is sampled but cannot
    # force the other categories to disappear.
    assert categories.count(2) >= 1


def test_question_selection_balances_categories_when_available() -> None:
    conversations = [
        _conversation([1, 2, 3, 4] * 3),
        _conversation([1, 2, 3, 4] * 3),
    ]

    selected = _select_questions(conversations, max_questions=16, require_evidence=False)

    categories = [question.category for _, question in selected]
    assert categories.count(1) == 4
    assert categories.count(2) == 4
    assert categories.count(3) == 4
    assert categories.count(4) == 4


def test_locomo_date_parser_handles_time_and_month_first_forms() -> None:
    from datetime import UTC, datetime

    from machina.research.locomo_memory import _parse_locomo_date

    assert _parse_locomo_date("10:04 am on 19 June, 2023") == datetime(2023, 6, 19, tzinfo=UTC)
    assert _parse_locomo_date("May 7, 2023") == datetime(2023, 5, 7, tzinfo=UTC)
    assert _parse_locomo_date("February 2023") == datetime(2023, 2, 1, tzinfo=UTC)
    assert _parse_locomo_date("unknown") is None


def test_best_dialogue_turn_maps_fact_content_to_a_turn() -> None:
    from machina.research.locomo_memory import _best_dialogue_turn

    turns = [
        _turn("D1:1", "I adopted a puppy named Biscuit."),
        _turn("D1:2", "I started a new job at the bakery."),
    ]

    dia_id, score = _best_dialogue_turn("Caroline adopted a puppy named Biscuit.", turns)

    assert dia_id == "D1:1"
    assert score > 0.5


def test_lexical_evidence_token_cap_drops_whole_turns() -> None:
    from machina.research.locomo_memory import _fit_evidence_to_tokens

    lines = [
        "Caroline: " + ("detail " * 40),
        "Caroline: short second turn",
    ]

    kept = _fit_evidence_to_tokens(lines, 20)

    assert len(kept) == 1
    assert kept[0].endswith("…")
    assert "short second turn" not in kept[0]


@pytest.mark.asyncio
async def test_session_ingestion_adds_chunks_before_dating_them(monkeypatch) -> None:
    import uuid
    from types import SimpleNamespace

    import machina.core.context as context_module
    import machina.core.session as session_module
    import machina.db.connection as db_module
    import machina.memory.consolidator as consolidator_module
    from machina.research.locomo_memory import build_memory_index

    events: list[tuple[str, object]] = []
    session_id = uuid.uuid4()

    class FakeContext:
        async def add_chunks_batch(self, chunks):
            events.append(("chunks", chunks))

    class FakeConsolidator:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def consolidate_session(self, session_id, agent_id):
            return SimpleNamespace(status="empty", entries=[], checkpoint=None)

    async def fake_create(**kwargs):
        return SimpleNamespace(id=session_id)

    async def fake_connect():
        return None

    async def fake_execute(sql, *args):
        events.append(("sql", sql))
        return "OK"

    monkeypatch.setattr(context_module, "context_manager", FakeContext())
    monkeypatch.setattr(session_module.session_manager, "create", fake_create)
    monkeypatch.setattr(db_module.db, "connect", fake_connect)
    monkeypatch.setattr(db_module.db, "execute", fake_execute)
    monkeypatch.setattr(consolidator_module, "MemoryConsolidator", FakeConsolidator)

    await build_memory_index(
        [_conversation([1])],
        object(),
        variant="new",
        prefix="test-session-ingestion",
        ingestion="session",
        config_fingerprint="test",
        concurrency=1,
    )

    kinds = [kind for kind, _ in events]
    chunk_index = kinds.index("chunks")
    chunk_payload = next(payload for kind, payload in events if kind == "chunks")
    context_update_index = next(
        index
        for index, (kind, payload) in enumerate(events)
        if kind == "sql" and "UPDATE context_chunks" in str(payload)
    )

    assert chunk_index < context_update_index
    assert chunk_payload[0]["payload"]["speaker"] == "Caroline"


def test_index_fingerprint_covers_slice_and_ingestion(tmp_path: Path) -> None:
    from machina.research.locomo_memory import _index_fingerprint

    dataset = tmp_path / "locomo.json"
    dataset.write_text("[]", encoding="utf-8")
    conversations = [_conversation([1, 2])]

    def fingerprint(ingestion: str = "session", selected=conversations) -> str:
        return _index_fingerprint(
            str(dataset),
            selected,
            variant="new",
            sessions=None,
            extraction_prompt=None,
            ingestion=ingestion,
        )

    baseline = fingerprint()

    assert fingerprint() == baseline
    assert fingerprint(ingestion="text") != baseline
    assert fingerprint(selected=[]) != baseline


def test_judge_parse_failures_are_not_removed_from_the_denominator() -> None:
    from machina.research.locomo_memory import _answer_metrics

    scores = [
        {
            "question": "q1",
            "category": 1,
            "gold_answer": "a",
            "prediction": "a",
            "f1": 1.0,
            "exact_match": True,
            "judge_label": "CORRECT",
            "evidence_tokens": 10,
            "evidence_chars": 40,
            "retrieval_ms": 1.0,
        },
        {
            "question": "q2",
            "category": 1,
            "gold_answer": "b",
            "prediction": "b",
            "f1": 1.0,
            "exact_match": True,
            "judge_label": None,
            "evidence_tokens": 10,
            "evidence_chars": 40,
            "retrieval_ms": 1.0,
        },
    ]

    metrics = _answer_metrics(scores, judge=True, wall_ms=1.0)

    assert metrics.judge_accuracy == 0.5
    assert metrics.judge_accuracy_parsed == 1.0
    assert metrics.judge_parse_failures == 1
    assert metrics.judge_coverage == 0.5


@pytest.mark.asyncio
async def test_judge_answer_treats_blank_as_wrong_without_a_model_call() -> None:
    from machina.research.locomo_memory import judge_answer

    class _FailIfCalled:
        calls = 0

        async def complete(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("blank answers must not reach the judge model")

    judge = _FailIfCalled()
    label, raw, usage, elapsed = await judge_answer(judge, "q", "gold", "   \n")

    assert label == "WRONG"
    assert raw == ""
    assert usage == {}
    assert elapsed == 0.0
    assert judge.calls == 0


@pytest.mark.asyncio
async def test_judge_answer_parses_a_nonblank_judgement() -> None:
    from types import SimpleNamespace

    from machina.research.locomo_memory import judge_answer

    class _Judge:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete(self, messages, **kwargs):
            self.prompts.append(messages[0]["content"])
            return SimpleNamespace(content='{"label": "CORRECT"}')

    judge = _Judge()
    label, raw, usage, _ = await judge_answer(judge, "q", "gold", "an answer")

    assert label == "CORRECT"
    assert usage == {}
    assert raw == '{"label": "CORRECT"}'
    assert "Strict rules" in judge.prompts[0]
    assert "blank" in judge.prompts[0]


def test_answer_prompt_arms_are_explicit() -> None:
    from machina.research.locomo_memory import ANSWER_PROMPTS, answer_prompt_template

    assert set(ANSWER_PROMPTS) == {"memori", "concise", "evidence_first", "adaptive"}
    for name in ANSWER_PROMPTS:
        assert "{memories}" in answer_prompt_template(name)
        assert "{question}" in answer_prompt_template(name)
    with pytest.raises(ValueError, match="unknown answer prompt"):
        answer_prompt_template("missing")


@pytest.mark.asyncio
async def test_complete_timed_hard_caps_a_stalled_call() -> None:
    import asyncio

    from machina.research.locomo_memory import _complete_timed

    class _Stalled:
        async def complete(self, *args, **kwargs):
            await asyncio.sleep(30)

    with pytest.raises(asyncio.TimeoutError):
        await _complete_timed(_Stalled(), "prompt", timeout=0.01, retries=1)
