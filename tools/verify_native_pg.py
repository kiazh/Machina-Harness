#!/usr/bin/env python3
"""Live acceptance for the native PostgreSQL provisioning path.

The script initializes a throwaway PostgreSQL 16 cluster with the Homebrew
binaries on ``127.0.0.1:55433`` (trust auth), exercises
``machina.db.native_provision`` against it, checks the Homebrew detection/plan
path, and removes the cluster and every temporary file on success or failure.

Safety boundaries:

* Port 5432 is refused before anything is created.
* No package install, service start, sudo, or Docker command is executed.
  Read-only detection queries (``brew --prefix``, ``postgres --version``) run.
* The operator ``DATABASE_URL`` written to the scratch env file is byte-for-byte
  compared before/after the provisioning calls.
* Only the scratch cluster directory (a fresh ``tempfile.mkdtemp``) is removed.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import pathlib
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from machina.db.native_provision import (  # noqa: E402 - repo root first
    BREW_FORMULA,
    INSTALLER_DEFAULT_DB_URL,
    ProvisionPlan,
    build_plan,
    classify_target,
    detect_plan,
    ensure,
    plan_as_dict,
)

DEFAULT_PORT = 55433
SCRATCH_HOST = "127.0.0.1"
SCRATCH_USER = "postgres"
SCRATCH_DATABASE = "machina"
TEST_DATABASE = "machina_acceptance"
FORBIDDEN_PORT = 5432
MIN_PORT = 1024
MAX_PORT = 65535
REQUIRED_BINARIES = ("initdb", "pg_ctl", "psql", "pg_isready")


class AcceptanceFailure(RuntimeError):
    """A live check failed; the message is the single actionable finding."""


@dataclass(frozen=True)
class Binaries:
    """Absolute PostgreSQL client/server binaries used by the scratch cluster."""

    prefix: str
    initdb: str
    pg_ctl: str
    psql: str
    pg_isready: str
    pg_config: str | None = None


# --------------------------------------------------------------------------- #
# Pure parsing / command-plan helpers (unit-tested without a server)
# --------------------------------------------------------------------------- #


def check_port(port: int) -> int:
    """Refuse the operator's production port and invalid TCP ports."""
    if port == FORBIDDEN_PORT:
        raise ValueError(
            "refusing port 5432: this acceptance test must never touch the operator's PostgreSQL"
        )
    if not MIN_PORT <= port <= MAX_PORT:
        raise ValueError(f"port must be between {MIN_PORT} and {MAX_PORT}: {port}")
    return port


def scratch_dsn(
    port: int,
    *,
    database: str = SCRATCH_DATABASE,
    user: str = SCRATCH_USER,
) -> str:
    """A custom (non-default) DSN for the scratch cluster."""
    check_port(port)
    return f"postgresql://{user}@{SCRATCH_HOST}:{port}/{database}"


def no_path_dsn(port: int, *, user: str = SCRATCH_USER) -> str:
    """A custom DSN with no database path (PostgreSQL falls back to the role)."""
    check_port(port)
    return f"postgresql://{user}@{SCRATCH_HOST}:{port}"


def initdb_argv(initdb: str, data_dir: Path) -> list[str]:
    """Initialize the scratch cluster with trust auth and no fsync wait."""
    return [
        initdb,
        "-D",
        str(data_dir),
        "-U",
        SCRATCH_USER,
        "-A",
        "trust",
        "--no-locale",
        "-E",
        "UTF8",
        "--no-sync",
    ]


def socket_path_fits(socket_dir: Path, port: int) -> bool:
    """Whether the PostgreSQL Unix socket path fits the platform's sun_path."""
    # PostgreSQL 16 reports 103 bytes on macOS (and Linux); stay conservative.
    return len(str(Path(socket_dir) / f".s.PGSQL.{port}").encode()) <= 103


def server_settings(port: int, socket_dir: Path) -> str:
    """postgresql.conf fragment pinning loopback, the port, and the socket."""
    check_port(port)
    if not socket_path_fits(socket_dir, port):
        raise AcceptanceFailure(
            f"scratch Unix socket path is too long for PostgreSQL: "
            f"{Path(socket_dir) / f'.s.PGSQL.{port}'}"
        )
    return (
        "\n# machina native-pg acceptance scratch cluster\n"
        f"listen_addresses = '{SCRATCH_HOST}'\n"
        f"port = {port}\n"
        f"unix_socket_directories = '{socket_dir}'\n"
    )


