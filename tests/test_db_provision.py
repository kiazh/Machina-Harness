"""Focused checks for the shared database-provisioning helper.

The regression here is DSN database resolution: a DSN without a path selects
the role's database in PostgreSQL/asyncpg, while an encoded path must be
decoded. Provisioning must create, extend, and verify the same database the
driver later uses.
"""

from __future__ import annotations

import asyncio
from typing import Any

import asyncpg

from machina.db import native_provision as native
from machina.db import provision
from machina.db.native_provision import build_plan, classify_target
from machina.db.provision import database_name, database_url, ensure_database


class _FakeConnection:
    def __init__(self, url: str, events: list[tuple[str, str, str, tuple[Any, ...]]]) -> None:
        self.url = url
        self.events = events

    async def fetchval(self, query: str, *args: Any) -> None:
        self.events.append(("fetchval", self.url, query, args))
        return None

    async def execute(self, query: str) -> None:
        self.events.append(("execute", self.url, query, ()))

    async def close(self) -> None:
        self.events.append(("close", self.url, "", ()))


def test_database_name_matches_postgres_effective_database() -> None:
    assert database_name("postgresql://alice@db.example:5432") == "alice"
    assert database_name("postgresql://alice@db.example:5432/machina") == "machina"
    assert database_name("postgresql://alice@db.example:5432/machina%2Dtest") == "machina-test"
    assert database_name("postgresql://alice@db.example:5432/?database=from_query") == "from_query"


def test_database_name_falls_back_to_the_os_user(monkeypatch) -> None:
    monkeypatch.delenv("PGDATABASE", raising=False)
    monkeypatch.delenv("PGUSER", raising=False)
    monkeypatch.setattr(provision.getpass, "getuser", lambda: "operator")
    assert database_name("postgresql://db.example:5432") == "operator"


def test_database_name_honors_pg_environment_defaults(monkeypatch) -> None:
    monkeypatch.setenv("PGDATABASE", "envdb")
    assert database_name("postgresql://alice@db.example:5432") == "envdb"
    monkeypatch.delenv("PGDATABASE")
    monkeypatch.setenv("PGUSER", "envuser")
    assert database_name("postgresql://db.example:5432") == "envuser"


def test_database_url_makes_the_effective_database_explicit() -> None:
    assert (
        database_url("postgresql://alice@db.example:5432?sslmode=require")
        == "postgresql://alice@db.example:5432/alice?sslmode=require"
    )
    assert (
        database_url("postgresql://alice@db.example:5432/machina%2Dtest")
        == "postgresql://alice@db.example:5432/machina-test"
    )


def test_ensure_database_creates_and_extends_the_effective_database(monkeypatch) -> None:
    events: list[tuple[str, str, str, tuple[Any, ...]]] = []

    async def fake_connect(url: str, *, timeout: float = 15.0) -> _FakeConnection:
        events.append(("connect", url, "", (timeout,)))
        return _FakeConnection(url, events)

    monkeypatch.setattr(asyncpg, "connect", fake_connect)

    effective = asyncio.run(ensure_database("postgresql://alice:secret@db.example:5432"))

    assert effective == "postgresql://alice:secret@db.example:5432/alice"
    connects = [url for action, url, _, _ in events if action == "connect"]
    assert connects[0] == "postgresql://alice:secret@db.example:5432/postgres"
    assert connects[1] == effective
    creates = [query for action, _, query, _ in events if action == "execute"]
    assert 'CREATE DATABASE "alice"' in creates
    target_creates = [
        query for action, url, query, _ in events if action == "execute" and url == effective
    ]
    assert "CREATE EXTENSION IF NOT EXISTS vector" in target_creates
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in target_creates


def test_ensure_database_decodes_an_encoded_database_name(monkeypatch) -> None:
    events: list[tuple[str, str, str, tuple[Any, ...]]] = []

    async def fake_connect(url: str, *, timeout: float = 15.0) -> _FakeConnection:
        events.append(("connect", url, "", (timeout,)))
        return _FakeConnection(url, events)

    monkeypatch.setattr(asyncpg, "connect", fake_connect)

    dsn = "postgresql://alice@db.example:5432/machina%2Dtest"
    effective = asyncio.run(ensure_database(dsn))
    assert effective == "postgresql://alice@db.example:5432/machina-test"
    creates = [query for action, _, query, _ in events if action == "execute"]
    assert 'CREATE DATABASE "machina-test"' in creates


def test_no_path_dsn_is_not_mistaken_for_the_installer_default() -> None:
    assert classify_target("postgresql://postgres:postgres@localhost:5432") == "custom"
    assert classify_target("postgresql://postgres:postgres@127.0.0.1:5432/") == "custom"
    assert classify_target("postgresql://machina:secret@localhost:5432") == "loopback-machina"
    assert classify_target("postgresql://postgres:postgres@localhost:5432/machina") == "default"


def test_prepare_verifies_the_effective_database_not_the_role_database(monkeypatch) -> None:
    events: list[tuple[str, str, str, tuple[Any, ...]]] = []

    class PrepareConnection(_FakeConnection):
        async def fetchval(self, query: str, *args: Any) -> object:
            events.append(("fetchval", self.url, query, args))
            return 1

        async def fetch(self, query: str, *args: Any) -> list[dict[str, str]]:
            events.append(("fetch", self.url, query, args))
            return [{"extname": "vector"}, {"extname": "pg_trgm"}]

    async def fake_connect(url: str, *, timeout: float = 10.0) -> PrepareConnection:
        events.append(("connect", url, "", (timeout,)))
        return PrepareConnection(url, events)

    async def fake_ensure(dsn: str, *, timeout: float = 15.0) -> str:
        return database_url(dsn)

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    monkeypatch.setattr(provision, "ensure_database", fake_ensure)

    asyncio.run(native._prepare("postgresql://alice:secret@db.example:5432"))

    connects = [url for action, url, _, _ in events if action == "connect"]
    assert connects[0] == "postgresql://alice:secret@db.example:5432/postgres"
    assert connects[1] == "postgresql://alice:secret@db.example:5432/alice"


def test_fresh_homebrew_plan_still_installs_both_packages() -> None:
    from machina.db.native_provision import Host

    plan = build_plan(
        Host(system="macos", manager="brew"),
        target="default",
        server_present=False,
        pgvector_present=False,
        pg_major=None,
        cluster_initialized=False,
    )
    assert plan.supported is True
    assert plan.install[0].argv == ("brew", "install", "postgresql@16", "pgvector")
