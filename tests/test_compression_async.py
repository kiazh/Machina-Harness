"""The async compressor always uses deterministic receipts."""

from __future__ import annotations

import uuid

import pytest

from machina.core.checkpoint import build_checkpoint
from machina.core.compression import CompressionConfig, ContextCompressor
from machina.core.models import ContextChunk


def _chunk(session_id: uuid.UUID, content: str, *, chunk_type: str = "user_message"):
    return ContextChunk(
        id=uuid.uuid4(),
        session_id=session_id,
        agent_id="harness",
        chunk_type=chunk_type,
        payload={"content": content},
        token_count=20,
    )


@pytest.mark.asyncio
async def test_acompress_uses_receipts() -> None:
    session_id = uuid.uuid4()
    chunks = [_chunk(session_id, f"message {index}") for index in range(3)]
    compressor = ContextCompressor(CompressionConfig(preserve_recent=1, target_ratio=0.5))

    result = await compressor.acompress(chunks, session_id, "harness")

    assert result.method == "receipts"
    assert result.original_count == 2
    assert result.compressed_chunks
    assert 0.0 <= result.compression_ratio <= 1.0
    summary = next(c for c in result.compressed_chunks if c.chunk_type == "compression_summary")
    assert "message 1" in summary.payload["content"]
    assert summary.payload["compaction_mode"] == "receipts"


@pytest.mark.asyncio
async def test_acompress_persists_the_structured_checkpoint() -> None:
    session_id = uuid.uuid4()
    chunks = [_chunk(session_id, f"message {index}") for index in range(3)]
    checkpoint = build_checkpoint(
        objective="Ship the release",
        expected_artifact="green CI",
        constraints=["do not edit production", "read-only"],
        read_only_scope="workspace",
        findings=[],
        unresolved_questions=[],
        next_action="run the focused tests",
    )
    compressor = ContextCompressor(CompressionConfig(preserve_recent=1, target_ratio=0.5))

    result = await compressor.acompress(
        chunks,
        session_id,
        "harness",
        checkpoint=checkpoint,
    )

    saved = [
        chunk.payload["checkpoint"]
        for chunk in result.compressed_chunks
        if isinstance(chunk.payload, dict) and "checkpoint" in chunk.payload
    ]
    assert saved == [checkpoint]


def test_checkpoint_for_session_keeps_constraints_and_read_only_scope():
    from types import SimpleNamespace

    from machina.services import _checkpoint_for_session

    session = SimpleNamespace(
        goal="Ship the release",
        state={
            "constraints": ["do not edit production", "read-only"],
            "read_only_scope": "workspace",
            "unresolved_questions": ["is CI green?"],
        },
    )

    checkpoint = _checkpoint_for_session(session)

    assert checkpoint is not None
    assert checkpoint["objective"] == "Ship the release"
    assert checkpoint["constraints"] == ["do not edit production", "read-only"]
    assert checkpoint["read_only_scope"] == "workspace"
    assert checkpoint["unresolved_questions"] == ["is CI green?"]
