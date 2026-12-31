"""Crash-safe local store for Context OS (SQLite, WAL, strict scoping).

Every mutation runs inside a single ``BEGIN IMMEDIATE`` transaction with
``synchronous=FULL``; multi-row writes (compression + chunks + artifacts,
checkpoint activation, export) are all-or-nothing. Reads open a thread-local
connection so stdio/HTTP concurrency stays safe. Tokens are stored only as
SHA-256 hashes. Corrupt or schema-incompatible stores fail with typed errors
rather than being silently recreated.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import stat
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from machina.context_os.config import normalize_store_path
from machina.context_os.constants import (
    ROLE_RW,
    STORE_SCHEMA_VERSION,
)

__all__ = [
    "ContextOSStore",
    "StoreCorruptError",
    "StoreError",
    "StoreUnavailableError",
]

_SQLITE_MAGIC = b"SQLite format 3\x00"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scopes (
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project, session)
);
CREATE TABLE IF NOT EXISTS artifacts (
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    content TEXT NOT NULL,
    char_len INTEGER NOT NULL,
    content_revision TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    complete INTEGER NOT NULL DEFAULT 1,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project, session, id)
);
CREATE TABLE IF NOT EXISTS chunks (
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (project, session, id)
);
CREATE TABLE IF NOT EXISTS compressions (
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    id TEXT NOT NULL,
    span_id TEXT NOT NULL,
    mode_requested TEXT NOT NULL,
    mode_used TEXT NOT NULL,
    budget_chars INTEGER NOT NULL,
    original_chars INTEGER NOT NULL,
    view_chars INTEGER NOT NULL,
    source_sha256 TEXT NOT NULL,
    source_text TEXT NOT NULL,
    view_text TEXT NOT NULL,
    tier_l1 TEXT NOT NULL,
    tier_l2 TEXT NOT NULL,
    artifact_id TEXT NOT NULL DEFAULT '',
    adaptive_truncated INTEGER NOT NULL DEFAULT 0,
    checkpoint_truncated INTEGER NOT NULL DEFAULT 0,
    fallback INTEGER NOT NULL DEFAULT 0,
    omitted_receipts INTEGER NOT NULL DEFAULT 0,
    omitted_ledger_items INTEGER NOT NULL DEFAULT 0,
    redacted INTEGER NOT NULL DEFAULT 0,
    source_label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (project, session, id)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    id TEXT NOT NULL,
    digest TEXT NOT NULL,
    checkpoint_json TEXT NOT NULL,
    rendered TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project, session, id)
);
CREATE TABLE IF NOT EXISTS memories (
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    id TEXT NOT NULL,
    content TEXT NOT NULL,
    category TEXT NOT NULL,
    importance REAL NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    access_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project, session, id)
);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash TEXT PRIMARY KEY,
    token_id TEXT NOT NULL UNIQUE,
    project TEXT NOT NULL,
    session TEXT NOT NULL,
    all_sessions INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'rw',
    created_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chunks_scope ON chunks(project, session, created_at, id);
CREATE INDEX IF NOT EXISTS idx_artifacts_scope ON artifacts(project, session, created_at, id);
CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(project, session, created_at, id);
CREATE INDEX IF NOT EXISTS idx_compressions_scope ON compressions(project, session, created_at, id);
CREATE INDEX IF NOT EXISTS idx_checkpoints_scope ON checkpoints(project, session, active, created_at, id);
"""

_SCOPE_TABLES = ("artifacts", "chunks", "compressions", "checkpoints", "memories")


