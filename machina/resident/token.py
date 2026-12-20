"""Local notch token (POSIX 0600; Windows user-profile file) shared by the gateway and notch.

The native macOS notch is local, but it reaches the gateway over loopback HTTP.
This token is a local-only credential: the API accepts it only on ``/rpc`` and
only enables the ``resident.*`` surface while it matches. It is never accepted
for host credentials or external-harness execution. On Windows the token file
inherits the user-profile ACL; POSIX uid/mode checks are not applied there.
"""

from __future__ import annotations

import hmac
import os
import secrets
import stat
import tempfile
from contextlib import suppress
from pathlib import Path

from machina import fsops
from machina.core.config import config
from machina.resident import platform_support
from machina.security.store_fence import store_lock

TOKEN_ENV = "MACHINA_NOTCH_TOKEN"


def notch_token_path() -> Path:
    override = os.environ.get("MACHINA_NOTCH_TOKEN_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    home = ""
    try:
        home = str(config.get("machina_home") or "")
    except Exception:
        home = ""
    root = Path(home).expanduser() if home else Path.home() / ".machina"
    return root / "notch.token"


def read_notch_token() -> str | None:
    value = os.environ.get(TOKEN_ENV, "").strip()
    if value:
        return value
    return _read_token_file(notch_token_path())


def _read_token_file(path: Path, *, repair_permissions: bool = False) -> str | None:
    try:
        if platform_support.is_link_like(path):
            return None
        flags = os.O_RDONLY | fsops.nonblock() | platform_support.binary_flag()
        if not platform_support.is_windows():
            flags |= fsops.nofollow()
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as payload:
            info = os.fstat(payload.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            if not platform_support.is_windows():
                if info.st_uid != os.getuid() or info.st_nlink != 1:
                    return None
                if info.st_mode & 0o077:
                    if not repair_permissions:
                        return None
                    os.fchmod(payload.fileno(), 0o600)
            raw = payload.read(513)
            if len(raw) > 512:
                return None
            token = raw.decode("utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return token or None


def ensure_notch_token() -> str:
    override = os.environ.get(TOKEN_ENV, "").strip()
    if override:
        return override
    path = notch_token_path()
    # Keep the lock beside the intended token even if an old entry is a link.
    with store_lock(path.with_name(f".{path.name}.publication")):
        existing = _read_token_file(path, repair_permissions=True)
        if existing:
            return existing
        token = secrets.token_urlsafe(32)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as payload:
                temporary = Path(payload.name)
                payload.write(token + "\n")
                payload.flush()
                os.fsync(payload.fileno())
            platform_support.replace_with_retry(temporary, path)
            fsops.fsync_dir_best_effort(path.parent)
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
        return token


def is_notch_token(presented: str | None) -> bool:
    expected = read_notch_token()
    if not expected or not presented:
        return False
    try:
        return hmac.compare_digest(presented.strip().encode("utf-8"), expected.encode("utf-8"))
    except (TypeError, UnicodeError):
        return False