def start_argv(pg_ctl: str, data_dir: Path, log_path: Path) -> list[str]:
    """Start the scratch cluster and wait for readiness."""
    return [pg_ctl, "-D", str(data_dir), "-l", str(log_path), "-w", "-t", "60", "start"]


def stop_argv(pg_ctl: str, data_dir: Path, *, mode: str = "fast") -> list[str]:
    """Stop the scratch cluster without disturbing anything else."""
    return [pg_ctl, "-D", str(data_dir), "-m", mode, "-w", "-t", "60", "stop"]


def hba_trusts_loopback(text: str) -> bool:
    """Whether pg_hba.conf explicitly trusts TCP connections from 127.0.0.1/32."""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = line.split()
        if (
            len(fields) >= 5
            and fields[0] in {"host", "hostssl", "hostnossl"}
            and "all" in fields[1:3]
            and "127.0.0.1/32" in fields
            and fields[-1] == "trust"
        ):
            return True
    return False


def parse_extension_rows(stdout: str) -> dict[str, str]:
    """Parse ``psql -At -F '|'`` rows of ``extension|version``."""
    extensions: dict[str, str] = {}
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        name, _, version = line.partition("|")
        if name:
            extensions[name] = version
    return extensions


def parse_server_version(stdout: str) -> str:
    """The first non-empty line of ``SHOW server_version`` output."""
    for raw in stdout.splitlines():
        value = raw.strip()
        if value:
            return value
    return ""


def plan_step_lines(steps: Iterable[object]) -> list[str]:
    """Render planned ``Step`` objects the same way the module CLI does."""
    lines: list[str] = []
    for step in steps:
        argv = tuple(getattr(step, "argv"))
        prefix = ""
        if getattr(step, "as_postgres", False):
            prefix = "as postgres: "
        elif getattr(step, "sudo", False):
            prefix = "sudo "
        lines.append(f"{prefix}{' '.join(argv)}")
    return lines


def plan_report(plan: ProvisionPlan) -> dict[str, object]:
    """A compact, JSON-safe report of one plan (commands are never executed)."""
    payload = plan_as_dict(plan)
    return {
        "supported": payload["supported"],
        "target": payload["target"],
        "reason": payload["reason"],
        "install": plan_step_lines(plan.install),
        "init": plan_step_lines(plan.init),
        "start": plan_step_lines(plan.start),
        "admin": payload["admin"],
        "server_present": payload["server_present"],
        "pgvector_present": payload["pgvector_present"],
        "pg_major": payload["pg_major"],
    }


