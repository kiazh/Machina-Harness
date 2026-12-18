"""Exercise the native notch's RPC contract over loopback and PostgreSQL."""

from __future__ import annotations

import asyncio
import importlib
import os
import shutil
import socket
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from machina.api.routes.rpc import router
from machina.core.context import context_manager
from machina.core.models import AgentResponse, StreamEvent
from machina.core.session import session_manager
from machina.gateway.server import Gateway
from machina.permissions import store as permissions
from machina.permissions.broker import ApprovalDenied, permission_broker
from machina.permissions.policy import build_request
from machina.permissions.shell import parse_terminal_command
from machina.tools.terminal import terminal


async def _check_swift_client(tmp_path, port, session_id, command):
    swiftc = shutil.which("swiftc")
    if sys.platform != "darwin" or swiftc is None:
        return
    source = tmp_path / "NotchSmoke.swift"
    source.write_text(
        r'''
import Foundation

@main struct NotchSmoke {
    static func main() async throws {
        let arguments = CommandLine.arguments
        let client = GatewayClient(baseURL: URL(string: arguments[1])!)
        let status = try await client.status()
        precondition(status.sessionId == arguments[2])
        let approvals = try await client.approvals(sessionId: status.sessionId)
        precondition(approvals.count == 1)
        let card = approvals[0]
        precondition(card.command == arguments[3] && card.canApprove)
        precondition(card.proposal?.cwd == arguments[4])
        let history = try await client.history(sessionId: status.sessionId, limit: 10)
        precondition(history.isEmpty)
        let decoder = JSONDecoder()
        let receipt = try decoder.decode(
            ResidentPromptResult.self, from: Data(#"{"turnId":"first","correlatedHistory":true}"#.utf8))
        let replies = try decoder.decode([ResidentHistoryEntry].self, from: Data(#"""
        [
            {"id":"unrelated","role":"assistant","content":"A later reply","turnId":"second"},
            {"id":"intermediate","role":"assistant","content":"My thoughts before answering"},
            {"id":"wanted","role":"assistant","content":"The actual reply","turnId":"first"}
        ]
        """#.utf8))
        precondition(replies.first(where: receipt.matchesReply)?.id == "wanted")
    }
}
''',
        encoding="utf-8",
    )
    client = Path(__file__).resolve().parents[1] / "notch/Sources/MachinaNotch/GatewayClient.swift"
    executable = tmp_path / "NotchSmoke"
    token_file = tmp_path / "test.token"
    token_file.write_text("isolated-notch-test-token\n", encoding="utf-8")
    env = dict(os.environ)
    env.pop("MACHINA_API_KEY", None)
    env.pop("MACHINA_NOTCH_TOKEN", None)
    env["MACHINA_NOTCH_TOKEN_FILE"] = str(token_file)

    async def run(*args):
        process = await asyncio.create_subprocess_exec(
            *args, env=env, stderr=asyncio.subprocess.PIPE, cwd=tmp_path
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=150)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        assert process.returncode == 0, stderr.decode(errors="replace")

    await run(
        swiftc, "-module-cache-path", str(tmp_path / "Modules"), client, source, "-o", executable
    )
    await run(executable, f"http://127.0.0.1:{port}", session_id, command, str(tmp_path))


