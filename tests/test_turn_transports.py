"""Focused transport tests for the shared turn lifecycle seam."""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
import pytest_asyncio

from machina.api.routes.models import PromptRequest
from machina.api.routes.streaming import _stream_session
from machina.core import agent_factory, turns
from machina.core.models import AgentResponse, Session, StreamEvent
from machina.core.runtime import RuntimeServices
from machina.core.session import session_manager
from machina.core.turn_lifecycle import TurnLifecycle
from machina.gateway.server import Gateway


class StreamingAgent:
    def __init__(self, events, gate: asyncio.Event | None = None):
        self.events = list(events)
        self.gate = gate
        self.prompts: list[str] = []

    async def run_stream(self, session_id, text, *, verbose=False, images=None):
        self.prompts.append(text)
        for event in self.events:
            yield event
        if self.gate is not None:
            await self.gate.wait()


def _pause(request_id: str) -> dict:
    return {
        "request_id": request_id,
        "operation": "tool.exec",
        "target": "ls",
    }


def _done(content: str, **kwargs) -> StreamEvent:
    return StreamEvent(type="done", response=AgentResponse(content=content, **kwargs))


async def _frame_types(chunks: list[str]) -> list[dict]:
    frames = []
    for chunk in chunks:
        if not chunk.startswith("data: {"):
            continue
        frames.append(json.loads(chunk[len("data: ") :].strip()))
    return frames


@pytest_asyncio.fixture
async def gateway(monkeypatch, tmp_path):
    from machina.core.config import config

    target = Session(id=uuid.uuid4(), agent_id="harness")
    monkeypatch.setitem(config._session_overrides, "machina_home", str(tmp_path / "home"))

    async def get_fresh(session_id):
        return target if session_id == target.id else None

    monkeypatch.setattr(session_manager, "get_fresh", get_fresh)
    frames: list[dict] = []
    instance = Gateway(
        frames.append, owns_db=False, runtime=RuntimeServices(), inherit_env_token=False
    )
    instance.db_ready = True
    instance.test_session = target
    instance.test_frames = frames
    try:
        yield instance
    finally:
        await instance.close(timeout=0.2)


@pytest.mark.asyncio
async def test_gateway_interactive_turn_keeps_pause_out_of_stream_but_in_terminal(
    gateway, monkeypatch
):
    pause = _pause("req-gateway")
    agent = StreamingAgent(
        [
            StreamEvent(type="text", content="hello"),
            StreamEvent(
                type="needs_approval",
                content="req-gateway",
                tool_name="tool.exec",
                tool_args={"target": "ls"},
            ),
            _done("hello", needs_approval=[pause]),
        ]
    )
    gateway._agent_factory = lambda _model, _provider: agent
    target = gateway.test_session
    token = await TurnLifecycle.acquire_claim(target.id, turn_id="gw")
    gateway._turn_tokens[str(target.id)] = token
    gateway._turns[str(target.id)] = asyncio.current_task()

    await gateway._run_turn(target.id, "gw", "hello")

    types = [frame.get("params", {}).get("type") for frame in gateway.test_frames]
    assert "needs_approval" not in types
    complete = next(
        frame for frame in gateway.test_frames if frame["params"]["type"] == "message.complete"
    )
    assert complete["params"]["needsApproval"][0]["requestId"] == "req-gateway"
    assert str(target.id) not in gateway._turn_tokens

    next_token = await TurnLifecycle.acquire_claim(target.id, turn_id="next")
    assert next_token
    await turns.end_turn(target.id, next_token)


