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
    from machina.permissions.broker import _turn, clear_execution_context, permission_broker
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
        await permission_broker.guard(proposal)
        task = asyncio.create_task(mcp.mcp_call(**call))
        await asyncio.wait_for(pending.wait(), 2)
        await disposable_postgres.execute(
            "UPDATE permission_grants SET revoked=TRUE WHERE session_id=$1", session
        )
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
