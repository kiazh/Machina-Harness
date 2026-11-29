"""Post-execution outcome notes for one tool run.

These are typed, additive observations kept outside the result string: RSI skill
activation and the resident contact-email masking that keeps the operator's
address out of events, hooks, artifacts, and history.
"""

from __future__ import annotations

from typing import Any

from machina.core.rsi_context import rsi_skills as _rsi_skills

__all__ = ["mask_turn_contact", "note_skill_read"]


def note_skill_read(
    tool_name: str,
    result: Any,
    tool_args: dict[str, Any],
    *,
    failed: bool,
) -> None:
    """Record a successfully read skill in the turn's RSI context."""
    skills = _rsi_skills.get()
    if (
        tool_name == "skill_read"
        and not failed
        and str(result).startswith("Skill ")
        and skills is not None
        and len(skills) < 200
    ):
        skills.append(tool_args.get("skill_name", ""))


def mask_turn_contact(item: dict[str, Any], tool_name: str) -> None:
    """Keep the saved contact address private to the current model turn."""
    if tool_name == "resident_contact_email" and not item["_failed"]:
        # Tool events, hooks, artifact storage and history receive only the
        # receipt; the raw address stays in this private field for the turn.
        item["_turn_contact"] = item["result"]
        item["result"] = "Checked the operator’s saved contact email for this turn."