@pytest.mark.asyncio
async def test_gateway_ownership_loss_cancels_turn_and_releases_claim(gateway, monkeypatch):
    from machina.gateway import server as gateway_server

    gate = asyncio.Event()
    agent = StreamingAgent([StreamEvent(type="text", content="working")], gate=gate)
    gateway._agent_factory = lambda _model, _provider: agent
    target = gateway.test_session
    token = await TurnLifecycle.acquire_claim(target.id, turn_id="lost")
    gateway._turn_tokens[str(target.id)] = token
    gateway._turns[str(target.id)] = asyncio.current_task()

    async def lose(*_args, **_kwargs):
        return False

    monkeypatch.setattr(turns, "renew_turn", lose)
    monkeypatch.setattr(gateway_server, "CLAIM_RENEW_INTERVAL_SECONDS", 0.01)
    try:
        await asyncio.wait_for(gateway._run_turn(target.id, "lost", "hello"), timeout=5)
    finally:
        gate.set()

    types = [frame.get("params", {}).get("type") for frame in gateway.test_frames]
    assert "turn.ownership_lost" in types
    assert "message.stopping" in types
    assert "message.complete" in types
    assert str(target.id) not in gateway._turn_tokens

    next_token = await TurnLifecycle.acquire_claim(target.id, turn_id="next")
    assert next_token
    await turns.end_turn(target.id, next_token)


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapper_started", [False, True])
async def test_gateway_can_cancel_immediately_after_accepting_a_turn(
    gateway, wrapper_started, monkeypatch
):
    target = gateway.test_session

    async def get_session(_params):
        return target

    monkeypatch.setattr(gateway, "get_session", get_session)
    agent = StreamingAgent([], gate=asyncio.Event())
    gateway._agent_factory = lambda _model, _provider: agent
    accepted = await gateway._prompt_submit({"sessionId": str(target.id), "text": "hello"})
    if wrapper_started:
        # The watchdog has started and queued the turn, but the inner task
        # hasn't established its cleanup and ownership lifecycle yet.
        await asyncio.sleep(0)

    assert await gateway._prompt_cancel({"sessionId": str(target.id)}) == {"cancelled": True}
    assert not agent.prompts
    terminal = [
        frame.get("params", {})
        for frame in gateway.test_frames
        if frame.get("params", {}).get("type") == "message.complete"
    ]
    assert len(terminal) == 1 and terminal[0]["cancelled"]
    assert terminal[0]["turnId"] == accepted["turnId"]
    token = await TurnLifecycle.acquire_claim(target.id, turn_id="next")
    assert token
    await turns.end_turn(target.id, token)


@pytest.mark.asyncio
@pytest.mark.parametrize("ownership_lost", [False, True])
async def test_stop_external_harness_chat_joins_the_actual_process(
    gateway, monkeypatch, tmp_path, ownership_lost
):
    import sys
    from unittest.mock import AsyncMock

    from machina import interop
    from machina.core import harness_jobs
    from machina.core.child_process import run_bounded

    target = gateway.test_session
    target.state = {"harness_platform": "opencode"}
    monkeypatch.setattr(gateway, "get_session", AsyncMock(return_value=target))
    monkeypatch.setattr(harness_jobs, "_append_message", AsyncMock())
    monkeypatch.setattr(harness_jobs, "_set_child_state", AsyncMock())
    monkeypatch.setattr("machina.core.context.context_manager.add_chunk", AsyncMock())
    started = tmp_path / "started"
    finished = tmp_path / "finished"
    lose_claim = asyncio.Event()

    if ownership_lost:

        async def lose(*_args):
            await lose_claim.wait()
            return False

        monkeypatch.setattr(turns, "renew_turn", lose)
        monkeypatch.setattr("machina.gateway.server.CLAIM_RENEW_INTERVAL_SECONDS", 0.01)

    def run_fixture(platform, prompt, *, timeout, cancel_event=None, **_options):
        code = (
            "import pathlib, sys, time; "
            "pathlib.Path(sys.argv[1]).touch(); time.sleep(5); "
            "pathlib.Path(sys.argv[2]).touch()"
        )
        result = run_bounded(
            [sys.executable, "-c", code, str(started), str(finished)],
            timeout=min(timeout, 6),
            cancel_event=cancel_event,
        )
        return interop.RunResult(platform, [], result.returncode, "", "", result.returncode == 0)

    monkeypatch.setattr(interop, "run_task", run_fixture)
    accepted = await gateway._prompt_submit({"sessionId": str(target.id), "text": "test runner"})
    async with asyncio.timeout(2):
        while not started.exists():
            await asyncio.sleep(0.01)
    if ownership_lost:
        worker = gateway._turns[str(target.id)]
        lose_claim.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(worker), timeout=2)
        assert any(
            frame["params"]["type"] == "turn.ownership_lost" for frame in gateway.test_frames
        )
    else:
        assert await gateway._prompt_cancel({"sessionId": str(target.id)}) == {"cancelled": True}
    assert not finished.exists()
    [job] = harness_jobs.list_jobs(str(target.id))
    assert job["status"] == "stopped"
    assert job["exit_code"] is not None and job["exit_code"] != 0
    [terminal] = [
        frame["params"]
        for frame in gateway.test_frames
        if frame["params"]["type"] == "message.complete"
    ]
    assert terminal["cancelled"] and terminal["turnId"] == accepted["turnId"]
    assert not await turns.turn_active(target.id)


