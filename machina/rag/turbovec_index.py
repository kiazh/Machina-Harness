"""Optional turbovec dense-vector backend for RAG candidate generation.

PostgreSQL remains the canonical store for chunk text, metadata, ACLs,
retention, and transactions. This module maintains a *disposable* local
turbovec index (2/4-bit TurboQuant, linear scan) that can replace the
pgvector dense branch when explicitly configured. The index is only a
candidate generator: every returned id is re-read from PostgreSQL through
the same session/chunk-type scope as the pgvector path, and any index
problem falls back to pgvector.

Consistency contract
--------------------
* The index is rebuildable from ``context_chunks`` at any time; it is never
  the source of truth for text or metadata.
* Writes happen after the PostgreSQL transaction commits. A failure to
  update the index is logged and audited but never rolls back or fails the
  canonical insert.
* Deletes performed outside the RAG pipeline (retention, session cascade)
  can leave stale ids in the index. Searches always derive the allowlist
  from PostgreSQL, so stale ids are never returned; the next rebuild
  reclaims their space. ``TurboVecBackend.search`` opportunistically removes
  ids whose PostgreSQL row vanished.
* One writer per index path. Writers take an OS file lock; a second writer
  fails closed and the caller keeps the PostgreSQL path. Readers use an
  in-memory snapshot and refresh it when the manifest generation changes.

The optional dependency is guarded: importing this module never imports
``turbovec``. Core installs keep working and simply use pgvector.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from machina.core.provider import audit_log
from machina.core.serialization import row_to_chunk, str_to_embedding

logger = logging.getLogger(__name__)

#: Bump when the manifest layout or normalization contract changes. A
#: mismatch invalidates the cache (fallback to pgvector until rebuilt).
SCHEMA_VERSION = 1

#: turbovec's hard dimension limit (positive multiple of 8).
MAX_DIMENSION = 16384

#: Supported widths. turbovec also accepts 3, but the product contract and
#: benchmark cover the documented 2/4-bit modes only.
SUPPORTED_BIT_WIDTHS = (2, 4)
DEFAULT_BIT_WIDTH = 4

INDEX_FILENAME = "index.tvim"
MANIFEST_FILENAME = "manifest.sqlite3"
LOCK_FILENAME = "writer.lock"

#: Manifest generation is polled at most this often by readers so a writer in
#: another process becomes visible without a metadata read on every query.
_RELOAD_CHECK_SECONDS = 2.0

#: SQLite caps bound parameters; chunk-id lookups are chunked conservatively.
_SQLITE_IN_CHUNK = 400

#: Rebuild pages by ascending UUID so memory stays bounded.
_REBUILD_PAGE_SIZE = 5000


class TurboVecUnavailable(RuntimeError):
    """turbovec (or numpy) is not installed; callers use pgvector."""


class TurboVecError(RuntimeError):
    """Base class for turbovec adapter failures."""


class TurboVecInvalidated(TurboVecError):
    """The persisted index does not match the configured embedding space."""


class TurboVecCorrupt(TurboVecError):
    """The index/manifest pair is missing, torn, or internally inconsistent."""


class TurboVecBusy(TurboVecError):
    """Another process holds the single-writer lock."""


def turbovec_available() -> bool:
    """Whether the optional backend can be imported in this interpreter."""
    try:
        importlib.import_module("turbovec")
        importlib.import_module("numpy")
    except Exception:
        return False
    return True


def require_turbovec() -> Any:
    """Import and return the turbovec module, or raise a typed error."""
    try:
        return importlib.import_module("turbovec")
    except Exception as error:  # ImportError, or a broken native wheel
        raise TurboVecUnavailable(
            "turbovec is not installed; install the 'rag-turbovec' extra"
        ) from error


def validate_dimensions(dimension: int) -> int:
    """Validate turbovec's dimension contract (positive multiple of 8, <=16384)."""
    if type(dimension) is not int or dimension <= 0:
        raise ValueError(f"embedding dimension must be a positive integer, got {dimension!r}")
    if dimension % 8:
        raise ValueError(f"embedding dimension must be a multiple of 8, got {dimension}")
    if dimension > MAX_DIMENSION:
        raise ValueError(f"embedding dimension must be <= {MAX_DIMENSION}, got {dimension}")
    return dimension


def validate_bit_width(bit_width: int) -> int:
    """Validate the supported 2/4-bit widths."""
    if type(bit_width) is not int or bit_width not in SUPPORTED_BIT_WIDTHS:
        raise ValueError(
            f"turbovec bit width must be one of {SUPPORTED_BIT_WIDTHS}, got {bit_width!r}"
        )
    return bit_width


def resolve_index_path(configured: str = "") -> Path:
    """Resolve the index directory, defaulting under ``MACHINA_HOME``.

    ``rag_turbovec_path`` wins when set; otherwise the documented state root
    (``MACHINA_HOME`` or ``~/.machina``) holds ``rag/turbovec``. The path is
    a cache: deleting it only forces pgvector fallback until a rebuild.
    """
    text = str(configured or "").strip()
    if text:
        return Path(text).expanduser()
    try:
        from machina.core.config import config as _config

        home = str(_config.get("machina_home") or "").strip()
    except Exception:
        home = ""
    root = Path(home).expanduser() if home else Path.home() / ".machina"
    return root / "rag" / "turbovec"


def _base_id(chunk_id: uuid.UUID, attempt: int) -> int:
    """Deterministic 63-bit candidate id for a chunk UUID.

    63 bits (not 64) keeps the value representable by SQLite's signed
    INTEGER while remaining far larger than any realistic corpus. ``attempt``
    only changes on a real collision; persisted mappings make results stable
    across rebuilds.
    """
    digest = hashlib.sha256(chunk_id.bytes + attempt.to_bytes(4, "big")).digest()
    return int.from_bytes(digest[:8], "big") & 0x7FFF_FFFF_FFFF_FFFF


