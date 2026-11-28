"""Peer mailbox contracts, including the SQL scope on a temporary PostgreSQL database."""

import asyncio
import importlib
import json
import uuid
from types import SimpleNamespace

import pytest

from machina.core.exceptions import ToolError
from machina.core.parent_questions import find_parent_channel, parent_question_scope
from machina.tools import agents

mailbox = importlib.import_module("machina.tools.peer_message")


@pytest.mark.asyncio
async def test_detached_worker_can_resume_parent_questions_during_status_wait():
    parent_id, worker_id, other_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async def complete(*_args, **_kwargs):
        return SimpleNamespace(content="Use the baseline scenario.", usage={"total_tokens": 7})

    parent = SimpleNamespace(_call_llm_with_retry=complete)
    detached = asyncio.Event()

    async def ask():
        await detached.wait()
        channel = await find_parent_channel(worker_id, parent_id)
        assert channel is not None
        return await channel.answer(worker_id, "Verify the change", "Which scenario?")

    with parent_question_scope(parent, parent_id):
        worker = asyncio.create_task(ask())
    with parent_question_scope(parent, parent_id, worker=str(worker_id)) as scope:
        assert await find_parent_channel(other_id, parent_id) is None
        detached.set()
        assert await asyncio.wait_for(worker, timeout=1) == "Use the baseline scenario."
        assert scope is not None and scope.tokens == 7


@pytest.mark.asyncio
async def test_peer_message_requires_owned_active_session():
    with pytest.raises(ToolError, match="active agent session"):
        await mailbox.peer_message("inbox")


@pytest.mark.asyncio
async def test_running_siblings_exchange_messages(disposable_postgres, monkeypatch):
    database = disposable_postgres
    parent, other_parent = [
        await database.fetchval("INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id")
        for _ in range(2)
    ]
    sender, recipient, unrelated, fork, expired = [
        await database.fetchval(
            """INSERT INTO sessions
                 (agent_id,parent_session_id,is_fork,claim_owner,claim_kind,claim_expires_at)
               VALUES ($1,$2,$3,'worker-turn','turn',now()+interval '1 minute') RETURNING id""",
            agent,
            owner,
            is_fork,
        )
        for agent, owner, is_fork in (
            ("coder", parent, False),
            ("researcher", parent, False),
            ("researcher", other_parent, False),
            ("coder", parent, True),
            ("researcher", parent, False),
        )
    ]
    for worker, owner, name in (
        (sender, parent, "coder"),
        (recipient, parent, "researcher"),
        (unrelated, other_parent, "researcher"),
        (fork, parent, "coder"),
        (expired, parent, "researcher"),
    ):
        await database.execute(
            "INSERT INTO agent_messages (child_session_id,session_id,from_agent,to_agent,status,task) "
            "VALUES ($1,$2,'harness',$3,'running','Check the editor spec')",
            worker,
            owner,
            name,
        )

    await database.execute("UPDATE sessions SET claim_expires_at=now() WHERE id=$1", expired)
    monkeypatch.setattr(mailbox, "db", database)
    monkeypatch.setattr(agents, "db", database)
    session_token = agents.current_session_id.set(sender)
    agent_token = agents.current_agent_id.set("coder")
    try:
        assert json.loads(await mailbox.peer_message("list")) == {
            "peers": [
                {
                    "session_id": str(recipient),
                    "agent": "researcher",
                    "assignment": "Check the editor spec",
                }
            ]
        }
        for denied in (unrelated, fork, sender, expired):
            with pytest.raises(ToolError, match="running sibling"):
                await mailbox.peer_message("send", str(denied), "test")

        async def complete(messages, tools, session_id, **kwargs):
            assert tools == []
            assert session_id == parent
            assert "Check the editor spec" in messages[-1]["content"]
            assert "Which scenario?" in messages[-1]["content"]
            return SimpleNamespace(content="Verify restart.", usage={"total_tokens": 42})

        with parent_question_scope(
            SimpleNamespace(_call_llm_with_retry=complete), parent, "Keep drafts"
        ) as questions:
            assert json.loads(
                await mailbox.peer_message("ask_parent", message="Which scenario?")
            ) == {"parent_reply": "Verify restart."}
            assert questions is not None and questions.tokens == 42
            rejected = agents.current_session_id.set(fork)
            try:
                with pytest.raises(ToolError, match="running child"):
                    await mailbox.peer_message("ask_parent", message="Which scenario?")
            finally:
                agents.current_session_id.reset(rejected)
        assert json.loads(await mailbox.peer_message("send", str(recipient), "Check spec A"))[
            "queued"
        ]
        assert json.loads(await mailbox.peer_message("inbox")) == {"untrusted_peer_messages": []}

        await database.execute("DELETE FROM sessions WHERE id = $1", sender)
        agents.current_session_id.set(recipient)
        agents.current_agent_id.set("researcher")
        [message] = json.loads(await mailbox.peer_message("inbox"))["untrusted_peer_messages"]
        assert message["sender_session_id"] == str(sender)
        assert message["message"] == "Check spec A"
        await database.execute("DELETE FROM sessions WHERE id = $1", recipient)
        assert await database.fetchval("SELECT count(*) FROM delegation_peer_messages") == 0
    finally:
        agents.current_session_id.reset(session_token)
        agents.current_agent_id.reset(agent_token)


