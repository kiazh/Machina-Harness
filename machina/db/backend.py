"""Durable, non-secret database-backend preference.

``MACHINA_DB_BACKEND`` records the human's setup choice so the installer and
the runtime lifecycle agree about who owns PostgreSQL:

* ``auto`` — prefer the managed Docker container, otherwise use the configured
  ``DATABASE_URL`` (native/external PostgreSQL) untouched.
* ``docker`` — the managed ``machina-db`` container owns the database.
* ``native`` — a local PostgreSQL server owns the database; never manage
  Docker for it.
* ``existing`` — use the operator-supplied ``DATABASE_URL`` as-is; never
  provision, stop, or replace it.

This module is intentionally dependency-free: setup, the installer, and
``machina.db.lifecycle`` all read the same constant and normalization rule.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from urllib.parse import urlparse

#: Canonical preference name persisted in ``.env`` and exported by installers.
DB_BACKEND_ENV = "MACHINA_DB_BACKEND"

#: Accepted values, in CLI help/menu order.
DB_BACKENDS: tuple[str, ...] = ("auto", "docker", "native", "existing")

#: The loopback database a managed container is allowed to own.
MANAGED_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/machina"


def normalize_db_backend(value: str | None, *, default: str = "auto") -> str:
    """Normalize a backend choice; blank means *default*.

    Raises ``ValueError`` with the accepted vocabulary for anything else, so
    setup can print one actionable message instead of silently guessing.
    """
    normalized = str(value or "").strip().lower()
    if not normalized:
        return default
    if normalized not in DB_BACKENDS:
        raise ValueError(
            f"invalid database backend {value!r}; use {'|'.join(DB_BACKENDS)}"
        )
    return normalized


def configured_db_backend(environ: Mapping[str, str] | None = None) -> str:
    """Read ``MACHINA_DB_BACKEND``; malformed/absent values mean ``auto``.

    A malformed preference must never make startup fail: lifecycle management
    stays on the safe default and the setup/doctor surfaces explain the choice.
    """
    source = os.environ if environ is None else environ
    try:
        return normalize_db_backend(source.get(DB_BACKEND_ENV))
    except ValueError:
        return "auto"


def is_managed_database_url(value: str) -> bool:
    """True for the loopback ``machina`` database a container may own.

    Only a literal loopback host and the ``machina`` (or empty) database name
    qualify, mirroring ``lifecycle._managed_container``'s safety rule. Credential
    and port checks stay in the lifecycle because they are not sandbox rules.
    """
    try:
        parsed = urlparse(str(value or "").strip())
    except ValueError:
        return False
    if parsed.scheme not in ("postgres", "postgresql"):
        return False
    if (parsed.hostname or "").lower() not in {"127.0.0.1", "localhost", "::1"}:
        return False
    return (parsed.path or "").lstrip("/") in {"machina", ""}
