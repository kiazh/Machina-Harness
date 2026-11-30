import asyncio

import pytest

from machina.connectors.models import CallOutcome, ConnectorToolError


def test_connector_scope_survives_refresh_but_changes_with_the_account():
    from machina.connectors.execution import action_scope_target

    target = "mail__archive"
    original = {"id": "mail", "oauth": {"grantId": "account-a", "generation": 1}}
    refreshed = {"id": "mail", "oauth": {"grantId": "account-a", "generation": 2}}
    changed = {"id": "mail", "oauth": {"grantId": "account-b", "generation": 1}}
    assert action_scope_target(original, target) == action_scope_target(refreshed, target)
    assert action_scope_target(original, target) != action_scope_target(changed, target)
    assert action_scope_target(original, target) != action_scope_target(original, "mail__send")


@pytest.mark.asyncio
async def test_application_receipt_prevents_replay_after_uncertainty(
    disposable_postgres, monkeypatch
):
    from machina.connectors import action_receipts

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    root = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    worker = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,parent_session_id,ancestor_session_ids) "
        "VALUES ('harness',$1,ARRAY[$1::uuid]) RETURNING id",
        root,
    )
    applications = []
    started, release = asyncio.Event(), asyncio.Event()

    async def apply():
        applications.append("application submitted")
        started.set()
        await release.wait()
        return CallOutcome(ok=False, outcome_unknown=True, error="response timed out")

    first = asyncio.create_task(
        action_receipts.dispatch_once(str(worker), "listing-123", "digest-a", apply)
    )
    try:
        await asyncio.wait_for(started.wait(), 2)
        concurrent = await action_receipts.dispatch_once(
            str(root), "listing-123", "digest-a", apply
        )
        assert concurrent.outcome_unknown
        assert concurrent.replayed
        with pytest.raises(ConnectorToolError, match="different"):
            await action_receipts.dispatch_once(str(root), "listing-123", "digest-b", apply)
    finally:
        release.set()
        original = await first

    later = await action_receipts.dispatch_once(str(root), "listing-123", "digest-a", apply)
    assert original.receipt_id == concurrent.receipt_id == later.receipt_id
    assert later.outcome_unknown and later.replayed
    assert applications == ["application submitted"]
    status = await action_receipts.receipt_status(root, "listing-123")
    assert status == {
        "receipt_id": original.receipt_id,
        "status": "unknown",
        "verify_in_service": True,
    }
    assert await action_receipts.receipt_status(worker, "listing-123") == status
    unrelated = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    assert await action_receipts.receipt_status(unrelated, "listing-123") == {"status": "missing"}


