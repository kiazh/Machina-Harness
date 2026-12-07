"""Start, stop, and inspect the user-installed Kiro local gateway.

Machina deliberately does not bundle or auto-install the third-party
OpenAI-compatible translator. This module only launches a checkout the user
has configured (``MACHINA_KIRO_GATEWAY_DIR`` / ``MACHINA_KIRO_GATEWAY_COMMAND``)
or a detected conventional location such as ``~/kiro-gateway``.

Every path is fail-open and bounded: startup runs off the request path, a
missing launcher or login is reported as status instead of raised into the
gateway, and ``/models`` never waits on this module. The process is managed
only when Machina started it; an externally started gateway is never killed.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass
from http import client as http_client
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import machina.core.provider.kiro_proxy as kiro_proxy
from machina.core.config import config

__all__ = [
    "KiroGatewayError",
    "autostart_if_ready",
    "detect_launch",
    "fallback_route",
    "gateway_reachable",
    "login_database_path",
    "login_detected",
    "profile_arn",
    "schedule_autostart",
    "start",
    "status",
    "stop",
    "usage",
]

logger = logging.getLogger(__name__)

START_TIMEOUT_SECONDS = 8.0
STOP_GRACE_SECONDS = 3.0
POLL_SECONDS = 0.2
INSTALL_TIMEOUT_SECONDS = 900.0

GATEWAY_REPO_URL = "https://github.com/jwadow/kiro-gateway.git"
#: Third-party gateway releases are pinned by tag and, for the ZIP fallback,
#: by the SHA-256 of that exact archive. Setup never executes an unverified
#: moving branch.
GATEWAY_REF = "v2.3"
GATEWAY_ZIP_URL = f"https://codeload.github.com/jwadow/kiro-gateway/zip/refs/tags/{GATEWAY_REF}"
GATEWAY_ZIP_SHA256 = "49d8c230e5b783ad04bed2a726359d10fc79a5ad1ceaf999503ad5dd519e88d3"
GATEWAY_ZIP_MAX_BYTES = 64 * 1024 * 1024

#: Conventional checkout names. Detection never scans recursively; it only
#: checks these bounded locations. Users with another layout set the config.
_COMMON_GATEWAY_DIRS = (
    "~/kiro-gateway",
    "~/src/kiro-gateway",
    "~/code/kiro-gateway",
    "~/projects/kiro-gateway",
    "~/dev/kiro-gateway",
    "~/Documents/kiro-gateway",
    "~/Downloads/kiro-gateway",
    "~/Desktop/kiro-gateway",
    "~/.kiro-gateway",
)

#: Recognized launcher filenames, in preference order. Upstream uses
#: ``main.py``; the others cover forks and wrapper layouts without requiring
#: the user to hand-write ``MACHINA_KIRO_GATEWAY_COMMAND``.
_LAUNCHER_FILES = (
    "main.py",
    "server.py",
    "app.py",
    "run.py",
    "kiro_gateway/main.py",
    "src/main.py",
)

_SAFE_STATE_LOCK = threading.Lock()
_SPAWN_LOCK = threading.Lock()
_process: subprocess.Popen[Any] | None = None
_last_error: str | None = None
_logged: set[str] = set()


class KiroGatewayError(RuntimeError):
    """A user-actionable gateway launch/stop failure."""


@dataclass(frozen=True)
class LaunchSpec:
    argv: tuple[str, ...]
    cwd: Path | None
    source: str


def _state_dir() -> Path:
    try:
        home = str(config.get("machina_home") or "").strip()
    except Exception:
        home = ""
    return Path(home).expanduser() if home else Path.home() / ".machina"


def log_path() -> Path:
    """Gateway stdout/stderr and lifecycle log (never contains credentials)."""
    return _state_dir() / "logs" / "kiro-gateway.log"


def _log(message: str) -> None:
    try:
        path = log_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {message}\n")
    except OSError:
        pass
    logger.debug("kiro gateway: %s", message)


def _log_once(key: str, message: str) -> None:
    if key in _logged:
        return
    _logged.add(key)
    _log(message)


def _config_text(key: str) -> str:
    try:
        return str(config.get(key) or "").strip()
    except Exception:
        return ""


def _autostart_enabled() -> bool:
    try:
        return bool(config.get("kiro_autostart"))
    except Exception:
        return False


def _launcher_file(directory: Path) -> Path | None:
    """Return the first recognized launcher inside ``directory``."""
    for relative in _LAUNCHER_FILES:
        candidate = directory / relative
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _configured_dir() -> Path | None:
    raw = _config_text("kiro_gateway_dir")
    if raw:
        return Path(raw).expanduser()
    conventional = [Path(candidate).expanduser() for candidate in _COMMON_GATEWAY_DIRS]
    # Also honor a checkout created next to the current working directory
    # (the common `git clone` case while a terminal is in a projects folder).
    try:
        conventional.extend((Path.cwd() / "kiro-gateway", Path.cwd().parent / "kiro-gateway"))
    except OSError:
        pass
    # A GitHub ZIP extracts as ``kiro-gateway-main`` (or a "(1)" copy), so
    # include one bounded glob level for the usual download folders. These
    # only count when they actually contain a launcher: an unrelated
    # similarly-named folder must not shadow a conventional checkout.
    archived: list[Path] = []
    for folder in ("Downloads", "Desktop"):
        try:
            archived.extend(sorted((Path.home() / folder).glob("kiro-gateway*")))
        except OSError:
            continue
    # One nested level covers the common `~/projects/<org>/kiro-gateway`
    # layout without turning detection into a filesystem crawl.
    for folder in ("projects", "src", "code", "dev", "Documents"):
        try:
            archived.extend(sorted((Path.home() / folder).glob("*/kiro-gateway")))
        except OSError:
            continue
    for path in (*conventional, *archived):
        if path.is_dir() and _launcher_file(path) is not None:
            return path
    for path in conventional:
        if path.is_dir():
            return path
    return None


def _python_for(directory: Path) -> str:
    candidates = (
        directory / ".venv" / "Scripts" / "python.exe",
        directory / ".venv" / "bin" / "python",
        directory / "venv" / "Scripts" / "python.exe",
        directory / "venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    if getattr(sys, "frozen", False):
        return shutil.which("python") or shutil.which("python3") or ""
    return sys.executable or shutil.which("python") or shutil.which("python3") or ""


def _split_command(command: str) -> list[str]:
    """Parse one command string without a shell.

    Windows paths contain backslashes, so the POSIX shlex mode would eat
    them. The non-POSIX mode keeps the surrounding quotes; strip those after
    tokenization. On POSIX, normal shell-like quoting applies.
    """
    if command.lstrip().startswith("["):
        parsed = json.loads(command)
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(isinstance(part, str) and part for part in parsed)
        ):
            raise ValueError("gateway command JSON must be a non-empty string array")
        return list(parsed)
    tokens = shlex.split(command, posix=os.name != "nt")
    if os.name == "nt":
        tokens = [
            token[1:-1]
            if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'"
            else token
            for token in tokens
        ]
    return tokens


def detect_launch() -> tuple[LaunchSpec | None, str | None]:
    """Resolve the configured/detected launcher; never raises.

    Returns ``(spec, None)`` when a launcher is available, else
    ``(None, actionable_error)``.
    """
    command = _config_text("kiro_gateway_command")
    directory = _configured_dir()
    if command:
        try:
            argv = _split_command(command)
        except (ValueError, json.JSONDecodeError) as exc:
            return None, f"MACHINA_KIRO_GATEWAY_COMMAND is invalid: {exc}"
        if not argv:
            return None, "MACHINA_KIRO_GATEWAY_COMMAND is empty."
        cwd = directory
        if cwd is not None and not cwd.is_dir():
            return None, f"MACHINA_KIRO_GATEWAY_DIR does not exist: {cwd}"
        if cwd is None:
            for part in argv:
                candidate = Path(part).expanduser()
                if candidate.suffix.lower() == ".py" and candidate.is_file():
                    cwd = candidate.parent
                    break
        return LaunchSpec(tuple(argv), cwd, "configured"), None

    if directory is None:
        return (
            None,
            "No Kiro gateway launcher found. Clone jwadow/kiro-gateway to "
            "~/kiro-gateway or set MACHINA_KIRO_GATEWAY_DIR to the checkout.",
        )
    if not directory.is_dir():
        return None, f"MACHINA_KIRO_GATEWAY_DIR does not exist: {directory}"
    entry = _launcher_file(directory)
    if entry is None:
        expected = ", ".join(_LAUNCHER_FILES)
        return (
            None,
            f"No Kiro gateway launcher found in {directory}. Expected one of: "
            f"{expected}. Clone jwadow/kiro-gateway, or set "
            "MACHINA_KIRO_GATEWAY_COMMAND to the exact launcher command.",
        )
    python = _python_for(directory)
    if not python:
        return None, "No Python interpreter found for the Kiro gateway checkout."
    return LaunchSpec((python, str(entry)), directory, "detected"), None


def _base_python() -> str:
    """Interpreter used to create the checkout's private venv."""
    if getattr(sys, "frozen", False):
        return shutil.which("python3") or shutil.which("python") or ""
    return sys.executable or shutil.which("python3") or shutil.which("python") or ""


