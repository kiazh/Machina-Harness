"""Live ACP client orchestration against the real fixture ACP agent server."""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from machina.acp_client import (
    AcpAgentSpec,
    AcpClientError,
    AcpClientManager,
    AcpPermissionBridge,
    BoundedUpdateStream,
    ExternalAcpSession,
    choose_permission_outcome,
    classify_acp_tool,
    configured_agent_specs,
    discover_acp_agents,
    normalize_permission_options,
    permission_policy_action,
    resolve_agent_spec,
    scrubbed_acp_env,
    validate_command,
)

FIXTURE = str((Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py").resolve())


def _spec(name: str = "fixture") -> AcpAgentSpec:
    return AcpAgentSpec(name=name, command=(sys.executable, FIXTURE), vendor="test")


def _option_id(response) -> str | None:
    outcome = getattr(response, "outcome", None)
    option = getattr(outcome, "option_id", None) or getattr(outcome, "optionId", None)
    if option:
        return str(option)
    if outcome is not None and getattr(outcome, "outcome", None) == "cancelled":
        return "cancelled"
    return None


def test_discovery_validation_and_scrubbed_env(monkeypatch: pytest.MonkeyPatch) -> None:
    configured = [{"name": "fixture", "command": ["python", "server.py"]}]
    assert configured_agent_specs(configured)[0].command == ("python", "server.py")
    assert configured_agent_specs([{"name": "BAD NAME", "command": ["python"]}]) == []
    assert configured_agent_specs([{"name": "x", "command": "not-a-list"}]) == []
    found = discover_acp_agents(configured=configured, which=lambda name: f"/bin/{name}")
    names = {row["name"] for row in found}
    assert {
        "fixture",
        "machina",
        "opencode",
        "claude-code",
        "codex",
        "hermes",
        "antigravity",
    } <= names
    fixture_row = next(row for row in found if row["name"] == "fixture")
    assert fixture_row["found"] is True and fixture_row["configured"] is True
    missing = discover_acp_agents(configured=[], which=lambda name: None)
    assert all(row["found"] is False for row in missing)
    spec = resolve_agent_spec("OpenCode")
    assert spec.name == "opencode" and spec.command == ("opencode", "acp")
    antigravity_spec = resolve_agent_spec("antigravity")
    assert antigravity_spec.command == ("agy", "acp") and antigravity_spec.vendor == "google"
    with pytest.raises(AcpClientError):
        resolve_agent_spec("nope")
    with pytest.raises(AcpClientError):
        validate_command("python -c 'print(1)'")
    env = scrubbed_acp_env(
        {
            "PATH": "/usr/bin",
            "HOME": "/tmp/home",
            "OPENROUTER_API_KEY": "sk-secret",
            "MACHINA_API_KEY": "machina-secret",
            "GH_TOKEN": "gh-secret",
        }
    )
    assert env["PATH"] == "/usr/bin"
    assert "OPENROUTER_API_KEY" not in env
    assert "MACHINA_API_KEY" not in env
    assert "GH_TOKEN" not in env


def test_permission_policy_pure_kernels() -> None:
    assert classify_acp_tool("read") == "read"
    assert classify_acp_tool("search") == "read"
    assert classify_acp_tool("edit") == "write"
    assert classify_acp_tool("delete") == "write"
    assert classify_acp_tool("execute") == "execute"
    assert classify_acp_tool("fetch") == "network"
    assert classify_acp_tool(None, "bash", "Run shell") == "execute"
    assert classify_acp_tool("other", "unknown", "mystery") == "other"
    assert permission_policy_action("ask", "read", allow_read=True) == "allow"
    assert permission_policy_action("ask", "read", allow_read=False) == "ask"
    assert permission_policy_action("ask", "execute") == "ask"
    assert permission_policy_action("ask", "write") == "ask"
    assert permission_policy_action("deny", "read") == "deny"
    assert permission_policy_action("allow", "execute") == "allow"
    options = normalize_permission_options(
        [
            SimpleNamespace(option_id="a1", kind="allow_once", name="Allow"),
            SimpleNamespace(option_id="a2", kind="allow_always", name="Always"),
            SimpleNamespace(option_id="r1", kind="reject_once", name="Reject"),
        ]
    )
    assert choose_permission_outcome(options, "approved") == {"kind": "selected", "optionId": "a1"}
    assert choose_permission_outcome(options, "approved_always") == {
        "kind": "selected",
        "optionId": "a2",
    }
    assert choose_permission_outcome(options, "denied") == {"kind": "selected", "optionId": "r1"}
    assert choose_permission_outcome([], "approved") == {"kind": "cancelled"}
    # A bounded update stream never blocks producers and discloses drops.
    stream = BoundedUpdateStream(maxsize=2)
    assert stream.push({"n": 1}) == "append"
    assert stream.push({"n": 2}) == "append"
    assert stream.push({"n": 3}) == "drop_oldest"
    assert stream.qsize() == 2
    assert stream.dropped == 1
    stream.close()


@pytest.mark.asyncio
async def test_fixture_agent_session_lifecycle_streaming_and_teardown() -> None:
    session = ExternalAcpSession(_spec(), cwd="/tmp", update_queue_size=32)
    await session.start()
    assert session.state == "ready"
    assert session.init_response is not None
    assert session.process_alive() is True
    pid = session.process_id
    assert pid
    session_id = await session.new_session()
    assert session_id.startswith("fixture-session-")
    result = await session.prompt(session_id, "ECHO hello from fixture agent")
    assert result["stopReason"] == "end_turn"
    assert result["text"] == "hello from fixture agent"
    assert result["external"] is True and result["untrusted"] is True
    kinds = [event["type"] for event in result["events"]]
    assert "tool_call" in kinds and "text" in kinds and "tool_update" in kinds
    assert all(event.get("untrusted") is True for event in result["events"])
    # Prompt state + bounded history are visible for panels/clients.
    assert session.prompt_state["running"] is False
    assert session.prompt_state["stopReason"] == "end_turn"
    assert session.history and len(session.history) <= 200
    # Request-level error is surfaced honestly, never as success.
    crashed = await session.prompt(session_id, "CRASH")
    assert crashed["stopReason"] in ("refusal", "failed")
    assert any(event.get("type") == "error" for event in crashed["events"])
    # Another prompt works after an agent error.
    again = await session.prompt(session_id, "ping")
    assert again["text"].startswith("fixture:ping")
    stats = await session.close()
    assert stats["state"] == "closed" and stats["processAlive"] is False
    assert session.process_alive() is False
    # Teardown is idempotent.
    second = await session.close()
    assert second["state"] == "closed"
    # The child process is actually gone (not a zombie we forgot to reap).
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:  # pragma: no cover - process should have exited
        pytest.fail("fixture ACP agent process survived teardown")


@pytest.mark.asyncio
async def test_timeout_cancel_steer_backpressure_and_concurrent_updates() -> None:
    session = ExternalAcpSession(_spec(), cwd="/tmp", update_queue_size=4, prompt_timeout=30.0)
    await session.start()
    session_id = await session.new_session()
    # Timeout cancels the agent turn and returns a cancelled terminal.
    timed = await session.prompt(session_id, "SLOW", timeout=0.25)
    assert timed["timedOut"] is True
    assert timed["stopReason"] == "cancelled"

    # External cancel notification stops a waiting turn cleanly.
    async def cancel_soon() -> None:
        await asyncio.sleep(0.1)
        await session.cancel(session_id)

    canceller = asyncio.create_task(cancel_soon())
    stopped = await session.prompt(session_id, "SLOW", timeout=10.0)
    await canceller
    assert stopped["stopReason"] == "cancelled"
    assert "cancelled-cleanly" in stopped["text"]
    # Backpressure: slow consumer with a tiny queue drops oldest updates and discloses it.
    slow = ExternalAcpSession(_spec(), cwd="/tmp", update_queue_size=3)
    await slow.start()
    slow_sid = await slow.new_session()
    seen = 0
    done_event: dict = {}
    async for event in slow.prompt_stream(slow_sid, "MANY"):
        if event.get("type") == "done":
            done_event = event
            break
        seen += 1
        if seen <= 15:
            await asyncio.sleep(0.01)
    assert done_event["stopReason"] == "end_turn"
    assert done_event["backpressureDropped"] > 0, "bounded queue must disclose dropped updates"
    assert seen < 1000
    # Concurrent updates + completion: prompt still settles and history is bounded.
    final = await slow.prompt(slow_sid, "MANY")
    assert final["stopReason"] == "end_turn"
    assert len(slow.history) <= 200
    # Concurrent prompts on one ACP session are refused (no interleaved streams).
    busy_session = ExternalAcpSession(_spec(), cwd="/tmp")
    await busy_session.start()
    busy_sid = await busy_session.new_session()
    first = asyncio.create_task(busy_session.prompt(busy_sid, "MANY"))
    await asyncio.sleep(0.02)
    with pytest.raises(AcpClientError) as busy:
        await busy_session.prompt(busy_sid, "ping")
    assert busy.value.code == "acp.prompt_busy"
    await first
    for live in (slow, busy_session, session):
        await live.close()


@pytest.mark.asyncio
async def test_manager_background_prompt_steer_history_and_close() -> None:
    spec = _spec()
    # Direct manager session using a temporary registry entry.
    session = ExternalAcpSession(spec, cwd="/tmp", update_queue_size=32)
    await session.start()
    sid = await session.new_session()
    manager = AcpClientManager()
    # Inject the live fixture under a manager key for action tests.
    key = "acp_fixture"
    manager._sessions[key] = session
    # Prompt-start surfaces running state; a second prompt queues as a steer.
    started = await manager.start_prompt(key, "SLOW", acp_session_id=sid)
    assert started["started"] is True
    await asyncio.sleep(0.05)
    status = await manager.status(key)
    assert status["promptState"]["running"] is True
    steered = await manager.steer_prompt(key, "ECHO steering applied", acp_session_id=sid)
    assert steered["queued"] is True
    assert session.prompt_state["pendingSteer"] is True
    # Cancel the running SLOW turn; the queued steer then executes automatically.
    await manager.cancel(key, acp_session_id=sid)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status = await manager.status(key)
        if (
            not status["promptState"]["running"]
            and "steering applied" in status["promptState"]["text"]
        ):
            break
        await asyncio.sleep(0.05)
    assert "steering applied" in status["promptState"]["text"]
    kinds = [event.get("type") for event in status["history"]]
    assert "text" in kinds and "done" in kinds
    # Close tears the process down and removes the session.
    closed = await manager.close(key)
    assert closed["state"] == "closed"
    with pytest.raises(AcpClientError):
        manager.get(key)


def test_permission_bridge_handler_and_policy_modes() -> None:
    from acp.schema import PermissionOption

    options = [
        PermissionOption(option_id="allow-1", name="Allow once", kind="allow_once"),
        PermissionOption(option_id="allow-always-1", name="Always", kind="allow_always"),
        PermissionOption(option_id="reject-1", name="Reject", kind="reject_once"),
    ]
    read_decision = asyncio.run(
        AcpPermissionBridge(mode="ask", allow_read=True).resolve(
            "s1", {"toolCallId": "c1", "kind": "read", "title": "Read file"}, options
        )
    )
    assert _option_id(read_decision) == "allow-1"
    deny_decision = asyncio.run(
        AcpPermissionBridge(mode="deny").resolve(
            "s1", {"toolCallId": "c1", "kind": "read", "title": "Read file"}, options
        )
    )
    assert _option_id(deny_decision) == "reject-1"
    # ask + execute goes through an approval record and handler verdict (never auto-allowed).
    seen: list[dict] = []

    def handler(record, tool_call, opts):
        seen.append({"record": record, "opts": opts})
        return "approved"

    approved = asyncio.run(
        AcpPermissionBridge(mode="ask", handler=handler, cwd="/tmp").resolve(
            "s1", {"toolCallId": "c2", "kind": "execute", "title": "Run command"}, options
        )
    )
    assert _option_id(approved) == "allow-1"
    assert seen and seen[0]["record"]["proposal"] is not None

    def deny_handler(record, tool_call, opts):
        del record, tool_call, opts
        return False

    denied = asyncio.run(
        AcpPermissionBridge(mode="ask", handler=deny_handler, cwd="/tmp").resolve(
            "s1", {"toolCallId": "c3", "kind": "edit", "title": "Edit file"}, options
        )
    )
    assert _option_id(denied) == "reject-1"


@pytest.mark.asyncio
async def test_permission_bridge_fixture_agent_approve_deny_timeout_durable(
    disposable_postgres,
) -> None:
    from machina.core.session import session_manager
    from machina.db.connection import db as shared_db
    from machina.permissions import store as approval_store

    previous = shared_db._pool
    shared_db._pool = disposable_postgres._pool
    try:
        session = await session_manager.create(title="ACP approvals")
        agent = ExternalAcpSession(
            _spec(),
            cwd="/tmp",
            bridge=AcpPermissionBridge(
                mode="ask", timeout=5.0, session_id=str(session.id), turn_id="acp:test", cwd="/tmp"
            ),
        )
        await agent.start()
        acp_sid = await agent.new_session()
        # Approve flow: prompt pauses on durable approval; operator resolves approved.
        task = asyncio.create_task(agent.prompt(acp_sid, "PERMISSION"))
        pending: list[dict] = []
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            pending = await approval_store.list_pending(str(session.id))
            if pending:
                break
            await asyncio.sleep(0.05)
        assert pending, "external permission request must create a durable Machina approval"
        record = pending[0]
        assert record["operation"] == "acp.external.request"
        assert record["turn_id"] == "acp:test"
        full = await approval_store.get_approval(record["request_id"])
        assert full is not None
        assert full["digest"] and full["proposal"]
        resolved = await approval_store.resolve_decision(
            record["request_id"], "approved", principal="operator"
        )
        assert resolved is not None and resolved["status"] == "approved"
        result = await task
        assert result["text"] == "permission:allow-1"
        # Deny flow.
        task = asyncio.create_task(agent.prompt(acp_sid, "PERMISSION"))
        pending = []
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            pending = await approval_store.list_pending(str(session.id))
            if pending:
                break
            await asyncio.sleep(0.05)
        assert pending
        await approval_store.resolve_decision(
            pending[0]["request_id"], "denied", principal="operator"
        )
        result = await task
        assert result["text"] == "permission:reject-1"
        # Timeout flow: bridge cancels the pending approval row (no orphan card).
        agent.bridge.timeout = 0.2
        result = await agent.prompt(acp_sid, "PERMISSION")
        assert result["text"] == "permission:reject-1"
        assert await approval_store.list_pending(str(session.id)) == []
        await agent.close()
    finally:
        shared_db._pool = previous
