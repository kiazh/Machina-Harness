"""Interop self-setup — detect external agent harnesses and register Machina.

Machina ships an MCP server (``python -m machina.mcp_server``) that external
agent harnesses — OpenCode, Codex, Hermes, Claude Code, Antigravity — can call
as tools. Registering it used to be a manual, per-host recipe; this module
makes that a first-class, inspectable operation:

``detect()``
    Per platform: installed (``which``), version probe, running check
    (process-list scan), and registration evidence (the platform's own
    ``mcp list`` output plus the known config file for a ``machina`` entry).

``enable(platform, scope=..., dry_run=...)``
    Idempotent registration through the platform CLI, then verification by
    re-listing, then state persistence in ``~/.machina/interop.json``.

``disable(platform)``
    Removal where the platform CLI has a remove subcommand; platforms
    without one (OpenCode) report the exact manual step instead.

``run_task(platform, prompt, timeout=...)``
    Delegate one prompt to an installed harness's documented headless command
    (``opencode run``, ``codex exec``, ``hermes -z``, ``claude -p``) through the same bounded
    runner; returns a typed :class:`RunResult`. It is total: a failed or
    unsupported run is a value (``ok``/``unsupported_reason``), never raised.

``enable_detected(...)``
    One best-effort sweep for setup/installer flows: detect every harness,
    print a summary line per platform, and act only on the installed but
    unregistered ones — prompting on a TTY (or via an ask-callback), enabling
    an explicit ``only`` list non-interactively, and never raising.

Design constraints (mirrors ``machina/mcp_server``):

* Module imports are stdlib only; the ``machina.core.child_process`` leaf is
  bound lazily per call (``_child_process``) so importing this module never
  pulls the agent runtime.
* Every spawn is bounded (<= 30s) through the shared runner
  (``child_process.run_bounded``): minimal environment allowlist, its own
  process group, a kill-tree deadline, and size-capped ANSI-stripped output
  that is secret-redacted before it lands in an ActionResult. Platform auth
  files are never touched.
* The state file is written atomically (temp + ``os.replace``) with mode
  0600 under an flock guard covering the read-merge-replace section, so two
  concurrent writers cannot drop each other's keys.
  ``MACHINA_INTEROP_STATE_FILE`` overrides its path (tests).

Scope notes: OpenCode supports project *and* global registration; Codex,
Hermes, and Antigravity register user-level only (their CLIs have no project
flag), so a ``scope="project"`` request for them is clamped to ``global`` and
reported as such. Antigravity uses the installed ``agy`` CLI
(``agy mcp add machina <command> ...``) and its global config
``~/.gemini/config/mcp_config.json``; it is detected and registered over MCP
but has no headless run adapter yet. Project-scope OpenCode files resolve
against the Machina checkout root (``_repo_root``), which is the project the
registration belongs to; in a wheel install that anchor is site-packages, so
project scope is refused with a pointer to ``--scope global`` (round-5 review
F3).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shlex
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

# State-file locking follows machina/connectors/store.py: an exclusive OS
# file lock on a sibling ``.lock`` file (POSIX flock; msvcrt on Windows).
_WINDOWS = os.name == "nt"
if _WINDOWS:  # pragma: no cover - platform branch
    import msvcrt
else:
    import fcntl

__all__ = [
    "PLATFORMS",
    "RUN_PLATFORMS",
    "ActionResult",
    "DetectResult",
    "EnableReport",
    "RunResult",
    "UnknownPlatform",
    "clear_detection_cache",
    "detect",
    "detect_cached",
    "detect_parallel",
    "disable",
    "enable",
    "enable_detected",
    "load_state",
    "resolve_platform",
    "run_supported",
    "run_task",
    "server_command",
    "state_path",
    "state_summary",
    "stdin_is_tty",
    "supported_runs",
]

SERVER_NAME = "machina"
SERVER_MODULE = "machina.mcp_server"

# Bounds: version/list/action spawns stay well under the 30s ceiling.
VERSION_TIMEOUT_SECONDS = 10.0
LIST_TIMEOUT_SECONDS = 20.0
ACTION_TIMEOUT_SECONDS = 30.0
RUNNING_TIMEOUT_SECONDS = 5.0

MAX_OUTPUT_CHARS = 32_000
MAX_STDERR_CHARS = 8_000
MAX_VERSION_CHARS = 200
MAX_DETAIL_CHARS = 500

STATE_FILENAME = "interop.json"
STATE_DIRNAME = ".machina"
STATE_ENV_OVERRIDE = "MACHINA_INTEROP_STATE_FILE"

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


class UnknownPlatform(ValueError):
    """The requested platform key is not one of the supported harnesses."""

    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.known = tuple(PLATFORMS)
        super().__init__(f"Unknown platform {platform!r}; choose one of: {', '.join(self.known)}")


# ---------------------------------------------------------------------------
# Platform descriptors
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlatformSpec:
    """Declarative descriptor for one external harness.

    ``binaries`` are candidate executable names in PATH order; ``list_args``
    produce that platform's MCP server listing (``list_json`` adds ``--json``
    for Codex); ``remove_args`` is ``None`` when the CLI has no remove
    subcommand (disable becomes a manual-step report). ``supports_scopes``
    names the registration scopes the CLI actually writes; ``enable_stdin`` /
    ``disable_stdin`` feed the one-line stdin the platform's interactive
    confirmation expects (Hermes).
    """

    key: str
    label: str
    binaries: tuple[str, ...]
    version_args: tuple[str, ...]
    list_args: tuple[str, ...]
    supports_scopes: tuple[str, ...]
    remove_args: tuple[str, ...] | None
    list_json: bool = False
    enable_stdin: str | None = None
    disable_stdin: str | None = None
    env_passthrough: tuple[str, ...] = field(default_factory=tuple)
    auth_args: tuple[str, ...] = field(default_factory=tuple)


PLATFORMS: dict[str, PlatformSpec] = {
    "opencode": PlatformSpec(
        key="opencode",
        label="OpenCode",
        binaries=("opencode",),
        version_args=("--version",),
        list_args=("mcp", "list"),
        supports_scopes=("project", "global"),
        remove_args=None,  # v2.0.26 `opencode mcp` has list/add/auth/logout only.
        env_passthrough=("XDG_CONFIG_HOME", "XDG_DATA_HOME"),
    ),
    "codex": PlatformSpec(
        key="codex",
        label="Codex",
        binaries=("codex",),
        version_args=("--version",),
        list_args=("mcp", "list"),
        list_json=True,  # `codex mcp list --json` — stable machine output.
        supports_scopes=("global",),  # `codex mcp add` writes ~/.codex/config.toml.
        remove_args=("mcp", "remove", SERVER_NAME),
        env_passthrough=("CODEX_HOME",),
    ),
    "hermes": PlatformSpec(
        key="hermes",
        label="Hermes",
        binaries=("hermes",),
        version_args=("--version",),
        list_args=("mcp", "list"),
        supports_scopes=("global",),  # `hermes mcp add` writes config.yaml (user-level).
        remove_args=("mcp", "remove", SERVER_NAME),
        # `hermes mcp add` probes the server ("discovery-first") and then asks
        # one enable-all question; `mcp remove` asks one confirm. A newline
        # answers both with their defaults (enable all / remove yes).
        enable_stdin="\n",
        disable_stdin="\n",
        env_passthrough=("HERMES_HOME",),
    ),
    "claude": PlatformSpec(
        key="claude",
        label="Claude Code",
        binaries=("claude",),
        version_args=("--version",),
        list_args=("mcp", "list"),
        supports_scopes=("project", "global"),  # CLI --scope project|user|local
        remove_args=("mcp", "remove", SERVER_NAME),
        env_passthrough=("CLAUDE_CONFIG_DIR",),
        auth_args=("auth", "status"),
    ),
    "antigravity": PlatformSpec(
        key="antigravity",
        label="Antigravity",
        binaries=("agy",),
        version_args=("--version",),
        list_args=("mcp", "list"),
        supports_scopes=("global",),  # `agy mcp add` writes ~/.gemini/config/mcp_config.json.
        remove_args=("mcp", "remove", SERVER_NAME),
    ),
}


def resolve_platform(platform: str) -> PlatformSpec:
    """Return the descriptor for *platform*, or raise ``UnknownPlatform``."""
    key = (platform or "").strip().lower()
    if key not in PLATFORMS:
        raise UnknownPlatform(platform)
    return PLATFORMS[key]


def _repo_root() -> Path:
    """Checkout/install root this module runs from (project-scope anchor)."""
    return Path(__file__).resolve().parent.parent


# Installed wheels resolve ``_repo_root()`` to a site-packages directory;
# registering project scope there would write next to the installed package
# instead of a real checkout (round-5 review F3).
_SITE_PACKAGES_DIRS = frozenset({"site-packages", "dist-packages"})

PROJECT_SCOPE_NEEDS_CHECKOUT = (
    "project scope needs a source checkout; use --scope global or run from the checkout"
)


def _in_site_packages(path: Path) -> bool:
    """True when *path* resolves inside an installed-package tree."""
    return any(part in _SITE_PACKAGES_DIRS for part in path.resolve().parts)


def _hermes_home() -> Path:
    override = os.environ.get("HERMES_HOME", "").strip()
    return Path(override) if override else Path.home() / ".hermes"


def _codex_home() -> Path:
    override = os.environ.get("CODEX_HOME", "").strip()
    return Path(override) if override else Path.home() / ".codex"


def _opencode_global_config() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "opencode" / "opencode.json"


def _claude_home_config() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser() / ".claude.json"
    return Path.home() / ".claude.json"


def _antigravity_global_config() -> Path:
    """Antigravity CLI/app global MCP config (``~/.gemini/config/mcp_config.json``)."""
    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def _config_files(spec: PlatformSpec) -> dict[str, Path]:
    """Known registration files per scope (used for pre-checks and fallback)."""
    if spec.key == "opencode":
        return {
            "project": _repo_root() / "opencode.json",
            "global": _opencode_global_config(),
        }
    if spec.key == "codex":
        return {"global": _codex_home() / "config.toml"}
    if spec.key == "hermes":
        return {"global": _hermes_home() / "config.yaml"}
    if spec.key == "claude":
        return {
            "project": _repo_root() / ".mcp.json",
            "global": _claude_home_config(),
        }
    if spec.key == "antigravity":
        return {"global": _antigravity_global_config()}
    return {}


# ---------------------------------------------------------------------------
# Registration argv templates (parameterized by interpreter + repo root)
# ---------------------------------------------------------------------------


def server_command() -> list[str]:
    """The stdio server command registered with every harness."""
    return [sys.executable, "-m", SERVER_MODULE]


def add_argv(spec: PlatformSpec, binary: str, scope: str) -> list[str]:
    """Argv that registers the Machina MCP server through the platform CLI."""
    command = server_command()
    if spec.key == "opencode":
        argv = [binary, "mcp", "add"]
        if scope == "global":
            argv.append("--global")
        return [*argv, SERVER_NAME, "--", *command]
    if spec.key == "codex":
        return [binary, "mcp", "add", SERVER_NAME, "--", *command]
    if spec.key == "hermes":
        return [
            binary,
            "mcp",
            "add",
            SERVER_NAME,
            "--command",
            sys.executable,
            "--args",
            "-m",
            SERVER_MODULE,
        ]
    if spec.key == "claude":
        claude_scope = "user" if scope == "global" else "project"
        return [
            binary,
            "mcp",
            "add",
            "--scope",
            claude_scope,
            SERVER_NAME,
            "--",
            *command,
        ]
    if spec.key == "antigravity":
        # `agy mcp add [flags] <name> <commandOrUrl> [args...]` (upsert).
        return [binary, "mcp", "add", SERVER_NAME, *command]
    raise UnknownPlatform(spec.key)  # pragma: no cover — descriptors are fixed


def remove_argv(spec: PlatformSpec, binary: str) -> list[str] | None:
    """Argv that removes the registration, or ``None`` when unsupported."""
    if spec.remove_args is None:
        return None
    return [binary, *spec.remove_args]


# ---------------------------------------------------------------------------
# Bounded child process runner (thin adapter over child_process.run_bounded)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ProcessResult:
    """Outcome of one bounded child process (internal to this module).

    Kept from before the F2 extraction; ``_run`` maps the shared runner's
    :class:`~machina.core.child_process.BoundedResult` onto it. The public
    ``RunResult`` (delegated ``run_task`` outcomes) is a distinct, frozen
    shape.
    """

    returncode: int | None
    output: str
    stderr: str
    timed_out: bool
    truncated: bool


def _child_process():
    """Lazily bound stdlib-only child-process mechanics (import-light)."""
    from machina.core import child_process

    return child_process


def _child_env(spec: PlatformSpec) -> dict[str, str]:
    """Minimal child environment without secrets, plus config-location vars.

    The shared allowlist deliberately drops unfamiliar variables; a few
    platform home/config overrides must survive so the CLI we talk to sees
    the same layout the user does (never credentials).
    """
    env = _child_process().sanitized_env(None)
    env["NO_COLOR"] = "1"
    if spec.key == "hermes":
        # Hermes is a Python CLI: without this its JSONL progress sits in a
        # block buffer until the child exits, which defeats live output.
        env["PYTHONUNBUFFERED"] = "1"
    for name in spec.env_passthrough:
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


_TRUNCATION_MARKER = "\n[truncated]"


def _bounded(text: str, limit: int) -> str:
    """Truncate *text* to at most *limit* characters, marker included."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= len(_TRUNCATION_MARKER):
        return _TRUNCATION_MARKER[:limit]
    return text[: limit - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER


def _redact_output(text: str) -> str:
    """ANSI-stripped, secret-redacted diagnostics (round-5 review N2').

    Platform CLI output can echo credentials (a token in an error message);
    the redactor is bound lazily (same idiom as ``machina/mcp_server``) so
    importing this module stays stdlib-only, and a redaction failure
    degrades to the raw text rather than dropping the diagnostic.
    """
    text = _strip_ansi(text).strip()
    try:
        from machina.memory.redaction import redact_secrets

        return redact_secrets(text).text
    except Exception:
        # A diagnostic is never worth leaking a credential: fail closed.
        return "[redaction unavailable]"


def _run(
    argv: list[str],
    *,
    env: dict[str, str],
    timeout: float,
    stdin_text: str | None = None,
    cwd: Path | None = None,
    cancel_event: threading.Event | None = None,
    on_output: Callable[[str, str], None] | None = None,
) -> _ProcessResult:
    """Run one child through the shared bounded runner (round-5 review F2).

    Thin adapter over ``machina.core.child_process.run_bounded``: process
    group + kill-tree deadline, twin capped readers, optional stdin text,
    and spawn failures returned in ``stderr`` (never raised). The project
    anchor ``_repo_root()`` stays this module's default child cwd; a missing
    anchor falls back to the call-time launch directory inside the leaf.
    """
    anchor: Path | None = cwd if cwd is not None else _repo_root()
    if cwd is None and anchor is not None and not anchor.is_dir():
        anchor = None
    cancellation = {"cancel_event": cancel_event} if cancel_event is not None else {}
    result = _child_process().run_bounded(
        argv,
        env=env,
        timeout=timeout,
        stdin_text=stdin_text,
        cwd=anchor,
        max_stdout=MAX_OUTPUT_CHARS,
        max_stderr=MAX_STDERR_CHARS,
        on_output=on_output,
        **cancellation,
    )
    return _ProcessResult(
        returncode=result.returncode,
        output=result.stdout,
        stderr=result.stderr,
        timed_out=result.timed_out,
        truncated=result.truncated,
    )


def _which(spec: PlatformSpec) -> str | None:
    for name in spec.binaries:
        found = shutil.which(name)
        if found:
            return found
    return None


# ---------------------------------------------------------------------------
# Output parsing (per platform)
# ---------------------------------------------------------------------------

# A listing row starts with optional status marks then the server name.
_ROW_RE = re.compile(r"^[^\w.-]*([A-Za-z0-9][\w.-]*)")
_SKIP_NAMES = frozenset({"name", "mcp", "servers", "server", "status", "transport", "tools"})
_MARKS_RE = re.compile(r"[^\w.-]+")
_STATUS_RE = re.compile(r"\b(connected|enabled|disabled|failed|error|unavailable)\b")


def _clean_row(line: str) -> tuple[str, str] | None:
    """Split one listing row into (name, status-ish trailing text)."""
    stripped = line.strip()
    if not stripped or set(stripped) <= {"─", "-", "="}:
        return None
    match = _ROW_RE.match(stripped)
    if not match:
        return None
    name = match.group(1)
    if name.lower() in _SKIP_NAMES:
        return None
    rest = stripped[match.end() :]
    status_match = _STATUS_RE.search(rest)
    if status_match:
        return name, status_match.group(1)
    status = " ".join(part for part in _MARKS_RE.split(rest) if part)
    return name, status[:80]


def _parse_text_listing(text: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for line in _strip_ansi(text).splitlines():
        row = _clean_row(line)
        if row is not None:
            rows.append(row)
    return rows


def _parse_opencode_listing(text: str) -> list[tuple[str, str]]:
    return _parse_text_listing(text)


def _parse_hermes_listing(text: str) -> list[tuple[str, str]]:
    return _parse_text_listing(text)


def _parse_antigravity_listing(text: str) -> list[tuple[str, str]]:
    """Parse ``agy mcp list`` rows (NAME TYPE STATUS COMMAND/URL table)."""
    rows: list[tuple[str, str]] = []
    for line in _strip_ansi(text).splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("no mcp servers"):
            continue
        row = _clean_row(stripped)
        if row is not None:
            rows.append(row)
    return rows


def _parse_codex_listing(text: str, *, json_mode: bool) -> list[tuple[str, str]]:
    if not json_mode:
        return _parse_text_listing(text)
    payload = json.loads(_strip_ansi(text))
    if isinstance(payload, dict):
        payload = payload.get("servers", payload.get("mcpServers"))
    if not isinstance(payload, list):
        raise ValueError("unexpected codex mcp list --json shape")
    rows: list[tuple[str, str]] = []
    for entry in payload:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        enabled = entry.get("enabled", True)
        status = "enabled" if enabled else "disabled"
        if entry.get("disabled_reason"):
            status = f"{status} ({entry['disabled_reason']})"
        rows.append((str(entry["name"]), status))
    return rows


_CLAUDE_MCP_LINE_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]{0,99})\s*:\s*(.*)$")
_CLAUDE_HEALTH_MARKERS = (
    ("needs authentication", "needs_authentication"),
    ("requires authentication", "needs_authentication"),
    ("failed to connect", "failed"),
    ("connection error", "failed"),
    ("pending approval", "pending_approval"),
    ("rejected", "rejected"),
    ("blocked by enterprise", "blocked"),
    ("disabled", "disabled"),
    ("connected", "connected"),
)


