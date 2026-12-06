import pytest

from machina.research import continuation_bench


@pytest.mark.asyncio
async def test_continuation_benchmark_reloads_a_compacted_goal(disposable_postgres, monkeypatch):
    for module in ("machina.core.context", "machina.core.session"):
        monkeypatch.setattr(f"{module}.db", disposable_postgres)

    report = await continuation_bench.evaluate_continuation()
    rows = report["compaction_survival"]
    goal = [row for row in rows if row["scenario"] == "explicit_goal"]

    assert report["answer_mode"] == "prompt_inspection"
    assert report["cross_session_knowledge_update"] is None
    assert [row["compacted"] for row in goal] == [False, True, True]
    assert [row["native_history_visible"] for row in goal] == [True, False, False]
    assert all(row["expected_visible"] for row in goal)
    assert all(row["prompt_text_tokens"] <= report["context_budget"] for row in goal)
    assert goal[1]["prompt_text_tokens"] == goal[2]["prompt_text_tokens"]
