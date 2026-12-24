"""Best-effort checkout update at interactive launch.

Every interactive launch checks ``origin/main``; there is no check cache.
Only a source checkout with a git remote participates. The update is skipped
when the worktree is dirty so local work is never overwritten. Set
``MACHINA_AUTO_UPDATE=0`` to disable it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)
#: Auto-update pins are exact commit identities, never branch prefixes.
_COMMIT_PIN_RE = re.compile(r"^[0-9a-f]{40}$")
_UPDATE_STATE = "machina-update-state.json"
_DISABLED_VALUES = frozenset({"0", "false", "no", "off"})
_DEFAULT_SERVICE_UPDATE_INITIAL_DELAY = 15.0
_DEFAULT_SERVICE_UPDATE_INTERVAL = 900.0

_PIN_ENV_VARS = (
    "MACHINA_UPDATE_PIN",
    "MACHINA_AUTO_UPDATE_PIN",
    "MACHINA_PINNED_COMMIT",
    "MACHINA_PINNED_REF",
    "MACHINA_UPDATE_COMMIT",
    "MACHINA_UPDATE_REF",
)
_ALLOW_UNPINNED_ENV_VARS = (
    "MACHINA_UPDATE_ALLOW_UNPINNED",
    "MACHINA_ALLOW_UNPINNED_UPDATE",
    "MACHINA_AUTO_UPDATE_ALLOW_UNPINNED",
    "MACHINA_UPDATE_UNPINNED",
    "MACHINA_ALLOW_UNPINNED",
)


def _env_file_values(root: Path) -> dict[str, str]:
    from machina.security.env_file import find_env_file, read_env_values

    try:
        return read_env_values(find_env_file(root))
    except (OSError, ValueError):
        return {}


def _update_settings(root: Path) -> dict[str, str]:
    # The console entry point checks for updates before Config loads dotenv.
    # Use the installed checkout, independent of the active workspace.
    values = _env_file_values(root)
    return {
        name: os.environ.get(name, values.get(name, ""))
        for name in ("MACHINA_AUTO_UPDATE", *_PIN_ENV_VARS, *_ALLOW_UNPINNED_ENV_VARS)
    }


def _configured_pin(settings: dict[str, str]) -> str | None:
    for name in _PIN_ENV_VARS:
        value = settings[name].strip()
        if value:
            return value
    return None


def _allow_unpinned_updates(settings: dict[str, str]) -> bool:
    for name in _ALLOW_UNPINNED_ENV_VARS:
        value = settings[name].strip().lower()
        if value in {"1", "true", "yes", "on"}:
            return True
    return False


def _run(args: list[str], *, cwd: Path, timeout: float) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _repo_root() -> Path | None:
    root = Path(__file__).resolve().parents[1]
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return root
    return None


def _is_shallow_repository(root: Path) -> bool:
    """True for the shallow clone made by the installer.

    A shallow checkout has no local merge base with a newer ``origin/main``,
    so the normal ahead/behind comparison can report local commits that are
    not actually local. Unshallow once before comparing histories.
    """
    result = _run(["git", "rev-parse", "--is-shallow-repository"], cwd=root, timeout=5)
    return bool(
        result is not None and result.returncode == 0 and result.stdout.strip().lower() == "true"
    )


def _fetch_origin(root: Path) -> subprocess.CompletedProcess[str] | None:
    # Always write the remote-tracking ref explicitly. The installer clones a
    # single tag with `--depth 1 --branch <tag>`, whose refspec does not create
    # origin/main; a plain `git fetch origin main` in that clone can leave the
    # comparison ref unresolvable.
    refspec = "+refs/heads/main:refs/remotes/origin/main"
    if _is_shallow_repository(root):
        return _run(
            ["git", "fetch", "--unshallow", "--quiet", "origin", refspec],
            cwd=root,
            timeout=90,
        )
    return _run(["git", "fetch", "--quiet", "origin", refspec], cwd=root, timeout=15)


def _git_dir(root: Path) -> Path | None:
    """Resolve the repository metadata directory, including worktrees."""
    dotgit = root / ".git"
    try:
        if dotgit.is_dir():
            return dotgit
        if dotgit.is_file():
            marker = dotgit.read_text(encoding="utf-8", errors="replace").strip()
            if marker.startswith("gitdir:"):
                return (root / marker.partition(":")[2].strip()).resolve()
    except OSError:
        pass
    return None


def _state_path(root: Path) -> Path | None:
    git_dir = _git_dir(root)
    return git_dir / _UPDATE_STATE if git_dir is not None else None


def _read_update_state(root: Path) -> dict[str, object] | None:
    path = _state_path(root)
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if not isinstance(payload.get("previous_commit"), str):
        return None
    if not isinstance(payload.get("updated_commit"), str):
        return None
    return payload


def _write_update_state(
    root: Path, *, previous_commit: str, updated_commit: str, previous_version: str
) -> None:
    path = _state_path(root)
    if path is None:
        return
    try:
        path.write_text(
            json.dumps(
                {
                    "previous_commit": previous_commit,
                    "updated_commit": updated_commit,
                    "previous_version": previous_version,
                    "updated_at": time.time(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def rollback() -> bool:
    """Reset a clean source checkout to the commit captured by the last update.

    This is intentionally source-checkout-only. It refuses dirty worktrees and
    a HEAD that no longer matches the recorded post-update commit, so a later
    local commit cannot be silently discarded.
    """
    root = _repo_root()
    if root is None:
        print("Rollback is only available from a source checkout.", file=sys.stderr)
        return False
    state = _read_update_state(root)
    if state is None:
        print("No recorded update to roll back.", file=sys.stderr)
        return False
    dirty = _run(["git", "status", "--porcelain"], cwd=root, timeout=5)
    if dirty is None or dirty.returncode != 0 or dirty.stdout.strip():
        print(
            "Rollback refused: this checkout has local changes.",
            file=sys.stderr,
        )
        return False
    current = _run(["git", "rev-parse", "HEAD"], cwd=root, timeout=5)
    current_commit = (
        current.stdout.strip() if current is not None and current.returncode == 0 else ""
    )
    if current_commit != str(state.get("updated_commit") or ""):
        print(
            "Rollback refused: HEAD no longer matches the recorded update.",
            file=sys.stderr,
        )
        return False
    previous = str(state.get("previous_commit") or "")
    exists = _run(["git", "cat-file", "-e", previous], cwd=root, timeout=5)
    if exists is None or exists.returncode != 0:
        print("Rollback refused: the previous commit is no longer present.", file=sys.stderr)
        return False
    reset = _run(["git", "reset", "--hard", previous], cwd=root, timeout=45)
    if reset is None or reset.returncode != 0:
        print("Rollback failed while resetting the checkout.", file=sys.stderr)
        return False
    path = _state_path(root)
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    version = str(state.get("previous_version") or "previous version")
    print(f"Rolled back to {previous[:12]} ({version}).", file=sys.stderr)
    print(
        "Dependencies were not changed; reinstall from the checkout if packaging changed.",
        file=sys.stderr,
    )
    return True


class _UpdateSpinner:
    """Launch-time update scene on stderr; silent when stderr is not a TTY.

    Import-light on purpose: the interactive entry point runs before the
    Typer/Rich command surface. The scene is a small three-line card with a
    moving comet, phase label, version delta and elapsed time. Terminals
    without ANSI keep the old single-line spinner.
    """

    _BRAILLE = "\u280b\u2819\u2839\u2838\u283c\u2834\u2826\u2827\u2807\u280f"
    _TITLE = "MACHINA"
    _ACCENT = (142, 240, 207)
    _SECONDARY = (209, 180, 246)
    _SUCCESS = (159, 207, 154)

    def __init__(self, label: str, detail: str = "") -> None:
        self._label = label
        self._detail = detail
        self._enabled = sys.stderr.isatty()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._frame = 0
        self._drawn = 0
        self._started = time.monotonic()
        self._cleared = False
        self._width = 0
        encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
        self._frames = "|/-\\"
        try:
            self._BRAILLE.encode(encoding)
            self._frames = self._BRAILLE
        except (LookupError, UnicodeEncodeError):
            pass
        self._fancy = self._enabled and self._ansi_capable()
        try:
            "\u2726\u25c6\u2501\u2500".encode(encoding)
        except (LookupError, UnicodeEncodeError):
            self._fancy = False
        self._color = self._fancy and not os.environ.get("NO_COLOR")
        self._truecolor = (
            "truecolor" in os.environ.get("COLORTERM", "").lower()
            or "24bit" in os.environ.get("COLORTERM", "").lower()
        )

    @staticmethod
    def _ansi_capable() -> bool:
        if os.name != "nt":
            return os.environ.get("TERM", "dumb") != "dumb"
        return bool(
            os.environ.get("WT_SESSION")
            or os.environ.get("TERM")
            or os.environ.get("ANSICON")
            or os.environ.get("ConEmuANSI")
            or os.environ.get("TERM_PROGRAM")
        )

    def _ink(self, text: str, rgb: tuple[int, int, int], code: int = 121) -> str:
        if not self._color:
            return text
        if self._truecolor:
            return f"\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{text}\x1b[39m"
        return f"\x1b[38;5;{code}m{text}\x1b[39m"

    def _dim(self, text: str) -> str:
        return self._ink(text, (150, 156, 168), 244)

    def _mix(
        self, start: tuple[int, int, int], end: tuple[int, int, int], t: float
    ) -> tuple[int, int, int]:
        return tuple(int(a + (b - a) * t) for a, b in zip(start, end))

    def _title(self) -> str:
        return "".join(
            self._ink(
                char, self._mix(self._ACCENT, self._SECONDARY, index / max(1, len(self._TITLE) - 1))
            )
            for index, char in enumerate(self._TITLE)
        )

    def start(self) -> _UpdateSpinner:
        if self._enabled:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        return self

    def _spin(self) -> None:
        if self._fancy:
            self._write("\x1b[?25l")
        while not self._stop.wait(0.08):
            self._render()
            self._frame += 1
        if self._fancy:
            self._write("\x1b[?25h")

    def _write(self, text: str) -> None:
        try:
            sys.stderr.write(text)
            sys.stderr.flush()
        except (OSError, UnicodeEncodeError, ValueError):
            pass

    def _elapsed(self) -> str:
        seconds = max(0, int(time.monotonic() - self._started))
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _render(self) -> None:
        with self._lock:
            label = self._label
            detail = self._detail
        if not self._fancy:
            line = f"{self._frames[self._frame % len(self._frames)]} {label}"
            self._width = max(self._width, len(line))
            self._write("\r" + line + " " * (self._width - len(line)))
            return
        columns = shutil.get_terminal_size((80, 24)).columns
        room = max(12, min(48, columns - 22))
        span = max(8, room - 2)
        travel = span * 2 - 2
        position = self._frame % travel
        if position >= span:
            position = travel - position
        bar = []
        for index in range(span):
            if index == position:
                bar.append(self._ink("\u25c6", self._ACCENT))
            elif 0 <= position - index <= 8:
                ratio = 1.0 - (position - index) / 9.0
                bar.append(self._ink("\u2501", self._mix(self._ACCENT, self._SECONDARY, ratio)))
            elif index < position:
                bar.append(self._dim("\u2501"))
            else:
                bar.append(self._dim("\u2500"))
        title = self._title()
        suffix = self._dim("\u00b7  update") if columns >= 64 else ""
        clock = self._dim(self._elapsed())
        star = self._ink("\u2726", self._ACCENT)
        first = f"  {star}  {title}  {suffix}".rstrip()
        gap = max(1, columns - len(self._plain(first)) - len(self._plain(clock)) - 2)
        top = f"{first}{' ' * gap}{clock}"
        label = label[: max(1, columns - span - 5)]
        second = f"  {''.join(bar)}  {self._ink(label, self._SECONDARY, 183)}"
        third = f"  {self._dim(detail)}" if detail else ""
        lines = [top, second, third]
        self._paint(lines)

    @staticmethod
    def _plain(text: str) -> str:
        # Visible width for the short ASCII title/clock; the coloured spans
        # only wrap those characters, so stripping CSI is sufficient here.
        out = []
        index = 0
        while index < len(text):
            if text[index] == "\x1b":
                end = text.find("m", index)
                if end == -1:
                    break
                index = end + 1
                continue
            out.append(text[index])
            index += 1
        return "".join(out)

    def _paint(self, lines: list[str]) -> None:
        for index, line in enumerate(lines):
            self._write(f"\r\x1b[2K{line}")
            if index < len(lines) - 1:
                self._write("\n")
        if len(lines) > 1:
            self._write(f"\x1b[{len(lines) - 1}A\r")
        self._drawn = len(lines)

    def set(self, label: str, detail: str | None = None) -> None:
        with self._lock:
            self._label = label
            if detail is not None:
                self._detail = detail

    def clear(self) -> None:
        """Stop the animation and erase its block. Safe to call more than once."""
        if self._cleared:
            return
        self._cleared = True
        if not self._enabled:
            return
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._fancy and self._drawn:
            for index in range(self._drawn):
                self._write("\r\x1b[2K")
                if index < self._drawn - 1:
                    self._write("\n")
            self._write(f"\x1b[{self._drawn - 1}A\r")
            self._drawn = 0
        elif self._width:
            self._write("\r" + " " * self._width + "\r")
            self._width = 0

    def finish(self, message: str, tone: str = "plain") -> None:
        self.clear()
        glyph = {"success": "\u2713", "warning": "!", "error": "\u2717"}.get(tone, "\u00b7")
        encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
        try:
            glyph.encode(encoding)
        except (LookupError, UnicodeEncodeError):
            glyph = {"success": "+", "warning": "!", "error": "x"}.get(tone, "-")
        if self._color:
            colour = (
                self._SUCCESS
                if tone == "success"
                else (228, 183, 122)
                if tone == "warning"
                else (224, 138, 128)
                if tone == "error"
                else self._ACCENT
            )
            message = f"{self._ink(glyph, colour)} {message}"
        else:
            message = f"{glyph} {message}"
        print(message, file=sys.stderr)


class _BackgroundStatus:
    """No-op update status for the non-interactive managed-service check."""

    def set(self, label: str, detail: str | None = None) -> None:
        return None

    def finish(self, message: str, tone: str = "plain") -> None:
        return None

    def clear(self) -> None:
        return None


def auto_update(*, force: bool = False) -> None:
    """Fast-forward a clean checkout to origin/main and re-exec once.

    ``force`` is for the explicit ``machina update`` command; launch-time
    auto-update stays quiet for CI and non-interactive output.
    """
    if not force and os.environ.get("MACHINA_AUTO_UPDATE", "1").strip().lower() in _DISABLED_VALUES:
        return
    # One-shot guard for the process that re-execs after an update. The next
    # real launch checks again; this child must not fetch twice.
    if os.environ.pop("MACHINA_UPDATE_REEXEC", None):
        return
    if not force and (os.environ.get("CI") or not sys.stdout.isatty()):
        return
    root = _repo_root()
    if root is None:
        return
    settings = _update_settings(root)
    if not force and settings["MACHINA_AUTO_UPDATE"].strip().lower() in _DISABLED_VALUES:
        return

    status = _UpdateSpinner("Fetching origin/main", "checking for new commits").start()
    try:
        _check_and_apply_update(root, status, settings=settings, reexec=not force)
    finally:
        status.clear()


def _background_auto_update_enabled(root: Path) -> bool:
    """Respect user opt-out without letting the launcher's child guard disable it.

    The npm launcher runs installed runtimes with ``MACHINA_AUTO_UPDATE=0`` so
    the Python checkout updater does not run a second time. The managed-service
    loop receives its own ``MACHINA_SERVICE_AUTO_UPDATE`` decision and also
    honors an explicit opt-out in the installed ``.env``. Older launchers do
    not pass the service flag yet, so for their package-install children fall
    back to the ``.env`` setting instead of the child guard.
    """
    settings = _update_settings(root)
    file_values = _env_file_values(root)
    file_disabled = file_values.get("MACHINA_AUTO_UPDATE", "").strip().lower() in _DISABLED_VALUES
    service_flag = os.environ.get("MACHINA_SERVICE_AUTO_UPDATE", "").strip().lower()
    if service_flag:
        return service_flag not in _DISABLED_VALUES and not file_disabled
    if os.environ.get("MACHINA_INSTALL_DIR", "").strip():
        return not file_disabled
    return settings["MACHINA_AUTO_UPDATE"].strip().lower() not in _DISABLED_VALUES


def _node_launcher_candidate(path: Path) -> list[str] | None:
    try:
        resolved = path.resolve()
        if not resolved.is_file():
            return None
        with resolved.open("rb") as handle:
            head = handle.read(256)
    except OSError:
        return None
    first_line = head.split(b"\n", 1)[0].lower()
    if b"node" not in first_line and resolved.suffix != ".cjs":
        return None
    node = os.environ.get("MACHINA_NODE", "").strip() or shutil.which("node")
    if not node:
        return None
    return [node, str(resolved)]


def _discover_package_launcher() -> list[str] | None:
    seen: set[Path] = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry) / "machina"
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        command = _node_launcher_candidate(candidate)
        if command is not None:
            return command
    return None


def _package_launcher_command() -> list[str] | None:
    script = os.environ.get("MACHINA_LAUNCHER", "").strip()
    if not script:
        return None
    path = Path(script).expanduser()
    try:
        if not path.is_file():
            return None
    except OSError:
        return None
    node = os.environ.get("MACHINA_NODE", "").strip() or shutil.which("node")
    if not node:
        return None
    return [node, str(path)]


def _launcher_version(command: list[str]) -> str | None:
    result = _run([*command, "--version"], cwd=Path.cwd(), timeout=15)
    if result is None or result.returncode != 0:
        return None
    match = re.search(r"\bMachina\s+v?([0-9][0-9A-Za-z.+-]*)", result.stdout)
    return match.group(1) if match else None


def auto_update_background() -> str | None:
    """Check once and apply an available update without an interactive UI.

    Package installs delegate to the verified npm launcher; clean source
    checkouts use the pinned/unpinned checkout updater. Returns the version
    that should now be restarted into when an update was installed, else None.
    """
    from machina import __version__

    root = _repo_root() or Path.cwd()
    if not _background_auto_update_enabled(root):
        return None
    checkout = _repo_root()
    launcher = _package_launcher_command()
    if launcher is None and checkout is None:
        launcher = _discover_package_launcher()
    if launcher is not None:
        updated = _run([*launcher, "update"], cwd=Path.cwd(), timeout=300)
        if updated is None:
            return None
        if updated.returncode != 0:
            detail = (updated.stderr or updated.stdout or "").strip().splitlines()
            if detail:
                print(f"Machina auto-update failed: {detail[-1]}", file=sys.stderr)
            return None
        active = _launcher_version(launcher)
        return active if active and active != __version__ else None
    if checkout is None:
        return None
    return _check_and_apply_update(
        checkout,
        _BackgroundStatus(),
        settings=_update_settings(checkout),
        reexec=False,
        announce_restart=False,
    )


def _package_runtime_path(version: str) -> Path:
    root = Path(os.environ.get("MACHINA_HOME") or Path.home() / ".machina").expanduser()
    return root / "package-install" / version


def _runtime_executable(checkout: Path) -> Path:
    if os.name == "nt":
        return checkout / ".venv" / "Scripts" / "machina.exe"
    return checkout / ".venv" / "bin" / "machina"


def _restart_target(version: str) -> tuple[list[str], dict[str, str]] | None:
    """Command and env overrides that restart the managed service on a new runtime."""
    checkout = _package_runtime_path(version)
    executable = _runtime_executable(checkout)
    if executable.is_file():
        return (
            [str(executable), "service", "restart"],
            {
                "MACHINA_UI_DIR": str(checkout / "ui"),
                "MACHINA_INSTALL_DIR": str(checkout),
            },
        )
    launcher = _package_launcher_command()
    if launcher is None and _repo_root() is None:
        launcher = _discover_package_launcher()
    if launcher is not None:
        return ([*launcher, "service", "restart"], {})
    if _repo_root() is not None:
        return ([sys.executable, "-m", "machina", "service", "restart"], {})
    return None


def _env_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


class ServiceAutoUpdater:
    """Periodic update check for the detached managed service.

    The workbench can be closed while ``machina serve`` keeps Maki and paired
    devices available. This loop checks for a newer signed release, installs
    it, and spawns a detached ``service restart`` so the running backend moves
    to the new runtime without requiring an interactive launch.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if os.environ.get("MACHINA_SERVICE_MANAGED") != "1":
            return False
        self._thread = threading.Thread(
            target=self._run,
            name="machina-service-update",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        initial = _env_seconds(
            "MACHINA_AUTO_UPDATE_INITIAL_DELAY_SECONDS", _DEFAULT_SERVICE_UPDATE_INITIAL_DELAY
        )
        if self._stop.wait(initial):
            return
        interval = _env_seconds(
            "MACHINA_AUTO_UPDATE_INTERVAL_SECONDS", _DEFAULT_SERVICE_UPDATE_INTERVAL
        )
        while not self._stop.is_set():
            updated = self._check_once()
            if updated and self._restart(updated):
                return
            if self._stop.wait(interval):
                return

    def _check_once(self) -> str | None:
        try:
            return auto_update_background()
        except Exception as error:
            print(f"Machina auto-update check failed: {error}", file=sys.stderr)
            return None

    def _restart(self, version: str) -> bool:
        target = _restart_target(version)
        if target is None:
            return False
        command, overrides = target
        print(
            f"Auto-updated Machina to v{version}; restarting the background service.",
            flush=True,
        )
        env = {**os.environ, **overrides}
        kwargs: dict[str, object] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": env,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )
        else:
            kwargs["start_new_session"] = True
        try:
            subprocess.Popen(command, **kwargs)
        except OSError as error:
            print(
                f"Machina updated to v{version}, but the service restart failed: {error}",
                file=sys.stderr,
            )
            return False
        return True


def _check_and_apply_update(
    root: Path,
    status: _UpdateSpinner | _BackgroundStatus,
    *,
    settings: dict[str, str],
    reexec: bool = True,
    announce_restart: bool = True,
) -> str | None:
    pin = _configured_pin(settings)
    allow_unpinned = _allow_unpinned_updates(settings)
    if pin is None and not allow_unpinned:
        message = (
            "Auto-update is disabled: no pinned release/commit configured. "
            "Set MACHINA_UPDATE_PIN=<commit> (or MACHINA_UPDATE_ALLOW_UNPINNED=1) to enable."
        )
        status.finish(message, "warning")
        return None
    if pin is not None:
        pin = pin.strip().lower()
        if not _COMMIT_PIN_RE.fullmatch(pin):
            status.finish(
                "Auto-update refused: MACHINA_UPDATE_PIN must be a full 40-character "
                f"commit SHA, got {pin!r}. A short prefix is ambiguous.",
                "error",
            )
            return None
    fetched = _fetch_origin(root)
    if fetched is None or fetched.returncode != 0:
        message = "Could not check for updates; continuing on the local version."
        status.finish(message, "error")
        return None
    remote_head_result = _run(["git", "rev-parse", "origin/main"], cwd=root, timeout=5)
    remote_head = (
        remote_head_result.stdout.strip()
        if remote_head_result is not None and remote_head_result.returncode == 0
        else ""
    )
    if pin is not None:
        if not remote_head or remote_head != pin:
            message = (
                "Auto-update refused: fetched origin/main does not match the pinned "
                f"commit {pin!r} (got {remote_head or 'unknown'})."
            )
            status.finish(message, "error")
            return None
    remote = _run(["git", "show", "origin/main:pyproject.toml"], cwd=root, timeout=5)
    remote_version = None
    if remote is not None and remote.returncode == 0:
        match = _VERSION_RE.search(remote.stdout)
        if match is not None:
            remote_version = match.group(1)

    # Compare history, not version strings: commits merged to main between
    # releases must still reach a source checkout. `--left-right` reports
    # `HEAD...origin/main` as "<ahead>\t<behind>".
    counts = _run(
        ["git", "rev-list", "--left-right", "--count", "HEAD...origin/main"],
        cwd=root,
        timeout=5,
    )
    message = "Could not read origin/main; continuing on the local version."
    if counts is None or counts.returncode != 0:
        status.finish(message, "error")
        return None
    try:
        ahead, behind = (int(part) for part in counts.stdout.split())
    except ValueError:
        status.finish(message, "error")
        return None

    from machina import __version__

    noun = "commit" if behind == 1 else "commits"
    if behind == 0:
        message = f"Machina is up to date (v{__version__})."
        status.finish(message, "success")
        return None
    if ahead > 0:
        # Local commits are not on origin/main, so a fast-forward would
        # discard them. Leave that decision to the operator.
        message = (
            f"origin/main has {behind} new {noun}, but this branch has local commits; "
            "skipping auto-update."
        )
        status.finish(message, "warning")
        return None

    dirty = _run(["git", "status", "--porcelain"], cwd=root, timeout=5)
    if dirty is None or dirty.returncode != 0 or dirty.stdout.strip():
        message = (
            f"origin/main has {behind} new {noun}, but this checkout has local changes; "
            "not pulling automatically."
        )
        status.finish(message, "warning")
        return None

    status.set(
        "Updating checkout", f"{behind} new {noun} · v{__version__} -> {remote_version or '?'}"
    )
    previous = _run(["git", "rev-parse", "HEAD"], cwd=root, timeout=5)
    previous_commit = (
        previous.stdout.strip() if previous is not None and previous.returncode == 0 else ""
    )
    previous_version = __version__
    pulled = _run(
        ["git", "pull", "--ff-only", "--quiet", "origin", "main"],
        cwd=root,
        timeout=45,
    )
    if pulled is None or pulled.returncode != 0:
        message = "Could not fast-forward; continuing on the local version."
        status.finish(message, "error")
        return None
    updated = _run(["git", "rev-parse", "HEAD"], cwd=root, timeout=5)
    updated_commit = (
        updated.stdout.strip() if updated is not None and updated.returncode == 0 else ""
    )
    if previous_commit and updated_commit:
        _write_update_state(
            root,
            previous_commit=previous_commit,
            updated_commit=updated_commit,
            previous_version=previous_version,
        )
    # Editable installs see source changes immediately; refresh dependency
    # metadata only when packaging files changed. Failure is non-fatal: the
    # updated code may still run with the existing environment.
    changed = _run(["git", "diff", "--name-only", "HEAD@{1}", "HEAD"], cwd=root, timeout=5)
    if changed is not None and changed.stdout.strip():
        if any(line in {"pyproject.toml", "uv.lock"} for line in changed.stdout.splitlines()):
            status.set("Refreshing dependencies", "packaging changed")
            _run(
                [sys.executable, "-m", "pip", "install", "-e", str(root), "--quiet"],
                cwd=root,
                timeout=180,
            )
    version_note = (
        "" if remote_version in (None, __version__) else f" {__version__} -> {remote_version}"
    )
    if reexec:
        status.finish(
            f"Updated Machina{version_note} ({behind} new {noun}); restarting...", "success"
        )
    else:
        status.finish(f"Updated Machina{version_note} ({behind} new {noun}).", "success")
        if announce_restart:
            print("Restart Machina to use the updated version.", file=sys.stderr)
        return remote_version or __version__
    # The re-exec runs this module again; the marker is fresh, so suppress the
    # cached status it would otherwise print over the new UI's first frame.
    os.environ["MACHINA_UPDATE_REEXEC"] = "1"
    try:
        os.execv(sys.executable, [sys.executable, "-m", "machina", *sys.argv[1:]])
    except OSError as error:
        print(
            f"Updated, but could not restart automatically ({error}). Restart Machina.",
            file=sys.stderr,
        )
