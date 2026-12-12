"""Programmatic compute tool (Code Mode, zero resident schema).

Data-heavy work should not page megabytes through the model. ``compute`` runs
a short program through the same permission broker, sandbox backend, and
session-owned shell-job runner as ``terminal``: the approved digest binds the
actual language, program text, cwd, argv, and timeout, and nothing executes
outside the existing policy.

The full captured stdout/stderr is retained as a durable artifact **before**
the model sees a bounded view. The return value is printed stdout (or a
whole-line summary with an exact artifact pointer), never the retained data.
Recover it with ``artifact_read``/``artifact_search`` when needed.

Use only for data-heavy work: aggregating a CSV/JSON file, scanning a large
log, or reducing many records to a small answer. Print the answer, not the
data.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

from machina.core.exceptions import ToolError, ValidationError
from machina.observability.diagnostics import record_failure
from machina.tools.base import registry
from machina.tools.sandbox import (
    container_backend,
    is_isolated_backend,
    is_wasm_backend,
    isolation_required_error,
    runtime_args,
    validate_backend,
)

__all__ = ["build_compute_argv", "compute"]

_MAX_TIMEOUT = 300
# Retain up to the artifact store's own ceiling; a larger stream is stopped and
# recorded as upstream-truncated, never silently presented as complete.
_MAX_CAPTURE = 2_000_000
_VIEW_CHARS = 900


def _environment(language: str, input_path: str) -> dict[str, str]:
    from machina.tools.terminal import _sanitized_env

    env = _sanitized_env()
    env["MACHINA_COMPUTE_LANGUAGE"] = language
    if input_path:
        env["MACHINA_COMPUTE_INPUT"] = input_path
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def build_compute_argv(language: str, code: str, *, container: bool) -> tuple[list[str], str]:
    """Return ``(argv, shell_payload)`` for the approved execution.

    Language selection is intentionally explicit: Python uses the running
    interpreter on the host (the task venv) and ``python3`` inside a container;
    shell code is a single trusted ``sh -c`` payload, so it is bound twice
    (argv and shell_payload) into the broker digest.
    """
    if language == "python":
        executable = "python3" if container else sys.executable
        return [executable, "-c", code], ""
    if language == "node":
        return (
            ["node", "-e", code] if container or os.name != "nt" else ["node.exe", "-e", code]
        ), ""
    if language == "shell":
        if container or os.name != "nt":
            return ["/bin/sh", "-c", code], code
        return ["cmd.exe", "/d", "/s", "/c", code], code
    raise ValidationError("language must be one of: python, shell, node")


def _resolve_workdir(workdir: str) -> str:
    from machina.core.execution_context import execution_context

    candidate = Path(workdir or ".")
    if not candidate.is_absolute():
        candidate = execution_context("compute").workspace / candidate
    resolved = str(candidate.resolve())
    from machina.tools.terminal import _validate_workdir

    _validate_workdir(resolved)
    return resolved


def _resolve_input(input_path: str) -> str:
    if not input_path:
        return ""
    from machina.tools.file import resolve_path

    try:
        resolved = resolve_path(input_path)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    if not resolved.is_file():
        raise ValidationError(f"input_path is not a file: {input_path}")
    return str(resolved)


def _container_plan(args: list[str], *, workdir: str, sandbox: str) -> tuple[list[str], str | None]:
    """Wrap *args* in the configured OCI sandbox; refuse wasm/unavailable."""
    from machina.core.config import config

    if is_wasm_backend(sandbox):
        raise ValidationError("compute requires a container backend, not wasm")
    try:
        preflight = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValidationError(
            "container backend unavailable: Docker is not installed or not running"
        ) from None
    if preflight.returncode != 0:
        raise ValidationError("container backend unavailable: Docker daemon is not reachable")
    name = f"machina-compute-{uuid.uuid4().hex[:12]}"
    image = config.get("terminal_image")
    wrapped = [
        "docker",
        "run",
        *runtime_args(sandbox),
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "64",
        "--memory",
        "256m",
        "--cpus",
        "1",
        "--user",
        "65534:65534",
        "--tmpfs",
        "/tmp:rw,nosuid,size=64m",  # nosec B108 # private Docker tmpfs
        "--mount",
        f"type=bind,src={workdir},dst=/workspace",
        "--workdir",
        "/workspace",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        image,
        *args,
    ]
    return wrapped, name


def _validate_snapshot(*, argv: list[str], cwd: str, timeout: int, shell_payload: str) -> dict:
    from machina.permissions.broker import get_execution_context

    snapshot = get_execution_context()
    if not snapshot or snapshot.get("operation") != "process.exec":
        raise ValidationError("compute requires broker authorization for this exact program")
    if snapshot.get("argv") != argv:
        raise ValidationError("program differs from the broker-authorized argv")
    if str(snapshot.get("cwd")) != cwd:
        raise ValidationError("workdir differs from the broker-authorized cwd")
    if int(snapshot.get("timeout") or 0) != timeout:
        raise ValidationError("timeout differs from the broker-authorized program")
    if str(snapshot.get("shell_payload") or "") != shell_payload:
        raise ValidationError("program differs from the broker-authorized shell payload")
    return snapshot


def _bounded_view(
    output: str,
    *,
    language: str,
    returncode: int,
    artifact_id: str | None,
    truncated: bool,
) -> str:
    """Printed output if small, else a whole-line summary with a recoverable span."""
    from machina.core.line_pack import LinePointer, pack_lines

    header = (
        f"[compute {language} exit={returncode}"
        + ("; output capture truncated" if truncated else "")
        + "]"
    )
    if not output:
        return f"{header}\n(no output)"
    if len(output) <= _VIEW_CHARS:
        return f"{header}\n{output.rstrip()}"

    def pointer_for(line: str) -> LinePointer | None:
        if not artifact_id:
            return None
        start = output.find(line)
        if start < 0:
            return None
        return LinePointer("artifact", artifact_id, start, start + len(line))

    lines = output.splitlines()
    head = lines[:6]
    tail = lines[-6:]
    if artifact_id:
        note = (
            f"\n[full output retained as artifact {artifact_id}; "
            f"artifact_read pages the exact captured output]"
        )
    else:
        note = "\n[no_artifact: full output was not retained; re-run compute with a smaller result]"
    reserve = len(header) + len(note) + 3
    half = max(80, (_VIEW_CHARS - reserve) // 2)
    head_pack = pack_lines(head, half, pointer_for=pointer_for)
    tail_pack = pack_lines(
        ["…"] + tail if len(lines) > 12 else tail,
        half,
        pointer_for=pointer_for,
    )
    body = "\n".join(part for part in (head_pack.text, tail_pack.text) if part)
    view = header + ("\n" + body if body else "") + note
    # pack_lines owns both halves; this marker is a safety net, never a cut.
    if len(view) > _VIEW_CHARS:
        view = header + note
    return view


async def _run_compute(
    args: list[str],
    *,
    workdir: str,
    env: dict[str, str],
    timeout: int,
    container_name: str | None,
) -> dict[str, Any]:
    from machina.core.shell_jobs import shell_jobs
    from machina.tools.agents import current_session_id

    session_id = current_session_id.get()
    if session_id is None:
        raise ValidationError("compute requires a session-owned tool call")
    from machina.tools.terminal import _stop_container

    cleanup = (lambda: _stop_container(container_name)) if container_name else None
    job = await shell_jobs.start(
        session_id,
        args,
        workdir,
        env,
        command=" ".join(args[:2]),
        cleanup=cleanup,
        foreground=True,
        timeout=timeout,
        output_cap=_MAX_CAPTURE + 1,
    )
    result = await shell_jobs.wait_foreground(session_id, job.id)
    if not result.get("foreground", True):
        raise ToolError("compute did not run in the foreground; retry")
    if result.get("timedOut"):
        raise ToolError(f"compute timed out after {timeout}s")
    return result


@registry.register(
    name="compute",
    description=(
        "Run a short Python, shell, or Node program for data-heavy work when the "
        "answer is much smaller than the data. The full output is retained as an "
        "artifact and only printed stdout/a bounded summary is returned. Use for "
        "large CSV/JSON/log analysis; print the answer, not the data. Deferred: "
        "discover with tool_search and call through tool_invoke."
    ),
    parameters={
        "type": "object",
        "properties": {
            "language": {
                "type": "string",
                "enum": ["python", "shell", "node"],
                "description": "Program language",
            },
            "code": {
                "type": "string",
                "description": "Program text; print only the answer. Read optional input from MACHINA_COMPUTE_INPUT.",
            },
            "intent": {
                "type": "string",
                "description": "One line describing the answer being computed (stored in artifact metadata)",
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": _MAX_TIMEOUT,
                "default": 60,
                "description": "Execution deadline in seconds",
            },
            "workdir": {
                "type": "string",
                "description": "Working directory inside the workspace (default '.')",
            },
            "input_path": {
                "type": "string",
                "description": "Optional workspace file exposed to the program as MACHINA_COMPUTE_INPUT",
            },
        },
        "required": ["language", "code"],
    },
)
async def compute(
    language: str,
    code: str,
    intent: str = "",
    timeout: int = 60,
    workdir: str = ".",
    input_path: str = "",
) -> str:
    """Execute an authorized program and retain its full output as an artifact."""
    if not isinstance(code, str) or not code.strip():
        raise ValidationError("code must be a non-empty string")
    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not 1 <= timeout <= _MAX_TIMEOUT
    ):
        raise ValidationError(f"timeout must be an integer between 1 and {_MAX_TIMEOUT}")
    if not isinstance(intent, str):
        raise ValidationError("intent must be a string")
    if len(intent) > 500:
        raise ValidationError("intent must be at most 500 characters")
    if "\x00" in code:
        raise ValidationError("code must not contain a NUL byte")

    from machina.core.config import config

    sandbox = validate_backend(str(config.get("terminal_sandbox") or "disabled"))
    is_container = container_backend(sandbox)
    args, shell_payload = build_compute_argv(language, code, container=is_container)
    resolved_workdir = _resolve_workdir(workdir)
    resolved_input = _resolve_input(input_path)
    snapshot = _validate_snapshot(
        argv=args, cwd=resolved_workdir, timeout=timeout, shell_payload=shell_payload
    )
    # The broker stamps backend=sandbox whenever the execution context requires
    # isolation; an approved sandbox backend is never silently downgraded.
    mode = str(snapshot.get("mode") or "").lower()
    snap_backend = str(snapshot.get("backend") or "").lower()
    if mode == "sandbox" and not is_isolated_backend(sandbox):
        raise ValidationError(isolation_required_error(sandbox))
    if snap_backend == "sandbox" and not is_isolated_backend(sandbox):
        raise ValidationError(isolation_required_error(sandbox))

    container_name: str | None = None
    if is_container:
        args, container_name = _container_plan(args, workdir=resolved_workdir, sandbox=sandbox)
    env = _environment(language, resolved_input)

    from machina.core.artifacts import artifact_store
    from machina.core.tool_views import artifact_source_version

    try:
        result = await _run_compute(
            args,
            workdir=resolved_workdir,
            env=env,
            timeout=timeout,
            container_name=container_name,
        )
    except ToolError:
        raise
    except Exception as error:
        record_failure("compute.execute", error)
        raise ToolError(f"Error executing compute: {error}") from error

    output = str(result.get("output") or "")
    returncode = int(result.get("returncode") or 0)
    truncated = bool(result.get("truncated")) or len(output) > _MAX_CAPTURE
    if len(output) > _MAX_CAPTURE:
        output = output[-_MAX_CAPTURE:]
        truncated = True
    status = "success" if returncode == 0 and not truncated else "failed"

    agent_id, session_id = await _active_scope()
    stored = await artifact_store.store(
        "tool:compute",
        output,
        session_id=session_id,
        agent_id=agent_id,
        status=status,
        summary=(intent.strip() or f"{language} compute")[:500],
        source_version=artifact_source_version(),
        complete=not truncated,
        upstream_truncated=truncated,
    )
    artifact_id = stored["artifact_id"] if stored is not None else None
    return _bounded_view(
        output,
        language=language,
        returncode=returncode,
        artifact_id=artifact_id,
        truncated=truncated,
    )


async def _active_scope() -> tuple[str, uuid.UUID]:
    from machina.tools.agents import active_agent_scope

    return await active_agent_scope()


registry.declare_effects({"compute": ("exec",)})