def _venv_python(directory: Path) -> Path:
    if os.name == "nt":
        return directory / ".venv" / "Scripts" / "python.exe"
    return directory / ".venv" / "bin" / "python"


def _run_install_step(argv: list[str], *, cwd: Path | None = None) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=INSTALL_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except FileNotFoundError:
        return False, f"{argv[0]} was not found on PATH."
    except (OSError, subprocess.SubprocessError) as error:
        return False, f"{argv[0]} failed: {error}"
    output = ((result.stdout or "") + (result.stderr or "")).strip()
    if result.returncode != 0:
        tail = " ".join(output.split())[-600:]
        return False, f"{argv[0]} exited with status {result.returncode}. {tail}".strip()
    return True, ""


def _download_checkout(directory: Path) -> tuple[bool, str]:
    """Fetch the pinned official checkout as a ZIP (no Git required)."""
    try:
        request = Request(GATEWAY_ZIP_URL, headers={"User-Agent": "Machina/setup"})
        payload = bytearray()
        with urlopen(request, timeout=120) as response:  # nosec B310 - fixed https URL
            while chunk := response.read(65536):
                payload.extend(chunk)
                if len(payload) > GATEWAY_ZIP_MAX_BYTES:
                    return False, "The Kiro gateway download exceeds the size limit."
    except Exception as error:  # network, TLS, HTTP
        return False, f"Could not download the Kiro gateway: {error}"
    digest = hashlib.sha256(payload).hexdigest()
    if digest != GATEWAY_ZIP_SHA256:
        return False, (
            "The Kiro gateway download did not match the pinned SHA-256 "
            f"(expected {GATEWAY_ZIP_SHA256}, got {digest}). Refusing to unpack it."
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as error:
        return False, f"The Kiro gateway download was not a valid archive: {error}"
    try:
        members = archive.infolist()
        if len(members) > 10_000:
            return False, "The Kiro gateway archive contains too many entries."
        with tempfile.TemporaryDirectory(prefix="machina-kiro-") as temporary:
            root = Path(temporary).resolve()
            for member in members:
                # Reject symlinks and special entries outright. Hash pinning is
                # the primary control; this keeps a corrupted archive from
                # writing outside the unpack root or creating device nodes.
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
                    return False, "The Kiro gateway archive contains an unsupported entry type."
                if member.file_size > GATEWAY_ZIP_MAX_BYTES:
                    return False, "The Kiro gateway archive contains an oversized entry."
                target = (root / member.filename).resolve()
                if target != root and root not in target.parents:
                    continue  # path traversal in a hostile archive
                archive.extract(member, root)
            entries = [entry for entry in root.iterdir() if entry.is_dir()]
            source = entries[0] if len(entries) == 1 else root
            for item in source.iterdir():
                destination = directory / item.name
                if destination.exists():
                    continue
                shutil.move(str(item), destination)
    except (OSError, zipfile.BadZipFile) as error:
        return False, f"Could not unpack the Kiro gateway download: {error}"
    return True, ""


def install_checkout() -> tuple[bool, str]:
    """Provision the Kiro gateway checkout from its official repository.

    Setup must be one action: clone, create the private venv, install the
    gateway requirements, seed its ``.env``, and leave the launcher ready.
    An existing non-empty directory is never overwritten.
    """
    spec, _ = detect_launch()
    if spec is not None:
        return True, f"Kiro gateway ready at {spec.cwd or 'the configured checkout'}."
    directory = _configured_dir() or Path.home() / "kiro-gateway"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as error:
        return False, f"Could not create {directory}: {error}"
    if not (directory / ".git").is_dir():
        try:
            non_empty = any(directory.iterdir())
        except OSError:
            non_empty = False
        if non_empty:
            return False, (
                f"{directory} exists but is not a git checkout. Move it aside "
                "or set MACHINA_KIRO_GATEWAY_DIR to an empty directory."
            )
        git = shutil.which("git")
        cloned = False
        if git:
            ok, message = _run_install_step(
                [
                    git,
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    GATEWAY_REF,
                    GATEWAY_REPO_URL,
                    str(directory),
                ]
            )
            if ok:
                cloned = True
                _log(f"cloned {GATEWAY_REPO_URL} at {GATEWAY_REF} into {directory}")
            else:
                _log(f"git clone failed ({message}); falling back to the ZIP download")
        if not cloned:
            ok, message = _download_checkout(directory)
            if not ok:
                return False, message
            _log(f"downloaded {GATEWAY_ZIP_URL} into {directory}")
    venv = _venv_python(directory)
    if not venv.is_file():
        python = _base_python()
        if not python:
            return False, "No Python interpreter found to create the gateway venv."
        ok, message = _run_install_step([python, "-m", "venv", str(directory / ".venv")])
        if not ok:
            return False, f"Could not create the gateway venv: {message}"
    requirements = directory / "requirements.txt"
    if requirements.is_file():
        ok, message = _run_install_step(
            [str(venv), "-m", "pip", "install", "-r", str(requirements)]
        )
        if not ok:
            return False, f"Could not install the gateway requirements: {message}"
    env_file = directory / ".env"
    env_example = directory / ".env.example"
    if not env_file.is_file() and env_example.is_file():
        try:
            shutil.copyfile(env_example, env_file)
        except OSError as error:
            _log(f"could not seed .env ({error}); continuing with defaults")
    installed, error = detect_launch()
    if installed is None:
        return False, error or "The Kiro gateway checkout is incomplete."
    return True, f"Kiro gateway installed at {directory}."


def setup(*, wait: bool = True) -> dict[str, Any]:
    """One-click Kiro gateway path: provision the checkout, then start it.

    ``wait=False`` starts a background install and returns immediately so a
    UI request never blocks on pip. The caller polls :func:`status` (or just
    opens /models) while the checkout is provisioned.
    """
    if not login_detected():
        return {
            "installed": False,
            "installing": False,
            "message": (
                "Kiro is not signed in yet. Install the official Kiro CLI, run "
                "its sign-in, then click Setup again."
            ),
            "result": None,
        }
    spec, _error = detect_launch()
    if spec is not None:
        return {"installed": True, "installing": False, "message": "", "result": start()}
    if not wait:
        threading.Thread(
            target=_setup_worker,
            name="kiro-gateway-setup",
            daemon=True,
        ).start()
        return {
            "installed": False,
            "installing": True,
            "message": (
                "Installing the Kiro gateway in the background. The proxy "
                f"starts automatically; progress is in {log_path()}."
            ),
            "result": None,
        }
    ok, message = install_checkout()
    if not ok:
        return {"installed": False, "installing": False, "message": message, "result": None}
    _log(message)
    return {"installed": True, "installing": False, "message": "", "result": start()}


def _setup_worker() -> None:
    """Background install + start used by the gateway Setup action."""
    try:
        ok, message = install_checkout()
        _log(message)
        if ok:
            result = start()
            _log(f"setup start result: ready={result.get('ready')}")
    except Exception as error:  # never raise out of a daemon worker
        _log(f"setup failed ({type(error).__name__}: {error})")


def _login_candidates() -> list[Path]:
    candidates: list[Path] = []
    explicit = os.environ.get("KIRO_CLI_DB_FILE", "").strip()
    if explicit:
        candidates.append(Path(explicit).expanduser())
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "Kiro-Cli" / "data.sqlite3")
    app_data = os.environ.get("APPDATA", "").strip()
    if app_data:
        candidates.append(Path(app_data) / "Kiro-Cli" / "data.sqlite3")
    home = Path.home()
    candidates.extend(
        (
            home / ".local" / "share" / "kiro-cli" / "data.sqlite3",
            home / "Library" / "Application Support" / "Kiro-Cli" / "data.sqlite3",
            home / ".kiro" / "data.sqlite3",
        )
    )
    return candidates


