"""A partial research handoff is continued on the same child, then recorded once."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
from machina.core.models import Session
from machina.core.orchestrator import Orchestrator
from machina.core.session import session_manager

PARTIAL = (
    "I read the first page of Tokyo hotel results and an AI overview. The read cut off "
    "mid-results and I have no booking links. Want me to send a worker back to finish?"
)

COMPLETE = """Five cheapest real hotels in Tokyo, 2026-12-12 to 2026-12-14, 2 adults.

| # | Hotel | 2-night total | Cancellation | Link |
|---|-------|---------------|--------------|------|
| 1 | Hotel Gracery Shinjuku | ¥31,800 | Free until 2026-12-10 | https://example.com/gracery |
| 2 | Sotetsu Fresa Inn Ginza | ¥34,200 | Free until 2026-12-09 | https://example.com/fresa |
| 3 | Tokyu Stay Shibuya | ¥36,000 | Free until 2026-12-08 | https://example.com/tokyu |
| 4 | Dormy Inn Akihabara | ¥38,400 | Free until 2026-12-10 | https://example.com/dormy |
| 5 | Mitsui Garden Ueno | ¥41,200 | Free until 2026-12-07 | https://example.com/mitsui |

Prices read live from each property page at 2026-11-30 18:10 UTC.
What I could not verify: breakfast fees at one property."""

TASK = (
    "Find the five cheapest real hotels in Tokyo for 2026-12-12 to 2026-12-14, "
    "2 adults, 1 room. Open the actual booking pages and show live rates, taxes, "
    "cancellation, and links."
)


class FakeSessions:
    def __init__(self, parent: Session) -> None:
        self.sessions = {parent.id: parent}
        self.created: list[Session] = []
        self.deleted: list[uuid.UUID] = []

    async def create(self, **kwargs) -> Session:
        child = Session(
            id=uuid.uuid4(),
            title=kwargs.get("title"),
            agent_id=kwargs.get("agent_id", "harness"),
            goal=kwargs.get("goal"),
            model=kwargs.get("model"),
            provider=kwargs.get("provider"),
            parent_session_id=kwargs.get("parent_session_id"),
            delegation_authority=dict(kwargs.get("delegation_authority") or {}),
        )
        self.sessions[child.id] = child
        self.created.append(child)
        return child

    async def get_fresh(self, session_id: uuid.UUID) -> Session | None:
        return self.sessions.get(session_id)

    async def delete(self, session_id: uuid.UUID, *, claim_token: str | None = None) -> bool:
        self.deleted.append(session_id)
        self.sessions.pop(session_id, None)
        return True

    async def set_delegation_authority(self, session_id: uuid.UUID, authority: dict) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            session.delegation_authority = dict(authority)


class ScriptedAgent:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []

    async def run(self, _session_id, task, **_kwargs):
        self.prompts.append(task)
        content = self.responses.pop(0)
        return SimpleNamespace(
            content=content,
            tokens_used=11,
            iterations=1,
            needs_approval=[],
            outcome="completed",
        )


def _install(monkeypatch: pytest.MonkeyPatch, responses: list[str]):
    from machina.core import orchestrator as module
    from machina.core import session_mode, turns
    from machina.resident import runtime as resident_runtime

    parent = Session(id=uuid.uuid4(), title="Maki", agent_id="harness")
    store = FakeSessions(parent)
    agent = ScriptedAgent(responses)
    calls: dict = {
        "ends": [],
        "events": [],
        "settles": 0,
        "statuses": [],
        "context_chunks": [],
    }

    async def get_agent(_name):
        return BUILTIN_AGENTS["researcher"]

    async def resolve_mode(_session_id):
        return "ask"

    async def coordinator_authority(_session_id):
        return None

    async def worker_runtime(_parent_id, **_kwargs):
        return None

    async def try_begin(_session_id):
        return "claim-token"

    async def end_turn(_session_id, _token, *, session_deleted=False):
        return None

    class FakeOwnership:
        def __init__(self, _session_id, _turn_id, _token=None):
            import asyncio

            self.ownership_lost = asyncio.Event()

        def start_renewal(self, **_kwargs):
            return None

        async def stop_renewal(self):
            return None

    async def record_start(*_args, **_kwargs):
        return uuid.uuid4()

    async def record_end(message_id, *, status, response, tokens):
        calls["ends"].append(
            {"id": message_id, "status": status, "response": response, "tokens": tokens}
        )

    async def record_status(_message_id, status):
        calls["statuses"].append(status)

    async def settle(*_args, **_kwargs):
        calls["settles"] += 1
        return 22

    async def team_event(_session_id, _agent, kind, body, **_kwargs):
        calls["events"].append((kind, body))

    async def add_chunk(**kwargs):
        calls["context_chunks"].append(kwargs)

    async def no_op(*_args, **_kwargs):
        return None

    monkeypatch.setattr(agent_registry, "get", get_agent)
    monkeypatch.setattr(session_manager, "create", store.create)
    monkeypatch.setattr(session_manager, "get_fresh", store.get_fresh)
    monkeypatch.setattr(session_manager, "delete", store.delete)
    monkeypatch.setattr(session_manager, "set_delegation_authority", store.set_delegation_authority)
    monkeypatch.setattr(session_mode, "resolve_effective_mode", resolve_mode)
    monkeypatch.setattr(resident_runtime, "worker_runtime", worker_runtime)
    monkeypatch.setattr(resident_runtime, "coordinator_authority", coordinator_authority)
    monkeypatch.setattr(turns, "TurnOwnership", FakeOwnership)
    monkeypatch.setattr(turns, "try_begin_turn", try_begin)
    monkeypatch.setattr(turns, "end_turn", end_turn)
    monkeypatch.setattr(module, "join_agent_background_tasks", no_op)
    monkeypatch.setattr(module, "_record_team_event", team_event)
    monkeypatch.setattr(module.context_manager, "add_chunk", add_chunk)

    orchestrator = Orchestrator(agent_factory=lambda _definition: agent)
    monkeypatch.setattr(orchestrator, "_parent_context", lambda *_a, **_k: no_op())
    monkeypatch.setattr(orchestrator, "_record_start", record_start)
    monkeypatch.setattr(orchestrator, "_record_status", record_status)
    monkeypatch.setattr(orchestrator, "_record_end", record_end)
    monkeypatch.setattr(orchestrator, "_settle_child_tokens", settle)
    return orchestrator, store, agent, calls, parent


@pytest.mark.asyncio
async def test_partial_research_result_is_continued_before_handoff(monkeypatch):
    orchestrator, store, agent, calls, parent = _install(monkeypatch, [PARTIAL, COMPLETE])

    result = await orchestrator.delegate("researcher", TASK, parent_session_id=parent.id)

    assert len(agent.prompts) == 2
    assert "## Research Standard" in agent.prompts[0]
    assert "Continue the same assignment" in agent.prompts[1]
    assert result.status == "complete"
    assert result.response == COMPLETE
    assert result.iterations == 2
    child_id = store.created[0].id
    assert store.deleted == []
    assert child_id in store.sessions, "idle child remains reusable until cleanup"
    assert calls["settles"] == 1, "usage settles once after every continuation run"
    assert calls["ends"][-1]["response"] == COMPLETE
    assert any(kind == "status" and "continuation 1" in body for kind, body in calls["events"])
    assert calls["context_chunks"][-1]["payload"]["content"] == f"[researcher] {COMPLETE}"


@pytest.mark.asyncio
async def test_second_partial_result_ends_with_an_evidence_gap_not_a_fabrication(monkeypatch):
    orchestrator, store, agent, calls, parent = _install(monkeypatch, [PARTIAL, PARTIAL, PARTIAL])

    result = await orchestrator.delegate("researcher", TASK, parent_session_id=parent.id)

    assert len(agent.prompts) == 3, "initial run plus the two-round cap"
    assert result.status == "complete"
    assert "[Evidence gap after 2 continuation(s)" in result.response
    assert "No further evidence was fabricated." in result.response
    assert store.deleted == []
    assert store.created[0].id in store.sessions
    continuation_events = [
        body
        for kind, body in calls["events"]
        if kind == "status" and body.startswith("continuation ")
    ]
    assert len(continuation_events) == 2


@pytest.mark.asyncio
async def test_research_blocker_stops_after_one_run(monkeypatch):
    blocker = (
        "I can search the booking sites, but I need the dates and number of guests "
        "before I can compare live prices."
    )
    orchestrator, _store, agent, _calls, parent = _install(monkeypatch, [blocker])

    result = await orchestrator.delegate("researcher", TASK, parent_session_id=parent.id)

    assert len(agent.prompts) == 1
    assert result.response == blocker
    assert "Evidence gap" not in result.response
