"""Approval-gated execution of one bounded external harness task.

Routing stays local in :mod:`machina.core.meta_harness`; this tool is the only
place that spawns an external agent harness. The permission broker sees the
``exec`` and ``delegate`` effects, so normal approval policy still applies.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

from machina import interop
from machina.core.exceptions import ToolError
from machina.core.meta_harness import route_prompt
from machina.tools.base import registry
from machina.workspace.service import active_workspace_service

_MAX_TASK_CHARS = 20_000
_MIN_TIMEOUT = 15
_MAX_TIMEOUT = 900
_DEFAULT_TIMEOUT = 120


@registry.register(
    name="harness_delegate",
    description=(
        "Run one bounded task in an installed external agent harness. Omit "
        "platform to let the local meta-harness router choose from OpenCode, "
        "Codex, and Hermes. Background jobs return immediately and keep the "
        "main agent usable; check them with harness_job. Requires normal "
        "execution approval."
    ),
    parameters={
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "The complete task or prompt for the external harness",
            },
            "platform": {
                "type": "string",
                "description": "Optional harness key: opencode, codex, or hermes",
            },
            "timeout": {
                "type": "integer",
                "minimum": _MIN_TIMEOUT,
                "maximum": _MAX_TIMEOUT,
                "description": "Deadline in seconds; defaults to 120",
            },
            "background": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Run as a background subagent and return a job id immediately "
                    "(default true). Set false to wait for the result inline."
                ),
            },
        },
        "required": ["task"],
        "additionalProperties": False,
    },
    effects=("exec", "delegate"),
)
async def harness_delegate(
    task: str,
    platform: str = "",
    timeout: int = _DEFAULT_TIMEOUT,
    background: bool = True,
) -> str:
    """Route and execute one external harness task through the bounded runner."""
    text = str(task or "").strip()
    if not text:
        raise ToolError("task must not be empty")
    if len(text) > _MAX_TASK_CHARS:
        raise ToolError(f"task must be at most {_MAX_TASK_CHARS} characters")
    try:
        seconds = int(timeout)
    except (TypeError, ValueError):
        raise ToolError("timeout must be an integer number of seconds") from None
    if not _MIN_TIMEOUT <= seconds <= _MAX_TIMEOUT:
        raise ToolError(f"timeout must be between {_MIN_TIMEOUT} and {_MAX_TIMEOUT} seconds")

    supported = interop.supported_runs()
    requested = str(platform or "").strip().lower()
    routed = False
    run_text = text
    route_payload: dict = {}
    if requested:
        if requested not in supported:
            choices = ", ".join(sorted(supported))
            raise ToolError(f"unsupported harness {requested!r}; choose one of: {choices}")
    else:
        route = route_prompt(text)
        route_payload = {
            "primary": route.primary,
            "mode": route.mode,
            "confidence": round(route.confidence, 4),
            "steps": [step.to_dict() for step in route.steps],
        }
        routed = True
        if route.mode != "external" or route.primary == "machina":
            raise ToolError(
                "the local router found no reliable external harness route; "
                "call harness_delegate with an explicit platform if you want to override it"
            )
        requested = route.primary
        if requested not in supported:
            raise ToolError(f"routed harness {requested!r} has no headless run command")
        if len(route.steps) > 1:
            external_steps = [step for step in route.steps if step.mode == "external"]
            selected = max(external_steps, key=lambda step: step.confidence)
            run_text = selected.intent

    service = active_workspace_service()
    identity = service.identity if service is not None else None
    cwd = Path(identity.resolved_root) if identity is not None else None
    if background:
        from machina.core import harness_jobs
        from machina.tools.agents import current_session_id

        session_id = current_session_id.get()
        if session_id:
            try:
                job = await harness_jobs.start(
                    session_id=str(session_id),
                    platform=requested,
                    task=run_text,
                    timeout=float(seconds),
                    cwd=cwd,
                )
            except ValueError as error:
                raise ToolError(str(error)) from None
            from machina.core.provider import audit_log

            audit_log(
                "harness_delegate",
                platform=requested,
                routed=routed,
                background=True,
                job_id=job["id"],
                timeout_s=seconds,
            )
            return json.dumps(
                {
                    "status": "started",
                    "job_id": job["id"],
                    "platform": requested,
                    "task": run_text,
                    "routed": routed,
                    "selected_intent": run_text if routed else None,
                    "route": route_payload,
                    "message": (
                        "Running in the background. Keep working; check it with "
                        "harness_job(action='status', job_id=...) or the Activity tab."
                    ),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
    started = time.perf_counter()
    cancel_event = threading.Event()
    run_task_future = asyncio.ensure_future(
        asyncio.to_thread(
            interop.run_task,
            requested,
            run_text,
            timeout=float(seconds),
            cwd=cwd,
            cancel_event=cancel_event,
        )
    )
    try:
        run_result = await run_task_future
    except asyncio.CancelledError:
        # The tool wrapper's 30 s deadline must stop the external process, not
        # merely detach the thread and let it keep editing the workspace.
        cancel_event.set()
        from machina.core.background_tasks import await_joined_bounded

        await await_joined_bounded(run_task_future, timeout=5.0, label="harness_delegate")
        raise
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    from machina.core.provider import audit_log

    audit_log(
        "harness_delegate",
        platform=requested,
        routed=routed,
        ok=bool(run_result.ok),
        exit_code=run_result.exit_code,
        elapsed_ms=round(elapsed_ms, 1),
        timeout_s=seconds,
    )
    payload = {
        "platform": run_result.platform,
        "command": run_result.command,
        "exit_code": run_result.exit_code,
        "ok": run_result.ok,
        "stdout": run_result.stdout,
        "stderr": run_result.stderr,
        "unsupported_reason": run_result.unsupported_reason,
        "routed": routed,
        "selected_intent": run_text if routed else None,
        "route": route_payload,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


@registry.register(
    name="harness_job",
    description=(
        "Check background external-harness jobs started by harness_delegate. "
        "List this session's jobs or read one job's status and bounded output."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "status", "wait"],
                "default": "list",
                "description": "list this session's jobs, read one job, or wait for it",
            },
            "job_id": {
                "type": "string",
                "description": "Job id returned by harness_delegate (status/wait)",
            },
            "wait_seconds": {
                "type": "integer",
                "minimum": 1,
                "maximum": 300,
                "default": 120,
                "description": "Maximum seconds to wait for action=wait",
            },
        },
        "additionalProperties": False,
    },
)
async def harness_job(action: str = "list", job_id: str = "", wait_seconds: int = 120) -> str:
    """Read background harness jobs for the active session (never spawns)."""
    from machina.core import harness_jobs
    from machina.tools.agents import current_session_id

    session_id = current_session_id.get()
    if session_id is None:
        raise ToolError("harness_job requires an owned active session")
    mode = str(action or "list").strip().lower()
    if mode == "list":
        return json.dumps(
            {"jobs": harness_jobs.list_jobs(str(session_id))},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if mode not in {"status", "wait"}:
        raise ToolError("action must be list, status, or wait")
    identifier = str(job_id or "").strip()
    if not identifier:
        raise ToolError(f"job_id is required for action={mode}")
    job = harness_jobs.get(identifier)
    if job is None or str(job.get("owner_session_id")) != str(session_id):
        raise ToolError("background harness job not found in this session")
    if mode == "wait":
        try:
            seconds = int(wait_seconds)
        except (TypeError, ValueError):
            raise ToolError("wait_seconds must be an integer") from None
        if not 1 <= seconds <= 300:
            raise ToolError("wait_seconds must be between 1 and 300")
        deadline = time.monotonic() + seconds
        while job is not None and job.get("status") == "running" and time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            job = harness_jobs.get(identifier)
    return json.dumps(job, ensure_ascii=False, separators=(",", ":"))