def login_database_path() -> Path | None:
    """Locate the Kiro CLI credential database without reading its contents."""
    seen: set[str] = set()
    for candidate in _login_candidates():
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def _kiro_ide_profile_paths() -> tuple[Path, ...]:
    """Bounded locations where Kiro IDE stores the active profile ARN."""
    relative = Path("Kiro") / "User" / "globalStorage" / "kiro.kiroagent" / "profile.json"
    paths: list[Path] = []
    app_data = os.environ.get("APPDATA", "").strip()
    if app_data:
        paths.append(Path(app_data) / relative)
    home = Path.home()
    paths.append(home / "Library" / "Application Support" / relative)
    paths.append(home / ".config" / relative)
    return tuple(paths)


def profile_arn() -> str:
    """Return the CodeWhisperer profile ARN needed by Builder ID accounts.

    ``kiro-cli`` stores AWS SSO OIDC tokens but not a profile ARN for free
    Builder ID accounts. Kiro IDE does store one locally; the latest gateway
    runtime requires it on chat requests. This reads only that public ARN and
    never returns or logs credentials.
    """
    explicit = os.environ.get("PROFILE_ARN", "").strip()
    if explicit:
        return explicit
    for path in _kiro_ide_profile_paths():
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        arn = str(payload.get("arn") or "").strip()
        if arn.startswith("arn:aws:codewhisperer:"):
            return arn
    return ""


