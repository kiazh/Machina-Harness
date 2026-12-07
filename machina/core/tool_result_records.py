"""Durable tool-result payload construction and bounded recording joins.

Extracted from :mod:`machina.core.tool_results` so the recorder keeps only
orchestration: approval retirement, exactly-once idempotence, and the artifact
handle decision. The security/MCH-010 comments live with the code they guard.
"""

from __future__ import annotations

import uuid
from collections.abc import Coroutine
from typing import Any

from machina.core.assembler import get_token_count
from machina.core.context import context_manager
from machina.memory.redaction import redact_secrets, redact_value

# Retained evidence is separate from short previews assembled into prompts.
_STORED_TOOL_RESULT_CHARS = 65536

__all__ = ["await_bounded", "build_payload", "redact_result", "write_chunk"]


async def await_bounded(coro: Coroutine[Any, Any, Any], *, label: str) -> None:
    """Join a turn-path persistence seam within the bounded quarantine."""
    from machina.core.background_tasks import TURN_JOIN_TIMEOUT_SECONDS, await_joined

    await await_joined(coro, timeout=TURN_JOIN_TIMEOUT_SECONDS, label=label)


def redact_result(item: dict[str, Any]) -> str:
    """Never persist raw tool output in a durable chunk (security boundary)."""
    result = item["result"]
    return redact_secrets(result if isinstance(result, str) else str(result)).text


def build_payload(item: dict[str, Any], redacted: str, *, original_length: int) -> dict[str, Any]:
    """Build the chunk payload; truncation is measured on the original text."""
    # Arguments can carry credentials (Authorization headers, tokens, URLs).
    # Redact them with the same nested-value policy as transport payloads;
    # the raw form stays only in the live call, never in the durable chunk or
    # its full-text search column.
    payload = {
        "tool": item["name"],
        "args": redact_value(item["args"]),
        "result_preview": redacted[:500],
        "result": redacted[:_STORED_TOOL_RESULT_CHARS],
        "result_truncated": original_length > _STORED_TOOL_RESULT_CHARS,
    }
    # When the full result was retained as an artifact, the durable chunk
    # points at it so later turns can recover the exact original beyond the
    # chunk copy's 65k cap (MCH-010).
    if item.get("_artifact_handle"):
        payload["artifact_handle"] = item["_artifact_handle"]
    return payload


async def write_chunk(
    agent: Any,
    session_id: uuid.UUID,
    payload: dict[str, Any],
    redacted: str,
    pending_chunks: list[dict[str, Any]] | None,
) -> None:
    """Publish the chunk to the turn buffer or the shared context store."""
    token_count = get_token_count(redacted)
    if pending_chunks is not None:
        pending_chunks.append(
            {
                "id": str(uuid.uuid4()),
                "session_id": session_id,
                "agent_id": agent.agent_id,
                "chunk_type": "tool_call",
                "payload": payload,
                "token_count": token_count,
            }
        )
        return
    await context_manager.add_chunk(
        session_id=session_id,
        agent_id=agent.agent_id,
        chunk_type="tool_call",
        payload=payload,
        token_count=token_count,
    )
