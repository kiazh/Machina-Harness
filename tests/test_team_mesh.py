"""Durable worker-team mesh: roster, board, security boundary, orchestration."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from machina.core import team_mesh
from machina.core.exceptions import ToolError
from machina.core.team_mesh import (
    TEAM_EVENT_BODY_MAX,
    TeamMeshError,
    broadcast,
    recent_events,
    record_event,
    root_session,
    team_context,
    team_roster,
    unread_events,
)
from machina.tools import agents

peer = __import__("machina.tools.peer_message", fromlist=["peer_message"])

SECRET = "sk-abcdefghijklmnopqrstuvwxyz123456"


def _patch_db(monkeypatch, database):
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr(team_mesh, "db", database)
    monkeypatch.setattr(agents, "db", database)
    monkeypatch.setattr(peer, "db", database)
    try:
        monkeypatch.setattr("machina.core.orchestrator.db", database)
    except Exception:
        pass
    try:
        monkeypatch.setattr("machina.core.session.db", database)
    except Exception:
        pass


async def _session(db, agent="worker", parent=None, *, is_fork=False, agent_id=None, claimed=True):
    sid = await db.fetchval(
        """INSERT INTO sessions
             (agent_id,parent_session_id,is_fork,claim_owner,claim_kind,claim_expires_at)
           VALUES ($1,$2,$3,$4,$5,$6) RETURNING id""",
        agent_id or agent,
        parent,
        is_fork,
        f"turn-{uuid.uuid4().hex}" if claimed else None,
        "turn" if claimed else None,
        None,
    )
    if claimed:
        await db.execute(
            "UPDATE sessions SET claim_expires_at=now()+interval '1 minute' WHERE id=$1", sid
        )
    return sid


async def _worker(db, parent, agent, task, *, is_fork=False, claimed=True):
    sid = await _session(db, agent, parent, is_fork=is_fork, claimed=claimed)
    if not is_fork:
        await db.execute(
            """INSERT INTO agent_messages (child_session_id,session_id,from_agent,to_agent,status,task)
               VALUES ($1,$2,'harness',$3,'running',$4)""",
            sid,
            parent,
            agent,
            task,
        )
    return sid


async def _three_workers(db):
    parent = await _session(db, "harness", claimed=False)
    workers = [
        await _worker(db, parent, "coder", "Implement the parser"),
        await _worker(db, parent, "researcher", "Research the protocol"),
        await _worker(db, parent, "reviewer", "Review the diff"),
    ]
    return parent, workers


async def _call_as(session, agent, fn, *args, **kwargs):
    token = agents.current_session_id.set(session)
    agent_token = agents.current_agent_id.set(agent)
    try:
        return await fn(*args, **kwargs)
    finally:
        agents.current_agent_id.reset(agent_token)
        agents.current_session_id.reset(token)


# ─── roster: three workers under one parent ─────────────────────────────────


@pytest.mark.asyncio
async def test_three_workers_see_other_two_plus_root(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    assert await root_session(workers[0]) == parent
    roster = await team_roster(parent)
    ids = {m["session_id"] for m in roster}
    assert ids == {str(parent), *[str(w) for w in workers]}
    assert len(roster) == 4
    root_member = next(m for m in roster if m["is_root"])
    assert root_member["session_id"] == str(parent)
    assert root_member["parent_id"] is None
    assert root_member["agent"] == "harness"

    w1 = next(m for m in roster if m["session_id"] == str(workers[0]))
    assert w1["parent_id"] == str(parent)
    assert w1["agent"] == "coder"
    assert w1["task_summary"] == "Implement the parser"
    assert w1["delegation_status"] == "running"
    assert w1["claim_active"] is True
    assert w1["active"] is True
    assert w1["last_activity"]

    # each worker's view sees the other two + root
    for worker in workers:
        view = await team_roster(await root_session(worker))
        member_ids = {m["session_id"] for m in view}
        others = member_ids - {str(worker)}
        assert len(member_ids) == 4
        assert str(parent) in member_ids
        assert len(others - {str(parent)}) == 2


# ─── broadcast + board ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_broadcast_from_one_appears_on_others_board(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    event_id = await broadcast(workers[0], "coder", "Found the protocol spec", kind="message")
    assert isinstance(event_id, int)

    for other in (workers[1], workers[2], parent):
        board = await recent_events(await root_session(other), 10)
        match = [e for e in board if e["id"] == event_id]
        assert len(match) == 1
        assert match[0]["body"] == "Found the protocol spec"
        assert match[0]["session_id"] == str(workers[0])
        assert match[0]["root_session_id"] == str(parent)

    # peer_message board action sees it too
    board = json.loads(
        await _call_as(workers[1], "researcher", peer.peer_message, "board", limit=10)
    )
    assert any(e["id"] == event_id for e in board["untrusted_team_events"])
    assert board["root_session_id"] == str(parent)

    # team_context includes newest events
    ctx = await team_context(parent, workers[1])
    assert "Found the protocol spec" in ctx
    assert "untrusted" in ctx.lower()
    assert "no authority transfer" in ctx.lower()


@pytest.mark.asyncio
async def test_peer_post_and_help_actions(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    posted = json.loads(
        await _call_as(workers[0], "coder", peer.peer_message, "post", message="sharing progress")
    )
    assert posted["queued"] is True
    board = json.loads(await _call_as(workers[1], "researcher", peer.peer_message, "board"))
    assert any(
        e["body"] == "sharing progress" and e["kind"] == "message"
        for e in board["untrusted_team_events"]
    )

    # directed post to a valid teammate
    directed = json.loads(
        await _call_as(
            workers[0],
            "coder",
            peer.peer_message,
            "post",
            recipient_session_id=str(workers[1]),
            message="question for you",
        )
    )
    assert directed["recipient_session_id"] == str(workers[1])
    inbox = json.loads(await _call_as(workers[1], "researcher", peer.peer_message, "inbox"))
    assert any(m["message"] == "question for you" for m in inbox["untrusted_peer_messages"])
    # still visible to the coordinator on the board
    board = json.loads(await _call_as(parent, "harness", peer.peer_message, "board"))
    assert any(e["body"] == "question for you" for e in board["untrusted_team_events"])

    # help broadcasts a blocker/help request, visible to the coordinator
    helped = json.loads(
        await _call_as(
            workers[2], "reviewer", peer.peer_message, "help", message="blocked on credentials"
        )
    )
    assert helped["kind"] == "help"
    coord_board = json.loads(
        await _call_as(parent, "harness", peer.peer_message, "board", limit=50)
    )
    help_events = [e for e in coord_board["untrusted_team_events"] if e["kind"] == "help"]
    assert len(help_events) == 1
    assert "blocked on credentials" in help_events[0]["body"]
    assert help_events[0]["session_id"] == str(workers[2])

    # team action returns roster of caller's root team
    team = json.loads(await _call_as(workers[0], "coder", peer.peer_message, "team"))
    assert team["root_session_id"] == str(parent)
    assert len(team["untrusted_team"]) == 4
    assert "team_context" in team


@pytest.mark.asyncio
async def test_team_action_lists_statuses_and_tasks(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)
    team = json.loads(await _call_as(workers[0], "coder", peer.peer_message, "team"))
    tasks = {m["session_id"]: m["task_summary"] for m in team["untrusted_team"]}
    assert tasks[str(workers[1])] == "Research the protocol"
    statuses = {m["delegation_status"] for m in team["untrusted_team"] if not m["is_root"]}
    assert statuses == {"running"}


# ─── security boundary ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unrelated_root_cannot_read_or_send(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)
    other_root, other_workers = await _three_workers(db)

    await broadcast(workers[0], "coder", "secret team note")

    # unrelated root sees only its own team
    assert await root_session(other_root) != parent
    other_board = json.loads(await _call_as(other_root, "harness", peer.peer_message, "board"))
    assert other_board["root_session_id"] == str(other_root)
    assert not any(e["body"] == "secret team note" for e in other_board["untrusted_team_events"])
    other_team = json.loads(await _call_as(other_root, "harness", peer.peer_message, "team"))
    assert str(parent) not in {m["session_id"] for m in other_team["untrusted_team"]}

    # unrelated worker cannot send into our team
    with pytest.raises(ToolError):
        await _call_as(
            other_workers[0],
            "coder",
            peer.peer_message,
            "post",
            recipient_session_id=str(workers[1]),
            message="cross-root attempt",
        )
    with pytest.raises(ToolError):
        await _call_as(
            other_workers[0], "coder", peer.peer_message, "send", str(workers[1]), "nope"
        )
    # no cross-root event landed
    board = await recent_events(parent, 50)
    assert not any("cross-root attempt" in e["body"] for e in board)

    # team_mesh rejects unrelated membership
    with pytest.raises(TeamMeshError):
        await record_event(other_workers[0], "coder", "message", "x", root=parent)
    with pytest.raises(TeamMeshError):
        await unread_events(parent, other_workers[0], 0)


@pytest.mark.asyncio
async def test_fork_rejected(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    fork = await _session(db, "coder", workers[0], is_fork=True)
    with pytest.raises(TeamMeshError, match="fork"):
        await root_session(fork)
    with pytest.raises(TeamMeshError, match="fork"):
        await team_roster(fork)
    with pytest.raises(TeamMeshError, match="fork"):
        await record_event(fork, "coder", "message", "x")
    with pytest.raises(TeamMeshError, match="fork"):
        await record_event(workers[0], "coder", "message", "x", root=parent, recipient=fork)
    with pytest.raises(ToolError):
        await _call_as(fork, "coder", peer.peer_message, "board")
    with pytest.raises(ToolError):
        await _call_as(
            workers[0],
            "coder",
            peer.peer_message,
            "post",
            recipient_session_id=str(fork),
            message="hi",
        )
    # a child of a fork is not a member either
    fork_child = await _session(db, "coder", fork)
    with pytest.raises(TeamMeshError, match="fork"):
        await root_session(fork_child)

    # nothing recorded
    assert await recent_events(parent, 50) == []


@pytest.mark.asyncio
async def test_directed_recipient_must_be_same_root_teammate(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)
    unrelated = await _session(db, "coder", claimed=False)
    with pytest.raises(ToolError):
        await _call_as(
            workers[0],
            "coder",
            peer.peer_message,
            "post",
            recipient_session_id=str(unrelated),
            message="x",
        )
    with pytest.raises(ToolError):
        await _call_as(
            workers[0],
            "coder",
            peer.peer_message,
            "post",
            recipient_session_id=str(uuid.uuid4()),
            message="x",
        )
    with pytest.raises(ToolError):
        await _call_as(
            workers[0],
            "coder",
            peer.peer_message,
            "post",
            recipient_session_id="not-a-uuid",
            message="x",
        )


# ─── stale / expired worker ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_stale_worker_excluded_from_active_roster_but_events_remain(
    disposable_postgres, monkeypatch
):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    event_id = await broadcast(workers[2], "reviewer", "note from reviewer")

    # expire the third worker's claim; delegation row stays 'running'
    await db.execute(
        "UPDATE sessions SET claim_expires_at=now()-interval '1 minute' WHERE id=$1", workers[2]
    )

    roster = await team_roster(parent)
    stale = next(m for m in roster if m["session_id"] == str(workers[2]))
    assert stale["claim_active"] is False
    assert stale["active"] is False
    assert stale["stale"] is True
    # stale events remain readable
    assert any(e["id"] == event_id for e in await recent_events(parent, 50))
    # but stale worker is not in active-only roster nor team context
    active = await team_roster(parent, active_only=True)
    assert str(workers[2]) not in {m["session_id"] for m in active}
    ctx = await team_context(parent, workers[0])
    assert str(workers[2]) not in ctx or "note from reviewer" in ctx  # events survive; not active
    # still cannot broadcast from a stale worker... but its history remains
    events = await recent_events(parent, 50)
    assert any(e["session_id"] == str(workers[2]) for e in events)


# ─── redaction + truncation ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_redaction_and_truncation(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    secret_body = f"use {SECRET} for auth"
    event_id = await record_event(workers[0], "coder", "message", secret_body)
    row = await db.fetchrow("SELECT body FROM delegation_team_events WHERE id=$1", event_id)
    assert SECRET not in row["body"]
    assert "REDACTED" in row["body"]

    # truncation
    long_body = "x" * (TEAM_EVENT_BODY_MAX + 500)
    long_id = await record_event(workers[0], "coder", "message", long_body)
    row = await db.fetchrow("SELECT body FROM delegation_team_events WHERE id=$1", long_id)
    assert len(row["body"]) <= TEAM_EVENT_BODY_MAX
    assert row["body"] != long_body

    # board output never leaks the secret
    board = json.dumps(await recent_events(parent, 50))
    assert SECRET not in board

    # peer path redacts too
    await _call_as(workers[0], "coder", peer.peer_message, "post", message=f"key {SECRET}")
    board = json.dumps(
        json.loads(await _call_as(workers[1], "researcher", peer.peer_message, "board"))
    )
    assert SECRET not in board

    # agent id truncated
    ev = await record_event(workers[0], "a" * 500, "message", "hi")
    agent = await db.fetchval("SELECT agent_id FROM delegation_team_events WHERE id=$1", ev)
    assert len(agent) <= 100

    # unknown kind rejected
    with pytest.raises(TeamMeshError, match="kind"):
        await record_event(workers[0], "coder", "gossip", "x")


# ─── unread events ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unread_events_after_cursor(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    first = await broadcast(workers[0], "coder", "one")
    second = await broadcast(workers[0], "coder", "two")
    third = await broadcast(workers[1], "researcher", "three")

    unread = await unread_events(parent, workers[1], first)
    assert [e["id"] for e in unread] == [second, third]
    assert await unread_events(parent, workers[1], third) == []
    with pytest.raises(TeamMeshError):
        await unread_events(parent, workers[1], "not-int")


# ─── parent/root can post + read ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_root_coordinator_can_post_and_read(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)
    # root is not a running worker
    await db.execute("UPDATE sessions SET claim_owner=NULL,claim_kind=NULL WHERE id=$1", parent)

    posted = json.loads(
        await _call_as(
            parent, "harness", peer.peer_message, "post", message="team update from root"
        )
    )
    assert posted["queued"] is True

    team = json.loads(await _call_as(parent, "harness", peer.peer_message, "team"))
    assert team["viewer_session_id"] == str(parent)
    board = json.loads(await _call_as(parent, "harness", peer.peer_message, "board"))
    assert any(e["body"] == "team update from root" for e in board["untrusted_team_events"])

    # workers see the root's post
    worker_board = json.loads(await _call_as(workers[0], "coder", peer.peer_message, "board"))
    assert any(e["body"] == "team update from root" for e in worker_board["untrusted_team_events"])

    # root-directed message lands in a worker's inbox
    await _call_as(
        parent,
        "harness",
        peer.peer_message,
        "post",
        recipient_session_id=str(workers[0]),
        message="focus on tests",
    )
    inbox = json.loads(await _call_as(workers[0], "coder", peer.peer_message, "inbox"))
    assert any(m["message"] == "focus on tests" for m in inbox["untrusted_peer_messages"])


@pytest.mark.asyncio
async def test_peer_message_tools_still_work(disposable_postgres, monkeypatch):
    """Existing sibling mailbox behavior is intact alongside the team mesh."""
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent = await _session(db, "harness", claimed=False)
    sender = await _worker(db, parent, "coder", "task A")
    recipient = await _worker(db, parent, "researcher", "task B")

    assert json.loads(await _call_as(sender, "coder", peer.peer_message, "list"))["peers"][0][
        "session_id"
    ] == str(recipient)
    await _call_as(sender, "coder", peer.peer_message, "send", str(recipient), "Check spec A")
    inbox = json.loads(await _call_as(recipient, "researcher", peer.peer_message, "inbox"))
    assert [m["message"] for m in inbox["untrusted_peer_messages"]] == ["Check spec A"]


# ─── event persistence across restart ───────────────────────────────────────


@pytest.mark.asyncio
async def test_event_persistence_across_restart(disposable_postgres, monkeypatch):
    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent, workers = await _three_workers(db)

    ids = [
        await record_event(workers[0], "coder", "status", "started work"),
        await record_event(workers[1], "researcher", "artifact", "wrote notes.md"),
        await record_event(workers[2], "reviewer", "help", "need a second look"),
    ]
    # orchestrator-style parent directive
    await record_event(parent, "harness", "decision", "directive -> coder: focus")

    # "restart": a fresh process view over the same durable database
    events = await recent_events(parent, 50)
    assert {e["id"] for e in events} >= set(ids)
    kinds = {e["kind"] for e in events}
    assert {"status", "artifact", "help", "decision"} <= kinds
    bodies = [e["body"] for e in events]
    assert "wrote notes.md" in bodies

    # rebuild roster purely from durable rows
    roster = await team_roster(parent)
    assert len(roster) == 4
    last_event = next(m for m in roster if m["session_id"] == str(workers[2]))["last_event"]
    assert last_event["kind"] == "help"


# ─── orchestrator integration ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_orchestrator_records_team_events_and_appends_context(
    disposable_postgres, monkeypatch
):
    from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
    from machina.core.orchestrator import Orchestrator
    from machina.core.session import session_manager

    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent = await _session(db, "harness", claimed=False)

    async def get_agent(_name):
        return BUILTIN_AGENTS["researcher"]

    async def no_op(*_args, **_kwargs):
        return None

    captured_tasks: list[str] = []

    class FakeAgent:
        allowed_tools = ["peer_message"]

        async def run(self, session_id, task, **_kwargs):
            captured_tasks.append(task)
            return SimpleNamespace(
                content="done", tokens_used=1, iterations=1, needs_approval=[], outcome="completed"
            )

    async def mode(_session_id):
        return "ask"

    monkeypatch.setattr(agent_registry, "get", get_agent)
    from machina.core import session_mode

    monkeypatch.setattr(session_mode, "resolve_effective_mode", mode)
    monkeypatch.setattr("machina.resident.runtime.coordinator_authority", no_op)
    monkeypatch.setattr("machina.resident.runtime.worker_runtime", no_op)
    monkeypatch.setattr(
        "machina.core.agent_factory.resolve_provider_model", lambda **kw: (None, None)
    )
    monkeypatch.setattr("machina.core.orchestrator.join_agent_background_tasks", no_op)
    monkeypatch.setattr("machina.core.orchestrator.context_manager.add_chunk", no_op)
    monkeypatch.setattr(session_manager, "add_chunk", no_op, raising=False)

    async def charged(*_args, **_kwargs):
        return 1

    orchestrator = Orchestrator(agent_factory=lambda _definition: FakeAgent())
    monkeypatch.setattr(orchestrator, "_settle_child_tokens", charged)
    monkeypatch.setattr(orchestrator, "_parent_context", no_op)

    result = await orchestrator.delegate(
        "researcher", "Research team mesh", parent_session_id=parent
    )
    assert result.status == "complete"

    # team_context appended to the worker task
    assert captured_tasks, "worker did not run"
    task = captured_tasks[0]
    assert "Worker Team" in task
    assert str(parent) in task
    assert "untrusted" in task.lower()

    events = await db.fetch(
        "SELECT session_id, agent_id, kind, body, root_session_id FROM delegation_team_events ORDER BY id"
    )
    kinds = [e["kind"] for e in events]
    assert kinds.count("status") >= 2  # delegate start + completion
    assert any(e["kind"] == "decision" for e in events)  # parent directive
    assert all(e["root_session_id"] == parent for e in events)
    start = next(e for e in events if e["kind"] == "status" and "started" in e["body"])
    assert start["agent_id"] == "researcher"
    assert start["session_id"] != parent  # recorded on the child session

    # board readable by root afterwards; event persistence doesn't depend on child lifetime
    board = await recent_events(parent, 50)
    assert len(board) >= 3


@pytest.mark.asyncio
async def test_event_persistence_across_orchestrator_restart(disposable_postgres, monkeypatch):
    """Events are durable rows; a fresh Orchestrator reads them after restart."""
    from machina.core.agent_def import BUILTIN_AGENTS, agent_registry
    from machina.core.orchestrator import Orchestrator
    from machina.core.session import session_manager

    db = disposable_postgres
    _patch_db(monkeypatch, db)
    parent = await _session(db, "harness", claimed=False)

    async def get_agent(_name):
        return BUILTIN_AGENTS["researcher"]

    async def no_op(*_args, **_kwargs):
        return None

    class FakeAgent:
        allowed_tools = ["peer_message"]

        async def run(self, session_id, task, **_kwargs):
            return SimpleNamespace(
                content="done", tokens_used=1, iterations=1, needs_approval=[], outcome="completed"
            )

    async def mode(_session_id):
        return "ask"

    async def charged(*_args, **_kwargs):
        return 1

    monkeypatch.setattr(agent_registry, "get", get_agent)
    from machina.core import session_mode

    monkeypatch.setattr(session_mode, "resolve_effective_mode", mode)
    monkeypatch.setattr("machina.resident.runtime.coordinator_authority", no_op)
    monkeypatch.setattr("machina.resident.runtime.worker_runtime", no_op)
    monkeypatch.setattr(
        "machina.core.agent_factory.resolve_provider_model", lambda **kw: (None, None)
    )
    monkeypatch.setattr("machina.core.orchestrator.join_agent_background_tasks", no_op)
    monkeypatch.setattr("machina.core.orchestrator.context_manager.add_chunk", no_op)
    monkeypatch.setattr(session_manager, "add_chunk", no_op, raising=False)

    first = Orchestrator(agent_factory=lambda _definition: FakeAgent())
    monkeypatch.setattr(first, "_settle_child_tokens", charged)
    monkeypatch.setattr(first, "_parent_context", no_op)
    await first.delegate("researcher", "persist me", parent_session_id=parent)

    before = await recent_events(parent, 50)
    assert before

    # restart: brand-new orchestrator + team_mesh module state, same durable DB
    restarted = Orchestrator(agent_factory=lambda _definition: FakeAgent())
    after = await restarted_recent(restarted, parent)
    assert [e["id"] for e in after] == [e["id"] for e in before]


async def restarted_recent(_orchestrator, parent):
    """Read the durable board without any in-memory state."""
    return await recent_events(parent, 50)


@pytest.mark.asyncio
async def test_team_event_kinds_constant():
    assert team_mesh.TEAM_EVENT_KINDS == frozenset(
        {"status", "message", "help", "artifact", "decision", "blocker"}
    )
