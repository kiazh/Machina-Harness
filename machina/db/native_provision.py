"""Conservative native PostgreSQL provisioning for hosts without Docker.

Docker remains the preferred installer path. This module is the fallback when
Docker is unavailable: it detects the host, reuses an existing reachable
PostgreSQL when possible, and otherwise plans/executes the official package
manager install (Homebrew on macOS, apt/dnf/pacman on Linux).

Design rules:

* PostgreSQL is the only store. There is no SQLite fallback and no second
  data model.
* A reachable server is never reinstalled or stopped. A custom
  ``DATABASE_URL`` is never replaced.
* Detection and command planning are pure functions (see ``Host``,
  ``Step``, ``ProvisionPlan`` and ``build_plan``) so tests can cover every
  branch without sudo, network access, or a real package manager.
* The executor fails closed with one actionable Setup step. It never prints a
  manual checklist as the main path.
* Success means the target database is reachable and both required
  extensions (``vector`` and ``pg_trgm``) exist. The installer then runs
  ``machina init`` as the real schema health check.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from machina.db.provision import database_name

# The installer-owned placeholder (kept in sync with tools/install-helpers.sh).
INSTALLER_DEFAULT_DB_URL = "postgresql://postgres:postgres@localhost:5432/machina"
DEFAULT_DATABASE = "machina"
DEFAULT_PORT = 5432
BREW_FORMULA = "postgresql@16"
PGVECTOR_TAG = "v0.8.7"
PGVECTOR_SHA = "f37c13f68b57d2c3472b2214fbcff699d6d34876"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# One-action failures. Keep each message to a single decision for the user.
DOCKER_ACTION = (
    "Install Docker Desktop (https://www.docker.com/products/docker-desktop/) "
    "and re-run Setup; Setup will provision PostgreSQL automatically."
)
NO_MANAGER_ACTION = (
    "Install Docker Desktop (or use a host with Homebrew, apt-get, dnf, or pacman) "
    "and re-run Setup."
)
NO_SUDO_ACTION = (
    "Re-run Setup from an account that can use sudo so Setup can install and start PostgreSQL."
)
CUSTOM_URL_ACTION = (
    "Start the PostgreSQL server referenced by DATABASE_URL, then re-run Setup; "
    "Setup will not replace a custom DATABASE_URL or install over an external server."
)
MISSING_LOCAL_ACTION = "Start the PostgreSQL server referenced by DATABASE_URL, then re-run Setup."
PGVECTOR_ACTION = (
    "Install the pgvector extension for this PostgreSQL server (or install Docker "
    "Desktop) and re-run Setup."
)
SCHEMA_ACTION = (
    "Grant the DATABASE_URL role permission to create the machina database and "
    "extensions (or use the installer default), then re-run Setup."
)
PORT_CONFLICT_ACTION = (
    "A PostgreSQL server is already listening on 127.0.0.1:{port}, but DATABASE_URL "
    "cannot connect to it. Set DATABASE_URL to that server's credentials, then re-run Setup."
)

_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_HEX_RE = re.compile(r"^[0-9a-f]{16,128}$")
_VERSION_RE = re.compile(r"PostgreSQL\)?\s+(\d+)", re.IGNORECASE)


class NativeProvisionError(RuntimeError):
    """A provisioning failure that already contains one actionable next step."""


class _PgvectorUnavailable(Exception):
    """The reachable server does not expose the pgvector extension yet."""


@dataclass(frozen=True)
class Host:
    """Detected host facts used by the pure planner."""

    system: str  # macos | linux | windows | other
    distro: str = ""
    manager: str | None = None  # brew | apt | dnf | pacman
    is_root: bool = False
    has_systemd: bool = False
    wsl: bool = False


@dataclass(frozen=True)
class Step:
    """One planned command. Pure data: nothing here executes in a test."""

    argv: tuple[str, ...]
    sudo: bool = False
    as_postgres: bool = False
    label: str = ""


@dataclass(frozen=True)
class ProvisionPlan:
    """A conservative plan for one host/target combination."""

    host: Host
    target: str  # default | loopback-machina | custom
    supported: bool
    reason: str
    install: tuple[Step, ...] = ()
    init: tuple[Step, ...] = ()
    start: tuple[Step, ...] = ()
    admin: str = "none"  # current-user | postgres-os-user | none
    deferred_pgvector_major: bool = False
    server_present: bool = False
    pgvector_present: bool = False
    pg_major: int | None = None


# --------------------------------------------------------------------------- #
# Pure detection
# --------------------------------------------------------------------------- #


def parse_os_release(text: str) -> dict[str, str]:
    """Parse ``/etc/os-release`` into a dictionary (quotes stripped)."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def normalize_system(system: str) -> str:
    """Map ``platform.system()``/``uname`` output to a stable family name."""
    lowered = (system or "").strip().lower()
    if lowered in {"darwin", "macos", "mac"}:
        return "macos"
    if lowered in {"linux"}:
        return "linux"
    if lowered in {"windows"} or lowered.startswith(("mingw", "msys", "cygwin")):
        return "windows"
    return "other"


def detect_host(
    *,
    system: str,
    os_release: str = "",
    which: Callable[[str], str | None] | None = None,
    is_root: bool = False,
    has_systemd: bool = False,
    wsl: bool = False,
) -> Host:
    """Detect the OS family and preferred package manager.

    ``which`` is injectable so tests never touch the real PATH.
    """
    resolver = which or shutil.which
    family = normalize_system(system)
    release = parse_os_release(os_release)
    distro = release.get("ID", "").lower()
    manager: str | None = None
    if family == "macos":
        if resolver("brew"):
            manager = "brew"
    elif family == "linux":
        for candidate in ("apt-get", "dnf", "pacman"):
            if resolver(candidate):
                manager = candidate.removesuffix("-get")
                break
    return Host(
        system=family,
        distro=distro,
        manager=manager,
        is_root=is_root,
        has_systemd=has_systemd,
        wsl=wsl,
    )