@pytest.mark.asyncio
async def test_mcp_application_uses_the_same_receipt_and_sends_once(
    disposable_postgres, monkeypatch, tmp_path
):
    import json
    import sys
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from machina.connectors.execution import call_spec
    from machina.connectors.models import ConnectionState, ConnectorConfig, DiscoveredTool
    from machina.connectors.service import ConnectorService
    from machina.permissions import store as permissions
    from machina.permissions.broker import (
        NeedsApproval,
        _turn,
        clear_execution_context,
        permission_broker,
    )
    from machina.permissions.policy import build_request
    from machina.tools import mcp

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    session = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    service = ConnectorService()
    service.registry.add(ConnectorConfig(id="jobs", command=sys.executable))
    service.registry.set_tools(
        "jobs",
        [
            DiscoveredTool(
                "jobs",
                "",
                "apply",
                schema={
                    "type": "object",
                    "properties": {"listing": {"type": "string"}},
                    "required": ["listing"],
                },
            ),
        ],
    )
    connector = SimpleNamespace(
        state=ConnectionState.CONNECTED,
        call_tool=AsyncMock(
            return_value=CallOutcome(ok=True, structured={"confirmation": "JOB-7"})
        ),
    )
    monkeypatch.setattr(service.manager, "connection", lambda _: connector)
    monkeypatch.setattr(mcp, "_service", lambda: service)

    async def scope():
        return "harness", session

    monkeypatch.setattr(mcp, "active_agent_scope", scope)
    call = {"name": "jobs__apply", "arguments": {"listing": "7"}, "receipt_key": "listing-7"}
    proposal = build_request(
        **call_spec(service, call, agent_id="harness"),
        tool="mcp_call",
        mode="full",
        backend="host",
        workspace=str(tmp_path),
        session_id=str(session),
        agent_id="harness",
    )
    await permissions.save_grant(
        {
            "session_id": str(session),
            "agent_id": "harness",
            "mode": "full",
            "capability": "session",
            "digest": "full-mode-session",
        }
    )
    # PA-02: an MCP external send under full session authority still requires
    # the final human confirmation (the full fast path must not bypass it).
    with pytest.raises(NeedsApproval):
        await permission_broker.guard(proposal)
    await permissions.resolve_decision(proposal.request_id, "approved", "tui")
    await permission_broker.guard(proposal)
    try:
        first = json.loads(await mcp.mcp_call(**call))
        replay = json.loads(await mcp.mcp_call(**call))
    finally:
        clear_execution_context()
    assert first["structured"] == {"confirmation": "JOB-7"}
    assert first["receipt_id"] == replay["receipt_id"] and replay["replayed"]
    connector.call_tool.assert_awaited_once_with("apply", {"listing": "7"})

    # A separate gateway can revoke authority while this turn is still
    # holding its cached decision and waiting for a connection slot.
    pending = asyncio.Event()
    wait = asyncio.Semaphore(0)
    connector._harness_call_limit = wait

    def busy_connection(_connector_id):
        pending.set()
        return connector

    monkeypatch.setattr(service.manager, "connection", busy_connection)
    call["receipt_key"] = "listing-7-second-intent"
    proposal = build_request(
        **call_spec(service, call, agent_id="harness"),
        tool="mcp_call",
        mode="full",
        backend="host",
        session_id=str(session),
        agent_id="harness",
    )
    turn = _turn.set("connector-revocation")
    try:
        with pytest.raises(NeedsApproval):
            await permission_broker.guard(proposal)
        await permissions.resolve_decision(proposal.request_id, "approved", "tui")
        await permission_broker.guard(proposal)
        task = asyncio.create_task(mcp.mcp_call(**call))
        await asyncio.wait_for(pending.wait(), 2)
        await disposable_postgres.execute(
            "UPDATE permission_grants SET revoked=TRUE WHERE session_id=$1", session
        )
        await permissions.complete_execution(proposal.request_id, "cancelled")
        permissions.clear_grant_cache()
        wait.release()
        with pytest.raises(ConnectorToolError, match="revoked|expired"):
            await asyncio.wait_for(task, 2)
    finally:
        _turn.reset(turn)
        clear_execution_context()
        permissions.clear_grant_cache()
    connector.call_tool.assert_awaited_once()


@pytest.mark.asyncio
async def test_claimed_connector_approval_respects_resident_revocation(
    disposable_postgres, monkeypatch
):
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request
    from machina.resident import store as resident

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(resident, "db", disposable_postgres)
    session = str(
        await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
        )
    )
    grant = await resident.create_grant(
        operations=["tool.mcp_call"], sessions=[session], max_actions=1
    )
    for granter in (None, str(grant["id"])):
        request = build_request(
            operation="tool.mcp_call",
            tool="mcp_call",
            content="exact connector action",
            agent_id="harness",
            session_id=session,
        )
        await permissions.create_approval(request, "tui")
        assert await resident.resolve_approval(
            request.request_id, "approved", session_id=session, grant_id=granter
        )
        assert await permissions.claim_execution(
            request.request_id, digest=request.digest, session_id=session, agent_id="harness"
        )
        assert await permissions.live_execution_claim(request.request_id, request)
    await resident.revoke_grant(str(grant["id"]))
    assert not await permissions.live_execution_claim(request.request_id, request)