def _checkout_profile_arn(cwd: Path | None) -> str:
    """Read an explicit ``PROFILE_ARN`` from the checkout's ``.env``.

    The gateway's dotenv loader does not override process environment. Do not
    inject an auto-detected IDE ARN when the checkout already declares one,
    which may deliberately point at a different account.
    """
    if cwd is None:
        return ""
    try:
        lines = (cwd / ".env").read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return ""
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() != "PROFILE_ARN":
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        return value.strip()
    return ""


def login_detected() -> bool:
    """Cheap login signal (file presence only; never runs ``whoami``)."""
    return login_database_path() is not None


def gateway_reachable(*, timeout: float = kiro_proxy.PROBE_TIMEOUT_SECONDS) -> bool:
    return kiro_proxy.gateway_reachable(timeout=timeout)


def _prune_exited() -> tuple[subprocess.Popen[Any] | None, str | None]:
    global _process, _last_error
    with _SAFE_STATE_LOCK:
        if _process is not None:
            code = _process.poll()
            if code is not None:
                _process = None
                if _last_error is None:
                    _last_error = f"Kiro gateway process exited with code {code}. See {log_path()}."
        return _process, _last_error


def _set_error(message: str | None) -> None:
    global _last_error
    with _SAFE_STATE_LOCK:
        _last_error = message


