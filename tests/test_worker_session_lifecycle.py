"""Delegated workers stay reusable until retention/compaction cleanup.

The durable delegation row (``agent_messages``) is Work history; the child chat
survives briefly so related follow-ups resume it, then idle/failed children are
deleted by age, per-parent cap, or parent compaction. Running workers, pending
approvals, Maki's coordinator session and user sessions are never deletion
targets.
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
    from machina.resident import runtime as resident_runtime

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
            import asyncio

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
    monkeypatch.setattr(resident_runtime, "worker_runtime", worker_runtime)
    monkeypatch.setattr(resident_runtime, "coordinator_authority", coordinator_authority)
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
async def test_completed_worker_session_is_retained_for_followup(monkeypatch):
    parent = Session(id=uuid.uuid4(), title="User chat")
    store = FakeSessions(parent)
    fakes = _install_fakes(monkeypatch, store, _completed())

    result = await fakes["orchestrator"].delegate(
        "researcher", "Check one source", parent_session_id=parent.id
    )

    assert result.status == "complete"
    assert len(store.created) == 1
    child_id = store.created[0].id
    assert store.deleted == [], "idle child stays reusable until cleanup"
    assert store.archived == []
    assert child_id in store.sessions
    assert parent.id in store.sessions, "the user's top-level session survives"
    assert fakes["calls"]["ends"][-1]["status"] == "complete"


@pytest.mark.asyncio
async def test_completed_resident_worker_is_retained_until_cleanup(monkeypatch):
    resident = Session(id=uuid.uuid4(), title="Maki", agent_id="harness")
    store = FakeSessions(resident)
    fakes = _install_fakes(
        monkeypatch, store, _completed("Resident result"), resident_route=("kiro", "claude")
    )

    result = await fakes["orchestrator"].delegate(
        "researcher", "Summarize findings", parent_session_id=resident.id
    )

    assert result.status == "complete"
    child_id = store.created[0].id
    assert store.deleted == [], "retained for a related follow-up until cleanup"
    assert store.archived == [], "resident workers are no longer archived"
    assert child_id in store.sessions
    assert resident.id in store.sessions, "Maki's coordinator session is never deleted"


@pytest.mark.asyncio
async def test_cancelled_resident_worker_settles_as_cancelled(monkeypatch):
    resident = Session(id=uuid.uuid4(), title="Maki", agent_id="harness")
    store = FakeSessions(resident)
    fakes = _install_fakes(
        monkeypatch,
        store,
        asyncio.CancelledError(),
        resident_route=("kiro", "claude"),
    )

    with pytest.raises(asyncio.CancelledError):
        await fakes["orchestrator"].delegate(
            "researcher", "Summarize findings", parent_session_id=resident.id
        )
    assert fakes["calls"]["ends"][-1]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_interrupted_resident_worker_settles_as_interrupted(monkeypatch):
    resident = Session(id=uuid.uuid4(), title="Maki", agent_id="harness")
    store = FakeSessions(resident)
    fakes = _install_fakes(
        monkeypatch,
        store,
        asyncio.CancelledError(),
        resident_route=("kiro", "claude"),
        ownership_lost=True,
    )

    result = await fakes["orchestrator"].delegate(
        "researcher", "Summarize findings", parent_session_id=resident.id
    )

    assert result.status == "interrupted"
    assert fakes["calls"]["ends"][-1]["status"] == "interrupted"


@pytest.mark.asyncio
async def test_three_parallel_research_tracks_keep_distinct_worker_outcomes(monkeypatch):
    from machina.core.delegation_gate import assignment_text

    resident = Session(id=uuid.uuid4(), title="Maki", agent_id="harness")
    store = FakeSessions(resident)
    fakes = _install_fakes(monkeypatch, store, _completed(), resident_route=("kiro", "claude"))

    class TaskAgent:
        async def run(self, _session_id, task, **_kwargs):
            assignment = assignment_text(task)
            for label in ("booking", "agoda", "direct"):
                if label in assignment:
                    return SimpleNamespace(
                        content=f"result {label}",
                        tokens_used=1,
                        iterations=1,
                        needs_approval=[],
                        outcome="completed",
                    )
            raise AssertionError("unexpected assignment")

    fakes["orchestrator"]._agent_factory = lambda _definition: TaskAgent()
    results = await fakes["orchestrator"].run_parallel(
        [
            ("researcher", "booking track 1"),
            ("researcher", "agoda track 2"),
            ("researcher", "direct track 3"),
        ],
        parent_session_id=resident.id,
    )

    assert len(results) == 3
    assert all(result.status == "complete" for result in results)
    assert len(fakes["calls"]["ends"]) == 3
    assert len({end["id"] for end in fakes["calls"]["ends"]}) == 3
    assert len(store.created) == 3
    assert store.deleted == [], "idle workers stay reusable until cleanup"

    assert {end["response"] for end in fakes["calls"]["ends"]} == {
        "result booking",
        "result agoda",
        "result direct",
    }


@pytest.mark.asyncio
async def test_paused_worker_is_retained_then_deleted_after_resume(monkeypatch):
    resident = Session(id=uuid.uuid4(), title="Maki", agent_id="harness")
    store = FakeSessions(resident)
    paused = SimpleNamespace(
        content="Need approval",
        tokens_used=2,
        iterations=1,
        needs_approval=[{"kind": "approval", "reason": "send email"}],
        outcome="completed",
    )
    fakes = _install_fakes(monkeypatch, store, paused, resident_route=("kiro", "claude"))

    first = await fakes["orchestrator"].delegate(
        "researcher", "Draft the message", parent_session_id=resident.id
    )

    assert first.status == "waiting_approval"
    child_id = store.created[0].id
    assert store.deleted == [], "a paused worker keeps its session"
    assert store.archived == []
    assert child_id in store.sessions

    # The approval resolved: the follow-up turn resumes the same child chat,
    # which stays reusable until retention/compaction cleanup.
    fakes["orchestrator"]._agent_factory = lambda _definition: FakeAgent(_completed("Sent"))
    resumed = await fakes["orchestrator"].delegate(
        "researcher",
        "Continue after approval",
        parent_session_id=resident.id,
        resume_session_id=child_id,
    )

    assert resumed.status == "complete"
    assert resumed.session_id == child_id, "follow-up reuses the same subagent"
    assert store.deleted == []
    assert store.archived == []
    assert child_id in store.sessions
    assert resident.id in store.sessions


@pytest.mark.asyncio
async def test_failed_worker_is_retained_for_retry_reuse(monkeypatch):
    parent = Session(id=uuid.uuid4(), title="User chat")
    store = FakeSessions(parent)
    fakes = _install_fakes(monkeypatch, store, RuntimeError("boom"))

    result = await fakes["orchestrator"].delegate(
        "researcher", "Check one source", parent_session_id=parent.id
    )

    assert result.status == "error"
    child_id = store.created[0].id
    assert store.deleted == [], "failed child stays resumable until cleanup"
    assert store.archived == []
    assert child_id in store.sessions
    assert parent.id in store.sessions


@pytest.mark.asyncio
async def test_purge_deletes_only_archived_workers_and_work_history_survives(
    disposable_postgres, monkeypatch
):
    """Archived worker debris is purged; agent_messages and live sessions stay."""
    from machina.core import context as context_module
    from machina.core import orchestrator as orchestrator_module
    from machina.core import session as session_module
    from machina.core import worker_lifecycle
    from machina.core.context import context_manager
    from machina.core.orchestrator import Orchestrator

    monkeypatch.setattr(session_module, "db", disposable_postgres)
    monkeypatch.setattr(context_module, "db", disposable_postgres)
    monkeypatch.setattr(orchestrator_module, "db", disposable_postgres)
    monkeypatch.setattr(worker_lifecycle, "db", disposable_postgres)

    parent = await session_manager.create(title="User chat", agent_id="harness")
    resident = await session_manager.create(title="Maki", agent_id="harness")
    await disposable_postgres.execute(
        """INSERT INTO resident_profile (profile_key, session_id)
           VALUES ('default', $1)
           ON CONFLICT (profile_key) DO UPDATE SET session_id = EXCLUDED.session_id""",
        resident.id,
    )
    archived_worker = await session_manager.create(
        title="Old worker", agent_id="researcher", parent_session_id=parent.id
    )
    active_worker = await session_manager.create(
        title="Paused worker", agent_id="researcher", parent_session_id=parent.id
    )
    archived_user = await session_manager.create(title="Old user chat", agent_id="harness")
    await context_manager.add_chunk(
        archived_worker.id, "researcher", "assistant_message", {"content": "old child context"}
    )
    await session_manager.archive(archived_worker.id)
    await session_manager.archive(archived_user.id)

    message_id = uuid.uuid4()
    await disposable_postgres.execute(
        """INSERT INTO agent_messages
               (id, session_id, child_session_id, from_agent, to_agent, task, response, status)
           VALUES ($1, $2, $3, 'harness', 'researcher', 'Do the work',
                   'Worker result survives', 'complete')""",
        message_id,
        parent.id,
        archived_worker.id,
    )

    assert await worker_lifecycle.purge_archived_workers() == 1
    # Idempotent: a second pass finds nothing left to delete.
    assert await worker_lifecycle.purge_archived_workers() == 0

    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM sessions WHERE id = $1", archived_worker.id
        )
        == 0
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM context_chunks WHERE session_id = $1", archived_worker.id
        )
        == 0
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT response FROM agent_messages WHERE id = $1", message_id
        )
        == "Worker result survives"
    )

    work = await Orchestrator().latest_child_delegation(parent.id, archived_worker.id)
    assert work is not None
    assert work["status"] == "complete"
    assert work["response"] == "Worker result survives"

    for survivor in (parent.id, resident.id, active_worker.id, archived_user.id):
        assert (
            await disposable_postgres.fetchval("SELECT 1 FROM sessions WHERE id = $1", survivor)
            == 1
        ), f"session {survivor} must survive the worker purge"


@pytest.mark.asyncio
async def test_cleanup_deletes_idle_children_by_retention_and_compaction(
    disposable_postgres, monkeypatch
):
    """Retention/compaction deletes idle children; pending, claimed, resident survive."""
    from machina.core import context as context_module
    from machina.core import session as session_module
    from machina.core import worker_lifecycle
    from machina.core.context import context_manager
    from machina.core.session import session_manager

    monkeypatch.setattr(session_module, "db", disposable_postgres)
    monkeypatch.setattr(context_module, "db", disposable_postgres)
    monkeypatch.setattr(worker_lifecycle, "db", disposable_postgres)

    class Cfg:
        def __init__(self, values):
            self.values = values

        def get(self, key, default=None):
            return self.values.get(key, default)

    parent = await session_manager.create(title="User chat", agent_id="harness")
    other_parent = await session_manager.create(title="Other chat", agent_id="harness")
    resident = await session_manager.create(title="Maki", agent_id="harness")
    await disposable_postgres.execute(
        """INSERT INTO resident_profile (profile_key, session_id) VALUES ('default', $1)
           ON CONFLICT (profile_key) DO UPDATE SET session_id = EXCLUDED.session_id""",
        resident.id,
    )

    async def child(title: str, *, age_hours: int = 0, owner=None) -> uuid.UUID:
        session = await session_manager.create(
            title=title, agent_id="researcher", parent_session_id=(owner or parent).id
        )
        await disposable_postgres.execute(
            "UPDATE sessions SET last_activity = now() - make_interval(hours => $2) WHERE id=$1",
            session.id,
            age_hours,
        )
        return session.id

    async def delegation(child_id: uuid.UUID, status: str, task: str = "Check one source"):
        await disposable_postgres.execute(
            """INSERT INTO agent_messages
                   (id, session_id, child_session_id, from_agent, to_agent, task, response, status)
               VALUES ($1, $2, $3, 'harness', 'researcher', $4, 'result', $5)""",
            uuid.uuid4(),
            parent.id,
            child_id,
            task,
            status,
        )

    old_done = await child("old done", age_hours=2)
    old_failed = await child("old failed", age_hours=2)
    recent_done = await child("recent done")
    paused = await child("paused", age_hours=2)
    claimed = await child("claimed", age_hours=2)
    await delegation(old_done, "complete")
    await delegation(old_failed, "error")
    await delegation(recent_done, "complete")
    await delegation(paused, "waiting_approval")
    await delegation(claimed, "complete")
    await disposable_postgres.execute(
        """INSERT INTO permission_approvals
               (request_id, session_id, turn_id, agent_id, principal, operation, target, digest, status)
           VALUES ('req-pending-child', $1, 'worker-1', 'researcher', 'tui', 'terminal', 'host', 'd', 'pending')""",
        paused,
    )
    await disposable_postgres.execute(
        """UPDATE sessions SET claim_owner='worker', claim_kind='turn',
               claim_expires_at=now() + interval '1 hour' WHERE id=$1""",
        claimed,
    )
    await context_manager.add_chunk(old_done, "researcher", "assistant_message", {"content": "old"})

    removed = await worker_lifecycle.cleanup_delegated_children(
        config=Cfg({"subagent_retention_minutes": 60, "subagent_max_retained": 8})
    )
    assert removed == {"deleted": 2}
    survivors = {row["id"] for row in await disposable_postgres.fetch("SELECT id FROM sessions")}
    assert old_done not in survivors and old_failed not in survivors
    assert {recent_done, paused, claimed, parent.id, other_parent.id, resident.id} <= survivors
    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM context_chunks WHERE session_id=$1", old_done
        )
        == 0
    )
    assert (
        await disposable_postgres.fetchval(
            "SELECT COUNT(*) FROM agent_messages WHERE child_session_id=$1", old_done
        )
        == 1
    ), "parent delegation ledger survives child deletion"

    # Parent compaction retires every idle child immediately, but never a
    # running/claimed worker or one waiting for a human approval.
    removed = await worker_lifecycle.cleanup_delegated_children(
        config=Cfg({"subagent_retention_minutes": 1440, "subagent_max_retained": 8}),
        parent_id=parent.id,
        force=True,
    )
    assert removed == {"deleted": 1}
    survivors = {row["id"] for row in await disposable_postgres.fetch("SELECT id FROM sessions")}
    assert recent_done not in survivors
    assert {paused, claimed, parent.id, resident.id} <= survivors

    # Per-parent cap bounds retained idle children, keeping the newest ones.
    capped = [await child(f"recent {index}") for index in range(5)]
    for index, child_id in enumerate(capped):
        await delegation(child_id, "complete")
        await disposable_postgres.execute(
            "UPDATE sessions SET last_activity = now() - ($2 * interval '1 minute') WHERE id=$1",
            child_id,
            index,
        )
    removed = await worker_lifecycle.cleanup_delegated_children(
        config=Cfg({"subagent_retention_minutes": 1440, "subagent_max_retained": 2}),
        parent_id=parent.id,
    )
    assert removed["deleted"] >= 3
    remaining = await disposable_postgres.fetch(
        """SELECT id FROM sessions WHERE parent_session_id=$1
           AND id <> ALL($2::uuid[])""",
        parent.id,
        [paused, claimed],
    )
    remaining_ids = {row["id"] for row in remaining}
    assert {capped[0], capped[1]} <= remaining_ids, "newest idle children kept under cap"
    assert not ({capped[2], capped[3], capped[4]} & remaining_ids)
    assert paused in survivors and claimed in survivors
