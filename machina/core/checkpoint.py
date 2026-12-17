"""Compaction checkpoints shared by compression, prompts, and services.

Validated structured checkpoints travel alongside free-form summaries so a
compacted session retains the verbatim task, its objective, expected artifact,
constraints, read-only scope, findings with exact counts, open questions, and
next action. Incomplete checkpoints are rejected at build/extract time rather
than used silently.

``compression.py`` re-exports these names so existing callers
(``tests/test_compaction_checkpoint.py``, ``machina/services.py``) keep
working.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CHECKPOINT_VERSION",
    "TASK_BRIEF_MAX_CHARS",
    "CompactionCheckpoint",
    "bound_task_brief",
    "build_checkpoint",
    "effective_instruction",
    "extract_checkpoint",
    "render_compaction_payload",
    "render_checkpoint_lines",
    "validate_checkpoint",
]

logger = logging.getLogger(__name__)

CHECKPOINT_VERSION = 1

# The verbatim task is the single most accuracy-preserving part of a
# compaction (NVIDIA, arXiv:2611.05306, Appendix A), but it is also resident in
# every prompt until the next compaction. Bound it so a pasted log cannot turn
# the anchor into a second transcript; keep both ends because the request often
# opens with context and closes with the actual ask.
TASK_BRIEF_MAX_CHARS = 1_600


def bound_task_brief(text: str, *, limit: int = TASK_BRIEF_MAX_CHARS) -> str:
    """Bound a verbatim task brief while keeping its opening and final ask."""
    brief = str(text or "").strip()
    if limit <= 0:
        return ""
    if len(brief) <= limit:
        return brief
    marker = "\n[... task truncated ...]\n"
    if limit <= len(marker):
        return brief[:limit]
    keep = limit - len(marker)
    head = (keep * 2) // 3
    return f"{brief[:head]}{marker}{brief[-(keep - head) :]}"


@dataclass
class CompactionCheckpoint:
    """Validated structured compaction checkpoint (alongside free-form summary).

    Fields: the verbatim task brief, objective, expected artifact path, user
    constraints including an explicit read-only scope, findings WITH exact
    counts, unresolved questions, and the immediate next action. The task
    brief is optional so checkpoints written by older builds still validate;
    a forward-looking compaction should always populate it. Incomplete
    checkpoints are rejected at build/extract time rather than used silently.
    """

    objective: str
    expected_artifact: str
    constraints: list[str]
    read_only_scope: str
    findings: list[dict[str, Any]]
    unresolved_questions: list[str]
    next_action: str
    task_brief: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": CHECKPOINT_VERSION,
            "task_brief": self.task_brief,
            "objective": self.objective,
            "expected_artifact": self.expected_artifact,
            "constraints": list(self.constraints),
            "read_only_scope": self.read_only_scope,
            "findings": [dict(f) for f in self.findings],
            "unresolved_questions": list(self.unresolved_questions),
            "next_action": self.next_action,
        }


def validate_checkpoint(data: dict[str, Any]) -> dict[str, Any]:
    """Validate a checkpoint dict; raise ValueError on any incomplete part."""
    if not isinstance(data, dict):
        raise ValueError("checkpoint must be a mapping")
    required = (
        "objective",
        "expected_artifact",
        "constraints",
        "read_only_scope",
        "findings",
        "unresolved_questions",
        "next_action",
    )
    missing = [k for k in required if k not in data]
    if missing:
        raise ValueError(f"incomplete checkpoint, missing: {', '.join(missing)}")
    if not isinstance(data["objective"], str) or not data["objective"].strip():
        raise ValueError("checkpoint objective must be a non-empty string")
    if not isinstance(data["expected_artifact"], str) or not data["expected_artifact"].strip():
        raise ValueError("checkpoint expected_artifact must be a non-empty string")
    if not isinstance(data["constraints"], list) or any(
        not isinstance(c, str) for c in data["constraints"]
    ):
        raise ValueError("checkpoint constraints must be a list of strings")
    if not isinstance(data["read_only_scope"], str):
        raise ValueError("checkpoint read_only_scope must be a string")
    if not isinstance(data["findings"], list):
        raise ValueError("checkpoint findings must be a list")
    for entry in data["findings"]:
        if not isinstance(entry, dict):
            raise ValueError("checkpoint findings entries must be mappings")
        if not isinstance(entry.get("finding"), str) or not entry["finding"].strip():
            raise ValueError("checkpoint findings entries need a non-empty finding")
        count = entry.get("count")
        if type(count) is not int or count < 0:
            raise ValueError("checkpoint findings entries need an exact count (int >= 0)")
        if set(entry) - {"finding", "count"}:
            raise ValueError("checkpoint findings entries allow only finding/count keys")
    if not isinstance(data["unresolved_questions"], list) or any(
        not isinstance(q, str) for q in data["unresolved_questions"]
    ):
        raise ValueError("checkpoint unresolved_questions must be a list of strings")
    if not isinstance(data["next_action"], str) or not data["next_action"].strip():
        raise ValueError("checkpoint next_action must be a non-empty string")
    task_brief = data.get("task_brief", "")
    if not isinstance(task_brief, str):
        raise ValueError("checkpoint task_brief must be a string")
    task_brief = bound_task_brief(task_brief)
    normalized = {
        "task_brief": task_brief,
        "objective": data["objective"],
        "expected_artifact": data["expected_artifact"],
        "constraints": list(data["constraints"]),
        "read_only_scope": data["read_only_scope"],
        "findings": [{"finding": f["finding"], "count": f["count"]} for f in data["findings"]],
        "unresolved_questions": list(data["unresolved_questions"]),
        "next_action": data["next_action"],
    }
    if "version" in data:
        normalized["version"] = data["version"]
    return normalized


def build_checkpoint(
    *,
    objective: str,
    expected_artifact: str,
    constraints: list[str],
    read_only_scope: str,
    findings: list[dict[str, Any]],
    unresolved_questions: list[str],
    next_action: str,
    task_brief: str = "",
) -> dict[str, Any]:
    """Build and validate a checkpoint dict (rejects incomplete input)."""
    return validate_checkpoint(
        {
            "version": CHECKPOINT_VERSION,
            "task_brief": task_brief,
            "objective": objective,
            "expected_artifact": expected_artifact,
            "constraints": constraints,
            "read_only_scope": read_only_scope,
            "findings": findings,
            "unresolved_questions": unresolved_questions,
            "next_action": next_action,
        }
    )


def extract_checkpoint(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Extract a validated checkpoint from a compression_summary payload.

    Returns None when no checkpoint was persisted. Raises ValueError when a
    checkpoint is present but incomplete — callers must not use it silently.
    """
    if not isinstance(payload, dict) or "checkpoint" not in payload:
        return None
    data = payload["checkpoint"]
    if data is None:
        return None
    return validate_checkpoint(data)