def _normalize(vector: Sequence[float], dimension: int) -> Any:
    """Return an L2-normalized float32 vector so inner product == cosine."""
    import numpy as np

    if len(vector) != dimension:
        raise ValueError(
            f"embedding dimension mismatch: got {len(vector)}, index expects {dimension}"
        )
    array = np.asarray(vector, dtype=np.float32)
    if not np.all(np.isfinite(array)):
        raise ValueError("embedding contains non-finite values")
    norm = float(np.linalg.norm(array))
    if norm > 0.0:
        array = array / norm
    return array


@dataclass(frozen=True)
class TurboVecRow:
    """One chunk's vector plus the canonical scope identifiers."""

    chunk_id: uuid.UUID
    session_id: uuid.UUID
    chunk_type: str
    embedding: list[float]
    document_source: str | None = None


class _Manifest:
    """SQLite side table: chunk UUID <-> stable uint63, scope, and metadata.

    The manifest is a derived cache, not a second source of truth. It exists
    so turbovec's uint64 ids survive restarts/deletes and so scope filters can
    be built without re-deriving collisions.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS meta (
                   key TEXT PRIMARY KEY,
                   value TEXT NOT NULL
               )"""
        )
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS chunks (
                   id_u64 INTEGER PRIMARY KEY,
                   chunk_id BLOB NOT NULL UNIQUE,
                   session_id BLOB NOT NULL,
                   chunk_type TEXT NOT NULL,
                   document_source TEXT,
                   created_at TEXT
               )"""
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS chunks_session_type ON chunks(session_id, chunk_type)"
        )
        self._db.execute(
            """CREATE INDEX IF NOT EXISTS chunks_source
               ON chunks(session_id, document_source)"""
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    # ── metadata ─────────────────────────────────────────────────────────
    def meta(self) -> dict[str, str]:
        rows = self._db.execute("SELECT key, value FROM meta").fetchall()
        return {str(key): str(value) for key, value in rows}

    def meta_value(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, values: dict[str, Any]) -> None:
        with self._db:
            self._db.executemany(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                [(str(key), str(value)) for key, value in values.items()],
            )

    # ── chunk id map ─────────────────────────────────────────────────────
    def id_for_chunk(self, chunk_id: uuid.UUID) -> int | None:
        row = self._db.execute(
            "SELECT id_u64 FROM chunks WHERE chunk_id = ?", (chunk_id.bytes,)
        ).fetchone()
        return None if row is None else int(row[0])

    def chunk_for_id(self, id_u64: int) -> uuid.UUID | None:
        row = self._db.execute(
            "SELECT chunk_id FROM chunks WHERE id_u64 = ?", (int(id_u64),)
        ).fetchone()
        return None if row is None else uuid.UUID(bytes=bytes(row[0]))

    def ids_for_chunks(self, chunk_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
        wanted = [chunk_id.bytes for chunk_id in chunk_ids]
        found: dict[uuid.UUID, int] = {}
        for start in range(0, len(wanted), _SQLITE_IN_CHUNK):
            page = wanted[start : start + _SQLITE_IN_CHUNK]
            placeholders = ",".join("?" for _ in page)
            rows = self._db.execute(
                f"SELECT chunk_id, id_u64 FROM chunks WHERE chunk_id IN ({placeholders})",
                page,
            ).fetchall()
            for chunk_blob, id_u64 in rows:
                found[uuid.UUID(bytes=bytes(chunk_blob))] = int(id_u64)
        return found

    def allocate_many(self, chunk_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, int]:
        """Persist collision-checked ids for a batch in one transaction.

        Each allocation is inserted immediately (placeholder scope, replaced
        by ``upsert_chunks``), so two ids in the same batch can never receive
        the same candidate and a crash mid-batch leaves detectable rows.
        """
        mapping: dict[uuid.UUID, int] = {}
        with self._db:
            for chunk_id in chunk_ids:
                existing = self.id_for_chunk(chunk_id)
                if existing is not None:
                    mapping[chunk_id] = existing
                    continue
                for attempt in range(64):
                    candidate = _base_id(chunk_id, attempt)
                    row = self._db.execute(
                        "SELECT chunk_id FROM chunks WHERE id_u64 = ?", (candidate,)
                    ).fetchone()
                    if row is None:
                        self._db.execute(
                            """INSERT INTO chunks
                                   (id_u64, chunk_id, session_id, chunk_type)
                               VALUES (?, ?, ?, 'document')""",
                            (candidate, chunk_id.bytes, b"\x00" * 16),
                        )
                        mapping[chunk_id] = candidate
                        break
                    if bytes(row[0]) == chunk_id.bytes:
                        mapping[chunk_id] = candidate
                        break
                else:
                    raise TurboVecError(f"unable to allocate a collision-free id for {chunk_id}")
        return mapping

    def upsert_chunks(self, entries: Sequence[tuple[TurboVecRow, int]]) -> None:
        with self._db:
            self._db.executemany(
                """INSERT INTO chunks
                       (id_u64, chunk_id, session_id, chunk_type, document_source, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id_u64) DO UPDATE SET
                       chunk_id = excluded.chunk_id,
                       session_id = excluded.session_id,
                       chunk_type = excluded.chunk_type,
                       document_source = excluded.document_source,
                       created_at = excluded.created_at""",
                [
                    (
                        int(id_u64),
                        row.chunk_id.bytes,
                        row.session_id.bytes,
                        row.chunk_type,
                        row.document_source,
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    )
                    for row, id_u64 in entries
                ],
            )

    def remove_ids(self, ids: Iterable[int]) -> None:
        values = [(int(value),) for value in ids]
        if not values:
            return
        with self._db:
            self._db.executemany("DELETE FROM chunks WHERE id_u64 = ?", values)

    def remove_chunks(self, chunk_ids: Iterable[uuid.UUID]) -> list[int]:
        mapping = self.ids_for_chunks(chunk_ids)
        ids = list(mapping.values())
        self.remove_ids(ids)
        return ids

    def chunk_ids_for_source(
        self, session_id: uuid.UUID, document_source: str | None
    ) -> list[uuid.UUID]:
        if document_source is None:
            rows = self._db.execute(
                "SELECT chunk_id FROM chunks WHERE session_id = ? AND document_source IS NULL",
                (session_id.bytes,),
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT chunk_id FROM chunks WHERE session_id = ? AND document_source = ?",
                (session_id.bytes, document_source),
            ).fetchall()
        return [uuid.UUID(bytes=bytes(row[0])) for row in rows]

    def chunk_ids_for_session(
        self, session_id: uuid.UUID, chunk_types: Sequence[str] | None = None
    ) -> list[uuid.UUID]:
        if chunk_types:
            placeholders = ",".join("?" for _ in chunk_types)
            rows = self._db.execute(
                f"""SELECT chunk_id FROM chunks
                    WHERE session_id = ? AND chunk_type IN ({placeholders})""",
                [session_id.bytes, *chunk_types],
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT chunk_id FROM chunks WHERE session_id = ?", (session_id.bytes,)
            ).fetchall()
        return [uuid.UUID(bytes=bytes(row[0])) for row in rows]

    def count(self) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM chunks").fetchone()
        return 0 if row is None else int(row[0])

    def clear_chunks(self) -> None:
        with self._db:
            self._db.execute("DELETE FROM chunks")


class _FileLock:
    """Cross-process exclusive lock around one index directory."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: Any = None

    def acquire(self, *, blocking: bool = False) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
                fcntl.flock(handle.fileno(), flags)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows CI
                import msvcrt

                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


