"""Record tool results, artifact views, and approval retirement."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from machina.core.models import LLMResponse
from machina.core.prompt import append_tool_messages
from machina.core.tool_entries import build_tool_entry
from machina.core.tool_result_records import await_bounded as _await_bounded
from machina.core.tool_result_records import build_payload as _build_payload
from machina.core.tool_result_records import redact_result as _redact_result
from machina.core.tool_result_records import write_chunk as _write_chunk
from machina.core.tool_views import retain_recoverable_tool_output
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

__all__ = ["ToolResultRecorder"]


class ToolResultRecorder:
    def __init__(self, agent: Any) -> None:
        self.agent = agent

    def append_tool_messages(
        self,
        messages: list[dict[str, Any]],
        response: LLMResponse,
        tc: dict[str, Any],
        content: str,
    ) -> None:
        """Append one assistant batch followed by each of its tool results.

        Thin wrapper over :func:`machina.core.prompt.append_tool_messages`
        (the moved implementation) so the method seam stays on the agent.
        """
        append_tool_messages(messages, response, tc, content)

    def tool_entry(self, item: dict[str, Any]) -> dict[str, Any]:
        """Build the ``tool_calls_made`` entry for one finished tool action."""
        return build_tool_entry(item)

    async def record_action(self, item, session_id, pending_chunks, tool_calls_made) -> None:
        """Durably record one finished action exactly once (F02).

        Writes the chunk, retires approval, and appends the tool_calls_made
        entry. Called from Phase D and from cancellation finalization; provider
        message order stays with the caller. Idempotent via ``_recorded``.
        """
        await _await_bounded(
            self.record_action_joined(item, session_id, pending_chunks, tool_calls_made),
            label="tool_results.record_action",
        )

    async def ensure_artifact_view(self, item: dict[str, Any], session_id: uuid.UUID) -> str:
        """Retain the original once; cache view + handle before recording (MCH-010)."""
        return await retain_recoverable_tool_output(self.agent, item, session_id)

    async def _capture_receipt_action(self, item, session_id) -> None:
        """Journal the tool result for the per-turn Work Receipt (best effort)."""
        if item.get("_receipt_recorded"):
            return
        item["_receipt_recorded"] = True
        try:
            from machina.receipts.capture import capture_tool_result

            await capture_tool_result(item, session_id)
        except Exception:
            pass

    async def record_action_joined(self, item, session_id, pending_chunks, tool_calls_made) -> None:
        result_str = item["result"]
        outcome = (
            "failed" if item.get("_failed") or str(result_str).startswith("Error:") else "completed"
        )
        await self._capture_receipt_action(item, session_id)
        await self.retire_approval(item, outcome)
        if item.get("_recorded"):
            return
        # MCH-010: the retention decision/handle must exist before publishing.
        if item.get("_artifact_view") is None and "elapsed_ms" in item:
            await self.ensure_artifact_view(item, session_id)
        redacted = _redact_result(item)
        payload = _build_payload(item, redacted, original_length=len(str(result_str)))
        await _write_chunk(self.agent, session_id, payload, redacted, pending_chunks)
        tool_calls_made.append(self.tool_entry(item))
        item["_recorded"] = True

    async def retire_approval(self, item, outcome: str) -> None:
        approval_id = item.get("_approval_id", "")
        if not approval_id or item.get("_approval_done"):
            return
        try:
            from machina.permissions.broker import permission_broker

            if await permission_broker.complete(approval_id, outcome):
                item["_approval_done"] = True
            else:
                logger.warning("Tool approval retirement was not confirmed")
        except Exception as error:
            record_failure("agent._retire_tool_approval", error)

    async def finalize_completed(
        self, planned, session_id, pending_chunks, tool_calls_made
    ) -> None:
        """Record completed actions and retry unfinished approval retirements."""
        await _await_bounded(
            self.finalize_completed_joined(planned, session_id, pending_chunks, tool_calls_made),
            label="tool_results.finalize_completed",
        )

    async def finalize_completed_joined(
        self, planned, session_id, pending_chunks, tool_calls_made
    ) -> None:
        for item in planned:
            if item["name"] is None:
                continue
            if item.get("_recorded") and (
                not item.get("_approval_id") or item.get("_approval_done")
            ):
                continue
            try:
                if item.get("_cancelled"):
                    await self.retire_approval(item, "cancelled")
                elif item.get("_denied") or "elapsed_ms" in item:
                    # Denied items were announced to the client in Phase B but
                    # only recorded by Phase D's shared tail; a batch cancelled
                    # before Phase D reached them must still land their chunk
                    # and tool_calls_made entry.
                    await self.agent._record_tool_action(
                        item, session_id, pending_chunks, tool_calls_made
                    )
            except Exception as exc:
                logger.warning(
                    "cancellation finalize failed for %s: %r", item["name"], exc, exc_info=True
                )
