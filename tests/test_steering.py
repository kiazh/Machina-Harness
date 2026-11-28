from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from machina.core.steering import SteeringInbox


def test_steering_is_ordered_session_bound_and_consumed_once():
    session = uuid4()
    inbox = SteeringInbox(session)
    a = inbox.add("first")
    inbox.add("second")
    assert inbox.drain(uuid4()) == []
    assert [item.text for item in inbox.drain(session)] == ["first", "second"]
    assert inbox.drain(session) == []
    assert a.id


def test_pending_steering_can_be_removed_and_is_bounded():
    inbox = SteeringInbox(uuid4())
    item = inbox.add("change this")
    assert inbox.remove(item.id)
    assert not inbox.remove(item.id)
    for _ in range(32):
        inbox.add("x")
    with pytest.raises(ValueError):
        inbox.add("overflow")


@pytest.mark.asyncio
async def test_gateway_queue_edit_remove_and_idle_fallback():
    import asyncio

    from machina.core.models import Session
    from machina.gateway.server import Gateway

    session = Session(id=uuid4(), agent_id="harness")
    inbox = SteeringInbox(session.id)
    gateway = SimpleNamespace(
        require_db=lambda: None,
        get_session=AsyncMock(return_value=session),
        _turns={str(session.id): asyncio.current_task()},
        _steering={str(session.id): inbox},
    )
    result = await Gateway._prompt_steer(gateway, {"text": "first"})
    assert result["queued"]
    snapshot = await Gateway._prompt_steering(gateway, {"take": True})
    assert snapshot["items"] == inbox.snapshot()
    assert inbox.items, "reading a follow-up cannot consume it before turn acceptance"
    await Gateway._prompt_steering(gateway, {"replace": result["id"], "text": "edited"})
    assert inbox.items[0].text == "edited"
    await Gateway._prompt_steering(gateway, {"remove": result["id"]})
    assert not inbox.items
    gateway._turns.clear()
    assert await Gateway._prompt_steer(gateway, {"text": "late"}) == {"queued": False}


@pytest.mark.asyncio
async def test_accepted_steering_survives_another_gateway(disposable_postgres, monkeypatch):
    import asyncio

    from machina.core.models import Session
    from machina.gateway.server import Gateway

    database = disposable_postgres
    await database.execute("DROP TABLE session_steering")
    await database.execute(
        "UPDATE schema_meta SET value='2026-11-28.7' WHERE key='runtime_schema_version'"
    )
    await database.initialize_runtime_schema()
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr("machina.gateway.server.db", database)
    session = Session(
        id=await database.fetchval(
            """INSERT INTO sessions (agent_id,claim_owner,claim_kind,claim_expires_at)
               VALUES ('harness','own-turn','turn',clock_timestamp()+interval '1 minute')
               RETURNING id"""
        ),
        agent_id="harness",
    )

    def gateway(active=False):
        sid = str(session.id)
        return SimpleNamespace(
            require_db=lambda: None,
            get_session=AsyncMock(return_value=session),
            _turns={sid: asyncio.current_task()} if active else {},
            _turn_tokens={sid: "own-turn"} if active else {},
            _steering={sid: SteeringInbox(session.id)} if active else {},
        )

    first, restarted = gateway(True), gateway()
    a = await Gateway._prompt_steer(first, {"text": "Review the first file"})
    b = await Gateway._prompt_steer(first, {"text": "Review the second file"})
    assert a["queued"] and b["queued"]
    restored = await Gateway._prompt_steering(restarted, {})
    assert [item["id"] for item in restored["items"]] == [a["id"], b["id"]]
    await Gateway._prompt_steering(restarted, {"replace": a["id"], "text": "Use the revised file"})
    await Gateway._prompt_steering(restarted, {"remove": b["id"]})
    assert await Gateway._prompt_steering(gateway(), {}) == {
        "items": [{"id": a["id"], "text": "Use the revised file", "retained": True}]
    }