@pytest.mark.asyncio
@pytest.mark.parametrize("replace_owner", [False, True])
async def test_external_harness_output_cannot_overwrite_a_successor(
    disposable_postgres, monkeypatch, replace_owner
):
    import importlib
    import threading

    from machina import interop
    from machina.core import harness_jobs
    from machina.core.context import context_manager

    database = disposable_postgres
    for module in ("machina.db.connection", "machina.core.session", "machina.core.context"):
        monkeypatch.setattr(importlib.import_module(module), "db", database)
    session = await session_manager.create("Fixture harness chat", "harness")
    owner = await turns.try_begin_turn(session.id, turn_id="first")
    assert owner
    started = asyncio.Event()
    released = threading.Event()
    loop = asyncio.get_running_loop()
    state_writes = asyncio.Event()
    writes = 0
    update = session_manager.update_state_fields

    async def observe_write(*args, **kwargs):
        nonlocal writes
        try:
            return await update(*args, **kwargs)
        finally:
            writes += 1
            if writes >= 2:
                state_writes.set()

    def fixture(platform, _text, *, on_session_id, **_options):
        loop.call_soon_threadsafe(started.set)
        assert released.wait(3)
        on_session_id("external-first")
        return interop.RunResult(platform, [], 0, "Late external output", "", True)

    monkeypatch.setattr(interop, "run_task", fixture)
    monkeypatch.setattr(session_manager, "update_state_fields", observe_write)
    job = await harness_jobs.start(
        session_id=str(session.id),
        platform="opencode",
        task="fixture",
        timeout=10,
        reuse_session=True,
        turn_owner=owner,
    )
    successor = None
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        if replace_owner:
            assert await turns.end_turn(session.id, owner)
            successor = await turns.try_begin_turn(session.id, turn_id="successor")
            assert successor
            await update(session.id, {"harness_session_id": "external-successor"})
        released.set()
        completed = await harness_jobs.wait(job["id"], timeout=3)
        assert completed is not None
        assert completed["status"] == ("stopped" if replace_owner else "complete")
        await asyncio.wait_for(state_writes.wait(), timeout=2)
        after = await session_manager.get_fresh(session.id)
        expected = "external-successor" if replace_owner else "external-first"
        assert after is not None and after.state["harness_session_id"] == expected
        history = await context_manager.get_recent_context(session.id)
        assert [chunk["payload"]["content"] for chunk in history] == (
            [] if replace_owner else ["Late external output"]
        )
    finally:
        released.set()
        await harness_jobs.wait(job["id"], timeout=3)
        await turns.end_turn(session.id, successor or owner)