def server_major(version_output: str) -> int | None:
    """Extract the PostgreSQL major version from ``postgres --version``."""
    match = _VERSION_RE.search(version_output or "")
    if not match:
        return None
    major = int(match.group(1))
    return major if 9 <= major <= 99 else None


def pgvector_control_path(sharedir: str | os.PathLike[str]) -> Path:
    """The pgvector control file a server build must expose."""
    return Path(sharedir) / "extension" / "vector.control"


def pgvector_available(sharedir: str | os.PathLike[str] | None) -> bool:
    """Whether ``vector.control`` exists under a known PostgreSQL sharedir."""
    return bool(sharedir) and pgvector_control_path(sharedir).is_file()


def classify_target(dsn: str) -> str:
    """Classify a DSN for provisioning safety.

    ``default`` may be installed/started/bootstrapped. ``loopback-machina``
    may only be started (existing credentials are preserved). Anything else
    is ``custom`` and is never touched.
    """
    value = (dsn or "").strip()
    if not value or value == INSTALLER_DEFAULT_DB_URL:
        return "default"
    try:
        parts = urlsplit(value)
        port = parts.port or DEFAULT_PORT
        database = database_name(value)
    except ValueError:
        return "custom"
    if parts.scheme not in {"postgres", "postgresql"}:
        return "custom"
    host = (parts.hostname or "").lower()
    if host not in LOOPBACK_HOSTS or port != DEFAULT_PORT or database != DEFAULT_DATABASE:
        return "custom"
    user = parts.username or ""
    password = parts.password or ""
    if user in {"", "postgres"} and password in {"", "postgres"}:
        return "default"
    return "loopback-machina"


def dsn_port(dsn: str) -> int:
    """Return the DSN port, defaulting to 5432."""
    with suppress(ValueError):
        return urlsplit(dsn).port or DEFAULT_PORT
    return DEFAULT_PORT


def admin_mode(host: Host) -> str:
    """How Setup obtains a superuser connection for bootstrap."""
    if host.manager == "brew":
        return "current-user"
    if host.manager in {"apt", "dnf", "pacman"}:
        return "postgres-os-user"
    return "none"


def admin_psql_argv(
    host: Host,
    *,
    psql: str,
    user: str,
    port: int = DEFAULT_PORT,
    is_root: bool = False,
    has_runuser: bool = False,
    has_sudo: bool = False,
    command: str | None = None,
) -> tuple[str, ...] | None:
    """Build the admin psql argv, or ``None`` when no admin path exists.

    macOS/Homebrew authenticates as the current OS user over loopback. Linux
    package installs use the postgres OS user over the local socket (peer
    auth), via sudo or runuser. Passwords never appear in argv.
    """
    if host.system == "macos":
        base = (
            psql,
            "-X",
            "-h",
            "127.0.0.1",
            "-p",
            str(port),
            "-U",
            user,
            "-d",
            "postgres",
        )
    elif host.system == "linux":
        if is_root:
            if not has_runuser:
                return None
            prefix = ("runuser", "-u", "postgres", "--")
        elif has_sudo:
            prefix = ("sudo", "-u", "postgres", "--")
        else:
            return None
        base = (*prefix, psql, "-X", "-d", "postgres")
    else:
        return None
    tail: tuple[str, ...]
    if command is None:
        tail = ("-v", "ON_ERROR_STOP=1", "-f", "-")
    else:
        tail = ("-Atq", "-c", command)
    return (*base, *tail)


def choose_role(existing_roles: Iterable[str], *, token: str) -> str:
    """Pick a role name without resetting a pre-existing ``machina`` role.

    Mirrors the installer audit rule: never reset an existing role's
    password as an automatic repair. If ``machina`` already exists, a fresh
    ``machina_<hex>`` role is used instead.
    """
    existing = set(existing_roles)
    if "machina" not in existing:
        return "machina"
    suffix = re.sub(r"[^0-9a-f]", "", token.lower())[:8] or "00000000"
    for attempt in range(32):
        candidate = f"machina_{suffix}" if attempt == 0 else f"machina_{suffix}{attempt}"
        if candidate not in existing:
            return candidate[:63]
    raise NativeProvisionError(
        "Setup could not choose a fresh PostgreSQL role name; install Docker Desktop "
        "and re-run Setup."
    )


def bootstrap_sql(role: str, password: str, *, create_database: bool) -> str:
    """SQL that creates a dedicated superuser role and (optionally) the DB.

    The role/password are generated from safe alphabets before this point.
    The password travels on stdin, never argv, and callers redact it from
    error output.
    """
    if not _ROLE_RE.fullmatch(role):
        raise ValueError(f"unsafe PostgreSQL role name: {role!r}")
    if not _HEX_RE.fullmatch(password):
        raise ValueError("generated PostgreSQL password is not hex")
    statements = [f"CREATE ROLE {role} LOGIN SUPERUSER PASSWORD '{password}';"]
    if create_database:
        statements.append(f'CREATE DATABASE "{DEFAULT_DATABASE}" OWNER {role};')
    return "\n".join(statements) + "\n"


def pgvector_package(manager: str, major: int | None) -> str | None:
    """The distro package that provides pgvector, if one is known."""
    if manager == "apt":
        return f"postgresql-{major}-pgvector" if major else None
    if manager in {"dnf", "pacman", "brew"}:
        return "pgvector"
    return None