class StoreError(RuntimeError):
    """Typed store failure carrying a stable application code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class StoreCorruptError(StoreError):
    def __init__(self, message: str) -> None:
        super().__init__("store_corrupt", message)


class StoreUnavailableError(StoreError):
    def __init__(self, message: str) -> None:
        super().__init__("store_unavailable", message)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class ContextOSStore:
    """Local SQLite-backed Context OS store.

    ``path`` may be a file path, a directory (the database is placed inside),
    or ``None`` for the default location. Creating a store is explicit via
    ``ContextOSStore(path)``; opening a missing store creates its schema.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        clock: Callable[[], str] | None = None,
        create: bool = True,
    ) -> None:
        self.path = normalize_store_path(path)
        self._clock = clock or _utc_now
        self._local = threading.local()
        self._closed = False
        self._lock = threading.RLock()
        self._connections: set[sqlite3.Connection] = set()
        self._verify_or_prepare_file(create=create)
        self._initialize_schema()

    # ── connection / transaction plumbing ────────────────────────────────

    def _verify_or_prepare_file(self, *, create: bool) -> None:
        parent = self.path.parent
        try:
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as error:
            raise StoreUnavailableError(f"cannot create store directory: {error}") from None
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
        if self.path.exists():
            if self.path.is_dir():
                raise StoreUnavailableError(f"store path is a directory: {self.path}")
            try:
                with self.path.open("rb") as handle:
                    header = handle.read(len(_SQLITE_MAGIC))
            except OSError as error:
                raise StoreUnavailableError(f"cannot read store: {error}") from None
            if header != _SQLITE_MAGIC:
                raise StoreCorruptError(
                    "store file is not a SQLite database (corrupted or wrong file); "
                    "restore from a backup or export"
                )
            return
        if not create:
            raise StoreUnavailableError(f"store does not exist: {self.path}")

    def _connect(self) -> sqlite3.Connection:
        if self._closed:
            raise StoreUnavailableError("store is closed")
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        try:
            conn = sqlite3.connect(
                str(self.path),
                timeout=15.0,
                isolation_level=None,
                check_same_thread=True,
            )
        except sqlite3.DatabaseError as error:
            raise StoreCorruptError(f"store cannot be opened: {error}") from None
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA secure_delete=ON")
        except sqlite3.DatabaseError as error:
            conn.close()
            raise StoreCorruptError(f"store is corrupt or unreadable: {error}") from None
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        with self._lock:
            if self._closed:
                conn.close()
                raise StoreUnavailableError("store is closed")
            self._connections.add(conn)
        self._local.conn = conn
        return conn

    def _initialize_schema(self) -> None:
        conn = self._connect()
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if mode is None or str(mode[0]).lower() not in ("wal", "memory"):
                # A read-only or exotic filesystem may refuse WAL; fail loudly
                # rather than running without crash-safe journaling.
                raise StoreUnavailableError("store cannot enable WAL journaling")
            existing_version = conn.execute("PRAGMA user_version").fetchone()[0]
            if existing_version not in (0, STORE_SCHEMA_VERSION):
                raise StoreError(
                    "store_schema",
                    f"unsupported store schema version {existing_version}; expected {STORE_SCHEMA_VERSION}",
                )
            self._write_tx(lambda tx: self._apply_schema(tx, existing_version))
        except StoreError:
            raise
        except sqlite3.DatabaseError as error:
            raise StoreCorruptError(f"store schema cannot be read: {error}") from None
        self._chmod_sidecars()

    def _apply_schema(self, tx: sqlite3.Connection, existing_version: int) -> None:
        meta_exists = tx.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        recorded = None
        if meta_exists is not None:
            row = tx.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            recorded = row["value"] if row is not None else None
        if recorded is not None and str(recorded) != str(STORE_SCHEMA_VERSION):
            raise StoreError(
                "store_schema",
                f"unsupported store schema version {recorded}; expected {STORE_SCHEMA_VERSION}",
            )
        for statement in _SCHEMA.strip().split(";"):
            stmt = statement.strip()
            if stmt:
                tx.execute(stmt)
        if existing_version == 0:
            tx.execute(f"PRAGMA user_version={STORE_SCHEMA_VERSION}")
        tx.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(STORE_SCHEMA_VERSION),),
        )
        tx.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('store_format', 'machina-context-os')"
        )
        tx.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('created_at', ?)", (self._clock(),)
        )
        # Verify required tables exist; a truncated/corrupted file may pass the
        # magic check yet fail here.
        names = {
            row[0]
            for row in tx.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        required = {
            "meta",
            "scopes",
            "artifacts",
            "chunks",
            "compressions",
            "checkpoints",
            "memories",
            "tokens",
        }
        missing = required - names
        if missing:
            raise StoreCorruptError(
                f"store schema is incomplete (missing {', '.join(sorted(missing))})"
            )

    def now(self) -> str:
        return self._clock()

    def _chmod_sidecars(self) -> None:
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(self.path) + suffix)
            if sidecar.exists():
                try:
                    os.chmod(sidecar, 0o600)
                except OSError:
                    pass

    @contextmanager
    def _tx(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        except sqlite3.OperationalError as error:
            if "locked" in str(error).lower() or "busy" in str(error).lower():
                raise StoreUnavailableError("store is busy; retry the request") from None
            raise StoreError("store_error", f"store transaction failed: {error}") from None
        except sqlite3.DatabaseError as error:
            raise StoreCorruptError(f"store transaction failed: {error}") from None
        try:
            yield conn
        except StoreError:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            raise
        except sqlite3.DatabaseError as error:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            text = str(error).lower()
            if "malformed" in text or "not a database" in text or "corrupt" in text:
                raise StoreCorruptError(f"store is corrupt: {error}") from None
            raise StoreError("store_error", f"store operation failed: {error}") from None
        except BaseException:
            # Any non-SQLite exception from the transaction body must still
            # roll back so the connection is not left inside an open txn.
            try:
                conn.execute("ROLLBACK")
            except sqlite3.DatabaseError:
                pass
            raise
        else:
            try:
                conn.execute("COMMIT")
            except sqlite3.DatabaseError as error:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.DatabaseError:
                    pass
                raise StoreError("store_error", f"store commit failed: {error}") from None

    def _write_tx(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        """Run a write transaction with bounded retries on SQLite lock contention."""
        attempts = 5
        for attempt in range(attempts):
            try:
                with self._tx(write=True) as tx:
                    return fn(tx)
            except StoreUnavailableError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.02 * (attempt + 1))
        raise StoreUnavailableError("store is busy; retry the request")

    def _read_tx(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        with self._tx(write=False) as tx:
            return fn(tx)

    # ── scopes ───────────────────────────────────────────────────────────

    def _ensure_scope(self, tx: sqlite3.Connection, project: str, session: str) -> sqlite3.Row:
        row = tx.execute(
            "SELECT * FROM scopes WHERE project=? AND session=?", (project, session)
        ).fetchone()
        now = self._clock()
        if row is None:
            scope_id = "sc_" + secrets.token_hex(8)
            tx.execute(
                "INSERT INTO scopes(project, session, scope_id, generation, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (project, session, scope_id, 0, now, now),
            )
            row = tx.execute(
                "SELECT * FROM scopes WHERE project=? AND session=?", (project, session)
            ).fetchone()
            assert row is not None
        return row

    def _bump_scope(self, tx: sqlite3.Connection, project: str, session: str) -> tuple[str, int]:
        self._ensure_scope(tx, project, session)
        tx.execute(
            "UPDATE scopes SET generation = generation + 1, updated_at=? WHERE project=? AND session=?",
            (self._clock(), project, session),
        )
        row = tx.execute(
            "SELECT scope_id, generation FROM scopes WHERE project=? AND session=?",
            (project, session),
        ).fetchone()
        return str(row["scope_id"]), int(row["generation"])

    def scope_epoch(self, project: str, session: str) -> tuple[str, int] | None:
        """Return (scope_id, generation) or None when the scope has no rows yet."""

        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT scope_id, generation FROM scopes WHERE project=? AND session=?",
                (project, session),
            ).fetchone()
            if row is None:
                return None
            return str(row["scope_id"]), int(row["generation"])

        return self._read_tx(_read)

    def list_scopes(
        self, *, project: str | None = None, session: str | None = None
    ) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            clauses = []
            params: list[Any] = []
            if project is not None:
                clauses.append("project=?")
                params.append(project)
            if session is not None:
                clauses.append("session=?")
                params.append(session)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = tx.execute(
                f"SELECT * FROM scopes {where} ORDER BY project, session", params
            ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                for table in _SCOPE_TABLES:
                    item[f"{table}_count"] = tx.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE project=? AND session=?",
                        (row["project"], row["session"]),
                    ).fetchone()[0]
                out.append(item)
            return out

        return self._read_tx(_read)

    # ── artifacts ────────────────────────────────────────────────────────

    def _insert_artifact(
        self,
        tx: sqlite3.Connection,
        *,
        project: str,
        session: str,
        artifact_id: str,
        kind: str,
        content: str,
        source: str,
        created_at: str,
        complete: bool = True,
    ) -> tuple[bool, dict[str, Any]]:
        """Insert an immutable content-addressed artifact inside an open write tx."""
        sha = hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()
        existing = tx.execute(
            "SELECT * FROM artifacts WHERE project=? AND session=? AND id=?",
            (project, session, artifact_id),
        ).fetchone()
        if existing is not None:
            return False, dict(existing)
        tx.execute(
            "INSERT INTO artifacts(project, session, id, kind, sha256, content, char_len, "
            "content_revision, source, created_at, complete, access_count) VALUES(?,?,?,?,?,?,?,?,?,?,?,0)",
            (
                project,
                session,
                artifact_id,
                kind,
                sha,
                content,
                len(content),
                f"sha256:{sha}",
                source,
                created_at,
                1 if complete else 0,
            ),
        )
        row = tx.execute(
            "SELECT * FROM artifacts WHERE project=? AND session=? AND id=?",
            (project, session, artifact_id),
        ).fetchone()
        return True, dict(row)

    def get_artifact(self, project: str, session: str, artifact_id: str) -> dict[str, Any] | None:
        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT * FROM artifacts WHERE project=? AND session=? AND id=?",
                (project, session, artifact_id),
            ).fetchone()
            return _row_dict(row)

        return self._read_tx(_read)

    def list_artifacts(
        self, project: str, session: str, *, limit: int | None = None
    ) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            sql = "SELECT * FROM artifacts WHERE project=? AND session=? ORDER BY created_at, id"
            params: list[Any] = [project, session]
            if limit is not None:
                sql += " LIMIT ?"
                params.append(limit)
            return [dict(row) for row in tx.execute(sql, params).fetchall()]

        return self._read_tx(_read)

    # ── chunks / compressions ────────────────────────────────────────────

    def save_compression(
        self,
        project: str,
        session: str,
        *,
        compression: dict[str, Any],
        chunks: list[dict[str, Any]],
        artifacts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Atomically persist a compression record, its chunks, and its artifacts."""
        project = str(project)
        session = str(session)
        now = self._clock()

        def _write(tx: sqlite3.Connection) -> dict[str, Any]:
            existing = tx.execute(
                "SELECT * FROM compressions WHERE project=? AND session=? AND id=?",
                (project, session, compression["id"]),
            ).fetchone()
            changed = False
            if existing is not None:
                row = dict(existing)
                epoch_row = tx.execute(
                    "SELECT scope_id, generation FROM scopes WHERE project=? AND session=?",
                    (project, session),
                ).fetchone()
                row["duplicate"] = True
                row["generation"] = int(epoch_row["generation"]) if epoch_row is not None else 0
                row["scope_id"] = str(epoch_row["scope_id"]) if epoch_row is not None else ""
                try:
                    row["payload"] = json.loads(row.get("payload_json") or "{}")
                except ValueError:
                    row["payload"] = {}
                return row
            self._ensure_scope(tx, project, session)
            # Artifacts first so receipts/ledger pointers always resolve.
            for item in artifacts:
                created, _meta = self._insert_artifact(
                    tx,
                    project=project,
                    session=session,
                    artifact_id=item["id"],
                    kind=item.get("kind", "tool_result"),
                    content=item["content"],
                    source=item.get("source", ""),
                    created_at=item.get("created_at", now),
                    complete=item.get("complete", True),
                )
                changed = changed or created
            for chunk in chunks:
                cur = tx.execute(
                    "INSERT OR IGNORE INTO chunks(project, session, id, kind, content, sha256, source, "
                    "created_at, payload_json) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        project,
                        session,
                        chunk["id"],
                        chunk.get("kind", "chunk"),
                        chunk.get("content", ""),
                        chunk.get("sha256", ""),
                        chunk.get("source", ""),
                        chunk.get("created_at", now),
                        json.dumps(
                            chunk.get("payload", {}),
                            sort_keys=True,
                            ensure_ascii=False,
                            default=str,
                        ),
                    ),
                )
                changed = changed or cur.rowcount > 0
            payload = compression.get("payload", {})
            tx.execute(
                "INSERT INTO compressions(project, session, id, span_id, mode_requested, mode_used, "
                "budget_chars, original_chars, view_chars, source_sha256, source_text, view_text, tier_l1, "
                "tier_l2, artifact_id, adaptive_truncated, checkpoint_truncated, fallback, omitted_receipts, "
                "omitted_ledger_items, redacted, source_label, created_at, payload_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    project,
                    session,
                    compression["id"],
                    compression["span_id"],
                    compression.get("mode_requested", "receipts"),
                    compression.get("mode_used", "receipts"),
                    int(compression.get("budget_chars", 0)),
                    int(compression.get("original_chars", 0)),
                    int(compression.get("view_chars", len(compression.get("view_text", "")))),
                    compression.get("source_sha256", ""),
                    compression.get("source_text", ""),
                    compression.get("view_text", ""),
                    compression.get("tier_l1", compression.get("view_text", "")),
                    compression.get("tier_l2", ""),
                    compression.get("artifact_id", ""),
                    1 if compression.get("adaptive_truncated") else 0,
                    1 if compression.get("checkpoint_truncated") else 0,
                    1 if compression.get("fallback") else 0,
                    int(compression.get("omitted_receipts", 0)),
                    int(compression.get("omitted_ledger_items", 0)),
                    1 if compression.get("redacted") else 0,
                    compression.get("source_label", ""),
                    compression.get("created_at", now),
                    json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str),
                ),
            )
            scope_id, generation = self._bump_scope(tx, project, session)
            row = tx.execute(
                "SELECT * FROM compressions WHERE project=? AND session=? AND id=?",
                (project, session, compression["id"]),
            ).fetchone()
            result = dict(row)
            result["duplicate"] = False
            result["generation"] = generation
            result["scope_id"] = scope_id
            result["payload"] = payload
            return result

        return self._write_tx(_write)

    def get_compression(
        self, project: str, session: str, compression_id: str
    ) -> dict[str, Any] | None:
        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT * FROM compressions WHERE project=? AND session=? AND id=?",
                (project, session, compression_id),
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            try:
                item["payload"] = json.loads(item.get("payload_json") or "{}")
            except ValueError:
                item["payload"] = {}
            return item

        return self._read_tx(_read)

    def list_compressions(self, project: str, session: str) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            return [
                dict(row)
                for row in tx.execute(
                    "SELECT id, span_id, mode_requested, mode_used, budget_chars, original_chars, "
                    "view_chars, source_sha256, artifact_id, created_at FROM compressions "
                    "WHERE project=? AND session=? ORDER BY created_at, id",
                    (project, session),
                ).fetchall()
            ]

        return self._read_tx(_read)

    def get_chunk(self, project: str, session: str, chunk_id: str) -> dict[str, Any] | None:
        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT * FROM chunks WHERE project=? AND session=? AND id=?",
                (project, session, chunk_id),
            ).fetchone()
            return _row_dict(row)

        return self._read_tx(_read)

    def list_chunks(
        self, project: str, session: str, *, kind: str | None = None
    ) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            if kind is None:
                rows = tx.execute(
                    "SELECT * FROM chunks WHERE project=? AND session=? ORDER BY created_at, id",
                    (project, session),
                ).fetchall()
            else:
                rows = tx.execute(
                    "SELECT * FROM chunks WHERE project=? AND session=? AND kind=? "
                    "ORDER BY created_at, id",
                    (project, session, kind),
                ).fetchall()
            out = []
            for row in rows:
                item = dict(row)
                try:
                    item["payload"] = json.loads(item.pop("payload_json", "{}") or "{}")
                except ValueError:
                    item["payload"] = {}
                out.append(item)
            return out

        return self._read_tx(_read)

    # ── checkpoints ──────────────────────────────────────────────────────

    def save_checkpoint(
        self,
        project: str,
        session: str,
        *,
        checkpoint_id: str,
        digest: str,
        checkpoint: dict[str, Any],
        rendered: str,
        source: str,
        activate: bool = True,
    ) -> dict[str, Any]:
        now = self._clock()

        def _write(tx: sqlite3.Connection) -> dict[str, Any]:
            existing = tx.execute(
                "SELECT * FROM checkpoints WHERE project=? AND session=? AND id=?",
                (project, session, checkpoint_id),
            ).fetchone()
            if existing is not None:
                row = dict(existing)
                created = False
                changed = False
                if activate and not row["active"]:
                    tx.execute(
                        "UPDATE checkpoints SET active=0 WHERE project=? AND session=? AND id<>?",
                        (project, session, checkpoint_id),
                    )
                    tx.execute(
                        "UPDATE checkpoints SET active=1 WHERE project=? AND session=? AND id=?",
                        (project, session, checkpoint_id),
                    )
                    row["active"] = 1
                    changed = True
                epoch_row = tx.execute(
                    "SELECT scope_id, generation FROM scopes WHERE project=? AND session=?",
                    (project, session),
                ).fetchone()
                row["created"] = created
                row["duplicate"] = True
                row["generation"] = int(epoch_row["generation"]) if epoch_row is not None else 0
                row["scope_id"] = str(epoch_row["scope_id"]) if epoch_row is not None else ""
                row["checkpoint"] = checkpoint
                row["active"] = bool(row["active"])
                if changed:
                    scope_id, generation = self._bump_scope(tx, project, session)
                    row["generation"] = generation
                    row["scope_id"] = scope_id
                return row
            self._ensure_scope(tx, project, session)
            if activate:
                tx.execute(
                    "UPDATE checkpoints SET active=0 WHERE project=? AND session=?",
                    (project, session),
                )
            tx.execute(
                "INSERT INTO checkpoints(project, session, id, digest, checkpoint_json, rendered, source, "
                "active, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    project,
                    session,
                    checkpoint_id,
                    digest,
                    json.dumps(checkpoint, sort_keys=True, ensure_ascii=False),
                    rendered,
                    source,
                    1 if activate else 0,
                    now,
                ),
            )
            scope_id, generation = self._bump_scope(tx, project, session)
            return {
                "project": project,
                "session": session,
                "id": checkpoint_id,
                "digest": digest,
                "checkpoint_json": json.dumps(checkpoint, sort_keys=True, ensure_ascii=False),
                "rendered": rendered,
                "source": source,
                "active": bool(activate),
                "created_at": now,
                "created": True,
                "duplicate": False,
                "generation": generation,
                "scope_id": scope_id,
                "checkpoint": checkpoint,
            }

        return self._write_tx(_write)

    def get_checkpoint(
        self, project: str, session: str, checkpoint_id: str
    ) -> dict[str, Any] | None:
        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT * FROM checkpoints WHERE project=? AND session=? AND id=?",
                (project, session, checkpoint_id),
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            try:
                item["checkpoint"] = json.loads(item.pop("checkpoint_json", "{}") or "{}")
            except ValueError:
                item["checkpoint"] = {}
            item["active"] = bool(item.get("active"))
            return item

        return self._read_tx(_read)

    def latest_checkpoint(self, project: str, session: str) -> dict[str, Any] | None:
        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT * FROM checkpoints WHERE project=? AND session=? AND active=1 "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (project, session),
            ).fetchone()
            if row is None:
                return None
            item = dict(row)
            try:
                item["checkpoint"] = json.loads(item.pop("checkpoint_json", "{}") or "{}")
            except ValueError:
                item["checkpoint"] = {}
            item["active"] = bool(item.get("active"))
            return item

        return self._read_tx(_read)

    def list_checkpoints(self, project: str, session: str) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            return [
                dict(row)
                for row in tx.execute(
                    "SELECT id, digest, active, source, created_at FROM checkpoints "
                    "WHERE project=? AND session=? ORDER BY created_at, id",
                    (project, session),
                ).fetchall()
            ]

        return self._read_tx(_read)

    # ── memories ─────────────────────────────────────────────────────────

    def save_memory(
        self,
        project: str,
        session: str,
        *,
        memory_id: str,
        content: str,
        category: str,
        importance: float,
        source: str,
        content_hash: str,
    ) -> dict[str, Any]:
        now = self._clock()

        def _write(tx: sqlite3.Connection) -> dict[str, Any]:
            existing = tx.execute(
                "SELECT * FROM memories WHERE project=? AND session=? AND id=?",
                (project, session, memory_id),
            ).fetchone()
            if existing is not None:
                row = dict(existing)
                epoch_row = tx.execute(
                    "SELECT scope_id, generation FROM scopes WHERE project=? AND session=?",
                    (project, session),
                ).fetchone()
                row["created"] = False
                row["duplicate"] = True
                row["generation"] = int(epoch_row["generation"]) if epoch_row is not None else 0
                row["scope_id"] = str(epoch_row["scope_id"]) if epoch_row is not None else ""
                return row
            self._ensure_scope(tx, project, session)
            tx.execute(
                "INSERT INTO memories(project, session, id, content, category, importance, source, "
                "content_hash, created_at, access_count) VALUES(?,?,?,?,?,?,?,?,?,0)",
                (
                    project,
                    session,
                    memory_id,
                    content,
                    category,
                    float(importance),
                    source,
                    content_hash,
                    now,
                ),
            )
            scope_id, generation = self._bump_scope(tx, project, session)
            row = tx.execute(
                "SELECT * FROM memories WHERE project=? AND session=? AND id=?",
                (project, session, memory_id),
            ).fetchone()
            item = dict(row)
            item["created"] = True
            item["duplicate"] = False
            item["generation"] = generation
            item["scope_id"] = scope_id
            return item

        return self._write_tx(_write)

    def get_memory(self, project: str, session: str, memory_id: str) -> dict[str, Any] | None:
        def _read(tx: sqlite3.Connection):
            row = tx.execute(
                "SELECT * FROM memories WHERE project=? AND session=? AND id=?",
                (project, session, memory_id),
            ).fetchone()
            return _row_dict(row)

        return self._read_tx(_read)

    def list_memories(
        self, project: str, session: str, *, category: str | None = None
    ) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            if category is None:
                rows = tx.execute(
                    "SELECT * FROM memories WHERE project=? AND session=? ORDER BY created_at, id",
                    (project, session),
                ).fetchall()
            else:
                rows = tx.execute(
                    "SELECT * FROM memories WHERE project=? AND session=? AND category=? "
                    "ORDER BY created_at, id",
                    (project, session, category),
                ).fetchall()
            return [dict(row) for row in rows]

        return self._read_tx(_read)

    # ── tokens ───────────────────────────────────────────────────────────

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def create_token(
        self,
        *,
        project: str,
        session: str,
        all_sessions: bool = False,
        label: str = "local",
        role: str = ROLE_RW,
    ) -> dict[str, Any]:
        """Mint a scoped bearer token. The plaintext token is returned once and never stored."""
        plaintext = "mcos_" + secrets.token_urlsafe(32)
        token_hash = self.hash_token(plaintext)
        token_id = "tok_" + secrets.token_hex(6)
        now = self._clock()

        def _write(tx: sqlite3.Connection) -> dict[str, Any]:
            tx.execute(
                "INSERT INTO tokens(token_hash, token_id, project, session, all_sessions, label, role, "
                "created_at, revoked) VALUES(?,?,?,?,?,?,?,?,0)",
                (
                    token_hash,
                    token_id,
                    project,
                    session,
                    1 if all_sessions else 0,
                    label[:80],
                    role,
                    now,
                ),
            )
            return {
                "token_id": token_id,
                "project": project,
                "session": session,
                "all_sessions": bool(all_sessions),
                "label": label[:80],
                "role": role,
                "created_at": now,
            }

        record = self._write_tx(_write)
        record["token"] = plaintext
        return record

    def verify_token(self, token: str) -> dict[str, Any] | None:
        if not isinstance(token, str) or not token or len(token) > 256:
            return None
        digest = self.hash_token(token)
        try:

            def _read(tx: sqlite3.Connection):
                row = tx.execute("SELECT * FROM tokens WHERE token_hash=?", (digest,)).fetchone()
                if row is None or row["revoked"]:
                    return None
                return {
                    "token_id": row["token_id"],
                    "project": row["project"],
                    "session": row["session"],
                    "all_sessions": bool(row["all_sessions"]),
                    "role": row["role"],
                    "label": row["label"],
                }

            record = self._read_tx(_read)
        except StoreError:
            return None
        if record is None:
            return None
        if not hmac.compare_digest(digest, self.hash_token(token)):
            return None
        return record

    def list_tokens(self) -> list[dict[str, Any]]:
        def _read(tx: sqlite3.Connection):
            return [
                {
                    "token_id": row["token_id"],
                    "project": row["project"],
                    "session": row["session"],
                    "all_sessions": bool(row["all_sessions"]),
                    "label": row["label"],
                    "role": row["role"],
                    "created_at": row["created_at"],
                    "revoked": bool(row["revoked"]),
                }
                for row in tx.execute(
                    "SELECT token_id, project, session, all_sessions, label, role, created_at, revoked "
                    "FROM tokens ORDER BY created_at, token_id"
                ).fetchall()
            ]

        return self._read_tx(_read)

    def revoke_token(self, token_id: str) -> bool:
        def _write(tx: sqlite3.Connection) -> bool:
            cur = tx.execute(
                "UPDATE tokens SET revoked=1 WHERE token_id=? AND revoked=0", (token_id,)
            )
            return cur.rowcount > 0

        return bool(self._write_tx(_write))

    # ── inspect / export / delete / doctor ───────────────────────────────

    def database_size_bytes(self) -> int:
        total = 0
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(self.path) + suffix)
            try:
                total += candidate.stat().st_size
            except OSError:
                pass
        return total

    def inspect(
        self,
        *,
        project: str | None = None,
        session: str | None = None,
        recent_limit: int = 10,
    ) -> dict[str, Any]:
        scopes = self.list_scopes(project=project, session=session)
        result_scopes = []
        for scope in scopes:
            p, s = scope["project"], scope["session"]

            def _recent(tx: sqlite3.Connection, table: str, fields: str):
                rows = tx.execute(
                    f"SELECT {fields} FROM {table} WHERE project=? AND session=? "
                    "ORDER BY created_at DESC, id DESC LIMIT ?",
                    (p, s, recent_limit),
                ).fetchall()
                return [dict(row) for row in rows]

            recent = self._read_tx(
                lambda tx: {
                    "artifacts": _recent(tx, "artifacts", "id, kind, char_len, source, created_at"),
                    "compressions": _recent(
                        tx,
                        "compressions",
                        "id, span_id, mode_used, original_chars, view_chars, artifact_id, created_at",
                    ),
                    "checkpoints": _recent(
                        tx, "checkpoints", "id, digest, active, source, created_at"
                    ),
                    "memories": _recent(
                        tx, "memories", "id, category, importance, source, created_at"
                    ),
                }
            )
            result_scopes.append(
                {
                    "project": p,
                    "session": s,
                    "scope_id": scope["scope_id"],
                    "generation": scope["generation"],
                    "created_at": scope["created_at"],
                    "updated_at": scope["updated_at"],
                    "counts": {
                        "artifacts": scope["artifacts_count"],
                        "chunks": scope["chunks_count"],
                        "compressions": scope["compressions_count"],
                        "checkpoints": scope["checkpoints_count"],
                        "memories": scope["memories_count"],
                    },
                    "recent": recent,
                }
            )
        return {
            "store": str(self.path),
            "schema_version": STORE_SCHEMA_VERSION,
            "size_bytes": self.database_size_bytes(),
            "scopes": result_scopes,
            "tokens": self.list_tokens(),
        }

    def export_data(
        self,
        *,
        project: str | None = None,
        session: str | None = None,
    ) -> dict[str, Any]:
        """Export all redacted data (never token hashes or plaintext tokens)."""
        now = self._clock()

        def _read(tx: sqlite3.Connection) -> dict[str, Any]:
            clauses = []
            params: list[Any] = []
            if project is not None:
                clauses.append("project=?")
                params.append(project)
            if session is not None:
                clauses.append("session=?")
                params.append(session)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            scopes = []
            for row in tx.execute(
                f"SELECT * FROM scopes {where} ORDER BY project, session", params
            ).fetchall():
                p, s = row["project"], row["session"]
                sp = [p, s]
                artifacts = [
                    {
                        "id": a["id"],
                        "kind": a["kind"],
                        "sha256": a["sha256"],
                        "chars": a["char_len"],
                        "content_revision": a["content_revision"],
                        "source": a["source"],
                        "created_at": a["created_at"],
                        "complete": bool(a["complete"]),
                        "content": a["content"],
                    }
                    for a in tx.execute(
                        "SELECT * FROM artifacts WHERE project=? AND session=? ORDER BY created_at, id",
                        sp,
                    ).fetchall()
                ]
                chunks = []
                for c in tx.execute(
                    "SELECT * FROM chunks WHERE project=? AND session=? ORDER BY created_at, id", sp
                ).fetchall():
                    try:
                        payload = json.loads(c["payload_json"] or "{}")
                    except ValueError:
                        payload = {}
                    chunks.append(
                        {
                            "id": c["id"],
                            "kind": c["kind"],
                            "content": c["content"],
                            "sha256": c["sha256"],
                            "source": c["source"],
                            "created_at": c["created_at"],
                            "payload": payload,
                        }
                    )
                compressions = []
                for c in tx.execute(
                    "SELECT * FROM compressions WHERE project=? AND session=? ORDER BY created_at, id",
                    sp,
                ).fetchall():
                    try:
                        payload = json.loads(c["payload_json"] or "{}")
                    except ValueError:
                        payload = {}
                    compressions.append(
                        {
                            "id": c["id"],
                            "span_id": c["span_id"],
                            "mode_requested": c["mode_requested"],
                            "mode_used": c["mode_used"],
                            "budget_chars": c["budget_chars"],
                            "original_chars": c["original_chars"],
                            "view_chars": c["view_chars"],
                            "source_sha256": c["source_sha256"],
                            "source_text": c["source_text"],
                            "view_text": c["view_text"],
                            "tier_l1": c["tier_l1"],
                            "tier_l2": c["tier_l2"],
                            "artifact_id": c["artifact_id"],
                            "redacted": bool(c["redacted"]),
                            "source_label": c["source_label"],
                            "created_at": c["created_at"],
                            "payload": payload,
                        }
                    )
                checkpoints = []
                for c in tx.execute(
                    "SELECT * FROM checkpoints WHERE project=? AND session=? ORDER BY created_at, id",
                    sp,
                ).fetchall():
                    try:
                        checkpoint = json.loads(c["checkpoint_json"] or "{}")
                    except ValueError:
                        checkpoint = {}
                    checkpoints.append(
                        {
                            "id": c["id"],
                            "digest": c["digest"],
                            "checkpoint": checkpoint,
                            "rendered": c["rendered"],
                            "source": c["source"],
                            "active": bool(c["active"]),
                            "created_at": c["created_at"],
                        }
                    )
                memories = [
                    {
                        "id": m["id"],
                        "content": m["content"],
                        "category": m["category"],
                        "importance": m["importance"],
                        "source": m["source"],
                        "content_hash": m["content_hash"],
                        "created_at": m["created_at"],
                    }
                    for m in tx.execute(
                        "SELECT * FROM memories WHERE project=? AND session=? ORDER BY created_at, id",
                        sp,
                    ).fetchall()
                ]
                scopes.append(
                    {
                        "project": p,
                        "session": s,
                        "scope_id": row["scope_id"],
                        "generation": row["generation"],
                        "created_at": row["created_at"],
                        "artifacts": artifacts,
                        "chunks": chunks,
                        "compressions": compressions,
                        "checkpoints": checkpoints,
                        "memories": memories,
                    }
                )
            return {
                "format": "machina-context-os-export",
                "format_version": 1,
                "store_schema_version": STORE_SCHEMA_VERSION,
                "exported_at": now,
                "filters": {"project": project, "session": session},
                "note": "Token hashes are never exported. All stored content was redacted before persistence.",
                "scopes": scopes,
            }

        return self._read_tx(_read)

    def delete(
        self,
        *,
        project: str | None = None,
        session: str | None = None,
        all_data: bool = False,
    ) -> dict[str, Any]:
        """Transactionally delete one scope, a project's scopes, or all data."""
        if not all_data and project is None:
            raise ValueError("delete requires a project or all_data=True")
        if session is not None and project is None:
            raise ValueError("delete with session requires project")

        def _write(tx: sqlite3.Connection) -> dict[str, Any]:
            removed: dict[str, int] = {}
            if all_data:
                for table in (*_SCOPE_TABLES, "tokens"):
                    removed[table] = tx.execute(f"DELETE FROM {table}").rowcount
                removed["scopes"] = tx.execute("DELETE FROM scopes").rowcount
                return {"all": True, "removed": removed}
            clauses = ["project=?"]
            params: list[Any] = [project]
            if session is not None:
                clauses.append("session=?")
                params.append(session)
            where = " AND ".join(clauses)
            for table in _SCOPE_TABLES:
                removed[table] = tx.execute(f"DELETE FROM {table} WHERE {where}", params).rowcount
            removed["scopes"] = tx.execute(f"DELETE FROM scopes WHERE {where}", params).rowcount
            return {
                "project": project,
                "session": session,
                "removed": removed,
            }

        return self._write_tx(_write)

    def doctor(self) -> dict[str, Any]:
        """Run SQLite integrity/schema checks without mutating the store."""
        checks: list[dict[str, Any]] = []
        ok = True

        file_exists = self.path.exists()
        checks.append(
            {
                "name": "store_file",
                "ok": file_exists,
                "detail": str(self.path),
            }
        )
        if not file_exists:
            return {"ok": False, "checks": checks, "size_bytes": 0}
        mode = stat.S_IMODE(os.stat(self.path).st_mode)
        mode_ok = mode & 0o077 == 0
        checks.append(
            {
                "name": "store_permissions",
                "ok": mode_ok,
                "detail": f"mode={oct(mode)}",
            }
        )
        ok = ok and mode_ok
        try:
            conn = self._connect()
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            integrity_ok = integrity is not None and str(integrity[0]).lower() == "ok"
            checks.append(
                {
                    "name": "integrity_check",
                    "ok": integrity_ok,
                    "detail": "ok"
                    if integrity_ok
                    else str(integrity[0] if integrity else "failed"),
                }
            )
            ok = ok and integrity_ok
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            version_ok = int(version) == STORE_SCHEMA_VERSION
            checks.append(
                {
                    "name": "schema_version",
                    "ok": version_ok,
                    "detail": str(version),
                }
            )
            ok = ok and version_ok
            fk = conn.execute("PRAGMA foreign_key_check").fetchall()
            checks.append(
                {"name": "foreign_keys", "ok": len(fk) == 0, "detail": f"{len(fk)} violations"}
            )
            ok = ok and len(fk) == 0
        except (StoreError, sqlite3.DatabaseError) as error:
            code = getattr(error, "code", "store_corrupt")
            checks.append({"name": "integrity_check", "ok": False, "detail": f"{code}: {error}"})
            ok = False
        return {"ok": ok, "checks": checks, "size_bytes": self.database_size_bytes()}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            connections = list(self._connections)
            self._connections.clear()
            local = getattr(self._local, "conn", None)
            if local is not None:
                self._local.conn = None
                if local not in connections:
                    connections.append(local)
        for conn in connections:
            try:
                conn.close()
            except sqlite3.DatabaseError:
                pass

    def __enter__(self) -> ContextOSStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
