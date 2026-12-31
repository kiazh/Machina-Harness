"""Local configuration/path resolution for Context OS (secret-free).

Non-secret settings live in ``$MACHINA_HOME/context-os/config.json`` (mode
0600). Bearer tokens are never stored there: only 0600 token files contain the
plaintext token, and the store keeps only its SHA-256 hash.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

from machina.context_os.constants import (
    DEFAULT_HTTP_HOST,
    DEFAULT_HTTP_PORT,
    DEFAULT_PROJECT,
    DEFAULT_SESSION,
    STORE_FILENAME,
)

__all__ = [
    "CONFIG_FILENAME",
    "config_dir",
    "config_path",
    "default_store_path",
    "load_config",
    "resolve_config",
    "save_config",
    "write_private_file",
]


CONFIG_FILENAME = "config.json"
DEFAULT_CONFIG_KEYS = {
    "store": "",
    "project": DEFAULT_PROJECT,
    "session": DEFAULT_SESSION,
    "transport": "stdio",
    "host": DEFAULT_HTTP_HOST,
    "port": DEFAULT_HTTP_PORT,
}


def machina_home() -> Path:
    explicit = os.environ.get("MACHINA_HOME")
    if explicit:
        return Path(explicit).expanduser()
    return Path.home() / ".machina"


def config_dir() -> Path:
    return machina_home() / "context-os"


def config_path() -> Path:
    override = os.environ.get("MACHINA_CONTEXT_OS_CONFIG")
    if override:
        return Path(override).expanduser()
    return config_dir() / CONFIG_FILENAME


def default_store_path() -> Path:
    override = os.environ.get("MACHINA_CONTEXT_OS_STORE")
    if override:
        return Path(override).expanduser()
    return config_dir() / "store" / STORE_FILENAME


def normalize_store_path(value: str | Path | None) -> Path:
    """Resolve a store file path; a directory (or trailing slash) contains the DB."""
    if value is None or str(value).strip() == "":
        return default_store_path()
    raw = Path(str(value)).expanduser()
    if str(value).endswith(("/", os.sep)) or raw.is_dir():
        return raw / STORE_FILENAME
    if raw.suffix == "" and not raw.exists() and raw.name not in ("context_os.sqlite3",):
        # Treat a bare name without a sqlite suffix as a data directory.
        if not raw.parent.exists() or raw.parent.is_dir():
            return raw / STORE_FILENAME
    return raw


def load_config() -> dict[str, Any]:
    path = config_path()
    data: dict[str, Any] = {}
    try:
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = {key: loaded[key] for key in DEFAULT_CONFIG_KEYS if key in loaded}
    except (OSError, ValueError):
        data = {}
    merged = dict(DEFAULT_CONFIG_KEYS)
    merged.update(data)
    return merged


def resolve_config(
    *,
    store: str | None = None,
    project: str | None = None,
    session: str | None = None,
    transport: str | None = None,
    host: str | None = None,
    port: int | None = None,
) -> dict[str, Any]:
    """Merge flags > environment > config.json > defaults (no secret values)."""
    cfg = load_config()
    env_store = os.environ.get("MACHINA_CONTEXT_OS_STORE")
    env_project = os.environ.get("MACHINA_CONTEXT_OS_PROJECT")
    env_session = os.environ.get("MACHINA_CONTEXT_OS_SESSION")
    env_transport = os.environ.get("MACHINA_CONTEXT_OS_TRANSPORT")
    env_host = os.environ.get("MACHINA_CONTEXT_OS_HOST")
    env_port = os.environ.get("MACHINA_CONTEXT_OS_PORT")
    if env_store:
        cfg["store"] = env_store
    if env_project:
        cfg["project"] = env_project
    if env_session:
        cfg["session"] = env_session
    if env_transport:
        cfg["transport"] = env_transport
    if env_host:
        cfg["host"] = env_host
    if env_port:
        try:
            cfg["port"] = int(env_port)
        except ValueError:
            pass
    if store is not None:
        cfg["store"] = store
    if project is not None:
        cfg["project"] = project
    if session is not None:
        cfg["session"] = session
    if transport is not None:
        cfg["transport"] = transport
    if host is not None:
        cfg["host"] = host
    if port is not None:
        cfg["port"] = port
    cfg["store_path"] = str(normalize_store_path(cfg.get("store") or None))
    cfg["config_path"] = str(config_path())
    return cfg


def write_private_file(path: str | Path, content: str, *, mode: int = 0o600) -> Path:
    """Atomically write a file with restrictive permissions."""
    target = Path(path).expanduser()
    parent = target.parent
    created_parent = not parent.exists()
    parent.mkdir(parents=True, exist_ok=True)
    if created_parent:
        # Only restrict a directory this call created: never chmod an existing
        # arbitrary parent (e.g. /tmp, home, or a system config directory).
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=str(parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, target)
        try:
            os.chmod(target, mode)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def save_config(values: dict[str, Any]) -> Path:
    existing = load_config()
    for key in DEFAULT_CONFIG_KEYS:
        if key in values and values[key] is not None:
            existing[key] = values[key]
    clean = {key: existing.get(key, DEFAULT_CONFIG_KEYS[key]) for key in DEFAULT_CONFIG_KEYS}
    payload = json.dumps(clean, indent=2, sort_keys=True) + "\n"
    return write_private_file(config_path(), payload, mode=0o600)


def file_mode_ok(path: str | Path, *, max_mode: int = 0o600) -> bool:
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return False
    return mode & ~max_mode == 0