def install_steps(
    host: Host,
    *,
    need_server: bool,
    need_pgvector: bool,
    pg_major: int | None,
) -> tuple[Step, ...]:
    """Plan package installs. Deferred apt pgvector is handled by the caller."""
    manager = host.manager
    if manager is None:
        return ()
    steps: list[Step] = []
    if manager == "apt":
        package = pgvector_package(manager, pg_major)
        installing = need_server or (need_pgvector and package is not None)
        if installing:
            steps.append(
                Step(
                    ("apt-get", "update"),
                    sudo=True,
                    label="Refreshing apt package lists",
                )
            )
        if need_server:
            steps.append(
                Step(
                    ("apt-get", "install", "-y", "postgresql", "postgresql-contrib"),
                    sudo=True,
                    label="Installing PostgreSQL (apt)",
                )
            )
        if need_pgvector and package:
            steps.append(
                Step(
                    ("apt-get", "install", "-y", package),
                    sudo=True,
                    label="Installing pgvector (apt)",
                )
            )
    elif manager == "dnf":
        packages: list[str] = []
        if need_server:
            packages.extend(("postgresql-server", "postgresql-contrib"))
        if need_pgvector:
            package = pgvector_package(manager, pg_major)
            if package:
                packages.append(package)
        if packages:
            steps.append(
                Step(
                    ("dnf", "install", "-y", *packages),
                    sudo=True,
                    label="Installing PostgreSQL + pgvector (dnf)",
                )
            )
    elif manager == "pacman":
        packages = []
        if need_server:
            packages.append("postgresql")
        if need_pgvector:
            package = pgvector_package(manager, pg_major)
            if package:
                packages.append(package)
        if packages:
            steps.append(
                Step(
                    ("pacman", "-S", "--needed", "--noconfirm", *packages),
                    sudo=True,
                    label="Installing PostgreSQL + pgvector (pacman)",
                )
            )
    elif manager == "brew":
        packages = []
        if need_server:
            packages.append(BREW_FORMULA)
        if need_pgvector:
            package = pgvector_package(manager, pg_major)
            if package:
                packages.append(package)
        if packages:
            steps.append(
                Step(
                    ("brew", "install", *packages),
                    label="Installing PostgreSQL + pgvector (Homebrew)",
                )
            )
    return tuple(steps)


def cluster_init_steps(host: Host, *, initialized: bool) -> tuple[Step, ...]:
    """Plan cluster initialization for package managers that need it."""
    if initialized:
        return ()
    if host.manager == "dnf":
        return (
            Step(
                ("postgresql-setup", "--initdb"),
                sudo=True,
                label="Initializing the PostgreSQL cluster",
            ),
        )
    if host.manager == "pacman":
        data_dir = "/var/lib/postgres/data"
        return (
            Step(
                ("install", "-d", "-o", "postgres", "-g", "postgres", data_dir),
                sudo=True,
                label="Creating the PostgreSQL data directory",
            ),
            Step(
                ("initdb", "-D", data_dir),
                as_postgres=True,
                label="Initializing the PostgreSQL cluster",
            ),
        )
    return ()


def service_start_steps(host: Host) -> tuple[Step, ...]:
    """Plan an idempotent service start (never a stop/restart)."""
    if host.manager == "brew":
        return (
            Step(
                ("brew", "services", "start", BREW_FORMULA),
                label="Starting PostgreSQL (Homebrew)",
            ),
        )
    if host.manager in {"apt", "dnf", "pacman"}:
        if host.has_systemd:
            return (
                Step(
                    ("systemctl", "start", "postgresql"),
                    sudo=True,
                    label="Starting PostgreSQL (systemd)",
                ),
            )
        return (
            Step(
                ("service", "postgresql", "start"),
                sudo=True,
                label="Starting PostgreSQL (service)",
            ),
        )
    return ()


def build_plan(
    host: Host,
    *,
    target: str,
    server_present: bool,
    pgvector_present: bool,
    pg_major: int | None,
    cluster_initialized: bool,
) -> ProvisionPlan:
    """Compose a conservative provisioning plan from detected facts.

    Pure: no filesystem, subprocess, or network access.
    """
    if target == "custom":
        return ProvisionPlan(
            host=host,
            target=target,
            supported=False,
            reason=CUSTOM_URL_ACTION,
        )
    if host.manager is None:
        return ProvisionPlan(
            host=host,
            target=target,
            supported=False,
            reason=NO_MANAGER_ACTION,
            server_present=server_present,
            pgvector_present=pgvector_present,
            pg_major=pg_major,
        )
    if target == "loopback-machina":
        if not server_present:
            return ProvisionPlan(
                host=host,
                target=target,
                supported=False,
                reason=MISSING_LOCAL_ACTION,
                server_present=False,
                pgvector_present=pgvector_present,
                pg_major=pg_major,
            )
        # Existing credentials are preserved: only an idempotent start.
        return ProvisionPlan(
            host=host,
            target=target,
            supported=True,
            reason="Starting the existing PostgreSQL server; credentials are preserved.",
            start=service_start_steps(host),
            admin="none",
            server_present=True,
            pgvector_present=pgvector_present,
            pg_major=pg_major,
        )

    need_server = not server_present
    need_pgvector = not pgvector_present
    deferred = (
        host.manager == "apt"
        and need_server
        and need_pgvector
        and pg_major is None
        and pgvector_package("apt", pg_major) is None
    )
    reason = "Installing and starting native PostgreSQL."
    if not need_server and not need_pgvector:
        reason = "Starting the existing native PostgreSQL installation."
    return ProvisionPlan(
        host=host,
        target=target,
        supported=True,
        reason=reason,
        install=install_steps(
            host,
            need_server=need_server,
            need_pgvector=need_pgvector,
            pg_major=pg_major,
        ),
        init=cluster_init_steps(host, initialized=cluster_initialized),
        start=service_start_steps(host),
        admin=admin_mode(host),
        deferred_pgvector_major=deferred,
        server_present=server_present,
        pgvector_present=pgvector_present,
        pg_major=pg_major,
    )


def step_as_dict(step: Step) -> dict[str, object]:
    return {
        "argv": list(step.argv),
        "sudo": step.sudo,
        "as_postgres": step.as_postgres,
        "label": step.label,
    }


