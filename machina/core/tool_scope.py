"""ContextVar and approval scope around one tool invocation.

The executor binds caller identity for every tool, publishes authority, runs
the authorization/execution pair (inside a parent-question channel for
delegation), and then unwinds the window in the original order: broker
execution context, authority token, caller identity. Optional cleanup failures
are reported without masking the tool's primary outcome.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from machina.observability.diagnostics import record_failure

__all__ = ["clear_tool_scope", "invoke_with_parent_questions"]


class ScopedRun(Protocol):
    tool_name: str
    tool_args: dict[str, Any]
    session_id: Any
    item: dict[str, Any]
    authority_token: Any


async def invoke_with_parent_questions(
    agent: Any,
    run: ScopedRun,
    call: Callable[[], Awaitable[bool]],
) -> bool:
    """Run *call* inside the delegation question scope when one applies."""
    if run.tool_name not in {"delegate", "delegate_status"}:
        return await call()
    from machina.core.parent_questions import parent_question_scope

    with parent_question_scope(
        agent,
        run.session_id,
        str(run.tool_args.get("task", "")),
        worker=(
            run.tool_args.get("child_session_id") if run.tool_name == "delegate_status" else None
        ),
    ) as questions:
        try:
            return await call()
        finally:
            if questions:
                await questions.finish()
                if questions.tokens:
                    run.item["_parent_question_tokens"] = questions.tokens


def clear_tool_scope(run: ScopedRun) -> None:
    """End the guard+execute window and restore the inherited authority."""
    try:
        # AH-AUDIT-002: a later tool call must not inherit this approval's
        # execution-context snapshot.
        from machina.permissions.broker import clear_execution_context

        clear_execution_context()
    except Exception as error:
        record_failure("agent._execute_tool_calls_stream", error)
    try:
        if run.authority_token is not None:
            from machina.core.agent_factory import parent_authority_var

            parent_authority_var.reset(run.authority_token)
    except Exception as error:
        record_failure("agent._execute_tool_calls_stream", error)
