"""Follow-ups reuse only a child owned by the requesting main session."""

import uuid
from types import SimpleNamespace

import pytest

from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
from machina.core.config import config
from machina.core.models import Session
from machina.core.orchestrator import Orchestrator
from machina.core.session import session_manager


@pytest.mark.asyncio
async def test_followup_reuses_child_session_and_rejects_another_parent(monkeypatch):
    parent_id = uuid.uuid4()
    child = Session(
        id=uuid.uuid4(),
        agent_id="researcher",
        parent_session_id=parent_id,
        delegation_authority={"max_mode": "ask"},
    )

    async def get_agent(_name):
        return BUILTIN_AGENTS["researcher"]

    async def get_session(_session_id):
        return child

    async def mode(_session_id):
        return "ask"

    async def no_op(*_args, **_kwargs):
        return None

    class FakeAgent:
        async def run(self, session_id, _task, **_kwargs):
            assert session_id == child.id
            return SimpleNamespace(
                content="Found the answer",
                tokens_used=9,
                iterations=1,
                needs_approval=[],
                outcome="completed",
            )

    from machina.core import orchestrator as module
    from machina.core import session_mode

    monkeypatch.setattr(agent_registry, "get", get_agent)
    monkeypatch.setattr(session_manager, "get_fresh", get_session)
    monkeypatch.setattr(session_manager, "create", no_op)
    monkeypatch.setattr(session_mode, "resolve_effective_mode", mode)
    monkeypatch.setattr(module, "join_agent_background_tasks", no_op)
    monkeypatch.setattr(module.context_manager, "add_chunk", no_op)

    orchestrator = Orchestrator(agent_factory=lambda _definition: FakeAgent())
    monkeypatch.setattr(orchestrator, "_parent_context", no_op)
    monkeypatch.setattr(orchestrator, "_record_start", lambda *_args, **_kwargs: no_op())
    monkeypatch.setattr(orchestrator, "_record_status", no_op)
    monkeypatch.setattr(orchestrator, "_record_end", no_op)

    async def charged(*_args):
        return 9

    monkeypatch.setattr(orchestrator, "_settle_child_tokens", charged)
    result = await orchestrator.delegate(
        "researcher",
        "Check one more source",
        parent_session_id=parent_id,
        resume_session_id=child.id,
    )
    assert result.session_id == child.id
    assert result.response == "Found the answer"

    with pytest.raises(ValueError, match="not this parent's delegated agent"):
        await orchestrator.delegate(
            "researcher",
            "Unauthorized follow-up",
            parent_session_id=uuid.uuid4(),
            resume_session_id=child.id,
        )


@pytest.mark.asyncio
async def test_fresh_child_inherits_the_parent_provider_route(monkeypatch):
    parent_id = uuid.uuid4()
    parent = Session(
        id=parent_id,
        agent_id="harness",
        provider="kiro",
        model="claude-opus-4.7",
        goal="Ship the release",
    )
    created: dict = {}

    async def get_agent(_name):
        return BUILTIN_AGENTS["researcher"]

    async def get_session(session_id):
        return parent if session_id == parent_id else None

    async def create(**kwargs):
        created.update(kwargs)
        return Session(
            id=uuid.uuid4(),
            agent_id=kwargs["agent_id"],
            provider=kwargs["provider"],
            model=kwargs["model"],
            parent_session_id=kwargs["parent_session_id"],
            delegation_authority=kwargs["delegation_authority"],
        )

    async def mode(_session_id):
        return "ask"

    async def no_op(*_args, **_kwargs):
        return None

    class FakeAgent:
        async def run(self, _session_id, _task, **_kwargs):
            return SimpleNamespace(
                content="Done",
                tokens_used=1,
                iterations=1,
                needs_approval=[],
                outcome="completed",
            )

    from machina.core import orchestrator as module
    from machina.core import session_mode

    monkeypatch.setitem(config._session_overrides, "provider", "openrouter")
    monkeypatch.setitem(config._session_overrides, "model", "openrouter/free")
    # Route inheritance is the single-model contract. Multi Auto intentionally
    # reroutes workers from the connected inventory.
    monkeypatch.setitem(config._session_overrides, "orchestration_mode", "single_model")
    monkeypatch.setattr(agent_registry, "get", get_agent)
    monkeypatch.setattr(session_manager, "get_fresh", get_session)
    monkeypatch.setattr(session_manager, "create", create)
    monkeypatch.setattr(session_mode, "resolve_effective_mode", mode)
    monkeypatch.setattr(module, "join_agent_background_tasks", no_op)
    monkeypatch.setattr(module.context_manager, "add_chunk", no_op)

    orchestrator = Orchestrator(agent_factory=lambda _definition: FakeAgent())
    monkeypatch.setattr(orchestrator, "_parent_context", lambda *_args: no_op())
    monkeypatch.setattr(orchestrator, "_record_start", lambda *_args, **_kwargs: no_op())
    monkeypatch.setattr(orchestrator, "_record_status", no_op)
    monkeypatch.setattr(orchestrator, "_record_end", no_op)

    async def charged(*_args):
        return 1

    monkeypatch.setattr(orchestrator, "_settle_child_tokens", charged)
    result = await orchestrator.delegate(
        "researcher",
        "Check one source",
        parent_session_id=parent_id,
    )

    assert result.response == "Done"
    assert created["goal"] == "Ship the release"
    assert created["provider"] == "kiro"
    assert created["model"] == "claude-opus-4.7"


