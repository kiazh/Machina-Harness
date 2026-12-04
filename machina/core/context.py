"""Context chunks — token-efficient storage, retrieval, and prompt assembly."""

from __future__ import annotations

import base64
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import asyncpg
import msgpack

from machina.core.images import MAX_IMAGE_BYTES, MAX_IMAGES, MAX_TOTAL_IMAGE_BYTES, validate_images
from machina.core.models import ContextChunk
from machina.core.serialization import (
    embedding_to_str,
    payload_to_msgpack,
    row_to_chunk,
    str_to_embedding,
)
from machina.core.text_search import build_or_tsquery
from machina.db.lazy import LazyDb
from machina.observability.diagnostics import record_failure
from machina.observability.instrumentation import instrument, instrumented, log_event

logger = logging.getLogger(__name__)

__all__ = ["ContinuityWindow", "ContextChunk", "ContextManager", "context_manager"]

db = LazyDb()

NULL_EVENT_SEQ_ASC = 9223372036854775807
NULL_EVENT_SEQ_DESC = -9223372036854775808

# Five 255-character names can consume 5100 UTF-8 bytes; allow the bounded
# keys, media types and MessagePack headers in addition to those names.
_MAX_IMAGE_CONTEXT_BYTES = MAX_TOTAL_IMAGE_BYTES + 8192

# H04 residual (M5b): a compaction summary is stamped *behind* the preserved
# recent chunks, so the fixed-size `get_recent_context` window loses it after
# ~7 newer chunks. When the window carries no usable summary, the newest rows
# of the session's live `compression_summary` chunks are scanned (bound below)
# and only the first usable one is carried — never a collection.
_SUMMARY_RECOVERY_SCAN_LIMIT = 5
_CONTINUITY_SUMMARY_CHARS = 4_000


@dataclass(frozen=True)
class ContinuityWindow:
    """Active native user/assistant history after the compaction boundary."""

    messages: list[dict[str, str]]
    summary: str | None
    boundary_id: str | None
    compacted: bool


def _summary_payload_is_usable(chunk_type: Any, payload: Any) -> bool:
    """Whether a live row can be rendered as the reserved compaction summary.

    Mirrors ``PromptAssembler._summary_is_usable``: free-form content (not
    whitespace-only) or a checkpoint dict. The live reader applies the same
    rule so a degenerate newest row cannot mask an older usable summary.
    """
    if chunk_type != "compression_summary" or not isinstance(payload, dict):
        return False
    content = payload.get("content")
    if isinstance(content, str) and content.strip():
        return True
    return isinstance(payload.get("checkpoint"), dict)


def _document_source_for(
    chunk_type: Any, payload: dict[str, Any], current: str | None
) -> str | None:
    """Resolve a document chunk's source: explicit value wins, else the
    payload's source/metadata.source fallback. Never raises."""
    if current is not None or chunk_type != "document":
        return current
    try:
        src = payload.get("source")
        if isinstance(src, str) and src:
            return src
        meta = payload.get("metadata")
        if isinstance(meta, dict):
            msrc = meta.get("source")
            if isinstance(msrc, str) and msrc:
                return msrc
    except Exception:
        return None
    return None


def _is_missing_image_relation(exc: BaseException) -> bool:
    """Detect a missing session_image_context table (unmigrated database).

    Reads degrade to no images and writes fall back to plain chunk inserts
    so a pending runtime migration never loses prompts or kills turns.
    The relation name is matched so an unrelated missing table stays loud.
    """
    if isinstance(exc, asyncpg.UndefinedTableError):
        return "session_image_context" in str(exc)
    return getattr(exc, "sqlstate", None) == "42P01" and "session_image_context" in str(exc)


# Sessions whose full legacy scan found no images while the cache table
# exists. Consulted only on a cache miss; any image-bearing write through
# add_chunk/add_chunks_batch creates a cache row (checked first) and discards
# the mark, so marks can never suppress newly arrived images. Dead sessions
# leave harmless small entries until process exit.
_NO_LEGACY_IMAGES: set[tuple[uuid.UUID, str]] = set()

# Bound the per-turn legacy scan: one DB round trip per candidate row.
_LEGACY_SCAN_ROW_LIMIT = 50


_ADD_CHUNK_SQL = """
    INSERT INTO context_chunks (session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, document_source)
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
    RETURNING id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source
    """

_ADD_CHUNK_WITH_IMAGES_SQL = """
    WITH inserted AS (
        INSERT INTO context_chunks (session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, document_source)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source
    ), latest_images AS (
        INSERT INTO session_image_context (session_id, agent_id, images_msgpack)
        SELECT session_id, agent_id, $9::bytea FROM inserted
        ON CONFLICT (session_id, agent_id) DO UPDATE
        SET images_msgpack=EXCLUDED.images_msgpack, updated_at=now()
    )
    SELECT * FROM inserted
    """

_ADD_CHUNKS_BATCH_SQL = """
    INSERT INTO context_chunks (id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, document_source, event_seq)
    SELECT * FROM UNNEST($1::uuid[], $2::uuid[], $3::text[], $4::text[], $5::bytea[], $6::int[], $7::text[]::vector[], $8::text[], $9::text[], $10::bigint[])
    ON CONFLICT (id) DO NOTHING
    RETURNING id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source
    """

_ADD_CHUNKS_BATCH_WITH_IMAGES_SQL = """
    WITH inserted AS (
        INSERT INTO context_chunks (id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, document_source, event_seq)
        SELECT * FROM UNNEST($1::uuid[], $2::uuid[], $3::text[], $4::text[], $5::bytea[], $6::int[], $7::text[]::vector[], $8::text[], $9::text[], $10::bigint[])
        ON CONFLICT (id) DO NOTHING
        RETURNING id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source
    ), latest_images AS (
        INSERT INTO session_image_context (session_id, agent_id, images_msgpack)
        SELECT * FROM UNNEST($11::uuid[], $12::text[], $13::bytea[]) WHERE TRUE
        ON CONFLICT (session_id, agent_id) DO UPDATE
        SET images_msgpack=EXCLUDED.images_msgpack, updated_at=now()
    )
    SELECT * FROM inserted
    """

_SEED_LATEST_IMAGES_SQL = """
    INSERT INTO session_image_context (session_id, agent_id, images_msgpack)
    VALUES ($1, $2, $3::bytea)
    ON CONFLICT (session_id, agent_id) DO NOTHING
    """


def _image_context_for(chunk_type: str, payload: dict[str, Any]) -> bytes | None:
    if chunk_type not in ("user", "user_message") or not payload.get("images"):
        return None
    images = validate_images(payload["images"])
    # Store decoded bytes so the durable latest-only context does not retain
    # the base64 expansion. The metadata allowance is bounded separately.
    encoded = msgpack.packb(
        [{**image, "data": base64.b64decode(image["data"], validate=True)} for image in images],
        use_bin_type=True,
    )
    if len(encoded) > _MAX_IMAGE_CONTEXT_BYTES:
        raise ValueError("image context exceeds storage limit")
    return encoded


