"""Write a reviewed OpenSpec change and index its task list."""

from __future__ import annotations

import json

from machina.plan import service
from machina.tools.base import registry


@registry.register(
    name="plan_write",
    description=(
        "Create or update an OpenSpec change under openspec/changes/<id>/: "
        "proposal.md, optional design.md, one delta spec per capability, and "
        "tasks.md. The change is written as a draft and indexed for the Work "
        "view. Only change-scoped paths are written and the call needs approval. "
        "Set skip_specs=true only when the change has no behavior delta."
    ),
    parameters={
        "type": "object",
        "properties": {
            "change_id": {
                "type": "string",
                "description": "Lowercase change slug, e.g. plan-work-graph",
            },
            "title": {"type": "string", "description": "Human-readable change title"},
            "summary": {
                "type": "string",
                "description": "One-paragraph summary for the Work view",
            },
            "proposal": {
                "type": "string",
                "description": "Full proposal.md content. Start with # Title.",
            },
            "design": {
                "type": "string",
                "description": "Optional design.md content",
            },
            "specs": {
                "type": "object",
                "description": (
                    "Capability ID to delta spec markdown. Each spec needs "
                    "ADDED/MODIFIED/REMOVED/RENAMED Requirements and scenarios."
                ),
                "additionalProperties": {"type": "string"},
            },
            "tasks": {
                "type": "array",
                "description": (
                    "Ordered task slices. A string is a title; an object may add "
                    "detail and acceptance scenario names."
                ),
                "items": {
                    "anyOf": [
                        {"type": "string"},
                        {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "detail": {"type": "string"},
                                "acceptance": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "depends_on": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Titles of tasks that must be done first",
                                },
                                "agent": {
                                    "type": "string",
                                    "description": "Agent role for this task, default harness",
                                },
                                "verify": {
                                    "type": "string",
                                    "description": "Command or check the worker should run",
                                },
                            },
                            "required": ["title"],
                        },
                    ]
                },
            },
            "skip_specs": {
                "type": "boolean",
                "description": "Create .openspec.yaml with skip_specs: true",
            },
        },
        "required": ["change_id", "title", "proposal"],
    },
    effects=("fs.write",),
)
async def plan_write(
    change_id: str,
    title: str,
    proposal: str,
    summary: str = "",
    design: str = "",
    specs: dict[str, str] | None = None,
    tasks: list[object] | None = None,
    skip_specs: bool = False,
) -> str:
    from machina.core.exceptions import ToolError
    from machina.tools.agents import current_session_id

    session_id = current_session_id.get()
    if session_id is not None:
        try:
            from machina.core.team_mesh import root_session

            session_id = await root_session(session_id)
        except Exception:
            # A fork or a run without a readable session still owns its plan;
            # the current id remains the best available scope.
            pass
    try:
        result = await service.write_change(
            change_id,
            title,
            proposal,
            summary=summary,
            design=design,
            specs=specs or {},
            tasks=tasks or [],
            skip_specs=skip_specs,
            created_by="agent",
            session_id=session_id,
        )
    except ValueError as error:
        raise ToolError(str(error)) from error
    return json.dumps(result, ensure_ascii=False)