def test_reusable_child_score_matches_related_followups_and_failed_retries():
    from machina.core.orchestrator import reusable_child_score

    related = reusable_child_score(
        "add tests for sums.py speedup",
        last_task="Make sum_squares in sums.py faster without changing results",
        title="coder: Make sum_squares in sums.py faster",
    )
    assert related >= 0.25
    unrelated = reusable_child_score(
        "Compare airline refund policies",
        last_task="Make sum_squares in sums.py faster without changing results",
        title="coder: Make sum_squares in sums.py faster",
    )
    assert unrelated < 0.25
    retry = reusable_child_score(
        "continue",
        last_task="Check one source",
        last_status="error",
    )
    assert retry >= 0.25, "failed worker retries resume the existing chat"


def test_reusable_child_score_ignores_maki_delegation_boilerplate() -> None:
    from machina.core.orchestrator import reusable_child_score

    calculator_task = (
        'The operator asked: "open the calculator app and make it show 12 times 12, '
        "then tell me the result\".\n\nUse the computer tool on the operator's Mac. Find "
        "the Calculator app (list_apps / list_windows), launch it with headed=true if "
        "needed, then enter 12 × 12 so the display shows the result. Read the display via "
        "observe/read to verify what it shows, and report the exact displayed result."
    )
    discord_task = (
        'The operator asked: "open discord send bloofi hi chud".\n\nUse the computer tool '
        "on the operator's Mac to work in the Discord app (native app, so use list_apps / "
        "launch / observe / read with headed=true as needed; do not use the browser). If "
        "the Discord app is already running, focus/observe its accessibility tree. Find "
        'the user "bloofi", open the DM conversation, and send the exact message: hi chud. '
        "After sending, read the conversation to verify the message appears, and report "
        "exactly what happened. Do not send anything else or to anyone else."
    )
    unrelated = reusable_child_score(
        discord_task,
        last_task=calculator_task,
        title='harness: The operator asked: "open the calculator app and make it show 12 times 12"',
        last_response="Calculator is open and showing 12 × 12 = 144. Verified via the display read.",
        last_status="complete",
    )
    assert unrelated < 0.25
    assert (
        reusable_child_score(
            "open settings",
            last_task=calculator_task,
            title="harness: calculator",
            last_response="12 × 12 = 144",
            last_status="complete",
        )
        < 0.25
    ), "generic open/computer boilerplate alone is not a follow-up"
    followup = reusable_child_score(
        "send bloofi another message saying bye",
        last_task=discord_task,
        title="harness: open discord send bloofi hi chud",
        last_response='Sent "hi chud" to Bloofi in the Discord DM.',
        last_status="complete",
    )
    assert followup >= 0.25