def render_checkpoint_lines(checkpoint: dict[str, Any]) -> list[str]:
    """Deterministic rendering of a validated checkpoint (shared by prompts)."""
    validated = validate_checkpoint(checkpoint)
    lines: list[str] = []
    if validated["task_brief"]:
        lines.append(f"task: {validated['task_brief']}")
    lines.extend(
        [
            f"objective: {validated['objective']}",
            f"artifact: {validated['expected_artifact']}",
            f"constraints: {'; '.join(validated['constraints']) or '(none)'}",
            f"read-only scope: {validated['read_only_scope'] or '(none)'}",
        ]
    )
    lines.extend(
        f"finding ({finding['count']}): {finding['finding']}" for finding in validated["findings"]
    )
    if validated["unresolved_questions"]:
        lines.append("open: " + "; ".join(validated["unresolved_questions"]))
    lines.append(f"next: {validated['next_action']}")
    lines.append("Latest explicit user instruction overrides this checkpoint.")
    return lines


def render_compaction_payload(payload: dict[str, Any]) -> str:
    """Render a compaction summary payload (content + validated checkpoint).

    Shared by the prompt assembler and continuity seeding so a receipt
    summary and its checkpoint stay visible through both prompt paths.
    """
    parts: list[str] = []
    content = payload.get("content")
    if isinstance(content, str) and content:
        parts.append(content)
    checkpoint = payload.get("checkpoint")
    if isinstance(checkpoint, dict):
        try:
            lines = render_checkpoint_lines(checkpoint)
        except ValueError:
            logger.warning("invalid compaction checkpoint dropped from prompt")
        else:
            parts.append("\n".join(lines))
    if not parts:
        return f"[compression_summary] {str(payload)[:100]}"
    return "\n".join(parts)


def effective_instruction(
    checkpoint: dict[str, Any] | None, latest_instruction: str | None
) -> str | None:
    """Resolve which instruction governs: latest explicit input wins.

    Recovered checkpoint history never overrides a latest explicit user
    instruction. Returns the latest instruction when non-empty, else the
    checkpoint's next action, else None.
    """
    if isinstance(latest_instruction, str) and latest_instruction.strip():
        return latest_instruction
    if isinstance(checkpoint, dict):
        nxt = checkpoint.get("next_action")
        if isinstance(nxt, str) and nxt.strip():
            return nxt
    return None
