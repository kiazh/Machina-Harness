"""Optional turbovec cache: ids, scope, reload, corruption, locking."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

pytest.importorskip("turbovec")

from machina.rag import turbovec_index as tv  # noqa: E402
from machina.rag.turbovec_index import (  # noqa: E402
    TurboVecBusy,
    TurboVecCorrupt,
    TurboVecInvalidated,
    TurboVecRow,
    TurboVecStore,
)


def _vector(seed: int, dimension: int = 64) -> list[float]:
    import numpy as np

    rng = np.random.default_rng(seed)
    return rng.normal(size=dimension).astype(float).tolist()


def _row(
    *,
    session_id: uuid.UUID | None = None,
    source: str | None = "doc-a",
    seed: int = 0,
    dimension: int = 64,
    chunk_id: uuid.UUID | None = None,
) -> TurboVecRow:
    return TurboVecRow(
        chunk_id=chunk_id or uuid.uuid4(),
        session_id=session_id or uuid.uuid4(),
        chunk_type="document",
        document_source=source,
        embedding=_vector(seed, dimension),
    )


def test_dimension_and_bit_width_validation() -> None:
    assert tv.validate_dimensions(768) == 768
    assert tv.validate_dimensions(1536) == 1536
    for bad in (0, -8, 7, 12, 16385):
        with pytest.raises(ValueError):
            tv.validate_dimensions(bad)
    with pytest.raises(ValueError):
        tv.validate_dimensions(True)  # bool is not an int contract
    assert tv.validate_bit_width(2) == 2
    assert tv.validate_bit_width(4) == 4
    for bad in (3, 0, 8, True):
        with pytest.raises(ValueError):
            tv.validate_bit_width(bad)


def test_add_search_reload_and_metadata(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index", bit_width=4)
    session = uuid.uuid4()
    rows = [_row(session_id=session, seed=seed) for seed in range(6)]
    assert store.upsert_rows(rows, embedding_model="test-model", dimension=64) == len(rows)
    metadata = store.metadata()
    assert metadata["embedding_model"] == "test-model"
    assert metadata["dimension"] == "64"
    assert metadata["bit_width"] == "4"
    assert metadata["chunk_count"] == "6"
    assert metadata["schema_version"] == str(tv.SCHEMA_VERSION)
    assert metadata["created_at"] and metadata["updated_at"]

    hits = store.search(
        rows[2].embedding, [r.chunk_id for r in rows], 3, embedding_model="test-model"
    )
    assert hits[0][0] == rows[2].chunk_id
    assert len(hits) == 3
    assert hits[0][1] > 0.9
    store.close()

    reloaded = TurboVecStore(tmp_path / "index", bit_width=4)
    assert reloaded.load()["embedding_model"] == "test-model"
    hits = reloaded.search(
        rows[2].embedding, [r.chunk_id for r in rows], 2, embedding_model="test-model"
    )
    assert len(hits) == 2
    assert hits[0][0] == rows[2].chunk_id
    assert reloaded.verify()["verified_ids"] == 6


def test_allowlist_filters_by_scope(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index")
    session_a, session_b = uuid.uuid4(), uuid.uuid4()
    row_a = _row(session_id=session_a, seed=1)
    row_b = _row(session_id=session_b, seed=2)
    store.upsert_rows([row_a, row_b], embedding_model="m", dimension=64)

    # Querying with A's vector but B's allowlist can only return B.
    hits = store.search(row_a.embedding, [row_b.chunk_id], 5, embedding_model="m")
    assert [chunk_id for chunk_id, _score in hits] == [row_b.chunk_id]
    # An entirely foreign scope is an invalidated cache, never an empty lie.
    with pytest.raises(TurboVecInvalidated):
        store.search(row_a.embedding, [uuid.uuid4()], 5, embedding_model="m")
    # No allowed ids at all is legitimately empty (caller short-circuits).
    assert store.search(row_a.embedding, [], 5, embedding_model="m") == []


def test_deterministic_id_mapping_and_collision_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def colliding(chunk_id: uuid.UUID, attempt: int) -> int:
        return 42 if attempt == 0 else 42 + attempt

    monkeypatch.setattr(tv, "_base_id", colliding)
    store = TurboVecStore(tmp_path / "index")
    rows = [_row(seed=seed) for seed in range(3)]
    store.upsert_rows(rows, embedding_model="m", dimension=64)
    manifest = store._manifest
    assigned = [manifest.id_for_chunk(row.chunk_id) for row in rows]
    assert assigned == [42, 43, 44]
    # Persisted mappings are reused, not re-probed, after reload.
    store.close()
    reopened = TurboVecStore(tmp_path / "index")
    reopened._manifest_locked()
    assert [reopened._manifest.id_for_chunk(row.chunk_id) for row in rows] == assigned


def test_embedding_model_change_invalidates(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index")
    row = _row()
    store.upsert_rows([row], embedding_model="model-a", dimension=64)
    with pytest.raises(TurboVecInvalidated):
        store.search(row.embedding, [row.chunk_id], 1, embedding_model="model-b")
    with pytest.raises(TurboVecInvalidated):
        store.ensure_space("model-b", 64)
    assert store.ensure_space("model-a", 64)["embedding_model"] == "model-a"


def test_missing_and_corrupt_index_raise_typed_errors(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "missing")
    row = _row()
    # Nothing built: an empty index cannot honestly answer a dense query.
    with pytest.raises(TurboVecInvalidated):
        store.search(row.embedding, [row.chunk_id], 1, embedding_model="m")

    store.upsert_rows([row], embedding_model="m", dimension=64)
    store.close()
    (tmp_path / "missing" / tv.INDEX_FILENAME).write_bytes(b"not a turbovec file")
    corrupt = TurboVecStore(tmp_path / "missing")
    with pytest.raises(TurboVecCorrupt):
        corrupt.search(row.embedding, [row.chunk_id], 1, embedding_model="m")


def test_rebuild_replaces_stale_vectors(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index")
    old = [_row(seed=seed, source="old") for seed in range(4)]
    store.upsert_rows(old, embedding_model="m", dimension=64)
    keep = _row(seed=9, source="new")
    assert store.rebuild([keep], embedding_model="m", dimension=64) == 1
    assert store.verify()["verified_ids"] == 1
    hits = store.search(keep.embedding, [keep.chunk_id], 10, embedding_model="m")
    assert [chunk_id for chunk_id, _score in hits] == [keep.chunk_id]
    # Scope that still names the removed rows is a cache miss, not a partial
    # answer: callers fall back to pgvector until the cache is rebuilt.
    with pytest.raises(TurboVecInvalidated):
        store.search(
            keep.embedding,
            [keep.chunk_id, *[row.chunk_id for row in old]],
            10,
            embedding_model="m",
        )


def test_remove_and_remove_source(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index")
    session = uuid.uuid4()
    rows = [_row(session_id=session, source="doc-a", seed=seed) for seed in range(3)]
    other = _row(session_id=session, source="doc-b", seed=10)
    store.upsert_rows([*rows, other], embedding_model="m", dimension=64)
    store.sync()
    assert store.metadata()["chunk_count"] == "4"
    assert store.remove([rows[0].chunk_id]) == 1
    assert store.remove_source(session, "doc-a") == 2
    assert store._manifest.count() == 1
    assert store.metadata()["chunk_count"] == "1"


def test_streaming_rebuild_is_memory_bounded_and_reloads(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index")
    rows = [_row(seed=seed) for seed in range(120)]
    store.rebuild_begin(embedding_model="m", dimension=64)
    assert store.rebuild_add(rows[:50]) == 50
    assert store.rebuild_add(rows[50:]) == 70
    store.rebuild_finish()
    assert store.metadata()["chunk_count"] == "120"
    store.close()
    reopened = TurboVecStore(tmp_path / "index")
    assert reopened.verify()["verified_ids"] == 120


def test_concurrent_writer_lock_is_exclusive(tmp_path: Path) -> None:
    directory = tmp_path / "index"
    directory.mkdir()
    lock_path = directory / tv.LOCK_FILENAME
    script = (
        "import fcntl, sys, time\n"
        f"handle = open({str(lock_path)!r}, 'a+b')\n"
        "fcntl.flock(handle.fileno(), fcntl.LOCK_EX)\n"
        "print('locked', flush=True)\n"
        "time.sleep(30)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "locked"
        store = TurboVecStore(directory)
        row = _row()
        with pytest.raises(TurboVecBusy):
            store.upsert_rows([row], embedding_model="m", dimension=64)
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_manifest_reuses_ids_deterministically(tmp_path: Path) -> None:
    first = TurboVecStore(tmp_path / "index")
    rows = [_row(seed=seed) for seed in range(5)]
    first.upsert_rows(rows, embedding_model="m", dimension=64)
    first_ids = [first._manifest.id_for_chunk(row.chunk_id) for row in rows]
    first.close()

    rebuilt = TurboVecStore(tmp_path / "index")
    rebuilt.rebuild(rows, embedding_model="m", dimension=64)
    rebuilt_ids = [rebuilt._manifest.id_for_chunk(row.chunk_id) for row in rows]
    assert rebuilt_ids == first_ids


def test_metadata_load_is_lazy_and_stable(tmp_path: Path) -> None:
    store = TurboVecStore(tmp_path / "index")
    assert store.metadata() == {}
    row = _row()
    store.upsert_rows([row], embedding_model="m", dimension=64)
    assert store.metadata()["chunk_count"] == "1"
    # Deleting the whole cache only forces pgvector; it never touches PG.
    store.close()
    for path in (tmp_path / "index").glob("*"):
        if path.is_file():
            os.unlink(path)
    fresh = TurboVecStore(tmp_path / "index")
    assert fresh.metadata() == {}
