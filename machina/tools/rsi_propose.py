"""`propose_improvement` — the agent files a self-improvement proposal.

This is how the agent proposes changes to its own skills, growth notes,
strategy, or the harness itself. Nothing is applied here: the proposal lands
in the Activity > RSI panel as a pending row. A human accepts it there, which
schedules it; the next launch runs one apply subagent per accepted proposal
under the ordinary permission broker. Declined proposals are discarded.

The tool has no broker effects because writing a proposal has no external
effect — it only records a candidate a human must still approve.
"""

from __future__ import annotations

import logging
import uuid

from machina.core.exceptions import ToolError, ValidationError
from machina.tools.agents import current_agent_id, current_session_id
from machina.tools.base import registry

logger = logging.getLogger(__name__)


@registry.register(
    name="propose_improvement",
    description=(
        "Propose a self-improvement for a human to accept or decline in the "
        "Activity > RSI panel. Use after a task when you notice a repeatable "
        "way you could do better: a new or edited skill, a growth note, a "
        "strategy change, or a change to the harness itself. Nothing is applied "
        "until the human accepts; on accept, the change runs on the next launch."
    ),
    parameters={
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["skill", "note", "strategy", "harness"],
                "description": (
                    "What the proposal changes. 'skill' = a SKILL.md package; "
                    "'note' = a persona/growth note; 'strategy' = how you "
                    "approach a task domain; 'harness' = the harness code "
                    "itself (applied as a self-checked trial)."
                ),
            },
            "title": {
                "type": "string",
                "description": "One-line summary shown in the panel.",
            },
            "rationale": {
                "type": "string",
                "description": "Why this helps, grounded in what you just observed.",
            },
            "target": {
                "type": "string",
                "description": "Optional file/skill path the change touches.",
            },
            "instruction": {
                "type": "string",
                "description": "Concrete instruction the apply subagent will follow.",
            },
            "diff": {
                "type": "string",
                "description": "Optional proposed change or unified diff for review.",
            },
        },
        "required": ["kind", "title", "rationale"],
    },
)
async def propose_improvement(
    kind: str,
    title: str,
    rationale: str,
    target: str = "",
    instruction: str = "",
    diff: str = "",
    agent_id: str = "harness",
    session_id: str | None = None,
) -> str:
    """File a human-gated self-improvement proposal.

    Returns a short confirmation; the proposal is visible in Activity > RSI.
    """
    from machina.memory.proposals import proposal_store

    resolved_agent = current_agent_id.get() or agent_id or "harness"
    resolved_session = session_id or current_session_id.get()
    source: uuid.UUID | None = None
    if resolved_session:
        try:
            source = uuid.UUID(str(resolved_session))
        except (ValueError, TypeError):
            source = None
    payload = {"target": target, "instruction": instruction}
    try:
        proposal = await proposal_store.create(
            resolved_agent,
            kind=kind,
            title=title,
            rationale=rationale,
            payload=payload,
            diff=diff,
            origin="turn",
            source_session_id=source,
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("propose_improvement failed: %s", exc)
        raise ToolError("Could not record the proposal.") from None
    return (
        f"Proposal filed ({proposal['kind']}): {proposal['title']}. "
        "It is pending in Activity > RSI; it applies only if the user accepts it."
    )


__all__ = ["propose_improvement"]