def _parse_claude_listing(text: str) -> list[tuple[str, str]]:
    """Parse ``claude mcp list`` health lines (name: command - status)."""
    rows: list[tuple[str, str]] = []
    for raw_line in _strip_ansi(text).splitlines():
        match = _CLAUDE_MCP_LINE_RE.match(raw_line.strip())
        if not match:
            continue
        name = match.group(1).strip()
        if name.lower() in _SKIP_NAMES:
            continue
        tail = match.group(2).lower()
        status = ""
        for marker, canonical in _CLAUDE_HEALTH_MARKERS:
            if marker in tail:
                status = canonical
                break
        if not status:
            # Keep the final compact token; callers use it as display detail.
            parts = [part for part in re.split(r"[-–—|]+", tail) if part.strip()]
            status = (parts[-1].strip() if parts else "")[:80]
        rows.append((name, status))
    return rows


def _parse_listing(spec: PlatformSpec, text: str) -> list[tuple[str, str]]:
    if spec.key == "codex":
        return _parse_codex_listing(text, json_mode=spec.list_json)
    if spec.key == "opencode":
        return _parse_opencode_listing(text)
    if spec.key == "hermes":
        return _parse_hermes_listing(text)
    if spec.key == "claude":
        return _parse_claude_listing(text)
    if spec.key == "antigravity":
        return _parse_antigravity_listing(text)
    return _parse_text_listing(text)  # pragma: no cover


@dataclass(frozen=True)
class _ListProbe:
    """Outcome of one ``<platform> mcp list`` probe."""

    ran: bool
    found: bool
    status: str
    detail: str