class TurboVecStore:
    """Single-directory turbovec index + manifest with a single writer.

    All methods are synchronous. The async backend wraps them in
    ``asyncio.to_thread`` so event-loop latency is not tied to index scans
    or rebuilds.
    """

    def __init__(self, path: str | Path, *, bit_width: int = DEFAULT_BIT_WIDTH) -> None:
        self.path = Path(path).expanduser()
        self.bit_width = validate_bit_width(bit_width)
        self.index_path = self.path / INDEX_FILENAME
        self.manifest_path = self.path / MANIFEST_FILENAME
        self._lock = threading.RLock()
        self._file_lock = _FileLock(self.path / LOCK_FILENAME)
        self._manifest: _Manifest | None = None
        self._index: Any = None
        self._metadata: dict[str, str] = {}
        self._generation_seen = 0
        self._last_generation_check = 0.0
        # Streaming rebuild state. Held across async-safe page calls; the OS
        # file lock is process-scoped, so acquiring and releasing it from
        # different worker threads is valid.
        self._rebuilding = False
        self._rebuild_index: Any = None
        self._rebuild_created_at = ""
        self._rebuild_model = ""
        self._rebuild_dimension = 0

    # ── lifecycle ────────────────────────────────────────────────────────
    def _manifest_locked(self) -> _Manifest:
        if self._manifest is None:
            self._manifest = _Manifest(self.manifest_path)
        return self._manifest

    @contextmanager
    def _writer_locked(self) -> Iterator[None]:
        if not self._file_lock.acquire(blocking=False):
            raise TurboVecBusy(f"another writer holds {self.index_path.parent}")
        try:
            yield
        finally:
            self._file_lock.release()

    def close(self) -> None:
        with self._lock:
            if self._rebuilding:
                self._abort_rebuild_locked()
            if self._manifest is not None:
                self._manifest.close()
                self._manifest = None
            self._index = None
            self._metadata = {}

    def metadata(self) -> dict[str, Any]:
        with self._lock:
            if not self._metadata and not self._rebuilding:
                try:
                    self._load_locked()
                except TurboVecError:
                    # Diagnostics still work on a missing/corrupt cache; the
                    # caller sees the typed failure when it actually searches.
                    pass
            return dict(self._metadata)

    def load(self) -> dict[str, Any]:
        """Load and validate the persisted index, returning its metadata.

        Raises :class:`TurboVecInvalidated`/:class:`TurboVecCorrupt` when the
        pair cannot be used; callers fall back to pgvector.
        """
        with self._lock:
            if self._rebuilding:
                raise TurboVecBusy("a rebuild is in progress")
            self._load_locked()
            return dict(self._metadata)

    # ── load/validate ────────────────────────────────────────────────────
    def _load_locked(self, *, force: bool = False) -> Any:
        """Load and validate the persisted pair (or return an empty index)."""
        if self._index is not None and not force:
            return self._index
        manifest = self._manifest_locked()
        meta = manifest.meta()
        count = manifest.count()
        if not meta:
            # No persisted state yet. An empty in-memory index is valid; the
            # first write initializes metadata. A stray index file without a
            # manifest is corruption (cannot map ids back).
            if self.index_path.exists():
                raise TurboVecCorrupt("turbovec index exists without a manifest")
            module = require_turbovec()
            self._index = module.IdMapIndex(dim=None, bit_width=self.bit_width)
            self._metadata = {}
            return self._index

        version = int(meta.get("schema_version", "0"))
        if version != SCHEMA_VERSION:
            raise TurboVecInvalidated(
                f"turbovec manifest schema {version} != {SCHEMA_VERSION}; rebuild required"
            )
        dimension = validate_dimensions(int(meta.get("dimension", "0")))
        if int(meta.get("bit_width", "0")) != self.bit_width:
            raise TurboVecInvalidated(
                f"turbovec index uses {meta.get('bit_width')}-bit, configured {self.bit_width}-bit"
            )
        if not self.index_path.exists():
            raise TurboVecCorrupt(f"turbovec index file is missing: {self.index_path}")
        module = require_turbovec()
        try:
            index = module.IdMapIndex.load(str(self.index_path))
        except Exception as error:
            raise TurboVecCorrupt(f"cannot load turbovec index: {error}") from error
        if index.dim != dimension:
            raise TurboVecCorrupt(f"turbovec file dimension {index.dim} != manifest {dimension}")
        if index.bit_width != self.bit_width:
            raise TurboVecCorrupt(
                f"turbovec file bit width {index.bit_width} != configured {self.bit_width}"
            )
        if len(index) != count or int(meta.get("chunk_count", "0")) != count:
            raise TurboVecCorrupt(
                f"turbovec index/manifest count mismatch: file={len(index)}, "
                f"manifest={count}, meta={meta.get('chunk_count')}"
            )
        # Spot-check that persisted ids resolve. A full scan is available via
        # verify(); a handful catches an accidentally truncated/rewritten map.
        sample = manifest._db.execute("SELECT id_u64 FROM chunks LIMIT 32").fetchall()
        for (id_u64,) in sample:
            if int(id_u64) not in index:
                raise TurboVecCorrupt(f"manifest id {id_u64} is absent from the turbovec index")
        self._index = index
        self._metadata = meta
        self._generation_seen = int(float(meta.get("generation", "0") or 0))
        return index

    def _maybe_reload_locked(self) -> None:
        """Pick up another process's committed generation (throttled)."""
        now = time.monotonic()
        if now - self._last_generation_check < _RELOAD_CHECK_SECONDS:
            return
        self._last_generation_check = now
        meta = self._manifest_locked().meta()
        generation = int(float(meta.get("generation", "0") or 0))
        if meta and generation != self._generation_seen:
            self._index = None
            self._load_locked(force=True)

    def ensure_space(self, embedding_model: str, dimension: int) -> dict[str, Any]:
        """Validate the persisted space (or report an uninitialized index).

        Raises :class:`TurboVecInvalidated` when the configured embedding
        model/dimension differs from the persisted manifest; the caller must
        rebuild (or fall back to pgvector).
        """
        validate_dimensions(dimension)
        with self._lock:
            if self._rebuilding:
                raise TurboVecBusy("a rebuild is in progress")
            self._maybe_reload_locked()
            self._load_locked()
            meta = self._metadata
            if not meta:
                return {}
            stored_model = meta.get("embedding_model", "")
            if stored_model != embedding_model:
                raise TurboVecInvalidated(
                    f"turbovec index model {stored_model!r} != {embedding_model!r}; rebuild required"
                )
            if int(meta.get("dimension", "0")) != dimension:
                raise TurboVecInvalidated(
                    f"turbovec index dimension {meta.get('dimension')} != {dimension}; rebuild required"
                )
            return dict(meta)

    def verify(self) -> dict[str, Any]:
        """Deep-check that every manifest id is present in the index."""
        with self._lock:
            index = self._load_locked()
            manifest = self._manifest_locked()
            missing = 0
            total = 0
            for chunk_blob, id_u64 in manifest._db.execute("SELECT chunk_id, id_u64 FROM chunks"):
                total += 1
                if int(id_u64) not in index:
                    missing += 1
            if missing:
                raise TurboVecCorrupt(f"{missing}/{total} manifest ids missing from the index")
            return {**self._metadata, "verified_ids": total}

    # ── search ───────────────────────────────────────────────────────────
    def search(
        self,
        query_embedding: Sequence[float],
        allowed_chunk_ids: Iterable[uuid.UUID],
        top_k: int,
        *,
        embedding_model: str | None = None,
    ) -> list[tuple[uuid.UUID, float]]:
        """Search only allowed ids, returning ``(chunk_uuid, cosine)``."""
        import numpy as np

        if type(top_k) is not int or top_k < 1:
            raise ValueError("top_k must be a positive integer")
        allowed = list(allowed_chunk_ids)
        if not allowed:
            # No canonical rows are in scope; that is a legitimate empty
            # dense branch, not an index failure.
            return []
        with self._lock:
            if self._rebuilding:
                raise TurboVecBusy("a turbovec rebuild is in progress")
            self._maybe_reload_locked()
            index = self._load_locked()
            meta = self._metadata
            if not meta or len(index) == 0:
                raise TurboVecInvalidated("turbovec index is empty; rebuild required")
            if embedding_model is not None and meta.get("embedding_model", "") != embedding_model:
                raise TurboVecInvalidated(
                    f"turbovec index model {meta.get('embedding_model')!r} "
                    f"!= query model {embedding_model!r}"
                )
            dimension = int(meta["dimension"])
            manifest = self._manifest_locked()
            requested = set(allowed)
            mapping = manifest.ids_for_chunks(requested)
            if len(mapping) != len(requested):
                # A canonical row is absent from the cache (failed write,
                # missed delete, partial rebuild). Do not return a silently
                # incomplete candidate set: fall back to pgvector.
                raise TurboVecInvalidated(
                    f"turbovec cache misses {len(requested) - len(mapping)} "
                    "of the requested scope; rebuild required"
                )
            usable = [value for value in mapping.values() if value in index]
            if len(usable) != len(mapping):
                raise TurboVecInvalidated(
                    "turbovec manifest ids are absent from the index; rebuild required"
                )
            if not usable:
                raise TurboVecInvalidated(
                    "turbovec index does not cover the requested scope; rebuild required"
                )
            query = _normalize(query_embedding, dimension).reshape(1, dimension)
            allowlist = np.asarray(usable, dtype=np.uint64)
            try:
                scores, ids = index.search(query, min(top_k, len(usable)), allowlist=allowlist)
            except Exception as error:
                raise TurboVecCorrupt(f"turbovec search failed: {error}") from error
            results: list[tuple[uuid.UUID, float]] = []
            for score, id_u64 in zip(scores[0].tolist(), ids[0].tolist(), strict=True):
                chunk_id = manifest.chunk_for_id(int(id_u64))
                if chunk_id is not None:
                    results.append((chunk_id, float(score)))
            return results

    # ── mutation ─────────────────────────────────────────────────────────
    def upsert_rows(
        self,
        rows: Sequence[TurboVecRow],
        *,
        embedding_model: str,
        dimension: int,
        replace_source: tuple[uuid.UUID, str | None] | None = None,
    ) -> int:
        """Add/update rows, optionally replacing all ids of one document source.

        Returns the number of vectors now stored for the source (or total
        newly written when no replacement scope is given). The PostgreSQL
        rows are already committed; any exception leaves the index a
        rebuildable cache and must be caught by the caller.
        """
        validate_dimensions(dimension)
        if not rows and replace_source is None:
            return 0
        with self._lock, self._writer_locked():
            if self._rebuilding:
                raise TurboVecBusy("a turbovec rebuild is in progress")
            manifest = self._manifest_locked()
            index = self._load_locked()
            meta = self._metadata
            if not meta:
                module = require_turbovec()
                index = module.IdMapIndex(dim=dimension, bit_width=self.bit_width)
                self._index = index
                meta = {
                    "schema_version": str(SCHEMA_VERSION),
                    "embedding_model": embedding_model,
                    "dimension": str(dimension),
                    "bit_width": str(self.bit_width),
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "generation": "0",
                }
                self._metadata = meta
            if meta.get("embedding_model", "") != embedding_model:
                raise TurboVecInvalidated(
                    f"turbovec index model {meta.get('embedding_model')!r} != {embedding_model!r}"
                )
            if int(meta.get("dimension", "0")) != dimension:
                raise TurboVecInvalidated(
                    f"turbovec index dimension {meta.get('dimension')} != {dimension}"
                )

            new_ids = {row.chunk_id for row in rows}
            removed_ids: list[int] = []
            if replace_source is not None:
                session_id, document_source = replace_source
                old_chunks = manifest.chunk_ids_for_source(session_id, document_source)
                stale = [chunk for chunk in old_chunks if chunk not in new_ids]
                removed_ids = manifest.remove_chunks(stale)
            # Re-adding an existing id is a replace, not a duplicate.
            existing = manifest.ids_for_chunks(new_ids)
            re_add_ids = [value for value in existing.values() if value in index]
            for id_u64 in re_add_ids:
                index.remove(int(id_u64))
            if re_add_ids:
                manifest.remove_ids(re_add_ids)
            for id_u64 in removed_ids:
                if id_u64 in index:
                    index.remove(int(id_u64))

            entries: list[tuple[TurboVecRow, int]] = []
            allocation = manifest.allocate_many([row.chunk_id for row in rows])
            for row in rows:
                entries.append((row, allocation[row.chunk_id]))
            if rows:
                vectors = _stack([row.embedding for row in rows], dimension)
                ids = [id_u64 for _row, id_u64 in entries]
                import numpy as np

                try:
                    index.add_with_ids(vectors, np.asarray(ids, dtype=np.uint64))
                except Exception as error:
                    # The ids may now be partially present. Drop the prepared
                    # manifest entries so the next load detects/repairs rather
                    # than serving an inconsistent allowlist.
                    manifest.remove_ids([id_u64 for _row, id_u64 in entries])
                    raise TurboVecCorrupt(f"turbovec add failed: {error}") from error
                manifest.upsert_chunks(entries)
            self._index = index
            self._flush_locked(manifest, index, full_write=False)
            return manifest.count() if replace_source is not None else len(rows)

    def remove(self, chunk_ids: Iterable[uuid.UUID]) -> int:
        """Remove chunk ids from the index and manifest; missing ids are a no-op."""
        wanted = list(chunk_ids)
        if not wanted:
            return 0
        with self._lock, self._writer_locked():
            if self._rebuilding:
                raise TurboVecBusy("a turbovec rebuild is in progress")
            manifest = self._manifest_locked()
            index = self._load_locked()
            if not self._metadata:
                return 0
            ids = manifest.remove_chunks(wanted)
            removed = 0
            for id_u64 in ids:
                if int(id_u64) in index:
                    index.remove(int(id_u64))
                    removed += 1
            if ids:
                self._flush_locked(manifest, index, full_write=False)
            return removed

    def remove_source(self, session_id: uuid.UUID, document_source: str | None) -> int:
        """Drop every cached vector belonging to one document source."""
        with self._lock, self._writer_locked():
            if self._rebuilding:
                raise TurboVecBusy("a turbovec rebuild is in progress")
            manifest = self._manifest_locked()
            index = self._load_locked()
            if not self._metadata:
                return 0
            old_chunks = manifest.chunk_ids_for_source(session_id, document_source)
            ids = manifest.remove_chunks(old_chunks)
            removed = 0
            for id_u64 in ids:
                if int(id_u64) in index:
                    index.remove(int(id_u64))
                    removed += 1
            if ids:
                self._flush_locked(manifest, index, full_write=False)
            return removed

    def rebuild(
        self,
        rows: Iterable[TurboVecRow],
        *,
        embedding_model: str,
        dimension: int,
    ) -> int:
        """Replace the whole index from canonical rows (one-call convenience).

        ``rows`` should be ordered deterministically (ascending chunk UUID)
        so first-time id allocation is reproducible across rebuilds. Large
        callers should use ``rebuild_begin/add/finish`` to stream pages.
        """
        self.rebuild_begin(embedding_model=embedding_model, dimension=dimension)
        total = 0
        batch: list[TurboVecRow] = []
        try:
            for row in rows:
                batch.append(row)
                if len(batch) >= _REBUILD_PAGE_SIZE:
                    total += self.rebuild_add(batch)
                    batch.clear()
            if batch:
                total += self.rebuild_add(batch)
            self.rebuild_finish()
        except Exception:
            self.rebuild_abort()
            raise
        return total

    def rebuild_begin(self, *, embedding_model: str, dimension: int) -> None:
        """Start a streaming rebuild while holding the single-writer lock.

        Searches and incremental writes fail closed (``TurboVecBusy``) until
        ``rebuild_finish``/``rebuild_abort``, so callers fall back to
        pgvector instead of reading a half-built cache.
        """
        validate_dimensions(dimension)
        with self._lock:
            if self._rebuilding:
                raise TurboVecBusy("a rebuild is already in progress")
            if not self._file_lock.acquire(blocking=False):
                raise TurboVecBusy(f"another writer holds {self.index_path.parent}")
            try:
                module = require_turbovec()
                manifest = self._manifest_locked()
                old_meta = manifest.meta()
                self._rebuild_created_at = old_meta.get("created_at") or time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime()
                )
                manifest.clear_chunks()
                self._rebuild_index = module.IdMapIndex(dim=dimension, bit_width=self.bit_width)
                self._rebuilding = True
                self._rebuild_model = embedding_model
                self._rebuild_dimension = dimension
            except Exception:
                self._file_lock.release()
                raise

    def rebuild_add(self, rows: Sequence[TurboVecRow]) -> int:
        """Append one page of rows to the in-progress rebuild."""
        if not rows:
            return 0
        with self._lock:
            if not self._rebuilding or self._rebuild_index is None:
                raise TurboVecBusy("no rebuild in progress")
            manifest = self._manifest_locked()
            dimension = int(self._rebuild_dimension)
            allocation = manifest.allocate_many([row.chunk_id for row in rows])
            entries = [(row, allocation[row.chunk_id]) for row in rows]
            vectors = _stack([row.embedding for row in rows], dimension)
            import numpy as np

            try:
                self._rebuild_index.add_with_ids(
                    vectors, np.asarray([i for _row, i in entries], dtype=np.uint64)
                )
            except Exception as error:
                raise TurboVecCorrupt(f"turbovec rebuild add failed: {error}") from error
            manifest.upsert_chunks(entries)
            return len(rows)

    def rebuild_finish(self) -> None:
        """Write the rebuilt index and commit its manifest, releasing the lock."""
        with self._lock:
            if not self._rebuilding or self._rebuild_index is None:
                raise TurboVecBusy("no rebuild in progress")
            manifest = self._manifest_locked()
            index = self._rebuild_index
            try:
                self._index = index
                self._metadata = {
                    "schema_version": str(SCHEMA_VERSION),
                    "embedding_model": self._rebuild_model,
                    "dimension": str(self._rebuild_dimension),
                    "bit_width": str(self.bit_width),
                    "created_at": self._rebuild_created_at,
                }
                self._flush_locked(manifest, index, full_write=True)
            except Exception:
                self._index = None
                self._metadata = {}
                raise
            finally:
                self._rebuilding = False
                self._rebuild_index = None
                self._file_lock.release()

    def rebuild_abort(self) -> None:
        """Abandon a streaming rebuild and release the writer lock."""
        with self._lock:
            self._abort_rebuild_locked()

    def _abort_rebuild_locked(self) -> None:
        if not self._rebuilding:
            if self._file_lock._handle is not None:
                self._file_lock.release()
            return
        # The manifest was cleared/partially repopulated while the old index
        # file still exists. Mark the cache unusable; pgvector serves until an
        # explicit rebuild. PostgreSQL is untouched.
        try:
            self._manifest_locked().clear_chunks()
        except Exception:
            logger.debug("could not clear partial turbovec manifest", exc_info=True)
        self._rebuilding = False
        self._rebuild_index = None
        self._index = None
        self._metadata = {}
        self._file_lock.release()

    def sync(self) -> None:
        """Persist the current in-memory state (no-op when uninitialized)."""
        with self._lock, self._writer_locked():
            manifest = self._manifest_locked()
            index = self._load_locked()
            if self._metadata:
                self._flush_locked(manifest, index, full_write=False)

    def _flush_locked(self, manifest: _Manifest, index: Any, *, full_write: bool) -> None:
        """Write the index file then commit the manifest generation.

        File-first ordering means a crash leaves either the previous manifest
        (file newer: count mismatch) or a new manifest over the new file. Load
        validation rejects the former; the caller falls back to pgvector and
        a rebuild repairs it. PostgreSQL was never touched.
        """
        self.path.mkdir(parents=True, exist_ok=True)
        if full_write:
            index.write(str(self.index_path))
        else:
            index.sync(str(self.index_path))
        generation = int(float(self._metadata.get("generation", "0") or 0)) + 1
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self._metadata = {
            **self._metadata,
            "chunk_count": str(manifest.count()),
            "updated_at": now,
            "generation": str(generation),
        }
        manifest.set_meta(self._metadata)
        self._generation_seen = generation
        self._last_generation_check = time.monotonic()


