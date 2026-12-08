"""Small, explicit database provisioning helpers.

The installers and ``machina init`` use this only when PostgreSQL is already
reachable but the target database (or pgvector) is missing. Container
creation remains in ``machina.db.lifecycle``.
"""

from __future__ import annotations

import getpass
import os
from urllib.parse import parse_qs, quote, unquote, urlsplit, urlunsplit


def database_name(dsn: str) -> str:
    """Return the database name the DSN selects.

    PostgreSQL resolves an omitted path to the ``database`` query parameter,
    ``PGDATABASE``, or the role name (``PGUSER``/the OS user), not to
    ``machina``. Returning the effective name keeps the database this helper
    creates and the database the driver later connects to identical.
    """
    parts = urlsplit(dsn)
    path = (parts.path or "").lstrip("/")
    if path:
        return unquote(path)
    query = parse_qs(parts.query)
    if query.get("database"):
        # parse_qs already URL-decodes query values.
        return query["database"][0]
    environment_database = os.environ.get("PGDATABASE", "").strip()
    if environment_database:
        return environment_database
    user = unquote(parts.username or "") or os.environ.get("PGUSER", "").strip()
    if user:
        return user
    try:
        return getpass.getuser()
    except Exception:
        return "machina"


def database_url(dsn: str, database: str | None = None) -> str:
    """Return the DSN with an explicit database path.

    The operator's DSN is not modified or persisted; this only makes the
    driver's effective database explicit for provisioning/verification.
    """
    parts = urlsplit(dsn)
    name = database_name(dsn) if database is None else database
    return urlunsplit(parts._replace(path="/" + quote(name, safe="")))


async def ensure_database(dsn: str, *, timeout: float = 15.0) -> str:
    """Create the target database and enable the required extensions.

    Returns the explicit target URL used for the database/extensions so
    callers verify exactly the database this helper prepared. Raises the
    original asyncpg error when the server is unreachable, the credentials
    cannot create a database, or pgvector is not installed.
    """
    import asyncpg

    parts = urlsplit(dsn)
    name = database_name(dsn)
    target_url = database_url(dsn, name)
    admin_url = urlunsplit(parts._replace(path="/postgres"))

    admin = await asyncpg.connect(admin_url, timeout=timeout)
    try:
        exists = await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
        if not exists:
            safe = name.replace('"', '""')
            await admin.execute(f'CREATE DATABASE "{safe}"')
    finally:
        await admin.close()

    conn = await asyncpg.connect(target_url, timeout=timeout)
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    finally:
        await conn.close()
    return target_url