def _stopped_detail(
    *,
    cli_installed: bool,
    login: bool,
    launch: LaunchSpec | None,
    launch_error: str | None,
) -> str:
    if login and launch is None:
        return launch_error or "No Kiro gateway launcher found."
    if not login and cli_installed:
        return "Kiro CLI found, but its login database was not detected. Run kiro-cli login."
    if not login:
        return (
            "Kiro CLI and its login database were not detected. "
            "Install the official CLI and run kiro-cli login."
        )
    if launch is None:
        return launch_error or "No Kiro gateway launcher found."
    if not _autostart_enabled():
        return "Kiro CLI login database detected. Start the local gateway with /auth kiro start."
    return (
        "Kiro CLI login database detected. Start the local gateway with "
        "/auth kiro start (auto-start is on)."
    )


def status() -> dict[str, Any]:
    """Return public gateway status; bounded and safe for every UI path."""
    proc, last_error = _prune_exited()
    reachable = gateway_reachable()
    if reachable and last_error is not None:
        _set_error(None)
        last_error = None

    launch, launch_error = detect_launch()
    login = login_detected()
    cli_installed = bool(kiro_proxy.cli_path())
    managed = proc is not None

    if reachable:
        state = "running"
        detail = (
            "Local gateway is running (started by Machina)."
            if managed
            else "Local gateway is running (started outside Machina)."
        )
    elif managed:
        state = "starting"
        detail = "Gateway process started; waiting for its loopback listener."
    elif last_error:
        state = "error"
        detail = last_error
    else:
        state = "stopped"
        detail = _stopped_detail(
            cli_installed=cli_installed,
            login=login,
            launch=launch,
            launch_error=launch_error,
        )

    return {
        "cliInstalled": cli_installed,
        "loginDetected": login,
        "reachable": reachable,
        "managed": managed,
        "state": state,
        "baseUrl": kiro_proxy.base_url(),
        "autostart": _autostart_enabled(),
        "launchConfigured": launch is not None,
        "detail": detail,
        "logPath": str(log_path()),
    }


