"""The desktop bridge uses durable exact-request approval and a fenced worker."""

import asyncio
import sys
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio

from machina.permissions.policy import build_request, decide


@pytest.fixture(autouse=True)
def _macos_desktop_validation_host(monkeypatch):
    """Action/sequence validation is pure; delivery itself stays macOS-only."""
    monkeypatch.setattr("machina.resident.platform_support.is_macos", lambda: True)


def test_focused_press_still_requires_review_in_full_mode():
    from machina.resident.desktop import action_spec

    request = build_request(
        **action_spec({"bundle": "com.example.fixture", "label": "Start timer"}),
        tool="resident_desktop_press",
        mode="full",
    )
    assert decide(request).verdict == "pending"
    assert "Start timer" in request.content_preview


def test_native_navigation_is_bound_to_one_reviewed_web_address():
    from machina.core.exceptions import ToolError
    from machina.resident.desktop import sequence_spec

    def request_for(url):
        return build_request(
            **sequence_spec(
                {
                    "bundle": "com.google.Chrome",
                    "steps": [{"action": "navigate", "url": url}, {"action": "read"}],
                }
            ),
            tool="resident_desktop_run",
            mode="full",
        )

    first = request_for("https://www.youtube.com/results?search_query=machina")
    second = request_for("https://www.youtube.com/results?search_query=maki")
    assert decide(first).verdict == "pending"
    assert "search_query=machina" in first.content_preview
    assert second.digest != first.digest
    for url in (
        "file:///Users/fixture/private",
        "javascript:alert(1)",
        "https://person@example.test/",
        "https://example.test:99999/",
        "https:///missing-host",
        "https://example.test/%invalid",
        "https://example.test/a b",
        "https://example.test\\host/",
    ):
        with pytest.raises(ToolError, match="Invalid desktop step"):
            request_for(url)


@pytest_asyncio.fixture
async def worker_session(disposable_postgres, monkeypatch):
    from machina.db import connection
    from machina.tools import agents

    database = disposable_postgres
    monkeypatch.setattr(connection, "db", database)
    monkeypatch.setattr(agents, "db", database)
    parent = await database.fetchval(
        "INSERT INTO sessions(agent_id) VALUES ('harness') RETURNING id"
    )
    worker = await database.fetchval(
        """INSERT INTO sessions(agent_id,parent_session_id,claim_owner,claim_kind,claim_expires_at)
           VALUES ('harness',$1,'worker-owner','turn',now()+interval '1 minute') RETURNING id""",
        parent,
    )
    await database.execute(
        "INSERT INTO resident_profile(profile_key,session_id) VALUES ('default',$1)", parent
    )
    await database.execute(
        """INSERT INTO agent_messages(session_id,child_session_id,from_agent,to_agent,status,task)
           VALUES ($1,$2,'harness','harness','running','Press the named control')""",
        parent,
        worker,
    )

    return database, worker


