"""Interop harness handlers: detect, register, and delegate tasks.

Delegates directly to ``machina.interop`` in this process (that module is
stdlib-only and import-light; the child-process leaf binds lazily). Detection,
enable/disable and task delegation spawn platform CLIs under bounded
deadlines, so the blocking work runs on a worker thread — the gateway event
loop stays responsive for turns while a probe is in flight.

``interop.enable`` / ``interop.disable`` return the full ``ActionResult``
payload. A platform-side failure (``ok=False``) is reported honestly instead
of raised, so the UI can show the message, steps, and verification; only
client input errors (unknown platform, bad scope) use the shared
INVALID_PARAMS style.

The newer surface (:func:`interop_list`, :func:`interop_run`) drives the TUI
``/harnesses`` menu: list every supported harness with a runnability hint, and
run one prompt inside a harness. Both reach the frozen ``machina.interop``
run surface through module-level indirections (:func:`supported_runs`,
:func:`run_task`, :func:`state_path`) so this feature module imports and tests
without the optional run support present, and so stubbing them is the only
place a harness CLI could ever be spawned.
"""

from __future__ import annotations

import asyncio
import re
import threading
import time
from contextvars import ContextVar
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from machina.core.execution_context import configured_workspace
from machina.core.provider import audit_log
from machina.gateway.errors import INVALID_PARAMS, NOT_FOUND, RpcError
from machina.gateway.features._common import (
    _bool,
    _int,
    _require_local_transport,
    _str,
    _uuid,
)
from machina.interop import (
    DetectResult,
    PlatformSpec,
    UnknownPlatform,
    detect,
    detect_cached,
    detect_parallel,
    disable,
    enable,
    resolve_platform,
)
from machina.interop import (
    run_supported as _platform_run_supported,
)

if TYPE_CHECKING:
    from machina.core.models import Session
    from machina.gateway.server import Gateway

# The full ``detect`` symbol remains the test/legacy seam. Production uses the
# cached/parallel path; when a caller replaces this module-level function, the
# compatibility path below honors it instead of silently bypassing the stub.
_ORIGINAL_DETECT = detect

#: Bounds for the ``interop.run`` payload (bounded output contract).
MAX_RUN_STDOUT_CHARS = 32_000
MAX_RUN_STDERR_CHARS = 8_000
MAX_RUN_PROMPT_CHARS = 8_000
MAX_RUN_TIMEOUT_SECONDS = 900.0
DEFAULT_RUN_TIMEOUT_SECONDS = 300.0
_operation_cancel: ContextVar[threading.Event | None] = ContextVar("interop_cancel", default=None)

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


def _platform(platform: str) -> PlatformSpec:
    """Resolve *platform* or raise the registered INVALID_PARAMS error."""
    try:
        return resolve_platform(platform)
    except UnknownPlatform as error:
        raise RpcError(INVALID_PARAMS, str(error)) from None


def supported_runs() -> dict[str, str]:
    """Platform -> human description of the prompt it runs (frozen H1 surface).

    Bound lazily so this module imports even when the run surface is absent;
    tests stub this name (the ``machina.interop`` external-process boundary).
    """
    from machina import interop as module

    return module.supported_runs()


def run_task(
    platform: str,
    prompt: str,
    *,
    timeout: float = DEFAULT_RUN_TIMEOUT_SECONDS,
    cwd: Path | None = None,
    cancel_event: threading.Event | None = None,
) -> Any:
    """Delegate one prompt into *platform* (frozen H1 surface, bound lazily).

    Returns ``machina.interop``'s ``RunResult``; read field-by-field so a shape
    drift degrades to an honest empty result instead of an internal error.
    """
    from machina import interop as module

    if cancel_event is not None:
        return module.run_task(
            platform, prompt, timeout=timeout, cwd=cwd, cancel_event=cancel_event
        )
    if cwd is None:
        return module.run_task(platform, prompt, timeout=timeout)
    return module.run_task(platform, prompt, timeout=timeout, cwd=cwd)


def state_path() -> Any:
    """The interop state file path (frozen H1 state reader, bound lazily)."""
    from machina import interop as module

    return module.state_path()


def _redact(text: str) -> str:
    """ANSI-stripped, secret-redacted text (never trust CLI output)."""
    text = _ANSI_RE.sub("", text or "").strip()
    try:
        from machina.memory.redaction import redact_secrets

        return redact_secrets(text).text
    except Exception:
        return "[redaction unavailable]"


