"""Exercise real MCP discovery and a brokered mail action with a local mailbox."""

import json
import sys

import pytest

from machina.core.exceptions import ToolError

MAIL_SERVER = """
import json
import sys
from pathlib import Path

archive = Path(sys.argv[1])
tools = [
    {
        "name": "search",
        "description": "Search synthetic mail",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                        "required": ["query"]},
    },
    {
        "name": "archive",
        "description": "Archive one synthetic message",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                        "required": ["id"]},
    },
]
for line in sys.stdin:
    req = json.loads(line)
    if "id" not in req:
        continue
    method = req["method"]
    if method == "initialize":
        result = {"protocolVersion": req["params"]["protocolVersion"],
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "fixture mailbox", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": tools}
    elif method == "tools/call":
        params = req["params"]
        if params["name"] == "search":
            assert params["arguments"]["query"] == "travel confirmation"
            outcome = {"id": "mail-7", "subject": "Travel confirmation"}
        else:
            assert params["name"] == "archive"
            assert params["arguments"]["id"] == "mail-7"
            with archive.open("a", encoding="utf-8") as f:
                f.write("mail-7" + chr(10))
            outcome = {"id": "mail-7", "archived": True}
        result = {"content": [{"type": "text", "text": json.dumps(outcome)}],
                  "structuredContent": outcome, "isError": False}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": req["id"],
                          "error": {"code": -32601, "message": "Unknown method"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}), flush=True)
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("authority", ["operator", "delegated", "standing"])
async def test_maki_mail_worker_finds_and_archives_one_message(
    disposable_postgres, monkeypatch, tmp_path, authority
):
    from machina.connectors.execution import call_spec
    from machina.connectors.models import ConnectorConfig
    from machina.connectors.service import ConnectorService
    from machina.permissions import broker
    from machina.permissions import store as permissions
    from machina.permissions.policy import build_request
    from machina.resident import store as resident
    from machina.tools import agents, mcp
    from machina.tools.resident import resident_proxy_resolve

    monkeypatch.setattr("machina.db.connection.db", disposable_postgres)
    monkeypatch.setattr(agents, "db", disposable_postgres)
    monkeypatch.setattr(resident, "db", disposable_postgres)
    if authority == "delegated":

        async def no_automatic_grant(_request):
            return None

        monkeypatch.setattr(resident, "approve_worker_connector", no_automatic_grant)
    root = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,title) VALUES ('harness','Maki fixture') RETURNING id"
    )
    worker = await disposable_postgres.fetchval(
        "INSERT INTO sessions (agent_id,parent_session_id,ancestor_session_ids) "
        "VALUES ('researcher',$1,ARRAY[$1::uuid]) RETURNING id",
        root,
    )
    server = tmp_path / "mail.py"
    archive = tmp_path / "archived.txt"
    server.write_text(MAIL_SERVER, encoding="utf-8")
    service = ConnectorService()
    service.registry.add(
        ConnectorConfig(
            id="mailbox",
            command=sys.executable,
            argv=[str(server), str(archive)],
            cwd=str(tmp_path),
            trust="trusted_read",
            tool_allowlist=["search"],
        )
    )
    monkeypatch.setattr(mcp, "_service", lambda: service)
    tokens = [
        (agents.current_session_id, agents.current_session_id.set(worker)),
        (agents.current_agent_id, agents.current_agent_id.set("researcher")),
        (broker._approval_handler, broker._approval_handler.set(None)),
        (broker._execution_context, broker._execution_context.set(None)),
    ]
    try:
        discovered = await service.connect_and_discover("mailbox")
        assert {tool.name for tool in discovered} == {"mailbox__search", "mailbox__archive"}
        assert json.loads(await mcp.mcp_list())["servers"][0]["state"] == "connected"
        assert json.loads(await mcp.mcp_describe("mailbox__search"))["untrusted_catalog"]
        target = json.loads(await mcp.mcp_describe("mailbox__archive"))["scope_target"]
        assert target.startswith("mcp:mailbox__archive@")
        await resident.update_profile(session_id=str(root))
        if authority != "operator":
            with pytest.raises(resident.ResidentError, match="exact connector targets"):
                await resident.create_grant(
                    operations=["tool.mcp_call"],
                    sessions=[str(root)],
                    targets=["mcp:mailbox__archive@*"],
                    include_workers=True,
                )
            grant = await resident.create_grant(
                operations=["tool.mcp_call"],
                sessions=[str(root)],
                targets=[target],
                max_actions=1,
                include_workers=True,
            )

        search = {"name": "mailbox__search", "arguments": {"query": "travel confirmation"}}
        await broker.permission_broker.guard(
            build_request(
                **call_spec(service, search, agent_id="researcher"),
                tool="mcp_call",
                agent_id="researcher",
                session_id=str(worker),
                workspace=str(tmp_path),
            )
        )
        message = json.loads(await mcp.mcp_call(**search))["structured"]
        assert message == {"id": "mail-7", "subject": "Travel confirmation"}
        assert not archive.exists()

        # The separately scoped worker handles the action authority.
        action_worker = await disposable_postgres.fetchval(
            "INSERT INTO sessions (agent_id,parent_session_id,ancestor_session_ids,"
            "claim_owner,claim_kind,claim_expires_at) "
            "VALUES ('harness',$1,ARRAY[$1::uuid],'fixture','turn',"
            "now()+interval '1 minute') RETURNING id",
            root,
        )
        await disposable_postgres.execute(
            "INSERT INTO agent_messages (session_id,child_session_id,from_agent,to_agent,task,status) "
            "VALUES ($1,$2,'harness','harness','Archive the test message','running')",
            root,
            action_worker,
        )
        tokens.extend(
            [
                (agents.current_session_id, agents.current_session_id.set(action_worker)),
                (agents.current_agent_id, agents.current_agent_id.set("harness")),
            ]
        )
        action = {
            "name": "mailbox__archive",
            "arguments": {"id": message["id"]},
            "receipt_key": "archive-mail-7",
        }
        request = build_request(
            **call_spec(service, action, agent_id="harness"),
            tool="mcp_call",
            agent_id="harness",
            session_id=str(action_worker),
            workspace=str(tmp_path),
        )
        if authority != "standing":
            with pytest.raises(broker.NeedsApproval) as pending:
                await broker.permission_broker.guard(request)
            assert not archive.exists()
            assert pending.value.approval["request_id"] == request.request_id
            assert pending.value.approval["target"] == target
        if authority == "delegated":
            # Exercise the explicit coordinator proxy and its ownership checks.
            other = await disposable_postgres.fetchval(
                "INSERT INTO sessions (agent_id) VALUES ('harness') RETURNING id"
            )
            other_request = build_request(
                **call_spec(service, action, agent_id="harness"),
                tool="mcp_call",
                agent_id="harness",
                session_id=str(other),
                workspace=str(tmp_path),
            )
            await permissions.create_approval(other_request, "tui")
            owner_session = agents.current_session_id.set(root)
            try:
                with pytest.raises(ToolError, match="no active grant"):
                    await resident_proxy_resolve(
                        other_request.request_id, "approved", other_request.digest
                    )
                await resident_proxy_resolve(request.request_id, "approved", request.digest)
            finally:
                agents.current_session_id.reset(owner_session)
            assert (await resident.get_grant(grant["id"]))["actions_used"] == 1
            assert (await permissions.get_approval(other_request.request_id))["status"] == "pending"
        elif authority == "operator":
            assert await permissions.resolve_decision(request.request_id, "approved", "tui")
        await broker.permission_broker.guard(request)
        if authority == "standing":
            assert request.approval_id == request.request_id
            record = await permissions.get_approval(request.request_id)
            assert record["status"] == "claimed" and record["target"] == target
            assert (await resident.get_grant(grant["id"]))["actions_used"] == 1
            assert not archive.exists()

        first = json.loads(await mcp.mcp_call(**action))
        assert first["structured"] == {"id": "mail-7", "archived": True}
        assert await permissions.complete_execution(request.request_id, "completed")
        assert archive.read_text(encoding="utf-8").splitlines() == ["mail-7"]
        if authority == "standing":
            second_action = {**action, "receipt_key": "archive-mail-7-new-intent"}
            with pytest.raises(broker.NeedsApproval):
                await broker.permission_broker.guard(
                    build_request(
                        **call_spec(service, second_action, agent_id="harness"),
                        tool="mcp_call",
                        agent_id="harness",
                        session_id=str(action_worker),
                        workspace=str(tmp_path),
                    )
                )
            assert (await resident.get_grant(grant["id"]))["actions_used"] == 1
    finally:
        try:
            await service.disconnect("mailbox")
        finally:
            for variable, token in reversed(tokens):
                variable.reset(token)