@pytest.mark.asyncio
async def test_review_can_add_one_exact_connector_grant(disposable_postgres, monkeypatch):
    from types import SimpleNamespace

    from machina.connectors.execution import action_scope_target
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request
    from machina.resident import runtime
    from machina.resident import store as resident

    database = disposable_postgres
    monkeypatch.setattr("machina.db.connection.db", database)
    monkeypatch.setattr(resident, "db", database)
    parent = await database.fetchval(
        "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
    )
    worker = await database.fetchval(
        """INSERT INTO sessions (agent_id,parent_session_id)
           VALUES ('harness',$1) RETURNING id""",
        parent,
    )
    await database.execute("INSERT INTO resident_profile (session_id) VALUES ($1)", parent)
    await database.execute(
        """INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,status,task)
           VALUES ($1,$2,'harness','harness','waiting_approval','Archive a fixture message')""",
        parent,
        worker,
    )
    tool = "mail__archive"
    target = action_scope_target({"id": "mail", "oauth": {"grantId": "a"}}, tool)

    async def request_for(target, content):
        request = build_request(
            operation="tool.mcp_call",
            tool="mcp_call",
            network=[target],
            content=content,
            agent_id="harness",
            session_id=str(worker),
        )
        await permissions.create_approval(request, "tui")
        return request

    request = await request_for(target, "Archive fixture message A")
    listed = await resident.family_pending_approvals(str(parent))
    assert listed[0]["request_id"] == request.request_id
    assert listed[0]["can_remember_connector"] is True

    async def ensure_session():
        return await resident.get_profile(), SimpleNamespace(
            id=parent, model=None, provider=None, execution_mode="ask"
        )

    monkeypatch.setattr(runtime, "ensure_session", ensure_session)
    status = await runtime.profile_status(include_approvals=True)
    assert status["pendingApprovals"] == 1
    assert status["approvalCards"] == listed
    assert "approvalCards" not in await runtime.profile_status()

    async def approve(digest):
        return await resident.resolve_connector_with_grant(
            request.request_id, session_id=str(worker), expected_digest=digest
        )

    with pytest.raises(resident.ResidentError, match="changed"):
        await approve("stale")
    assert not await resident.list_grants()

    async with database.acquire() as connection, connection.transaction():
        await connection.execute("SELECT 1 FROM resident_profile FOR UPDATE")
        with pytest.raises(resident.ResidentError, match="changing state"):
            await asyncio.wait_for(approve(request.digest), 2)
    assert not await resident.list_grants()

    first, second = await asyncio.gather(approve(request.digest), approve(request.digest))
    decision, grant = first or second
    assert first is None or second is None
    assert decision["status"] == "approved"
    assert grant["scope"]["targets"] == [target]
    assert grant["scope"]["sessions"] == [str(parent)]
    assert grant["actions_used"] == 1
    assert grant["max_actions"] == 3
    assert len(await resident.list_grants()) == 1

    await database.execute(
        "UPDATE agent_messages SET status='running' WHERE child_session_id=$1", worker
    )
    await database.execute(
        "UPDATE sessions SET claim_owner='fixture', claim_kind='turn', "
        "claim_expires_at=now()+interval '1 minute' WHERE id=$1",
        worker,
    )
    other = action_scope_target({"id": "mail", "oauth": {"grantId": "b"}}, tool)
    assert not await resident.approve_worker_connector(await request_for(other, "Other account"))
    for number in range(2):
        followup = await request_for(target, f"Same account {number}")
        assert await resident.approve_worker_connector(followup) == followup.request_id
    assert not await resident.approve_worker_connector(await request_for(target, "Limit reached"))

    assert await permissions.claim_execution(
        request.request_id, digest=request.digest, session_id=str(worker), agent_id="harness"
    )
    assert await permissions.live_execution_claim(request.request_id, request)
    assert await resident.revoke_grant(grant["id"])
    assert not await permissions.live_execution_claim(request.request_id, request)

    await database.execute("UPDATE sessions SET claim_expires_at=now() WHERE id=$1", worker)
    inactive = await request_for(target, "Expired worker")
    with pytest.raises(resident.ResidentError, match="no longer active"):
        await resident.resolve_connector_with_grant(
            inactive.request_id, session_id=str(worker), expected_digest=inactive.digest
        )
    assert len(await resident.list_grants(active_only=False)) == 1
