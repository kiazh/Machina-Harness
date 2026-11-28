import uuid
from types import SimpleNamespace

import pytest

from machina.core.exceptions import ToolError
from machina.resident import runtime, store
from machina.tools import agents, resident


@pytest.mark.asyncio
async def test_maki_handoff_uses_the_existing_owned_harness_session(
    disposable_postgres, monkeypatch
):
    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.session.db", disposable_postgres)

    async def session(title):
        return await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id,title) VALUES ('harness',$1) RETURNING id", title
        )

    maki, project, unrelated = [
        await session(title) for title in ("Maki", "Existing project", "Private project")
    ]
    await store.update_profile(session_id=str(maki))
    await disposable_postgres.execute(
        "UPDATE sessions SET claim_owner='owner', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id IN ($1,$2)",
        project,
        unrelated,
    )
    gateway = SimpleNamespace(turn_running=lambda _id: False)
    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    try:
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_project_direct(str(project), "Run the focused tests")
        grant = await store.create_grant(
            operations=["harness.project.steer"], sessions=[str(project)]
        )
        reply = await resident.resident_project_direct(str(project), "Run the focused tests")
        queued = await disposable_postgres.fetchrow(
            "SELECT receipt,guidance FROM resident_project_guidance WHERE session_id=$1", project
        )
        assert str(queued["receipt"]) in reply
        assert queued["guidance"] == "Run the focused tests"
        for denied in (unrelated, uuid.uuid4()):
            with pytest.raises(ToolError):
                await resident.resident_project_direct(str(denied), "Continue")
        await store.revoke_grant(grant["id"])
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_project_direct(str(project), "Continue")
    finally:
        runtime.turn_gateway.reset(gateway_token)
        agents.current_session_id.reset(turn)


@pytest.mark.asyncio
async def test_handoff_grants_project_and_steers_the_gateway_queue(
    disposable_postgres, monkeypatch
):
    from machina.core.steering import SteeringInbox, apply_steering, steering_inbox
    from machina.gateway.features.resident import resident_project_handoff
    from machina.gateway.server import Gateway

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.session.db", disposable_postgres)
    monkeypatch.setattr("machina.core.context.db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id, title) VALUES ('harness',$1) RETURNING id", title
        )
        for title in ("Resident", "Coding project")
    ]
    await store.update_profile(session_id=str(maki))
    project = SimpleNamespace(
        id=target, agent_id="harness", status="active", is_fork=False, parent_session_id=None
    )
    sent = []

    async def load(params):
        assert params["sessionId"] == str(target)
        return project

    async def submit(params):
        sent.append(params)
        return {"turnId": "handoff-turn"}

    async def ensure():
        return await store.get_profile(), SimpleNamespace(id=maki)

    monkeypatch.setattr(runtime, "ensure_session", ensure)
    await disposable_postgres.execute(
        "UPDATE sessions SET claim_owner='owner', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id=$1",
        target,
    )
    inbox = SteeringInbox(target, owner_token="owner")
    gateway = SimpleNamespace(
        require_db=lambda: None,
        _local_only=True,
        get_session=load,
        turn_running=lambda sid: sid == target,
        _prompt_submit=submit,
        _steering={str(target): inbox},
        _turns={str(target): SimpleNamespace(done=lambda: False)},
    )

    receipt = await resident_project_handoff(
        gateway, {"sessionId": str(target), "minutes": 60, "goal": "Finish the tests"}
    )
    assert receipt["turnId"] == "handoff-turn"
    grant = await store.get_grant(receipt["grantId"])
    assert grant["scope"]["sessions"] == [str(target)]
    assert sent[0]["sessionId"] == str(maki)
    assert str(target) in sent[0]["text"]
    assert "Finish the tests" in sent[0]["text"]

    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    inbox_token = steering_inbox.set(inbox)
    try:
        await Gateway._prompt_steer(
            gateway, {"sessionId": str(target), "text": "Operator guidance"}
        )
        await resident.resident_project_direct(str(target), "Worker guidance")
        messages = []
        assert await apply_steering(target, "harness", messages)
        assert messages[-1]["content"] == "Operator guidance"
        assert await apply_steering(target, "harness", messages)
        assert "Worker guidance" in messages[-1]["content"]
        await disposable_postgres.execute(
            "UPDATE sessions SET claim_owner=NULL, claim_kind=NULL, claim_expires_at=NULL WHERE id=$1",
            target,
        )
        gateway.turn_running = lambda _id: False
        reply = await resident.resident_project_direct(str(target), "Review the test results")
        assert "handoff-turn" in reply
        assert sent[-1] == {"sessionId": str(target), "text": "Review the test results"}
    finally:
        steering_inbox.reset(inbox_token)
        runtime.turn_gateway.reset(gateway_token)
        agents.current_session_id.reset(turn)


