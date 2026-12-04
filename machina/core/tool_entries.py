"""Build the ``tool_calls_made`` entry for a finished tool action.

The entry is the public accounting shape carried by ``AgentResponse`` and the
transcript: it keeps the tool name, arguments, a bounded preview, the typed
outcome, and every typed side-channel (return code, approvals, delegation or
parent-question spend, queued worker status). Terminal evidence is classified
separately and never substitutes for the typed outcome.
"""

from __future__ import annotations

from typing import Any

from machina.core.agent_support import tool_outcome

__all__ = ["build_tool_entry"]


def build_tool_entry(item: dict[str, Any]) -> dict[str, Any]:
    """Return the accounting entry for one finished tool item."""
    result_str = item["result"]
    entry: dict[str, Any] = {
        "tool": item["name"],
        "args": item["args"],
        "result_preview": result_str[:200],
        "outcome": tool_outcome(item),
    }
    returncode = item.get("returncode", getattr(result_str, "returncode", None))
    if isinstance(returncode, int):
        entry["returncode"] = returncode
    if item["name"] == "terminal" and entry["outcome"] in {"completed", "failed"}:
        from machina.core.terminal_evidence import pytest_evidence

        evidence = pytest_evidence(item["args"], result_str, returncode)
        if evidence is not None:
            entry["pytest_evidence"] = evidence
    # AH-AUDIT-022: typed pause marker travels with the entry so
    # schedulers/transports never parse prose to detect pauses.
    if item.get("_needs_approval"):
        entry["needs_approval"] = item["_needs_approval"]
    if item.get("_needs_approvals"):
        entry["needs_approvals"] = item["_needs_approvals"]
        entry["needs_approval"] = item["_needs_approvals"][0]
    if item.get("_delegated_tokens"):
        entry["delegated_tokens"] = item["_delegated_tokens"]
    if item["name"] == "delegate" and item.get("_delegation_status") == "queued":
        entry["worker_queued"] = True
    if item.get("_parent_question_tokens"):
        entry["parent_question_tokens"] = item["_parent_question_tokens"]
    return entry