def _search_text_for(payload: dict[str, Any]) -> str | None:
    """Derive full-text-search content from a chunk payload.

    Without this, only RAG documents had ``search_text`` set, so BM25/FTS in
    hybrid search never matched ordinary conversation or tool chunks.
    """
    parts: list[str] = []
    for key in ("content", "text", "tool", "result_preview", "result", "message", "prompt"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            parts.append(value)
    args = payload.get("args")
    if isinstance(args, dict):
        parts.extend(str(v) for v in args.values() if v is not None)
    text = _pg_safe_text(" ".join(parts)).strip()
    return text[:20000] or None


# Postgres text/tsvector columns reject the NUL byte (U+0000) outright and
# choke FTS on other C0 control characters. Tool output can contain raw bytes
# (binary/ffmpeg logs, hex dumps), so sanitize any text bound for a text column
# or the whole turn fails with CharacterNotInRepertoireError on every flush.
_PG_ILLEGAL = {cp: None for cp in range(0x00, 0x20) if cp not in (0x09, 0x0A, 0x0D)}


def _pg_safe_text(value: str) -> str:
    """Strip characters Postgres text/tsvector columns cannot store."""
    if not value:
        return value
    # Fast path: only rewrite when an illegal control char is actually present
    # (NUL or a C0 control other than tab/newline/CR).
    if not any(ord(ch) < 0x20 and ch not in "\t\n\r" for ch in value):
        return value
    return value.translate(_PG_ILLEGAL)


def _archive_created_at(row: asyncpg.Record) -> datetime | None:
    """Preserve captured NULL times while retaining the legacy archive fallback."""
    if row.get("original_order_known"):
        return row.get("original_created_at")
    return row.get("original_created_at") or row["archived_at"]


class ContextManager:
    """CRUD for context chunks stored as MessagePack with batch insert support."""

    def __init__(self) -> None:
        pass

    async def add_chunk(
        self,
        session_id: uuid.UUID,
        agent_id: str,
        chunk_type: str,
        payload: dict[str, Any],
        token_count: int = 0,
        embedding: list[float] | None = None,
        document_source: str | None = None,
        *,
        connection: asyncpg.Connection | None = None,
    ) -> ContextChunk:
        """Add a context chunk."""
        with instrument(
            "context",
            "add_chunk",
            chunk_type=str(chunk_type),
            session_id=str(session_id),
            agent_id=str(agent_id),
            token_count=token_count,
        ) as span:
            payload_msgpack = payload_to_msgpack(payload)
            span.note(payload_bytes=len(payload_msgpack))
            embedding_str = None
            if embedding is not None:
                embedding_str = embedding_to_str(embedding)
            document_source = _document_source_for(chunk_type, payload, document_source)
            query = _ADD_CHUNK_SQL
            base_args = (
                session_id,
                agent_id,
                chunk_type,
                payload_msgpack,
                token_count,
                embedding_str,
                _search_text_for(payload),
                document_source,
            )
            image_context = _image_context_for(chunk_type, payload)
            if image_context is None:
                row = await (connection if connection is not None else db).fetchrow(
                    query, *base_args
                )
                chunk = self._row_to_chunk(row)
                span.note(chunk_id=str(chunk.id))
                return chunk
            _NO_LEGACY_IMAGES.discard((session_id, agent_id))
            try:
                row = await db.fetchrow(_ADD_CHUNK_WITH_IMAGES_SQL, *base_args, image_context)
            except Exception as exc:
                if not _is_missing_image_relation(exc):
                    raise
                logger.warning(
                    "session_image_context missing for session %s agent %s; "
                    "stored chunk payload intact without image-cache update",
                    session_id,
                    agent_id,
                    exc_info=True,
                )
                row = await db.fetchrow(query, *base_args)
            chunk = self._row_to_chunk(row)
            span.note(chunk_id=str(chunk.id))
            return chunk

    @instrumented("context", "add_chunks_batch")
    async def add_chunks_batch(
        self,
        chunks: list[dict[str, Any]],
        *,
        connection: asyncpg.Connection | None = None,
    ) -> list[ContextChunk]:
        """Insert multiple context chunks in a single batch operation.

        Each dict in *chunks* must have keys: session_id, agent_id, chunk_type, payload.
        Optional keys: token_count, embedding, document_source.

        This is significantly faster than calling add_chunk() in a loop because
        it uses a single execute with UNNEST + RETURNING instead of N individual INSERTs.
        """
        if not chunks:
            log_event("context.batch.empty", level="debug")
            return []
        writer = connection if connection is not None else db

        chunk_types = sorted({str(c.get("chunk_type")) for c in chunks})
        log_event(
            "context.batch.start",
            level="debug",
            count=len(chunks),
            chunk_types=chunk_types,
            session_count=len({str(c.get("session_id")) for c in chunks}),
            token_count=sum(int(c.get("token_count") or 0) for c in chunks),
        )

        # Prepare columns for the single UNNEST execute
        records = []
        image_updates: dict[tuple[uuid.UUID, str], bytes] = {}
        for c in chunks:
            image_context = _image_context_for(c["chunk_type"], c["payload"])
            if image_context is not None:
                image_updates[(c["session_id"], c["agent_id"])] = image_context
            payload_msgpack = payload_to_msgpack(c["payload"])
            embedding_str = None
            if c.get("embedding") is not None:
                embedding_str = embedding_to_str(c["embedding"])
            doc_src = _document_source_for(
                c.get("chunk_type"), c.get("payload") or {}, c.get("document_source")
            )
            records.append(
                (
                    c["session_id"],
                    c["agent_id"],
                    c["chunk_type"],
                    payload_msgpack,
                    c.get("token_count", 0),
                    embedding_str,
                    _search_text_for(c["payload"]),
                    doc_src,
                )
            )

        # Assign ids client-side so the batch insert can be a single
        # UNNEST execute *and* we can still fetch back exactly the rows we
        # inserted. Selecting by session_id with a LIMIT would also match
        # pre-existing rows in that session (created_at is identical for every
        # row written in one transaction, so the ordering is nondeterministic).
        #
        # HELD-55: assign a durable event ordinal in the caller's original event
        # order. The whole batch shares one transaction created_at, so without
        # this the retrieval tie-break falls through to the random UUID and a
        # batch's user/tool/assistant events replay out of order. Sequence
        # values are allocated in one round-trip and sorted ascending so the
        # i-th chunk gets the i-th ordinal regardless of nextval call order.
        seq_rows = await writer.fetch(
            "SELECT nextval('context_chunks_event_seq') AS v FROM generate_series(1, $1::int)",
            len(records),
        )
        ordinals = sorted(int(r["v"]) for r in seq_rows)
        # C1: a caller may pre-assign the event id (retries must reuse the same
        # identity). Fall back to a fresh id only when no id was supplied.
        chunk_ids: list[uuid.UUID] = []
        for c in chunks:
            supplied = c.get("id")
            if supplied is None:
                chunk_ids.append(uuid.uuid4())
            elif isinstance(supplied, uuid.UUID):
                chunk_ids.append(supplied)
            else:
                chunk_ids.append(uuid.UUID(str(supplied)))
        records_with_ids = [
            (cid, *rec, ordinal)
            for cid, rec, ordinal in zip(chunk_ids, records, ordinals, strict=True)
        ]

        # Use a single execute with RETURNING to insert all rows and get them
        # back in one round-trip, avoiding the executemany + extra fetch.
        query = _ADD_CHUNKS_BATCH_SQL
        base_args = (
            [r[0] for r in records_with_ids],
            [r[1] for r in records_with_ids],
            [r[2] for r in records_with_ids],
            [r[3] for r in records_with_ids],
            [r[4] for r in records_with_ids],
            [r[5] for r in records_with_ids],
            [r[6] for r in records_with_ids],
            [r[7] for r in records_with_ids],
            [r[8] for r in records_with_ids],
            [r[9] for r in records_with_ids],
        )
        if not image_updates:
            rows = await writer.fetch(query, *base_args)
        else:
            for key in image_updates:
                _NO_LEGACY_IMAGES.discard(key)
            try:
                rows = await writer.fetch(
                    _ADD_CHUNKS_BATCH_WITH_IMAGES_SQL,
                    *base_args,
                    [key[0] for key in image_updates],
                    [key[1] for key in image_updates],
                    list(image_updates.values()),
                )
            except Exception as exc:
                if not _is_missing_image_relation(exc):
                    raise
                logger.warning(
                    "session_image_context missing; stored batch payloads intact without image-cache update",
                    exc_info=True,
                )
                rows = await writer.fetch(query, *base_args)
        # C1: ON CONFLICT (id) DO NOTHING makes a retried batch a no-op for ids
        # that are already persisted, so RETURNING reports only the newly
        # inserted rows. Fetch the missing rows by id and verify the session
        # binding before treating them as this batch's records: an id that
        # belongs to another session must never be mistaken for our insert.
        by_id = {row["id"]: row for row in rows}
        missing = [cid for cid in chunk_ids if cid not in by_id]
        if missing:
            persisted = await writer.fetch(
                "SELECT id, session_id, agent_id, chunk_type, payload_msgpack, token_count, "
                "embedding, created_at, accessed_at, document_source "
                "FROM context_chunks WHERE id = ANY($1::uuid[])",
                missing,
            )
            expected_sessions = {cid: rec[0] for cid, rec in zip(chunk_ids, records, strict=True)}
            for row in persisted:
                if row["session_id"] != expected_sessions[row["id"]]:
                    raise RuntimeError(
                        "context chunk id collision: the existing row belongs to another session"
                    )
                by_id[row["id"]] = row
        # Callers retry by identity; return the rows in the caller's original
        # event order (newly inserted and previously persisted alike).
        ordered = [by_id[cid] for cid in chunk_ids if cid in by_id]
        log_event(
            "context.batch.finish",
            level="debug",
            count=len(chunks),
            returned=len(ordered),
            inserted=len(rows),
            verified_existing=len(missing),
        )
        return [self._row_to_chunk(r) for r in ordered]

    async def get_latest_images(self, session_id: uuid.UUID, agent_id: str) -> list[dict[str, str]]:
        """Retrieve the latest image-bearing user turn independently of compaction.

        A missing session_image_context table (pending runtime migration)
        falls back to a legacy chunk scan rather than failing the turn. A
        corrupt cache row is quarantined (deleted) and likewise falls back
        to legacy chunks, so one bad row cannot fail every turn.
        """
        try:
            row = await db.fetchrow(
                "SELECT images_msgpack FROM session_image_context WHERE session_id=$1 AND agent_id=$2",
                session_id,
                agent_id,
            )
        except Exception as exc:
            if not _is_missing_image_relation(exc):
                raise
            logger.warning(
                "session_image_context missing for session %s agent %s; "
                "stored chunk payloads intact, serving legacy images unseeded",
                session_id,
                agent_id,
                exc_info=True,
            )
            return await self._get_legacy_images_and_seed(
                session_id, agent_id, allow_negative_mark=False
            )
        if row is None:
            if (session_id, agent_id) in _NO_LEGACY_IMAGES:
                return []
            return await self._get_legacy_images_and_seed(session_id, agent_id)
        try:
            return self._decode_image_context(row["images_msgpack"])
        except Exception:
            logger.error(
                "corrupt session_image_context row for session %s agent %s; "
                "quarantining row and falling back to legacy chunks",
                session_id,
                agent_id,
                exc_info=True,
            )
            try:
                await db.execute(
                    "DELETE FROM session_image_context WHERE session_id=$1 AND agent_id=$2",
                    session_id,
                    agent_id,
                )
            except Exception as cleanup_exc:
                if not _is_missing_image_relation(cleanup_exc):
                    logger.warning(
                        "corrupt image-cache row could not be quarantined for session %s agent %s",
                        session_id,
                        agent_id,
                        exc_info=True,
                    )
            return await self._get_legacy_images_and_seed(session_id, agent_id)

    @staticmethod
    def _decode_image_context(raw: bytes) -> list[dict[str, str]]:
        if len(raw) > _MAX_IMAGE_CONTEXT_BYTES:
            raise ValueError("saved image context exceeds storage limit")
        images = msgpack.unpackb(
            raw,
            raw=False,
            max_bin_len=MAX_IMAGE_BYTES,
            max_array_len=MAX_IMAGES,
            max_map_len=3,
            max_str_len=1024,
        )
        if not isinstance(images, list):
            raise ValueError("saved image context is invalid")
        try:
            encoded = [
                {**image, "data": base64.b64encode(image["data"]).decode("ascii")}
                for image in images
            ]
        except (KeyError, TypeError) as exc:
            raise ValueError("saved image context is invalid") from exc
        return validate_images(encoded)

    async def _get_legacy_images_and_seed(
        self, session_id: uuid.UUID, agent_id: str, *, allow_negative_mark: bool = True
    ) -> list[dict[str, str]]:
        """Read older image-bearing turns and seed the durable cache.

        The recovered bytes are written back with DO NOTHING semantics so a
        later compaction that removes the source chunks cannot lose them, and
        a concurrent newer write is never clobbered. Seeding is best-effort:
        the recovered images are returned even if the seed write fails.
        When the table exists and the scan exhausts with no images, the
        session/agent pair is marked so later turns skip the repeat scan;
        any image-bearing write clears the mark (and a fresh cache row always
        takes precedence over it).
        """
        images = await self._get_legacy_images(session_id, agent_id)
        if not images:
            if allow_negative_mark:
                _NO_LEGACY_IMAGES.add((session_id, agent_id))
            return images
        _NO_LEGACY_IMAGES.discard((session_id, agent_id))
        try:
            packed = _image_context_for("user_message", {"images": images})
        except ValueError:
            logger.warning(
                "legacy images (%d image(s)) exceed cache bound for session %s agent %s; "
                "serving without seeding, compaction may lose them",
                len(images),
                session_id,
                agent_id,
            )
            return images
        try:
            await db.execute(_SEED_LATEST_IMAGES_SQL, session_id, agent_id, packed)
        except Exception as exc:
            if _is_missing_image_relation(exc):
                logger.warning(
                    "session_image_context missing for session %s agent %s; "
                    "serving legacy images unseeded",
                    session_id,
                    agent_id,
                    exc_info=True,
                )
            else:
                logger.warning(
                    "latest-image seed write failed for session %s agent %s; "
                    "serving recovered images",
                    session_id,
                    agent_id,
                    exc_info=True,
                )
        return images

    async def _get_legacy_images(
        self, session_id: uuid.UUID, agent_id: str
    ) -> list[dict[str, str]]:
        """Read older image-bearing turns when the latest-image cache is empty.

        Filter on the MessagePack 'images' key to avoid fetching text-only
        history. Inspect one bounded payload at a time and retain session and
        agent isolation. New writes always use the durable cache above.
        The scan is capped: corrupt rows are skipped (newest valid wins) and
        exhaustion returns no images rather than looping forever. NULL
        timestamps use the same epoch floor as the other readers so the
        keyset cursor always advances.
        """
        before = None
        for _ in range(_LEGACY_SCAN_ROW_LIMIT):
            row = await db.fetchrow(
                """SELECT id, created_at, payload_msgpack FROM context_chunks
                   WHERE session_id=$1 AND agent_id=$2
                     AND chunk_type IN ('user', 'user_message')
                     AND octet_length(payload_msgpack) <= $3
                     AND position($4::bytea IN payload_msgpack) > 0
                     AND ($6::uuid IS NULL OR (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz), id)
                               < (COALESCE($5::timestamptz, '0001-01-01 00:00:00+00'::timestamptz), $6::uuid))
                   ORDER BY COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz) DESC,
                            id DESC LIMIT 1""",
                session_id,
                agent_id,
                MAX_TOTAL_IMAGE_BYTES * 2,
                # b"\xa6images" is the MessagePack fixstr encoding of the
                # 'images' key: pre-filters text-only rows. The size cap is 2x
                # the image budget to admit base64 expansion in old payloads.
                b"\xa6images",
                before[0] if before else None,
                before[1] if before else None,
            )
            if row is None:
                return []
            try:
                payload = msgpack.unpackb(
                    row["payload_msgpack"],
                    raw=False,
                    max_str_len=MAX_TOTAL_IMAGE_BYTES * 2,
                    max_bin_len=MAX_IMAGE_BYTES,
                    max_array_len=MAX_IMAGES,
                    max_map_len=1024,
                )
                if isinstance(payload, dict) and payload.get("images"):
                    return validate_images(payload["images"])
            except Exception:
                logger.warning(
                    "skipping corrupt legacy chunk %s during image recovery",
                    row["id"],
                    exc_info=True,
                )
            before = (row["created_at"], row["id"])
        logger.warning(
            "legacy image scan exhausted %d rows without images for session %s agent %s; stopping",
            _LEGACY_SCAN_ROW_LIMIT,
            session_id,
            agent_id,
        )
        return []

    async def get_chunks(
        self,
        session_id: uuid.UUID,
        chunk_type: str | None = None,
        limit: int = 50,
        offset: int = 0,
        *,
        include_embedding: bool = True,
    ) -> list[ContextChunk]:
        """Get context chunks for a session, newest first.

        Deterministic tie order (created_at DESC, event_seq DESC, id DESC) so a
        batch written in one transaction (identical created_at) still replays in
        original event order; the random UUID is only the final fallback.
        ``include_embedding=False`` is for preview/history readers that never
        consume vectors.
        """
        embedding_column = "embedding" if include_embedding else "NULL::vector AS embedding"
        if chunk_type:
            rows = await db.fetch(
                f"""
                SELECT id, session_id, agent_id, chunk_type, payload_msgpack, token_count, {embedding_column}, created_at, accessed_at, document_source
                FROM context_chunks
                WHERE session_id = $1 AND chunk_type = $2
                ORDER BY created_at DESC, event_seq DESC NULLS LAST, id DESC
                LIMIT $3 OFFSET $4
                """,  # nosec B608 # fixed column expression; values are bound
                session_id,
                chunk_type,
                limit,
                offset,
            )
        else:
            rows = await db.fetch(
                f"""
                SELECT id, session_id, agent_id, chunk_type, payload_msgpack, token_count, {embedding_column}, created_at, accessed_at, document_source
                FROM context_chunks
                WHERE session_id = $1
                ORDER BY created_at DESC, event_seq DESC NULLS LAST, id DESC
                LIMIT $2 OFFSET $3
                """,  # nosec B608 # fixed column expression; values are bound
                session_id,
                limit,
                offset,
            )
        return [self._row_to_chunk(r) for r in rows]

    async def get_chunks_before(
        self,
        session_id: uuid.UUID,
        *,
        limit: int = 500,
        before_time=None,
        before_id: uuid.UUID | None = None,
        before_seq: int | None = None,
        chunk_type: str | None = None,
        exclude_chunk_type: str | None = None,
    ) -> list[ContextChunk]:
        """Keyset page: rows strictly older than the ``(time, event_seq, id)`` cursor.

        ``chunk_type`` selects one type; ``exclude_chunk_type`` excludes one
        type (used to keep indexed documents out of conversational
        compaction without loading their payloads and embeddings). The two are
        mutually exclusive.

        Cursor-based pagination is stable under concurrent inserts/deletes:
        new rows sort before the cursor and never duplicate into later pages;
        deleted rows are simply absent. NULL created_at sorts with the epoch
        floor, matching the eviction index. The order includes ``event_seq``
        (HELD-55) so a same-``created_at`` batch pages in event order instead
        of falling back to the random UUID; ``COALESCE(event_seq, <bigint
        min>)`` reproduces ``NULLS LAST`` under DESC. A None ``before_seq``
        keeps the legacy 2-key predicate (no reinterpretation of a stored
        cursor), and the caller advances the ordinal from the last row.
        """
        if chunk_type and exclude_chunk_type:
            raise ValueError("chunk_type and exclude_chunk_type are mutually exclusive")
        if chunk_type:
            rows = await db.fetch(
                """
                SELECT id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source, event_seq
                FROM context_chunks
                WHERE session_id = $1 AND chunk_type = $2
                  AND ($4::uuid IS NULL OR (
                        CASE WHEN $6::bigint IS NULL
                          THEN (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz), id)
                               < (COALESCE($3::timestamptz, '0001-01-01 00:00:00+00'::timestamptz), $4::uuid)
                          ELSE (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz),
                                COALESCE(event_seq, -9223372036854775808), id)
                               < (COALESCE($3::timestamptz, '0001-01-01 00:00:00+00'::timestamptz),
                                  $6::bigint, $4::uuid)
                        END))
                ORDER BY COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz) DESC,
                         COALESCE(event_seq, -9223372036854775808) DESC, id DESC
                LIMIT $5
                """,
                session_id,
                chunk_type,
                before_time,
                before_id,
                limit,
                before_seq,
            )
        else:
            # Keep the default query plan free of a no-op predicate; documents
            # are excluded only when the caller asks for it.
            exclude_clause = " AND chunk_type <> $6" if exclude_chunk_type else ""
            exclude_params: tuple[Any, ...] = (exclude_chunk_type,) if exclude_chunk_type else ()
            rows = await db.fetch(
                f"""
                SELECT id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source, event_seq
                FROM context_chunks
                WHERE session_id = $1{exclude_clause}
                  AND ($3::uuid IS NULL OR (
                        CASE WHEN $5::bigint IS NULL
                          THEN (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz), id)
                               < (COALESCE($2::timestamptz, '0001-01-01 00:00:00+00'::timestamptz), $3::uuid)
                          ELSE (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz),
                                COALESCE(event_seq, -9223372036854775808), id)
                               < (COALESCE($2::timestamptz, '0001-01-01 00:00:00+00'::timestamptz),
                                  $5::bigint, $3::uuid)
                        END))
                ORDER BY COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz) DESC,
                         COALESCE(event_seq, -9223372036854775808) DESC, id DESC
                LIMIT $4
                """,  # nosec B608 # fixed clause; values are bound
                session_id,
                before_time,
                before_id,
                limit,
                before_seq,
                *exclude_params,
            )
        return [self._row_to_chunk(r) for r in rows]

    async def get_chunks_since(
        self,
        session_id: uuid.UUID,
        *,
        since_time=None,
        since_id: uuid.UUID | None = None,
        since_seq: int | None = None,
        limit: int = 200,
    ) -> list[ContextChunk]:
        """Chunks strictly newer than the consolidation cursor.

        The cursor is a prefix of the ``(created_at, event_seq NULLS LAST, id)``
        order, so the predicate must use that same 3-key (HELD-55 F1): a
        same-``created_at`` batch straddling the page ``LIMIT`` would otherwise
        be permanently skipped by a ``(created_at, id)`` predicate whose id-max
        can exceed unprocessed ids. ``COALESCE(event_seq, <bigint max>)``
        reproduces ``NULLS LAST`` in both the ORDER BY and the predicate.
        ``since_seq`` is None for a legacy 2-key cursor: that path keeps the old
        ``(created_at, id)`` predicate (no reinterpretation of a stored range),
        and the next checkpoint carries the ordinal.
        """
        rows = await db.fetch(
            """
            SELECT id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, created_at, accessed_at, document_source, event_seq
            FROM context_chunks
            WHERE session_id = $1
              AND ($3::uuid IS NULL OR (
                    CASE WHEN $5::bigint IS NULL
                      THEN (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz), id)
                           > (COALESCE($2::timestamptz, '0001-01-01 00:00:00+00'::timestamptz), $3::uuid)
                      ELSE (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz),
                            COALESCE(event_seq, 9223372036854775807), id)
                           > (COALESCE($2::timestamptz, '0001-01-01 00:00:00+00'::timestamptz),
                              $5::bigint, $3::uuid)
                    END))
            ORDER BY COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz) ASC,
                     COALESCE(event_seq, 9223372036854775807) ASC, id ASC
            LIMIT $4
            """,
            session_id,
            since_time,
            since_id,
            limit,
            since_seq,
        )
        return [self._row_to_chunk(r) for r in rows]

    async def get_transcript_chunks(
        self,
        session_id: uuid.UUID,
        *,
        limit: int | None = None,
        include_embedding: bool = True,
    ) -> list[ContextChunk]:
        """Read the retained transcript, newest first, including archived originals.

        One statement provides a consistent snapshot during compaction. Prefer
        the earliest archived original over compacted copies of an ID; reading history
        never resurrects context or changes the model's active prompt budget.

        ``include_embedding=False`` avoids transferring 1536-dimensional
        vectors for readers that only need transcript text (resume/export).
        ``limit`` is applied after archive dedupe, so the newest visible rows
        are returned without materializing the full transcript.
        """
        embedding_column = "embedding" if include_embedding else "NULL::vector AS embedding"
        limit_sql = " LIMIT $2" if limit is not None else ""
        params: tuple[Any, ...] = (session_id, limit) if limit is not None else (session_id,)
        rows = await db.fetch(
            f"""
            WITH transcript AS (
                SELECT id, session_id, agent_id, chunk_type, payload_msgpack,
                       token_count, {embedding_column}, created_at, accessed_at, event_seq,
                       1 AS source_priority, created_at AS saved_at, id AS source_id
                FROM context_chunks WHERE session_id = $1
                  AND chunk_type IN ('user_message', 'assistant_message', 'tool_call', 'compression_summary')
                UNION ALL
                SELECT chunk_id, session_id, COALESCE(agent_id, 'harness'), chunk_type,
                       payload_msgpack, token_count, {embedding_column},
                       CASE WHEN original_order_known THEN original_created_at
                            ELSE COALESCE(original_created_at, archived_at) END,
                       NULL::timestamptz, original_event_seq,
                       0, archived_at, id
                FROM context_archive WHERE session_id = $1
                  AND chunk_type IN ('user_message', 'assistant_message', 'tool_call', 'compression_summary')
            ), deduplicated AS (
                SELECT DISTINCT ON (id) * FROM transcript
                ORDER BY id, source_priority, saved_at ASC NULLS LAST, source_id ASC
            )
            SELECT * FROM deduplicated
            ORDER BY created_at DESC NULLS LAST, event_seq DESC NULLS LAST, id DESC{limit_sql}
            """,  # nosec B608 # Fixed column/limit fragments only; values are bound.
            *params,
        )
        return [self._row_to_chunk(row) for row in rows]

    async def get_all_chunks(
        self, session_id: uuid.UUID, *, include_documents: bool = True
    ) -> list[ContextChunk]:
        """Fetch every active chunk for *session_id* (newest first).

        ``include_documents=False`` excludes indexed document rows at the SQL
        boundary; conversational compaction never touches them, and loading
        their payloads/embeddings just to filter them in Python is wasteful.

        Keyset snapshot (5.7): pages by the (created_at, event_seq, id) cursor
        (HELD-55; a same-created_at batch pages in event order rather than
        falling back to the random UUID), dedupes by id, and returns exactly
        the validated input snapshot. Callers replace only these IDs, so
        concurrent inserts survive and competing compression cannot insert a
        stale summary twice for the same rows without detection (id-set
        comparison at the caller).
        """
        all_chunks: list[ContextChunk] = []
        seen: set[uuid.UUID] = set()
        before_time = None
        before_id: uuid.UUID | None = None
        before_seq: int | None = None
        while True:
            cursor_kwargs: dict = {
                "limit": 500,
                "before_time": before_time,
                "before_id": before_id,
            }
            if not include_documents:
                cursor_kwargs["exclude_chunk_type"] = "document"
            if before_seq is not None:
                cursor_kwargs["before_seq"] = before_seq
            page = await self.get_chunks_before(session_id, **cursor_kwargs)
            if not page:
                break
            fresh = [c for c in page if c.id not in seen]
            # Duplicate/missing-page detection: a page made only of seen ids
            # signals churn; stop rather than looping forever.
            if not fresh:
                break
            for c in fresh:
                seen.add(c.id)
            all_chunks.extend(fresh)
            if len(page) < 500:
                break
            last = page[-1]
            before_time = last.created_at
            before_id = last.id
            before_seq = last.event_seq if last.event_seq is not None else NULL_EVENT_SEQ_DESC
        return all_chunks

    async def get_continuity_history(
        self,
        session_id: uuid.UUID,
        *,
        context_budget: int,
        boundary_id: str | None = None,
        summary: str | None = None,
    ) -> ContinuityWindow:
        """Load the append-only active history for a native message pipeline.

        The active start is anchored at the persisted compaction boundary, so
        the prefix remains append-only between compactions (the provider KV
        cache sees stable token positions). When the high watermark is crossed,
        retain a clean user-aligned tail at the low watermark and return the
        evicted slice summarized. The caller persists the new boundary and
        summary atomically in session state.
        """
        boundary_time = None
        if boundary_id is not None:
            boundary_row = await db.fetchrow(
                """
                SELECT created_at FROM context_chunks
                WHERE session_id = $1 AND id = $2::uuid
                """,
                session_id,
                boundary_id,
            )
            if boundary_row is not None:
                boundary_time = boundary_row["created_at"]
        # Once a boundary exists, the SQL scan starts at that timestamp so a
        # long transcript does not re-read every historical user/assistant row
        # on each turn. Python still checks the exact boundary id below, which
        # also handles same-timestamp batches.
        rows = await db.fetch(
            """
            SELECT id, payload_msgpack, chunk_type, token_count
            FROM context_chunks
            WHERE session_id = $1
              AND chunk_type IN ('user', 'user_message', 'assistant', 'assistant_message')
              AND (
                    $2::timestamptz IS NULL
                    OR COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz)
                       >= COALESCE($2::timestamptz, '0001-01-01 00:00:00+00'::timestamptz)
                  )
            ORDER BY created_at ASC, event_seq ASC NULLS LAST, id ASC
            """,
            session_id,
            boundary_time,
        )
        all_active: list[dict[str, Any]] = []
        boundary_index: int | None = None
        for row in rows:
            payload = msgpack.unpackb(row["payload_msgpack"], raw=False)
            content = payload.get("content") if isinstance(payload, dict) else None
            if not isinstance(content, str) or not content.strip():
                continue
            entry = {
                "id": str(row["id"]),
                "role": ("user" if row["chunk_type"] in ("user", "user_message") else "assistant"),
                "content": content,
                "tokens": max(1, int(row["token_count"] or 0)),
            }
            if boundary_id is not None and entry["id"] == str(boundary_id):
                boundary_index = len(all_active)
            all_active.append(entry)
        # Boundary rows are included, so the next turn starts on the same
        # user turn that anchored the retained tail. A boundary removed by an
        # older compressor cannot make history disappear; fall back to the
        # durable transcript and let this turn establish a fresh anchor.
        dangling = boundary_id is not None and boundary_index is None
        active = all_active
        if boundary_id is not None and boundary_index is not None:
            active = all_active[boundary_index:]

        high_tokens = max(1, min(8000, int(context_budget) // 3))
        low_tokens = max(1, min(4000, int(context_budget) // 6))
        total_tokens = sum(row["tokens"] for row in active)
        compacted = total_tokens > high_tokens or len(active) > 50
        evicted: list[dict[str, Any]] = []
        retained = active
        if compacted:
            evicted, retained = self._split_continuity(active, low_tokens, 25)
        if not retained:
            return ContinuityWindow(
                messages=[{"role": row["role"], "content": row["content"]} for row in active],
                summary=summary,
                # A dangling anchor is retired instead of re-emitted, matching
                # the fresh-anchor fallback below.
                boundary_id=None if dangling else boundary_id,
                compacted=False,
            )
        # A boundary that no longer exists in the transcript must not be
        # re-persisted: without this, the next turn repeats the full scan
        # (boundary_time stays None) and re-anchors the same dead id.
        new_boundary = (
            retained[0]["id"] if (compacted and evicted) or (dangling and retained) else boundary_id
        )
        new_summary = summary
        if evicted:
            new_summary = self._fold_continuity_summary(summary, evicted)
        return ContinuityWindow(
            messages=[{"role": row["role"], "content": row["content"]} for row in retained],
            summary=new_summary,
            boundary_id=new_boundary,
            compacted=bool(evicted),
        )

    @staticmethod
    def _split_continuity(
        messages: list[dict[str, Any]], target_tokens: int, target_messages: int
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Retain the newest clean user-aligned tail at the low watermark."""
        retained: list[dict[str, Any]] = []
        total = 0
        for row in reversed(messages):
            exceeded = total + row["tokens"] > target_tokens or len(retained) >= target_messages
            # ``retained[-1]`` is the oldest retained turn while walking
            # backwards. Only cut once that anchor is a user message, so the
            # retained slice always starts a clean turn even when the newest
            # row is an assistant reply.
            if retained and exceeded and retained[-1]["role"] == "user":
                break
            retained.append(row)
            total += row["tokens"]
        retained.reverse()
        # Drop a partial leading turn with one slice. Repeated ``pop(0)`` is
        # quadratic when an unbounded transcript starts with assistant/tool
        # rows and the continuity window is large.
        first_user = next(
            (index for index, row in enumerate(retained) if row["role"] == "user"),
            len(retained),
        )
        if first_user:
            retained = retained[first_user:]
        if not retained:
            return [], messages
        split = len(messages) - len(retained)
        return messages[:split], retained

    @staticmethod
    def _fold_continuity_summary(previous: str | None, evicted: list[dict[str, Any]]) -> str:
        """Fold evicted turns into a bounded deterministic continuity summary.

        The durable transcript remains authoritative; this is the stable prefix
        anchor sent while the older turns are outside the active window. It is
        intentionally deterministic and bounded so compaction never adds a
        provider round-trip to the turn path.
        """
        parts = []
        if previous and previous.strip():
            parts.append(previous.strip())
        for row in evicted:
            label = "User" if row["role"] == "user" else "Assistant"
            parts.append(f"{label}: {row['content'].strip()}")
        text = "\n\n".join(parts)
        if len(text) > _CONTINUITY_SUMMARY_CHARS:
            text = "…" + text[-_CONTINUITY_SUMMARY_CHARS:]
        return text

    async def get_recent_context(
        self, session_id: uuid.UUID, limit: int = 10
    ) -> list[dict[str, Any]]:
        """Get recent context as a list of payloads (for prompt assembly).

        Newest-first window of *limit* chunks, plus at most one extra trailing
        entry: when the window carries no usable ``compression_summary``, the
        latest usable live summary is carried along (H04 residual, M5b). The
        compressor deliberately stamps its summary behind the preserved recent
        chunks, so a fixed-size window silently loses the only live record of
        pre-compaction state after ~7 newer chunks; the extra entry keeps it
        reachable for the assembler's reserved ``## Compacted Context``
        section. Ordinary-chunk window semantics are unchanged and the
        assembler's token budget stays authoritative for rendering.
        """
        rows = await db.fetch(
            """
            SELECT payload_msgpack, chunk_type, token_count
            FROM context_chunks
            WHERE session_id = $1
            ORDER BY created_at DESC, event_seq DESC NULLS LAST, id DESC
            LIMIT $2
            """,
            session_id,
            limit,
        )
        results: list[dict[str, Any]] = []
        has_usable_summary = False
        for r in rows:
            payload = msgpack.unpackb(r["payload_msgpack"], raw=False)
            if not has_usable_summary and _summary_payload_is_usable(r["chunk_type"], payload):
                has_usable_summary = True
            results.append(
                {
                    "type": r["chunk_type"],
                    "payload": payload,
                    "tokens": r["token_count"],
                }
            )
        if not has_usable_summary:
            latest = await self._latest_usable_compaction_summary(session_id)
            if latest is not None:
                results.append(latest)
        return results

    async def _latest_usable_compaction_summary(
        self, session_id: uuid.UUID
    ) -> dict[str, Any] | None:
        """Latest usable live ``compression_summary`` entry, else None.

        Bounded scan (``_SUMMARY_RECOVERY_SCAN_LIMIT`` newest rows): the
        newest usable summary is the only one carried — never a collection and
        never an archived copy (archive recall belongs to the assembler's
        ``retrieved_chunks`` fallback). The row type is re-checked so a test
        double that ignores the SQL filter cannot inject a non-summary. The
        returned dict has the same shape as ``get_recent_context`` entries.
        """
        rows = await db.fetch(
            """
            SELECT id, payload_msgpack, chunk_type, token_count
            FROM context_chunks
            WHERE session_id = $1 AND chunk_type = 'compression_summary'
            ORDER BY created_at DESC, event_seq DESC NULLS LAST, id DESC
            LIMIT $2
            """,
            session_id,
            _SUMMARY_RECOVERY_SCAN_LIMIT,
        )
        for r in rows:
            try:
                payload = msgpack.unpackb(r["payload_msgpack"], raw=False)
            except Exception:
                # Recovery reads rows the newest-N window never touched: a
                # corrupt row is skipped (like the legacy image scan) so one
                # bad summary neither kills the turn nor masks an older one.
                logger.warning(
                    "skipping corrupt compaction summary %s during recent-context recovery",
                    r["id"],
                    exc_info=True,
                )
                continue
            if _summary_payload_is_usable(r["chunk_type"], payload):
                return {
                    "type": r["chunk_type"],
                    "payload": payload,
                    "tokens": r["token_count"],
                }
        return None

    async def search_by_embedding(
        self,
        session_id: uuid.UUID,
        query_embedding: list[float],
        top_k: int = 5,
        threshold: float = 0.7,
    ) -> list[tuple[ContextChunk, float]]:
        """Search context chunks by embedding similarity.

        n7: the threshold is applied in SQL (like resurrect_context) so
        LIMIT only ever fills with qualifying rows instead of returning
        fewer than *top_k* whenever sub-threshold neighbours sort first.
        """
        embedding_str = embedding_to_str(query_embedding)
        rows = await db.fetch(
            """
            SELECT *, 1 - (embedding <=> $1::vector) AS similarity
            FROM context_chunks
            WHERE session_id = $2 AND embedding IS NOT NULL
              AND 1 - (embedding <=> $1::vector) >= $4
            ORDER BY embedding <=> $1::vector
            LIMIT $3
            """,
            embedding_str,
            session_id,
            top_k,
            threshold,
        )
        results = []
        for row in rows:
            sim = row["similarity"]
            if sim < threshold:  # defensive: keep the Python contract too
                continue
            chunk = self._row_to_chunk(row)
            results.append((chunk, sim))
        return results

    async def replace_chunks_by_ids(
        self,
        session_id: uuid.UUID,
        original_ids: list[uuid.UUID],
        chunks: list[ContextChunk],
        archive_reason: str = "compressed",
        expected_owner: str | None = None,
    ) -> int:
        """Replace only *original_ids* with *chunks* (AH-008).

        Concurrent inserts with IDs outside *original_ids* survive. Originals
        are archived transactionally before deletion (AH-009); a failure rolls
        back archive+delete+insert together so originals remain recoverable.

        HELD-55: preserved chunks (id in *original_ids*) keep their original
        ``event_seq`` exactly — read from the locked originals inside the
        transaction, so a compressor that drops the field cannot re-derive it
        by insertion order. New chunks draw a fresh ordinal from the sequence;
        a preserved legacy row stays NULL. This keeps the created_at-tied
        batch order that compaction would otherwise revert to UUID order.

        AH-AUDIT-014: when *expected_owner* is given, the live mutation
        token is validated INSIDE the same transaction (owner + expiry on
        the DB clock) — a preflight check alone is not a fence. Ownership
        loss raises StaleOwnershipError with full rollback.
        AH-AUDIT-015: the locked original set must equal the requested
        input set. Missing rows abort via StaleSnapshotError instead of
        inserting duplicate/conflicting output for a stale snapshot.
        Retried committed operations are idempotent at the caller level:
        a retry with already-replaced IDs aborts rather than duplicating.
        """
        records = []
        captured_ids = set(original_ids)
        for c in chunks:
            created = c.created_at or datetime.now(UTC)
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            records.append(
                (
                    # Preserved/truncated compressor output retains transcript
                    # identity; its archived original remains the full evidence.
                    c.id if c.id in captured_ids else uuid.uuid4(),
                    session_id,
                    c.agent_id,
                    c.chunk_type,
                    payload_to_msgpack(c.payload),
                    c.token_count,
                    embedding_to_str(c.embedding) if c.embedding is not None else None,
                    _search_text_for(c.payload),
                    created,
                    getattr(c, "event_seq", None),
                )
            )

        async with db.acquire() as conn:
            async with conn.transaction():
                if expected_owner:
                    # Transactional fence (AH-AUDIT-014): owner, kind, and
                    # expiry validated here, on the DB clock, atomically
                    # with the destructive writes below.
                    from machina.core.exceptions import StaleOwnershipError

                    claim = await conn.fetchrow(
                        "SELECT claim_owner, claim_kind, claim_expires_at "
                        "FROM sessions WHERE id = $1 FOR UPDATE",
                        session_id,
                    )
                    live = (
                        claim is not None
                        and claim["claim_owner"] == expected_owner
                        and claim["claim_expires_at"] is not None
                    )
                    if live:
                        try:
                            live = claim["claim_expires_at"] > await conn.fetchval("SELECT now()")
                        except Exception as exc:
                            record_failure("context.eviction.ownership_probe", exc)
                            live = False
                    if not live:
                        raise StaleOwnershipError(
                            "mutation ownership lost before replacement; aborted"
                        )
                ordinal_by_id: dict[uuid.UUID, int | None] = {}
                if original_ids:
                    from machina.core.exceptions import StaleSnapshotError

                    # Archive originals first (byte-exact payloads).
                    orig_rows = await conn.fetch(
                        """
                        SELECT id, agent_id, chunk_type, payload_msgpack, token_count,
                               embedding, created_at, event_seq
                        FROM context_chunks
                        WHERE session_id = $1 AND id = ANY($2::uuid[])
                        FOR UPDATE
                        """,
                        session_id,
                        list(original_ids),
                    )
                    # Exact input-set validation (AH-AUDIT-015): stale or
                    # partial snapshots abort instead of double-inserting.
                    locked = {r["id"] for r in orig_rows}
                    wanted = set(original_ids)
                    if locked != wanted:
                        raise StaleSnapshotError(
                            f"original set changed ({len(wanted) - len(locked)} missing); "
                            "stale replacement aborted"
                        )
                    # HELD-55: the originals are the authority for the ordinal;
                    # the compressor's in-memory chunks may have dropped it.
                    ordinal_by_id = {r["id"]: r.get("event_seq") for r in orig_rows}
                    archive_rows: list[tuple[Any, ...]] = []
                    for r in orig_rows:
                        raw_payload = r["payload_msgpack"]
                        try:
                            search_text = _search_text_for(msgpack.unpackb(raw_payload, raw=False))
                        except Exception as exc:
                            record_failure("context.archive.search_text", exc)
                            search_text = None
                        emb = r["embedding"]
                        try:
                            emb_str = embedding_to_str(str_to_embedding(emb)) if emb else None
                        except Exception as exc:
                            record_failure("context.archive.embedding", exc)
                            emb_str = None
                        archive_rows.append(
                            (
                                session_id,
                                r["id"],
                                raw_payload,
                                emb_str,
                                archive_reason,
                                r["agent_id"],
                                r["chunk_type"],
                                r["token_count"],
                                r["created_at"],
                                search_text,
                            )
                        )
                    # One round trip for the whole batch: the row locks, the
                    # mutation claim and the serial runner slot are all held
                    # while this runs, so N sequential INSERTs (hundreds for a
                    # large compaction) braked every queued turn behind them.
                    await conn.executemany(
                        """
                        INSERT INTO context_archive
                            (session_id, chunk_id, payload_msgpack, embedding,
                             archive_reason, agent_id, chunk_type, token_count,
                             original_created_at, search_text)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                        """,
                        archive_rows,
                    )
                    await conn.execute(
                        "DELETE FROM context_chunks WHERE session_id = $1 AND id = ANY($2::uuid[])",
                        session_id,
                        list(original_ids),
                    )
                else:
                    # No originals captured: do not delete-all (would erase
                    # concurrent inserts). Just insert the new chunks.
                    pass
                if records:
                    # -1 is the "draw a fresh ordinal" sentinel (sequence values
                    # are positive); a preserved legacy row's real NULL is kept
                    # as NULL. This avoids an explicit-NULL insert suppressing
                    # the column DEFAULT while still preserving originals.
                    insert_records = []
                    for rec in records:
                        chunk_id = rec[0]
                        if chunk_id in ordinal_by_id:
                            event_seq = ordinal_by_id[chunk_id]
                        elif rec[9] is not None:
                            event_seq = rec[9]
                        else:
                            event_seq = -1
                        insert_records.append((*rec[:9], event_seq))
                    await conn.executemany(
                        """
                        INSERT INTO context_chunks
                            (id, session_id, agent_id, chunk_type, payload_msgpack, token_count, embedding, search_text, created_at, event_seq)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9,
                                CASE WHEN $10::bigint = -1
                                     THEN nextval('context_chunks_event_seq')
                                     ELSE $10::bigint END)
                        """,
                        insert_records,
                    )
        return len(records)

    async def delete_chunks(self, session_id: uuid.UUID) -> int:
        """Delete all chunks for a session in a single transaction (m5).

        The latest-image cache is session-scoped too: without clearing it, a
        later turn would resurrect pre-wipe images. (Compaction paths keep
        the cache intentionally; only the explicit wipe clears it.) Both
        deletes share one transaction, so a failure can never leave the
        chunks deleted but the image cache still serving them.
        """
        from machina.db.connection import parse_command_count

        async with db.acquire() as conn:
            async with conn.transaction():
                result = await conn.execute(
                    "DELETE FROM context_chunks WHERE session_id = $1",
                    session_id,
                )
                count = parse_command_count(result)
                try:
                    has_image_table = await conn.fetchval(
                        "SELECT to_regclass('session_image_context') IS NOT NULL"
                    )
                except Exception:
                    # Catalog probe failed: attempt the delete and let the
                    # missing-relation handling below decide.
                    has_image_table = True
                if has_image_table:
                    await conn.execute(
                        "DELETE FROM session_image_context WHERE session_id = $1",
                        session_id,
                    )
                else:
                    logger.warning(
                        "session_image_context missing while wiping session %s",
                        session_id,
                    )
        _NO_LEGACY_IMAGES.difference_update(
            {key for key in _NO_LEGACY_IMAGES if key[0] == session_id}
        )
        return count

    async def get_token_usage(self, session_id: uuid.UUID) -> int:
        """Get total token count for a session."""
        return await db.fetchval(
            "SELECT COALESCE(SUM(token_count), 0) FROM context_chunks WHERE session_id = $1",
            session_id,
        )

    async def get_compressible_token_usage(self, session_id: uuid.UUID) -> int:
        """Stored tokens eligible for conversational compaction.

        Indexed documents have a separate lifecycle and are never selected by
        conversational eviction/compaction, so this aggregate must use the
        same ``chunk_type <> 'document'`` scope as eviction.
        """
        return await db.fetchval(
            "SELECT COALESCE(SUM(token_count), 0) FROM context_chunks "
            "WHERE session_id = $1 AND chunk_type <> 'document'",
            session_id,
        )

    async def archive_chunk(
        self,
        session_id: uuid.UUID,
        chunk_id: uuid.UUID,
        payload_msgpack: bytes,
        embedding: list[float] | None = None,
        archive_reason: str = "evicted",
        agent_id: str = "harness",
        chunk_type: str = "document",
        token_count: int = 0,
        created_at: datetime | None = None,
        connection: asyncpg.Connection | None = None,
    ) -> dict[str, Any] | None:
        """Archive a chunk to context_archive before deletion.

        Stores the byte-exact payload_msgpack and optional embedding for
        later resurrection via embedding similarity.
        """
        embedding_str = embedding_to_str(embedding) if embedding is not None else None
        payload = msgpack.unpackb(payload_msgpack, raw=False)
        executor = connection or db
        row = await executor.fetchrow(
            """
            INSERT INTO context_archive
                (session_id, chunk_id, payload_msgpack, embedding, archive_reason,
                 agent_id, chunk_type, token_count, original_created_at, search_text)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            RETURNING id, session_id, chunk_id, payload_msgpack, embedding, archived_at, archive_reason, resurrection_count, last_resurrected
            """,
            session_id,
            chunk_id,
            payload_msgpack,
            embedding_str,
            archive_reason,
            agent_id,
            chunk_type,
            token_count,
            created_at,
            _search_text_for(payload),
        )
        return row

    async def resurrect_context(
        self,
        session_id: uuid.UUID,
        query_embedding: list[float],
        top_k: int = 5,
        threshold: float = 0.7,
    ) -> list[tuple[ContextChunk, float]]:
        """Retrieve archived chunks by embedding similarity.

        Queries context_archive for chunks semantically similar to the query,
        increments resurrection_count, and returns (chunk, similarity) tuples.
        Threshold is applied in SQL so LIMIT returns only qualifying rows.
        """
        embedding_str = embedding_to_str(query_embedding)
        rows = await db.fetch(
            """
            SELECT *, 1 - (embedding <=> $1::vector) AS similarity
            FROM context_archive
            WHERE session_id = $2 AND embedding IS NOT NULL
              AND 1 - (embedding <=> $1::vector) > $4
            ORDER BY embedding <=> $1::vector
            LIMIT $3
            """,
            embedding_str,
            session_id,
            top_k,
            threshold,
        )
        results = []
        # Batch the resurrection_count updates into a single query instead of
        # one UPDATE per row (N+1 pattern).
        if rows:
            ids = [row["id"] for row in rows]
            await db.execute(
                """
                UPDATE context_archive
                SET resurrection_count = resurrection_count + 1, last_resurrected = now()
                WHERE id = ANY($1::uuid[])
                """,
                ids,
            )
        for row in rows:
            sim = row["similarity"]
            payload = msgpack.unpackb(row["payload_msgpack"], raw=False)
            emb = str_to_embedding(row["embedding"]) if row["embedding"] else None
            chunk = ContextChunk(
                id=row["chunk_id"],
                session_id=row["session_id"],
                agent_id=row.get("agent_id") or "harness",
                chunk_type=row.get("chunk_type") or "document",
                payload=payload,
                token_count=row.get("token_count") or 0,
                embedding=emb,
                created_at=_archive_created_at(row),
                event_seq=row.get("original_event_seq"),
            )
            results.append((chunk, sim))
        return results

    async def search_archive_text(
        self, session_id: uuid.UUID, query: str, top_k: int = 3
    ) -> list[tuple[ContextChunk, float]]:
        """Recall archived conversation without requiring an embedding provider.

        Read-only: unlike resurrect_context, text search does not bump
        resurrection_count (only an actual resurrect increments it).
        """
        if not query.strip():
            return []
        tsquery = build_or_tsquery(query)
        if not tsquery:
            # n8: build_or_tsquery keeps its contract (returns ""), but a
            # dropped query must be visible instead of silent. Non-ASCII-only
            # or stopword-only input lands here.
            logger.warning(
                "text recall query produced no searchable terms for session %s "
                "(non-ASCII or stopword-only input dropped)",
                session_id,
            )
            return []
        rows = await db.fetch(
            """
            SELECT *, ts_rank(
                to_tsvector('english', COALESCE(search_text, '')),
                to_tsquery('english', $2)
            ) AS similarity
            FROM context_archive
            WHERE session_id = $1 AND
                to_tsvector('english', COALESCE(search_text, '')) @@
                to_tsquery('english', $2)
            ORDER BY similarity DESC, archived_at DESC LIMIT $3
            """,
            session_id,
            tsquery,
            top_k,
        )
        result = [
            (
                ContextChunk(
                    id=row["chunk_id"],
                    session_id=session_id,
                    agent_id=row.get("agent_id") or "harness",
                    chunk_type=row.get("chunk_type") or "document",
                    payload=msgpack.unpackb(row["payload_msgpack"], raw=False),
                    token_count=row.get("token_count") or 0,
                    created_at=_archive_created_at(row),
                    event_seq=row.get("original_event_seq"),
                ),
                float(row["similarity"]),
            )
            for row in rows
        ]
        return result

    async def search_archive_dense(
        self, session_id: uuid.UUID, query_embedding: list[float], top_k: int = 3
    ) -> list[tuple[ContextChunk, float]]:
        """Dense recall of archived chunks without resurrection side effects.

        Read-only sibling of search_archive_text: ranks by cosine similarity
        over stored embeddings and, unlike resurrect_context, never bumps
        resurrection_count — read/benchmark paths must not mutate archive
        state just by looking at it.
        """
        embedding_str = embedding_to_str(query_embedding)
        rows = await db.fetch(
            """
            SELECT *, 1 - (embedding <=> $1::vector) AS similarity
            FROM context_archive
            WHERE session_id = $2 AND embedding IS NOT NULL
            ORDER BY embedding <=> $1::vector
            LIMIT $3
            """,
            embedding_str,
            session_id,
            top_k,
        )
        result = [
            (
                ContextChunk(
                    id=row["chunk_id"],
                    session_id=session_id,
                    agent_id=row.get("agent_id") or "harness",
                    chunk_type=row.get("chunk_type") or "document",
                    payload=msgpack.unpackb(row["payload_msgpack"], raw=False),
                    token_count=row.get("token_count") or 0,
                    created_at=_archive_created_at(row),
                    event_seq=row.get("original_event_seq"),
                ),
                float(row["similarity"]),
            )
            for row in rows
        ]
        return result

    async def evict_old_chunks(
        self,
        session_id: uuid.UUID,
        max_tokens: int | None = None,
        max_chunks: int | None = None,
    ) -> int:
        """Evict old chunks to enforce token/chunk limits.

        Evicts oldest chunks first while preserving the most recent ten.
        Archives chunks to context_archive before deletion (reversible eviction).

        Args:
            session_id: The session to evict from.
            max_tokens: Maximum total tokens allowed. If None, no token limit.
            max_chunks: Maximum number of chunks allowed. If None, no chunk limit.

        Returns:
            Number of chunks evicted.
        """
        if max_tokens is None and max_chunks is None:
            return 0

        # Combine SUM and COUNT into a single query to avoid two full-table scans.
        # m4: the aggregate must use the SAME candidate scope as the eviction
        # select below (`chunk_type <> 'document'`), otherwise document tokens
        # make conversational chunks look over-budget and over-evict them.
        row = await db.fetchrow(
            """
            SELECT COUNT(*) AS total_chunks, COALESCE(SUM(token_count), 0) AS total_tokens
            FROM context_chunks WHERE session_id = $1 AND chunk_type <> 'document'
            """,
            session_id,
        )
        if row is None:
            return 0
        total_chunks = int(row["total_chunks"])
        total_tokens = int(row["total_tokens"])

        if (max_tokens is None or total_tokens <= max_tokens) and (
            max_chunks is None or total_chunks <= max_chunks
        ):
            return 0

        remaining_evictable = max(0, total_chunks - 10)
        tokens_to_evict = total_tokens - max_tokens if max_tokens is not None else 0
        chunks_to_evict = total_chunks - max_chunks if max_chunks is not None else 0
        evicted = 0
        tokens_freed = 0
        chunks_freed = 0
        cursor_time: datetime | None = None
        cursor_id: uuid.UUID | None = None

        while remaining_evictable > 0:
            page_limit = min(100, remaining_evictable)
            rows = await db.fetch(
                """
                SELECT id, token_count, chunk_type, created_at, payload_msgpack,
                       embedding, agent_id
                FROM context_chunks
                -- AH-AUDIT-034: document lifecycle is separate from
                -- conversational eviction; indexed documents are never
                -- selected here (dedicated document operations only).
                WHERE session_id = $1 AND chunk_type <> 'document' AND (
                    $2::timestamptz IS NULL OR
                    (COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz), id)
                    > ($2, $3::uuid)
                )
                AND id NOT IN (
                    -- Hard floor: never select a chunk among the newest ten
                    -- CONVERSATIONS. Documents are excluded from the
                    -- candidate scope above, so the floor must exclude them
                    -- too: otherwise newer documents consume the ten slots
                    -- and stale concurrent callers can evict every
                    -- conversation.
                    SELECT id FROM context_chunks
                    WHERE session_id = $1
                    AND chunk_type <> 'document'
                    ORDER BY COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz) DESC, id DESC
                    LIMIT 10
                )
                ORDER BY COALESCE(created_at, '0001-01-01 00:00:00+00'::timestamptz), id
                LIMIT $4
                """,
                session_id,
                cursor_time,
                cursor_id,
                page_limit,
            )
            # Some test doubles ignore SQL LIMIT; cap locally as well.
            page = rows[:page_limit]
            if not page:
                break
            remaining_evictable -= len(page)
            cursor_time = page[-1]["created_at"] or datetime(1, 1, 1, tzinfo=UTC)
            cursor_id = page[-1]["id"]

            selected = []
            selected_tokens = 0
            for row in page:
                if (max_tokens is None or tokens_freed + selected_tokens >= tokens_to_evict) and (
                    max_chunks is None or chunks_freed + len(selected) >= chunks_to_evict
                ):
                    break
                selected.append(row)
                selected_tokens += row["token_count"]
            if not selected:
                break

            try:
                async with db.acquire() as conn:
                    async with conn.transaction():
                        # Claim all rows at once to prevent concurrent eviction
                        # from archiving the same chunk twice.
                        claimed_rows = await conn.fetch(
                            "SELECT id FROM context_chunks WHERE id = ANY($1::uuid[]) FOR UPDATE",
                            [row["id"] for row in selected],
                        )
                        claimed_ids = {r["id"] for r in claimed_rows}
                        rows_to_archive = [row for row in selected if row["id"] in claimed_ids]

                        if rows_to_archive:
                            await conn.executemany(
                                """
                                INSERT INTO context_archive
                                    (session_id, chunk_id, payload_msgpack, embedding, archive_reason,
                                     agent_id, chunk_type, token_count, original_created_at, search_text)
                                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                                """,
                                [
                                    (
                                        session_id,
                                        row["id"],
                                        row.get("payload_msgpack") or b"",
                                        embedding_to_str(str_to_embedding(row["embedding"]))
                                        if row.get("embedding")
                                        else None,
                                        "evicted",
                                        row["agent_id"],
                                        row["chunk_type"],
                                        row["token_count"],
                                        row["created_at"],
                                        _search_text_for(
                                            msgpack.unpackb(
                                                row.get("payload_msgpack") or b"", raw=False
                                            )
                                        ),
                                    )
                                    for row in rows_to_archive
                                ],
                            )
                            await conn.execute(
                                "DELETE FROM context_chunks WHERE id = ANY($1::uuid[])",
                                [row["id"] for row in rows_to_archive],
                            )
                        successful = rows_to_archive
            except Exception as batch_error:
                # A bad row must not turn eviction into data loss or block all
                # other rows; retry individually only on this exceptional path.
                logger.warning(
                    "Batch archive failed for session %s: %s",
                    session_id,
                    batch_error,
                    exc_info=True,
                )
                successful = []
                for row in selected:
                    try:
                        async with db.acquire() as conn:
                            async with conn.transaction():
                                claimed = await conn.fetchval(
                                    "SELECT id FROM context_chunks WHERE id = $1 FOR UPDATE",
                                    row["id"],
                                )
                                if claimed is None:
                                    continue
                                payload_msgpack = row.get("payload_msgpack") or b""
                                embedding_raw = row.get("embedding")
                                embedding = (
                                    str_to_embedding(embedding_raw) if embedding_raw else None
                                )
                                archived = await self.archive_chunk(
                                    session_id=session_id,
                                    chunk_id=row["id"],
                                    payload_msgpack=payload_msgpack,
                                    embedding=embedding,
                                    archive_reason="evicted",
                                    agent_id=row["agent_id"],
                                    chunk_type=row["chunk_type"],
                                    token_count=row["token_count"],
                                    created_at=row["created_at"],
                                    connection=conn,
                                )
                                if archived is None:
                                    raise RuntimeError("archive insert returned no row")
                                await conn.execute(
                                    "DELETE FROM context_chunks WHERE id = $1", row["id"]
                                )
                                successful.append(row)
                    except Exception as error:
                        logger.warning(
                            "Failed to archive chunk %s: %s", row["id"], error, exc_info=True
                        )

            tokens_freed += sum(row["token_count"] for row in successful)
            chunks_freed += len(successful)
            evicted += len(successful)
            if (max_tokens is None or tokens_freed >= tokens_to_evict) and (
                max_chunks is None or chunks_freed >= chunks_to_evict
            ):
                break

        if evicted > 0:
            logger.info(
                "Evicted %d chunks (freed %d tokens) from session %s",
                evicted,
                tokens_freed,
                session_id,
            )

        return evicted

    def _row_to_chunk(self, row: asyncpg.Record) -> ContextChunk:
        chunk = row_to_chunk(row)
        # event_seq is selected only by the cursor reader; every other reader
        # omits the column, so read it defensively (additive optional field).
        try:
            event_seq = row["event_seq"]
        except (KeyError, TypeError):
            event_seq = None
        if event_seq is not None:
            chunk.event_seq = event_seq
        return chunk

    @classmethod
    def reset(cls) -> None:
        """Reset the global ContextManager singleton to a fresh instance."""
        global context_manager
        context_manager = cls()


context_manager = ContextManager()