def _default_model(provider: str) -> str:
    if provider == "chatgpt":
        from machina.core.provider.chatgpt import ChatGPTProvider

        return ChatGPTProvider.DEFAULT_MODEL
    if provider == "copilot":
        from machina.core.provider.copilot import CopilotProvider

        return CopilotProvider.DEFAULT_MODEL
    if provider == "grok":
        from machina.core.provider.grok import GrokProvider

        return GrokProvider.DEFAULT_MODEL
    if provider == "openrouter":
        return "openrouter/free"
    from machina.core.provider.specs import PROVIDER_SPECS

    spec = PROVIDER_SPECS.get(provider)
    return spec.default_model if spec is not None else ""


def _provider_available_unchecked(provider: str) -> bool:
    if provider == "chatgpt":
        from machina.security import chatgpt_auth

        return bool(chatgpt_auth.status().get("signed_in"))
    if provider == "copilot":
        from machina.security import copilot_auth

        return bool(copilot_auth.status().get("signed_in"))
    if provider == "grok":
        from machina.security import grok_auth

        return bool(grok_auth.status().get("signed_in"))
    if provider == "openrouter":
        return bool(str(config.get("openrouter_api_key") or "").strip())
    if provider in {"deepseek", "xai", "groq", "together", "mistral", "google", "kimi", "openai"}:
        key = "xai_api_key" if provider == "xai" else f"{provider}_api_key"
        return bool(str(config.get(key) or "").strip())
    if provider == "anthropic":
        return bool(str(config.get("anthropic_api_key") or "").strip())
    if provider == "custom":
        return bool(str(config.get("custom_base_url") or "").strip())
    return False


def _provider_available(provider: str) -> bool:
    try:
        return _provider_available_unchecked(provider)
    except Exception:
        return False


def fallback_route() -> dict[str, Any]:
    """Resolve the route used when Kiro credits are exhausted.

    ``MACHINA_KIRO_FALLBACK`` / ``kiro_fallback`` wins when set. Otherwise a
    signed-in subscription or configured direct key is chosen without making
    any network call. The result never contains credentials.
    """
    try:
        raw = str(config.get("kiro_fallback") or "").strip()
    except Exception:
        raw = ""
    if raw:
        provider, _, model = raw.partition(":")
        provider = provider.strip().lower()
        model = model.strip()
        if not provider or provider == "kiro" or not _provider_available(provider):
            return {
                "provider": None,
                "model": None,
                "reason": f"Kiro fallback {raw!r} is not available; use provider:model.",
            }
        if not model:
            model = _default_model(provider)
        if not model:
            return {
                "provider": None,
                "model": None,
                "reason": f"No default model is known for {provider}.",
            }
        return {"provider": provider, "model": model, "reason": None}

    for provider in ("chatgpt", "deepseek", "openrouter", "grok", "copilot"):
        if not _provider_available(provider):
            continue
        model = _default_model(provider)
        if model:
            return {"provider": provider, "model": model, "reason": None}
    return {
        "provider": None,
        "model": None,
        "reason": (
            "No fallback provider is signed in or configured. "
            "Set MACHINA_KIRO_FALLBACK=provider:model."
        ),
    }


