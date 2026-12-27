"""Out-of-process plugin execution over a bounded JSON-RPC stdio protocol.

A plugin manifest declares capabilities; this host only ever offers the
`initialize`, `tools/call`, and `shutdown` methods. A plugin therefore cannot
ask the host for filesystem, network, or secret access it did not declare, and
it never receives Machina's environment or credentials. This is a capability
envelope, not an OS sandbox: the process still runs as the user, so destructive
code can only be installed by an operator who chose to install it.

Plugins that declare the ``hooks`` capability may also subscribe to a fixed set
of observational lifecycle events. Hooks are one-way notifications: they grant
no tools, no approval authority, and the session never waits for a hook.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from machina.platform.plugins import (
    PLUGIN_API_VERSION,
    PluginCapability,
    PluginManifest,
)

logger = logging.getLogger(__name__)

MAX_TOOLS_PER_PLUGIN = 64
MAX_MESSAGE_BYTES = 1_000_000
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
START_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0
SHUTDOWN_TIMEOUT = 3.0
MAX_STDERR_LINES = 200

#: Observational lifecycle events a plugin may subscribe to. The allowlist is
#: fixed in the host: a plugin cannot invent event names or ask for a hook that
#: would carry approval or execution authority.
HOOK_SESSION_START = "session.start"
HOOK_SESSION_END = "session.end"
HOOK_EVENTS = frozenset({HOOK_SESSION_START, HOOK_SESSION_END})
HOOK_NOTIFICATION = "hook"
MAX_HOOKS_PER_PLUGIN = 16
MAX_HOOK_PAYLOAD_BYTES = 64_000
MAX_PENDING_HOOKS = 128
HOOK_TIMEOUT = 1.0

#: Process environment is allowlisted: a plugin never inherits provider keys,
#: OAuth tokens, or arbitrary Machina configuration.
_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "TMPDIR",
    "TEMP",
    "TMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "WINDIR",
    "VIRTUAL_ENV",
    "NODE_PATH",
)


class PluginRuntimeError(RuntimeError):
    """A plugin could not start, violated the protocol, or failed a call."""


@dataclass(frozen=True)
class PluginTool:
    name: str
    description: str = ""
    input_schema: Mapping[str, Any] = field(default_factory=lambda: {"type": "object"})


@dataclass(frozen=True)
class PluginCallResult:
    content: str
    is_error: bool = False


def plugin_root(manifest: PluginManifest, directory: Path) -> Path:
    """Resolve the manifest directory, refusing escapes and missing manifests."""
    root = directory.expanduser().resolve()
    entry = (root / manifest.entrypoint).resolve()
    if not entry.is_relative_to(root):
        raise PluginRuntimeError("plugin entrypoint escapes its directory")
    if not entry.is_file():
        raise PluginRuntimeError(f"plugin entrypoint is missing: {manifest.entrypoint}")
    return root


def _command_for(entry: Path) -> list[str]:
    suffix = entry.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(entry)]
    if suffix in {".js", ".mjs", ".cjs"}:
        node = shutil.which("node")
        if not node:
            raise PluginRuntimeError("node is required to run this plugin")
        return [node, str(entry)]
    if suffix == ".sh" and os.name != "nt":
        return ["/bin/sh", str(entry)]
    if os.access(entry, os.X_OK):
        return [str(entry)]
    raise PluginRuntimeError(
        f"plugin entrypoint has no supported runtime: {entry.name} "
        "(use .py, .js, .mjs, .cjs, .sh, or an executable)"
    )


def plugin_environment(manifest: PluginManifest) -> dict[str, str]:
    """Build the scrubbed environment offered to a plugin process."""
    env = {key: value for key in _ENV_ALLOWLIST if (value := os.environ.get(key))}
    env.update(
        {
            "MACHINA_PLUGIN_ID": manifest.id,
            "MACHINA_PLUGIN_API_VERSION": PLUGIN_API_VERSION,
            "MACHINA_PLUGIN_CAPABILITIES": ",".join(
                sorted(capability.value for capability in manifest.capabilities)
            ),
            # The SDK lives with this installation; make exactly that package
            # root importable instead of inheriting the caller's PYTHONPATH.
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
        }
    )
    return env


def _validate_tools(manifest: PluginManifest, raw: Any) -> tuple[PluginTool, ...]:
    if not isinstance(raw, list):
        raise PluginRuntimeError("plugin initialize result must contain a tools list")
    if len(raw) > MAX_TOOLS_PER_PLUGIN:
        raise PluginRuntimeError(f"plugin exposes more than {MAX_TOOLS_PER_PLUGIN} tools")
    if raw and not manifest.allows(PluginCapability.TOOLS):
        raise PluginRuntimeError("plugin exposes tools without declaring the tools capability")
    tools: list[PluginTool] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise PluginRuntimeError("plugin tool entries must be objects")
        name = str(item.get("name") or "").strip()
        if not TOOL_NAME.fullmatch(name):
            raise PluginRuntimeError(f"invalid plugin tool name: {name!r}")
        if name in seen:
            raise PluginRuntimeError(f"duplicate plugin tool name: {name}")
        seen.add(name)
        description = str(item.get("description") or "").strip()
        if len(description) > 500:
            raise PluginRuntimeError(f"plugin tool description is too long: {name}")
        schema = item.get("inputSchema") or {"type": "object"}
        if not isinstance(schema, Mapping):
            raise PluginRuntimeError(f"plugin tool schema must be an object: {name}")
        tools.append(PluginTool(name=name, description=description, input_schema=dict(schema)))
    return tuple(tools)


def _validate_capabilities(manifest: PluginManifest, raw: Any) -> None:
    if raw is None:
        return
    if not isinstance(raw, list):
        raise PluginRuntimeError("plugin capabilities must be a list")
    for item in raw:
        try:
            capability = PluginCapability(str(item))
        except ValueError:
            raise PluginRuntimeError(f"unknown plugin capability: {item!r}") from None
        if not manifest.allows(capability):
            raise PluginRuntimeError(f"plugin used an undeclared capability: {capability.value}")


def _validate_hooks(manifest: PluginManifest, raw: Any) -> frozenset[str]:
    """Return the validated subscriptions, refusing undeclared or unknown hooks."""
    if raw is None:
        return frozenset()
    if not isinstance(raw, list):
        raise PluginRuntimeError("plugin hook subscriptions must be a list")
    if not raw:
        return frozenset()
    if not manifest.allows(PluginCapability.HOOKS):
        raise PluginRuntimeError(
            "plugin subscribed to hooks without declaring the hooks capability"
        )
    if len(raw) > MAX_HOOKS_PER_PLUGIN:
        raise PluginRuntimeError(f"plugin subscribes to more than {MAX_HOOKS_PER_PLUGIN} hooks")
    hooks: set[str] = set()
    for item in raw:
        name = str(item or "").strip()
        if name not in HOOK_EVENTS:
            raise PluginRuntimeError(f"unknown plugin hook: {name!r}")
        if name in hooks:
            raise PluginRuntimeError(f"duplicate plugin hook: {name}")
        hooks.add(name)
    return frozenset(hooks)


class PluginProcess:
    """One live plugin process. Calls are serialized by the owning host."""

    def __init__(self, manifest: PluginManifest, directory: Path) -> None:
        self.manifest = manifest
        self.directory = directory
        self.tools: tuple[PluginTool, ...] = ()
        self.hooks: frozenset[str] = frozenset()
        self._process: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._write_lock = asyncio.Lock()
        self._stderr: deque[str] = deque(maxlen=MAX_STDERR_LINES)
        self._stderr_task: asyncio.Task[None] | None = None

    @property
    def alive(self) -> bool:
        return self._process is not None and self._process.returncode is None

    async def start(self) -> None:
        if self.alive:
            return
        root = plugin_root(self.manifest, self.directory)
        entry = (root / self.manifest.entrypoint).resolve()
        command = _command_for(entry)
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(root),
                env=plugin_environment(self.manifest),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=MAX_MESSAGE_BYTES,
            )
        except OSError as error:
            raise PluginRuntimeError(f"plugin could not start: {error}") from error
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        try:
            result = await self._request(
                "initialize",
                {
                    "apiVersion": PLUGIN_API_VERSION,
                    "pluginId": self.manifest.id,
                    "capabilities": sorted(
                        capability.value for capability in self.manifest.capabilities
                    ),
                },
                timeout=START_TIMEOUT,
            )
            if not isinstance(result, Mapping):
                raise PluginRuntimeError("plugin initialize result must be an object")
            _validate_capabilities(self.manifest, result.get("capabilities"))
            self.tools = _validate_tools(self.manifest, result.get("tools") or [])
            self.hooks = _validate_hooks(self.manifest, result.get("hooks"))
        except Exception:
            await self.stop()
            raise

    async def call(self, tool: str, arguments: Mapping[str, Any]) -> PluginCallResult:
        if not self.alive:
            await self.start()
        if not any(candidate.name == tool for candidate in self.tools):
            raise PluginRuntimeError(f"plugin does not expose tool: {tool}")
        result = await self._request(
            "tools/call",
            {"name": tool, "arguments": dict(arguments)},
            timeout=CALL_TIMEOUT,
        )
        if not isinstance(result, Mapping):
            raise PluginRuntimeError("plugin tool result must be an object")
        content = result.get("content")
        if not isinstance(content, str):
            raise PluginRuntimeError("plugin tool content must be a string")
        if len(content.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise PluginRuntimeError("plugin tool result exceeds the size limit")
        return PluginCallResult(content=content, is_error=bool(result.get("isError", False)))

    async def _request(self, method: str, params: Mapping[str, Any], *, timeout: float) -> Any:
        process = self._process
        if process is None or process.stdin is None or process.stdout is None:
            raise PluginRuntimeError("plugin process is not running")
        self._next_id += 1
        request_id = self._next_id
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params)},
            ensure_ascii=False,
        )
        try:
            async with self._write_lock:
                process.stdin.write((payload + "\n").encode("utf-8"))
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError, RuntimeError) as error:
            raise PluginRuntimeError(
                self._crash_message("plugin stopped accepting input")
            ) from error

        deadline = time.monotonic() + timeout
        for _ in range(32):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise PluginRuntimeError(f"plugin timed out during {method}")
            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)
            except TimeoutError:
                raise PluginRuntimeError(f"plugin timed out during {method}") from None
            except (ValueError, asyncio.LimitOverrunError):
                raise PluginRuntimeError("plugin message exceeds the size limit") from None
            if not line:
                raise PluginRuntimeError(self._crash_message(f"plugin exited during {method}"))
            if len(line) > MAX_MESSAGE_BYTES:
                raise PluginRuntimeError("plugin message exceeds the size limit")
            try:
                message = json.loads(line.decode("utf-8", errors="replace"))
            except ValueError:
                # Print-debugging on stdout is common; bounded and ignored.
                logger.debug("plugin %s wrote a non-JSON line", self.manifest.id)
                continue
            if not isinstance(message, Mapping):
                continue
            if message.get("id") != request_id:
                # Notifications and stale responses are not the answer.
                continue
            error = message.get("error")
            if error is not None:
                if isinstance(error, Mapping):
                    raise PluginRuntimeError(str(error.get("message") or "plugin call failed"))
                raise PluginRuntimeError("plugin call failed")
            return message.get("result")
        raise PluginRuntimeError(f"plugin did not answer {method} within the message bound")

    async def notify(self, event: str, payload: Mapping[str, Any]) -> bool:
        """Send one observational hook notification; never waits for a reply."""
        process = self._process
        if event not in self.hooks or process is None or process.returncode is not None:
            return False
        if process.stdin is None:
            return False
        payload_json = json.dumps(
            {
                "jsonrpc": "2.0",
                "method": HOOK_NOTIFICATION,
                "params": {"event": event, "payload": dict(payload)},
            },
            ensure_ascii=False,
        )
        data = (payload_json + "\n").encode("utf-8")
        if len(data) > MAX_HOOK_PAYLOAD_BYTES:
            logger.warning(
                "plugin %s hook %s payload exceeds %d bytes; dropped",
                self.manifest.id,
                event,
                MAX_HOOK_PAYLOAD_BYTES,
            )
            return False
        try:
            async with self._write_lock:
                process.stdin.write(data)
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError, RuntimeError) as error:
            logger.warning("plugin %s did not accept hook %s: %s", self.manifest.id, event, error)
            return False
        return True

    async def _drain_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            while True:
                line = await process.stderr.readline()
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr.append(text[:500])
        except (asyncio.CancelledError, OSError):
            return

    def _crash_message(self, prefix: str) -> str:
        detail = " | ".join(list(self._stderr)[-3:])
        return f"{prefix}: {detail}" if detail else prefix

    async def stop(self) -> None:
        process = self._process
        self._process = None
        if process is not None and process.returncode is None:
            try:
                if process.stdin is not None:
                    payload = json.dumps({"jsonrpc": "2.0", "method": "shutdown"}) + "\n"
                    process.stdin.write(payload.encode("utf-8"))
                    await process.stdin.drain()
                await asyncio.wait_for(process.wait(), timeout=SHUTDOWN_TIMEOUT)
            except (TimeoutError, OSError, BrokenPipeError, ConnectionResetError):
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=2.0)
                except TimeoutError:
                    process.kill()
                    await process.wait()
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None

    def terminate_now(self) -> None:
        """Synchronous last resort when the event loop that owned us is gone."""
        process = self._process
        self._process = None
        if process is not None and process.returncode is None:
            try:
                process.terminate()
            except (ProcessLookupError, OSError):
                pass


class PluginHost:
    """Lazily started plugin processes, keyed by manifest identity."""

    def __init__(self) -> None:
        self._processes: dict[str, PluginProcess] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._hook_tasks: set[asyncio.Task[None]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def _lock(self, plugin_id: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            # Locks bind to one loop; a new loop (tests, restart) starts clean.
            # The old loop cannot await cleanup, so terminate synchronously.
            for process in self._processes.values():
                process.terminate_now()
            self._processes.clear()
            self._locks.clear()
            for task in self._hook_tasks:
                try:
                    task.cancel()
                except RuntimeError:
                    # The owning loop is already closed; there is nothing to stop.
                    pass
            self._hook_tasks.clear()
            self._loop = loop
        return self._locks.setdefault(plugin_id, asyncio.Lock())

    async def tools(self, manifest: PluginManifest, directory: Path) -> tuple[PluginTool, ...]:
        async with self._lock(manifest.id):
            process = await self._process_for(manifest, directory)
            await process.start()
            return process.tools

    async def call(
        self,
        manifest: PluginManifest,
        directory: Path,
        tool: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> PluginCallResult:
        async with self._lock(manifest.id):
            process = await self._process_for(manifest, directory)
            try:
                return await process.call(tool, arguments or {})
            except PluginRuntimeError:
                await process.stop()
                self._processes.pop(manifest.id, None)
                raise

    async def _process_for(self, manifest: PluginManifest, directory: Path) -> PluginProcess:
        existing = self._processes.get(manifest.id)
        if existing is not None and existing.manifest.entrypoint != manifest.entrypoint:
            # A manifest replacement must finish teardown before the new
            # process is registered under the same id.
            await existing.stop()
            if self._processes.get(manifest.id) is existing:
                self._processes.pop(manifest.id, None)
            existing = None
        if existing is None:
            existing = PluginProcess(manifest, directory)
            self._processes[manifest.id] = existing
        return existing

    async def activate_hooks(self, directory: Path | None = None) -> tuple[str, ...]:
        """Start installed plugins that declared the hooks capability.

        Activation is best-effort: a malformed or crashing hook plugin is
        logged and skipped, never allowed to fail startup. Only plugins whose
        initialize result advertised at least one subscription are reported.
        """
        from machina.platform.plugin_host import discover_plugin_entries

        try:
            entries = discover_plugin_entries(directory)
        except Exception as error:
            logger.warning("plugin hook discovery failed: %s", error)
            return ()
        active: list[str] = []
        for manifest, plugin_directory in entries:
            if not manifest.allows(PluginCapability.HOOKS):
                continue
            try:
                async with self._lock(manifest.id):
                    process = await self._process_for(manifest, plugin_directory)
                    await process.start()
                    if process.hooks:
                        active.append(manifest.id)
            except Exception as error:
                logger.warning("plugin %s hooks unavailable: %s", manifest.id, error)
        return tuple(active)

    def emit(self, event: str, payload: Mapping[str, Any]) -> int:
        """Schedule an observational hook for every subscribed live plugin.

        Fire-and-forget: the caller never waits for a plugin, and notification
        failures are logged by the background task. Returns the number of
        plugin processes the event was scheduled for.
        """
        if event not in HOOK_EVENTS:
            raise ValueError(f"unknown plugin hook: {event!r}")
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return 0
        candidates = [
            process
            for process in self._processes.values()
            if process.alive and event in process.hooks
        ]
        room = max(0, MAX_PENDING_HOOKS - len(self._hook_tasks))
        targets = candidates[:room]
        if len(candidates) > room:
            logger.warning(
                "plugin hook backlog is full (%d); dropped %s for %d plugin(s)",
                MAX_PENDING_HOOKS,
                event,
                len(candidates) - room,
            )
        for process in targets:
            task = loop.create_task(self._notify_hook(process, event, dict(payload)))
            self._hook_tasks.add(task)
            task.add_done_callback(self._hook_tasks.discard)
        return len(targets)

    async def _notify_hook(
        self, process: PluginProcess, event: str, payload: Mapping[str, Any]
    ) -> None:
        try:
            await asyncio.wait_for(process.notify(event, payload), timeout=HOOK_TIMEOUT)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("plugin %s hook %s failed: %s", process.manifest.id, event, error)

    async def wait_for_hooks(self, timeout: float = 5.0) -> None:
        """Wait for pending hook notifications in tests and orderly shutdown."""
        tasks = list(self._hook_tasks)
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)

    async def close(self) -> None:
        for task in list(self._hook_tasks):
            task.cancel()
        if self._hook_tasks:
            await asyncio.gather(*list(self._hook_tasks), return_exceptions=True)
        self._hook_tasks.clear()
        for process in list(self._processes.values()):
            await process.stop()
        self._processes.clear()


plugin_host = PluginHost()


def emit_plugin_hook(event: str, payload: Mapping[str, Any]) -> int:
    """Emit a lifecycle hook without ever letting plugin observability raise."""
    try:
        return plugin_host.emit(event, payload)
    except Exception as error:  # hooks are observational, never part of the operation
        logger.warning("plugin hook %s could not be emitted: %s", event, error)
        return 0