def brew_prefix(formula: str = BREW_FORMULA) -> Path | None:
    """Locate a Homebrew formula prefix without installing anything."""
    brew = shutil.which("brew")
    if brew:
        result = subprocess.run(
            [brew, "--prefix", formula],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        candidate = Path(result.stdout.strip()) if result.returncode == 0 else None
        if candidate is not None and (candidate / "bin" / "initdb").is_file():
            return candidate
    for root in ("/opt/homebrew/opt", "/usr/local/opt"):
        candidate = Path(root) / formula
        if (candidate / "bin" / "initdb").is_file():
            return candidate
    return None


def discover_binaries(prefix: Path | None = None) -> Binaries:
    """Resolve the required PostgreSQL binaries (no downloads, no installs)."""
    resolved_prefix = prefix or brew_prefix()
    if resolved_prefix is None:
        raise AcceptanceFailure(
            f"Homebrew {BREW_FORMULA} was not found; install it and re-run this acceptance check."
        )
    paths: dict[str, str] = {}
    for name in REQUIRED_BINARIES:
        candidate = resolved_prefix / "bin" / name
        if not candidate.is_file():
            found = shutil.which(name)
            if found is None:
                raise AcceptanceFailure(
                    f"{name} is missing from {resolved_prefix}/bin and PATH; "
                    f"install Homebrew {BREW_FORMULA} and re-run."
                )
            paths[name] = found
        else:
            paths[name] = str(candidate)
    pg_config = resolved_prefix / "bin" / "pg_config"
    return Binaries(
        prefix=str(resolved_prefix),
        initdb=paths["initdb"],
        pg_ctl=paths["pg_ctl"],
        psql=paths["psql"],
        pg_isready=paths["pg_isready"],
        pg_config=str(pg_config) if pg_config.is_file() else None,
    )


def pgvector_control(binaries: Binaries) -> Path | None:
    """The installed pgvector control file for this server build."""
    if not binaries.pg_config:
        return None
    result = subprocess.run(
        [binaries.pg_config, "--sharedir"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        return None
    sharedir = result.stdout.strip()
    if not sharedir:
        return None
    return Path(sharedir) / "extension" / "vector.control"


def port_open(port: int, *, host: str = SCRATCH_HOST, timeout: float = 0.5) -> bool:
    """Whether something already accepts TCP connections on the scratch port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Live helpers
# --------------------------------------------------------------------------- #


def _run(
    argv: Sequence[str], *, label: str, timeout: float = 120.0
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=True,
        )
    except FileNotFoundError as error:
        raise AcceptanceFailure(f"{label}: {argv[0]!r} was not found") from error
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip()
        tail = "\n".join(detail.splitlines()[-8:])
        raise AcceptanceFailure(f"{label} failed (exit {error.returncode})\n{tail}") from error
    except subprocess.TimeoutExpired as error:
        raise AcceptanceFailure(f"{label} timed out after {timeout:.0f}s") from error


def _psql(
    binaries: Binaries,
    *,
    port: int,
    database: str,
    command: str,
) -> str:
    return _run(
        [
            binaries.psql,
            "-X",
            "-h",
            SCRATCH_HOST,
            "-p",
            str(port),
            "-U",
            SCRATCH_USER,
            "-d",
            database,
            "-At",
            "-F",
            "|",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            command,
        ],
        label=f"psql {database}: {command}",
        timeout=30,
    ).stdout.strip()


def _extensions(binaries: Binaries, *, port: int, database: str) -> dict[str, str]:
    return parse_extension_rows(
        _psql(
            binaries,
            port=port,
            database=database,
            command=(
                "SELECT extname, extversion FROM pg_extension "
                "WHERE extname IN ('vector', 'pg_trgm') ORDER BY extname;"
            ),
        )
    )


def _wait_ready(binaries: Binaries, port: int, *, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        result = subprocess.run(
            [binaries.pg_isready, "-h", SCRATCH_HOST, "-p", str(port)],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        last = (result.stdout or result.stderr or "").strip()
        if result.returncode == 0:
            return
        time.sleep(0.5)
    raise AcceptanceFailure(
        f"scratch PostgreSQL on {SCRATCH_HOST}:{port} did not accept connections: {last}"
    )


def _stop_cluster(binaries: Binaries | None, data_dir: Path) -> tuple[str, bool]:
    """Stop the scratch cluster; return ``(status line, fully stopped)``."""
    if binaries is None or not (data_dir / "postmaster.pid").is_file():
        return "scratch cluster was not running", True
    detail = ""
    for mode in ("fast", "immediate"):
        result = subprocess.run(
            stop_argv(binaries.pg_ctl, data_dir, mode=mode),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=90,
            check=False,
        )
        if result.returncode == 0:
            return "scratch cluster stopped", True
        lines = (result.stderr or result.stdout or "").strip().splitlines()
        detail = lines[-1] if lines else "unknown error"
    status = subprocess.run(
        [binaries.pg_ctl, "-D", str(data_dir), "status"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=30,
        check=False,
    )
    if status.returncode != 0:
        return "scratch cluster was not running (stale pid)", True
    return f"scratch cluster stop failed: {detail}", False


def _print_step_output(label: str, text: str) -> None:
    for line in (text or "").strip().splitlines():
        print(f"[{label}] {line}", flush=True)


@contextmanager
def _no_command_execution(targets: Sequence[str]) -> Iterator[dict[str, list[str]]]:
    """Patch executors to record/refuse, proving the reuse path runs no commands."""
    import machina.db.native_provision as native

    recorded: dict[str, list[str]] = {}
    originals = {target: getattr(native, target) for target in targets}

    def _refuse(name: str):
        def _recorder(*args, **kwargs):
            argv: Iterable[object] = ()
            if args:
                first = args[0]
                if hasattr(first, "argv"):
                    argv = getattr(first, "argv")
                elif isinstance(first, (list, tuple)):
                    argv = first
            rendered = " ".join(str(part) for part in argv)
            recorded.setdefault(name, []).append(rendered)
            raise AssertionError(f"unexpected command execution via {name}: {rendered}")

        return _recorder

    try:
        for target in targets:
            setattr(native, target, _refuse(target))
        yield recorded
    finally:
        for target, original in originals.items():
            setattr(native, target, original)


# --------------------------------------------------------------------------- #
# Main acceptance flow
# --------------------------------------------------------------------------- #


def run_acceptance(*, port: int = DEFAULT_PORT, prefix: Path | None = None) -> int:
    check_port(port)
    if sys.platform != "darwin":
        print(
            "[skip] this acceptance exercises the macOS/Homebrew path; "
            "run it on macOS (Linux needs a fresh host with apt/dnf/pacman).",
            flush=True,
        )
        return 2

    print(
        f"[native-pg-acceptance] host={platform.platform()} python={platform.python_version()}",
        flush=True,
    )
    binaries = discover_binaries(prefix)
    print(f"[ok] PostgreSQL binaries: {binaries.prefix}/bin", flush=True)
    control = pgvector_control(binaries)
    if control is None or not control.is_file():
        raise AcceptanceFailure(
            f"pgvector is not installed for {binaries.prefix}; "
            "install Homebrew pgvector and re-run this acceptance check."
        )
    print(f"[ok] pgvector control file: {control}", flush=True)

    version_result = _run([binaries.initdb, "--version"], label="initdb --version")
    version = parse_server_version(version_result.stdout)
    if not re.search(r"\b16\b", version):
        raise AcceptanceFailure(f"expected PostgreSQL 16 binaries, found: {version}")
    print(f"[ok] scratch server build: {version}", flush=True)

    if port_open(port):
        raise AcceptanceFailure(
            f"port {port} is already in use; stop that process or pass --port with a free port"
        )

    # Keep the prefix short: the Unix socket path (.s.PGSQL.<port>) must fit
    # macOS's 103-byte sun_path limit.
    base = Path(tempfile.mkdtemp(prefix="machina-pg-"))
    data_dir = base / "data"
    socket_dir = base / "socket"
    log_path = base / "postgres.log"
    failure: BaseException | None = None
    saved_env = {
        key: os.environ.get(key)
        for key in (
            "DATABASE_URL",
            "MACHINA_DB_MANAGE",
            "MACHINA_ENV_FILE",
            "PGDATABASE",
            "PGUSER",
        )
    }
    # A caller's libpq defaults must not change which database the no-path DSN
    # selects; the scratch cluster's role is the deterministic choice.
    os.environ.pop("PGDATABASE", None)
    os.environ.pop("PGUSER", None)

    try:
        socket_dir.mkdir()
        _run(initdb_argv(binaries.initdb, data_dir), label="initdb", timeout=120)
        settings = server_settings(port, socket_dir)
        with (data_dir / "postgresql.conf").open("a", encoding="utf-8") as handle:
            handle.write(settings)
        hba = (data_dir / "pg_hba.conf").read_text(encoding="utf-8")
        if not hba_trusts_loopback(hba):
            raise AcceptanceFailure("initdb did not produce trust auth for 127.0.0.1/32")
        print(
            f"[ok] scratch cluster initialized: {data_dir} (trust auth, {SCRATCH_HOST}:{port})",
            flush=True,
        )

        try:
            _run(start_argv(binaries.pg_ctl, data_dir, log_path), label="pg_ctl start", timeout=90)
        except AcceptanceFailure as error:
            tail = ""
            if log_path.is_file():
                tail = "\n".join(
                    log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
                )
            raise AcceptanceFailure(f"{error}\n{tail}".strip()) from error
        _wait_ready(binaries, port)
        server_version = parse_server_version(
            _psql(binaries, port=port, database="postgres", command="SHOW server_version;")
        )
        print(
            f"[ok] scratch server ready: PostgreSQL {server_version} on {SCRATCH_HOST}:{port}",
            flush=True,
        )

        scratch = scratch_dsn(port)
        target = classify_target(scratch)
        if target != "custom":
            raise AcceptanceFailure(f"scratch DSN must classify as custom, got {target!r}")
        print(
            "[ok] scratch DSN classified custom (Setup may reuse it, never reinstall)", flush=True
        )

        operator_env = base / "operator.env"
        operator_dsn = "postgresql://operator@db.example.com:6543/machina"
        operator_env.write_text(
            f"DATABASE_URL={operator_dsn}\nOPENAI_API_KEY=untouched\n", encoding="utf-8"
        )
        operator_before = operator_env.read_bytes()

        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("MACHINA_DB_MANAGE", None)
        with _no_command_execution(("_run_step", "_run", "_install_pgvector")) as recorded:
            no_path = no_path_dsn(port)
            if classify_target(no_path) != "custom":
                raise AcceptanceFailure("a no-path scratch DSN must classify as custom")
            no_path_returned = ensure(dsn=no_path, env_file=operator_env, allow_install=False)
            if no_path_returned != no_path:
                raise AcceptanceFailure(
                    f"no-path ensure() changed the operator DSN: {no_path_returned!r}"
                )
            effective = _extensions(binaries, port=port, database=SCRATCH_USER)
            if {"vector", "pg_trgm"} - set(effective):
                raise AcceptanceFailure(
                    "a no-path DSN did not provision its effective database "
                    f"({SCRATCH_USER}): {sorted(effective)}"
                )
            unused = _psql(
                binaries,
                port=port,
                database="postgres",
                command="SELECT count(*) FROM pg_database WHERE datname = 'machina';",
            )
            if unused != "0":
                raise AcceptanceFailure(
                    "a no-path DSN created an unused machina database as a side effect"
                )
            print(
                "[ok] no-path DSN provisioned its effective database "
                f"({SCRATCH_USER}), not an unused machina",
                flush=True,
            )

            returned = ensure(dsn=scratch, env_file=operator_env, allow_install=False)
            if returned != scratch:
                raise AcceptanceFailure(
                    "ensure() returned a different DSN; the operator URL must be preserved "
                    f"({returned!r})"
                )
            if operator_env.read_bytes() != operator_before:
                raise AcceptanceFailure("ensure() rewrote the operator environment file")
            if os.environ.get("MACHINA_DB_MANAGE") is not None:
                raise AcceptanceFailure("ensure() claimed management of a custom server")
            print("[ok] ensure() reused the custom scratch server and kept the DSN", flush=True)
            print("[ok] operator env unchanged byte-for-byte", flush=True)

            scratch_env = base / "scratch.env"
            scratch_env.write_text(
                f"DATABASE_URL={scratch}\nMACHINA_ACCEPTANCE_KEEP=1\n", encoding="utf-8"
            )
            scratch_before = scratch_env.read_bytes()
            from_env = ensure(env_file=scratch_env, allow_install=False)
            if from_env != scratch:
                raise AcceptanceFailure(
                    f"ensure(env_file=...) returned {from_env!r}, expected the scratch DSN"
                )
            if scratch_env.read_bytes() != scratch_before:
                raise AcceptanceFailure("ensure(env_file=...) rewrote the scratch environment file")
            print("[ok] ensure(env_file=...) reused DATABASE_URL without rewriting it", flush=True)
        if recorded:
            raise AcceptanceFailure(f"unexpected executed commands: {recorded}")

        extensions = _extensions(binaries, port=port, database=SCRATCH_DATABASE)
        missing = {"vector", "pg_trgm"} - set(extensions)
        if missing:
            raise AcceptanceFailure(f"missing required extension(s) in machina: {sorted(missing)}")
        print(
            f"[ok] machina extensions: {', '.join(sorted(extensions))} "
            f"(vector {extensions['vector']})",
            flush=True,
        )

        from machina.db.provision import ensure_database

        test_dsn = scratch_dsn(port, database=TEST_DATABASE)
        effective_test = asyncio.run(ensure_database(test_dsn))
        if effective_test != test_dsn:
            raise AcceptanceFailure(
                f"ensure_database() returned {effective_test!r}, expected {test_dsn!r}"
            )
        test_extensions = _extensions(binaries, port=port, database=TEST_DATABASE)
        if {"vector", "pg_trgm"} - set(test_extensions):
            raise AcceptanceFailure("test database is missing vector/pg_trgm")
        print(
            f"[ok] test database {TEST_DATABASE} created with vector + pg_trgm",
            flush=True,
        )

        installed = detect_plan(INSTALLER_DEFAULT_DB_URL)
        installed_report = plan_report(installed)
        if installed.host.system != "macos" or installed.host.manager != "brew":
            raise AcceptanceFailure(
                f"expected the macOS/brew plan, got {installed.host.system}/{installed.host.manager}"
            )
        if (
            not installed.server_present
            or not installed.pgvector_present
            or installed.pg_major != 16
        ):
            raise AcceptanceFailure(
                "detect_plan did not find the installed PostgreSQL 16 + pgvector: "
                f"server={installed.server_present} pgvector={installed.pgvector_present} "
                f"major={installed.pg_major}"
            )
        if installed_report["install"]:
            raise AcceptanceFailure(
                f"installed host still plans package installs: {installed_report['install']}"
            )
        print(
            "[ok] detect_plan: macOS/brew, PostgreSQL 16 + pgvector present, no install needed",
            flush=True,
        )
        _print_step_output(
            "plan", f"target={installed_report['target']} reason={installed_report['reason']}"
        )
        _print_step_output("plan", f"install={installed_report['install']}")
        _print_step_output("plan", f"start={installed_report['start']}")
        _print_step_output("plan", f"admin={installed_report['admin']}")

        fresh = build_plan(
            installed.host,
            target="default",
            server_present=False,
            pgvector_present=False,
            pg_major=None,
            cluster_initialized=False,
        )
        fresh_report = plan_report(fresh)
        if not fresh_report["install"]:
            raise AcceptanceFailure("fresh-host plan did not include a Homebrew install step")
        if not any("brew install" in line for line in fresh_report["install"]):
            raise AcceptanceFailure(
                f"fresh-host plan is not a Homebrew install: {fresh_report['install']}"
            )
        if not any("brew services start" in line for line in fresh_report["start"]):
            raise AcceptanceFailure(
                f"fresh-host plan is missing the Homebrew service start: {fresh_report['start']}"
            )
        print("[ok] simulated fresh macOS plan (not executed):", flush=True)
        _print_step_output("plan", f"install={fresh_report['install']}")
        _print_step_output("plan", f"start={fresh_report['start']}")
        print(
            "[ok] no install, start, service, sudo, or Docker command was executed "
            "(read-only plan detection is allowed)",
            flush=True,
        )

    except BaseException as error:  # noqa: BLE001 - cleanup must cover every exit
        failure = error
        if isinstance(error, AcceptanceFailure):
            print(f"[fail] {error}", file=sys.stderr, flush=True)
        else:
            print(f"[fail] {type(error).__name__}: {error}", file=sys.stderr, flush=True)
    finally:
        stop_status, stopped = _stop_cluster(binaries, data_dir)
        for key, value in saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if stopped:
            try:
                shutil.rmtree(base)
                cleanup = "scratch temp removed"
            except OSError as error:
                cleanup = f"could not remove {base}: {error}"
                if failure is None:
                    failure = AcceptanceFailure(cleanup)
        else:
            cleanup = f"scratch temp left at {base} because the server did not stop"
            if failure is None:
                failure = AcceptanceFailure(cleanup)
        print(f"[ok] {stop_status}; {cleanup}", flush=True)
        if port_open(port):
            print(
                f"[fail] something still listens on {SCRATCH_HOST}:{port}",
                file=sys.stderr,
                flush=True,
            )
            if failure is None:
                failure = AcceptanceFailure(f"scratch port {port} was not released")

    if failure is not None:
        print("RESULT: FAIL", flush=True)
        return 1
    print("RESULT: PASS", flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="verify_native_pg.py",
        description=(
            "Exercise native PostgreSQL provisioning against a disposable "
            "Homebrew cluster on 127.0.0.1:55433. Never touches 5432."
        ),
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--prefix",
        type=pathlib.Path,
        default=None,
        help=f"Homebrew {BREW_FORMULA} prefix (default: brew --prefix {BREW_FORMULA})",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        check_port(args.port)
        return run_acceptance(port=args.port, prefix=args.prefix)
    except (AcceptanceFailure, ValueError) as error:
        print(f"[fail] {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