def _workspace_cwd(session: Session) -> Path:
    """Resolve the session workspace for a harness child.

    A session without an explicit pin (a plain chat) uses the configured
    gateway workspace. An explicit absolute pin still wins; a missing or
    relative pin is normalized against the configured root, and only an
    unavailable pinned folder asks the user to select it again.
    """
    from machina.gateway.features.desktop_workspace import WORKSPACE_STATE_KEY

    pinned = session.state.get(WORKSPACE_STATE_KEY)
    fallback = configured_workspace()
    if pinned is None:
        if fallback.is_dir():
            return fallback.resolve()
        raise RpcError(INVALID_PARAMS, "No workspace is available; open a folder first")
    if not isinstance(pinned, str) or not pinned.strip():
        raise RpcError(INVALID_PARAMS, "Session workspace is invalid; select its folder again")
    candidate = Path(pinned).expanduser()
    if not candidate.is_absolute():
        # Legacy/relative pins: resolve against the configured root instead
        # of bricking every harness call for the session.
        candidate = (fallback / candidate).resolve()
    try:
        root = candidate.resolve(strict=True)
        if not root.is_dir():
            raise OSError("not a directory")
    except (OSError, ValueError, RuntimeError):
        raise RpcError(
            INVALID_PARAMS, "Session workspace is unavailable; select its folder again"
        ) from None
    return root


def _bounded(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len("\n[truncated]"))] + "\n[truncated]"


def _run_scope(result: DetectResult) -> str | None:
    """Current registration scope, tolerating either detect shape."""
    scope = getattr(result, "scope", None)
    if scope:
        return str(scope)
    state_scope = getattr(result, "state_scope", None)
    if state_scope:
        return str(state_scope)
    scopes = getattr(result, "scopes", None)
    return ", ".join(scopes) if scopes else None


def _command_text(command: Any) -> str:
    if isinstance(command, (list, tuple)):
        return " ".join(str(part) for part in command)
    return "" if command is None else str(command)