def plan_as_dict(plan: ProvisionPlan) -> dict[str, object]:
    """JSON-serializable plan used by ``python -m ... plan --json``."""
    return {
        "supported": plan.supported,
        "target": plan.target,
        "system": plan.host.system,
        "distro": plan.host.distro,
        "package_manager": plan.host.manager,
        "wsl": plan.host.wsl,
        "server_present": plan.server_present,
        "pgvector_present": plan.pgvector_present,
        "pg_major": plan.pg_major,
        "deferred_pgvector_major": plan.deferred_pgvector_major,
        "admin": plan.admin,
        "reason": plan.reason,
        "steps": {
            "install": [step_as_dict(step) for step in plan.install],
            "init": [step_as_dict(step) for step in plan.init],
            "start": [step_as_dict(step) for step in plan.start],
        },
    }


# --------------------------------------------------------------------------- #
# Runtime detection (read-only)
# --------------------------------------------------------------------------- #


def _log(message: str) -> None:
    print(f"[native-db] {message}", file=sys.stderr, flush=True)


def _read_text(path: str | os.PathLike[str]) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def host_now() -> Host:
    """Detect the real host without executing a package manager."""
    import platform

    system = platform.system()
    if system == "Linux":
        os_release = _read_text("/etc/os-release") or _read_text("/usr/lib/os-release")
    else:
        os_release = ""
    wsl = system == "Linux" and bool(
        os.environ.get("WSL_DISTRO_NAME")
        or re.search(r"microsoft|wsl", _read_text("/proc/version"), re.IGNORECASE)
    )
    return detect_host(
        system=system,
        os_release=os_release,
        is_root=hasattr(os, "geteuid") and os.geteuid() == 0,
        has_systemd=Path("/run/systemd/system").is_dir() and bool(shutil.which("systemctl")),
        wsl=wsl,
    )


def _run_capture(argv: Sequence[str], *, timeout: float = 30.0) -> str:
    try:
        result = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _brew_prefix() -> str | None:
    if not shutil.which("brew"):
        return None
    output = _run_capture(("brew", "--prefix", BREW_FORMULA), timeout=30)
    if output and Path(output).is_dir():
        return output
    base = _run_capture(("brew", "--prefix"), timeout=30)
    if base:
        for candidate in (
            Path(base) / "opt" / BREW_FORMULA,
            Path("/opt/homebrew/opt") / BREW_FORMULA,
            Path("/usr/local/opt") / BREW_FORMULA,
        ):
            if candidate.is_dir():
                return str(candidate)
    return None


def _natural_key(path: Path) -> tuple[object, ...]:
    return tuple(
        int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", str(path))
    )


def _glob_first(patterns: Iterable[str]) -> str | None:
    for pattern in patterns:
        matches = sorted(Path("/").glob(pattern.lstrip("/")), key=_natural_key)
        for match in reversed(matches):
            if match.is_file():
                return str(match)
    return None


def _glob_last_dir(patterns: Iterable[str]) -> Path | None:
    for pattern in patterns:
        matches = sorted(Path("/").glob(pattern.lstrip("/")), key=_natural_key)
        for match in reversed(matches):
            if match.is_dir():
                return match
    return None


def _find_postgres(host: Host) -> str | None:
    candidates: list[str] = []
    if host.system == "macos":
        prefix = _brew_prefix()
        if prefix:
            candidates.append(str(Path(prefix) / "bin" / "postgres"))
    else:
        found = shutil.which("postgres")
        if found:
            return found
        found = _glob_first(
            (
                "usr/lib/postgresql/*/bin/postgres",
                "usr/pgsql-*/bin/postgres",
                "usr/local/pgsql/bin/postgres",
            )
        )
        if found:
            return found
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def _find_psql(host: Host, postgres: str | None = None) -> str | None:
    if host.system == "macos":
        prefix = _brew_prefix()
        if prefix and (Path(prefix) / "bin" / "psql").is_file():
            return str(Path(prefix) / "bin" / "psql")
    if postgres:
        sibling = Path(postgres).parent / "psql"
        if sibling.is_file():
            return str(sibling)
    found = shutil.which("psql")
    if found:
        return found
    return _glob_first(
        (
            "usr/lib/postgresql/*/bin/psql",
            "usr/pgsql-*/bin/psql",
            "usr/local/pgsql/bin/psql",
        )
    )


def _find_pg_isready(host: Host, postgres: str | None = None) -> str | None:
    if host.system == "macos":
        prefix = _brew_prefix()
        if prefix and (Path(prefix) / "bin" / "pg_isready").is_file():
            return str(Path(prefix) / "bin" / "pg_isready")
    if postgres:
        sibling = Path(postgres).parent / "pg_isready"
        if sibling.is_file():
            return str(sibling)
    return shutil.which("pg_isready")


def _find_pg_config(host: Host, postgres: str | None = None) -> str | None:
    if postgres:
        sibling = Path(postgres).parent / "pg_config"
        if sibling.is_file():
            return str(sibling)
    if host.system == "macos":
        prefix = _brew_prefix()
        if prefix and (Path(prefix) / "bin" / "pg_config").is_file():
            return str(Path(prefix) / "bin" / "pg_config")
    found = shutil.which("pg_config")
    if found:
        return found
    return _glob_first(
        (
            "usr/lib/postgresql/*/bin/pg_config",
            "usr/pgsql-*/bin/pg_config",
            "usr/local/pgsql/bin/pg_config",
        )
    )


def _server_major(host: Host, postgres: str | None = None) -> int | None:
    binary = postgres or _find_postgres(host)
    if not binary:
        return None
    return server_major(_run_capture((binary, "--version")))


