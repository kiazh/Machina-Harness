"""Checks for the live native-PostgreSQL acceptance harness.

The parsing/plan tests always run and never start a server. The live test is
opt-in with ``MACHINA_LIVE_PG_ACCEPTANCE=1`` and runs the scratch-cluster
acceptance script end to end (macOS/Homebrew only).
"""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "verify_native_pg.py"
LIVE = os.environ.get("MACHINA_LIVE_PG_ACCEPTANCE") == "1"


def _load_script():
    spec = importlib.util.spec_from_file_location("verify_native_pg", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


verify = _load_script()


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def test_port_guard_refuses_the_operator_database() -> None:
    assert verify.check_port(verify.DEFAULT_PORT) == 55433
    with pytest.raises(ValueError, match="5432"):
        verify.check_port(5432)
    with pytest.raises(ValueError, match="between"):
        verify.check_port(80)
    with pytest.raises(ValueError, match="between"):
        verify.check_port(70000)


def test_scratch_dsns_are_custom_and_never_the_operator_port() -> None:
    from machina.db.native_provision import classify_target

    dsn = verify.scratch_dsn(55433)
    no_path = verify.no_path_dsn(55433)

    assert classify_target(dsn) == "custom"
    assert classify_target(no_path) == "custom"
    assert no_path == "postgresql://postgres@127.0.0.1:55433"
    assert dsn == "postgresql://postgres@127.0.0.1:55433/machina"
    assert ":5432" not in dsn


def test_initdb_and_settings_pin_trusted_loopback(tmp_path: Path) -> None:
    argv = verify.initdb_argv("/opt/homebrew/opt/postgresql@16/bin/initdb", tmp_path / "data")
    assert argv[0].endswith("initdb")
    assert argv[argv.index("-D") + 1] == str(tmp_path / "data")
    assert argv[argv.index("-U") + 1] == "postgres"
    assert argv[argv.index("-A") + 1] == "trust"
    assert "--no-sync" in argv

    # Keep this path short: PostgreSQL's Unix socket limit is ~103 bytes.
    socket_dir = Path("/tmp/machina-pg-socket")
    settings = verify.server_settings(55433, socket_dir)
    assert "listen_addresses = '127.0.0.1'" in settings
    assert "port = 55433" in settings
    assert f"unix_socket_directories = '{socket_dir}'" in settings


def test_hba_parser_requires_explicit_loopback_trust() -> None:
    assert verify.hba_trusts_loopback("local all all trust\nhost all all 127.0.0.1/32 trust\n")
    assert not verify.hba_trusts_loopback("host all all 127.0.0.1/32 scram-sha-256\n")
    assert not verify.hba_trusts_loopback("host all all 10.0.0.0/8 trust\n")


def test_socket_path_guard_matches_the_postgres_limit() -> None:
    assert verify.socket_path_fits(Path("/tmp/pg"), 55433) is True
    long_dir = Path("/tmp") / ("x" * 120)
    assert verify.socket_path_fits(long_dir, 55433) is False


def test_start_and_stop_commands_wait_and_use_scratch_paths(tmp_path: Path) -> None:
    start = verify.start_argv("/opt/homebrew/bin/pg_ctl", tmp_path / "data", tmp_path / "log")
    assert start[-1] == "start"
    assert start[start.index("-w") + 1] == "-t"
    assert start[start.index("-l") + 1] == str(tmp_path / "log")

    stop = verify.stop_argv("/opt/homebrew/bin/pg_ctl", tmp_path / "data")
    assert stop[-1] == "stop"
    assert stop[stop.index("-m") + 1] == "fast"
    assert "immediate" in verify.stop_argv(
        "/opt/homebrew/bin/pg_ctl", tmp_path / "data", mode="immediate"
    )


def test_parse_helpers_are_total_and_deterministic() -> None:
    assert verify.parse_extension_rows("pg_trgm|1.6\nvector|0.8.7\n") == {
        "pg_trgm": "1.6",
        "vector": "0.8.7",
    }
    assert verify.parse_extension_rows("\n\n") == {}
    assert verify.parse_server_version("\n 16.15 (Homebrew) \n") == "16.15 (Homebrew)"
    assert verify.parse_server_version("") == ""


def test_plan_report_separates_installed_and_fresh_host_steps() -> None:
    from machina.db.native_provision import Host, build_plan

    host = Host(system="macos", manager="brew")
    installed = build_plan(
        host,
        target="default",
        server_present=True,
        pgvector_present=True,
        pg_major=16,
        cluster_initialized=True,
    )
    installed_report = verify.plan_report(installed)
    assert installed_report["install"] == []
    assert installed_report["start"] == ["brew services start postgresql@16"]
    assert installed_report["admin"] == "current-user"

    fresh = build_plan(
        host,
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    fresh_report = verify.plan_report(fresh)
    assert fresh_report["install"] == ["brew install postgresql@16 pgvector"]
    assert fresh_report["start"] == ["brew services start postgresql@16"]


@pytest.mark.skipif(not LIVE, reason="set MACHINA_LIVE_PG_ACCEPTANCE=1 to run the live check")
def test_live_native_pg_acceptance_script_passes() -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DATABASE_URL", "MACHINA_DB_MANAGE", "MACHINA_ENV_FILE"}
    }
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "RESULT: PASS" in result.stdout, output
    assert not _port_open(verify.DEFAULT_PORT), "scratch cluster left a listener behind"
    assert "no install, start, service, sudo, or Docker command was executed" in output