def _exit_code(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _run_timeout(params: dict[str, Any]) -> float:
    value = params.get("timeout")
    if value is None:
        return DEFAULT_RUN_TIMEOUT_SECONDS
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RpcError(INVALID_PARAMS, "timeout must be a number of seconds")
    timeout = float(value)
    if not 1.0 <= timeout <= MAX_RUN_TIMEOUT_SECONDS:
        raise RpcError(
            INVALID_PARAMS,
            f"timeout must be between 1 and {int(MAX_RUN_TIMEOUT_SECONDS)} seconds",
        )
    return timeout


def _row(result: DetectResult) -> dict[str, Any]:
    """One explicit JSON-safe status row (no binary paths, no secrets)."""
    scope = result.state_scope or (", ".join(result.scopes) if result.scopes else None)
    row = {
        "platform": result.platform,
        "label": result.label,
        "installed": bool(result.installed),
        "version": result.version,
        "running": bool(result.running),
        "registered": bool(result.registered),
        "enabled": None if result.enabled is None else bool(result.enabled),
        "scope": scope,
        "notes": list(result.notes),
    }
    authenticated = getattr(result, "authenticated", None)
    if authenticated is not None:
        row["authenticated"] = bool(authenticated)
    auth_method = getattr(result, "auth_method", None)
    if auth_method:
        row["authMethod"] = str(auth_method)
    auth_required = getattr(result, "auth_required", None)
    if auth_required is not None:
        row["authRequired"] = bool(auth_required)
    return row


async def interop_status(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Harness state: fast cached snapshot unless ``refresh`` is explicitly true.

    The live probe path is parallel and bounded, but a cold Hermes CLI probe
    can still take seconds. The default returns the spawn-free snapshot and
    refreshes the live cache in the background; ``refresh=true`` is the
    explicit full live check.
    """
    started = time.perf_counter()
    refresh = _bool(params, "refresh")
    legacy = detect is not _ORIGINAL_DETECT
    if legacy:
        results = await asyncio.to_thread(detect)
        meta = {"cached": False, "checked_at": None, "refreshing": False}
    elif refresh:
        results = await asyncio.to_thread(detect_parallel)
        meta = {
            "cached": False,
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "refreshing": False,
        }
    else:
        results, meta = await asyncio.to_thread(lambda: detect_cached(refresh=True))
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    audit_log(
        "interop_status",
        elapsed_ms=round(elapsed_ms, 1),
        platforms=len(results),
        refresh=refresh,
        cached=bool(meta.get("cached")),
        refreshing=bool(meta.get("refreshing")),
    )
    payload = {"platforms": [_row(result) for result in results.values()]}
    if not legacy:
        payload.update(
            {
                "cached": bool(meta.get("cached")),
                "checkedAt": meta.get("checked_at"),
                "refreshing": bool(meta.get("refreshing")),
            }
        )
    return payload


async def interop_enable(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Idempotently register Machina's MCP server with one harness."""
    spec = _platform(_str(params, "platform", max_len=32))
    scope = _str(params, "scope", required=False, max_len=16).lower() or "project"
    if scope not in ("project", "global"):
        raise RpcError(INVALID_PARAMS, "scope must be project|global")
    dry_run = _bool(params, "dry_run")
    result = await asyncio.to_thread(enable, spec.key, scope=scope, dry_run=dry_run)
    return asdict(result)


async def interop_disable(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Remove the registration where the platform CLI supports it."""
    spec = _platform(_str(params, "platform", max_len=32))
    result = await asyncio.to_thread(disable, spec.key)
    return asdict(result)


async def interop_list(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Every supported harness with its live state and runnability hint.

    One on-demand detection pass (bounded probes run on a worker thread), plus
    the frozen ``supported_runs`` map deciding which harnesses the UI may offer
    to run a task in. ``stateFile`` is the shared interop state path so the TUI
    can show where registration state lives. ``runTimeoutSeconds`` is the
    deadline ``interop.run`` applies by default, surfaced so the UI can align
    its client clock with the backend instead of timing out a still-running
    harness (finding H22).
    """
    started = time.perf_counter()
    legacy = detect is not _ORIGINAL_DETECT
    if legacy:
        results = await asyncio.to_thread(detect)
        runs = await asyncio.to_thread(supported_runs)
        meta = {"cached": False, "checked_at": None, "refreshing": False}
    else:
        detected, runs = await asyncio.to_thread(
            lambda: (detect_cached(refresh=True), supported_runs())
        )
        results, meta = detected
    harnesses = []
    for result in results.values():
        hint = runs.get(result.platform)
        if hint is not None and not _platform_run_supported(result.platform):
            hint = None
        row = {
            "key": result.platform,
            "label": result.label,
            "installed": bool(result.installed),
            "version": result.version,
            "running": bool(result.running),
            "registered": bool(result.registered),
            "scope": _run_scope(result),
            "runSupported": hint is not None,
            "runHint": hint,
        }
        authenticated = getattr(result, "authenticated", None)
        if authenticated is not None:
            row["authenticated"] = bool(authenticated)
        auth_method = getattr(result, "auth_method", None)
        if auth_method:
            row["authMethod"] = str(auth_method)
        auth_required = getattr(result, "auth_required", None)
        if auth_required is not None:
            row["authRequired"] = bool(auth_required)
        harnesses.append(row)
    state_file = await asyncio.to_thread(state_path)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    audit_log(
        "interop_list",
        elapsed_ms=round(elapsed_ms, 1),
        cached=bool(meta.get("cached")),
        refreshing=bool(meta.get("refreshing")),
        platforms=len(harnesses),
    )
    payload = {
        "harnesses": harnesses,
        "stateFile": str(state_file) if state_file else None,
        "runTimeoutSeconds": DEFAULT_RUN_TIMEOUT_SECONDS,
    }
    if not legacy:
        payload.update(
            {
                "cached": bool(meta.get("cached")),
                "checkedAt": meta.get("checked_at"),
                "refreshing": bool(meta.get("refreshing")),
            }
        )
    return payload


async def interop_run(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Delegate one prompt into an external harness, bounded and redacted.

    The blocking child process runs on a worker thread. The returned payload is
    intentionally narrow — ``ok``, ``exitCode``, ``command``, ``stdout``,
    ``stderr`` and an optional ``unsupportedReason`` — with stdout/stderr
    capped and both redacted so CLI diagnostics cannot leak a credential.
    """
    _require_local_transport(gw, "interop.run")
    spec = _platform(_str(params, "platform", max_len=32))
    prompt = _str(params, "prompt", max_len=MAX_RUN_PROMPT_CHARS)
    timeout = _run_timeout(params)
    options: dict[str, Any] = {"timeout": timeout}
    session_id = params.get("sessionId")
    if session_id is not None:
        gw.require_db()
        options["cwd"] = _workspace_cwd(await gw.get_session(params))
    if _bool(params, "background"):
        if session_id is None:
            raise RpcError(INVALID_PARAMS, "background harness runs require a sessionId")
        from machina.core import harness_jobs

        try:
            job = await harness_jobs.start(
                session_id=str(session_id),
                platform=spec.key,
                task=prompt,
                timeout=float(timeout),
                cwd=options.get("cwd"),
            )
        except ValueError as exc:
            raise RpcError(INVALID_PARAMS, str(exc)) from None
        return {
            "background": True,
            "status": "started",
            "jobId": job["id"],
            "platform": spec.key,
            "timeout": timeout,
        }
    from machina.core.harness_communications import (
        async_finish_exchange,
        async_start_exchange,
    )

    exchange = await async_start_exchange(
        method="interop.run",
        transport="cli",
        direction="outgoing",
        payload={"platform": spec.key, "prompt": prompt, "timeout": timeout},
        harness=spec.key,
        session_id=params.get("sessionId"),
    )
    try:
        payload = await _run_harness(spec.key, prompt, options)
    except asyncio.CancelledError:
        # The existing worker cancellation path joins process teardown before
        # this settlement is observed, so the transcript never claims an
        # active child is already retired.
        await async_finish_exchange(
            exchange,
            method="interop.run",
            transport="cli",
            direction="incoming",
            payload={"status": "cancelled"},
            status="cancelled",
            harness=spec.key,
            session_id=params.get("sessionId"),
        )
        raise
    except Exception as exc:
        await async_finish_exchange(
            exchange,
            method="interop.run",
            transport="cli",
            direction="incoming",
            payload={"error": str(exc)},
            status="failed",
            harness=spec.key,
            session_id=params.get("sessionId"),
        )
        raise
    await async_finish_exchange(
        exchange,
        method="interop.run",
        transport="cli",
        direction="incoming",
        payload=payload,
        harness=spec.key,
        session_id=params.get("sessionId"),
    )
    return payload


async def _run_harness(platform: str, prompt: str, options: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    cancellation = _operation_cancel.get()
    if cancellation is None:
        result = await asyncio.to_thread(run_task, platform, prompt, **options)
    else:
        options["cancel_event"] = cancellation
        # An executor Future is not a Task: the process entry point's blanket
        # task retirement cannot cancel and detach this completion observer.
        worker = asyncio.get_running_loop().run_in_executor(
            None, partial(run_task, platform, prompt, **options)
        )
        interrupted = False
        while True:
            try:
                result = await asyncio.shield(worker)
                break
            except asyncio.CancelledError:
                interrupted = True
                cancellation.set()
                # Joining the actual worker preserves session ownership until
                # kill-tree/pipe teardown finishes, including repeated shutdown.
        if interrupted:
            raise asyncio.CancelledError
    unsupported = getattr(result, "unsupported_reason", None)
    payload = {
        "ok": bool(getattr(result, "ok", False)),
        "exitCode": _exit_code(getattr(result, "exit_code", None)),
        "command": _redact(_command_text(getattr(result, "command", None))),
        "stdout": _bounded(_redact(getattr(result, "stdout", "") or ""), MAX_RUN_STDOUT_CHARS),
        "stderr": _bounded(_redact(getattr(result, "stderr", "") or ""), MAX_RUN_STDERR_CHARS),
        "unsupportedReason": str(unsupported) if unsupported else None,
    }
    audit_log(
        "interop_run",
        platform=platform,
        ok=payload["ok"],
        exit_code=payload["exitCode"],
        unsupported=bool(unsupported),
        elapsed_ms=round((time.perf_counter() - started) * 1000.0, 1),
    )
    return payload


async def interop_jobs(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """List background harness jobs or stop a run owned by the selected session."""
    from machina.core import harness_jobs

    if "stopJobId" in params:
        _require_local_transport(gw, "interop.jobs stop")
        session = str(_uuid(params, "sessionId"))
        job_id = _str(params, "stopJobId", max_len=12)
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            raise RpcError(INVALID_PARAMS, "stopJobId must be a Harness job identifier")
        job = await harness_jobs.stop(session, job_id)
        if job is None:
            raise RpcError(NOT_FOUND, "Harness job not found in this session")
        return {"job": job}
    session = str(_uuid(params, "sessionId")) if params.get("sessionId") is not None else None
    return {"jobs": harness_jobs.list_jobs(session)}


async def interop_communications(gw: Gateway, params: dict[str, Any]) -> dict[str, Any]:
    """Read real, locally retained MCP and harness traffic without a model call."""
    from machina.core.harness_communications import CommunicationsStore

    limit = _int(params, "limit", 100, 1, 200)
    cursor = _str(params, "cursor", required=False, max_len=20) or None
    if cursor is not None and (
        not cursor.isascii() or not cursor.isdecimal() or int(cursor) > 2**63 - 1
    ):
        raise RpcError(INVALID_PARAMS, "cursor must be a non-negative event ID")
    session = str(_uuid(params, "sessionId")) if params.get("sessionId") is not None else None
    harness = _str(params, "harness", required=False, max_len=100) or None
    return await asyncio.to_thread(
        CommunicationsStore().list,
        limit=limit,
        cursor=cursor,
        session_id=session,
        harness=harness,
    )