@pytest.mark.asyncio
async def test_only_one_notch_can_claim_the_live_worker_action(worker_session):
    from machina.resident import desktop

    database, worker = worker_session

    async def enqueue(approval, owner="worker-owner"):
        await database.execute(
            """INSERT INTO permission_approvals(request_id,session_id,agent_id,principal,operation,target,digest,status)
               VALUES ($1,$2,'harness','notch','tool.resident_desktop_press','','digest','claimed')""",
            approval,
            worker,
        )
        return await desktop.enqueue(
            worker, owner, approval, "digest", "com.example.fixture", "Start timer"
        )

    assert await enqueue("invalid-owner", "old-owner") is None
    action = await enqueue("approved")
    assert (await desktop.pending())[0]["id"] == str(action)
    first, second = await asyncio.gather(desktop.claim(action), desktop.claim(action))
    assert (first or second) and not (first and second)
    token = first or second
    assert not await desktop.finish(action, uuid.uuid4(), "pressed")
    assert await desktop.finish(action, token, "pressed")
    assert not await desktop.finish(action, token, "pressed")
    assert await desktop.outcome(action) == "pressed"

    paused = await enqueue("paused")
    await database.execute("UPDATE resident_profile SET paused=true")
    assert await desktop.claim(paused) is None
    await database.execute("UPDATE resident_profile SET paused=false")
    cancelled = await enqueue("cancelled")
    await desktop.cancel(cancelled)
    assert await desktop.claim(cancelled) is None
    stopped_before_dispatch = await enqueue("stopped-before-dispatch")
    await desktop.interrupt(stopped_before_dispatch)
    assert await desktop.outcome(stopped_before_dispatch) == "cancelled"
    assert await desktop.claim(stopped_before_dispatch) is None
    stopped_after_claim = await enqueue("stopped-after-claim")
    claimed_token = await desktop.claim(stopped_after_claim)
    assert claimed_token
    await desktop.interrupt(stopped_after_claim)
    assert await desktop.outcome(stopped_after_claim) == "unknown"
    assert not await desktop.active(stopped_after_claim, claimed_token)
    assert not await desktop.finish(stopped_after_claim, claimed_token, "pressed")
    await desktop.interrupt(action)
    assert await desktop.outcome(action) == "pressed"
    expired = await enqueue("expired")
    await database.execute(
        "UPDATE resident_desktop_actions SET expires_at=now() WHERE id=$1", expired
    )
    assert await desktop.claim(expired) is None
    revoked = await enqueue("revoked")
    await database.execute(
        "UPDATE permission_approvals SET status='cancelled' WHERE request_id='revoked'"
    )
    assert await desktop.claim(revoked) is None
    changed_owner = await enqueue("changed-owner")
    await database.execute("UPDATE sessions SET claim_owner='another-turn' WHERE id=$1", worker)
    assert await desktop.claim(changed_owner) is None


@pytest.mark.macos_only
@pytest.mark.skipif(sys.platform != "darwin", reason="requires the macOS worker policy")
@pytest.mark.asyncio
async def test_reviewed_worker_tool_round_trips_through_local_rpc(worker_session, monkeypatch):
    from fastapi import HTTPException

    from machina.api.routes import rpc
    from machina.api.routes.models import RpcRequest
    from machina.gateway.features import METHODS
    from machina.permissions import store
    from machina.permissions.broker import PermissionBroker, set_approval_handler
    from machina.resident import desktop
    from machina.tools import agents
    from machina.tools.resident import resident_desktop_press

    _, worker = worker_session
    agent_token = agents.current_agent_id.set("harness")
    session_token = agents.current_session_id.set(worker)
    owner_token = desktop.worker_turn.set((worker, "worker-owner"))

    bundle, label = "com.example.fixture", "Start timer"
    request = build_request(
        **desktop.action_spec({"bundle": bundle, "label": label}),
        mode="ask",
        agent_id="harness",
        session_id=str(worker),
        tool="resident_desktop_press",
    )

    async def approve(card):
        assert label in card["content_preview"]
        assert request.digest.startswith(card["digest"])
        assert await store.resolve_decision(card["request_id"], "approved", "notch")
        return "approved"

    async def run_worker():
        set_approval_handler(approve, principal="notch", turn_id="desktop-fixture")
        await PermissionBroker().guard(request)
        return await resident_desktop_press(bundle, label)

    async def dispatch(method, params, *, local=True):
        async def call(name, args):
            return await METHODS[name](SimpleNamespace(require_db=lambda: None), args)

        monkeypatch.setattr(rpc, "is_notch_token", lambda token: token == "fixture-notch")
        context = SimpleNamespace(
            headers={"x-machina-notch": "fixture-notch"} if local else {},
            app=SimpleNamespace(state=SimpleNamespace(gateway=SimpleNamespace(call=call))),
        )
        return (await rpc.rpc_dispatch(RpcRequest(method=method, params=params), context))["result"]

    task = asyncio.create_task(run_worker())
    try:
        async with asyncio.timeout(5):
            while not (actions := await desktop.pending()):
                if task.done():
                    task.result()
                await asyncio.sleep(0.01)
        action = actions[0]["id"]
        with pytest.raises(HTTPException) as error:
            await dispatch("resident.desktop.claim", {"id": action}, local=False)
        assert error.value.status_code == 401
        claim = await dispatch("resident.desktop.claim", {"id": action})
        assert claim["token"]
        assert await dispatch(
            "resident.desktop.finish", {"id": action, "token": claim["token"], "outcome": "pressed"}
        ) == {"accepted": True}
        assert "macOS accepted one press" in await asyncio.wait_for(task, timeout=3)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        from machina.permissions.broker import set_approval_handler

        set_approval_handler(None)
        desktop.worker_turn.reset(owner_token)
        agents.current_session_id.reset(session_token)
        agents.current_agent_id.reset(agent_token)


