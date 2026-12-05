"""Ephemeral delegated workers are deleted after their turn, never archived.

The durable delegation row (``agent_messages``) is the Work history; the child
session is only the running chat. Paused workers stay until their resumed turn
resolves, and Maki's coordinator session is never a deletion target.
"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
from machina.core.models import Session
from machina.core.orchestrator import Orchestrator
from machina.core.session import session_manager


class FakeSessions:
    """In-memory session store with observable delete/archive calls."""

    def __init__(self, *sessions: Session) -> None:
        self.sessions = {session.id: session for session in sessions}
        self.deleted: list[uuid.UUID] = []
        self.archived: list[uuid.UUID] = []
        self.created: list[Session] = []

    async def create(self, **kwargs) -> Session:
        child = Session(
            id=uuid.uuid4(),
            title=kwargs.get("title"),
            agent_id=kwargs.get("agent_id", "harness"),
            goal=kwargs.get("goal"),
            model=kwargs.get("model"),
            provider=kwargs.get("provider"),
            context_budget=kwargs.get("context_budget") or 8000,
            parent_session_id=kwargs.get("parent_session_id"),
            delegation_authority=dict(kwargs.get("delegation_authority") or {}),
        )
        self.sessions[child.id] = child
        self.created.append(child)
        return child

    async def get_fresh(self, session_id: uuid.UUID) -> Session | None:
        return self.sessions.get(session_id)

    async def activate(self, session_id: uuid.UUID) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            session.status = "active"

    async def archive(self, session_id: uuid.UUID, *, claim_token: str | None = None) -> None:
        self.archived.append(session_id)
        session = self.sessions.get(session_id)
        if session is not None:
            session.status = "archived"

    async def delete(self, session_id: uuid.UUID, *, claim_token: str | None = None) -> bool:
        self.deleted.append(session_id)
        self.sessions.pop(session_id, None)
        return True

    async def set_model(self, session_id: uuid.UUID, *, model: str, provider: str) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            session.model = model
            session.provider = provider

    async def set_delegation_authority(self, session_id: uuid.UUID, authority: dict) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            session.delegation_authority = dict(authority)


class FakeAgent:
    def __init__(self, response: SimpleNamespace | BaseException) -> None:
        self.response = response

    async def run(self, _session_id, _task, **_kwargs):
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


def _completed(content: str = "Found the answer") -> SimpleNamespace:
    return SimpleNamespace(
        content=content,
        tokens_used=7,
        iterations=1,
        needs_approval=[],
        outcome="completed",
    )


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    store: FakeSessions,
    response: SimpleNamespace | BaseException,
    *,
    resident_route: tuple[str, str | None] | None = None,
    ownership_lost: bool = False,
) -> dict:
    from machina.core import orchestrator as module
    from machina.core import session_mode, turns

    async def get_agent(_name):
        return BUILTIN_AGENTS["researcher"]

    async def resolve_mode(_session_id):
        return "ask"

    async def coordinator_authority(_session_id):
        return None

    async def no_op(*_args, **_kwargs):
        return None

    async def worker_runtime(_parent_id, **_kwargs):
        if resident_route is None:
            return None
        return SimpleNamespace(coordinator_id=_parent_id, route=resident_route)

    async def try_begin(_session_id):
        return "claim-token"

    async def end_turn(_session_id, _token, *, session_deleted=False):
        return None

    class FakeOwnership:
        def __init__(self, _session_id, _turn_id, _token=None):

            self.ownership_lost = asyncio.Event()
            if ownership_lost:
                self.ownership_lost.set()

        def start_renewal(self, **_kwargs):
            return None

        async def stop_renewal(self):
            return None

    async def record_start(*_args, **_kwargs):
        return uuid.uuid4()

    async def settle(*_args, **_kwargs):
        return 7

    calls: dict = {"ends": [], "deleted_rows": []}

    async def record_end(message_id, *, status, response, tokens):
        calls["ends"].append({"id": message_id, "status": status, "response": response})

    async def team_context(*_args, **_kwargs):
        return ""

    async def root_session(session_id):
        return session_id

    monkeypatch.setattr(agent_registry, "get", get_agent)
    monkeypatch.setattr(session_manager, "create", store.create)
    monkeypatch.setattr(session_manager, "get_fresh", store.get_fresh)
    monkeypatch.setattr(session_manager, "activate", store.activate)
    monkeypatch.setattr(session_manager, "archive", store.archive)
    monkeypatch.setattr(session_manager, "delete", store.delete)
    monkeypatch.setattr(session_manager, "set_model", store.set_model)
    monkeypatch.setattr(session_manager, "set_delegation_authority", store.set_delegation_authority)
    monkeypatch.setattr(session_mode, "resolve_effective_mode", resolve_mode)
    monkeypatch.setattr(turns, "TurnOwnership", FakeOwnership)
    monkeypatch.setattr(turns, "try_begin_turn", try_begin)
    monkeypatch.setattr(turns, "end_turn", end_turn)
    monkeypatch.setattr(module, "join_agent_background_tasks", no_op)
    monkeypatch.setattr(module.context_manager, "add_chunk", no_op)
    monkeypatch.setattr(module, "team_context", team_context)
    monkeypatch.setattr(module, "root_session", root_session)
    monkeypatch.setattr(module, "_record_team_event", no_op)

    orchestrator = Orchestrator(agent_factory=lambda _definition: FakeAgent(response))
    monkeypatch.setattr(orchestrator, "_parent_context", lambda *_a, **_k: _async_value(""))
    monkeypatch.setattr(orchestrator, "_record_start", record_start)
    monkeypatch.setattr(orchestrator, "_record_status", no_op)
    monkeypatch.setattr(orchestrator, "_record_end", record_end)
    monkeypatch.setattr(orchestrator, "_settle_child_tokens", settle)
    monkeypatch.setattr(orchestrator, "_charged_child_tokens", settle)
    return {"orchestrator": orchestrator, "calls": calls}


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_completed_worker_session_is_deleted_not_archived(monkeypatch):
    parent = Session(id=uuid.uuid4(), title="User chat")
    store = FakeSessions(parent)
    fakes = _install_fakes(monkeypatch, store, _completed())

    result = await fakes["orchestrator"].delegate(
        "researcher", "Check one source", parent_session_id=parent.id
    )

    assert result.status == "complete"
    assert len(store.created) == 1
    child_id = store.created[0].id
    assert store.deleted == [child_id]
    assert store.archived == []
    assert child_id not in store.sessions
    assert parent.id in store.sessions, "the user's top-level session survives"
    assert fakes["calls"]["ends"][-1]["status"] == "complete"


@pytest.mark.asyncio
async def test_failed_worker_is_deleted_not_archived(monkeypatch):
    parent = Session(id=uuid.uuid4(), title="User chat")
    store = FakeSessions(parent)
    fakes = _install_fakes(monkeypatch, store, RuntimeError("boom"))

    result = await fakes["orchestrator"].delegate(
        "researcher", "Check one source", parent_session_id=parent.id
    )

    assert result.status == "error"
    child_id = store.created[0].id
    assert store.deleted == [child_id]
    assert store.archived == []
    assert parent.id in store.sessions