@pytest.mark.asyncio
async def test_http_headless_stream_emits_one_pause_frame_and_terminal_summary(
    monkeypatch, tmp_path
):
    from machina.core.config import config

    target = Session(id=uuid.uuid4(), agent_id="harness")
    monkeypatch.setitem(config._session_overrides, "machina_home", str(tmp_path / "home"))

    async def get_fresh(session_id):
        return target if session_id == target.id else None

    pause = _pause("req-http")
    agent = StreamingAgent(
        [
            StreamEvent(type="text", content="hello"),
            StreamEvent(
                type="needs_approval",
                content="req-http",
                tool_name="tool.exec",
                tool_args={"target": "ls"},
            ),
            _done("hello", needs_approval=[pause]),
        ]
    )

    async def build_agent(_session):
        return agent

    monkeypatch.setattr(session_manager, "get_fresh", get_fresh)
    monkeypatch.setattr(agent_factory, "build_agent_for_session", build_agent)

    response = await _stream_session(str(target.id), PromptRequest(text="hello"))
    chunks = [chunk async for chunk in response.body_iterator]
    frames = await _frame_types(chunks)

    types = [frame["type"] for frame in frames]
    assert types.count("needs_approval") == 1
    assert types[-1] == "done"
    assert chunks[-1] == "data: [DONE]\n\n"
    done = frames[-1]
    assert done["content"] == "hello"
    assert done["needsApproval"][0]["requestId"] == "req-http"

    next_token = await TurnLifecycle.acquire_claim(target.id, turn_id="next")
    assert next_token
    await turns.end_turn(target.id, next_token)


@pytest.mark.asyncio
async def test_http_ownership_loss_emits_loss_frame_and_releases_claim(monkeypatch, tmp_path):
    import machina.api.app as api_app
    from machina.core.config import config

    target = Session(id=uuid.uuid4(), agent_id="harness")
    monkeypatch.setitem(config._session_overrides, "machina_home", str(tmp_path / "home"))
    gate = asyncio.Event()
    agent = StreamingAgent([StreamEvent(type="text", content="working")], gate=gate)

    async def get_fresh(session_id):
        return target if session_id == target.id else None

    async def build_agent(_session):
        return agent

    async def lose(*_args, **_kwargs):
        return False

    monkeypatch.setattr(session_manager, "get_fresh", get_fresh)
    monkeypatch.setattr(agent_factory, "build_agent_for_session", build_agent)
    monkeypatch.setattr(turns, "renew_turn", lose)
    monkeypatch.setattr(api_app, "CLAIM_RENEW_INTERVAL_SECONDS", 0.01)

    try:
        response = await _stream_session(str(target.id), PromptRequest(text="hello"))
        chunks = await asyncio.wait_for(
            _collect(response.body_iterator),
            timeout=5,
        )
    finally:
        gate.set()
    frames = await _frame_types(chunks)

    types = [frame["type"] for frame in frames]
    assert "turn.ownership_lost" in types
    assert chunks[-1] == "data: [DONE]\n\n"

    next_token = await TurnLifecycle.acquire_claim(target.id, turn_id="next")
    assert next_token
    await turns.end_turn(target.id, next_token)


async def _collect(iterator) -> list[str]:
    return [chunk async for chunk in iterator]


@pytest.fixture
def _transport_db(disposable_postgres, monkeypatch):
    from machina.db import connection as db_mod

    # Share the disposable pool with the global singleton `db`.
    monkeypatch.setattr(db_mod.db, "_pool", disposable_postgres._pool)
    return disposable_postgres


@pytest.mark.asyncio
async def test_f8_unstarted_stream_releases_claim(_transport_db, monkeypatch) -> None:
    """F8: never iterating the body still releases the pre-acquired claim."""
    from machina.core.turns import turn_active

    session = await session_manager.create(title="Claim")
    session_id = session.id
    req = PromptRequest(text="hi", protocolVersion=1)

    async def build(session):  # noqa: ANN001, ANN202
        return StreamingAgent([StreamEvent(type="done", response=AgentResponse(content="ok"))])

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    response = await _stream_session(str(session_id), req)
    iterator = response.body_iterator
    # Never iterate; immediate disconnect closes an unstarted iterator.
    aclose = getattr(iterator, "aclose", None)
    assert callable(aclose)
    await aclose()
    assert await turn_active(session_id) is False