def _stack(vectors: Sequence[Sequence[float]], dimension: int) -> Any:
    import numpy as np

    normalized = [_normalize(vector, dimension) for vector in vectors]
    if not normalized:
        return np.empty((0, dimension), dtype=np.float32)
    return np.ascontiguousarray(np.stack(normalized).astype(np.float32, copy=False))


class TurboVecBackend:
    """PostgreSQL-aware turbovec candidate generator used by HybridSearch.

    Every method treats PostgreSQL as canonical: scope allowlists and result
    rows come from SQL, and the index only ranks candidate ids.
    """

    name = "turbovec"

    def __init__(
        self, store: TurboVecStore, *, compact: bool = False, embedder: Any | None = None
    ) -> None:
        self._store = store
        self._compact = bool(compact)
        self._embedder = embedder

    @property
    def store(self) -> TurboVecStore:
        return self._store

    def metadata(self) -> dict[str, Any]:
        return self._store.metadata()

    async def search(
        self,
        session_id: uuid.UUID,
        query_embedding: list[float],
        top_k: int,
        db: Any,
        chunk_types: tuple[str, ...],
        *,
        embedding_model: str | None = None,
    ) -> list[tuple[Any, float]]:
        """Return canonical chunk rows ranked by turbovec, scoped by SQL.

        The allowlist is derived from ``context_chunks`` (session + chunk
        type + non-NULL embedding), so ACL/retention/session rules stay
        PostgreSQL-owned. No text or metadata is read from the index.
        """
        if int(self.metadata().get("chunk_count") or 0) == 0 and embedding_model:
            try:
                if self._compact and self._embedder is not None:
                    await self.rebuild_from_text(
                        db,
                        embedder=self._embedder,
                        embedding_model=embedding_model,
                        dimension=len(query_embedding),
                    )
                elif not self._compact:
                    await self.rebuild_from_db(
                        db, embedding_model=embedding_model, dimension=len(query_embedding)
                    )
            except Exception as error:
                _audit("rag_turbovec_bootstrap_failed", error=type(error).__name__)
        embedding_filter = "" if self._compact else " AND embedding IS NOT NULL"
        scope_rows = await db.fetch(
            """SELECT id FROM context_chunks
                WHERE session_id = $1 AND chunk_type = ANY($2::text[])"""
            + embedding_filter,
            session_id,
            list(chunk_types),
        )
        allowed = [row["id"] for row in scope_rows]
        if not allowed:
            return []
        hits = await asyncio.to_thread(
            self._store.search,
            query_embedding,
            allowed,
            top_k,
            embedding_model=embedding_model,
        )
        if not hits:
            raise TurboVecInvalidated("turbovec returned no candidates for a non-empty scope")
        ordered = [chunk_id for chunk_id, _score in hits]
        rows = await db.fetch(
            """SELECT id, session_id, agent_id, chunk_type, payload_msgpack,
                      token_count, created_at, accessed_at, document_source,
                      NULL::vector AS embedding
               FROM context_chunks
               WHERE session_id = $1 AND chunk_type = ANY($2::text[])
                 AND id = ANY($3::uuid[])""",
            session_id,
            list(chunk_types),
            ordered,
        )
        by_id = {row["id"]: row for row in rows}
        missing = [chunk_id for chunk_id in ordered if chunk_id not in by_id]
        if missing:
            _audit("rag_turbovec_stale_ids", session_id=session_id, count=len(missing))
            try:
                await asyncio.to_thread(self._store.remove, missing)
            except Exception as error:  # best-effort cache repair, never fatal
                logger.debug("turbovec stale-id cleanup skipped: %s", error)
        results: list[tuple[Any, float]] = []
        for chunk_id, score in hits:
            row = by_id.get(chunk_id)
            if row is not None:
                results.append((row_to_chunk(row), float(score)))
        if not results:
            raise TurboVecInvalidated("all turbovec candidates were stale; rebuild required")
        return results

    async def index_chunks(
        self,
        chunks: Sequence[Any],
        *,
        session_id: uuid.UUID,
        document_source: str,
        embedding_model: str,
        dimension: int = 1536,
    ) -> int:
        """Reconcile one document source after its PostgreSQL commit."""
        rows: list[TurboVecRow] = []
        for chunk in chunks:
            embedding = getattr(chunk, "embedding", None)
            if not embedding:
                continue
            rows.append(
                TurboVecRow(
                    chunk_id=chunk.id,
                    session_id=session_id,
                    chunk_type=getattr(chunk, "chunk_type", "document"),
                    document_source=document_source,
                    embedding=[float(value) for value in embedding],
                )
            )
        return await asyncio.to_thread(
            self._store.upsert_rows,
            rows,
            embedding_model=embedding_model,
            dimension=dimension,
            replace_source=(session_id, document_source),
        )

    async def remove_source(self, *, session_id: uuid.UUID, document_source: str | None) -> int:
        """Drop one document source's vectors (keyword-only reindex path)."""
        return await asyncio.to_thread(self._store.remove_source, session_id, document_source)

    async def rebuild_from_db(
        self,
        db: Any,
        *,
        embedding_model: str,
        dimension: int = 1536,
        session_id: uuid.UUID | None = None,
    ) -> int:
        """Rebuild the cache from canonical document rows (keyset-paged).

        Only rows whose payload metadata names ``embedding_model`` are
        included; mixed/unknown spaces are left for pgvector rather than
        compared across models. Pages are ordered by UUID so id allocation is
        deterministic.
        """

        def parse_page(page: Sequence[Any]) -> list[TurboVecRow]:
            rows: list[TurboVecRow] = []
            for row in page:
                raw = row["embedding"]
                if raw is None:
                    continue
                try:
                    import msgpack

                    payload = msgpack.unpackb(row["payload_msgpack"], raw=False)
                    metadata = payload.get("metadata") or {}
                    model = str(metadata.get("embedding_model") or "")
                except Exception:
                    continue
                if model != embedding_model:
                    continue
                try:
                    embedding = str_to_embedding(raw)
                except Exception:
                    continue
                if len(embedding) != dimension:
                    continue
                try:
                    document_source = row["document_source"]
                except Exception:
                    document_source = None
                rows.append(
                    TurboVecRow(
                        chunk_id=row["id"],
                        session_id=row["session_id"],
                        chunk_type=row["chunk_type"],
                        document_source=document_source,
                        embedding=embedding,
                    )
                )
            return rows

        await asyncio.to_thread(
            self._store.rebuild_begin,
            embedding_model=embedding_model,
            dimension=dimension,
        )
        total = 0
        last: uuid.UUID | None = None
        try:
            while True:
                page = await db.fetch(
                    """SELECT id, session_id, chunk_type, document_source,
                              embedding, payload_msgpack
                       FROM context_chunks
                       WHERE chunk_type = 'document' AND embedding IS NOT NULL
                         AND ($2::uuid IS NULL OR id > $2::uuid)
                         AND ($3::uuid IS NULL OR session_id = $3::uuid)
                       ORDER BY id LIMIT $1""",
                    _REBUILD_PAGE_SIZE,
                    last,
                    session_id,
                )
                if not page:
                    break
                total += await asyncio.to_thread(self._store.rebuild_add, parse_page(page))
                last = page[-1]["id"]
                if len(page) < _REBUILD_PAGE_SIZE:
                    break
        except Exception:
            await asyncio.to_thread(self._store.rebuild_abort)
            raise
        await asyncio.to_thread(self._store.rebuild_finish)
        return total

    async def rebuild_from_text(
        self,
        db: Any,
        *,
        embedder: Any,
        embedding_model: str,
        dimension: int = 1536,
        session_id: uuid.UUID | None = None,
        batch_size: int = 64,
    ) -> int:
        """Rebuild from canonical text when PostgreSQL no longer stores vectors.

        Compact storage keeps ``payload_msgpack`` text and nulls the float32
        embedding columns. The embedder is the recovery path: it re-embeds
        pages of document text and rewrites the turbovec cache. The operation
        aborts and restores the previous manifest generation on any failure.
        """
        if embedder is None:
            raise TurboVecError("text rebuild requires an embedding backend")
        import msgpack

        await asyncio.to_thread(
            self._store.rebuild_begin,
            embedding_model=embedding_model,
            dimension=dimension,
        )
        total = 0
        last: uuid.UUID | None = None
        pending_rows: list[TurboVecRow] = []
        pending_texts: list[str] = []

        async def flush() -> None:
            nonlocal total
            if not pending_texts:
                return
            embeddings = await embedder.embed_batch(list(pending_texts))
            if len(embeddings) != len(pending_rows):
                raise TurboVecError("embedder returned a different batch size during text rebuild")
            rows = [
                TurboVecRow(
                    chunk_id=row.chunk_id,
                    session_id=row.session_id,
                    chunk_type=row.chunk_type,
                    document_source=row.document_source,
                    embedding=[float(value) for value in embedding],
                )
                for row, embedding in zip(pending_rows, embeddings)
                if embedding
            ]
            if rows:
                total += await asyncio.to_thread(self._store.rebuild_add, rows)
            pending_rows.clear()
            pending_texts.clear()

        try:
            while True:
                page = await db.fetch(
                    """SELECT id, session_id, chunk_type, document_source,
                              payload_msgpack
                       FROM context_chunks
                       WHERE chunk_type = 'document'
                         AND ($2::uuid IS NULL OR id > $2::uuid)
                         AND ($3::uuid IS NULL OR session_id = $3::uuid)
                       ORDER BY id LIMIT $1""",
                    _REBUILD_PAGE_SIZE,
                    last,
                    session_id,
                )
                if not page:
                    break
                for row in page:
                    try:
                        payload = msgpack.unpackb(row["payload_msgpack"], raw=False)
                        text = payload.get("text") or ""
                    except Exception:
                        continue
                    if not str(text).strip():
                        continue
                    pending_rows.append(
                        TurboVecRow(
                            chunk_id=row["id"],
                            session_id=row["session_id"],
                            chunk_type=row["chunk_type"],
                            document_source=row["document_source"],
                            embedding=[],
                        )
                    )
                    pending_texts.append(str(text))
                    if len(pending_texts) >= batch_size:
                        await flush()
                last = page[-1]["id"]
                if len(page) < _REBUILD_PAGE_SIZE:
                    break
            await flush()
        except Exception:
            await asyncio.to_thread(self._store.rebuild_abort)
            raise
        await asyncio.to_thread(self._store.rebuild_finish)
        return total