def test_desktop_sequence_binds_every_input_to_one_review():
    from machina.core.exceptions import ToolError
    from machina.permissions.tools import action_for_tool

    name = "resident_desktop_run"
    steps = [
        {"action": "open"},
        {"action": "key", "key": "cmd+l"},
        {"action": "type", "text": "youtube"},
        {"action": "key", "key": "return"},
    ]
    params = {"bundle": "com.google.Chrome", "steps": steps}
    req = build_request(**action_for_tool(name, params), tool=name, mode="full")
    assert decide(req).verdict == "pending"
    assert "youtube" in req.content_preview and "com.google.Chrome" in req.content_preview
    changed = {**params, "steps": [*steps, {"action": "click", "x": 200, "y": 320}]}
    assert (
        build_request(**action_for_tool(name, changed), tool=name, mode="full").digest != req.digest
    )
    with pytest.raises(ToolError):
        action_for_tool(name, {**params, "steps": [{"action": "shell", "text": "open Chrome"}]})
    with pytest.raises(ToolError):
        action_for_tool(name, {**params, "steps": [{"action": "click", "x": True, "y": 1}]})


@pytest.mark.asyncio
async def test_desktop_batch_persists_exact_steps_and_revokes_before_next_step(worker_session):
    from machina.resident import desktop

    database, worker = worker_session
    await database.execute(
        """INSERT INTO permission_approvals
           (request_id,session_id,agent_id,principal,operation,target,digest,status)
           VALUES ('batch',$1,'harness','notch','tool.resident_desktop_run','','digest','claimed')""",
        worker,
    )
    steps = [{"action": "open"}, {"action": "key", "key": "cmd+l"}]
    action = await desktop.enqueue(
        worker, "worker-owner", "batch", "digest", "com.google.Chrome", "Desktop sequence", steps
    )
    assert (await desktop.pending())[0]["steps"] == steps
    token = await desktop.claim(action)
    assert token and await desktop.active(action, token)
    assert not await desktop.finish(action, token, "pressed", 1)
    assert not await desktop.finish(action, token, "pressed")
    assert not await desktop.finish(action, token, "changed", 3)
    await database.execute("UPDATE resident_profile SET paused=true")
    assert not await desktop.active(action, token)
    assert await desktop.finish(action, token, "changed", 1)
    assert await desktop.steps_done(action) == 1


@pytest.mark.asyncio
async def test_pending_desktop_lookup_can_find_the_approved_action_beyond_the_first_page(
    worker_session,
):
    from machina.gateway.features.resident_desktop import resident_desktop_pending
    from machina.gateway.local_transport import allow_notch_local
    from machina.resident import desktop

    database, worker = worker_session
    for index in range(5):
        approval = f"approval-{index}"
        await database.execute(
            """INSERT INTO permission_approvals
               (request_id,session_id,agent_id,principal,operation,target,digest,status)
               VALUES ($1,$2,'harness','notch','tool.resident_desktop_press','','digest','claimed')""",
            approval,
            worker,
        )
        action = await desktop.enqueue(
            worker, "worker-owner", approval, "digest", "com.example.fixture", "Start timer"
        )
        await database.execute(
            "UPDATE resident_desktop_actions SET expires_at=now()+make_interval(secs=>$2) WHERE id=$1",
            action,
            20 + index,
        )
    assert "approval-4" not in {row["approvalId"] for row in await desktop.pending()}
    gateway = SimpleNamespace(require_db=lambda: None)
    with allow_notch_local():
        result = await resident_desktop_pending(gateway, {"approvalId": "approval-4"})
        assert await resident_desktop_pending(gateway, {"approvalId": "other"}) == {"actions": []}
    assert [row["approvalId"] for row in result["actions"]] == ["approval-4"]