def _sharedir(host: Host, postgres: str | None = None) -> str | None:
    config = _find_pg_config(host, postgres)
    if config:
        value = _run_capture((config, "--sharedir"))
        if value and Path(value).is_dir():
            return value
    if host.system == "macos":
        prefix = _brew_prefix()
        if prefix:
            for candidate in (
                Path(prefix) / "share" / BREW_FORMULA,
                Path(prefix) / "share" / "postgresql",
            ):
                if (candidate / "extension").is_dir():
                    return str(candidate)
    for pattern in (
        "usr/share/postgresql/*",
        "usr/pgsql-*/share",
        "usr/share/pgsql",
        "usr/local/pgsql/share",
    ):
        match = _glob_last_dir((pattern,))
        if match is not None and (match / "extension").is_dir():
            return str(match)
    return None


def _pgvector_present(host: Host, postgres: str | None = None) -> bool:
    sharedir = _sharedir(host, postgres)
    if sharedir and pgvector_available(sharedir):
        return True
    # Last-resort scan for package layouts where pg_config is unavailable.
    for pattern in (
        "usr/share/postgresql/*/extension/vector.control",
        "usr/pgsql-*/share/extension/vector.control",
        "usr/share/pgsql/extension/vector.control",
    ):
        if _glob_first((pattern,)):
            return True
    return False


def _cluster_initialized(host: Host) -> bool:
    if host.manager == "dnf":
        return Path("/var/lib/pgsql/data/PG_VERSION").is_file()
    if host.manager == "pacman":
        return Path("/var/lib/postgres/data/PG_VERSION").is_file()
    if host.manager == "brew":
        prefix = _brew_prefix()
        if not prefix:
            return False
        base = Path(prefix).parent.parent  # <brew>/opt/postgresql@16 -> <brew>
        return (base / "var" / BREW_FORMULA / "PG_VERSION").is_file()
    if host.manager == "apt":
        # The Debian/Ubuntu metapackage creates its main cluster in postinst;
        # a missing cluster is reported by the service start, not re-created
        # here (pg_createcluster is out of scope for the conservative path).
        clusters = list(Path("/etc/postgresql").glob("*/main/PG_VERSION"))
        return bool(clusters) if Path("/etc/postgresql").is_dir() else True
    return True


def detect_plan(dsn: str | None = None) -> ProvisionPlan:
    """Read-only detection that produces the same plan ``ensure`` executes."""
    host = host_now()
    configured = (dsn or os.environ.get("DATABASE_URL", "") or "").strip()
    target = classify_target(configured)
    if target == "custom":
        return build_plan(
            host,
            target=target,
            server_present=False,
            pgvector_present=False,
            pg_major=None,
            cluster_initialized=True,
        )
    postgres = _find_postgres(host)
    major = _server_major(host, postgres)
    return build_plan(
        host,
        target=target,
        server_present=postgres is not None,
        pgvector_present=_pgvector_present(host, postgres),
        pg_major=major,
        cluster_initialized=_cluster_initialized(host),
    )


# --------------------------------------------------------------------------- #
# Execution (only reached from ``ensure``)
# --------------------------------------------------------------------------- #


def _redact(text: str, secrets: Iterable[str]) -> str:
    output = text
    for secret in secrets:
        if secret:
            output = output.replace(secret, "***")
    return output


def _step_argv(step: Step, *, is_root: bool) -> list[str]:
    argv = list(step.argv)
    if step.as_postgres:
        if is_root:
            if not shutil.which("runuser"):
                raise NativeProvisionError(NO_SUDO_ACTION)
            return ["runuser", "-u", "postgres", "--", *argv]
        if not shutil.which("sudo"):
            raise NativeProvisionError(NO_SUDO_ACTION)
        return ["sudo", "-u", "postgres", "--", *argv]
    if step.sudo and not is_root:
        if not shutil.which("sudo"):
            raise NativeProvisionError(NO_SUDO_ACTION)
        return ["sudo", *argv]
    return argv


def _run(
    argv: Sequence[str],
    *,
    label: str,
    input_text: str | None = None,
    timeout: float = 1800.0,
    env_extra: dict[str, str] | None = None,
    secrets: Iterable[str] = (),
) -> subprocess.CompletedProcess[str]:
    environment = dict(os.environ)
    environment.setdefault("DEBIAN_FRONTEND", "noninteractive")
    environment.setdefault("NEEDRESTART_MODE", "a")
    if env_extra:
        environment.update(env_extra)
    _log(label)
    try:
        result = subprocess.run(
            list(argv),
            input=input_text,
            stdin=subprocess.DEVNULL if input_text is None else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=environment,
            check=False,
        )
    except OSError as error:
        raise NativeProvisionError(
            f"{label}: required command {argv[0]!r} could not run ({error}). {DOCKER_ACTION}"
        ) from error
    except subprocess.TimeoutExpired as error:
        raise NativeProvisionError(f"{label}: timed out. {DOCKER_ACTION}") from error
    if result.returncode != 0:
        detail = _redact((result.stderr or result.stdout or "").strip(), secrets)
        tail = "\n".join(detail.splitlines()[-5:])
        raise NativeProvisionError(
            f"{label} failed (exit {result.returncode})."
            + (f"\n{tail}" if tail else "")
            + f"\n{DOCKER_ACTION}"
        )
    return result


def _run_step(step: Step, *, is_root: bool) -> None:
    _run(_step_argv(step, is_root=is_root), label=step.label or " ".join(step.argv))


def _admin_url(dsn: str) -> str:
    parts = urlsplit(dsn)
    return urlunsplit(parts._replace(path="/postgres"))


async def _probe(dsn: str, *, timeout: float = 3.0) -> bool:
    try:
        import asyncpg
    except ImportError:
        return False
    try:
        connection = await asyncpg.connect(_admin_url(dsn), timeout=timeout)
    except Exception:
        return False
    try:
        await connection.fetchval("SELECT 1")
    except Exception:
        return False
    finally:
        with suppress(Exception):
            await connection.close()
    return True