@pytest.mark.asyncio
async def test_notch_approval_round_trip(disposable_postgres, monkeypatch, tmp_path):
    for module in (
        "machina.db.connection",
        "machina.core.context",
        "machina.core.session",
        "machina.core.usage",
        "machina.gateway.server",
        "machina.resident.batches",
        "machina.resident.initiative",
        "machina.resident.life",
        "machina.resident.presence",
        "machina.resident.reflection",
        "machina.resident.review",
        "machina.resident.rsi",
        "machina.resident.self_model",
        "machina.resident.store",
    ):
        monkeypatch.setattr(importlib.import_module(module), "db", disposable_postgres)
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN", "isolated-notch-test-token")
    monkeypatch.setattr("machina.api.auth.configured_key", lambda: "isolated-admin-test-key")
    command = "printf '%s' maki-smoke; printf '\\n'"
    parsed = parse_terminal_command(command)
    executed = asyncio.Event()

    class ScriptedAgent:
        agent_id = "harness"

        async def _flush_pending_chunks(self, chunks):
            await context_manager.add_chunks_batch(chunks)
            return True

        def _schedule_memory_consolidation(self, *_args):
            pass

        def _schedule_learning_review(self, *_args):
            pass

        async def run_stream(self, session_id, text, *, verbose=False, images=None):
            await context_manager.add_chunk(
                session_id, "harness", "user_message", {"content": text}
            )

            def request():
                return build_request(
                    operation="process.exec",
                    argv=parsed.argv,
                    shell_payload=parsed.payload,
                    cwd=str(tmp_path),
                    workspace=str(tmp_path),
                    agent_id="harness",
                    session_id=str(session_id),
                    tool="terminal",
                    mode="ask",
                )

            if text == "Retry a denied command":
                for _ in range(2):
                    with pytest.raises(ApprovalDenied):
                        await permission_broker.guard(request())
                reply = "I skipped the declined command."
            else:
                await permission_broker.guard(request())
                output = await terminal(command, workdir=str(tmp_path))
                assert "maki-smoke" in output
                executed.set()
                reply = "Scripted resident reply"
            if text == "Retry a denied command":
                response = AgentResponse(content=reply)
            else:
                from machina.core.turn_phases import TurnPhases

                response = await TurnPhases(self).finish_turn_completion(
                    session_id, text, reply, [], 0, 1, []
                )
            yield StreamEvent(type="done", response=response)

    gateway = Gateway(
        lambda _: None,
        lambda *_: ScriptedAgent(),
        owns_db=False,
        local_only=False,
        inherit_env_token=False,
    )
    gateway.db_ready = True
    app = FastAPI()
    app.include_router(router)
    app.state.gateway = gateway
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning", ws="none"))

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                client.headers["X-Machina-Notch"] = "isolated-notch-test-token"

                async def rpc(method, **params):
                    return await client.post("/rpc", json={"method": method, "params": params})

                # Concurrent first-status calls must converge on one session:
                # a waiter that acquires the profile lock after another caller
                # created it must reuse the committed link, not replace it.
                statuses = await asyncio.gather(*(rpc("resident.status") for _ in range(4)))
                status = statuses[0].raise_for_status().json()["result"]
                session_id = status["sessionId"]
                assert {
                    response.raise_for_status().json()["result"]["sessionId"]
                    for response in statuses
                } == {session_id}
                assert await disposable_postgres.fetchval("SELECT count(*) FROM sessions") == 1
                body = {
                    "method": "session.setModel",
                    "params": {"sessionId": session_id, "inherit": True},
                }
                assert (await client.post("/rpc", json=body)).status_code == 403
                await session_manager.set_model(
                    session_id=UUID(session_id), model="temporary-test-route"
                )
                body_response = await client.post(
                    "/rpc",
                    json=body,
                    headers={
                        "X-Machina-Notch": "",
                        "Authorization": "Bearer isolated-admin-test-key",
                    },
                )
                assert body_response.raise_for_status().json()["result"]["model"] is None
                assert (await rpc("resident.status")).json()["result"]["model"] == gateway.model
                other_id = str((await session_manager.create(title="Unrelated")).id)

                async def pending(bound_session):
                    request = build_request(
                        operation="process.exec",
                        shell_payload=command,
                        cwd=str(tmp_path),
                        agent_id="harness",
                        session_id=bound_session,
                        tool="terminal",
                    )
                    return await permissions.create_approval(request, "tui")

                own = await pending(session_id)
                other = await pending(other_id)
                listed = (
                    (await rpc("resident.approval.list"))
                    .raise_for_status()
                    .json()["result"]["approvals"]
                )
                assert [item["request_id"] for item in listed] == [own["request_id"]]
                assert listed[0]["proposal"]["shell"] == command
                assert listed[0]["proposal"]["cwd"] == str(tmp_path)
                await _check_swift_client(tmp_path, port, session_id, command)
                assert (await rpc("resident.status")).json()["result"]["pendingApprovals"] == 1
                assert (await rpc("resident.approval.list", sessionId=other_id)).status_code == 403
                assert (await rpc("approvals.list", sessionId=other_id)).status_code == 403
                assert (
                    await rpc(
                        "resident.approval.resolve",
                        requestId=other["request_id"],
                        sessionId=other_id,
                        verdict="denied",
                    )
                ).status_code == 403
                params = dict(requestId=own["request_id"], sessionId=session_id, verdict="denied")
                (await rpc("resident.approval.resolve", **params)).raise_for_status()
                assert (await permissions.get_approval(own["request_id"]))["status"] == "denied"
                assert (await permissions.get_approval(other["request_id"]))["status"] == "pending"
                assert (await rpc("resident.approval.list")).json()["result"]["approvals"] == []
                assert (await rpc("resident.approval.resolve", **params)).is_error

                receipt = (
                    (await rpc("resident.prompt", text="Run the scripted command"))
                    .raise_for_status()
                    .json()["result"]
                )
                async with asyncio.timeout(5):
                    while True:
                        listed = (
                            (await rpc("resident.approval.list"))
                            .raise_for_status()
                            .json()["result"]["approvals"]
                        )
                        if listed:
                            break
                        await asyncio.sleep(0.02)
                assert not executed.is_set()
                assert listed[0]["proposal"]["shell"] == command
                assert listed[0]["turn_id"] == receipt["turnId"]
                assert (await rpc("resident.status")).json()["result"]["turnRunning"]
                assert (
                    await rpc("resident.prompt", text="Don't start another turn")
                ).status_code == 409

                # Another gateway records the decision. The owning turn must
                # observe the durable verdict without an in-process wake.
                app.state.gateway = Gateway(
                    lambda _: None, owns_db=False, local_only=False, inherit_env_token=False
                )
                app.state.gateway.db_ready = True
                (
                    await rpc(
                        "resident.approval.resolve",
                        requestId=listed[0]["request_id"],
                        sessionId=session_id,
                        verdict="approved",
                    )
                ).raise_for_status()
                await asyncio.wait_for(executed.wait(), 5)
                async with asyncio.timeout(5):
                    while (await rpc("resident.status")).json()["result"]["turnRunning"]:
                        await asyncio.sleep(0.02)
                history = (
                    (await rpc("session.history", sessionId=session_id))
                    .raise_for_status()
                    .json()["result"]["entries"]
                )
                reply = next(entry for entry in history if entry["role"] == "assistant")
                assert reply["content"] == "Scripted resident reply"
                assert reply["turnId"] == receipt["turnId"] and receipt["correlatedHistory"]
                assert datetime.fromisoformat(reply["createdAt"]) >= datetime.fromisoformat(
                    receipt["acceptedAt"]
                )

                app.state.gateway = gateway
                later = (
                    (await rpc("resident.prompt", text="Retry a denied command"))
                    .raise_for_status()
                    .json()["result"]
                )
                async with asyncio.timeout(5):
                    while True:
                        listed = (await rpc("resident.approval.list")).json()["result"]["approvals"]
                        if listed:
                            break
                        await asyncio.sleep(0.02)
                (
                    await rpc(
                        "resident.approval.resolve",
                        requestId=listed[0]["request_id"],
                        sessionId=session_id,
                        verdict="denied",
                    )
                ).raise_for_status()
                async with asyncio.timeout(5):
                    while (await rpc("resident.status")).json()["result"]["turnRunning"]:
                        assert (await rpc("resident.approval.list")).json()["result"][
                            "approvals"
                        ] == []
                        await asyncio.sleep(0.02)
                history = (await rpc("session.history", sessionId=session_id)).json()["result"][
                    "entries"
                ]
                answers = [entry for entry in history if entry["role"] == "assistant"]
                assert [entry["turnId"] for entry in answers] == [
                    later["turnId"],
                    receipt["turnId"],
                ]
                assert answers[0]["content"] == "I skipped the declined command."

                enabled = (
                    (await rpc("resident.profile.set", personalLife={"enabled": True}))
                    .raise_for_status()
                    .json()["result"]["life"]
                )
                assert enabled["enabled"] and enabled["authorized"]
                assert (await rpc("resident.status")).json()["result"]["daemon"]["running"]
                disabled = (
                    (await rpc("resident.profile.set", personalLife={"enabled": False}))
                    .raise_for_status()
                    .json()["result"]["life"]
                )
                assert not disabled["enabled"] and not disabled["authorized"]
        finally:
            server.should_exit = True
            active_turns = list(gateway._turns.values())
            if daemon := getattr(gateway, "_maki_daemon", None):
                if heartbeat := daemon.stop():
                    active_turns.append(heartbeat)
            for turn in active_turns:
                turn.cancel()
            await asyncio.gather(*active_turns, return_exceptions=True)
            await asyncio.wait_for(serving, timeout=5)