@pytest.mark.asyncio
async def test_desktop_observation_requires_review_and_is_consumed_once(worker_session):
    from machina.resident import desktop

    database, worker = worker_session
    for request in ("with-read", "read-revoked", "no-read"):
        await database.execute(
            """INSERT INTO permission_approvals
               (request_id,session_id,agent_id,principal,operation,target,digest,status)
               VALUES ($1,$2,'harness','notch','tool.resident_desktop_run','','digest','claimed')""",
            request,
            worker,
        )
    steps = [{"action": "open"}, {"action": "read", "waitMs": 300}]
    assert (
        "waitMs"
        in desktop.sequence_spec({"bundle": "com.google.Chrome", "steps": steps})["content"]
    )
    action = await desktop.enqueue(
        worker,
        "worker-owner",
        "with-read",
        "digest",
        "com.google.Chrome",
        "Desktop sequence",
        steps,
    )
    token = await desktop.claim(action)
    assert await desktop.finish(action, token, "pressed", 2, "Fixture window result")
    assert await desktop.take_observation(action) == "Fixture window result"
    assert await desktop.take_observation(action) is None

    no_read = await desktop.enqueue(
        worker,
        "worker-owner",
        "no-read",
        "digest",
        "com.google.Chrome",
        "Desktop sequence",
        steps[:1],
    )
    token = await desktop.claim(no_read)
    assert not await desktop.finish(no_read, token, "pressed", 1, "Unapproved window contents")
    await desktop.interrupt(no_read)
    assert not await desktop.active(no_read, token)
    assert not await desktop.finish(no_read, token, "pressed", 1)

    revoked = await desktop.enqueue(
        worker,
        "worker-owner",
        "read-revoked",
        "digest",
        "com.google.Chrome",
        "Desktop sequence",
        steps,
    )
    token = await desktop.claim(revoked)
    assert await desktop.finish(revoked, token, "pressed", 2, "Captured before pause")
    await database.execute("UPDATE resident_profile SET paused=TRUE")
    assert await desktop.take_observation(revoked) is None
    assert (
        await database.fetchval(
            "SELECT observation FROM resident_desktop_actions WHERE id=$1", revoked
        )
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["claim", "attach", "read"])
async def test_desktop_action_expiry_is_rechecked_after_lock_wait(worker_session, boundary):
    from machina.resident import desktop

    database, worker = worker_session
    await database.execute(
        """INSERT INTO permission_approvals
           (request_id,session_id,agent_id,principal,operation,target,digest,status)
           VALUES ('expiry-lock',$1,'harness','notch','tool.resident_desktop_run','','digest','claimed')""",
        worker,
    )
    action = await desktop.enqueue(
        worker,
        "worker-owner",
        "expiry-lock",
        "digest",
        "com.example.fixture",
        "Read the fixture window",
        [{"action": "read"}],
    )
    assert action is not None
    if boundary == "claim":
        cutoff = await database.fetchval(
            "UPDATE resident_desktop_actions SET expires_at=clock_timestamp()+interval '2 seconds' "
            "WHERE id=$1 RETURNING expires_at",
            action,
        )
        operation = desktop.claim(action)
    else:
        token = await desktop.claim(action)
        assert token
        if boundary == "read":
            assert await desktop.finish(action, token, "pressed", 1, "Fixture observation")
        cutoff = await database.fetchval(
            "UPDATE sessions SET claim_expires_at=clock_timestamp()+interval '2 seconds' "
            "WHERE id=$1 RETURNING claim_expires_at",
            worker,
        )
        operation = (
            desktop.take_observation(action)
            if boundary == "read"
            else desktop.finish(action, token, "pressed", 1, "Fixture observation")
        )
    task = None
    try:
        async with database.acquire() as blocker, blocker.transaction():
            await blocker.fetchval("SELECT id FROM sessions WHERE id=$1 FOR UPDATE", worker)
            async with database.acquire() as waiting_connection:
                waiting_pid = await waiting_connection.fetchval("SELECT pg_backend_pid()")
            task = asyncio.create_task(operation)
            async with asyncio.timeout(3):
                while not await blocker.fetchval(
                    "SELECT pg_backend_pid()=ANY(pg_blocking_pids($1))", waiting_pid
                ):
                    assert not task.done(), "Desktop operation did not wait for the session row"
                    await asyncio.sleep(0.01)
            await blocker.execute("SELECT pg_sleep_until($1::timestamptz)", cutoff)
        assert not await task
        assert (
            await database.fetchval(
                "SELECT observation FROM resident_desktop_actions WHERE id=$1", action
            )
            is None
        )
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