def _reachable(dsn: str, *, timeout: float = 3.0) -> bool:
    return asyncio.run(_probe(dsn, timeout=timeout))


def _port_open(port: int, *, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    """Whether something already accepts TCP connections on the port."""
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


async def _prepare(dsn: str) -> None:
    """Ensure the DB/extensions exist, then verify both required extensions."""
    import asyncpg

    from machina.db.provision import ensure_database

    password = urlsplit(dsn).password or ""
    try:
        admin = await asyncpg.connect(_admin_url(dsn), timeout=10)
        try:
            available = await admin.fetchval(
                "SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"
            )
        finally:
            await admin.close()
        if not available:
            raise _PgvectorUnavailable
        target_url = await ensure_database(dsn)
        connection = await asyncpg.connect(target_url, timeout=10)
        try:
            rows = await connection.fetch(
                "SELECT extname FROM pg_extension WHERE extname = ANY($1::text[])",
                ["vector", "pg_trgm"],
            )
            present = {str(row["extname"]) for row in rows}
        finally:
            await connection.close()
        missing = {"vector", "pg_trgm"} - present
        if missing:
            raise NativeProvisionError(
                "PostgreSQL is reachable but the required extension(s) "
                + ", ".join(sorted(missing))
                + f" are missing. {PGVECTOR_ACTION}"
            )
    except (_PgvectorUnavailable, NativeProvisionError):
        raise
    except Exception as error:
        detail = _redact(str(error), (password,))
        raise NativeProvisionError(
            "PostgreSQL is reachable but Setup could not prepare the machina "
            f"database/extensions: {detail}. {SCHEMA_ACTION}"
        ) from error


def _server_version_num(dsn: str) -> int | None:
    async def _query() -> int | None:
        import asyncpg

        connection = await asyncpg.connect(_admin_url(dsn), timeout=10)
        try:
            raw = await connection.fetchval("SHOW server_version_num")
        finally:
            await connection.close()
        try:
            return int(raw) // 10000
        except (TypeError, ValueError):
            return None

    try:
        return asyncio.run(_query())
    except Exception:
        return None


def _ensure_brew_pgvector(prefix: str) -> None:
    pg_config = Path(prefix) / "bin" / "pg_config"
    sharedir = _run_capture((str(pg_config), "--sharedir"))
    if sharedir and pgvector_available(sharedir):
        return
    _run(("brew", "install", "pgvector"), label="Installing pgvector (Homebrew)")
    sharedir = _run_capture((str(pg_config), "--sharedir"))
    if sharedir and pgvector_available(sharedir):
        return
    if not shutil.which("git") or not shutil.which("make"):
        raise NativeProvisionError(
            "Homebrew's pgvector does not match this PostgreSQL build, and git/make "
            f"are unavailable for a source build. {DOCKER_ACTION}"
        )
    _log("Building pgvector from source against Homebrew PostgreSQL")
    with tempfile.TemporaryDirectory(prefix="machina-pgvector-") as build_dir:
        clone = Path(build_dir) / "pgvector"
        _run(
            (
                "git",
                "clone",
                "--branch",
                PGVECTOR_TAG,
                "--depth",
                "1",
                "https://github.com/pgvector/pgvector.git",
                str(clone),
            ),
            label="Downloading pinned pgvector",
            timeout=300,
        )
        head = _run_capture(("git", "-C", str(clone), "rev-parse", "HEAD"))
        if head != PGVECTOR_SHA:
            raise NativeProvisionError(
                "The downloaded pgvector revision did not match the pinned commit; "
                f"stopping. {DOCKER_ACTION}"
            )
        _run(
            ("make", f"PG_CONFIG={pg_config}"),
            label="Compiling pgvector",
            timeout=900,
        )
        _run(
            ("make", f"PG_CONFIG={pg_config}", "install"),
            label="Installing pgvector",
            timeout=300,
        )
    sharedir = _run_capture((str(pg_config), "--sharedir"))
    if not sharedir or not pgvector_available(sharedir):
        raise NativeProvisionError(
            f"pgvector still is not available to this PostgreSQL server. {DOCKER_ACTION}"
        )


def _install_pgvector(host: Host, dsn: str, *, is_root: bool) -> None:
    major = _server_version_num(dsn) or _server_major(host)
    if host.manager == "brew":
        prefix = _brew_prefix()
        if not prefix:
            raise NativeProvisionError(f"Homebrew PostgreSQL was not found. {DOCKER_ACTION}")
        _ensure_brew_pgvector(prefix)
        return
    package = pgvector_package(host.manager or "", major)
    if not package:
        raise NativeProvisionError(PGVECTOR_ACTION)
    if host.manager == "apt":
        step = Step(
            ("apt-get", "install", "-y", package), sudo=True, label="Installing pgvector (apt)"
        )
    elif host.manager == "dnf":
        step = Step(("dnf", "install", "-y", package), sudo=True, label="Installing pgvector (dnf)")
    else:
        step = Step(
            ("pacman", "-S", "--needed", "--noconfirm", package),
            sudo=True,
            label="Installing pgvector (pacman)",
        )
    _run_step(step, is_root=is_root)


def _finalize_reachable(
    host: Host,
    dsn: str,
    *,
    target: str,
    env_file: Path | None,
    is_root: bool,
) -> str:
    try:
        asyncio.run(_prepare(dsn))
    except _PgvectorUnavailable:
        if target != "default" or host.manager is None:
            raise NativeProvisionError(PGVECTOR_ACTION) from None
        _install_pgvector(host, dsn, is_root=is_root)
        asyncio.run(_prepare(dsn))
    if target == "default":
        # This helper only runs on the native fallback path. Record the opt-out
        # so a later Docker daemon start cannot claim the same port/database.
        write_database_url(env_file, dsn, native_managed=True)
        os.environ["MACHINA_DB_MANAGE"] = "0"
    _log(f"PostgreSQL ready at {_display_dsn(dsn)}")
    return dsn


def _display_dsn(dsn: str) -> str:
    parts = urlsplit(dsn)
    host = parts.hostname or "localhost"
    port = parts.port or DEFAULT_PORT
    database = database_name(dsn)
    return f"{host}:{port}/{database}"


def _wait_ready(host: Host, port: int) -> None:
    import time

    isready = _find_pg_isready(host, _find_postgres(host)) or shutil.which("pg_isready")
    if not isready:
        raise NativeProvisionError(
            f"PostgreSQL was installed but pg_isready is unavailable. {DOCKER_ACTION}"
        )
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if _pg_ready(isready, port):
            return
        time.sleep(1)
    raise NativeProvisionError(
        f"PostgreSQL did not accept connections on 127.0.0.1:{port}. {DOCKER_ACTION}"
    )


def _pg_ready(isready: str, port: int) -> bool:
    try:
        result = subprocess.run(
            (isready, "-h", "127.0.0.1", "-p", str(port)),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _admin_user() -> str:
    """The OS user whose peer/trust identity owns the Homebrew cluster."""
    for name in ("SUDO_USER", "USER", "LOGNAME"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return "postgres"


def _admin_query(
    host: Host,
    *,
    psql: str,
    port: int,
    command: str,
    timeout: float = 30.0,
) -> str:
    argv = admin_psql_argv(
        host,
        psql=psql,
        user=_admin_user(),
        port=port,
        is_root=host.is_root,
        has_runuser=bool(shutil.which("runuser")),
        has_sudo=bool(shutil.which("sudo")),
        command=command,
    )
    if argv is None:
        raise NativeProvisionError(NO_SUDO_ACTION)
    result = _run(argv, label="Connecting to PostgreSQL as the admin user", timeout=timeout)
    return result.stdout.strip()


def _admin_execute(host: Host, *, psql: str, port: int, sql: str, secrets: Iterable[str]) -> None:
    argv = admin_psql_argv(
        host,
        psql=psql,
        user=_admin_user(),
        port=port,
        is_root=host.is_root,
        has_runuser=bool(shutil.which("runuser")),
        has_sudo=bool(shutil.which("sudo")),
    )
    if argv is None:
        raise NativeProvisionError(NO_SUDO_ACTION)
    _run(
        argv,
        label="Creating the Machina database role",
        input_text=sql,
        timeout=60,
        secrets=secrets,
    )


def _bootstrap_local_database(host: Host, *, port: int) -> tuple[str, str]:
    postgres = _find_postgres(host)
    psql = _find_psql(host, postgres)
    if not psql:
        raise NativeProvisionError(
            f"PostgreSQL was installed but psql is unavailable. {DOCKER_ACTION}"
        )
    _log("Creating a dedicated PostgreSQL role and database")
    _admin_query(host, psql=psql, port=port, command="SELECT current_user;")
    roles_raw = _admin_query(
        host,
        psql=psql,
        port=port,
        command=(
            "SELECT rolname FROM pg_roles "
            "WHERE rolname = 'machina' OR rolname ~ '^machina_[0-9a-f]{8,}$';"
        ),
    )
    existing = {line.strip() for line in roles_raw.splitlines() if line.strip()}
    role = choose_role(existing, token=secrets.token_hex(4))
    password = secrets.token_hex(16)
    database_exists = _admin_query(
        host,
        psql=psql,
        port=port,
        command="SELECT 1 FROM pg_database WHERE datname = 'machina';",
    )
    if role != "machina":
        _log(
            "Existing role 'machina' was left untouched (its password is unknown); "
            f"using role '{role}' instead"
        )
    _admin_execute(
        host,
        psql=psql,
        port=port,
        sql=bootstrap_sql(role, password, create_database=not database_exists),
        secrets=(password,),
    )
    return role, password


def _build_dsn(role: str, password: str, port: int = DEFAULT_PORT) -> str:
    return f"postgresql://{quote(role, safe='')}:{password}@127.0.0.1:{port}/{DEFAULT_DATABASE}"


def _read_env_url(env_file: Path | None) -> str:
    if env_file is None or not Path(env_file).is_file():
        return ""
    try:
        from dotenv import dotenv_values

        values = dotenv_values(env_file)
    except Exception:
        return ""
    return str(values.get("DATABASE_URL") or "").strip()


def write_database_url(env_file: Path | None, dsn: str, *, native_managed: bool = False) -> Path:
    """Persist ``DATABASE_URL`` atomically at mode 0600.

    Uses the same env writer as ``machina setup`` so comments and unrelated
    entries survive. Explicit paths are honoured; a missing path is created.
    ``native_managed`` also records ``MACHINA_DB_MANAGE=0`` so later launches
    do not let the Docker lifecycle try to take over the native server.
    """
    from machina.security.env_file import set_env_values

    updates = {"DATABASE_URL": dsn}
    if native_managed:
        updates["MACHINA_DB_MANAGE"] = "0"
    target = Path(env_file) if env_file is not None else None
    return set_env_values(updates, path=target)


def ensure(
    *,
    env_file: str | os.PathLike[str] | None = None,
    dsn: str | None = None,
    allow_install: bool = True,
) -> str:
    """Provision/reuse native PostgreSQL and return the effective DSN.

    Raises ``NativeProvisionError`` with one actionable step on failure.
    """
    host = host_now()
    env_path = Path(env_file) if env_file else None
    configured = (
        (dsn or "").strip() or os.environ.get("DATABASE_URL", "").strip() or _read_env_url(env_path)
    )
    target = classify_target(configured)
    port = dsn_port(configured) if configured else DEFAULT_PORT

    if target == "custom":
        # A reachable custom server is still preferred: ensure only the
        # machina database/extensions, never packages, services, or the URL.
        if configured and _reachable(configured, timeout=5):
            _log(f"Reusing reachable PostgreSQL at {_display_dsn(configured)}")
            return _finalize_reachable(
                host,
                configured,
                target=target,
                env_file=env_path,
                is_root=host.is_root,
            )
        raise NativeProvisionError(CUSTOM_URL_ACTION)

    if configured and _reachable(configured, timeout=5):
        _log(f"Reusing reachable PostgreSQL at {_display_dsn(configured)}")
        return _finalize_reachable(
            host,
            configured,
            target=target,
            env_file=env_path,
            is_root=host.is_root,
        )

    postgres = _find_postgres(host)
    major = _server_major(host, postgres)
    plan = build_plan(
        host,
        target=target,
        server_present=postgres is not None,
        pgvector_present=_pgvector_present(host, postgres),
        pg_major=major,
        cluster_initialized=_cluster_initialized(host),
    )
    if not plan.supported:
        raise NativeProvisionError(plan.reason)
    _log(plan.reason)
    if target == "default" and not plan.server_present and plan.install and _port_open(port):
        # Something already serves the port but DATABASE_URL did not connect.
        # Installing a second cluster would fight it and could hide an
        # operator-owned server; stop and ask for its credentials instead.
        raise NativeProvisionError(PORT_CONFLICT_ACTION.format(port=port))
    if target == "loopback-machina":
        if plan.install or plan.init:
            # The planner never produces these for a custom-credential target;
            # keep the invariant explicit for future edits.
            raise NativeProvisionError(CUSTOM_URL_ACTION)
    else:
        if plan.install and not allow_install:
            raise NativeProvisionError(
                "Native PostgreSQL is not installed and automatic installation was "
                f"disabled. {DOCKER_ACTION}"
            )
        for step in plan.install:
            _run_step(step, is_root=host.is_root)
        if plan.deferred_pgvector_major:
            major = _server_major(host, _find_postgres(host))
            if major is None:
                raise NativeProvisionError(
                    f"Could not determine the installed PostgreSQL version. {DOCKER_ACTION}"
                )
            for step in install_steps(host, need_server=False, need_pgvector=True, pg_major=major):
                _run_step(step, is_root=host.is_root)
        for step in plan.init:
            _run_step(step, is_root=host.is_root)

    isready = _find_pg_isready(host, _find_postgres(host)) or shutil.which("pg_isready")
    already_ready = bool(isready) and _pg_ready(isready, port)
    if not already_ready:
        for step in plan.start:
            _run_step(step, is_root=host.is_root)
    else:
        _log(f"PostgreSQL already accepts connections on 127.0.0.1:{port}")
    _wait_ready(host, port)

    if configured and _reachable(configured, timeout=5):
        return _finalize_reachable(
            host,
            configured,
            target=target,
            env_file=env_path,
            is_root=host.is_root,
        )
    if target != "default":
        raise NativeProvisionError(MISSING_LOCAL_ACTION)

    role, password = _bootstrap_local_database(host, port=port)
    new_dsn = _build_dsn(role, password, port)
    try:
        asyncio.run(_prepare(new_dsn))
    except _PgvectorUnavailable:
        _install_pgvector(host, new_dsn, is_root=host.is_root)
        asyncio.run(_prepare(new_dsn))
    write_database_url(env_path, new_dsn, native_managed=True)
    os.environ["DATABASE_URL"] = new_dsn
    os.environ["MACHINA_DB_MANAGE"] = "0"
    _log(f"Native PostgreSQL ready at {_display_dsn(new_dsn)}")
    return new_dsn


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _print_plan(plan: ProvisionPlan, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(plan_as_dict(plan), indent=2, sort_keys=True))
        return
    print(f"supported: {str(plan.supported).lower()}")
    print(f"target: {plan.target}")
    print(f"host: {plan.host.system} ({plan.host.distro or 'unknown'})")
    print(f"package_manager: {plan.host.manager or 'none'}")
    print(f"postgresql_present: {str(plan.server_present).lower()}")
    print(f"pgvector_present: {str(plan.pgvector_present).lower()}")
    print(f"reason: {plan.reason}")
    for section in ("install", "init", "start"):
        steps = getattr(plan, section)
        if not steps:
            continue
        print(f"{section}:")
        for step in steps:
            prefix = "sudo " if step.sudo else ""
            if step.as_postgres:
                prefix = "as postgres: "
            print(f"  {prefix}{' '.join(step.argv)}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m machina.db.native_provision",
        description="Detect, plan, and provision native PostgreSQL for Machina.",
    )
    subparsers = parser.add_subparsers(dest="command")
    plan_parser = subparsers.add_parser(
        "plan", help="Print the provisioning plan without changing anything"
    )
    plan_parser.add_argument("--dsn", default=None, help="DATABASE_URL to classify")
    plan_parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    ensure_parser = subparsers.add_parser("ensure", help="Provision/reuse native PostgreSQL")
    ensure_parser.add_argument("--env-file", default=None, help="Path to the .env to update")
    ensure_parser.add_argument("--dsn", default=None, help="Explicit DATABASE_URL")
    ensure_parser.add_argument(
        "--no-install",
        action="store_true",
        help="Only reuse/start an existing installation; never install packages",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command in {None, "plan"}:
        try:
            plan = detect_plan(getattr(args, "dsn", None))
        except Exception as error:  # detection must never traceback for operators
            _log(f"detection failed: {type(error).__name__}: {error}")
            return 1
        _print_plan(plan, as_json=bool(getattr(args, "json", False)))
        return 0

    try:
        ensure(env_file=args.env_file, dsn=args.dsn, allow_install=not args.no_install)
    except NativeProvisionError as error:
        _log(f"error: {error}")
        return 1
    except Exception as error:
        if os.environ.get("MACHINA_NATIVE_DB_DEBUG") == "1":
            raise
        _log(f"unexpected error: {type(error).__name__}: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
