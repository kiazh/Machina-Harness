"""Exact-action HTTP continuation using the existing agent tool pipeline."""

from __future__ import annotations

from typing import Any

from machina.core.background_tasks import joined_teardown
from machina.core.execution_context import resolve_execution_context
from machina.core.models import AgentResponse, LLMResponse, StreamEvent
from machina.permissions import store
from machina.permissions.policy import build_request
from machina.permissions.tools import action_for_tool


async def resumed_request(record: dict, arguments: dict[str, Any]):
    """Rebuild every material field from live configuration and client inputs."""
    tool = record["proposal"]["tool"]
    if tool == "mcp_call":
        from machina.core.runtime import runtime_services

        await runtime_services.get_connector_service().refresh()
    spec = action_for_tool(tool, arguments, session_id=str(record["session_id"]))
    # ``action_for_tool`` may return review-only fields (edit_file's
    # ``old_text``/``count`` already fold into ``content`` and therefore into
    # the digest). ``build_request`` owns the canonical field set; passing
    # these extras used to raise TypeError and made an approved edit
    # impossible to resume over HTTP.
    request_fields = {
        "operation",
        "targets",
        "argv",
        "shell_payload",
        "cwd",
        "content",
        "capabilities",
        "network",
        "timeout",
    }
    spec = {key: value for key, value in spec.items() if key in request_fields}
    context = await resolve_execution_context(record["session_id"], tool)
    return build_request(
        **spec,
        mode=context.mode,
        backend=context.backend,
        workspace=str(context.workspace),
        tool=tool,
        agent_id=record["agent_id"],
        session_id=record["session_id"],
        turn_id=record.get("turn_id") or "",
    )


def matches_approval(request, record: dict) -> bool:
    return (
        request.session_id == record.get("session_id")
        and request.agent_id == record.get("agent_id")
        and request.digest == record.get("digest")
        and store.proposal_of(request) == record.get("proposal")
    )


async def resume_action_stream(agent, session_id, record: dict, arguments: dict):
    """Continue one reviewed tool without replaying a prompt or provider request.

    Reuse definition restrictions, broker, registry, audit, metrics, history,
    deadline, and cancellation paths. Raw arguments come from the authenticated
    client and are checked against the durable digest; they are not persisted as
    an unredacted continuation payload.
    """
    made: list[dict] = []
    response = LLMResponse(
        content="",
        model="approval-continuation",
        tool_calls=[
            {
                "id": record["request_id"],
                "type": "function",
                "function": {"name": record["proposal"]["tool"], "arguments": arguments},
            }
        ],
    )
    async with joined_teardown(
        stream=agent._execute_tool_calls_stream(response, [], made, session_id)
    ) as events:
        async for event in events:
            yield event
    pauses = [entry["needs_approval"] for entry in made if "needs_approval" in entry]
    if made:
        content = made[0].get("result_preview", "") or "continuation ended"
    else:
        content = "continuation ended"
    yield StreamEvent(
        type="done",
        response=AgentResponse(
            content=content,
            tool_calls=made,
            needs_approval=pauses,
        ),
    )