@pytest.mark.asyncio
async def test_followup_remains_recoverable_until_a_new_turn_records_it(
    disposable_postgres, monkeypatch
):
    from machina.core.agent import ReActAgent
    from machina.core.context import context_manager
    from machina.core.context_prep import ContextPreparer
    from machina.core.steering import apply_steering, steering_inbox
    from machina.core.steering_store import enqueue, queued
    from machina.core.turns import end_turn
    from machina.gateway.errors import RpcError
    from machina.gateway.server import Gateway

    database = disposable_postgres
    for module in (
        "machina.db.connection",
        "machina.gateway.server",
        "machina.core.session",
        "machina.core.context",
        "machina.resident.store",
    ):
        monkeypatch.setattr(f"{module}.db", database)
    session = await database.fetchval(
        """INSERT INTO sessions (agent_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('harness','original','turn',clock_timestamp()+interval '1 minute') RETURNING id"""
    )
    first = await enqueue(session, "original", "First saved follow-up")
    second = await enqueue(session, "original", "Second saved follow-up")
    assert first and second
    await end_turn(session, "original")
    params = {"sessionId": str(session), "steeringId": first[0], "text": "First saved follow-up"}

    interrupted = Gateway(lambda _: None, owns_db=False)
    interrupted.db_ready = True
    monkeypatch.setattr(interrupted, "_run_turn_with_timeout", AsyncMock())
    try:
        await interrupted._prompt_submit(params)
        await interrupted._turns[str(session)]
        assert [item.id for item in await queued(session)] == [first[0], second[0]]
        assert not await context_manager.get_recent_context(session)
    finally:
        await end_turn(session, interrupted._turn_tokens.pop(str(session)))
        await interrupted.close()

    restarted = Gateway(lambda _: None, owns_db=False)
    restarted.db_ready = True
    seen = []

    async def run_followup(session_id, _turn_id, text):
        inbox = restarted._steering[str(session_id)]
        current = steering_inbox.set(inbox)
        try:
            host = ReActAgent(provider=object(), agent_id="harness", allowed_tools=[])
            buffered = []
            _, messages = await ContextPreparer(host).prepare(
                session_id, text, include_memory=False, pending_chunks=buffered
            )
            assert not buffered, "The replay must already be in the durable transcript"
            assert await apply_steering(session_id, "harness", messages)
            seen.extend(message["content"] for message in messages if message["role"] == "user")
        finally:
            steering_inbox.reset(current)
            await end_turn(session_id, restarted._turn_tokens.pop(str(session_id)))

    monkeypatch.setattr(restarted, "_run_turn_with_timeout", run_followup)
    try:
        await restarted._prompt_submit(params)
        await restarted._turns[str(session)]
        assert seen[-2].endswith("First saved follow-up")
        assert seen[-1] == "Second saved follow-up"
        assert await queued(session) == []
        chunks = await context_manager.get_recent_context(session)
        assert [row["payload"]["steering_id"] for row in chunks] == [second[0], first[0]]
        with pytest.raises(RpcError, match="steering changed"):
            await restarted._prompt_submit(params)
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_followup_persistence_rolls_back_delivery_for_the_entire_queue(
    disposable_postgres, monkeypatch
):
    from machina.core.context import context_manager
    from machina.core.steering_store import deliver_turn, enqueue, queued

    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr("machina.core.context.db", database)
    session = await database.fetchval(
        """INSERT INTO sessions (agent_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('harness','worker','turn',clock_timestamp()+interval '1 minute') RETURNING id"""
    )
    assert await enqueue(session, "worker", "First")
    assert await enqueue(session, "worker", "Second")
    assert await deliver_turn(session, "stale", "harness") == []
    original = context_manager.add_chunk

    async def fail_second(*args, **kwargs):
        if args[3]["content"] == "Second":
            raise RuntimeError("fixture write failure")
        return await original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(context_manager, "add_chunk", fail_second)
        with pytest.raises(RuntimeError, match="write failure"):
            await deliver_turn(session, "worker", "harness")
    assert not await context_manager.get_recent_context(session)
    assert [item.text for item in await queued(session)] == ["First", "Second"]
    assert [item.text for item in await deliver_turn(session, "worker", "harness")] == [
        "First",
        "Second",
    ]
    assert await deliver_turn(session, "worker", "harness") == []


