"""Lifecycle for the installer-owned Docker PostgreSQL container.

The TUI, ``machina serve``, ``machina init``, and ``machina doctor`` are
clients of the same database. Each takes a small lease before starting and
releases it on shutdown. When the last live client exits, the managed ``machina-db``
container is stopped; the next client starts it again. If the container does
not exist, a client starts Docker and creates it, persists a generated
``DATABASE_URL``, and applies the schema. Native/external PostgreSQL is never
started, created, or stopped.

Set ``MACHINA_DB_MANAGE=0`` to opt out. ``auto`` (default) only manages a
loopback ``machina`` database backed by the ``machina-db`` container.
``MACHINA_DB_BACKEND=native|existing`` disables management entirely; an
explicit ``MACHINA_DB_BACKEND=docker`` selects the managed container.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from machina.core.child_process import process_start_marker
from machina.security.store_fence import store_lock

logger = logging.getLogger(__name__)
_CONTAINER = "machina-db"
_STALE_SECONDS = 24 * 60 * 60
_DEFAULT_DB = "postgresql://postgres:postgres@127.0.0.1:5432/machina"
_PGVECTOR_IMAGE = (
    "pgvector/pgvector:pg16@sha256:7b822b0aac60967beb1ea5e576b8602c94c300a157d187f385ae3e0da199b90a"
)


@dataclass(frozen=True)
class DbLease:
    path: Path
    container: str
    role: str = "tui"


def _home() -> Path:
    override = os.environ.get("MACHINA_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".machina"


def _state_dir() -> Path:
    override = os.environ.get("MACHINA_DB_STATE_DIR", "").strip()
    return Path(override).expanduser() if override else _home() / "run" / "db-clients"


def _managed_port() -> int:
    raw = os.environ.get("MACHINA_DB_PORT", "5432").strip()
    try:
        port = int(raw or "5432")
    except ValueError:
        return 5432
    return port if 1 <= port <= 65535 else 5432


def _database_url() -> str:
    try:
        from machina.core.config import config

        value = str(config.get("database_url") or "").strip()
    except Exception:
        value = os.environ.get("DATABASE_URL", "").strip()
    return value or _DEFAULT_DB


def _managed_container() -> str | None:
    from machina.db.backend import configured_db_backend

    backend = configured_db_backend()
    if backend in ("native", "existing"):
        # The human chose a database Machina does not own. Never start,
        # create, align, or stop Docker for it.
        return None
    if backend != "docker":
        # ``auto`` keeps the legacy opt-out; an explicit ``docker`` choice is
        # the current, deliberate preference and wins over an old flag.
        mode = os.environ.get("MACHINA_DB_MANAGE", "auto").strip().lower()
        if mode in ("0", "false", "no", "off"):
            return None
    if not shutil.which("docker"):
        return None
    try:
        parsed = urlparse(_database_url())
        configured_port = parsed.port
    except ValueError:
        return None
    if (parsed.hostname or "").lower() not in {"127.0.0.1", "localhost", "::1"}:
        return None
    if (parsed.path or "").lstrip("/") not in {"machina", ""}:
        return None
    managed_port = _managed_port()
    allowed_ports = {managed_port} if "MACHINA_DB_PORT" in os.environ else {5432}
    if (5432 if configured_port is None else configured_port) not in allowed_ports:
        return None
    container = os.environ.get("MACHINA_DB_CONTAINER", _CONTAINER).strip() or _CONTAINER
    return container


def _docker_ready() -> bool:
    try:
        result = subprocess.run(["docker", "info"], capture_output=True, timeout=8, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _start_docker_daemon() -> bool:
    """Best-effort start for Docker Desktop / the local Docker service."""
    if _docker_ready():
        return True
    launched = False
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            / "Docker"
            / "Docker"
            / "Docker Desktop.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Docker" / "Docker Desktop.exe",
        ]
        for path in candidates:
            if path.is_file():
                try:
                    subprocess.Popen(
                        [str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                    )
                except OSError:
                    continue
                launched = True
                break
    elif sys.platform == "darwin":
        try:
            launched = (
                subprocess.run(
                    ["open", "-a", "Docker"], capture_output=True, timeout=10, check=False
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            launched = False
    else:
        with suppress(OSError, subprocess.TimeoutExpired):
            launched = (
                subprocess.run(
                    ["systemctl", "start", "docker"], capture_output=True, timeout=15, check=False
                ).returncode
                == 0
            )
    if not launched:
        return False
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if _docker_ready():
            return True
        time.sleep(1)
    return False


def _managed_url_and_password() -> tuple[str, str, int]:
    """Pick the URL/password for a managed container.

    A persisted custom password is reused. Otherwise a fresh one is generated;
    an existing named volume may still carry the old password, so the caller
    must align the role before advertising the URL.
    """
    parsed = urlparse(_database_url())
    port = parsed.port or _managed_port()
    password = parsed.password or ""
    if password and password != "postgres":
        return _database_url(), password, port
    password = secrets.token_hex(16)
    return f"postgresql://postgres:{password}@127.0.0.1:{port}/machina", password, port


def _set_container_password(container: str, password: str) -> bool:
    """Repair the role password for an existing volume via the trusted socket.

    The official image applies ``POSTGRES_PASSWORD`` only when it initializes
    an empty data directory. A named volume that predates the container keeps
    its old password, so setting the environment variable alone locks the
    operator out. ``psql`` over the container's local socket is trusted.
    """
    escaped = password.replace("'", "''")
    try:
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container,
                "psql",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-v",
                "ON_ERROR_STOP=1",
            ],
            input=f"ALTER USER postgres PASSWORD '{escaped}';\n",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _create_container(container: str) -> bool:
    url, password, port = _managed_url_and_password()
    try:
        result = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                container,
                "--restart",
                "unless-stopped",
                "-e",
                "POSTGRES_USER=postgres",
                "-e",
                f"POSTGRES_PASSWORD={password}",
                "-e",
                "POSTGRES_DB=machina",
                "-p",
                f"127.0.0.1:{port}:5432",
                "-v",
                "machina-pgdata:/var/lib/postgresql/data",
                _PGVECTOR_IMAGE,
            ],
            capture_output=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    for _ in range(60):
        ready = None
        with suppress(OSError, subprocess.TimeoutExpired):
            ready = subprocess.run(
                ["docker", "exec", container, "pg_isready", "-U", "postgres", "-d", "machina"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        if ready is not None and ready.returncode == 0:
            break
        time.sleep(1)
    else:
        logger.warning("database container did not become ready")
        _remove_failed_container(container)
        return False
    if not _set_container_password(container, password):
        logger.warning(
            "database role password could not be aligned with the managed URL; "
            "leaving the container and volume intact"
        )
        return False
    if not _initialize_schema(url):
        # Do not delete a container that may hold the only copy of user data.
        logger.warning("database schema initialization failed; container left in place")
        return False
    try:
        from machina.security.env_file import find_env_file, set_env_values

        set_env_values({"DATABASE_URL": url, "MACHINA_DB_PORT": str(port)}, find_env_file())
    except Exception:
        # The volume is still accessible: the next attempt recomputes and
        # realigns the password via the local socket. Never delete it here.
        logger.warning("could not persist the generated database URL")
        return False
    os.environ["DATABASE_URL"] = url
    os.environ["MACHINA_DB_PORT"] = str(port)
    try:
        from machina.core.config import config

        config.set("database_url", url)
    except Exception:
        logger.debug("could not refresh in-process database URL")
    return True


def _align_existing_container(container: str) -> bool:
    """Repair an existing container's role password and persist its URL.

    The named volume may predate the current container/env, and a failed
    previous initialization may have left the container without a persisted
    URL. The local socket lets us align the role without deleting data.
    """
    url, password, port = _managed_url_and_password()
    ready = False
    for _ in range(30):
        with suppress(OSError, subprocess.TimeoutExpired):
            probe = subprocess.run(
                ["docker", "exec", container, "pg_isready", "-U", "postgres", "-d", "machina"],
                capture_output=True,
                timeout=10,
                check=False,
            )
            if probe.returncode == 0:
                ready = True
                break
        time.sleep(1)
    if not ready or not _set_container_password(container, password):
        logger.warning("could not align the managed database role; leaving data intact")
        return False
    try:
        from machina.security.env_file import find_env_file, set_env_values

        set_env_values({"DATABASE_URL": url, "MACHINA_DB_PORT": str(port)}, find_env_file())
    except Exception:
        logger.warning("could not persist the managed database URL")
        return False
    os.environ["DATABASE_URL"] = url
    os.environ["MACHINA_DB_PORT"] = str(port)
    try:
        from machina.core.config import config

        config.set("database_url", url)
    except Exception:
        logger.debug("could not refresh in-process database URL")
    return True


def _remove_failed_container(container: str) -> None:
    with suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            ["docker", "rm", "-f", container], capture_output=True, timeout=20, check=False
        )


def _initialize_schema(url: str) -> bool:
    """Create the schema for a freshly provisioned container."""
    try:
        import asyncio

        from machina.db.connection import db

        async def _run() -> None:
            db.dsn = url
            await db.connect()
            try:
                await db.initialize_schema()
            finally:
                await db.close()

        asyncio.run(_run())
        return True
    except Exception as error:
        logger.warning("automatic database schema initialization failed: %s", type(error).__name__)
        return False


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            kernel32.CloseHandle(handle)
            return True
        except Exception:
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as error:
        return getattr(error, "errno", None) != errno.ESRCH
    return True


def live_clients(directory: Path | None = None) -> list[dict[str, object]]:
    """Live client leases (pid, role, path), pruning dead/stale files."""
    directory = directory if directory is not None else _state_dir()
    live: list[dict[str, object]] = []
    now = time.time()
    if not directory.is_dir():
        return live
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("lease must be a JSON object")
            pid = int(data.get("pid") or 0)
            role = str(data.get("role") or "tui")
            child_pid = int(data.get("child_pid") or 0)
            alive = _alive(pid)
            if alive:
                recorded = data.get("start_marker")
                current = process_start_marker(pid) if recorded else None
                if current:
                    alive = current == recorded
                elif not recorded:
                    alive = now - path.stat().st_mtime <= _STALE_SECONDS
        except (OSError, ValueError, TypeError, OverflowError):
            path.unlink(missing_ok=True)
            continue
        if alive:
            live.append({"path": path, "pid": pid, "role": role, "child_pid": child_pid})
        else:
            path.unlink(missing_ok=True)
    return live


def _write_lease(path: Path, data: dict) -> None:
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def acquire(role: str = "tui") -> DbLease | None:
    """Start/create the managed container if needed and take a client lease."""
    container = _managed_container()
    if container is None:
        return None
    if not _start_docker_daemon():
        return None
    directory = _state_dir()
    try:
        # Serialize the container transition and lease registration with idle
        # shutdown. Otherwise a new client can lease a container about to stop.
        with store_lock(directory / "lifecycle"):
            probe = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Status}}", container],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if probe.returncode != 0:
                if not _create_container(container):
                    return None
            elif probe.stdout.strip() != "running":
                started = subprocess.run(
                    ["docker", "start", container], capture_output=True, timeout=30, check=False
                )
                if started.returncode != 0:
                    return None
            else:
                # Best-effort repair for a volume that predates the current
                # container/env. A failure here is reported by the DB connect
                # path; it must not prevent the lease from being recorded.
                try:
                    _align_existing_container(container)
                except Exception as error:
                    logger.warning("managed database alignment failed: %s", type(error).__name__)
            lease_path = directory / f"{os.getpid()}-{secrets.token_hex(6)}.json"
            _write_lease(
                lease_path,
                {
                    "pid": os.getpid(),
                    "role": role,
                    "created_at": time.time(),
                    "start_marker": process_start_marker(os.getpid()),
                },
            )
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        logger.warning("database lifecycle lease failed: %s", type(error).__name__)
        return None
    return DbLease(lease_path, container, role)


def set_child_pid(lease: DbLease | None, pid: int) -> None:
    """Record the UI child PID so a global stop can signal it, not its parent."""
    if lease is None or pid <= 0:
        return
    try:
        data = json.loads(lease.path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        data["child_pid"] = pid
        _write_lease(lease.path, data)
    except (OSError, ValueError):
        logger.debug("could not record child pid for database lease")


def release(lease: DbLease | None) -> None:
    """Drop one lease; stop the container when no other live client remains."""
    if lease is None:
        return
    try:
        directory = lease.path.parent
        with store_lock(directory / "lifecycle"):
            lease.path.unlink(missing_ok=True)
            if not live_clients(directory):
                subprocess.run(
                    ["docker", "stop", "--time", "10", lease.container],
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        logger.warning("database lifecycle stop failed: %s", type(error).__name__)


def stop_if_idle() -> bool:
    """Stop the managed container only when no live Machina client remains."""
    container = _managed_container()
    if container is None:
        return False
    try:
        directory = _state_dir()
        with store_lock(directory / "lifecycle"):
            if live_clients(directory):
                return False
            probe = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Status}}", container],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if probe.returncode != 0 or probe.stdout.strip() != "running":
                return False
            result = subprocess.run(
                ["docker", "stop", "--time", "10", container],
                capture_output=True,
                timeout=30,
                check=False,
            )
            return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
