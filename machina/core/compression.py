"""Deterministic receipt-backed context compaction.

Provides:
- ContextCompressor: replaces older context chunks with deterministic
  state/evidence receipts while preserving tool call/result pairs
- CompressionConfig: configurable threshold, target ratio, and recent window

Automatic compaction triggers live in machina.services.maybe_auto_compact.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from machina.core.assembler import get_token_count
from machina.core.checkpoint import (
    CHECKPOINT_VERSION,
    CompactionCheckpoint,
    build_checkpoint,
    effective_instruction,
    extract_checkpoint,
    validate_checkpoint,
)
from machina.core.models import ContextChunk
from machina.core.receipts import build_receipt_chunk
from machina.observability.diagnostics import record_failure

__all__ = [
    "CHECKPOINT_VERSION",
    "CompactionCheckpoint",
    "CompressionConfig",
    "CompressionResult",
    "ContextCompressor",
    "build_checkpoint",
    "effective_instruction",
    "extract_checkpoint",
    "validate_checkpoint",
]


def _checkpoint_security_bearing(checkpoint: dict[str, Any]) -> bool:
    """Whether a checkpoint carries constraints/scope/findings/questions."""
    return bool(
        checkpoint.get("constraints")
        or str(checkpoint.get("read_only_scope") or "").strip()
        or checkpoint.get("findings")
        or checkpoint.get("unresolved_questions")
    )


# Checkpoint schema lives in machina.core.checkpoint;
# re-exported here so existing import paths keep working.


@dataclass
class CompressionConfig:
    """Configuration for receipt-backed context compaction.

    Attributes:
        enabled: Whether compression is active.
        threshold: Fraction of context_budget that triggers compression (0.0-1.0).
        target_ratio: Target fraction of compressed old-chunk tokens to retain
            for the receipt block before the checkpoint anchor.
        preserve_recent: Number of most-recent chunks to always preserve uncompressed.
    """

    enabled: bool = True
    threshold: float = 0.8
    target_ratio: float = 0.5
    preserve_recent: int = 3


@dataclass
class CompressionResult:
    """Result of a compression operation.

    Attributes:
        compressed_chunks: The receipt summary plus preserved recent chunks.
        original_count: Number of original chunks compressed.
        original_tokens: Total tokens in original chunks.
        compressed_tokens: Total tokens in compressed chunks.
        compression_ratio: Ratio of compressed to original tokens (0.0-1.0).
        method: Compression method used ("receipts" or "none").
    """

    compressed_chunks: list[ContextChunk]
    original_count: int
    original_tokens: int
    compressed_tokens: int
    compression_ratio: float
    method: str


class ContextCompressor:
    """Deterministically compresses old chunks into receipts plus a checkpoint.

    Older chunks are converted to typed receipt lines with exact evidence
    pointers and a validated structured checkpoint. The most recent chunks and
    matching tool call/result pairs are always preserved verbatim.
    """

    def __init__(self, config: CompressionConfig | None = None) -> None:
        self.config = config or CompressionConfig()

    def _effective_tokens(self, chunks: list[ContextChunk]) -> int:
        total = 0
        for chunk in chunks:
            if chunk.token_count and chunk.token_count > 0:
                total += chunk.token_count
            else:
                try:
                    total += max(1, get_token_count(str(chunk.payload)))
                except Exception:
                    total += 1
        return total

    def _plan_compression(
        self,
        chunks: list[ContextChunk],
        checkpoint: dict[str, Any] | None,
    ) -> CompressionResult | tuple[list[ContextChunk], list[ContextChunk], dict | None, int]:
        """Shared preamble of :meth:`acompress`.

        Returns a short-circuit :class:`CompressionResult` for the empty and
        nothing-to-compress cases, else the ``(recent, old, checkpoint,
        original_tokens)`` plan for the caller to compress.
        """
        if not chunks:
            return CompressionResult(
                compressed_chunks=[],
                original_count=0,
                original_tokens=0,
                compressed_tokens=0,
                compression_ratio=0.0,
                method="none",
            )

        original_tokens = self._effective_tokens(chunks)

        preserve_count = self.config.preserve_recent
        if len(chunks) <= preserve_count:
            return CompressionResult(
                compressed_chunks=chunks,
                original_count=0,
                original_tokens=original_tokens,
                compressed_tokens=original_tokens,
                compression_ratio=1.0,
                method="none",
            )

        checked_checkpoint = validate_checkpoint(checkpoint) if checkpoint is not None else None

        recent_chunks, old_chunks = self._split_preserve_recent(chunks, preserve_count)
        return (recent_chunks, old_chunks, checked_checkpoint, original_tokens)

    def _receipt_compress(
        self,
        old_chunks: list[ContextChunk],
        session_id: uuid.UUID,
        agent_id: str,
        checkpoint: dict[str, Any] | None,
    ) -> list[ContextChunk] | None:
        """Build the deterministic receipt summary for *old_chunks*.

        A prior receipt summary is carried forward at its existing content
        budget instead of being halved again; only newly evicted chunks are
        compressed toward ``target_ratio``. That keeps repeated compactions in
        a steady state instead of starving the summary down to the checkpoint.
        """
        original_tokens = self._effective_tokens(old_chunks)
        prior_summaries = [
            chunk
            for chunk in old_chunks
            if chunk.chunk_type == "compression_summary"
            and isinstance(chunk.payload, dict)
            and isinstance(chunk.payload.get("receipts"), list)
        ]
        prior_content_tokens = sum(
            get_token_count(str(chunk.payload.get("content", ""))) for chunk in prior_summaries
        )
        new_old_tokens = self._effective_tokens(
            [chunk for chunk in old_chunks if chunk not in prior_summaries]
        )
        if prior_summaries:
            target_tokens = prior_content_tokens + int(new_old_tokens * self.config.target_ratio)
        else:
            target_tokens = int(original_tokens * self.config.target_ratio)
        chunk = build_receipt_chunk(
            old_chunks,
            session_id,
            agent_id,
            count_tokens=get_token_count,
            checkpoint=checkpoint,
            target_tokens=target_tokens,
            original_tokens=original_tokens,
        )
        if chunk is None:
            return None
        if (
            checkpoint is not None
            and not _checkpoint_security_bearing(checkpoint)
            and chunk.token_count >= original_tokens
        ):
            # A task-only anchor must not make a tiny compression grow; keep
            # security-bearing anchors always, matching the old safety rule.
            fallback = build_receipt_chunk(
                old_chunks,
                session_id,
                agent_id,
                count_tokens=get_token_count,
                checkpoint=None,
                target_tokens=target_tokens,
                original_tokens=original_tokens,
            )
            if fallback is not None and fallback.token_count < chunk.token_count:
                chunk = fallback
        return [chunk]

    async def acompress(
        self,
        chunks: list[ContextChunk],
        session_id: uuid.UUID,
        agent_id: str,
        checkpoint: dict[str, Any] | None = None,
    ) -> CompressionResult:
        """Compress a list of context chunks into deterministic receipts.

        Strategy:
        1. Preserve the most recent N chunks uncompressed, keeping tool
           call/result pairs atomic across the boundary.
        2. Build one deterministic receipt summary chunk from the older
           chunks plus the validated checkpoint.
        3. If no receipt or checkpoint can be produced, leave the input
           unchanged and return method ``none``.
        """
        plan = self._plan_compression(chunks, checkpoint)
        if isinstance(plan, CompressionResult):
            return plan
        recent_chunks, old_chunks, checked_checkpoint, original_tokens = plan
        try:
            receipt_chunks = self._receipt_compress(
                old_chunks, session_id, agent_id, checked_checkpoint
            )
        except Exception as exc:
            record_failure("compression.receipts", exc)
            receipt_chunks = None
        if not receipt_chunks:
            return CompressionResult(
                compressed_chunks=list(chunks),
                original_count=0,
                original_tokens=original_tokens,
                compressed_tokens=original_tokens,
                compression_ratio=1.0 if original_tokens > 0 else 0.0,
                method="none",
            )
        all_compressed = receipt_chunks + recent_chunks
        compressed_tokens = sum(c.token_count for c in all_compressed)
        if compressed_tokens == 0:
            compressed_tokens = self._effective_tokens(all_compressed)
        ratio = compressed_tokens / original_tokens if original_tokens > 0 else 0.0
        return CompressionResult(
            compressed_chunks=all_compressed,
            original_count=len(old_chunks),
            original_tokens=original_tokens,
            compressed_tokens=compressed_tokens,
            compression_ratio=ratio,
            method="receipts",
        )

    def _split_preserve_recent(
        self, chunks: list[ContextChunk], preserve_count: int
    ) -> tuple[list[ContextChunk], list[ContextChunk]]:
        """Split newest-first *chunks*, keeping tool pairs atomic (AH-012).

        If the preserve boundary cuts a tool_call/result pair, the mate is
        pulled into the preserved side so calls and results are never
        separated.
        """
        recent = chunks[:preserve_count]
        old = chunks[preserve_count:]
        if not old or not recent:
            return recent, old
        pairs = self._identify_tool_pairs(chunks)
        recent_idx = set(range(len(recent)))
        # Any old chunk paired with a recent chunk forces its mate to move.
        to_preserve = set(recent_idx)
        changed = True
        while changed:
            changed = False
            for i, j in pairs.items():
                # Exactly one side preserved means the pair straddles the
                # boundary; pull both sides into the preserved set.
                if (i in to_preserve) != (j in to_preserve):
                    to_preserve.add(i)
                    to_preserve.add(j)
                    changed = True
        if len(to_preserve) == len(recent_idx):
            return recent, old
        # Rebuild preserving original newest-first order.
        new_recent_idx = sorted(to_preserve)
        # Only allow growth (never shrink below preserve_count).
        if len(new_recent_idx) < preserve_count:
            return recent, old
        recent2 = [chunks[i] for i in new_recent_idx]
        old2 = [chunks[i] for i in range(len(chunks)) if i not in to_preserve]
        return recent2, old2

    def _identify_tool_pairs(self, chunks: list[ContextChunk]) -> dict[int, int]:
        """Identify tool_call/result pairs, grouped atomically (AH-012).

        Preference order for pairing:
        1. Explicit call IDs (payload ``call_id``/``id``/``tool_call_id``)
           matching across chunks — handles repeated same-name calls.
        2. Same-chunk call+result (payload has ``result_preview``).
        3. Legacy fallback: match separate ``result`` chunks to the most
           recent unmatched ``tool_call`` with the same tool name.
        Returns a dict mapping chunk index -> paired chunk index.
        """
        pairs: dict[int, int] = {}

        def _call_id(payload: dict) -> str | None:
            for k in ("call_id", "tool_call_id", "id"):
                v = payload.get(k)
                if isinstance(v, str) and v:
                    return v
            # Nested args may carry the provider tool_call id.
            args = payload.get("args")
            if isinstance(args, dict):
                for k in ("call_id", "tool_call_id", "id"):
                    v = args.get(k)
                    if isinstance(v, str) and v:
                        return v
            return None

        # 1. Pair by explicit call ID.
        id_to_indices: dict[str, list[int]] = {}
        for i, chunk in enumerate(chunks):
            if chunk.chunk_type in ("tool_call", "result"):
                cid = _call_id(chunk.payload)
                if cid:
                    id_to_indices.setdefault(cid, []).append(i)
        for idxs in id_to_indices.values():
            # Pair indices sharing one call ID in order (usually exactly 2).
            # A linear pass preserves the previous matching while avoiding a
            # quadratic scan when a provider repeats one call ID many times.
            available = [index for index in idxs if index not in pairs]
            for first, second in zip(available[0::2], available[1::2]):
                pairs[first] = second
                pairs[second] = first

        # Build a map of tool_name -> list of indices
        tool_call_indices: dict[str, list[int]] = {}
        for i, chunk in enumerate(chunks):
            if i in pairs:
                continue
            if chunk.chunk_type == "tool_call":
                # The agent stores a call and its result in ONE chunk
                # (payload has "result_preview"). Treat that as a complete,
                # self-contained pair so it gets pair priority.
                if "result_preview" in chunk.payload:
                    pairs[i] = i
                    continue
                tool_name = chunk.payload.get("tool", "")
                if tool_name and _call_id(chunk.payload) is None:
                    tool_call_indices.setdefault(tool_name, []).append(i)

        # Match separate result chunks to their tool calls
        for i, chunk in enumerate(chunks):
            if i in pairs:
                continue
            if chunk.chunk_type == "result":
                # Prefer call-ID match already handled; fall back to name.
                tool_name = chunk.payload.get("tool", "")
                if tool_name in tool_call_indices and _call_id(chunk.payload) is None:
                    # Input is newest-first: the nearest older call follows
                    # this result. Never cross an explicit invocation identity.
                    for call_idx in tool_call_indices[tool_name]:
                        if (
                            call_idx > i
                            and call_idx not in pairs
                            and chunks[call_idx].session_id == chunk.session_id
                            and chunks[call_idx].agent_id == chunk.agent_id
                        ):
                            pairs[call_idx] = i
                            pairs[i] = call_idx
                            break

        return pairs