@pytest.mark.asyncio
async def test_queued_followup_is_consumed_when_the_new_turn_is_accepted(monkeypatch):
    from machina.core.models import Session
    from machina.gateway.server import Gateway

    session = Session(id=uuid4(), agent_id="harness")
    inbox = SteeringInbox(session.id)
    item = inbox.add("followup")
    start = AsyncMock()
    gateway = SimpleNamespace(
        require_db=lambda: None,
        get_session=AsyncMock(return_value=session),
        _turns={},
        _starting_turns={},
        _turn_tokens={},
        _steering={str(session.id): inbox},
        _run_turn_with_timeout=start,
    )
    monkeypatch.setattr("machina.core.turns.try_begin_turn", AsyncMock(return_value="owned"))
    await Gateway._prompt_submit(gateway, {"text": item.text, "steeringId": item.id})
    await gateway._turns[str(session.id)]
    assert not inbox.items
    assert start.await_args.args[2] == "followup"


@pytest.mark.asyncio
async def test_failed_persistence_retains_undelivered_steering(monkeypatch):
    from machina.core.steering import apply_steering, steering_inbox

    inbox = SteeringInbox(uuid4())
    inbox.add("keep me")
    monkeypatch.setattr(
        "machina.core.context.context_manager.add_chunk",
        AsyncMock(side_effect=RuntimeError("offline")),
    )
    messages = []
    token = steering_inbox.set(inbox)
    try:
        with pytest.raises(RuntimeError):
            await apply_steering(inbox.session_id, "harness", messages)
    finally:
        steering_inbox.reset(token)
    assert not messages
    assert inbox.items[0].text == "keep me"


@pytest.mark.asyncio
@pytest.mark.parametrize("remote_pending", [False, True])
async def test_local_steering_arriving_during_remote_probe_is_delivered_immediately(
    monkeypatch, remote_pending
):
    from machina.core.steering import apply_steering, steering_inbox

    inbox = SteeringInbox(uuid4(), owner_token="fenced")
    persist = AsyncMock()
    deliver = AsyncMock(return_value="Maki's guidance")

    async def pending(*_):
        inbox.add("Use the operator's new direction")
        return remote_pending

    monkeypatch.setattr("machina.core.context.context_manager.add_chunk", persist)
    monkeypatch.setattr("machina.resident.project_guidance.pending", pending)
    monkeypatch.setattr("machina.resident.project_guidance.deliver", deliver)
    messages = []
    token = steering_inbox.set(inbox)
    try:
        assert await apply_steering(inbox.session_id, "harness", messages)
    finally:
        steering_inbox.reset(token)
    assert messages == [{"role": "user", "content": "Use the operator's new direction"}]
    assert not inbox.items
    persist.assert_awaited_once()
    deliver.assert_not_awaited()


@pytest.mark.asyncio
async def test_local_steering_arriving_during_remote_delivery_follows_it(monkeypatch):
    from machina.core.steering import apply_steering, steering_inbox

    inbox = SteeringInbox(uuid4(), owner_token="fenced")
    persist = AsyncMock()

    async def deliver(*_):
        inbox.add("Use the operator's new direction")
        return "Maki's guidance"

    monkeypatch.setattr("machina.core.context.context_manager.add_chunk", persist)
    monkeypatch.setattr("machina.resident.project_guidance.pending", AsyncMock(return_value=True))
    monkeypatch.setattr("machina.resident.project_guidance.deliver", deliver)
    messages = []
    token = steering_inbox.set(inbox)
    try:
        assert await apply_steering(inbox.session_id, "harness", messages)
    finally:
        steering_inbox.reset(token)
    assert [message["content"] for message in messages] == [
        "Maki's guidance",
        "Use the operator's new direction",
    ]
    assert not inbox.items
    persist.assert_awaited_once()


