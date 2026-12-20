"""Real gateway subprocess restart/reboot simulation against PostgreSQL."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import sys
import uuid
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

import pytest

from machina.core import instances

ROOT = Path(__file__).resolve().parents[1]


def _subprocess_dsn(database, schema: str) -> str:
    base = os.environ["MACHINA_TEST_DATABASE_URL"]
    options = quote(f"-csearch_path={schema},public", safe="")
    separator = "&" if "?" in base else "?"
    return f"{base}{separator}options={options}"


class GatewayRpcError(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class GatewayProcess:
    def __init__(self, proc: asyncio.subprocess.Process, token: str, home: Path):
        self.proc = proc
        self.token = token
        self.home = home
        self.events: list[dict] = []
        self._next_id = 0
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        self._stderr: list[str] = []

    @classmethod
    async def start(cls, dsn: str, home: Path) -> GatewayProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("MACHINA_")}
        env.pop("DATABASE_URL", None)
        home.mkdir(parents=True, exist_ok=True)
        env_file = home / ".env"
        env_file.write_text("", encoding="utf-8")
        token = f"e2e-{secrets.token_hex(16)}"
        env.update(
            {
                "HOME": str(home),
                "MACHINA_HOME": str(home / ".machina"),
                "MACHINA_ENV_FILE": str(env_file),
                "DATABASE_URL": dsn,
                "MACHINA_GATEWAY_TOKEN": token,
                "MACHINA_GATEWAY_NO_SCHEDULER": "1",
                "PYTHONPATH": str(ROOT) + os.pathsep + env.get("PYTHONPATH", ""),
                "PYTHONUNBUFFERED": "1",
            }
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "machina.gateway",
            cwd=str(ROOT),
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return cls(proc, token, home)

    async def _drain_stderr(self) -> None:
        assert self.proc.stderr is not None
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            self._stderr.append(line.decode("utf-8", errors="replace").rstrip())
            if len(self._stderr) > 100:
                self._stderr.pop(0)

    async def request(self, method: str, params: dict | None = None, *, timeout: float = 30.0):
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self._next_id += 1
        request_id = self._next_id
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": {**(params or {}), "token": self.token},
        }
        self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = max(0.1, deadline - asyncio.get_running_loop().time())
            line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=remaining)
            if not line:
                tail = "\n".join(self._stderr[-8:])
                raise RuntimeError(
                    f"gateway exited before answering {method} (code {self.proc.returncode}): {tail}"
                )
            message = json.loads(line)
            if message.get("method") == "event":
                self.events.append(message.get("params") or {})
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"]
                raise GatewayRpcError(int(error.get("code", -1)), str(error.get("message")))
            return message.get("result")

    async def close(self) -> None:
        with suppress(Exception):
            if self.proc.returncode is None:
                await self.request("shutdown", {}, timeout=3.0)
                if self.proc.stdin is not None:
                    self.proc.stdin.close()
                try:
                    await asyncio.wait_for(self.proc.wait(), timeout=12.0)
                except TimeoutError:
                    self.proc.terminate()
                    try:
                        await asyncio.wait_for(self.proc.wait(), timeout=3.0)
                    except TimeoutError:
                        self.proc.kill()
                        await self.proc.wait()
        if not self._stderr_task.done():
            self._stderr_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._stderr_task


@pytest.mark.asyncio
async def test_gateway_subprocess_reconciles_crash_state_continues_and_reloads(
    disposable_postgres, tmp_path
):
    database = disposable_postgres
    schema = await database.fetchval("SELECT current_schema()")
    dsn = _subprocess_dsn(database, str(schema))
    home = tmp_path / "home"
    (home / ".machina").mkdir(parents=True, exist_ok=True)
    (home / ".machina" / "config.yaml").write_text("theme: codex\n", encoding="utf-8")

    # Simulate a process that died mid-turn: durable input, dead-instance claim,
    # pending approval, queued steering, and a delegated worker row.
    session_id = await database.fetchval(
        "INSERT INTO sessions (agent_id, title, goal) VALUES ('harness', 'crash chat', 'finish it') RETURNING id"
    )
    import machina.db.connection as connection
    from machina.core.context import context_manager

    original_db = connection.db
    connection.db = database
    try:
        await context_manager.add_chunk(
            session_id, "harness", "user_message", {"content": "implement the feature"}
        )
    finally:
        connection.db = original_db
    await database.execute(
        """
        INSERT INTO runtime_instances (instance_id, kind, pid, host, start_marker, heartbeat_at)
        VALUES ('dead-gateway', 'process', 0, $1, '', now())
        """,
        instances._hostname(),
    )
    owner = "turn:dead11122233:nonce"
    await database.execute(
        """
        UPDATE sessions
        SET claim_owner=$2, claim_kind='turn', claim_instance='dead-gateway',
            claim_expires_at=now()+interval '1 hour'
        WHERE id=$1
        """,
        session_id,
        owner,
    )
    await database.execute(
        """
        INSERT INTO permission_approvals
            (request_id, session_id, turn_id, agent_id, principal, operation, target, digest, status)
        VALUES ('req-crashed', $1, 'dead11122233', 'harness', 'tui', 'process.exec', 'pytest', 'd', 'pending')
        """,
        session_id,
    )
    await database.execute(
        "INSERT INTO session_steering (session_id, turn_owner, body) VALUES ($1,$2,$3)",
        session_id,
        owner,
        "run the tests after",
    )
    child_id = await database.fetchval(
        "INSERT INTO sessions (agent_id, title, parent_session_id) VALUES ('researcher','worker',$1) RETURNING id",
        session_id,
    )
    await database.execute(
        """
        UPDATE sessions SET claim_owner='turn:child111:nonce', claim_kind='turn',
            claim_instance='dead-gateway', claim_expires_at=now()+interval '1 hour'
        WHERE id=$1
        """,
        child_id,
    )
    worker_id = uuid.uuid4()
    await database.execute(
        """
        INSERT INTO agent_messages (id, session_id, from_agent, to_agent, task, status, child_session_id)
        VALUES ($1,$2,'harness','researcher','inspect','running',$3)
        """,
        worker_id,
        session_id,
        child_id,
    )

    first = await GatewayProcess.start(dsn, home)
    try:
        initialized = await first.request("initialize", {"protocolVersion": 2}, timeout=60.0)
        recovery = initialized["recovery"]
        assert recovery["counts"]["sessions"] >= 2
        assert recovery["counts"]["interrupted"] >= 2
        assert recovery["counts"]["approvalsCancelled"] == 1
        assert recovery["counts"]["workersInterrupted"] >= 1

        assert (
            await database.fetchval("SELECT claim_owner FROM sessions WHERE id=$1", session_id)
            is None
        )
        assert (
            await database.fetchval(
                "SELECT status FROM permission_approvals WHERE request_id='req-crashed'"
            )
            == "cancelled"
        )
        assert (
            await database.fetchval("SELECT status FROM agent_messages WHERE id=$1", worker_id)
            == "interrupted"
        )
        assert (
            await database.fetchval(
                "SELECT body FROM session_steering WHERE session_id=$1", session_id
            )
            == "run the tests after"
        )

        resumed = await first.request("session.resume", {"sessionId": str(session_id)})
        assert resumed["session"]["title"] == "crash chat"
        assert (
            await database.fetchval("SELECT goal FROM sessions WHERE id=$1", session_id)
            == "finish it"
        )
        assert any("interrupted" in entry["content"] for entry in resumed["history"])
        steering = await first.request("prompt.steering", {"sessionId": str(session_id)})
        assert [item["text"] for item in steering["items"]] == ["run the tests after"]
        assert all(item.get("retained") for item in steering["items"])

        # "continue" acquires a fresh claim instead of waiting for the old TTL.
        accepted = await first.request(
            "prompt.submit", {"sessionId": str(session_id), "text": "continue"}
        )
        assert accepted["turnId"]
        await first.request(
            "prompt.cancel", {"sessionId": str(session_id), "turnId": accepted["turnId"]}
        )

        # Live config reload through the real RPC/process: write config.yaml,
        # call runtime.reload, see config.get reflect it without a restart.
        (home / ".machina" / "config.yaml").write_text("theme: monokai\n", encoding="utf-8")
        reloaded = await first.request("runtime.reload", {})
        assert "theme" in reloaded["config"]["changed"]
        assert reloaded["generation"] >= 1
        config_snapshot = await first.request("config.get", {})
        assert config_snapshot["config"]["theme"] == "monokai"

        # Queue a model/RPC restart request and verify the event + cooldown.
        restart = await first.request("runtime.restart", {"reason": "e2e restart"})
        assert restart["status"] == "pending"
        requested_events = [
            event for event in first.events if event.get("type") == "runtime.restart.requested"
        ]
        assert any(
            event.get("reason") == "e2e restart" and event.get("requestId") == restart["requestId"]
            for event in requested_events
        )
        with pytest.raises(GatewayRpcError) as error:
            await first.request("runtime.restart", {"reason": "loop"})
        assert "cooldown" in str(error.value)
    finally:
        await first.close()

    # Restart a fresh process on the same database: recovery is idempotent and
    # the session/transcript remain available.
    second = await GatewayProcess.start(dsn, home)
    try:
        initialized = await second.request("initialize", {"protocolVersion": 2}, timeout=60.0)
        assert initialized["recovery"]["counts"]["sessions"] == 0
        import msgpack

        rows = await database.fetch(
            """
            SELECT payload_msgpack FROM context_chunks
            WHERE session_id=$1 AND chunk_type='assistant_message'
            """,
            session_id,
        )
        recovery_markers = [
            payload
            for row in rows
            if isinstance((payload := msgpack.unpackb(row["payload_msgpack"], raw=False)), dict)
            and payload.get("recovery") == "restart"
        ]
        assert len(recovery_markers) == 1, "recovery marker is not duplicated on a second boot"
        resumed = await second.request("session.resume", {"sessionId": str(session_id)})
        assert resumed["session"]["title"] == "crash chat"
        assert any("interrupted" in entry["content"] for entry in resumed["history"])
    finally:
        await second.close()