def test_desktop_assignments_do_not_auto_reuse_worker_chat() -> None:
    from machina.tools.agents import _is_desktop_assignment

    assert _is_desktop_assignment(
        "Open the Clock app on the operator's Mac (computer tool: action='launch')"
    )
    assert _is_desktop_assignment(
        "Open https://www.xbox.com/ in Machina's private browser profile (computer tool)"
    )
    assert _is_desktop_assignment(
        "A permission prompt is on screen on the operator's Mac. Click Allow with computer action='prompt'."
    )
    assert not _is_desktop_assignment("Make sum_squares in sums.py faster")


def test_reusable_child_score_ignores_guidance_and_prior_results_across_desktop_tasks():
    from machina.core.orchestrator import reusable_child_score

    guidance = (
        "\n\nUse the computer tool. On a dialog call computer action='prompt'; for a "
        "browser cookie/consent prompt call browser command='prompt' args=['reject']; "
        "matched=<label> is verified; read text_only shows selection state."
    )
    dialog_task = (
        'The operator says: "There is a permission dialog on screen. Decline it and tell '
        'me what happened."' + guidance
    )
    xbox_task = (
        "The operator asked: \"Open https://www.xbox.com/en-CA/ in Machina's private "
        'browser, reject the cookie banner, and tell me the page title."' + guidance
    )
    score = reusable_child_score(
        xbox_task,
        last_task=dialog_task,
        title='harness: The operator says: "There is a permission dialog on screen."',
        last_response="Declined the dialog; the button is gone and the prompt handler works.",
        last_status="complete",
    )
    assert score < 0.25
    assert reusable_child_score(xbox_task, last_task=xbox_task) >= 0.25


@pytest.mark.asyncio
async def test_find_reusable_child_filters_stale_or_bloated_workers(monkeypatch):
    from machina.core import orchestrator as module
    from machina.core.orchestrator import Orchestrator

    captured: list[str] = []

    class FakeDb:
        connected = True

        async def fetch(self, sql, *_args):
            captured.append(sql)
            return []

    monkeypatch.setattr(module, "db", FakeDb())
    assert (
        await Orchestrator().find_reusable_child(uuid.uuid4(), "harness", "open calculator") is None
    )
    query = captured[-1]
    assert "latest.created_at > now() - interval '15 minutes'" in query
    assert "SUM(c.token_count)" in query
    assert "<= 20_000" in query


@pytest.mark.asyncio
async def test_find_reusable_child_prefers_related_idle_child(monkeypatch):
    from machina.core import orchestrator as module
    from machina.core.orchestrator import Orchestrator

    parent_id = uuid.uuid4()
    related_id = uuid.uuid4()
    unrelated_id = uuid.uuid4()
    live_id = uuid.uuid4()
    pending_id = uuid.uuid4()
    rows = [
        {
            "id": related_id,
            "title": "coder: speed up sums.py",
            "last_activity": None,
            "last_task": "Make sum_squares in sums.py faster",
            "last_status": "complete",
            "last_response": "Optimized sums.py and ran tests",
            "has_pending": False,
        },
        {
            "id": unrelated_id,
            "title": "researcher: airline policy",
            "last_activity": None,
            "last_task": "Compare airline refund policies",
            "last_status": "complete",
            "last_response": "Compared carriers",
            "has_pending": False,
        },
        {
            "id": live_id,
            "title": "coder: live sums.py work",
            "last_activity": None,
            "last_task": "Make sum_squares in sums.py faster",
            "last_status": "running",
            "last_response": "",
            "has_pending": False,
        },
        {
            "id": pending_id,
            "title": "coder: paused sums.py work",
            "last_activity": None,
            "last_task": "Make sum_squares in sums.py faster",
            "last_status": "waiting_approval",
            "last_response": "",
            "has_pending": True,
        },
    ]

    class FakeDb:
        connected = True

        async def fetch(self, _sql, *_args):
            return rows

    monkeypatch.setattr(module, "db", FakeDb())
    monkeypatch.setattr(module, "_delegation_is_live", lambda child_id: child_id == live_id)
    found = await Orchestrator().find_reusable_child(
        parent_id, "coder", "please add tests for sums.py"
    )
    assert found == related_id

    none = await Orchestrator().find_reusable_child(
        parent_id, "coder", "book a restaurant reservation"
    )
    assert none is None
