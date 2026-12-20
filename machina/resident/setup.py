"""Provision the macOS resident notch app through Machina's existing Setup.

The native Swift notch is macOS-only. On Windows (and other non-macOS hosts)
the resident backend, vault, budgets, receipts, channels/transports, CLI/RPC,
mobile API, and PWA run without it; desktop setup reports unsupported instead
of invoking macOS tools.
"""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from machina.observability.instrumentation import log_event

APP_NAME = "MachinaNotch.app"
APP_ID = "com.machina.notch"
EXECUTABLE = Path("Contents/MacOS/MachinaNotch")
PLIST = Path("Contents/Info.plist")
LOCAL_GATEWAY = "http://127.0.0.1:8000"


class DesktopSetupError(RuntimeError):
    """Setup did not verify the desktop companion."""


def supported() -> bool:
    if sys.platform != "darwin":
        return False
    major = platform.mac_ver()[0].split(".", 1)[0]
    return major.isdecimal() and int(major) >= 14


def _command(*args: str, timeout: float = 10) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, check=False, timeout=timeout)


def _has_swift() -> bool:
    return _command("/usr/bin/xcode-select", "--print-path").returncode == 0 and (
        _command("/usr/bin/xcrun", "--find", "swift").returncode == 0
    )


def _wait_for_swift(allow_consent: bool) -> None:
    if _has_swift():
        return
    if allow_consent:
        requested = _command("/usr/bin/xcode-select", "--install")
        if requested.returncode == 0:
            log_event("resident.desktop_setup.waiting_for_apple_tools")
            deadline = time.monotonic() + 900
            while time.monotonic() < deadline:
                if _has_swift():
                    return
                time.sleep(5)
    raise DesktopSetupError("Maki setup is waiting for Apple's Command Line Tools.")


def _designated_requirement(app: Path) -> str:
    completed = _command("/usr/bin/codesign", "-dr", "-", str(app))
    return f"{completed.stdout}\n{completed.stderr}".strip()


def _stably_signed(app: Path) -> bool:
    """True when the signature is certificate-based, not an ad-hoc cdhash."""
    requirement = _designated_requirement(app).lower()
    return bool(requirement) and "cdhash" not in requirement and "certificate" in requirement


def _bundle_info(app: Path) -> dict:
    if app.is_symlink() or not (app / EXECUTABLE).is_file():
        return {}
    try:
        info = plistlib.loads((app / PLIST).read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}
    if not isinstance(info, dict) or info.get("CFBundleIdentifier") != APP_ID:
        return {}
    if _command("/usr/bin/codesign", "--verify", "--strict", str(app)).returncode:
        return {}
    if not _stably_signed(app):
        return {}
    return info


def _ensure_signing_identity(source: Path) -> str:
    """Create or reuse the stable identity before a build starts."""
    script = source / "signing.sh"
    if not script.is_file():
        raise DesktopSetupError("This Machina installation is missing the notch signing helper.")
    try:
        completed = subprocess.run(
            ["/bin/bash", str(script), "ensure"],
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        raise DesktopSetupError(
            "Maki could not prepare its local signing identity in time. See the Setup output."
        ) from None
    identity = completed.stdout.strip()
    if completed.returncode or not identity:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        message = detail[-1] if detail else "The signing helper produced no identity."
        raise DesktopSetupError(f"Maki could not prepare its signing identity: {message}")
    log_event("resident.desktop_setup.signing_identity_ready")
    return identity


def _retire_source_build(source: Path, app: Path) -> None:
    """Remove the second launchable app path TCC could attribute permissions to."""
    candidate = source / "build" / APP_NAME
    if not os.path.lexists(candidate):
        return
    try:
        if candidate.resolve() == app.resolve():
            return
    except OSError:
        return
    if _running(candidate):
        return
    retired = candidate.with_name(f"{APP_NAME}.retired-{int(time.time())}")
    try:
        candidate.rename(retired)
    except OSError:
        return
    log_event("resident.desktop_setup.retired_dev_bundle", path=str(retired))


def _notch_executables() -> list[str]:
    processes = _command("/bin/ps", "-axo", "comm=")
    if processes.returncode:
        return []
    return [
        line.strip()
        for line in processes.stdout.splitlines()
        if line.strip().endswith(f"/{APP_NAME}/{EXECUTABLE}")
    ]


def _running(app: Path) -> bool:
    return str(app / EXECUTABLE) in _notch_executables()


def _open(app: Path) -> None:
    if not _running(app):
        opened = _command("/usr/bin/open", "-g", str(app))
        if opened.returncode:
            raise DesktopSetupError("macOS could not open the installed Machina Notch.")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _running(app):
            log_event("resident.desktop_setup.app_running")
            return
        time.sleep(0.2)
    raise DesktopSetupError("macOS opened Machina Notch, but its process did not stay running.")


def _gateway_ready(token: str) -> bool:
    import httpx

    try:
        with httpx.Client(
            base_url=LOCAL_GATEWAY, trust_env=False, follow_redirects=False, timeout=2.5
        ) as client:
            health = client.get("/ready")
            if health.status_code != 200 or health.json().get("status") != "ready":
                return False
            reply = client.post(
                "/rpc",
                headers={"X-Machina-Notch": token},
                json={"method": "resident.status", "params": {}},
            )
            return reply.status_code == 200 and bool(
                reply.json().get("result", {}).get("sessionId")
            )
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def _ensure_gateway(token_path: Path) -> None:
    from machina.cli import service
    from machina.resident.token import _read_token_file

    # Finder/login launches read the private credential file in the bundle's
    # setup binding. A shell-only credential cannot prove their connection.
    token = _read_token_file(token_path)
    if token and _gateway_ready(token):
        return
    if token:
        service._start("127.0.0.1", 8000, quiet=True)
        if _gateway_ready(token):
            return
    raise DesktopSetupError(
        "Maki could not verify the local resident gateway. Check the Machina service log."
    )


def _install_candidate(
    source: Path, app: Path, options: dict[str, str], *, allow_consent: bool
) -> None:
    if (
        not (source / "bundle.sh").is_file()
        or not (source / "signing.sh").is_file()
        or not (source / "Package.swift").is_file()
    ):
        raise DesktopSetupError("This Machina installation is missing the native app sources.")
    identity = _ensure_signing_identity(source)
    _wait_for_swift(allow_consent)
    app.parent.mkdir(parents=True, exist_ok=True)
    logs = Path(options["MACHINA_NOTCH_SETUP_HOME"]) / "logs"
    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent, prefix=".machina-notch-") as staging:
        stage = Path(staging)
        for name in ("bundle.sh", "signing.sh", "Package.swift", "Info.plist"):
            shutil.copy2(source / name, stage / name)
        shutil.copytree(source / "Sources", stage / "Sources")
        with tempfile.NamedTemporaryFile(
            dir=logs, prefix="notch-setup-", suffix=".log", delete=False
        ) as build_log:
            try:
                completed = subprocess.run(
                    ["/bin/bash", str(stage / "bundle.sh")],
                    cwd=stage,
                    env={**os.environ, **options, "MACHINA_NOTCH_SIGN_IDENTITY": identity},
                    stdout=build_log,
                    stderr=subprocess.STDOUT,
                    check=False,
                    timeout=900,
                )
            except subprocess.TimeoutExpired:
                raise DesktopSetupError(
                    f"The Maki build timed out. Build log: {build_log.name}"
                ) from None
        candidate = stage / "build" / APP_NAME
        if completed.returncode or not _bundle_info(candidate):
            raise DesktopSetupError(f"The Maki build was not verified. Build log: {build_log.name}")
        running = _notch_executables()
        if str(app / EXECUTABLE) in running:
            raise DesktopSetupError("Machina Notch is running. Quit it to complete Setup.")
        if any(path != str(app / EXECUTABLE) for path in running):
            raise DesktopSetupError(
                "Another Machina Notch build is running. Quit it to complete Setup."
            )
        previous = stage / "previous.app"
        if os.path.lexists(app):
            app.rename(previous)
        try:
            candidate.rename(app)
            _open(app)
        except BaseException:
            if app.exists():
                app.rename(stage / "failed.app")
            if previous.exists() or previous.is_symlink():
                previous.rename(app)
            raise
        _retire_source_build(source, app)