def build_turbovec_backend(
    path: str = "",
    *,
    bit_width: int = DEFAULT_BIT_WIDTH,
    compact: bool = False,
    embedder: Any | None = None,
) -> TurboVecBackend | None:
    """Build the backend when the optional dependency is importable.

    Any unavailable dependency, invalid config, or unwritable path yields
    ``None`` (pgvector remains in use) with a log line; this function never
    makes RAG construction fail.
    """
    if not turbovec_available():
        logger.info("turbovec requested but not installed; using pgvector")
        return None
    try:
        store = TurboVecStore(resolve_index_path(path), bit_width=bit_width)
    except Exception as error:
        logger.warning("turbovec backend unavailable, using pgvector: %s", error)
        _audit("rag_turbovec_unavailable", error=type(error).__name__)
        return None
    return TurboVecBackend(store, compact=compact, embedder=embedder)


def _audit(event: str, **fields: Any) -> None:
    try:
        audit_log(event, **fields)
    except Exception:
        logger.debug("audit log unavailable for %s", event)


def _main(argv: Sequence[str] | None = None) -> int:
    """Operator entry point: rebuild the cache from PostgreSQL.

    ``python -m machina.rag.turbovec_index --model <embedding-model>``
    """
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Rebuild the turbovec RAG cache")
    parser.add_argument("--model", required=True, help="embedding model id stored in payloads")
    parser.add_argument(
        "--path", default="", help="index directory (default MACHINA_HOME/rag/turbovec)"
    )
    parser.add_argument("--bit-width", type=int, default=DEFAULT_BIT_WIDTH, choices=(2, 4))
    parser.add_argument("--dimension", type=int, default=1536)
    parser.add_argument("--session", default="", help="optional session UUID scope")
    args = parser.parse_args(argv)

    async def run() -> int:
        from machina.db.connection import Database

        backend = build_turbovec_backend(args.path, bit_width=args.bit_width)
        if backend is None:
            print("turbovec is unavailable; install the 'rag-turbovec' extra")
            return 2
        database = Database()
        try:
            await database.connect()
            session_id = uuid.UUID(args.session) if args.session else None
            count = await backend.rebuild_from_db(
                database,
                embedding_model=args.model,
                dimension=args.dimension,
                session_id=session_id,
            )
            print(json.dumps({**backend.metadata(), "rebuilt_vectors": count}, indent=2))
            return 0
        finally:
            backend.store.close()
            await database.close()

    return asyncio.run(run())


if __name__ == "__main__":  # pragma: no cover - operator entry point
    raise SystemExit(_main())