def _probe_list(spec: PlatformSpec, binary: str | None) -> _ListProbe:
    """Run the platform's list command and look for the machina entry."""
    if not binary:
        return _ListProbe(False, False, "", "platform CLI not installed")
    argv = [binary, *spec.list_args]
    if spec.list_json:
        argv.append("--json")
    result = _run(argv, env=_child_env(spec), timeout=LIST_TIMEOUT_SECONDS)
    if result.timed_out:
        return _ListProbe(False, False, "", "list command timed out")
    if result.returncode != 0:
        detail = _bounded(_redact_output(result.stderr or result.output), MAX_DETAIL_CHARS)
        return _ListProbe(False, False, "", f"list command failed ({detail or 'no output'})")
    try:
        rows = _parse_listing(spec, result.output)
    except ValueError as error:
        return _ListProbe(False, False, "", f"could not parse list output ({error})")
    for name, status in rows:
        if name == SERVER_NAME:
            return _ListProbe(True, True, status, f"listed ({status or 'present'})")
    return _ListProbe(True, False, "", "not listed")


def _probe_version(spec: PlatformSpec, binary: str) -> str | None:
    result = _run(
        [binary, *spec.version_args], env=_child_env(spec), timeout=VERSION_TIMEOUT_SECONDS
    )
    if result.timed_out or result.returncode != 0:
        return None
    for line in _redact_output(result.output).splitlines():
        line = line.strip()
        if line:
            return line[:MAX_VERSION_CHARS]
    return None


def _line_matches_binary(line: str, names: tuple[str, ...]) -> bool:
    try:
        pid_text, _, command = line.strip().partition(" ")
        if pid_text.isdigit() and int(pid_text) == os.getpid():
            return False
    except (ValueError, AttributeError):
        command = line
    if not command.strip():
        return False
    for name in names:
        if re.search(rf"(^|[/\s]){re.escape(name)}(\s|$)", command):
            return True
    return False


def _scan_env() -> dict[str, str]:
    """Minimal environment for a process-list probe (no platform config)."""
    env = _child_process().sanitized_env(None)
    env["NO_COLOR"] = "1"
    return env


def _process_lines() -> list[str]:
    """One bounded process-list scan covering every supported harness.

    Detection used to spawn ``pgrep``/``ps`` once per platform; a sweep now
    shares a single scan. Never raises: an unavailable or failed probe yields
    an empty list, which reads as "not running".
    """
    names = tuple(dict.fromkeys(name for spec in PLATFORMS.values() for name in spec.binaries))
    pattern = "|".join(re.escape(name) for name in names)
    try:
        pgrep = shutil.which("pgrep")
        if os.name != "nt" and pgrep:
            result = _run([pgrep, "-fl", pattern], env=_scan_env(), timeout=RUNNING_TIMEOUT_SECONDS)
            return result.output.splitlines() if result.returncode in (0, 1) else []
        ps = shutil.which("ps")
        if not ps:
            return []
        result = _run(
            [ps, "-axo", "pid=,command="], env=_scan_env(), timeout=RUNNING_TIMEOUT_SECONDS
        )
        return result.output.splitlines()
    except Exception:
        return []


def _is_running(spec: PlatformSpec, lines: list[str] | None = None) -> bool:
    """Best-effort process-list scan for the platform binary. Never raises.

    ``lines`` lets a detection sweep reuse one shared process scan; when
    omitted this performs its own bounded scan (single-platform callers).
    """
    try:
        candidates = _process_lines() if lines is None else lines
        return any(_line_matches_binary(line, spec.binaries) for line in candidates)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Config-file evidence (fallback + scope-aware idempotency pre-check)
# ---------------------------------------------------------------------------

_TOML_SECTION_RE = re.compile(r'^\s*\[mcp_servers\.(?:machina|"machina")\]\s*$', re.MULTILINE)


