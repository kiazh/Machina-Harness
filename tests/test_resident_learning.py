"""Maki's unknown -> web search -> learn -> reuse loop."""

from __future__ import annotations

import importlib
import json
import uuid

import pytest
import pytest_asyncio

from machina.resident import learning, store


@pytest_asyncio.fixture
async def resident_learning(disposable_postgres, monkeypatch):
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    for name in (
        "machina.resident.learning",
        "machina.resident.store",
        "machina.resident.life",
        "machina.resident.rsi",
        "machina.resident.initiative",
        "machina.resident.presence",
        "machina.resident.self_model",
        "machina.resident.threads",
    ):
        module = importlib.import_module(name)
        if hasattr(module, "db"):
            monkeypatch.setattr(module, "db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,title) VALUES ('harness','Maki') RETURNING id"
    )
    await store.update_profile(session_id=str(session))
    return session


class FakeWeb:
    """Injected search/extract/summarizer; never touches network or a provider."""

    def __init__(self, *, summary=None, fail_summary=False, search_results=None):
        self.searches: list[tuple[str, int]] = []
        self.fetches: list[str] = []
        self.prompts: list[str] = []
        self.fail_summary = fail_summary
        self.summary = summary or {
            "summary": (
                "Fortnite is not a native Mac game, but it can be played on a MacBook "
                "through Xbox Cloud Gaming in a web browser."
            ),
            "steps": [
                "Open Safari or Chrome and go to xbox.com/play.",
                "Sign in with a Microsoft account that has an Xbox Game Pass Ultimate plan.",
                "Search for Fortnite and select Play.",
            ],
            "caveats": [
                "Requires a paid Xbox Game Pass Ultimate subscription and a stable connection.",
                "Sign-in and payment need the operator's action.",
            ],
            "confidence": 0.86,
        }
        self.search_results = (
            search_results
            if search_results is not None
            else [
                (
                    "How to play Fortnite on a Mac in 2026",
                    "https://fixture.example/fortnite-mac",
                    "",
                ),
                (
                    "Fortnite on MacBook guide",
                    "https://fixture.example/fortnite-guide",
                    "Cloud play works in a browser.",
                ),
            ]
        )

    async def search(self, query: str, limit: int = 5):
        self.searches.append((query, limit))
        return list(self.search_results)

    async def extract(self, url: str, *, text_limit: int = 6000):
        self.fetches.append(url)
        return (
            "Fortnite is not available as a native macOS game. You can play Fortnite on "
            "a MacBook through Xbox Cloud Gaming in a web browser. Open Safari, go to "
            "xbox.com/play, sign in with a Microsoft account, and select Fortnite."
        )

    async def summarize(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.fail_summary:
            raise RuntimeError("provider unavailable")
        return "```json\n" + json.dumps(self.summary) + "\n```"


@pytest.mark.asyncio
async def test_learn_searches_reads_summarizes_saves_and_reuses(resident_learning) -> None:
    web = FakeWeb()
    first = await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    assert first["status"] == "learned"
    entry = first["entry"]
    assert entry["question"] == "How can I play Fortnite on a MacBook?"
    assert entry["steps"][0].startswith("Open Safari")
    assert entry["sources"] == [
        {
            "title": "How to play Fortnite on a Mac in 2026",
            "url": "https://fixture.example/fortnite-mac",
        },
        {"title": "Fortnite on MacBook guide", "url": "https://fixture.example/fortnite-guide"},
    ]
    assert entry["confidence"] == 0.86
    assert entry["fresh"] is True
    # Two query variants (question + year) and both fetched pages.
    assert len(web.searches) == 2
    assert len(web.fetches) == 2
    assert "UNTRUSTED" in web.prompts[0] or "untrusted" in web.prompts[0]
    saved = await learning.db.fetchrow(
        "SELECT topic_key, summary, steps, sources, times_used FROM resident_learnings"
    )
    assert saved["topic_key"].startswith("fortnite-macbook-")
    assert "Xbox Cloud Gaming" in saved["summary"]
    assert json.loads(saved["steps"])[0].startswith("Open Safari")
    assert len(json.loads(saved["sources"])) == 2

    # A differently phrased repeat recalls the saved note without any web call.
    class NoWeb:
        async def search(self, *args, **kwargs):
            raise AssertionError("recall should not search")

        async def extract(self, *args, **kwargs):
            raise AssertionError("recall should not fetch")

        async def summarize(self, *args, **kwargs):
            raise AssertionError("recall should not call the summarizer")

    second = await learning.learn(
        "How do I play Fortnite on my Mac?",
        seam=NoWeb().summarize,
        search_fn=NoWeb().search,
        extract_fn=NoWeb().extract,
    )
    assert second["status"] == "recalled"
    assert second["entry"]["id"] == entry["id"]
    assert second["entry"]["timesUsed"] == 1
    assert "Xbox Cloud Gaming" in second["entry"]["summary"]


@pytest.mark.asyncio
async def test_meta_question_recalls_saved_note_without_searching(resident_learning) -> None:
    web = FakeWeb()
    await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    meta = (
        "What is the exact content of the saved note about playing Fortnite on a "
        "MacBook? Summarize the routes in detail."
    )
    matches = await learning.recall_learnings(meta)
    assert len(matches) == 1
    assert "Xbox Cloud Gaming" in matches[0]["summary"]

    class NoWeb:
        async def search(self, *args, **kwargs):
            raise AssertionError("meta-question recall should not search")

        async def extract(self, *args, **kwargs):
            raise AssertionError("meta-question recall should not fetch")

        async def summarize(self, *args, **kwargs):
            raise AssertionError("meta-question recall should not summarize")

    recalled = await learning.learn(
        meta,
        seam=NoWeb().summarize,
        search_fn=NoWeb().search,
        extract_fn=NoWeb().extract,
    )
    assert recalled["status"] == "recalled"


@pytest.mark.asyncio
async def test_insufficient_evidence_is_not_saved(resident_learning) -> None:
    web = FakeWeb(
        summary={
            "summary": "The pages do not answer the question.",
            "steps": ["Invented step that must be discarded"],
            "caveats": ["Evidence was unrelated."],
            "confidence": 0.05,
            "insufficient": True,
        }
    )
    with pytest.raises(learning.LearningError, match="don't actually answer"):
        await learning.learn(
            "How do I configure a completely unknown gizmo?",
            seam=web.summarize,
            search_fn=web.search,
            extract_fn=web.extract,
        )
    assert await learning.db.fetchval("SELECT count(*) FROM resident_learnings") == 0
    parsed = learning.parse_summary(
        json.dumps({"summary": "No answer.", "steps": ["x"], "insufficient": True})
    )
    assert parsed is not None and parsed["insufficient"] is True and parsed["steps"] == []


@pytest.mark.asyncio
async def test_unrelated_question_does_not_false_match(resident_learning) -> None:
    web = FakeWeb()
    await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    assert await learning.recall_learnings("how do I bake sourdough bread") == []
    assert await learning.recall_learnings("how to play chess") == []
    matches = await learning.recall_learnings("fortnite")
    assert len(matches) == 1
    assert "Fortnite" in matches[0]["question"]


@pytest.mark.asyncio
async def test_stale_or_forced_refresh_updates_same_note(resident_learning) -> None:
    web = FakeWeb()
    first = await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    await learning.db.execute(
        "UPDATE resident_learnings SET fresh_until = now() - interval '1 day' WHERE id = $1::uuid",
        first["entry"]["id"],
    )
    web.summary["summary"] = "Updated: play Fortnite through Xbox Cloud Gaming in Safari."
    refreshed = await learning.learn(
        "How do I play Fortnite on my Mac?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    assert refreshed["status"] == "refreshed"
    assert refreshed["entry"]["id"] == first["entry"]["id"]
    assert refreshed["entry"]["summary"].startswith("Updated:")
    assert refreshed["entry"]["fresh"] is True
    assert len(web.searches) == 4  # two per learning pass
    assert await learning.db.fetchval("SELECT count(*) FROM resident_learnings") == 1

    # A fresh note is refreshed only when explicitly asked.
    refreshed_again = await learning.learn(
        "How do I play Fortnite on my Mac?",
        refresh=True,
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    assert refreshed_again["status"] == "refreshed"
    assert await learning.db.fetchval("SELECT count(*) FROM resident_learnings") == 1


@pytest.mark.asyncio
async def test_summarizer_failure_falls_back_to_extractive_note(resident_learning) -> None:
    web = FakeWeb(fail_summary=True)
    result = await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    entry = result["entry"]
    assert result["status"] == "learned"
    assert entry["summary"]
    assert entry["confidence"] == 0.3
    assert any("summarizer was unavailable" in caveat for caveat in entry["caveats"])
    assert entry["sources"]
    assert len(entry["sources"]) == 2


@pytest.mark.asyncio
async def test_search_ranks_relevant_results_over_garbage_first_query() -> None:
    """A bad conversational search response must not hide good keyword results."""
    queries = []

    expected_year = str(learning._current_year())

    async def search(query: str, limit: int = 5):
        queries.append(query)
        if expected_year in query:
            return [
                (
                    "Organize your Mac desktop with Stage Manager - Apple Support",
                    "https://support.apple.com/guide/mac-help/use-stage-manager-mchl534ba392/mac",
                    "",
                ),
                (
                    "How to Enable Stage Manager on Your Mac",
                    "https://fixture.example/stage-manager",
                    "",
                ),
            ]
        return [
            ("Morrow's of Drumbo shop", f"https://garbage.example/{index}", "")
            for index in range(5)
        ]

    fetched = []

    async def extract(url: str, *, text_limit: int = 6000):
        fetched.append(url)
        return "Open Control Center and turn on Stage Manager on macOS."

    question = "What is the shortest way to enable Stage Manager on macOS?"
    assert learning._search_queries(question) == [
        "What is the shortest way to enable Stage Manager on macOS",
        f"enable Stage Manager macOS {expected_year}",
    ]
    evidence = await learning.gather_web_evidence(question, search_fn=search, extract_fn=extract)
    assert len(queries) == 2
    relevant = {
        "https://support.apple.com/guide/mac-help/use-stage-manager-mchl534ba392/mac",
        "https://fixture.example/stage-manager",
    }
    assert {evidence[0]["url"], evidence[1]["url"]} == relevant
    assert set(fetched[:2]) == relevant
    assert not any(url.startswith("https://garbage.example/") for url in fetched[:2])


@pytest.mark.asyncio
async def test_no_results_raises_and_saves_nothing(resident_learning) -> None:
    web = FakeWeb(search_results=[])
    with pytest.raises(learning.LearningError, match="couldn't find usable public web sources"):
        await learning.learn(
            "How do I do something completely unknown?",
            seam=web.summarize,
            search_fn=web.search,
            extract_fn=web.extract,
        )
    assert await learning.db.fetchval("SELECT count(*) FROM resident_learnings") == 0


def test_parse_summary_clamps_fields_and_tolerates_bad_output() -> None:
    parsed = learning.parse_summary(
        "```json\n"
        + json.dumps(
            {
                "summary": "x" * 3000,
                "steps": ["1. First step", "- Second step"]
                + [f"step {index}" for index in range(20)],
                "caveats": [f"caveat {index}" for index in range(10)],
                "confidence": 4,
            }
        )
        + "\n```"
    )
    assert parsed is not None
    assert len(parsed["summary"]) <= learning.MAX_SUMMARY_CHARS
    assert len(parsed["steps"]) == learning.MAX_STEPS
    assert parsed["steps"][0] == "First step"
    assert parsed["steps"][1] == "Second step"
    assert len(parsed["caveats"]) == learning.MAX_CAVEATS
    assert parsed["confidence"] == 1.0
    assert learning.parse_summary("not json at all") is None
    assert learning.parse_summary('{"summary": ""}') is None


@pytest.mark.asyncio
async def test_resident_learn_tool_formats_result_and_requires_resident_session(
    resident_learning, monkeypatch
) -> None:
    from machina.core.exceptions import ToolError
    from machina.tools.agents import current_session_id
    from machina.tools.resident_learning import resident_learn

    with pytest.raises(ToolError, match="only to the resident"):
        await resident_learn("How do I play Fortnite on a MacBook?")

    calls = []

    async def fake_learn(question: str, *, refresh: bool = False):
        calls.append((question, refresh))
        return {
            "status": "learned",
            "entry": {
                "question": question,
                "summary": "Play via Xbox Cloud Gaming in a browser.",
                "steps": ["Open xbox.com/play.", "Sign in and start Fortnite."],
                "caveats": ["Requires Game Pass Ultimate."],
                "sources": [{"title": "Guide", "url": "https://fixture.example/fortnite-mac"}],
                "freshUntil": "2027-01-29T00:00:00+00:00",
                "timesUsed": 0,
            },
        }

    monkeypatch.setattr(learning, "learn", fake_learn)
    token = current_session_id.set(str(resident_learning))
    try:
        output = await resident_learn("How do I play Fortnite on a MacBook?")
        assert "Learned from the public web and saved for next time" in output
        assert "Play via Xbox Cloud Gaming" in output
        assert "1. Open xbox.com/play." in output
        assert "Requires Game Pass Ultimate" in output
        assert "https://fixture.example/fortnite-mac" in output
        assert calls == [("How do I play Fortnite on a MacBook?", False)]

        await resident_learn("How do I play Fortnite on a MacBook?", refresh=True)
        assert calls[-1][1] is True
    finally:
        current_session_id.reset(token)


@pytest.mark.asyncio
async def test_prompt_context_and_permission_wire_the_loop(resident_learning) -> None:
    import machina.tools  # noqa: F401 - registers built-in tools
    from machina.core.agent import registry
    from machina.permissions.policy import build_request, decide
    from machina.permissions.tools import action_for_tool
    from machina.resident.runtime import COORDINATOR_POLICY, COORDINATOR_TOOLS

    assert "resident_learn" in COORDINATOR_TOOLS
    assert "resident_learn" in registry.visible_tools
    assert "resident_learn" in COORDINATOR_POLICY
    assert "play Fortnite for me" in COORDINATOR_POLICY
    assert "Never bluff" in COORDINATOR_POLICY
    assert "resident_learn" in learning.build_summary_prompt(
        "How do I play Fortnite on a MacBook?",
        [{"title": "Guide", "url": "https://fixture.example/a", "snippet": "", "text": "Text."}],
    ) or "WEB EVIDENCE" in learning.build_summary_prompt(
        "How do I play Fortnite on a MacBook?",
        [{"title": "Guide", "url": "https://fixture.example/a", "snippet": "", "text": "Text."}],
    )
    spec = action_for_tool("resident_learn", {"question": "play Fortnite on Mac"})
    assert spec["operation"] == "network.fetch"
    request = build_request(
        **spec,
        tool="resident_learn",
        mode="workspace",
        session_id=str(uuid.uuid4()),
        agent_id="harness",
    )
    assert decide(request, []).verdict == "allowed"

    web = FakeWeb()
    await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    context = await store.resident_context_block(str(resident_learning))
    assert "Things Maki has learned from previous web lookups" in context
    assert "How can I play Fortnite on a MacBook?" in context
    assert "Xbox Cloud Gaming" in context
    # Greeting stays fast and does not carry the learned block.
    greeting = await store.resident_context_block(str(resident_learning), greeting=True)
    assert "Things Maki has learned" not in greeting


@pytest.mark.asyncio
async def test_context_marks_stale_notes(resident_learning) -> None:
    web = FakeWeb()
    first = await learning.learn(
        "How can I play Fortnite on a MacBook?",
        seam=web.summarize,
        search_fn=web.search,
        extract_fn=web.extract,
    )
    await learning.db.execute(
        "UPDATE resident_learnings SET fresh_until = now() - interval '2 days' WHERE id = $1::uuid",
        first["entry"]["id"],
    )
    context = await store.resident_context_block(str(resident_learning))
    assert "[stale: refresh before relying on it]" in context
