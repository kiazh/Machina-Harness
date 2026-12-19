"""Server-side sandbox mode readiness and fail-closed activation policy.

``sandbox`` is a per-session execution mode whose terminal commands must run
inside an isolated backend (an OCI runtime container or a WASM sandbox). The
mode is never a UI-only label: session creation, mode switching, and turn
admission all re-check this module and refuse to run when isolation is not
actually available instead of silently downgrading to host execution.

Pure evaluation (:func:`evaluate_sandbox_readiness`) takes the probed facts as
arguments so policy tests never touch Docker or the network.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from machina.tools.sandbox import is_isolated_backend, is_wasm_backend, validate_backend

__all__ = [
    "SandboxReadiness",
    "SandboxUnavailable",
    "current_sandbox_readiness",
    "evaluate_sandbox_readiness",
    "probe_sandbox_readiness",
]


@dataclass(frozen=True)
class SandboxReadiness:
    """One honest snapshot of sandbox isolation availability."""

    ready: bool
    backend: str
    state: str
    reason: str
    isolation: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "backend": self.backend,
            "state": self.state,
            "reason": self.reason,
            "isolation": self.isolation,
        }


class SandboxUnavailable(RuntimeError):
    """Raised when a sandbox-mode operation cannot be isolated."""

    def __init__(self, readiness: SandboxReadiness) -> None:
        self.readiness = readiness
        message = readiness.reason or "sandbox isolation is unavailable"
        super().__init__(message)


def evaluate_sandbox_readiness(
    backend: str,
    *,
    docker_state: str = "",
    docker_reason: str = "",
    wasm_module: str = "",
    wasm_module_exists: bool = False,
    wasmtime_available: bool = False,
) -> SandboxReadiness:
    """Evaluate one probed snapshot; never performs IO.

    - ``disabled``/``local`` terminal backends are NOT sandboxes. Enabling
      ``sandbox`` mode with them would make the label a lie, so it fails closed.
    - Container backends require a reachable Docker daemon (``ready``);
      ``degraded``/``unavailable`` states stay distinct for the operator.
    - The WASM backend requires the configured module file and ``wasmtime``.
    """
    raw = str(backend or "disabled").strip().lower()
    try:
        normalized = validate_backend(raw)
    except ValueError as error:
        return SandboxReadiness(False, raw or "disabled", "unavailable", str(error), "none")
    if not is_isolated_backend(normalized):
        return SandboxReadiness(
            False,
            normalized,
            "unavailable",
            "sandbox execution requires an isolated terminal backend "
            f"(configured: {normalized}); set MACHINA_TERMINAL_SANDBOX to "
            "docker, gvisor, kata, firecracker, or wasm",
            "none",
        )
    if is_wasm_backend(normalized):
        if not str(wasm_module or "").strip():
            reason = "terminal_sandbox=wasm requires terminal_wasm_module=/path/to/module.wasm"
        elif not wasm_module_exists:
            reason = f"WASM sandbox module not found: {wasm_module}"
        elif not wasmtime_available:
            reason = "terminal_sandbox=wasm requires the wasmtime CLI on PATH"
        else:
            return SandboxReadiness(True, normalized, "ready", "", "wasm")
        return SandboxReadiness(False, normalized, "unavailable", reason, "wasm")

    state = str(docker_state or "unavailable").strip().lower()
    if state == "ready":
        return SandboxReadiness(True, normalized, "ready", "", "container")
    if state == "degraded":
        return SandboxReadiness(
            False,
            normalized,
            "degraded",
            docker_reason or "Docker daemon unreachable",
            "container",
        )
    return SandboxReadiness(
        False,
        normalized,
        "unavailable",
        docker_reason or "Docker is not installed",
        "container",
    )


def _docker_report() -> tuple[str, str]:
    try:
        from machina.core import runtime as runtime_module

        report = runtime_module._detect_sandbox()
        return str(report.get("sandbox") or "unavailable"), str(report.get("sandbox_reason") or "")
    except Exception as error:  # pragma: no cover - defensive probe boundary
        return "unavailable", f"sandbox probe failed ({type(error).__name__})"


def _wasm_probe(module_setting: str) -> tuple[str, bool, bool]:
    from machina.core.execution_context import configured_workspace

    raw = str(module_setting or "").strip()
    if not raw:
        return "", False, False
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = configured_workspace() / path
    try:
        exists = path.is_file()
    except OSError:
        exists = False
    return str(path), exists, shutil.which("wasmtime") is not None


async def probe_sandbox_readiness(*, backend: str | None = None) -> SandboxReadiness:
    """Probe Docker/wasmtime now and evaluate the current configuration."""
    from machina.core.config import config

    configured = str(
        backend if backend is not None else (config.get("terminal_sandbox") or "disabled")
    )
    try:
        normalized = validate_backend(configured)
    except ValueError as error:
        return SandboxReadiness(False, configured, "unavailable", str(error), "none")
    if is_wasm_backend(normalized):
        module_path, exists, wasmtime = await asyncio.to_thread(
            _wasm_probe, str(config.get("terminal_wasm_module") or "")
        )
        return evaluate_sandbox_readiness(
            normalized,
            wasm_module=module_path,
            wasm_module_exists=exists,
            wasmtime_available=wasmtime,
        )
    if not is_isolated_backend(normalized):
        return evaluate_sandbox_readiness(normalized)
    docker_state, docker_reason = await asyncio.to_thread(_docker_report)
    return evaluate_sandbox_readiness(
        normalized, docker_state=docker_state, docker_reason=docker_reason
    )


async def current_sandbox_readiness(*, probe_if_missing: bool = False) -> SandboxReadiness:
    """Readiness from the runtime's cached probe, or probe when asked.

    API requests use the cached runtime status so a phone cannot trigger a
    Docker subprocess on every call. Before runtime startup (CLI ``web
    --mode sandbox``) ``probe_if_missing=True`` performs one bounded probe.
    Without a recorded probe the answer is fail-closed ``unavailable``.
    """
    from machina.core.config import config

    configured = str(config.get("terminal_sandbox") or "disabled")
    try:
        normalized = validate_backend(configured)
    except ValueError as error:
        return SandboxReadiness(False, configured, "unavailable", str(error), "none")
    if not is_isolated_backend(normalized):
        return evaluate_sandbox_readiness(normalized)
    if is_wasm_backend(normalized):
        module_path, exists, wasmtime = await asyncio.to_thread(
            _wasm_probe, str(config.get("terminal_wasm_module") or "")
        )
        return evaluate_sandbox_readiness(
            normalized,
            wasm_module=module_path,
            wasm_module_exists=exists,
            wasmtime_available=wasmtime,
        )
    from machina.core.runtime import runtime_services

    report = runtime_services.status()
    if "sandbox" not in report:
        if probe_if_missing:
            return await probe_sandbox_readiness(backend=normalized)
        return evaluate_sandbox_readiness(
            normalized,
            docker_state="unavailable",
            docker_reason="sandbox backend has not been probed; restart the server",
        )
    return evaluate_sandbox_readiness(
        normalized,
        docker_state=str(report.get("sandbox") or "unavailable"),
        docker_reason=str(report.get("sandbox_reason") or ""),
    )