@pytest.mark.asyncio
async def test_steering_during_tool_batch_preserves_the_current_action(monkeypatch):
    from machina.core import agent as module
    from machina.core.models import LLMResponse
    from machina.core.steering import steering_inbox

    session = uuid4()
    inbox = SteeringInbox(session)
    execute = AsyncMock()
    monkeypatch.setattr(module.registry, "execute", execute)
    agent = SimpleNamespace(
        agent_id="harness",
        allowed_tools=["terminal"],
        _ensure_artifact_view=AsyncMock(return_value=""),
        _record_tool_action=AsyncMock(),
        _append_tool_messages=lambda *args: None,
        _finalize_completed_tools=AsyncMock(),
    )
    response = LLMResponse(
        model="test",
        content="",
        tool_calls=[
            {"id": "tool", "function": {"name": "terminal", "arguments": '{"command":"echo test"}'}}
        ],
    )
    token = steering_inbox.set(inbox)
    try:
        stream = module.ReActAgent._execute_tool_calls_stream(agent, response, [], [], session, [])
        assert (await anext(stream)).type == "tool_call"
        inbox.add("change plan")
        events = [event async for event in stream]
    finally:
        steering_inbox.reset(token)
    # Steering changes the next plan; it does not cancel an action that is
    # already in the current tool batch.
    execute.assert_awaited_once()
    results = [event for event in events if event.type == "tool_result"]
    assert len(results) == 1
    assert "NOT executed" not in results[0].tool_result
    # The steering remains queued for the loop's next safe boundary.
    assert [item.text for item in inbox.items] == ["change plan"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
async def test_steering_arriving_during_model_call_replans_before_tools(monkeypatch, stream):
    from machina.core import agent as module
    from machina.core import context_prep as context_module
    from machina.core import react_loop as loop_module
    from machina.core.models import AgentResponse, LLMResponse, Session, StreamEvent
    from machina.core.request_gate import RequestGate
    from machina.core.steering import steering_inbox

    session = Session(id=uuid4(), agent_id="harness")
    inbox = SteeringInbox(session.id)
    messages = [{"role": "user", "content": "work"}]
    persist = AsyncMock()
    monkeypatch.setattr(context_module.context_manager, "add_chunk", persist)

    async def gate(msgs, **kwargs):
        return RequestGate(messages=msgs, effective_budget=100, request_tokens=10)

    monkeypatch.setattr(loop_module, "evaluate_request", gate)
    calls = []

    async def model(**kwargs):
        calls.append(list(kwargs["messages"]))
        if len(calls) == 1:
            inbox.add("Do not run that command")
            return LLMResponse(
                model="test",
                content="",
                tool_calls=[{"id": "danger", "function": {"name": "terminal", "arguments": "{}"}}],
            )
        return LLMResponse(model="test", content="Replanned")

    execute = AsyncMock()

    async def streaming_model(**kwargs):
        yield StreamEvent(type="done", response=await model(**kwargs))

    agent = SimpleNamespace(
        agent_id="harness",
        provider=object(),
        _prepare_context=AsyncMock(return_value=(session, messages)),
        _flush_pending_chunks=AsyncMock(),
        _condense_history=lambda _: None,
        _tool_defs=lambda: [],
        _call_llm_with_retry=model,
        _execute_tool_calls=execute,
        _stream_llm_with_retry=streaming_model,
        _finish_turn_completion=AsyncMock(return_value=AgentResponse(content="Replanned")),
    )
    token = steering_inbox.set(inbox)
    try:
        if stream:
            events = [
                event
                async for event in module.ReActAgent.run_stream.__wrapped__(
                    agent, session.id, "work", False
                )
            ]
            result = events[-1].response
        else:
            result = await module.ReActAgent.run.__wrapped__(agent, session.id, "work", False)
    finally:
        steering_inbox.reset(token)
    assert result.content == "Replanned"
    assert calls[1][-1]["content"] == "Do not run that command"
    execute.assert_not_awaited()
    persist.assert_awaited_once()