@pytest.mark.asyncio
async def test_project_approval_requires_the_reviewed_digest_and_an_explicit_session(
    disposable_postgres,
    monkeypatch,
):
    from machina.permissions import store as permission_store
    from machina.permissions.policy import build_request

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    proposal = await permission_store.create_approval(
        build_request(operation="file.write", agent_id="harness", session_id=str(target)), "tui"
    )
    request_id, digest = proposal["request_id"], proposal["digest"]
    await store.create_grant(operations=["file.write"])
    turn = agents.current_session_id.set(maki)
    try:
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_proxy_resolve(request_id, "approved", digest)
        grant = await store.create_grant(
            operations=["file.write"], sessions=[str(target)], max_actions=1
        )
        with pytest.raises(ToolError, match="Inspect"):
            await resident.resident_proxy_resolve(request_id, "approved", "wrong-digest")
        assert (await permission_store.get_approval(request_id))["status"] == "pending"
        assert "approved" in await resident.resident_proxy_resolve(request_id, "approved", digest)
        assert (await permission_store.get_approval(request_id))["status"] == "approved"
        assert (await store.get_grant(grant["id"]))["actions_used"] == 1
    finally:
        agents.current_session_id.reset(turn)


@pytest.mark.asyncio
async def test_remote_steering_delivers_once_to_the_owner_and_respects_revocation(
    disposable_postgres,
    monkeypatch,
):
    from machina.core.context import context_manager
    from machina.core.steering import SteeringInbox, apply_steering, steering_inbox
    from machina.resident import project_guidance

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.context.db", disposable_postgres)
    maki, target = [
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
        for _ in range(2)
    ]
    await store.update_profile(session_id=str(maki))
    await disposable_postgres.execute(
        "UPDATE sessions SET claim_owner='active', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id=$1",
        target,
    )
    grant = await store.create_grant(operations=["harness.project.steer"], sessions=[str(target)])
    receipt = await project_guidance.enqueue(maki, target, "Continue the tests")
    assert receipt
    messages = []
    stale = steering_inbox.set(SteeringInbox(target, owner_token="old"))
    try:
        assert not await apply_steering(target, "harness", messages)
    finally:
        steering_inbox.reset(stale)
    inbox = SteeringInbox(target, owner_token="active")
    token = steering_inbox.set(inbox)
    try:
        inbox.add("Operator goes first")
        assert await apply_steering(target, "harness", messages)
        assert messages[-1]["content"] == "Operator goes first"
        assert await apply_steering(target, "harness", messages)
        assert "Continue the tests" in messages[-1]["content"]
        assert not await apply_steering(target, "harness", messages)

        await project_guidance.enqueue(maki, target, "Should be revoked")
        await store.revoke_grant(grant["id"])
        assert not await apply_steering(target, "harness", messages)
        chunks = await context_manager.get_recent_context(target)
        assert sum(receipt in str(chunk["payload"]) for chunk in chunks) == 1
        assert "Should be revoked" not in str(chunks)
    finally:
        steering_inbox.reset(token)
