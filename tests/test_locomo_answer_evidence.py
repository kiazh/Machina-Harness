from types import SimpleNamespace

import pytest

from machina.research.locomo import Conversation, DialogueTurn, Question, evaluate_answers


@pytest.mark.asyncio
async def test_answer_scoring_shows_retrieved_turns_instead_of_gold_evidence():
    prompts = []

    class Provider:
        async def complete(self, messages, **kwargs):
            prompts.append(messages[0]["content"])
            return SimpleNamespace(content="Wednesday")

    talks = Conversation(
        (
            DialogueTurn("D1:1", "Avery", "I moved the meeting to Wednesday.", "May 8"),
            DialogueTurn("D1:2", "Casey", "I bought a gold sofa.", "May 10"),
        ),
        (Question("When is the meeting?", ("D1:2",), answer="Wednesday"),),
    )

    result = await evaluate_answers(
        [talks], Provider(), ranked_evidence=[["D1:1"]], include_source_metadata=True
    )
    assert "[May 8 · Avery] I moved the meeting to Wednesday." in prompts[0]
    assert "gold sofa" not in prompts[0]
    assert result.mean_f1 == 1.0
    assert result.mean_evidence_tokens > 0

    await evaluate_answers([talks], Provider(), oracle_evidence=True)
    assert "gold sofa" in prompts[1]
