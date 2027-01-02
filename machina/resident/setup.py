"""Provision the macOS Maki desktop app (Rust/Tauri) through Machina Setup.

Maki is the single desktop companion. The legacy Swift MachinaNotch app is
retired: provisioning installs ``Maki.app``, launches it, and removes the old
app from ``~/Applications`` so the previous UI cannot keep running.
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

from machina import __version__
from machina.observability.instrumentation import log_event

APP_NAME = "Maki.app"
APP_ID = "com.machina.maki"
EXECUTABLE = Path("Contents/MacOS/maki")
PLIST = Path("Contents/Info.plist")
RESOURCES = Path("Contents/Resources")
LEGACY_APPS = ("MachinaNotch.app",)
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
    return info


def _bundle_complete(app: Path) -> bool:
    native = app / RESOURCES / "native" / "macos" / "MakiInput.swift"
    voice = app / RESOURCES / "native" / "macos" / "MakiVoice.swift"
    return native.is_file() and voice.is_file() and (app / RESOURCES / "assets").is_dir()


def _bundle_fresh(app: Path, maki_dir: Path) -> bool:
    binary = app / EXECUTABLE
    return binary.is_file() and binary.stat().st_mtime >= _source_stamp(maki_dir)


def _app_executables() -> list[str]:
    processes = _command("/bin/ps", "-axo", "comm=")
    if processes.returncode:
        return []
    return [
        line.strip()
        for line in processes.stdout.splitlines()
        if line.strip().endswith(f"/{APP_NAME}/{EXECUTABLE}")
    ]


def _running(app: Path) -> bool:
    return str(app / EXECUTABLE) in _app_executables()


def _retire_legacy() -> None:
    """Kill and remove the previous Swift MachinaNotch UI."""
    if shutil.which("pkill"):
        subprocess.run(
            ["/usr/bin/pkill", "-f", "MachinaNotch.app/Contents/MacOS/MachinaNotch"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    home_apps = Path.home() / "Applications"
    for name in LEGACY_APPS:
        legacy = home_apps / name
        if legacy.exists() or legacy.is_symlink():
            try:
                if legacy.is_symlink() or legacy.is_file():
                    legacy.unlink()
                else:
                    shutil.rmtree(legacy)
                log_event("resident.desktop_setup.removed_legacy_notch", path=str(legacy))
            except OSError:
                pass
    retired = home_apps / "MachinaNotch.app.retired"
    if retired.exists():
        try:
            shutil.rmtree(retired)
        except OSError:
            pass


def _open(app: Path) -> None:
    if not _running(app):
        opened = _command("/usr/bin/open", "-g", str(app))
        if opened.returncode:
            raise DesktopSetupError("macOS could not open the installed Maki app.")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _running(app):
            log_event("resident.desktop_setup.app_running")
            return
        time.sleep(0.2)
    raise DesktopSetupError("macOS opened Maki, but its process did not stay running.")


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


def _maki_source(source: Path | None) -> Path:
    if source is not None and (source / "Cargo.toml").is_file():
        return source
    if source is not None and (source / "maki" / "Cargo.toml").is_file():
        return source / "maki"
    candidate = Path(__file__).resolve().parents[2] / "maki"
    if (candidate / "Cargo.toml").is_file():
        return candidate
    raise DesktopSetupError("This Machina installation is missing the Maki desktop sources.")


def _binary_name() -> str:
    return "maki.exe" if os.name == "nt" else "maki"


def _source_stamp(maki_dir: Path) -> float:
    newest = 0.0
    for pattern in (
        "Cargo.toml",
        "src/**/*.rs",
        "renderer/**/*",
        "native/**/*",
        "assets/**/*",
        "icons/**/*",
    ):
        for path in maki_dir.glob(pattern):
            if path.is_file():
                newest = max(newest, path.stat().st_mtime)
    return newest


def _maki_binary(maki_dir: Path, allow_consent: bool) -> Path:
    override = os.environ.get("MACHINA_MAKI_BIN", "").strip()
    if override and Path(override).expanduser().is_file():
        return Path(override).expanduser()
    prebuilt = maki_dir / "target" / "release" / _binary_name()
    if prebuilt.is_file() and prebuilt.stat().st_mtime >= _source_stamp(maki_dir):
        return prebuilt
    cargo = shutil.which("cargo") or (
        str(Path.home() / ".cargo" / "bin" / "cargo")
        if (Path.home() / ".cargo" / "bin" / "cargo").is_file()
        else None
    )
    if not cargo:
        raise DesktopSetupError(
            "Maki requires Rust (cargo) to build the desktop app. Install Rust and rerun Setup."
        )
    logs = Path(os.environ.get("MACHINA_HOME") or Path.home() / ".machina") / "logs"
    logs.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=logs, prefix="maki-setup-", suffix=".log", delete=False
    ) as log:
        try:
            completed = subprocess.run(
                [cargo, "build", "--release", "--manifest-path", str(maki_dir / "Cargo.toml")],
                cwd=maki_dir,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=1800,
            )
        except subprocess.TimeoutExpired:
            raise DesktopSetupError(f"The Maki build timed out. Build log: {log.name}") from None
    if completed.returncode or not prebuilt.is_file():
        raise DesktopSetupError(f"The Maki build was not verified. Build log: {log.name}")
    return prebuilt


def _compose_bundle(maki_dir: Path, binary: Path, app: Path) -> None:
    (app / "Contents" / "MacOS").mkdir(parents=True)
    (app / RESOURCES).mkdir(parents=True)
    target_bin = app / EXECUTABLE
    shutil.copy2(binary, target_bin)
    target_bin.chmod(0o755)
    os.utime(target_bin, None)
    shutil.copytree(maki_dir / "native", app / RESOURCES / "native")
    for asset in ("assets",):
        folder = maki_dir / asset
        if folder.is_dir():
            shutil.copytree(folder, app / RESOURCES / asset)
    icon_src = maki_dir / "icons" / "icon.icns"
    if not icon_src.is_file():
        icon_src = maki_dir / "assets" / "Maki.icns"
    has_icon = icon_src.is_file()
    if has_icon:
        shutil.copy2(icon_src, app / RESOURCES / "Maki.icns")
    info = {
        "CFBundleName": "Maki",
        "CFBundleDisplayName": "Maki",
        "CFBundleIdentifier": APP_ID,
        "CFBundleExecutable": "maki",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        "LSMinimumSystemVersion": "14.0",
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Maki listens only while you use voice mode.",
        "NSSpeechRecognitionUsageDescription": "Maki turns your speech into text on this Mac.",
        "NSAppleEventsUsageDescription": "Maki automates apps you ask it to drive on this Mac.",
    }
    if has_icon:
        info["CFBundleIconFile"] = "Maki.icns"
    (app / PLIST).write_bytes(plistlib.dumps(info))
    # Ad-hoc signing normally binds TCC permissions to the binary cdhash, so
    # every rebuilt Maki loses Accessibility/Screen Recording. An explicit
    # identifier-based designated requirement keeps the app identity stable
    # across local rebuilds and Setup upgrades.
    signed = _command(
        "/usr/bin/codesign",
        "--force",
        "--deep",
        "--sign",
        "-",
        "--requirements",
        '=designated => identifier "com.machina.maki"',
        str(app),
        timeout=60,
    )
    if signed.returncode:
        raise DesktopSetupError(f"Could not sign Maki: {(signed.stderr or signed.stdout).strip()}")
    if not _bundle_info(app):
        raise DesktopSetupError("The Maki app bundle was not verified.")


def _install_candidate(maki_dir: Path, app: Path, *, allow_consent: bool) -> None:
    binary = _maki_binary(maki_dir, allow_consent)
    # Stop any running Maki and wait for exit before replacing its bundle.
    if shutil.which("pkill"):
        pattern = f"/{APP_NAME}/{EXECUTABLE}"
        subprocess.run(
            ["/usr/bin/pkill", "-f", pattern],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and _running(app):
            time.sleep(0.1)
        if _running(app):
            subprocess.run(
                ["/usr/bin/pkill", "-9", "-f", pattern],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            time.sleep(0.2)
    app.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent, prefix=".machina-maki-") as staging:
        stage = Path(staging)
        candidate = stage / APP_NAME
        _compose_bundle(maki_dir, binary, candidate)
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


def setup_desktop(
    env_file: Path,
    *,
    allow_consent: bool,
    source: Path | None = None,
    destination: Path | None = None,
) -> Path:
    if not supported():
        raise DesktopSetupError(
            "The Maki desktop app is macOS-only (macOS 14+); the resident backend, "
            "CLI/RPC, and mobile API run on Windows without desktop setup."
        )
    from machina.resident.token import notch_token_path

    app = destination or Path.home() / "Applications" / APP_NAME
    maki_dir = _maki_source(source)
    token_path = notch_token_path()
    log_event("resident.desktop_setup.started")
    try:
        _ensure_gateway(token_path)
        _retire_legacy()
        info = _bundle_info(app)
        same_version = info.get("CFBundleShortVersionString") == __version__
        if same_version and _bundle_complete(app) and _bundle_fresh(app, maki_dir):
            _open(app)
        else:
            _install_candidate(maki_dir, app, allow_consent=allow_consent)
        _ensure_gateway(token_path)
        log_event("resident.desktop_setup.verified")
    except (OSError, subprocess.TimeoutExpired) as error:
        log_event("resident.desktop_setup.failed", error=type(error).__name__)
        raise DesktopSetupError(
            "Machina could not provision the Maki desktop app. See the Setup output."
        ) from None
    except DesktopSetupError as error:
        log_event("resident.desktop_setup.failed", error=type(error).__name__)
        raise
    return app