def usage() -> dict[str, Any]:
    """Read the account's Kiro credit usage from the running gateway.

    The gateway caches the upstream answer for five minutes. This call is
    explicit (`/auth kiro usage`) and never runs on the model-picker path.
    """
    parsed = urlsplit(kiro_proxy.base_url())
    try:
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise KiroGatewayError("Kiro base URL is invalid; check KIRO_BASE_URL.") from exc
    path = "/admin/accounts/usage"
    headers = {"Accept": "application/json"}
    key = kiro_proxy.api_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    connection_cls = (
        http_client.HTTPSConnection if parsed.scheme == "https" else http_client.HTTPConnection
    )
    connection = connection_cls(host, port, timeout=15.0)
    try:
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            status = response.status
            body = response.read(1_048_577)
        except (OSError, http_client.HTTPException) as exc:
            raise KiroGatewayError(
                f"Kiro local gateway is not reachable at {kiro_proxy.base_url()} "
                f"({type(exc).__name__}). Start it with /auth kiro start."
            ) from exc
    finally:
        connection.close()
    if status == 403:
        raise KiroGatewayError(
            "Kiro gateway rejected the local proxy password. "
            "Set KIRO_API_KEY to the gateway's PROXY_API_KEY."
        )
    if status == 404:
        raise KiroGatewayError(
            "This Kiro gateway build does not expose usage limits. "
            "Use a gateway build with /admin/accounts/usage."
        )
    if status != 200:
        raise KiroGatewayError(f"Kiro gateway usage returned HTTP {status}.")
    if len(body) > 1_048_576:
        raise KiroGatewayError("Kiro gateway usage response exceeded the byte limit.")
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise KiroGatewayError("Kiro gateway usage response was not JSON.") from exc
    accounts = payload.get("accounts") if isinstance(payload, dict) else None
    if not isinstance(accounts, list) or not accounts:
        raise KiroGatewayError("Kiro gateway returned no accounts.")
    first = accounts[0] if isinstance(accounts[0], dict) else {}
    raw = first.get("usage")
    if not isinstance(raw, dict):
        detail = str(first.get("error") or "no usage returned").strip()
        raise KiroGatewayError(f"Kiro usage is unavailable: {detail}")
    return {
        "subscription": str(raw.get("subscription_title") or "Kiro"),
        "plan": str(raw.get("subscription_type") or ""),
        "used": float(raw.get("current_usage") or 0.0),
        "limit": float(raw.get("usage_limit") or 0.0),
        "remaining": float(raw.get("remaining") or 0.0),
        "percentUsed": float(raw.get("percent_used") or 0.0),
        "unit": str(raw.get("unit") or "Credits"),
        "nextResetAt": raw.get("next_reset_at"),
        "stale": bool(first.get("stale")),
    }


def _spawn(spec: LaunchSpec) -> subprocess.Popen[Any]:
    path = log_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "ab") as handle:
        handle.write(
            (
                f"\n{time.strftime('%Y-%m-%d %H:%M:%S')} starting "
                f"{' '.join(spec.argv)} (cwd={spec.cwd}, source={spec.source})\n"
            ).encode("utf-8", errors="replace")
        )
        handle.flush()
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": handle,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        # The community gateway prints emoji/box-drawing banners. With stdout
        # redirected to a file, Windows otherwise picks cp1252 and the child
        # dies on UnicodeEncodeError before it can bind the port.
        child_env = os.environ.copy()
        child_env.setdefault("PYTHONIOENCODING", "utf-8")
        child_env.setdefault("PYTHONUTF8", "1")
        child_env.setdefault("PYTHONUNBUFFERED", "1")
        # The gateway cannot find the Kiro CLI credential DB on its own in
        # every layout, and the seeded .env may carry a placeholder proxy
        # password. Pass both explicitly; the dotenv loader does not override
        # process environment.
        login_db = login_database_path()
        if login_db is not None and not child_env.get("KIRO_CLI_DB_FILE"):
            child_env["KIRO_CLI_DB_FILE"] = str(login_db)
        if not child_env.get("PROXY_API_KEY"):
            child_env["PROXY_API_KEY"] = kiro_proxy.api_key()
        if not child_env.get("PROFILE_ARN") and not _checkout_profile_arn(spec.cwd):
            arn = profile_arn()
            if arn:
                child_env["PROFILE_ARN"] = arn
        kwargs["env"] = child_env
        if spec.cwd is not None:
            kwargs["cwd"] = str(spec.cwd)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen(list(spec.argv), **kwargs)


def _terminate(proc: subprocess.Popen[Any]) -> bool:
    if proc.poll() is not None:
        return True
    try:
        if os.name == "nt":
            proc.terminate()
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=STOP_GRACE_SECONDS)
        return True
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=2.0)
        return True
    except subprocess.TimeoutExpired:
        return False


