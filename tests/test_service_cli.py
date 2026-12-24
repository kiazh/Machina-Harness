"""Service lifecycle helpers verify metadata and never kill foreground serve."""

from __future__ import annotations

from unittest.mock import Mock

import httpx
from typer.testing import CliRunner

from machina.cli import service
from machina.db import lifecycle


def test_only_serve_leases_are_service_clients(monkeypatch) -> None:
    monkeypatch.setattr(
        lifecycle,
        "live_clients",
        lambda: [
            {"pid": 10, "role": "serve", "child_pid": 0},
            {"pid": 20, "role": "tui", "child_pid": 21},
            {"pid": 30, "role": "serve", "child_pid": 31},
        ],
    )
    clients = service._serve_clients()
    assert [service._serve_pid(item) for item in clients] == [10, 31]


def test_service_metadata_uses_machina_home(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    assert service._metadata_path() == tmp_path / "run" / "service.json"


def test_health_url_does_not_probe_wildcard_bind(monkeypatch) -> None:
    assert service._health_url("0.0.0.0", 8123) == "http://127.0.0.1:8123/health"
    assert service._health_url("::", 8123) == "http://127.0.0.1:8123/health"
    assert service._health_url("::1", 8123) == "http://[::1]:8123/health"


def test_spawn_preserves_virtualenv_python_symlink(monkeypatch, tmp_path) -> None:
    python = tmp_path / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(service.sys.executable)
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path))
    monkeypatch.setattr(service.sys, "executable", str(python))
    popen = Mock(return_value=Mock(pid=4242))
    monkeypatch.setattr(service.subprocess, "Popen", popen)
    monkeypatch.setattr(service, "_process_start_marker", lambda _pid: None)

    service._spawn("127.0.0.1", 9000)

    assert popen.call_args.args[0][:3] == [str(python), "-m", "machina"]
    assert popen.call_args.kwargs["env"]["MACHINA_SERVICE_MANAGED"] == "1"


def test_service_start_fails_when_live_http_server_is_unready(monkeypatch) -> None:
    process = Mock(pid=4242)
    process.poll.return_value = None
    monkeypatch.setattr(service, "_serve_clients", lambda: [])
    monkeypatch.setattr(service, "_read_metadata", lambda: {})
    spawn = Mock(return_value=process)
    monkeypatch.setattr(service, "_spawn", spawn)
    clock = iter([0.0, 0.1, 20.1])
    monkeypatch.setattr(service.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(service.time, "sleep", lambda _: None)
    probes = []

    def get(url, **_kwargs):
        probes.append(url)
        if url.endswith("/ready"):
            return httpx.Response(503)
        if spawn.called:
            return httpx.Response(200, json={"status": "ok", "version": "test"})
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(service.httpx, "get", get)
    result = CliRunner().invoke(service.app, ["start"])

    assert result.exit_code == 1, result.output
    assert "did not become ready" in result.output
    assert any(url.endswith("/ready") for url in probes)


def test_service_health_rejects_an_unrelated_http_response(monkeypatch) -> None:
    monkeypatch.setattr(service.httpx, "get", lambda *_a, **_kw: httpx.Response(200, json=[]))

    assert service._health("127.0.0.1", 9000) == "unexpected /health response"


def test_stop_does_not_touch_a_foreground_serve(monkeypatch) -> None:
    monkeypatch.setattr(service, "_read_metadata", lambda: {})
    monkeypatch.setattr(
        service,
        "_serve_clients",
        lambda: [{"pid": 99, "role": "serve", "child_pid": 0}],
    )
    terminated: list[int] = []
    monkeypatch.setattr(service, "_terminate", lambda pid, force=False: terminated.append(pid))
    assert service._stop(quiet=True) is False
    assert terminated == []


def test_stop_refuses_unhealthy_metadata_without_force(monkeypatch) -> None:
    monkeypatch.setattr(
        service,
        "_read_metadata",
        lambda: {"pid": 4242, "host": "127.0.0.1", "port": 9000},
    )
    monkeypatch.setattr(service.lifecycle, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(service, "_health", lambda host, port: "unreachable (ConnectError)")
    terminated: list[int] = []
    monkeypatch.setattr(service, "_terminate", lambda pid, force=False: terminated.append(pid))
    assert service._stop() is False
    assert terminated == []


def test_stop_force_terminates_the_recorded_process(monkeypatch) -> None:
    monkeypatch.setattr(
        service,
        "_read_metadata",
        lambda: {"pid": 4242, "host": "127.0.0.1", "port": 9000},
    )
    monkeypatch.setattr(service.lifecycle, "_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(service, "_health", lambda host, port: "unreachable (ConnectError)")
    terminated: list[int] = []
    saved = []
    monkeypatch.setattr(service, "_write_metadata", saved.append)

    def terminate(pid, force=False):
        assert saved[-1]["stopping"] is True
        terminated.append(pid)

    monkeypatch.setattr(service, "_terminate", terminate)
    monkeypatch.setattr(service, "_wait_gone", lambda pids, timeout=10.0: set())
    monkeypatch.setattr(service, "_wait_until_stopped", lambda host, port, timeout=5.0: True)
    monkeypatch.setattr(service, "_clear_metadata", lambda: None)
    assert service._stop(force=True) is True
    assert terminated == [4242]