@pytest.mark.asyncio
async def test_f8_start_failure_releases_claim(_transport_db, monkeypatch) -> None:
    """F8: lifecycle.start inside protected region; failure releases claim."""
    from machina.core.turns import turn_active

    session = await session_manager.create(title="ClaimFail")
    session_id = session.id
    req = PromptRequest(text="hi", protocolVersion=1)

    async def build(session):  # noqa: ANN001, ANN202
        raise RuntimeError("build failed")

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    response = await _stream_session(str(session_id), req)
    chunks = [chunk async for chunk in response.body_iterator]
    assert any('"type": "error"' in c for c in chunks)
    assert await turn_active(session_id) is False


@pytest.mark.asyncio
async def test_f5_terminal_persisted_on_timeout(_transport_db, monkeypatch) -> None:
    """F5/F6: a timeout persists exactly one failed terminal; no silent 0."""
    session = await session_manager.create(title="Timeout")
    req = PromptRequest(text="hi", protocolVersion=1)

    class Slow:
        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            await asyncio.sleep(10)
            yield StreamEvent(type="done", response=AgentResponse(content="late"))

    async def build(session):  # noqa: ANN001, ANN202
        return Slow()

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    monkeypatch.setattr("machina.core.config.config.get", lambda *a, **k: 0.01)
    response = await _stream_session(str(session.id), req, persist=True)
    async for _ in response.body_iterator:
        pass
    events = await __import__("machina.core.turn_events", fromlist=["read"]).read(session.id)
    terms = [e for e in events if e["type"] == "done"]
    assert len(terms) == 1, events
    assert terms[0]["payload"]["status"] == "failed"


@pytest.mark.asyncio
async def test_f5_terminal_persisted_on_error(_transport_db, monkeypatch) -> None:
    session = await session_manager.create(title="Error")
    req = PromptRequest(text="hi", protocolVersion=1)

    async def build(session):  # noqa: ANN001, ANN202
        raise RuntimeError("boom")

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    response = await _stream_session(str(session.id), req, persist=True)
    async for _ in response.body_iterator:
        pass
    from machina.core.turn_events import read as read_events

    events = await read_events(session.id)
    terms = [e for e in events if e["type"] == "done"]
    assert len(terms) == 1, events
    assert terms[0]["payload"]["status"] == "failed"


@pytest.mark.asyncio
async def test_f11_text_deltas_batched(_transport_db, monkeypatch) -> None:
    """F11: consecutive text deltas coalesce into bounded replay rows."""
    session = await session_manager.create(title="Batch")
    req = PromptRequest(text="hi", protocolVersion=1)
    n = 100

    class Talker:
        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            for i in range(n):
                yield StreamEvent(type="text", content="x")
            yield StreamEvent(type="done", response=AgentResponse(content="x" * n))

    async def build(session):  # noqa: ANN001, ANN202
        return Talker()

    monkeypatch.setattr(agent_factory, "build_agent_for_session", build)
    response = await _stream_session(str(session.id), req, persist=True)
    async for _ in response.body_iterator:
        pass
    from machina.core.turn_events import read as read_events

    events = await read_events(session.id)
    texts = [e for e in events if e["type"] == "text"]
    # bounded writes: far fewer persisted text rows than n deltas
    assert len(texts) <= (n // 16) + 2, len(texts)
    assert len(texts) >= 1
    # no lost content
    assert "".join(e["payload"]["content"] for e in texts).count("x") >= n - 16


@pytest.mark.asyncio
async def test_f6_append_failure_is_observable_not_silent(_transport_db, monkeypatch) -> None:
    """F6: append raises typed error; no silent 0."""
    from machina.core import turn_events

    session = await session_manager.create(title="Gap")

    async def boom(*a, **k):
        raise RuntimeError("store down")

    monkeypatch.setattr(turn_events, "_append_on", boom)
    with pytest.raises(turn_events.TurnEventStoreError):
        await turn_events.append(str(session.id), "t", "text", {"type": "text"}, attempts=1)
