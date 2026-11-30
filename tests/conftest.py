"""Shared pytest configuration and disposable database fixture."""

from __future__ import annotations

import os
import re
import uuid
from urllib.parse import urlsplit

import pytest
import pytest_asyncio


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        default=False,
        help="Rewrite tests/golden/turns/*.json from the current turn loop.",
    )


def pytest_collection_modifyitems(items) -> None:
    for item in items:
        if "disposable_postgres" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.db)


@pytest_asyncio.fixture
async def disposable_postgres():
    """Only the acceptance harness's local disposable database may be written."""
    dsn = os.environ.get("MACHINA_TEST_DATABASE_URL", "")
    parts = urlsplit(dsn)
    if not dsn or os.environ.get("MACHINA_HISTORY_SQL_TEST") != "1":
        pytest.skip("requires the disposable local PostgreSQL acceptance harness")
    if parts.hostname not in {"localhost", "127.0.0.1", "::1"} or not re.fullmatch(
        r"/machina_desktop_test_[0-9a-f]{32}", parts.path
    ):
        pytest.fail("PostgreSQL test requires a disposable localhost UUID database")
    import asyncpg

    from machina.db.connection import Database

    schema = "machina_test_" + uuid.uuid4().hex
    admin = await asyncpg.connect(dsn)
    database = Database(dsn)
    try:
        await admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        await admin.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        database._pool = await asyncpg.create_pool(
            dsn, min_size=1, max_size=2, server_settings={"search_path": schema + ",public"}
        )
        await database.initialize_schema()
        yield database
    finally:
        await database.close()
        await admin.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await admin.close()
