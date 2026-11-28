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
    calls = []

    async def steer(params):
        calls.append(("steer", params))
        return {"queued": True, "id": "steering-receipt"}

    async def submit(params):
        calls.append(("submit", params))
        return {"turnId": "submission-receipt"}

    gateway = SimpleNamespace(
        turn_running=lambda _id: True, _prompt_steer=steer, _prompt_submit=submit
    )
    turn = agents.current_session_id.set(maki)
    gateway_token = runtime.turn_gateway.set(gateway)
    try:
        with pytest.raises(ToolError, match="grant"):
            await resident.resident_project_direct(str(project), "Run the focused tests")
        grant = await store.create_grant(
            operations=["harness.project.steer"], sessions=[str(project)]
        )
        reply = await resident.resident_project_direct(str(project), "Run the focused tests")
        assert "steering-receipt" in reply
        assert calls == [("steer", {"sessionId": str(project), "text": "Run the focused tests"})]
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
    from machina.core.steering import SteeringInbox
    from machina.gateway.features.resident import resident_project_handoff
    from machina.gateway.server import Gateway

    monkeypatch.setattr(store, "db", disposable_postgres)
    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr("machina.core.session.db", disposable_postgres)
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
    inbox = SteeringInbox(target)
    gateway = SimpleNamespace(
        require_db=lambda: None,
        _local_only=True,
        get_session=load,
        turn_running=lambda sid: sid == target,
        _prompt_submit=submit,
        _steering={str(target): inbox},
        _turns={str(target): SimpleNamespace(done=lambda: False)},
    )

    async def steer(params):
        return await Gateway._prompt_steer(gateway, params)

    gateway._prompt_steer = steer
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
    try:
        inbox.add("Operator guidance")
        with pytest.raises(ToolError, match="queued guidance"):
            await resident.resident_project_direct(str(target), "Worker guidance")
        assert inbox.drain(target)[0].text == "Operator guidance"
        await resident.resident_project_direct(str(target), "Worker guidance")
        assert inbox.drain(target)[0].text == "Worker guidance"
    finally:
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
