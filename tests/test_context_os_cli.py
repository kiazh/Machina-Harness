"""CLI tests for `machina context-os` (configure/pair/serve/status/doctor/inspect/export/delete/plugin)."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from machina.cli import app as cli_app
from machina.context_os.config import resolve_config
from machina.context_os.store import ContextOSStore
from machina.context_os.tools import AuthContext, ToolDispatcher

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_11 = ROOT / "machina" / "context_os" / "agent_plugins" / "v1_1_0"
BUNDLED_10 = ROOT / "machina" / "context_os" / "agent_plugins" / "v1_0_0"


@pytest.fixture()
def cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("MACHINA_HOME", str(home / ".machina"))
    monkeypatch.delenv("MACHINA_CONTEXT_OS_STORE", raising=False)
    monkeypatch.delenv("MACHINA_CONTEXT_OS_CONFIG", raising=False)
    monkeypatch.delenv("MACHINA_CONTEXT_OS_PROJECT", raising=False)
    monkeypatch.delenv("MACHINA_CONTEXT_OS_SESSION", raising=False)
    monkeypatch.delenv("MACHINA_CONTEXT_OS_TOKEN_FILE", raising=False)
    return {"home": home, "cfg_dir": home / ".machina" / "context-os"}


def _invoke(args: list[str]):
    runner = CliRunner()
    return runner.invoke(cli_app, ["context-os", *args])


def _json_output(result) -> dict:
    start = result.output.find("{")
    end = result.output.rfind("}")
    assert start >= 0 and end > start, result.output
    return json.loads(result.output[start : end + 1])


def test_configure_writes_private_nonsecret_config_and_validates(cli_env) -> None:
    result = _invoke(
        [
            "configure",
            "--project",
            "demo",
            "--session",
            "work",
            "--store",
            str(cli_env["cfg_dir"] / "custom" / "store.sqlite3"),
            "--json",
        ]
    )
    assert result.exit_code == 0, result.output
    payload = _json_output(result)
    assert payload["configured"] is True and payload["secrets_stored"] is False
    assert payload["project"] == "demo" and payload["session"] == "work"
    config_file = cli_env["cfg_dir"] / "config.json"
    assert Path(payload["config_file"]) == config_file
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
    content = config_file.read_text(encoding="utf-8")
    assert "token" not in content.lower() and "secret" not in content.lower()
    saved = json.loads(content)
    assert (
        saved["project"] == "demo"
        and saved["transport"] == "stdio"
        and saved["host"] == "127.0.0.1"
    )
    # Invalid inputs fail with usage error.
    for args in (
        ["configure", "--project", "../escape"],
        ["configure", "--transport", "sse"],
        ["configure", "--host", "0.0.0.0"],
        ["configure", "--port", "99999"],
    ):
        bad = _invoke(args)
        assert bad.exit_code == 2, (args, bad.output)


def test_pair_mints_scoped_tokens_without_printing_plaintext(cli_env) -> None:
    assert _invoke(["configure", "--project", "alpha", "--session", "s1", "--json"]).exit_code == 0
    result = _invoke(["pair", "--label", "laptop", "--json"])
    assert result.exit_code == 0, result.output
    payload = _json_output(result)
    token_file = Path(payload["token_file"])
    assert token_file.is_file()
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_file.parent.stat().st_mode) == 0o700
    token = token_file.read_text(encoding="utf-8").strip()
    assert token.startswith("mcos_")
    assert payload["token_printed"] is False
    assert token not in result.output
    assert payload["project"] == "alpha" and payload["session"] == "s1"
    assert payload["all_sessions"] is False and payload["role"] == "rw"
    assert not token.startswith("tok_")
    # Read-only + all-sessions + explicit token file.
    custom = cli_env["home"] / "custom.token"
    ro = _json_output(
        _invoke(
            [
                "pair",
                "--project",
                "beta",
                "--all-sessions",
                "--read-only",
                "--token-file",
                str(custom),
                "--json",
            ]
        )
    )
    assert ro["role"] == "ro" and ro["all_sessions"] is True and ro["project"] == "beta"
    assert stat.S_IMODE(custom.stat().st_mode) == 0o600
    ro_token = custom.read_text(encoding="utf-8").strip()
    assert ro_token not in json.dumps(ro)
    # Both tokens verify against the configured store; plaintext never stored.
    cfg = resolve_config()
    store = ContextOSStore(cfg["store_path"])
    records = {token: store.verify_token(token), ro_token: store.verify_token(ro_token)}
    assert records[token]["project"] == "alpha" and records[token]["role"] == "rw"
    assert records[ro_token]["role"] == "ro" and records[ro_token]["all_sessions"] is True
    store.close()
    raw = Path(cfg["store_path"]).read_bytes()
    assert token.encode() not in raw and ro_token.encode() not in raw
    # Token file must not be a directory.
    bad = _invoke(["pair", "--token-file", str(cli_env["cfg_dir"]), "--json"])
    assert bad.exit_code == 2


def test_status_inspect_export_delete_and_doctor_workflow(cli_env) -> None:
    store_file = cli_env["cfg_dir"] / "store" / "context_os.sqlite3"
    assert _invoke(["configure", "--store", str(store_file), "--json"]).exit_code == 0
    # Status before initialization.
    status_before = _json_output(_invoke(["status", "--json"]))
    assert (
        status_before["store_status"]["ok"] is False
        and status_before["store_status"]["exists"] is False
    )
    # Doctor fails when the store is not initialized.
    doctor_before = _invoke(["doctor", "--json"])
    assert doctor_before.exit_code == 1
    assert _json_output(doctor_before)["ok"] is False
    # Initialize via pair, then populate two scopes and one token.
    assert _invoke(["pair", "--project", "alpha", "--session", "s1", "--json"]).exit_code == 0
    _invoke(["pair", "--project", "beta", "--session", "s1", "--json"])
    store = ContextOSStore(store_file)
    for project, text in (("alpha", "alpha content secret-free"), ("beta", "beta content")):
        dispatcher = ToolDispatcher(store, local_project=project, local_session="s1")
        assert not dispatcher.call_tool(
            "memory_remember", {"content": text, "source": project}, AuthContext()
        ).get("isError")
        assert not dispatcher.call_tool(
            "context_compress", {"content": text, "source": project}, AuthContext()
        ).get("isError")
    store.close()
    # status JSON: healthy with counts, no secret material.
    status = _invoke(["status", "--json"])
    assert status.exit_code == 0
    spayload = _json_output(status)
    assert spayload["store_status"]["ok"] is True
    assert spayload["store_status"]["scopes"][0]["counts"]["memories"] == 1
    assert spayload["store_status"]["tokens"] == 2
    assert "token=" not in status.output.lower() and "mcos_" not in status.output
    # doctor passes healthy install and validates bundled plugins.
    doctor = _invoke(["doctor", "--json"])
    assert doctor.exit_code == 0, doctor.output
    dpayload = _json_output(doctor)
    assert dpayload["ok"] is True
    names = {check["name"] for check in dpayload["checks"]}
    assert {
        "python_version",
        "store_integrity_check",
        "bundled_plugin_1.1.0",
        "bundled_plugin_1.0.0",
    } <= names
    # inspect --json filters by project.
    inspected = _invoke(["inspect", "--project", "alpha", "--json"])
    assert inspected.exit_code == 0
    ipayload = _json_output(inspected)
    assert len(ipayload["scopes"]) == 1 and ipayload["scopes"][0]["project"] == "alpha"
    assert ipayload["scopes"][0]["recent"]["memories"][0]["id"].startswith("mem_")
    assert "alpha content" not in inspected.output  # metadata only, no content dump
    # export --output writes 0600 JSON, excludes token hashes/plaintext; stdout export works too.
    out_file = cli_env["home"] / "export.json"
    exported = _invoke(["export", "--project", "alpha", "--output", str(out_file), "--json"])
    assert exported.exit_code == 0, exported.output
    assert stat.S_IMODE(out_file.stat().st_mode) == 0o600
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert [scope["project"] for scope in data["scopes"]] == ["alpha"]
    assert data["scopes"][0]["memories"][0]["content"] == "alpha content secret-free"
    serialized = out_file.read_text(encoding="utf-8")
    assert "token_hash" not in serialized and "mcos_" not in serialized
    stdout_export = _invoke(["export", "--json"])
    assert stdout_export.exit_code == 0
    assert json.loads(stdout_export.output)["format"] == "machina-context-os-export"
    # delete requires --yes; scope delete leaves other scope and tokens.
    refused = _invoke(["delete", "--project", "alpha", "--json"])
    assert refused.exit_code == 2 and "requires --yes" in refused.output
    assert (
        _invoke(["delete", "--project", "alpha", "--session", "s1", "--yes", "--json"]).exit_code
        == 0
    )
    remaining = _json_output(_invoke(["inspect", "--json"]))
    assert {scope["project"] for scope in remaining["scopes"]} == {"beta"}
    # invalid filters
    assert _invoke(["delete", "--session", "s1", "--yes"]).exit_code == 2
    assert _invoke(["delete", "--all", "--project", "beta", "--yes"]).exit_code == 2
    # delete --all removes tokens too.
    wiped = _invoke(["delete", "--all", "--yes", "--json"])
    assert wiped.exit_code == 0
    wiped_payload = _json_output(wiped)
    assert wiped_payload["deleted"] is True
    final = _json_output(_invoke(["inspect", "--json"]))
    assert final["scopes"] == [] and final["tokens"] == []
    # corrupt store: status reports unhealthy (exit 0), doctor exits nonzero.
    store_file.write_bytes(b"corrupted store bytes" * 20)
    corrupt_status = _invoke(["status", "--json"])
    assert corrupt_status.exit_code == 0
    assert _json_output(corrupt_status)["store_status"]["ok"] is False
    corrupt_doctor = _invoke(["doctor", "--json"])
    assert corrupt_doctor.exit_code == 1
    cpayload = _json_output(corrupt_doctor)
    assert cpayload["ok"] is False
    assert any(
        "store_corrupt" in check["detail"] or not check["ok"] for check in cpayload["checks"]
    )
    # loose config permissions detected by doctor.
    store_file.unlink()
    cfg_file = cli_env["cfg_dir"] / "config.json"
    cfg_file.chmod(0o644)
    loose = _invoke(["doctor", "--json"])
    assert loose.exit_code == 1
    assert any(
        check["name"] == "config_permissions" and not check["ok"]
        for check in _json_output(loose)["checks"]
    )


def test_plugin_validate_install_and_path_commands(cli_env, tmp_path: Path) -> None:
    path_result = _invoke(["plugin", "path", "--version", "1.0"])
    assert path_result.exit_code == 0 and path_result.output.strip().endswith("v1_0_0")
    assert _invoke(["plugin", "path", "--version", "9.9"]).exit_code == 2
    for bundled, version in ((BUNDLED_11, "1.1.0"), (BUNDLED_10, "1.0.0")):
        result = _invoke(["plugin", "validate", str(bundled), "--json"])
        assert result.exit_code == 0, result.output
        payload = _json_output(result)
        assert payload["ok"] is True and payload["spec_version"] == version
        assert payload["name"] == "machina-context-os"
        assert [s["name"] for s in payload["skills"]["skills"]] == ["context-os"]
        assert payload["mcp"]["servers"][0]["name"] == "context-os"
    # Invalid directory -> exit 1 with errors.
    invalid_dir = tmp_path / "invalid-plugin"
    invalid_dir.mkdir()
    (invalid_dir / "plugin.json").write_text("{not json", encoding="utf-8")
    bad = _invoke(["plugin", "validate", str(invalid_dir), "--json"])
    assert bad.exit_code == 1 and _json_output(bad)["ok"] is False
    # Install bundled 1.1.0 to a fresh target and verify permissions and files.
    target = tmp_path / "installed-plugin"
    installed = _invoke(["plugin", "install", "--target", str(target), "--json"])
    assert installed.exit_code == 0, installed.output
    ipayload = _json_output(installed)
    assert ipayload["ok"] is True and ipayload["version"] == "1.1.0"
    assert (target / "plugin.json").is_file()
    assert os.access(target / "scripts" / "context-os-mcp", os.X_OK)
    assert (target / "plugins-nonexistent").exists() is False
    # Re-installing into non-empty target refuses unless --force.
    non_empty = _invoke(["plugin", "install", "--target", str(target), "--json"])
    assert non_empty.exit_code == 1
    assert "not empty" in non_empty.output or "failed" in non_empty.output
    forced = _invoke(
        ["plugin", "install", "--target", str(target), "--version", "1.0.0", "--force", "--json"]
    )
    assert forced.exit_code == 0, forced.output
    assert _json_output(forced)["version"] == "1.0.0"
    assert not (target / "hooks.json").exists()
    # Installing never executes plugin code: a plugin whose hook would touch a marker must not run it.
    marker = tmp_path / "hook-ran-marker"
    src = tmp_path / "source-plugin"
    (src / "hooks").mkdir(parents=True)
    (src / "scripts").mkdir()
    (src / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json",
                "name": "no-exec-plugin",
                "version": "1.0.0",
            }
        ),
        encoding="utf-8",
    )
    (src / "mcp.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.1.0/mcp.schema.json",
                "mcpServers": {},
            }
        ),
        encoding="utf-8",
    )
    hook = src / "hooks" / "session-start"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n", encoding="utf-8")
    hook.chmod(0o755)
    (src / "hooks.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json",
                "hooks": {"SessionStart": [{"command": "./hooks/session-start"}]},
            }
        ),
        encoding="utf-8",
    )
    installed_src = _invoke(
        [
            "plugin",
            "install",
            "--source",
            str(src),
            "--target",
            str(tmp_path / "installed-from-src"),
            "--json",
        ]
    )
    assert installed_src.exit_code == 0, installed_src.output
    assert not marker.exists()
    # Target inside the source is refused.
    inside = _invoke(
        ["plugin", "install", "--source", str(src), "--target", str(src / "nested"), "--json"]
    )
    assert inside.exit_code == 1
    assert not (src / "nested").exists()


def test_serve_forwards_options_and_server_cli_check_version(
    cli_env, monkeypatch, tmp_path: Path
) -> None:
    captured: dict = {}

    def fake_main(argv):
        captured["argv"] = argv
        return 0

    monkeypatch.setattr("machina.context_os.server.main", fake_main)
    result = _invoke(
        [
            "serve",
            "--transport",
            "http",
            "--store",
            str(tmp_path / "s.sqlite3"),
            "--project",
            "p",
            "--session",
            "s",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--port-file",
            str(tmp_path / "port"),
            "--token-file",
            str(tmp_path / "token"),
            "--request-timeout",
            "5",
            "--rate-limit",
            "10",
            "--rate-window",
            "30",
            "--max-concurrency",
            "4",
        ]
    )
    assert result.exit_code == 0, result.output
    argv = captured["argv"]
    assert "--transport" in argv and argv[argv.index("--transport") + 1] == "http"
    assert "--port" in argv and argv[argv.index("--port") + 1] == "0"
    assert "--token-file" in argv and "--port-file" in argv
    assert "--request-timeout" in argv and argv[argv.index("--request-timeout") + 1] == "5.0"

    server_env = {
        **os.environ,
        "HOME": str(cli_env["home"]),
        "MACHINA_HOME": str(cli_env["home"] / ".machina"),
        "PYTHONPATH": str(ROOT),
    }
    version = subprocess.run(
        [sys.executable, "-m", "machina.context_os.server", "--version"],
        capture_output=True,
        text=True,
        env=server_env,
        timeout=20,
    )
    assert version.returncode == 0 and "MCP 2026-07-28" in version.stdout
    check = subprocess.run(
        [
            sys.executable,
            "-m",
            "machina.context_os.server",
            "--check",
            "--transport",
            "stdio",
            "--store",
            str(tmp_path / "check.sqlite3"),
        ],
        capture_output=True,
        text=True,
        env=server_env,
        timeout=20,
    )
    assert check.returncode == 0, check.stderr
    checked = json.loads(check.stdout)
    assert (
        checked["ok"] is True
        and checked["protocol"] == "2026-07-28"
        and len(checked["tools"]) == 10
    )
    # End-to-end HTTP serve subprocess with port-file + token-file: healthz works, stdio not blocking.
    store_file = tmp_path / "serve.sqlite3"
    store = ContextOSStore(store_file)
    token_record = store.create_token(project="alpha", session="s1", label="cli")
    token_file = tmp_path / "serve-token"
    token_file.write_text(token_record["token"] + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    store.close()
    port_file = tmp_path / "serve-port"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "machina.context_os.server",
            "--transport",
            "http",
            "--store",
            str(store_file),
            "--port",
            "0",
            "--port-file",
            str(port_file),
            "--token-file",
            str(token_file),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=server_env,
    )
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not port_file.exists():
            time.sleep(0.05)
        assert port_file.exists(), (
            proc.stderr.read().decode() if proc.poll() is not None else "port file missing"
        )
        port = int(port_file.read_text().strip())
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/healthz")
        resp = conn.getresponse()
        assert resp.status == 200
        assert json.loads(resp.read())["status"] == "ok"
        conn.close()
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    assert proc.returncode == 0
    stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    assert token_record["token"] not in stderr