def start(*, wait: float = START_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Start the configured gateway and wait up to *wait* seconds for TCP.

    Returns ``{"started", "ready", "status"}``. A missing/invalid launcher or
    a spawn OSError raises :class:`KiroGatewayError` for the RPC layer; an
    early child exit is returned as an honest ``ready=False`` status.
    """
    global _process
    wait = max(0.0, min(float(wait), 30.0))
    with _SPAWN_LOCK:
        _prune_exited()
        if gateway_reachable():
            kiro_proxy.clear_catalog_cache()
            return {"started": False, "ready": True, "status": status()}

        with _SAFE_STATE_LOCK:
            proc = _process
        if proc is None:
            spec, launch_error = detect_launch()
            if spec is None:
                message = launch_error or "No Kiro gateway launcher found."
                _set_error(message)
                raise KiroGatewayError(message)
            try:
                proc = _spawn(spec)
            except OSError as exc:
                message = f"Could not start the Kiro gateway: {exc}"
                _set_error(message)
                raise KiroGatewayError(message) from exc
            with _SAFE_STATE_LOCK:
                _process = proc
                _last_error = None
            _log(f"started pid {proc.pid} ({spec.source})")

        deadline = time.monotonic() + wait
        while True:
            if gateway_reachable():
                kiro_proxy.clear_catalog_cache()
                _set_error(None)
                _log("listener is ready")
                return {"started": True, "ready": True, "status": status()}
            code = proc.poll()
            if code is not None:
                message = f"Kiro gateway process exited with code {code}. See {log_path()}."
                with _SAFE_STATE_LOCK:
                    if _process is proc:
                        _process = None
                    _last_error = message
                _log(message)
                return {"started": True, "ready": False, "status": status()}
            if time.monotonic() >= deadline:
                _log(f"gateway did not listen within {wait:.1f}s")
                return {"started": True, "ready": False, "status": status()}
            time.sleep(POLL_SECONDS)


def stop() -> dict[str, Any]:
    """Stop only a gateway process this Machina process started."""
    global _process
    with _SPAWN_LOCK:
        proc, _last = _prune_exited()
        if proc is None:
            kiro_proxy.clear_catalog_cache()
            return {"stopped": False, "status": status()}
        _log(f"stopping pid {proc.pid}")
        stopped = _terminate(proc)
        with _SAFE_STATE_LOCK:
            if _process is proc:
                _process = None
            _last_error = None if stopped else f"Could not stop Kiro gateway pid {proc.pid}."
        kiro_proxy.clear_catalog_cache()
        _log("stopped" if stopped else "stop failed")
        return {"stopped": stopped, "status": status()}


def autostart_if_ready() -> dict[str, Any] | None:
    """Best-effort background auto-start; never raises into the caller."""
    if not _autostart_enabled():
        return None
    try:
        if kiro_proxy.gateway_reachable():
            return None
        if not kiro_proxy._is_loopback_url(kiro_proxy.base_url()):
            return None
        spec, launch_error = detect_launch()
        if spec is None:
            _log_once("autostart-no-launcher", launch_error or "no gateway launcher")
            return None
        if not login_detected():
            _log_once("autostart-no-login", "no Kiro CLI login database detected")
            return None
        _log("auto-start requested")
        return start(wait=START_TIMEOUT_SECONDS)
    except Exception as exc:
        _log(f"auto-start failed ({type(exc).__name__}: {exc})")
        return None


def schedule_autostart() -> asyncio.Task[dict[str, Any] | None] | None:
    """Schedule auto-start off the gateway initialization path."""
    if os.environ.get("MACHINA_GATEWAY_NO_SCHEDULER"):
        return None
    if not _autostart_enabled():
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(asyncio.to_thread(autostart_if_ready))
    task.add_done_callback(_log_task)
    return task


def _log_task(task: asyncio.Task[dict[str, Any] | None]) -> None:
    try:
        result = task.result()
    except (asyncio.CancelledError, Exception):
        return
    if result and result.get("ready"):
        logger.info("Kiro gateway auto-started")
    elif result:
        logger.warning("Kiro gateway auto-start did not become ready")


def _reset_for_tests() -> None:
    """Test helper: stop a managed child and clear the module cache."""
    global _process, _last_error
    with _SPAWN_LOCK:
        with _SAFE_STATE_LOCK:
            proc = _process
            _process = None
            _last_error = None
        if proc is not None and proc.poll() is None:
            _terminate(proc)
        kiro_proxy.clear_catalog_cache()
        _logged.clear()
