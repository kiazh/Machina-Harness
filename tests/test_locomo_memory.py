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
    )

    restored = MemoryIndex.from_state(json.loads(json.dumps(index.to_state())))

    assert restored == index
    assert restored.to_dict()["extraction_model"] == "gpt-4.1-2025-04-14"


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
