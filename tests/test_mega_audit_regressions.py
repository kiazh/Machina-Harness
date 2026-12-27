"""Regression coverage for the 2026-12-26 mega-audit findings."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from types import SimpleNamespace

import pytest


def test_harness_jobs_progress_redaction_fails_closed(monkeypatch) -> None:
    from machina.core import harness_jobs
    from machina.memory import redaction

    monkeypatch.setattr(
        redaction, "redact_secrets", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    job = harness_jobs.HarnessJob(
        id="job-1",
        owner_session_id="owner",
        session_id="session",
        platform="codex",
        task="task",
        timeout=10.0,
    )
    carry, emitted = harness_jobs._flush_progress(
        job,
        ["token=sk-TESTSECRET123456\n"],
        harness_jobs.threading.Lock(),
        "",
        final=True,
    )
    assert carry == "" and emitted is True
    assert job.progress == ["[redaction unavailable]"]
    assert all("TESTSECRET" not in line for line in job.progress)


def test_json_formatter_extra_redaction_fails_closed(monkeypatch) -> None:
    from machina.core.metrics import JsonFormatter
    from machina.memory import redaction

    monkeypatch.setattr(
        redaction, "redact_secrets", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "hello", (), None)
    record.reason = "api_key=sk-DEMO-SECRET"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["reason"] == "[redaction unavailable]"
    assert "sk-DEMO-SECRET" not in json.dumps(payload)


def test_restart_reason_redaction_fails_closed(monkeypatch) -> None:
    from machina.core import recovery
    from machina.memory import redaction

    monkeypatch.setattr(
        redaction, "redact_secrets", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    cleaned = recovery._clean_reason("token=sk-TESTSECRET123456")
    assert cleaned == "runtime restart requested"
    assert "TESTSECRET" not in cleaned


@pytest.mark.asyncio
async def test_pair_device_team_owner_lookup_failure_fails_closed(monkeypatch) -> None:
    from fastapi import HTTPException

    from machina.api.routes import devices
    from machina.control_plane import team_store as team_module

    async def fail_owner(_principal):
        raise RuntimeError("team database down")

    async def unexpected_create(**_kwargs):
        raise AssertionError("device must not be created when owner lookup fails")

    monkeypatch.setattr(team_module, "team_mode_enabled", lambda: True)
    monkeypatch.setattr(team_module.team_store, "ensure_user", fail_owner)
    monkeypatch.setattr(devices, "create_device", unexpected_create)
    await devices.pairing_registry.clear()
    try:
        code, _record = await devices.pairing_registry.issue(
            label="tablet", scopes=("chat",), operator="oidc:bob"
        )
        with pytest.raises(HTTPException) as raised:
            await devices.pair_device(devices.PairRequest(code=code))
        assert raised.value.status_code == 503
    finally:
        await devices.pairing_registry.clear()


@pytest.mark.asyncio
async def test_require_docker_uses_async_subprocess_and_reports_daemon_down(monkeypatch) -> None:
    from machina.tools import sandbox

    events: list[object] = []

    class FakeProcess:
        def __init__(self, returncode: int) -> None:
            self.returncode = returncode

        async def communicate(self):
            events.append("communicate")
            await asyncio.sleep(0)
            return b"", b""

        def kill(self) -> None:
            events.append("kill")

        async def wait(self) -> int:
            return self.returncode

    async def fake_exec(*args, **kwargs):
        events.append(("exec", args))
        return FakeProcess(1)

    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(sandbox.ContainerBackendUnavailable, match="daemon is not reachable"):
        await sandbox.require_docker()
    assert events[0][0] == "exec"
    assert events[0][1][:3] == ("docker", "info", "--format")
    assert "communicate" in events


@pytest.mark.asyncio
async def test_require_docker_kills_timed_out_probe(monkeypatch) -> None:
    from machina.tools import sandbox

    events: list[str] = []

    class HangingProcess:
        returncode = None

        async def communicate(self):
            await asyncio.sleep(60)

        def kill(self) -> None:
            events.append("kill")

        async def wait(self) -> int:
            events.append("wait")
            self.returncode = -9
            return -9

    async def fake_exec(*_args, **_kwargs):
        return HangingProcess()

    real_wait_for = asyncio.wait_for

    async def fast_wait_for(awaitable, timeout):
        return await real_wait_for(awaitable, timeout=0.01)

    monkeypatch.setattr(sandbox.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(sandbox.asyncio, "wait_for", fast_wait_for)
    with pytest.raises(sandbox.ContainerBackendUnavailable, match="not installed or not running"):
        await sandbox.require_docker()
    assert events == ["kill", "wait"]


@pytest.mark.asyncio
async def test_compute_container_plan_awaits_async_docker(monkeypatch) -> None:
    from machina.tools import compute as compute_module

    calls: list[str] = []

    async def fake_require_docker() -> None:
        calls.append("awaited")

    monkeypatch.setattr(compute_module, "require_docker", fake_require_docker)
    argv, name = await compute_module._container_plan(
        ["python3", "-c", "print(1)"], workdir="/tmp/workspace", sandbox="docker"
    )
    assert calls == ["awaited"]
    assert argv[:3] == ["docker", "run", "--rm"]
    assert name and name.startswith("machina-compute-")


@pytest.mark.asyncio
async def test_plugin_process_replacement_awaits_old_stop(monkeypatch, tmp_path) -> None:
    from machina.platform import plugin_runtime

    events: list[object] = []
    old_manifest = SimpleNamespace(id="demo", entrypoint="old.py")
    new_manifest = SimpleNamespace(id="demo", entrypoint="new.py")

    class FakeProcess:
        def __init__(self, manifest, directory) -> None:
            self.manifest = manifest
            self.directory = directory
            events.append(("create", manifest.entrypoint))

        async def stop(self) -> None:
            events.append("stop-start")
            await asyncio.sleep(0)
            events.append("stop-done")

    host = plugin_runtime.PluginHost()
    host._processes["demo"] = FakeProcess(old_manifest, tmp_path)
    events.clear()
    monkeypatch.setattr(plugin_runtime, "PluginProcess", FakeProcess)
    replacement = await host._process_for(new_manifest, tmp_path)
    assert events == ["stop-start", "stop-done", ("create", "new.py")]
    assert host._processes["demo"] is replacement


@pytest.mark.asyncio
async def test_database_close_detaches_pool_before_awaiting_close() -> None:
    from machina.db.connection import Database

    started = asyncio.Event()
    release = asyncio.Event()
    closed = False

    class SlowPool:
        async def close(self) -> None:
            nonlocal closed
            started.set()
            await release.wait()
            closed = True

    database = Database(dsn="postgresql://unused")
    database._pool = SlowPool()
    task = asyncio.create_task(database.close())
    await started.wait()
    assert database.connected is False
    release.set()
    await task
    assert closed is True
    assert database.connected is False


def test_db_identifier_rejects_trailing_newline() -> None:
    from machina.cli.maintenance import _valid_db_identifier

    assert _valid_db_identifier("mydb") is True
    assert _valid_db_identifier("mydb\n") is False
    assert _valid_db_identifier("mydb\n;DROP") is False
    assert _valid_db_identifier("1bad") is False
    assert _valid_db_identifier("a" * 63) is True
    assert _valid_db_identifier("a" * 64) is False


@pytest.mark.asyncio
async def test_pipe_stderr_close_drains_and_closes_both_ends() -> None:
    from machina.connectors.mcp_client import _PipeStderr

    pipe = _PipeStderr()
    pipe.start()
    pipe.file.write("diagnostic line\n")
    pipe.file.flush()
    read_fd = pipe._read_fd

    await pipe.close()
    assert pipe.read_text() == "diagnostic line\n"
    with pytest.raises(OSError):
        os.fstat(read_fd)
    await pipe.close()  # idempotent


@pytest.mark.asyncio
async def test_mobile_sessions_tolerates_missing_resident(monkeypatch) -> None:
    from machina.api.auth import AuthContext
    from machina.api.routes import mobile

    async def no_sessions(_auth, _limit):
        return []

    async def resident_failure():
        raise RuntimeError("no resident session")

    async def unexpected_team_lookup(*_args, **_kwargs):
        raise AssertionError("missing resident must not trigger an ownership lookup")

    async def empty_activity(_sessions):
        return {}

    monkeypatch.setattr(mobile, "_visible_sessions", no_sessions)
    monkeypatch.setattr(mobile.resident_runtime, "ensure_session", resident_failure)
    monkeypatch.setattr(mobile.team_store, "session_access", unexpected_team_lookup)
    monkeypatch.setattr(mobile, "_activity_map", empty_activity)
    result = await mobile.mobile_sessions(
        limit=20, auth=AuthContext(principal="op", scopes=frozenset({"chat"}))
    )
    assert result == {"sessions": [], "residentSessionId": None}


def test_antigravity_run_is_explicitly_unsupported(monkeypatch) -> None:
    from machina import interop

    assert "antigravity" in interop.RUN_PLATFORMS
    assert interop.run_supported("antigravity") is False
    assert interop.run_supported("codex") is True
    monkeypatch.setattr(interop, "_which", lambda _spec: "/opt/agy")
    monkeypatch.setattr(
        interop,
        "_run",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not spawn antigravity")),
    )
    result = interop.run_task("antigravity", "hello")
    assert result.ok is False
    assert "literal prompt" in result.unsupported_reason
    assert result.command == []