@pytest.mark.asyncio
async def test_detached_maki_worker_deduplicates_and_bounds_queued_questions(
    disposable_postgres, monkeypatch
):
    from machina.resident import store

    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(mailbox, "db", database)
    monkeypatch.setattr(agents, "db", database)
    parent = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(parent))
    worker = await database.fetchval(
        """INSERT INTO sessions
             (agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('coder',$1,'worker-turn','turn',now()+interval '1 minute') RETURNING id""",
        parent,
    )
    await database.execute(
        "INSERT INTO agent_messages (child_session_id,session_id,from_agent,to_agent,status,task) "
        "VALUES ($1,$2,'harness','coder','running','Check the editor spec')",
        worker,
        parent,
    )
    session_token = agents.current_session_id.set(worker)
    agent_token = agents.current_agent_id.set("coder")
    try:
        seeded = json.loads(await mailbox.peer_message("ask_parent", message="Which report?"))
        questions = ["Which report?", "Which report?", "Which workflow?", "Which profile?"]
        results = [
            json.loads(result)
            for result in await asyncio.gather(
                *(mailbox.peer_message("ask_parent", message=question) for question in questions)
            )
        ]
        ids = [result.get("message_id") for result in results]
        assert len({identifier for identifier in ids if identifier is not None}) == 2
        assert ids[0] == ids[1] == seeded["message_id"]
        assert await database.fetchval("SELECT count(*) FROM delegation_peer_messages") == 2
    finally:
        agents.current_session_id.reset(session_token)
        agents.current_agent_id.reset(agent_token)


@pytest.mark.asyncio
async def test_maki_can_answer_a_queued_question_only_for_its_live_worker(
    disposable_postgres, monkeypatch
):
    from machina.resident import store
    from machina.tools import resident

    database = disposable_postgres
    monkeypatch.setattr(mailbox, "db", database)
    monkeypatch.setattr(agents, "db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr("machina.resident.life.db", database)
    monkeypatch.setattr("machina.resident.rsi.db", database)
    await database.execute(
        "ALTER TABLE delegation_peer_messages DROP COLUMN question_turn_owner, DROP COLUMN parent_reply"
    )
    await database.execute(
        "UPDATE schema_meta SET value='2026-11-28.6' WHERE key='runtime_schema_version'"
    )
    await database.initialize_runtime_schema()
    coordinator = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    await store.update_profile(session_id=str(coordinator))

    async def child(owner_token):
        child_id = await database.fetchval(
            """INSERT INTO sessions
                (agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
               VALUES ('coder',$1,$2,'turn',clock_timestamp()+interval '1 minute') RETURNING id""",
            coordinator,
            owner_token,
        )
        await database.execute(
            """INSERT INTO agent_messages (child_session_id,session_id,from_agent,to_agent,status,task)
               VALUES ($1,$2,'harness','coder','running','Finish the fixture')""",
            child_id,
            coordinator,
        )
        return child_id

    worker = await child("first")
    other_worker = await child("second")

    async def as_session(session, agent, call, *args, **kwargs):
        session_token = agents.current_session_id.set(session)
        agent_token = agents.current_agent_id.set(agent)
        try:
            return await call(*args, **kwargs)
        finally:
            agents.current_agent_id.reset(agent_token)
            agents.current_session_id.reset(session_token)

    queued = json.loads(
        await as_session(
            worker,
            "coder",
            mailbox.peer_message,
            "ask_parent",
            message="Which version should I test?",
        )
    )
    question_id = queued["message_id"]
    context = await store.resident_context_block(str(coordinator))
    assert f'"questionId": {question_id}' in context
    assert "Which version should I test?" in context
    with pytest.raises(ToolError, match="only to the resident session"):
        await as_session(
            other_worker, "coder", resident.resident_reply_worker, question_id, "Wrong"
        )
    assert "sent" in await as_session(
        coordinator,
        "harness",
        resident.resident_reply_worker,
        question_id,
        "Use the saved version.",
    )
    with pytest.raises(ToolError, match="pending"):
        await as_session(
            coordinator, "harness", resident.resident_reply_worker, question_id, "Do this instead."
        )
    assert "Which version should I test?" not in await store.resident_context_block(
        str(coordinator)
    )
    inbox = json.loads(await as_session(worker, "coder", mailbox.peer_message, "inbox"))
    assert [(entry["id"], entry["message"]) for entry in inbox["untrusted_peer_messages"]] == [
        (question_id, "Use the saved version.")
    ]
    other_box = json.loads(await as_session(other_worker, "coder", mailbox.peer_message, "inbox"))
    assert other_box["untrusted_peer_messages"] == []

    abandoned = json.loads(
        await as_session(
            worker, "coder", mailbox.peer_message, "ask_parent", message="Which revision counts?"
        )
    )
    await database.execute("UPDATE sessions SET claim_owner='retry' WHERE id=$1", worker)
    with pytest.raises(ToolError, match="pending"):
        await as_session(
            coordinator,
            "harness",
            resident.resident_reply_worker,
            abandoned["message_id"],
            "Reply to the old worker.",
        )
    assert "Which revision counts?" not in await store.resident_context_block(str(coordinator))
    inbox = json.loads(await as_session(worker, "coder", mailbox.peer_message, "inbox"))
    assert inbox["untrusted_peer_messages"] == []