def _registered_in_file(spec: PlatformSpec, path: Path) -> bool:
    """True when *path* holds a machina entry (best effort, never raises)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if spec.key == "opencode":
        try:
            data = json.loads(text)
        except ValueError:
            return False
        mcp = data.get("mcp") if isinstance(data, dict) else None
        if not isinstance(mcp, dict):
            return False
        servers = mcp.get("servers")
        if isinstance(servers, dict) and SERVER_NAME in servers:
            return True
        return SERVER_NAME in {k for k, v in mcp.items() if isinstance(v, dict)}
    if spec.key == "codex":
        return _TOML_SECTION_RE.search(text) is not None
    if spec.key == "hermes":
        # Indentation scan: a `machina:` child of the top-level `mcp_servers:`
        # block (the shape `hermes mcp add` writes).
        inside = False
        for line in text.splitlines():
            if re.match(r"^mcp_servers\s*:", line):
                inside = True
                continue
            if inside:
                if line.strip() and not line[0].isspace():
                    break
                if re.match(r"^\s+machina\s*:", line) and not re.match(r"^\s{8,}", line):
                    return True
        return False
    if spec.key in ("claude", "antigravity"):
        # Both store stdio servers under a top-level "mcpServers" object in
        # their JSON config (~/.claude.json / .mcp.json, ~/.gemini/config/mcp_config.json).
        try:
            data = json.loads(text)
        except ValueError:
            return False
        if not isinstance(data, dict):
            return False
        servers = data.get("mcpServers")
        return isinstance(servers, dict) and SERVER_NAME in servers
    return False


def _file_scopes(spec: PlatformSpec) -> list[str]:
    return [scope for scope, path in _config_files(spec).items() if _registered_in_file(spec, path)]


# ---------------------------------------------------------------------------
# State file (~/.machina/interop.json)
# ---------------------------------------------------------------------------


def state_path() -> Path:
    """Path of the interop state file (env override for tests)."""
    override = os.environ.get(STATE_ENV_OVERRIDE, "").strip()
    if override:
        return Path(override)
    return Path.home() / STATE_DIRNAME / STATE_FILENAME


def load_state() -> dict[str, Any]:
    """Read the state file; missing/corrupt content reads as empty."""
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def state_summary() -> dict[str, Any]:
    """Compact, spawn-free harness picture for ``harness_status``.

    Reads the persisted state file and answers a PATH lookup only — no
    version/list/running probes — so the agent's live self-status stays fast
    and cannot hang on a harness CLI. Each platform reports ``installed``
    (best-effort PATH lookup) and what Machina last recorded: ``enabled``,
    ``scope`` and ``registered`` (enabled *and* the last verify passed). This
    lets the agent answer "are you connected to opencode?" truthfully without
    claiming a registration Machina never verified — or one that was removed.
    """
    state = load_state()
    platforms: dict[str, Any] = {}
    for key, spec in PLATFORMS.items():
        entry = state.get(key)
        entry = entry if isinstance(entry, dict) else {}
        verify = entry.get("verify")
        verify = verify if isinstance(verify, dict) else {}
        enabled = bool(entry.get("enabled")) if "enabled" in entry else None
        # A verified *removal* also stores ``verify.ok`` true (absence
        # confirmed), so registration needs both enabled and a passing verify.
        platforms[key] = {
            "label": spec.label,
            "installed": _which(spec) is not None,
            "enabled": enabled,
            "scope": entry.get("scope"),
            "registered": enabled is True and bool(verify.get("ok")),
        }
    return {"state_file": str(state_path()), "platforms": platforms}


def _save_state(state: dict[str, Any]) -> None:
    """Atomic write (temp + os.replace), mode 0600."""
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".interop-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@contextlib.contextmanager
def _state_lock() -> Iterator[None]:
    """Exclusive lock around one state read-modify-write (round-5 review N1').

    ``_record_state`` is load -> merge -> atomic replace; two concurrent
    writers could interleave and the last replace would drop the other's
    keys. Mirroring ``machina/connectors/store.py``, an exclusive OS lock on
    a sibling ``.lock`` file serializes the whole section (POSIX flock;
    msvcrt on Windows). The lock file is created but never holds state, and
    the atomic replace keeps the state file always readable.
    """
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        if _WINDOWS:  # pragma: no cover - platform branch
            # msvcrt locks a byte range from the current file position. Two
            # first writers can both observe an empty file; once one has
            # written the sentinel and taken the lock, the other's write can
            # raise PermissionError. That is benign as long as the byte now
            # exists, so re-check instead of dropping the writer.
            if os.fstat(fd).st_size == 0:
                try:
                    os.write(fd, b"\0")
                except PermissionError:
                    if os.fstat(fd).st_size == 0:
                        raise
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
        acquired = True
        yield
    finally:
        try:
            if acquired:
                if _WINDOWS:  # pragma: no cover - platform branch
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _record_state(
    spec: PlatformSpec,
    *,
    enabled: bool,
    scope: str,
    verify: dict[str, Any],
    binary: str | None,
    version: str | None,
) -> None:
    with _state_lock():
        state = load_state()
        previous = state.get(spec.key)
        previous = previous if isinstance(previous, dict) else {}
        registered_at = (
            previous.get("registered_at")
            if not enabled
            else previous.get("registered_at") or _now_iso()
        )
        state[spec.key] = {
            "enabled": bool(enabled),
            "scope": scope,
            "registered_at": registered_at,
            "verify": {"ok": bool(verify.get("ok")), "detail": str(verify.get("detail", ""))},
            "binary": binary,
            "version": version,
        }
        _save_state(state)


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthProbe:
    """Bounded read-only CLI auth-status probe result (never reads auth files)."""

    checked: bool = False
    authenticated: bool | None = None
    method: str | None = None
    detail: str = ""
    failed: bool = False
    timed_out: bool = False


def _parse_claude_cli_status(text: str) -> tuple[bool | None, str | None, str]:
    """Parse JSON from ``claude auth status`` (or a short textual fallback)."""
    cleaned = _strip_ansi(text or "").strip()
    if not cleaned:
        return None, None, "empty auth status output"
    for candidate in (cleaned,):
        try:
            payload = json.loads(candidate)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            logged_in = payload.get("loggedIn")
            if not isinstance(logged_in, bool):
                logged_in = payload.get("logged_in")
            if not isinstance(logged_in, bool):
                logged_in = None
            method = payload.get("authMethod") or payload.get("auth_method")
            method_text = (
                str(method).strip().lower()[:40]
                if isinstance(method, str) and method.strip()
                else None
            )
            detail = "logged in" if logged_in else "not logged in"
            if method_text and method_text != "none":
                detail = f"{detail} ({method_text})"
            return logged_in, method_text, detail
    lowered = cleaned.lower()
    if "not logged in" in lowered or "logged out" in lowered or "no active" in lowered:
        return False, None, "not logged in"
    if "logged in" in lowered:
        return True, None, "logged in"
    return None, None, "unrecognized auth status output"


def _probe_auth(spec: PlatformSpec, binary: str) -> AuthProbe:
    """Read-only, bounded CLI auth-status check for platforms that support it."""
    if not spec.auth_args:
        return AuthProbe()
    try:
        result = _run(
            [binary, *spec.auth_args],
            env=_child_env(spec),
            timeout=VERSION_TIMEOUT_SECONDS,
        )
    except Exception as error:
        return AuthProbe(
            checked=True, detail=f"auth probe unavailable ({type(error).__name__})", failed=True
        )
    if result.timed_out:
        return AuthProbe(checked=True, detail="auth probe timed out", timed_out=True, failed=True)
    output = _redact_output((result.output or "") + (result.stderr or ""))
    authenticated, method, detail = _parse_claude_cli_status(output)
    # `claude auth status` exits 0 when logged in and 1 when not logged in;
    # parse output regardless because the JSON is still descriptive.
    if authenticated is None and result.returncode == 1:
        return AuthProbe(
            checked=True,
            authenticated=False,
            method=None,
            detail=detail or "not logged in",
            failed=False,
        )
    if authenticated is None and result.returncode not in (0, None):
        return AuthProbe(
            checked=True,
            authenticated=None,
            detail=f"auth probe failed ({detail or f'exit {result.returncode}'})",
            failed=True,
        )
    return AuthProbe(
        checked=True,
        authenticated=authenticated,
        method=method,
        detail=detail,
    )


@dataclass
class DetectResult:
    """One platform's live interop picture."""

    platform: str
    label: str
    installed: bool
    binary: str | None
    version: str | None
    running: bool
    registered: bool
    registered_detail: str
    scopes: list[str]
    enabled: bool | None
    state_scope: str | None
    notes: list[str]
    authenticated: bool | None = None
    auth_method: str | None = None
    auth_detail: str = ""
    auth_required: bool | None = None

    @property
    def enabled_cell(self) -> str:
        """Compact display for the status table: yes / no / manual."""
        if self.enabled is not None:
            return "yes" if self.enabled else "no"
        return "manual" if self.registered else "no"


def detect_platform(
    spec: PlatformSpec,
    state: dict[str, Any] | None = None,
    process_lines: list[str] | None = None,
) -> DetectResult:
    """Detect one platform: installed, version, running, registered, enabled.

    ``process_lines`` is an optional shared process scan from a multi-platform
    sweep; omitting it keeps the standalone bounded scan.
    """
    if state is None:
        state = load_state()
    binary = _which(spec)
    installed = binary is not None
    auth = AuthProbe()
    if binary:
        # The probes are independent bounded children. Running them together
        # keeps a slow `mcp list` on one platform from serializing behind the
        # version/running checks (Hermes is the observed worst case).
        with ThreadPoolExecutor(max_workers=4) as pool:
            version_future = pool.submit(_probe_version, spec, binary)
            list_future = pool.submit(_probe_list, spec, binary)
            auth_future = pool.submit(_probe_auth, spec, binary) if spec.auth_args else None
            if process_lines is None:
                running_future = pool.submit(_is_running, spec)
                version = version_future.result()
                probe = list_future.result()
                running = running_future.result()
                auth = auth_future.result() if auth_future is not None else AuthProbe()
            else:
                version = version_future.result()
                probe = list_future.result()
                running = _is_running(spec, process_lines)
                auth = auth_future.result() if auth_future is not None else AuthProbe()
    else:
        version = None
        probe = _ListProbe(False, False, "", "not installed")
        running = False
    file_scopes = _file_scopes(spec)
    registered = probe.found or bool(file_scopes)
    notes: list[str] = []
    if not installed:
        notes.append(f"not installed ({spec.binaries[0]} not on PATH)")
    if file_scopes and not probe.found:
        notes.append(f"config entry in {', '.join(file_scopes)} scope")
    entry = state.get(spec.key)
    entry = entry if isinstance(entry, dict) else None
    enabled = bool(entry.get("enabled")) if entry else None
    state_scope = str(entry.get("scope")) if entry and entry.get("scope") else None
    if registered and entry is None:
        notes.append("registered outside Machina's state (shows as manual)")
    if not registered and entry is not None and entry.get("enabled"):
        notes.append("state says enabled but no registration found")
    if auth.checked:
        if auth.timed_out:
            notes.append("auth probe timed out")
        elif auth.failed and auth.authenticated is not True:
            notes.append(f"auth probe failed: {auth.detail}")
        elif auth.authenticated is False:
            notes.append(f"authentication required ({auth.detail})")
    if probe.found and probe.status == "needs_authentication":
        notes.append("MCP server needs authentication")
    elif probe.found and probe.status == "failed":
        notes.append("MCP server failed to connect")
    auth_required = None
    if auth.checked and auth.authenticated is False:
        auth_required = True
    elif probe.found and probe.status == "needs_authentication":
        auth_required = True
    elif auth.authenticated is True:
        auth_required = False
    return DetectResult(
        platform=spec.key,
        label=spec.label,
        installed=installed,
        binary=binary,
        version=version,
        running=running,
        registered=registered,
        registered_detail=probe.detail,
        scopes=file_scopes,
        enabled=enabled,
        state_scope=state_scope,
        notes=notes,
        authenticated=auth.authenticated if auth.checked else None,
        auth_method=auth.method if auth.checked else None,
        auth_detail=auth.detail if auth.checked else "",
        auth_required=auth_required,
    )


def detect(platforms: list[str] | tuple[str, ...] | None = None) -> dict[str, DetectResult]:
    """Detect every supported platform (or the requested subset), in order."""
    keys = list(platforms) if platforms else list(PLATFORMS)
    state = load_state()
    lines = _process_lines()
    results: dict[str, DetectResult] = {}
    for key in keys:
        spec = resolve_platform(key)
        results[spec.key] = detect_platform(spec, state, lines)
    _remember_detection(results)
    return results


def detect_parallel(
    platforms: list[str] | tuple[str, ...] | None = None,
) -> dict[str, DetectResult]:
    """Live detection with one worker per platform.

    The probes themselves are still bounded child processes; this only stops
    one platform's CLI from delaying every other platform's answer. Results
    use the same ``DetectResult`` shape as :func:`detect`.
    """
    keys = list(platforms) if platforms else list(PLATFORMS)
    state = load_state()
    results: dict[str, DetectResult] = {}
    if not keys:
        return results
    specs = {key: resolve_platform(key) for key in keys}
    lines = _process_lines()
    with ThreadPoolExecutor(max_workers=min(3, len(specs))) as pool:
        futures = {
            key: pool.submit(detect_platform, spec, state, lines) for key, spec in specs.items()
        }
        for key, future in futures.items():
            results[specs[key].key] = future.result()
    _remember_detection(results)
    return results


_DETECT_CACHE_LOCK = threading.Lock()
_DETECT_CACHE: tuple[float, str, dict[str, DetectResult]] | None = None
_DETECT_THREAD: threading.Thread | None = None


def _remember_detection(results: dict[str, DetectResult]) -> None:
    """Remember the last complete live detection for the fast snapshot."""
    global _DETECT_CACHE
    if not results:
        return
    checked_at = datetime.now(UTC).isoformat(timespec="seconds")
    with _DETECT_CACHE_LOCK:
        _DETECT_CACHE = (time.monotonic(), checked_at, dict(results))


def clear_detection_cache() -> None:
    """Drop the last complete detection (tests and explicit refreshes)."""
    global _DETECT_CACHE
    with _DETECT_CACHE_LOCK:
        _DETECT_CACHE = None


def _fast_detection() -> dict[str, DetectResult]:
    """Spawn-free snapshot: PATH + state + config files, plus cached probes.

    Version and running state are reused only from a prior complete detection.
    Registration is authoritative enough for the picker: a platform config
    entry or Machina's verified persisted state both count. If neither has
    ever answered, version stays ``None`` and the UI simply says installed.
    """
    state = load_state()
    with _DETECT_CACHE_LOCK:
        cached = dict(_DETECT_CACHE[2]) if _DETECT_CACHE is not None else {}
    results: dict[str, DetectResult] = {}
    for key, spec in PLATFORMS.items():
        binary = _which(spec)
        installed = binary is not None
        entry = state.get(key)
        entry = entry if isinstance(entry, dict) else {}
        verify = entry.get("verify")
        verify = verify if isinstance(verify, dict) else {}
        enabled = bool(entry.get("enabled")) if "enabled" in entry else None
        state_scope = str(entry.get("scope")) if entry.get("scope") else None
        file_scopes = _file_scopes(spec)
        registered = bool(file_scopes) or (enabled is True and bool(verify.get("ok")))
        prior = cached.get(key)
        version = prior.version if prior is not None else entry.get("version")
        running = bool(prior.running) if prior is not None else False
        notes: list[str] = []
        if not installed:
            notes.append(f"not installed ({spec.binaries[0]} not on PATH)")
        if file_scopes and not (enabled is True and bool(verify.get("ok"))):
            notes.append(f"config entry in {', '.join(file_scopes)} scope")
        if prior is None and installed:
            notes.append("version will refresh in the background")
        results[key] = DetectResult(
            platform=key,
            label=spec.label,
            installed=installed,
            binary=binary,
            version=version,
            running=running,
            registered=registered,
            registered_detail=(
                f"config entry in {', '.join(file_scopes)} scope"
                if file_scopes
                else "state verified"
                if registered
                else "not registered"
            ),
            scopes=file_scopes,
            enabled=enabled,
            state_scope=state_scope,
            notes=notes,
            authenticated=None,
            auth_method=None,
            auth_detail="",
            auth_required=None,
        )
    return results


def _start_detection_refresh() -> bool:
    """Start one background live detection; return whether a new one started."""
    global _DETECT_THREAD
    with _DETECT_CACHE_LOCK:
        if _DETECT_THREAD is not None and _DETECT_THREAD.is_alive():
            return False
        thread = threading.Thread(
            target=_background_detection,
            name="machina-interop-refresh",
            daemon=True,
        )
        _DETECT_THREAD = thread
        thread.start()
        return True


def _background_detection() -> None:
    started = time.perf_counter()
    try:
        results = detect_parallel()
        logger.debug(
            "interop background detection complete platforms=%s elapsed_ms=%.1f",
            len(results),
            (time.perf_counter() - started) * 1000.0,
        )
    except Exception as error:
        logger.warning("interop background detection failed: %s", error)


def detect_cached(
    *,
    max_age_seconds: float = 300.0,
    refresh: bool = True,
) -> tuple[dict[str, DetectResult], dict[str, Any]]:
    """Return a fast harness snapshot, optionally refreshing probes in the background.

    ``cached`` in the metadata means the caller is seeing the spawn-free
    snapshot because no complete detection is fresh enough. The background
    thread updates the cache for the next call; this call never waits on it.
    """
    now = time.monotonic()
    with _DETECT_CACHE_LOCK:
        cached = _DETECT_CACHE
        if cached is not None and now - cached[0] <= max_age_seconds:
            return dict(cached[2]), {
                "cached": False,
                "checked_at": cached[1],
                "refreshing": bool(_DETECT_THREAD and _DETECT_THREAD.is_alive()),
            }
    fast = _fast_detection()
    started = _start_detection_refresh() if refresh else False
    with _DETECT_CACHE_LOCK:
        checked_at = _DETECT_CACHE[1] if _DETECT_CACHE is not None else None
        refreshing = started or bool(_DETECT_THREAD and _DETECT_THREAD.is_alive())
    return fast, {"cached": True, "checked_at": checked_at, "refreshing": refreshing}


# ---------------------------------------------------------------------------
# Enable / disable
# ---------------------------------------------------------------------------


@dataclass
class ActionResult:
    """Outcome of an enable/disable attempt."""

    platform: str
    action: str
    ok: bool
    changed: bool
    message: str
    steps: list[str] = field(default_factory=list)
    verify: dict[str, Any] = field(default_factory=dict)
    argv: list[list[str]] = field(default_factory=list)


def _effective_scope(spec: PlatformSpec, scope: str) -> tuple[str, list[str]]:
    """Clamp the requested scope to what the platform CLI actually supports."""
    requested = (scope or "project").strip().lower()
    if requested not in ("project", "global"):
        raise ValueError(f"scope must be project or global, got {scope!r}")
    if requested in spec.supports_scopes:
        return requested, []
    if "global" in spec.supports_scopes:
        return "global", [
            f"{spec.label} registers user-level only (no project scope); using global scope"
        ]
    return requested, []  # unreachable with current descriptors


def _verify_presence(spec: PlatformSpec, scope: str) -> dict[str, Any]:
    """Confirm a machina entry exists (platform listing or config file)."""
    binary = _which(spec)
    probe = _probe_list(spec, binary) if binary else _ListProbe(False, False, "", "not installed")
    if binary:
        list_args = [*spec.list_args, *(["--json"] if spec.list_json else [])]
        list_display = f"{Path(binary).name} {shlex.join(list_args)}"
    else:
        list_display = "mcp list"
    if probe.ran and probe.found:
        return {"ok": True, "detail": f"present in `{list_display}` ({probe.status or 'found'})"}
    path = _config_files(spec).get(scope)
    if path is not None and _registered_in_file(spec, path):
        return {"ok": True, "detail": f"present in {path}"}
    if probe.ran:
        target = f" or {path}" if path is not None else ""
        return {"ok": False, "detail": f"not present in `{list_display}`{target}"}
    return {"ok": False, "detail": probe.detail or "could not verify registration"}


def _verify_absence(spec: PlatformSpec, scope: str) -> dict[str, Any]:
    """Confirm no machina entry remains (listing clean and config file clean)."""
    binary = _which(spec)
    probe = _probe_list(spec, binary) if binary else _ListProbe(False, False, "", "not installed")
    if probe.ran and probe.found:
        return {"ok": False, "detail": f"still listed ({probe.status or 'present'})"}
    path = _config_files(spec).get(scope)
    if path is not None and _registered_in_file(spec, path):
        return {"ok": False, "detail": f"still present in {path}"}
    if probe.ran:
        checked = f"config file {path}" if path is not None else "config files"
        return {"ok": True, "detail": f"absent from `mcp list` and {checked}"}
    if path is not None:
        return {"ok": True, "detail": f"absent from config file {path} (list unavailable)"}
    return {"ok": False, "detail": probe.detail or "could not verify removal"}


def enable(
    platform: str,
    *,
    scope: str = "project",
    dry_run: bool = False,
) -> ActionResult:
    """Idempotently register Machina's MCP server with *platform*.

    Returns an :class:`ActionResult`; never raises for platform-side failures
    (only ``UnknownPlatform``/``ValueError`` for bad input). With
    ``dry_run=True`` no subprocess is spawned — the planned argv is returned.
    """
    spec = resolve_platform(platform)
    try:
        effective_scope, scope_notes = _effective_scope(spec, scope)
    except ValueError as error:
        return ActionResult(spec.key, "enable", False, False, str(error))

    binary = _which(spec)
    steps: list[str] = list(scope_notes)
    if not binary:
        return ActionResult(
            spec.key,
            "enable",
            False,
            False,
            f"{spec.label} is not installed ({spec.binaries[0]} not on PATH).",
            steps=steps,
        )

    # F3: in a wheel install the project anchor is site-packages, so a
    # project-scope registration would target the installed package instead
    # of a real checkout. Refuse with the actionable alternative; global
    # scope carries no anchor and keeps working everywhere.
    if effective_scope == "project" and _in_site_packages(_repo_root()):
        steps.append(f"project scope anchor is an installed package: {_repo_root()}")
        return ActionResult(
            spec.key,
            "enable",
            False,
            False,
            PROJECT_SCOPE_NEEDS_CHECKOUT,
            steps=steps,
        )

    argv = add_argv(spec, binary, effective_scope)
    if dry_run:
        steps.append(f"would run: {shlex.join(argv)}")
        return ActionResult(
            spec.key,
            "enable",
            True,
            False,
            f"dry run: would register `{SERVER_NAME}` for {spec.label} ({effective_scope} scope).",
            steps=steps,
            argv=[argv],
        )

    version = _probe_version(spec, binary)

    # Idempotency: a machina entry already in this scope's config file means
    # registration is done — refresh verification and state, mutate nothing.
    path = _config_files(spec).get(effective_scope)
    if path is not None and _registered_in_file(spec, path):
        verify = _verify_presence(spec, effective_scope)
        _record_state(
            spec, enabled=True, scope=effective_scope, verify=verify, binary=binary, version=version
        )
        steps.append(f"already registered in {path}; no changes made")
        return ActionResult(
            spec.key,
            "enable",
            verify.get("ok", True),
            False,
            f"`{SERVER_NAME}` is already registered for {spec.label} "
            f"({effective_scope} scope); no changes made.",
            steps=steps,
            verify=verify,
            argv=[argv],
        )

    steps.append(f"run: {shlex.join(argv)}")
    result = _run(
        argv, env=_child_env(spec), timeout=ACTION_TIMEOUT_SECONDS, stdin_text=spec.enable_stdin
    )
    if result.timed_out:
        steps.append("registration command timed out (killed)")
    else:
        steps.append(f"registration command exited {result.returncode}")
    tail = _bounded(_redact_output((result.output or "") + (result.stderr or "")), 800)
    if tail:
        steps.append(f"output: {tail}")

    verify = _verify_presence(spec, effective_scope)
    ok = bool(verify.get("ok")) and not result.timed_out
    _record_state(
        spec, enabled=ok, scope=effective_scope, verify=verify, binary=binary, version=version
    )
    message = (
        f"registered `{SERVER_NAME}` for {spec.label} ({effective_scope} scope) and verified it."
        if ok
        else f"registration of `{SERVER_NAME}` for {spec.label} did not verify: {verify.get('detail', '')}"
    )
    return ActionResult(
        spec.key, "enable", ok, True, message, steps=steps, verify=verify, argv=[argv]
    )


def disable(platform: str) -> ActionResult:
    """Remove the Machina registration where the CLI supports it.

    Platforms without a remove subcommand (OpenCode) return ``ok=False`` with
    the exact manual step; an already-absent entry is a successful no-op.
    """
    spec = resolve_platform(platform)
    binary = _which(spec)
    if not binary:
        return ActionResult(
            spec.key,
            "disable",
            False,
            False,
            f"{spec.label} is not installed ({spec.binaries[0]} not on PATH).",
        )
    version = _probe_version(spec, binary)
    probe = _probe_list(spec, binary)
    file_scopes = _file_scopes(spec)
    present = probe.found or bool(file_scopes)

    if not present:
        verify = _verify_absence(spec, "global" if "global" in spec.supports_scopes else "project")
        _record_state(
            spec,
            enabled=False,
            scope=spec.supports_scopes[0],
            verify=verify,
            binary=binary,
            version=version,
        )
        return ActionResult(
            spec.key,
            "disable",
            True,
            False,
            f"`{SERVER_NAME}` is not registered for {spec.label}; nothing to remove.",
            verify=verify,
        )

    argv = remove_argv(spec, binary)
    if argv is None:
        files = ", ".join(str(p) for p in _config_files(spec).values())
        return ActionResult(
            spec.key,
            "disable",
            False,
            False,
            f"{spec.label}'s CLI has no MCP remove subcommand; delete the "
            f"`{SERVER_NAME}` entry manually from: {files}",
            steps=[f"edit {files} and remove the `{SERVER_NAME}` entry"],
        )

    steps = [f"run: {shlex.join(argv)}"]
    result = _run(
        argv, env=_child_env(spec), timeout=ACTION_TIMEOUT_SECONDS, stdin_text=spec.disable_stdin
    )
    if result.timed_out:
        steps.append("remove command timed out (killed)")
    else:
        steps.append(f"remove command exited {result.returncode}")
    tail = _bounded(_redact_output((result.output or "") + (result.stderr or "")), 800)
    if tail:
        steps.append(f"output: {tail}")

    scope = "global" if "global" in spec.supports_scopes else "project"
    verify = _verify_absence(spec, scope)
    ok = bool(verify.get("ok")) and not result.timed_out
    if ok:
        _record_state(
            spec, enabled=False, scope=scope, verify=verify, binary=binary, version=version
        )
    message = (
        f"removed `{SERVER_NAME}` from {spec.label} and verified it is gone."
        if ok
        else f"removal of `{SERVER_NAME}` from {spec.label} did not verify: {verify.get('detail', '')}"
    )
    return ActionResult(
        spec.key, "disable", ok, True, message, steps=steps, verify=verify, argv=[argv]
    )


# ---------------------------------------------------------------------------
# Best-effort sweep for setup/installer flows: detect → choose → enable
# ---------------------------------------------------------------------------


def stdin_is_tty() -> bool:
    """True when stdin is an interactive terminal (safe to prompt on)."""
    try:
        return bool(sys.stdin.isatty())
    except (AttributeError, ValueError, OSError):
        return False


@dataclass
class EnableReport:
    """Outcome of one :func:`enable_detected` sweep.

    ``results`` holds one entry per *attempted* enable; ``skipped`` names the
    installed-but-unregistered harnesses left alone (not requested, declined,
    or non-interactive summary-only); ``notes`` is the human-readable trace
    of both. ``detected`` is the full per-platform detection map.
    """

    detected: dict[str, DetectResult]
    results: list[ActionResult] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def enabled(self) -> list[str]:
        """Platform keys registered and verified during this sweep."""
        return [result.platform for result in self.results if result.ok]

    @property
    def failed(self) -> list[str]:
        """Platform keys whose enable attempt did not verify."""
        return [result.platform for result in self.results if not result.ok]


def _detection_summary_line(result: DetectResult) -> str:
    """One plain-text summary line for a platform's detection state."""
    if not result.installed:
        return f"  {result.label}: not installed (`{result.platform}` not on PATH)"
    parts = [f"installed ({result.version})" if result.version else "installed"]
    parts.append("running" if result.running else "not running")
    if result.registered:
        scopes = "+".join(result.scopes)
        parts.append(f"registered ({scopes})" if scopes else "registered")
    else:
        parts.append("not registered")
    return f"  {result.label}: " + ", ".join(parts)


def _enable_later_hint(result: DetectResult, scope: str) -> str:
    return (
        f"  {result.label}: enable later with "
        f"`machina harnesses enable {result.platform} --scope {scope}`"
    )


def _prompt_enable(result: DetectResult, emit: Callable[[str], None]) -> bool:
    """Ask the one enable question; default yes, EOF/abort means no."""
    emit(f"Enable Machina in {result.label}? [Y/n]")
    try:
        answer = input().strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("", "y", "yes")


def enable_detected(
    *,
    scope: str = "global",
    only: Iterable[str] | None = None,
    interactive: bool | Callable[[DetectResult], bool] | None = None,
    out: Callable[[str], None] | None = None,
) -> EnableReport:
    """Detect harnesses, then idempotently enable Machina for the chosen ones.

    Behavior matrix (``interactive``):
      * ``True`` or a callable — every installed-but-unregistered harness is
        prompted ("Enable Machina in <platform>? [Y/n]"); the callable
        receives its :class:`DetectResult` and returns the decision, and
        ``only`` is ignored.
      * ``False`` — only harnesses explicitly listed in ``only`` are enabled;
        ``only=None``/empty enables nothing (detection summary only, never a
        silent registration).
      * ``None`` — prompts when stdin is a TTY, otherwise behaves like
        ``interactive=False``.

    A detection summary line is printed for every platform through ``out``
    (default ``print``). Enable failures, detection failures, unknown ``only``
    keys, and callback errors are captured in the returned :class:`EnableReport`
    (and in ``notes``) — this function never raises for them.
    """
    emit = out if out is not None else print
    report = EnableReport(detected={})

    try:
        detection = detect()
    except Exception as error:  # detection must never abort a setup flow
        report.notes.append(f"detection failed: {error}")
        emit(f"Interop detection failed: {error}")
        return report
    report.detected = detection

    wanted: set[str] = set()
    keys = [only] if isinstance(only, str) else list(only or ())
    for key in keys:
        try:
            wanted.add(resolve_platform(str(key)).key)
        except (AttributeError, TypeError, UnknownPlatform):
            report.notes.append(f"ignoring unknown platform {key!r} in `only`")

    ask_callback = interactive if callable(interactive) else None
    prompting = interactive is True or ask_callback is not None
    if interactive is None:
        prompting = stdin_is_tty()

    emit("Interop harness detection:")
    candidates: list[DetectResult] = []
    for result in detection.values():
        emit(_detection_summary_line(result))
        if result.installed and not result.registered:
            candidates.append(result)

    if not candidates:
        emit("  nothing to register (no installed harness is missing Machina)")
        report.notes.append("no action needed: every installed harness is registered")
        return report

    planned: list[DetectResult] = []
    for result in candidates:
        approved = False
        if prompting:
            try:
                approved = (
                    bool(ask_callback(result))
                    if ask_callback is not None
                    else _prompt_enable(result, emit)
                )
            except Exception as error:  # a broken prompt is a no, never a crash
                report.notes.append(
                    f"{result.label}: prompt failed ({error}); treating as declined"
                )
        else:
            approved = result.platform in wanted
        if approved:
            planned.append(result)
            continue
        report.skipped.append(result.platform)
        report.notes.append(
            f"{result.label}: left unregistered; enable later with "
            f"`machina harnesses enable {result.platform} --scope {scope}`"
        )
        emit(_enable_later_hint(result, scope))

    for result in planned:
        emit(f"Enabling Machina for {result.label} (scope: {scope})...")
        try:
            action = enable(result.platform, scope=scope)
        except Exception as error:  # an enable bug must not kill setup/install
            action = ActionResult(
                result.platform,
                "enable",
                False,
                False,
                f"unexpected error while enabling: {error}",
            )
            report.notes.append(f"{result.label}: unexpected error: {error}")
        report.results.append(action)
        mark = "✓" if action.ok else "✗"
        emit(f"  {mark} {action.message}")
    return report


# ---------------------------------------------------------------------------
# Delegating a task to a harness (`machina harnesses run`)
# ---------------------------------------------------------------------------

# Headless invocations verified against the binaries installed on this host
# (2026-10-15):
#   * ``opencode v2.0.26`` documents ``opencode run [flags] [<message...>]``
#     (the v1 ``run`` was interactive; the installed v2 ``run`` is the headless
#     entry point — ``opencode run --help`` confirms the positional message).
#     Its parser splits argv at the first ``--`` and appends every trailing
#     operand to the variadic message argument, so the prompt is passed after
#     that option terminator.
#   * ``codex-cli 0.162.1`` documents ``codex exec [OPTIONS] [PROMPT]`` ("Run
#     Codex non-interactively"); ``codex exec --help`` documents ``-`` as the
#     form where "instructions are read from stdin" — the prompt never appears
#     in argv at all.
#   * ``Hermes Agent`` documents ``chat --query-file PATH`` (``-`` reads
#     stdin) and ``--format stream-json`` for newline-delimited progress
#     events. The prompt never appears in argv, and the events give Machina a
#     live "what it is doing" log; ``--quiet``/non-TTY imply one-shot mode.
# The entry point is the executable plus its headless subcommand; ``run_task``
# delivers the prompt through each platform's literal mechanism (never as a
# bare argv token that could be parsed as an option, finding H09):
# see :func:`_literal_prompt_invocation`.
RUN_PLATFORMS: dict[str, list[str]] = {
    "opencode": ["opencode", "run"],
    "codex": ["codex", "exec"],
    "hermes": ["hermes", "chat"],  # --query-file - (stdin) + stream-json
    "claude": ["claude", "-p"],
    # Antigravity is detected and registered, but has no headless run adapter
    # yet. It keeps the frozen run-interface key set aligned with PLATFORMS;
    # run_supported() is false and run_task() returns a typed refusal.
    "antigravity": ["agy"],
}

_RUN_DESCRIPTIONS: dict[str, str] = {
    "opencode": (
        'opencode run --format json --auto -- "<prompt>" — structured headless '
        "message (session id + tool events)"
    ),
    "codex": "codex exec - (prompt on stdin) — Codex non-interactive execution",
    "hermes": (
        "hermes chat --oneshot --yolo --query-file - --format stream-json — "
        "structured headless run (prompt on stdin, live tool events)"
    ),
    "claude": (
        "claude -p --output-format json --permission-mode dontAsk --max-turns 20 -- "
        "<prompt> — structured print-mode run (prompt after option terminator)"
    ),
    "antigravity": "Antigravity has no headless run adapter yet; run `agy` directly",
}


def supported_runs() -> dict[str, str]:
    """Platforms in the frozen run interface, with a usage hint.

    Check :func:`run_supported` before offering a platform as runnable;
    keys such as Antigravity are present for interface shape only.
    """
    return {key: _RUN_DESCRIPTIONS[key] for key in RUN_PLATFORMS}


def run_supported(platform: str) -> bool:
    """True only when *platform* has an implemented literal prompt mechanism."""
    key = (platform or "").strip().lower()
    prefix = RUN_PLATFORMS.get(key)
    if prefix is None:
        return False
    return _literal_prompt_invocation(key, prefix, prefix[0], "") is not None


# A provider can retire a model between runs. Hermes prints the replacement
# explicitly ("... switch to 'stepfun/step-5-preview'"); retrying once with
# that id is the difference between a dead delegation and a working one.
_SUGGESTED_MODEL_RE = re.compile(r"switch to ['\"]([^'\"]{1,200})['\"]", re.IGNORECASE)

# When the suggested model is paid and the account has no credits, Hermes
# tells the user to "pick a free model". These are verified Nous Portal free
# chat ids; the live proxy catalog can add more.
#: Only DeepSeek ids are ever selected as a replacement model. This machine's
#: owner asked for DeepSeek exclusively, so Machina never silently crosses to
#: another vendor's model; the harness's own configured model still applies.
_MODEL_FAMILY = "deepseek"
_KNOWN_FREE_HERMES_MODELS: tuple[str, ...] = ()
_CREDIT_FAILURE_HINTS = (
    "requires available credits",
    "no active subscription",
    "add credits",
    "pick a free model",
    "billing or credits exhausted",
    "credit balance is too low",
    "free period has ended",
    "free period ended",
)


def _hermes_free_models() -> list[str]:
    """Live ``:free`` ids the local proxy lists, then the known fallbacks."""
    models = list(_KNOWN_FREE_HERMES_MODELS)
    port = os.environ.get("MACHINA_HERMES_PROXY_PORT", "8645").strip() or "8645"
    try:
        request = Request(
            f"http://127.0.0.1:{port}/v1/models",
            headers={"Authorization": "Bearer machina", "User-Agent": "Machina/harness"},
        )
        with urlopen(request, timeout=2) as response:  # nosec B310 - fixed loopback URL
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return models
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return models
    live: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = str(row.get("id") or "").strip()
        if not model.endswith(":free") or model in models:
            continue
        params = row.get("supported_parameters")
        # Prefer chat/tool-capable models over free embedding endpoints.
        if isinstance(params, list) and "tools" in params:
            live.insert(0, model)
        else:
            live.append(model)
    ordered: list[str] = []
    for model in [*models, *live]:
        if _MODEL_FAMILY not in model.lower():
            continue
        if model not in ordered:
            ordered.append(model)
    return ordered


def _is_credit_failure(text: str) -> bool:
    lowered = (text or "").lower()
    return any(hint in lowered for hint in _CREDIT_FAILURE_HINTS)


#: Last model that produced a successful Hermes run in this process.
_LAST_GOOD_HERMES_MODEL: dict[str, str] = {}


def _hermes_tool_detail(value: Any, limit: int = 160) -> str:
    """One compact human line for a Hermes tool input/output payload."""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                output = parsed.get("output")
                if output is not None:
                    text = " ".join(str(output).split())
                    code = parsed.get("exit_code")
                    if code not in (None, 0):
                        text = f"{text} (exit {code})"
                    if len(text) > limit:
                        text = text[: limit - 1].rstrip() + "…"
                    return text
                value = parsed
    if isinstance(value, dict):
        for key in ("command", "file_path", "path", "pattern", "query", "url", "name"):
            if key in value:
                value = value[key]
                break
        else:
            try:
                value = json.dumps(value, ensure_ascii=False)
            except Exception:
                value = str(value)
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _hermes_stream_event(payload: dict[str, Any]) -> str | None:
    """Render one ``--format stream-json`` event as a readable log line."""
    kind = payload.get("type")
    if kind == "system":
        model = str(payload.get("model") or "").strip()
        return f"model: {model}" if model else None
    if kind == "tool_use":
        name = str(payload.get("name") or "tool")
        detail = _hermes_tool_detail(payload.get("input"))
        return f"→ {name}: {detail}" if detail else f"→ {name}"
    if kind == "tool_result":
        name = str(payload.get("name") or "tool")
        output = _hermes_tool_detail(payload.get("output"), 240)
        mark = " (error)" if payload.get("is_error") else ""
        return f"← {name}{mark}: {output}" if output else f"← {name}{mark}"
    if kind == "text":
        text = str(payload.get("text") or "").strip()
        return text or None
    if kind == "error":
        message = str(payload.get("message") or payload.get("text") or "").strip()
        return f"error: {message}" if message else "error"
    return None


class _EitherEvent:
    """Cancellation view that trips on any of several caller/worker events."""

    def __init__(self, *events: threading.Event) -> None:
        self._events = events

    def is_set(self) -> bool:
        return any(event.is_set() for event in self._events)


def _with_model(command: list[str], key: str, model: str) -> list[str]:
    """Insert ``-m model`` where *key*'s CLI parser accepts it.

    Hermes takes ``-m`` at the top level; OpenCode and Codex define it on the
    headless subcommand (``run``/``exec``), so a top-level insert is rejected.
    """
    if key == "claude":
        updated = list(command)
        if "--" in updated:
            index = updated.index("--")
        else:
            index = 1
        already = any(part in {"--model", "-m"} for part in updated[:index])
        if already:
            return updated
        return [*updated[:index], "--model", model, *updated[index:]]
    inserted = ["-m", model]
    has_subcommand = len(RUN_PLATFORMS.get(key, ())) > 1
    if not has_subcommand:
        return [command[0], *inserted, *command[1:]]
    subcommand = RUN_PLATFORMS[key][1]
    try:
        index = command.index(subcommand)
    except ValueError:
        return [command[0], *inserted, *command[1:]]
    return [*command[: index + 1], *inserted, *command[index + 1 :]]


def _command_with_model(command: list[str], model: str) -> list[str]:
    """Replace an existing ``-m`` value or insert one after the binary."""
    updated: list[str] = []
    replaced = False
    skip = False
    for part in command:
        if skip:
            skip = False
            continue
        if part in {"-m", "--model"}:
            updated.extend((part, model))
            replaced = True
            skip = True
            continue
        updated.append(part)
    if not replaced:
        updated = [command[0], "-m", model, *command[1:]]
    return updated


def _suggested_retry_command(
    key: str, command: list[str], stdout: str, stderr: str
) -> list[str] | None:
    """Insert the model named by the harness's own retry hint, once."""
    if key != "hermes":
        return None
    match = _SUGGESTED_MODEL_RE.search(f"{stdout}\n{stderr}")
    if match is None:
        return None
    model = match.group(1).strip()
    if not model or model.startswith("-"):
        return None
    if _MODEL_FAMILY not in model.lower():
        # Never switch to another vendor's model to recover a run.
        return None
    if any(part in {"-m", "--model"} for part in command):
        return None
    return [command[0], "-m", model, *command[1:]]


def _literal_prompt_invocation(
    key: str, prefix: list[str], binary: str, prompt: str
) -> tuple[list[str], str | None] | None:
    """*binary*'s argv (plus stdin text where used) for a literal *prompt*.

    Every run-capable platform gets its prompt through a mechanism that cannot
    be parsed as a command option (finding H09):

    * opencode — ``--`` ends flag parsing; everything after it is appended to
      ``run``'s variadic message argument.
    * codex — the documented ``exec -`` stdin form; the prompt is never an
      argv token.
    * hermes — ``chat --query-file -`` reads the prompt from stdin, so a
      leading ``-`` is literal text and ``--format stream-json`` supplies
      machine-readable progress.

    ``None`` means no literal mechanism is registered for *key*: callers must
    refuse the run rather than spawn an option-interpretable prompt.
    """
    entry = [binary, *prefix[1:]]
    if key == "opencode":
        return [*entry, "--format", "json", "--auto", "--", prompt], None
    if key == "codex":
        return [*entry, "-"], prompt
    if key == "claude":
        # Print mode with no interactive permission host: dontAsk denies actions
        # that would prompt rather than hanging, and --max-turns bounds work.
        return (
            [
                binary,
                "-p",
                "--output-format",
                "json",
                "--permission-mode",
                "dontAsk",
                "--max-turns",
                "20",
                "--",
                prompt,
            ],
            None,
        )
    if key == "hermes":
        # --oneshot: explicit headless semantics (no clarify prompts).
        # --yolo/--accept-hooks: a child with no TTY cannot answer approval
        # prompts, so a tool call would otherwise stall until the deadline.
        return (
            [
                binary,
                "chat",
                "--oneshot",
                "--yolo",
                "--accept-hooks",
                "--query-file",
                "-",
                "--format",
                "stream-json",
            ],
            prompt,
        )
    return None


@dataclass
class RunResult:
    """Outcome of one delegated harness run (:func:`run_task`).

    Frozen public interface (the UI lane and the MCP surface read these exact
    field names): ``platform``; ``command`` is the argv actually planned;
    ``exit_code`` is ``None`` for a spawn failure; ``stdout``/``stderr`` are
    bounded, ANSI-stripped and secret-redacted; ``ok`` is ``exit_code == 0``
    and not timed out. ``unsupported_reason`` is set (with ``ok`` False) for
    an unknown platform, one without headless support, or one without a
    literal prompt mechanism, so callers never raise for a run that cannot
    start.
    """

    platform: str
    command: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    ok: bool
    unsupported_reason: str = ""


def _claude_result_payload(output: str) -> dict[str, Any] | None:
    """Parse Claude Code print-mode ``--output-format json`` output (one object)."""
    cleaned = _strip_ansi(output or "").strip()
    if not cleaned:
        return None
    try:
        payload = json.loads(cleaned)
    except ValueError:
        # Tolerate leading/trailing non-JSON chatter by decoding the first object.
        try:
            decoder = json.JSONDecoder()
            start = cleaned.find("{")
            if start < 0:
                return None
            payload, _end = decoder.raw_decode(cleaned[start:])
        except ValueError:
            return None
    return payload if isinstance(payload, dict) else None


def _claude_is_auth_failure(text: str) -> bool:
    lowered = (text or "").lower()
    return any(
        marker in lowered
        for marker in (
            "not logged in",
            "please log in",
            "run /login",
            "authentication required",
            "invalid api key",
            "api key not set",
            "claude auth login",
        )
    )


def run_task(
    platform: str,
    prompt: str,
    *,
    timeout: float = 300.0,
    cwd: Path | None = None,
    cancel_event: threading.Event | None = None,
    on_output: Callable[[str, str], None] | None = None,
    resume: str | None = None,
    on_session_id: Callable[[str], None] | None = None,
) -> RunResult:
    """Delegate one prompt to an installed harness, bounded and typed.

    Runs the platform's documented headless command through the shared runner
    (minimal environment, its own process group, a kill-tree deadline and
    size-capped output) and maps the :class:`_ProcessResult` onto
    :class:`RunResult`. The prompt goes through the platform's literal
    mechanism — an option terminator, stdin, or a ``=``-bound flag value — so
    it can never be interpreted as a command option (finding H09). ``ok``
    remains "the harness command exited 0 within its deadline": that is as far
    as the child protocol distinguishes a completed task from a successful
    process, and literal delivery is what keeps an option-interpreted zero
    exit from masquerading as one. Output is ANSI-stripped and
    secret-redacted. This is total: a failed run, a missing binary, an
    unsupported/unknown platform, or a run-capable platform without a literal
    prompt mechanism is a value (``ok``/``exit_code``/``unsupported_reason``),
    never raised.

    ``cwd`` binds a session-selected workspace. When supplied it is passed
    unchanged to the child runner; an unavailable folder fails the spawn
    instead of falling back to the Machina checkout. Omitting it preserves
    the existing CLI workspace default.
    """
    key = (platform or "").strip().lower()
    prefix = RUN_PLATFORMS.get(key)
    if prefix is None:
        if key in PLATFORMS:
            reason = f"{PLATFORMS[key].label} has no supported headless run command"
        else:
            reason = (
                f"unknown platform {platform!r}; run-capable: "
                f"{', '.join(RUN_PLATFORMS)} (see `machina harnesses status`)"
            )
        return RunResult(
            platform=key,
            command=[],
            exit_code=None,
            stdout="",
            stderr="",
            ok=False,
            unsupported_reason=reason,
        )
    spec = resolve_platform(key)
    binary = _which(spec)
    invocation = _literal_prompt_invocation(key, prefix, binary or prefix[0], prompt)
    if invocation is None:
        return RunResult(
            platform=key,
            command=[],
            exit_code=None,
            stdout="",
            stderr="",
            ok=False,
            unsupported_reason=(
                f"{spec.label} has no literal prompt mechanism; refusing to pass "
                "the prompt as a command option"
            ),
        )
    command, stdin_text = invocation
    cached_model = _LAST_GOOD_HERMES_MODEL.get(key)
    if cached_model and key == "hermes":
        command = _command_with_model(command, cached_model)
    if binary is None:
        return RunResult(
            platform=key,
            command=command,
            exit_code=None,
            stdout="",
            stderr=f"{spec.label} is not installed ({spec.binaries[0]} not on PATH)",
            ok=False,
        )
    if resume and key in {"hermes", "opencode"}:
        # Continue the harness's own conversation instead of starting cold.
        if key == "hermes":
            command = [command[0], "chat", "--resume", resume, *command[2:]]
        else:
            command = [command[0], "run", "--session", resume, *command[2:]]
    override = (
        os.environ.get(f"MACHINA_HARNESS_MODEL_{key.upper()}")
        or os.environ.get("MACHINA_HARNESS_MODEL")
        or ""
    ).strip()
    if override:
        command = _with_model(command, key, override[:200])
    env = _child_env(spec)
    # One deadline across the first attempt and any model-hint/free retries:
    # giving each attempt the full timeout can triple the billed wait.
    deadline = time.monotonic() + max(1.0, float(timeout))
    first_attempt = True
    # A provider that has already said the account cannot use the model is not
    # going to recover inside this run: stop the child as soon as that line
    # appears instead of waiting out the whole deadline.
    terminal = threading.Event()
    stream_state: dict[str, Any] = {
        "buf": "",
        "answer": "",
        "errors": [],
        "saw": False,
        "session": "",
        "texts": [],
    }

    def _absorb(source: str, text: str) -> str:
        """Turn raw Hermes ``stream-json`` lines into readable progress.

        Tool/system events become their own lines; ``text`` events are model
        tokens and are concatenated verbatim, so the transcript shows the
        answer as written instead of one word per line.
        """
        if source != "stdout":
            return text
        if key == "opencode":
            *lines, stream_state["buf"] = (stream_state["buf"] + text).split("\n")
            pieces: list[str] = []

            def push_line(value: str) -> None:
                if pieces and not pieces[-1].endswith("\n"):
                    pieces.append("\n")
                pieces.append(value + "\n")

            for raw_line in lines:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except Exception:
                    push_line(line)
                    continue
                if not isinstance(payload, dict):
                    push_line(line)
                    continue
                stream_state["saw"] = True
                part = payload.get("part") or {}
                session = payload.get("sessionID") or (
                    part.get("sessionID") if isinstance(part, dict) else ""
                )
                if isinstance(session, str) and session.strip():
                    if stream_state["session"] != session:
                        stream_state["session"] = session
                        if on_session_id is not None:
                            try:
                                on_session_id(session)
                            except Exception:
                                pass
                kind = payload.get("type")
                if kind == "text":
                    message = str(part.get("text") or "")
                    if message.strip():
                        stream_state["texts"].append(message)
                        push_line(message)
                elif kind == "tool_use":
                    tool = str(part.get("tool") or "tool")
                    state = part.get("state") if isinstance(part, dict) else {}
                    state = state if isinstance(state, dict) else {}
                    detail = _hermes_tool_detail(state.get("input"))
                    push_line(f"→ {tool}: {detail}" if detail else f"→ {tool}")
                    output = _hermes_tool_detail(state.get("output"), 240)
                    if output:
                        push_line(f"← {output}")
                elif kind == "error":
                    message = str(
                        part.get("message") or payload.get("error") or "opencode error"
                    ).strip()
                    stream_state["errors"].append(message)
                    push_line(f"error: {message}")
            return "".join(pieces)
        if key != "hermes":
            return text
        *lines, stream_state["buf"] = (stream_state["buf"] + text).split("\n")
        pieces: list[str] = []

        def push_line(value: str) -> None:
            if pieces and not pieces[-1].endswith("\n"):
                pieces.append("\n")
            pieces.append(value + "\n")

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except Exception:
                push_line(line)
                continue
            if not isinstance(payload, dict):
                push_line(line)
                continue
            stream_state["saw"] = True
            session = payload.get("session_id")
            if isinstance(session, str) and session.strip():
                if stream_state["session"] != session:
                    stream_state["session"] = session
                    if on_session_id is not None:
                        try:
                            on_session_id(session)
                        except Exception:
                            pass
            kind = payload.get("type")
            if kind == "result":
                answer = str(payload.get("text") or "").strip()
                if answer:
                    stream_state["answer"] = answer
                    if payload.get("exit_code") not in (0, None):
                        stream_state["errors"].append(answer)
                continue
            if kind == "text":
                chunk = str(payload.get("text") or "")
                if chunk:
                    pieces.append(chunk)
                continue
            rendered = _hermes_stream_event(payload)
            if rendered:
                push_line(rendered)
        return "".join(pieces)

    def _flush_stream() -> None:
        leftover, stream_state["buf"] = stream_state["buf"], ""
        if leftover.strip():
            _absorb("stdout", leftover + "\n")

    def _outcome(result: Any) -> tuple[str, str]:
        _flush_stream()
        out = _redact_output(result.output)
        err = _redact_output(result.stderr)
        if key == "hermes":
            # Hermes prints its session id on stderr after every chat run;
            # it is bookkeeping, not a diagnostic.
            err = "\n".join(
                line
                for line in err.splitlines()
                if line.strip() and not line.strip().lower().startswith("session_id:")
            )
        if key == "hermes" and stream_state["saw"]:
            answer = stream_state["answer"].strip()
            if result.returncode == 0:
                out = _redact_output(answer)
            else:
                errors = "\n".join(dict.fromkeys(stream_state["errors"])).strip()
                if errors:
                    err = _redact_output(errors)
                out = ""
        if key == "opencode" and stream_state["saw"]:
            answer = "\n\n".join(
                text.strip() for text in stream_state["texts"] if text.strip()
            ).strip()
            if result.returncode == 0:
                out = _redact_output(answer)
            else:
                errors = "\n".join(dict.fromkeys(stream_state["errors"])).strip()
                if errors:
                    err = _redact_output(errors)
                out = ""
        if key == "claude":
            payload = _claude_result_payload(result.output)
            if payload is not None:
                session = payload.get("session_id")
                if isinstance(session, str) and session.strip() and on_session_id is not None:
                    try:
                        on_session_id(session.strip())
                    except Exception:
                        pass
                answer = payload.get("result")
                answer_text = _redact_output(str(answer or ""))
                is_error = bool(payload.get("is_error"))
                subtype = str(payload.get("subtype") or "").strip()
                if result.returncode == 0 and not is_error:
                    out = answer_text
                else:
                    out = ""
                    stream_state["claude_error"] = True
                    failure = answer_text or subtype or "claude reported an error"
                    if _claude_is_auth_failure(failure):
                        failure = f"authentication required: {failure}"
                    err = _redact_output("\n".join(filter(None, (err, failure))))
            elif result.returncode == 0:
                # JSON parse failed on a successful exit: keep bounded raw text
                # so the caller sees what happened without claiming structure.
                out = result.output
        return out, err

    def _watch(source: str, text: str) -> None:
        if _is_credit_failure(text):
            terminal.set()
        shown = _absorb(source, text)
        if on_output is not None and shown:
            try:
                on_output(source, shown)
            except Exception:
                pass

    def _invoke(argv: list[str], input_text: str | None) -> _ProcessResult:
        nonlocal first_attempt
        if cancel_event is not None and cancel_event.is_set():
            return _ProcessResult(None, "", "Harness run cancelled.", False, False)
        if first_attempt:
            # Preserve the caller's exact first deadline (typed contracts and
            # tests read it); only retries share the remaining budget.
            remaining = float(timeout)
            first_attempt = False
        else:
            remaining = max(1.0, deadline - time.monotonic())
        terminal.clear()
        stream_state.update(buf="", answer="", errors=[], saw=False, texts=[])
        cancellation = (
            _EitherEvent(cancel_event, terminal) if cancel_event is not None else terminal
        )
        return _run(
            argv,
            env=env,
            timeout=remaining,
            stdin_text=input_text,
            cwd=cwd,
            cancel_event=cancellation,
            on_output=_watch if (on_output is not None or key == "hermes") else on_output,
        )

    proc = _invoke(command, stdin_text)
    stdout, stderr = _outcome(proc)
    if (
        proc.returncode not in (0, None)
        and not proc.timed_out
        and (cancel_event is None or not cancel_event.is_set())
    ):
        original_error = stderr or stdout
        retried = False
        # A billing/credit failure means the model the provider suggests next
        # is also unavailable; skip that wasted attempt and go to free models.
        suggested = (
            None
            if _is_credit_failure(f"{stdout}\n{stderr}")
            else _suggested_retry_command(key, command, stdout, stderr)
        )
        if suggested is not None:
            retried = True
            retry_proc = _invoke(suggested, stdin_text)
            command = suggested
            proc = retry_proc
            stdout, stderr = _outcome(proc)
            if proc.returncode == 0 and not proc.timed_out:
                original_error = ""
        if (
            proc.returncode not in (0, None)
            and not proc.timed_out
            and key == "hermes"
            and (
                suggested is not None or _is_credit_failure(f"{stdout}\n{stderr}\n{original_error}")
            )
        ):
            for model in _hermes_free_models():
                if _MODEL_FAMILY not in model.lower():
                    continue
                if deadline - time.monotonic() < 12:
                    # Too little budget left to start another model attempt.
                    break
                candidate = _command_with_model(command, model)
                if candidate == command:
                    continue
                retried = True
                retry_proc = _invoke(candidate, stdin_text)
                command = candidate
                proc = retry_proc
                stdout, stderr = _outcome(proc)
                if proc.returncode == 0 and not proc.timed_out:
                    break
        if retried and proc.returncode not in (0, None) and not proc.timed_out and original_error:
            stderr = (
                f"{stderr}\n"
                "Retried with a model named by the harness/provider. "
                f"Original error: {original_error}"
            ).strip()
    if proc.timed_out:
        note = f"timed out after {timeout:g}s (process tree killed)"
        stderr = f"{stderr}\n{note}".strip() if stderr else note
    if key == "hermes" and proc.returncode == 0 and not proc.timed_out:
        for index, part in enumerate(command[:-1]):
            if part in {"-m", "--model"}:
                _LAST_GOOD_HERMES_MODEL[key] = command[index + 1]
                break
    return RunResult(
        platform=key,
        command=command,
        exit_code=proc.returncode,
        stdout=stdout,
        stderr=stderr,
        ok=proc.returncode == 0
        and not proc.timed_out
        and not (key == "claude" and bool(stream_state.get("claude_error"))),
    )