def setup_desktop(
    env_file: Path,
    *,
    allow_consent: bool,
    source: Path | None = None,
    destination: Path | None = None,
) -> Path:
    if not supported():
        raise DesktopSetupError(
            "The native Machina Notch app is macOS-only (macOS 14+); the resident backend, "
            "CLI/RPC, mobile API, and /maki/ PWA run on Windows without desktop setup."
        )
    from machina.core.config import config
    from machina.resident.token import notch_token_path

    home = Path(config.get("machina_home") or Path.home() / ".machina").expanduser().resolve()
    launcher = Path(sys.executable).parent / "machina"
    app = destination or Path.home() / "Applications" / APP_NAME
    source = source or Path(__file__).resolve().parents[2] / "notch"
    options = {
        "MACHINA_NOTCH_SETUP_HOME": str(home),
        "MACHINA_NOTCH_SETUP_ENV": str(env_file.expanduser().resolve()),
        "MACHINA_NOTCH_SETUP_TOKEN": str(notch_token_path().absolute()),
        "MACHINA_NOTCH_SETUP_LAUNCHER": str(launcher.absolute()),
    }
    log_event("resident.desktop_setup.started")
    try:
        token_path = Path(options["MACHINA_NOTCH_SETUP_TOKEN"])
        _ensure_gateway(token_path)
        info = _bundle_info(app)
        bundled_home = info.get("MachinaHome")
        bundled_token = info.get("MachinaTokenFile")
        default_home = Path.home() / ".machina"
        same_binding = info and (
            (
                bundled_home == options["MACHINA_NOTCH_SETUP_HOME"]
                and bundled_token == options["MACHINA_NOTCH_SETUP_TOKEN"]
                and info.get("MachinaEnvFile") == options["MACHINA_NOTCH_SETUP_ENV"]
                and info.get("MachinaLauncher") == options["MACHINA_NOTCH_SETUP_LAUNCHER"]
            )
            or (
                bundled_home is None
                and bundled_token is None
                and home == default_home
                and Path(options["MACHINA_NOTCH_SETUP_TOKEN"]) == default_home / "notch.token"
            )
        )
        if same_binding:
            _open(app)
        else:
            _install_candidate(source, app, options, allow_consent=allow_consent)
        _ensure_gateway(token_path)
        log_event("resident.desktop_setup.verified")
    except (OSError, subprocess.TimeoutExpired) as error:
        log_event("resident.desktop_setup.failed", error=type(error).__name__)
        raise DesktopSetupError(
            "Machina could not provision the native app. See the Setup output."
        ) from None
    except DesktopSetupError as error:
        log_event("resident.desktop_setup.failed", error=type(error).__name__)
        raise
    return app
