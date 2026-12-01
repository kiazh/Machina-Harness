"""Terminal tool — execute shell commands securely."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from machina.core import child_process
from machina.core.config import config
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

logger = logging.getLogger(__name__)
MAX_OUTPUT_CHARS = 64_000

_NETWORK_URL_RE = re.compile(r"https?://[^\s'\"`]+", re.IGNORECASE)
_NETWORK_COMMAND_RE = re.compile(
    r"(?:"
    r"\bcurl\b|\bwget\b|"
    r"\bgit\s+(?:fetch|pull|clone|push|remote\s+(?:add|set-url))\b|"
    r"\b(?:pip|pip3)\s+(?:install|download|index|wheel)\b|"
    r"\bpython(?:3)?\s+-m\s+pip\s+(?:install|download|index|wheel)\b|"
    r"\b(?:npm|pnpm|yarn)\s+(?:install|add|update|view|info)\b|"
    r"\b(?:apt|apt-get|brew|choco|winget)\s+(?:install|update)\b|"
    r"\b(?:go|cargo)\s+(?:get|install)\b|"
    r"\b(?:urllib|requests|httpx|aiohttp|http\.client|socket)\b|"
    r"\b(?:Invoke-WebRequest|Invoke-RestMethod|iwr|irm)\b|"
    r"\bgh\s+(?:api|repo|pr|issue|release)\b"
    r")",
    re.IGNORECASE,
)


def _is_local_network_url(url: str) -> bool:
    """Local test fixtures are not the external-source leak we guard against."""
    try:
        host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    except ValueError:
        return False
    return host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost")


def _command_uses_external_network(command: str) -> bool:
    """Best-effort shell-level guard for repair turns.

    This is intentionally narrower than a security sandbox: it stops the common
    source-fetching paths (curl, wget, VCS/pip/npm, urllib, and PowerShell web
    cmdlets) while allowing localhost fixtures used by tests.
    """
    if not command:
        return False
    urls = [match.group(0) for match in _NETWORK_URL_RE.finditer(command)]
    if any(not _is_local_network_url(url) for url in urls):
        return True
    # A localhost fixture request is allowed; a network command without a URL
    # (curl/wget, package install, VCS fetch) is not.
    if urls:
        return False
    return bool(_NETWORK_COMMAND_RE.search(command))


class CommandOutput(str):
    """String-compatible output with the actual subprocess completion status."""

    def __new__(cls, text: str, *, returncode: int, truncated: bool = False):
        instance = super().__new__(cls, text)
        instance.is_error = returncode != 0 or truncated
        instance.returncode = returncode
        return instance


# Allowlist of safe commands — intentionally narrow
# Removed: python, pip, npm, node, curl, wget, rm, cp, mv (command injection risk)
ALLOWED_COMMANDS = frozenset(
    {
        "git",
        "ls",
        "cat",
        "grep",
        "find",
        "pytest",
        "echo",
        "pwd",
        "mkdir",
        "touch",
        "head",
        "tail",
        "wc",
        "diff",
    }
)

# A command may only see the configured workspace, never the whole home
# directory or a system temporary directory that may contain credentials.
# Kept as public module configuration (operators/tests read it); workdir
# validation itself uses the canonical execution-context workspace below.
ALLOWED_WORKDIR_PREFIXES = (str(Path(config.get("machina_home") or Path.cwd()).resolve()),)

# Argument blocklist: git aliases, find -exec, and test-runner overrides can
# escape the command allowlist (e.g. `find . -exec`, `git -c`, `pytest -o`).
_BLOCKED_ARGS = frozenset({"-exec", "-execdir", "-delete", "-c", "-C", "--config", "-o"})


def _allowed_workdir_prefixes() -> tuple[str, ...]:
    from machina.core.execution_context import execution_context

    # The canonical execution-context workspace is authoritative; the public
    # operator/test configuration stays additive for compatibility.
    prefixes = [str(execution_context("terminal").workspace), *ALLOWED_WORKDIR_PREFIXES]
    return tuple(dict.fromkeys(prefixes))


def _validate_blocked_args(args: list[str]) -> None:
    for arg in args[1:]:
        if arg in _BLOCKED_ARGS or arg.startswith("--config="):
            raise ValidationError(f"argument '{arg}' is not allowed")


def _validate_workdir(workdir: str) -> None:
    """Validate that workdir is within allowed paths. Raises ValidationError if not."""
    resolved = Path(workdir or ".").resolve()
    for prefix in _allowed_workdir_prefixes():
        if prefix and resolved.is_relative_to(Path(prefix).resolve()):
            return
    raise ValidationError(f"workdir '{workdir}' is not within allowed paths")


# AH-AUDIT-010: the allowlist and sanitizer are shared with the MCP shim via
# machina/core/child_process.py (imported above); only the terminal-specific
# passthrough variable name lives here.
def _sanitized_env() -> dict[str, str]:
    """Minimal child environment without secrets (AH-AUDIT-010)."""
    env = child_process.sanitized_env("MACHINA_TERMINAL_EXTRA_ENV")
    if os.name != "nt":
        return env
    # Git Bash launched with ``-c`` inherits PATH; it does not add Git's Unix
    # tools (grep/sed/awk) on its own. Add them explicitly so POSIX shell mode
    # does not turn every text command into a failed turn.
    roots = [
        os.environ.get("MACHINA_GIT_BASH"),
        os.environ.get("HERMES_GIT_BASH_PATH"),
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
    ]
    for candidate in roots:
        if not candidate:
            continue
        usr_bin = Path(candidate).resolve().parent.parent / "usr" / "bin"
        if not usr_bin.is_dir():
            continue
        entries = env.get("PATH", "").split(os.pathsep)
        if str(usr_bin) not in entries:
            env["PATH"] = str(usr_bin) + os.pathsep + env.get("PATH", "")
        break
    return env


def _approved_snapshot() -> dict | None:
    from machina.permissions.broker import get_execution_context

    return get_execution_context()


def _call_mode() -> str:
    from machina.core.execution_context import execution_context

    return execution_context("terminal").mode


# Thin adapters over the shared leaf mechanics (machina/core/child_process.py):
# R07 completion semantics and AH-AUDIT-023 tree teardown now have one
# implementation for this module and the MCP shim. The private names stay so
# existing call sites and tests keep working unchanged.
def _group_members(pgid: int | None, process: subprocess.Popen[str]) -> bool:
    """True while the launcher or any of its session descendants remains."""
    return child_process.group_members(pgid, process)


def _kill_tree(process: subprocess.Popen[str], pgid: int | None = None) -> None:
    """Terminate a whole process tree (AH-AUDIT-023, R07)."""
    return child_process.kill_tree(process, pgid)


def _stop_container(name: str) -> None:
    """Stop a Docker container by name (AH-AUDIT-023).

    Terminating the Docker CLI is not a guarantee the container stops:
    the retained --name handle lets timeout/cancel/lease-loss stop and
    (via --rm) remove it. Best effort, bounded, never raises.
    """
    try:
        subprocess.run(
            ["docker", "stop", "-t", "5", name],
            timeout=15,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as _boundary_error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("terminal._stop_container", _boundary_error)


def _run_bounded(
    args: list[str],
    timeout: int,
    cwd: str | None,
    stop_event: threading.Event | None = None,
    container_name: str | None = None,
    process_holder: dict | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """Read at most one character past the limit before stopping the child."""
    popen_kwargs: dict = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True
    with subprocess.Popen(
        args,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
        env=env if env is not None else _sanitized_env(),
        **popen_kwargs,
    ) as process:
        # R07: the process-group identity is retained independently of the
        # launcher so an exited leader cannot hide surviving descendants.
        pgid: int | None = None if os.name == "nt" else process.pid
        if process_holder is not None:
            process_holder["process"] = process
            process_holder["pgid"] = pgid
        expired = threading.Event()

        def stop_on_timeout() -> None:
            if not _group_members(pgid, process):
                return
            expired.set()
            _kill_tree(process, pgid)
            if container_name:
                _stop_container(container_name)

        timer = threading.Timer(timeout, stop_on_timeout)
        timer.daemon = True
        timer.start()
        try:
            if process.stdout is None:
                raise RuntimeError("process.stdout is None")
            # Read output in a separate thread to avoid deadlock on large output
            # (blocking read() may not return promptly after kill on Windows)
            output_parts = []
            total_read = 0
            truncated = False

            def read_output():
                nonlocal total_read, truncated
                while total_read <= MAX_OUTPUT_CHARS:
                    chunk = process.stdout.read(MAX_OUTPUT_CHARS + 1 - total_read)
                    if not chunk:
                        break
                    output_parts.append(chunk)
                    total_read += len(chunk)
                    if total_read > MAX_OUTPUT_CHARS:
                        truncated = True
                        break

            reader_thread = threading.Thread(target=read_output, daemon=True)
            reader_thread.start()
            reader_thread.join(timeout=timeout + 1)  # Give extra time for read to complete

            def cancelled() -> bool:
                return stop_event is not None and stop_event.is_set()

            if cancelled():
                _kill_tree(process, pgid)
                if container_name:
                    _stop_container(container_name)
            if truncated:
                # Prolific output: stop the whole group, including
                # descendants that outlived an already-exited launcher.
                _kill_tree(process, pgid)
                if container_name:
                    _stop_container(container_name)
            # R07 completion semantics: the launcher may exit while its
            # descendants keep running (with or without the pipe). Never
            # return while the group still has members; the deadline timer
            # kills whatever is alive when the deadline expires.
            while not expired.is_set() and not cancelled() and _group_members(pgid, process):
                time.sleep(0.02)
            if (expired.is_set() or cancelled() or truncated) and _group_members(pgid, process):
                _kill_tree(process, pgid)
                if container_name:
                    _stop_container(container_name)
            process.wait()
            # Bounded retirement: a killed descendant must not be able to act
            # on the workspace after this call returns.
            retire_until = time.monotonic() + 2.0
            while _group_members(pgid, process) and time.monotonic() < retire_until:
                time.sleep(0.02)
        finally:
            timer.cancel()

        if expired.is_set():
            raise subprocess.TimeoutExpired(args, timeout)
        output = "".join(output_parts)
        if truncated:
            return CommandOutput(
                output[:MAX_OUTPUT_CHARS] + "\n[output truncated]",
                returncode=process.returncode,
                truncated=True,
            )
        return CommandOutput(
            output or f"(exit code {process.returncode}, no output)", returncode=process.returncode
        )


@registry.register(
    name="terminal_job",
    description="Inspect, wait for, or stop a background command in this session. Use list to list jobs; status for latest output; wait to yield up to wait_seconds (the command keeps running); stop to terminate it. Continue independent work instead of busy polling. Verify exit status before reporting success.",
    parameters={
        "type": "object",
        "properties": {
            "job_id": {"type": "string"},
            "action": {"type": "string", "enum": ["list", "status", "wait", "stop"]},
            "wait_seconds": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        "required": ["action"],
    },
)
async def terminal_job(action: str = "list", job_id: str = "", wait_seconds: int = 1) -> str:
    from machina.core.shell_jobs import shell_jobs
    from machina.tools.agents import current_session_id

    session_id = current_session_id.get()
    if session_id is None:
        raise ValidationError("background commands require a session")
    if action == "list":
        return json.dumps(shell_jobs.list(session_id))
    try:
        if action == "stop":
            job = await shell_jobs.stop(session_id, job_id)
        elif action in {"status", "wait"}:
            job = shell_jobs.get(session_id, job_id)
            if action == "wait":
                if not isinstance(wait_seconds, int) or not 1 <= wait_seconds <= 10:
                    raise ValidationError("wait_seconds must be between 1 and 10")
                await asyncio.wait({job.task}, timeout=wait_seconds)
        else:
            raise ValidationError("action must be list, status, wait, or stop")
        return json.dumps(job.snapshot(include_output=True))
    except KeyError as error:
        raise ValidationError("background command not found in this session") from error


@registry.register(
    name="terminal",
    description=(
        "Execute a shell command for git, builds, tests, etc. Set the working "
        "directory with workdir instead of chaining cd. Use read_file, "
        "search_files, list_files, and edit_file for file inspection and edits; "
        "do not use cat/sed/find/shell pipes for them. Run tests directly. Set "
        "background=true for slow work: it returns a job ID immediately; use "
        "terminal_job to check output, verify exit status, or stop it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell command to execute"},
            "timeout": {
                "type": "integer",
                "description": "Timeout in seconds (default 60, max 300)",
            },
            "workdir": {"type": "string", "description": "Working directory for the command"},
            "background": {
                "type": "boolean",
                "description": "Return a job handle while the command runs. No execution deadline; use terminal_job to inspect or stop it.",
            },
        },
        "required": ["command"],
    },
)
async def terminal(
    command: str, timeout: int = 60, workdir: str = ".", background: bool = False
) -> str:
    """Execute a shell command securely (no shell injection)."""
    if not isinstance(background, bool):
        raise ValidationError("background must be a boolean")
    # Validate timeout
    if not isinstance(timeout, int) or timeout < 1 or timeout > 300:
        raise ValidationError(f"timeout must be an integer between 1 and 300, got {timeout}")

    from machina.permissions.shell import parse_terminal_command

    parsed = parse_terminal_command(command)
    args = parsed.argv

    from machina.core.task_run import repair_network_blocked

    if repair_network_blocked() and _command_uses_external_network(command):
        raise ValidationError(
            "Network access is disabled during a repair turn. Use local source "
            "and tests; do not fetch upstream fixes."
        )

    # The broker already classified or obtained approval for this exact
    # command. Keep the narrow allowlist for direct, unbrokered calls.
    base_cmd = os.path.basename(args[0])
    _mode = _call_mode()
    snapshot = _approved_snapshot()
    authorized = bool(snapshot and snapshot.get("operation") == "process.exec")
    if authorized and snapshot.get("argv") != args:
        raise ValidationError("command differs from broker-authorized argv")
    if authorized and snapshot.get("shell_payload", "") != parsed.payload:
        raise ValidationError("command differs from broker-authorized shell payload")
    if authorized and bool(snapshot.get("background", False)) != background:
        raise ValidationError("background mode differs from the broker-authorized command")
    if (
        authorized
        and "timeout" in snapshot
        and snapshot["timeout"] != (0 if background else timeout)
    ):
        raise ValidationError("timeout differs from the broker-authorized command")
    if parsed.payload and not authorized:
        raise ValidationError("Shell syntax requires broker authorization")
    child_env: dict[str, str] | None = None
    if _mode == "full" or authorized:
        import shutil as _shutil

        child_env = _sanitized_env()
        child_path = child_env.get("PATH", "")
        if (
            _shutil.which(args[0], path=child_path) is None
            and _shutil.which(base_cmd, path=child_path) is None
        ):
            raise ValidationError(f"Command '{base_cmd}' not found on PATH")
    elif base_cmd not in ALLOWED_COMMANDS:
        raise ValidationError(f"Command '{base_cmd}' is not in the allowlist")

    # Tighten allowlist: block escape hatches even for allowed commands.
    if not authorized:
        _validate_blocked_args(args)

    # Relative workdirs share the policy's workspace root, not process CWD.
    from machina.core.execution_context import execution_context

    workdir_path = Path(workdir or ".")
    if not workdir_path.is_absolute():
        workdir_path = execution_context("terminal").workspace / workdir_path
    resolved_workdir = str(workdir_path.resolve())
    if authorized and resolved_workdir != snapshot.get("cwd"):
        raise ValidationError("workdir differs from broker-authorized cwd")
    _validate_workdir(resolved_workdir)

    # Cover terminal edits when the turn has a clean Git baseline. This is
    # intentionally lazy (first terminal command) and fail-closed; see
    # machina.workspace.snapshots.begin_terminal_capture. A failed capture
    # never blocks the command.
    try:
        from machina.workspace import snapshots as snapshot_module

        # git rev-parse/status are synchronous disk work; keep them off the
        # event loop so other sessions are not blocked by the first command.
        await asyncio.to_thread(snapshot_module.begin_terminal_capture)
    except Exception as error:
        record_failure("terminal.begin_snapshot_capture", error)

    # Local subprocesses are not a security boundary: git aliases, find -exec,
    # and test runners can execute commands outside the command allowlist.
    # Phase D: the permission broker (agent loop) already authorized this
    # action; this layer validates backend availability. Host execution is
    # available in ask/workspace/full modes once approved — Docker sandbox
    # use stays independent of permission policy.
    try:
        sandbox = validate_backend(str(config.get("terminal_sandbox") or "disabled"))
    except ValueError as error:
        raise ValidationError(str(error)) from error
    # "disabled" previously hard-rejected everything. With the broker in place,
    # host execution proceeds once approved (mode ask/workspace/full); only
    # sandbox mode forces container isolation.
    # Reuse the mode and approval snapshot resolved above: re-resolving them
    # here duplicated work and let a mid-call context change make the checks
    # disagree about the same invocation.
    # AH-AUDIT-002: an approved sandbox backend is never silently downgraded
    # to host execution. Snapshot backend wins over re-resolved settings.
    _snap_backend = str((snapshot or {}).get("backend") or "").lower()
    is_container = container_backend(sandbox)
    is_isolated = is_isolated_backend(sandbox)
    if _mode == "sandbox" and not is_isolated:
        raise ValidationError(isolation_required_error(sandbox))
    if _snap_backend == "sandbox" and not is_isolated:
        raise ValidationError(isolation_required_error(sandbox))
    use_docker = is_container
    container_name: str | None = None
    if is_wasm_backend(sandbox):
        import shutil

        module = str(config.get("terminal_wasm_module") or "").strip()
        if not module:
            raise ValidationError(
                "terminal_sandbox=wasm requires terminal_wasm_module=/path/to/module.wasm"
            )
        module_path = Path(module).expanduser()
        if not module_path.is_absolute():
            from machina.core.execution_context import execution_context

            module_path = execution_context("terminal").workspace / module_path
        if not module_path.is_file():
            raise ValidationError(f"WASM module not found: {module_path}")
        wasmtime = shutil.which("wasmtime")
        if wasmtime is None:
            raise ValidationError("terminal_sandbox=wasm requires the wasmtime CLI on PATH")
        args = [
            wasmtime,
            "run",
            "--dir",
            f"{resolved_workdir}::/workspace",
            str(module_path),
            *args,
        ]
    elif use_docker:
        import uuid as _uuid

        # SECURITY.md promises that an unavailable container backend refuses
        # execution. The mode check alone only proved the *setting*; probe the
        # daemon once per call before building a command that would fail
        # opaquely (or, worse, be mistaken for an executed command).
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

        # Identifiable handle retained for stop/remove on cancellation,
        # timeout, or lease loss (AH-AUDIT-023). --rm removes it on stop.
        container_name = f"machina-term-{_uuid.uuid4().hex[:12]}"
        workspace = resolved_workdir
        image = config.get("terminal_image")
        # Broker-authorized project workflows may write in every mode. The
        # container root stays read-only; only /tmp and /workspace are writable.
        _mount_ro = "" if authorized or _mode in ("workspace", "full") else ",readonly"
        args = [
            "docker",
            "run",
            *runtime_args(sandbox),
            "--rm",
            "--name",
            container_name,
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
            "/tmp:rw,nosuid,size=64m",  # nosec B108 # Private Docker tmpfs; no host temporary file.
            "--mount",
            f"type=bind,src={workspace},dst=/workspace{_mount_ro}",
            "--workdir",
            "/workspace",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTEST_ADDOPTS=-p no:cacheprovider",
            image,
            *args,
        ]

    from machina.tools.agents import current_session_id

    if background or current_session_id.get() is not None:
        from machina.core.shell_jobs import shell_jobs

        session_id = current_session_id.get()
        if session_id is None:
            raise ValidationError("background commands require a session")
        job = await shell_jobs.start(
            session_id,
            args,
            resolved_workdir,
            child_env if child_env is not None else _sanitized_env(),
            command,
            cleanup=(lambda: _stop_container(container_name)) if container_name else None,
            foreground=not background,
            timeout=None if background else timeout,
        )
        if background:
            return json.dumps(job.snapshot())
        result = await shell_jobs.wait_foreground(session_id, job.id)
        if not result.get("foreground", True):
            return json.dumps(result)
        if result.get("timedOut"):
            raise ToolError(f"Command timed out after {timeout}s")
        output = result.get("output", "")
        if result.get("truncated"):
            output += "\n[output truncated]"
        return CommandOutput(
            output or f"(exit code {result['returncode']}, no output)",
            returncode=result["returncode"],
            truncated=result.get("truncated", False),
        )

    # Execute off the event loop. Stop reading and kill prolific children before
    # their output can exhaust gateway memory. Re-resolve workdir just before
    # exec to close TOCTOU swaps (MAX_OUTPUT_CHARS caps output at 64 KiB).
    #
    # AH-AUDIT-023: cancellation-aware ownership. A cancelled await does not
    # stop the worker thread or child — the stop event + explicit tree kill
    # (and container stop) do. No further file/network effects occur after
    # cancellation returns; output collection is bounded without holding
    # session ownership forever.
    try:
        exec_cwd = resolved_workdir
        _validate_workdir(resolved_workdir)
        stop = threading.Event()
        holder: dict = {}
        outcome: dict = {}
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()

        def _target() -> None:
            try:
                outcome["result"] = _run_bounded(
                    args,
                    timeout,
                    exec_cwd,
                    stop_event=stop,
                    container_name=container_name,
                    process_holder=holder,
                    env=child_env,
                )
            except BaseException as e:  # marshalled to caller
                outcome["error"] = e
            finally:
                try:
                    loop.call_soon_threadsafe(finished.set)
                except RuntimeError:
                    # The loop closed during shutdown; no waiter remains.
                    pass

        worker = threading.Thread(target=_target, daemon=True)
        worker.start()
        try:
            # Event-driven: a fast command must not pay a 50 ms poll tick.
            await finished.wait()
        except asyncio.CancelledError:
            stop.set()
            proc = holder.get("process")
            if proc is not None:
                _kill_tree(proc, holder.get("pgid"))
            if container_name:
                await asyncio.to_thread(_stop_container, container_name)
            # A cancelled terminal worker may still be retiring a killed
            # process tree. Wait off the event loop: a stuck child must not
            # freeze every gateway session for up to the join timeout.
            try:
                await asyncio.to_thread(worker.join, 10)
            except Exception as error:
                # Executor shutdown must not mask the original cancellation.
                logger.warning("terminal worker join failed: %s", error)
            raise
        await asyncio.to_thread(worker.join, 10)
        if "error" in outcome:
            raise outcome["error"]
        if "result" not in outcome:
            raise ToolError("terminal worker exited without a result")
        return outcome["result"]
    except subprocess.TimeoutExpired:
        raise ToolError(f"Command timed out after {timeout}s") from None
    except FileNotFoundError:
        raise ToolError(f"Command not found: {args[0]}") from None
    except Exception as e:
        raise ToolError(f"Error executing command: {e}") from e


registry.declare_effects({"terminal": ("exec",)})
