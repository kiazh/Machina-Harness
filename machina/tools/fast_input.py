"""Persistent cross-platform input helper for low-latency native actions.

``agent-desktop`` remains the accessibility/observation authority. Once a
target's screen bounds are known, real pointer and keyboard delivery can go
through Maki's persistent helper (Swift ``MakiInput --server`` on macOS or
PowerShell ``MakiInput.ps1 -Server`` on Windows) instead of paying a fresh
process and accessibility-lease round trip for every click or key. That helper
already powers Maki Paint and the dexterity benchmarks; this module exposes a
tiny thread-safe client for the computer tool and live-app benchmark.

The helper is optional: when unavailable or disabled (``MACHINA_FAST_INPUT=0``),
callers fall back to ``agent-desktop``.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

__all__ = ["FastInput", "default_fast_input", "fast_input_enabled"]


def fast_input_enabled() -> bool:
    if os.environ.get("MACHINA_FAST_INPUT", "1").strip().lower() in {
        "0",
        "false",
        "off",
        "no",
    }:
        return False
    if os.environ.get("MACHINA_MAKI_INPUT", "").strip():
        return True
    return sys.platform in {"darwin", "win32"}


def _is_powershell_script(path: Path) -> bool:
    return path.suffix.lower() == ".ps1"


def _is_windows_batch(path: Path) -> bool:
    return path.suffix.lower() in {".cmd", ".bat"}


def _is_usable_helper(path: Path) -> bool:
    if not path.is_file():
        return False
    if _is_powershell_script(path) or _is_windows_batch(path):
        return True
    return os.access(path, os.X_OK)


def _helper_argv(helper: Path) -> list[str]:
    if _is_powershell_script(helper):
        shell = shutil.which("powershell.exe") or shutil.which("pwsh") or "powershell.exe"
        return [
            shell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(helper),
            "-Server",
        ]
    if _is_windows_batch(helper):
        return ["cmd.exe", "/c", str(helper), "--server"]
    return [str(helper), "--server"]


def _helper_path() -> Path | None:
    configured = os.environ.get("MACHINA_MAKI_INPUT", "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        return candidate if _is_usable_helper(candidate) else None
    home = Path(os.environ.get("MACHINA_HOME") or Path.home() / ".machina")
    if sys.platform == "win32":
        for candidate in (
            home / "maki-bin" / "MakiInput.ps1",
            Path(__file__).resolve().parents[2] / "maki" / "native" / "windows" / "MakiInput.ps1",
        ):
            if _is_usable_helper(candidate):
                return candidate
        return None
    candidate = home / "maki-bin" / "MakiInput"
    if _is_usable_helper(candidate):
        return candidate
    found = shutil.which("MakiInput")
    return Path(found) if found else None


class FastInput:
    """Line-delimited JSON client for ``MakiInput --server`` / ``MakiInput.ps1 -Server``."""

    def __init__(self, helper: Path | str | None = None, *, timeout: float = 4.0) -> None:
        self.helper = Path(helper).expanduser() if helper else _helper_path()
        self.timeout = float(timeout)
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] | None = None
        self._lock = threading.Lock()
        self._failed_at = 0.0

    @property
    def available(self) -> bool:
        return bool(
            fast_input_enabled() and self.helper is not None and _is_usable_helper(self.helper)
        )

    def _ensure(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        if not self.available or self.helper is None:
            return False
        if self._failed_at and time.monotonic() - self._failed_at < 5.0:
            return False
        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            proc = subprocess.Popen(_helper_argv(self.helper), **popen_kwargs)
        except OSError:
            self._proc = None
            self._lines = None
            self._failed_at = time.monotonic()
            return False
        lines: queue.Queue[str | None] = queue.Queue()

        def _drain(stdout: Any, target: queue.Queue[str | None]) -> None:
            try:
                for raw in stdout:
                    target.put(raw)
            except Exception:
                pass
            finally:
                target.put(None)

        threading.Thread(
            target=_drain, args=(proc.stdout, lines), daemon=True, name="maki-fast-input-reader"
        ).start()
        self._proc = proc
        self._lines = lines
        return True

    def _stop(self) -> None:
        proc, self._proc = self._proc, None
        self._lines = None
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
            proc.wait(timeout=1.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=1.0)
            except Exception:
                pass
        for stream in (proc.stdout,):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._stop()

    def _request(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not fast_input_enabled():
            return None
        with self._lock:
            if not self._ensure():
                return None
            proc = self._proc
            lines = self._lines
            assert proc is not None and proc.stdin is not None and lines is not None
            try:
                proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                line = lines.get(timeout=self.timeout)
                if not line:
                    self._stop()
                    self._failed_at = time.monotonic()
                    return None
                response = json.loads(line)
            except (BrokenPipeError, OSError, ValueError, queue.Empty):
                self._stop()
                self._failed_at = time.monotonic()
                return None
            # Any action-level refusal (permission / unknown chord) is not a
            # transport failure; let the caller fall back without poisoning
            # the persistent helper.
            return response if isinstance(response, dict) else None

    def _send(self, payload: dict[str, Any]) -> bool:
        response = self._request(payload)
        return bool(response and response.get("outcome") in {"ok", "pressed"})

    def frontmost(self) -> dict[str, str] | None:
        """Return the current frontmost app's localized name and bundle id."""
        response = self._request({"action": "frontmost"})
        if not response or response.get("outcome") != "ok":
            return None
        name = str(response.get("name") or "")
        bundle_id = str(response.get("bundle_id") or "")
        if not name and not bundle_id:
            return None
        return {"name": name, "bundle_id": bundle_id}

    def is_frontmost(self, app: str) -> bool:
        wanted = str(app or "").strip().casefold()
        if not wanted:
            return False
        current = self.frontmost()
        if current is None:
            return False
        return wanted in {
            current["name"].strip().casefold(),
            current["bundle_id"].strip().casefold(),
        }

    def move(self, x: float, y: float) -> bool:
        return self._send(
            {"action": "global_move", "x": round(float(x), 2), "y": round(float(y), 2)}
        )

    def click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        count: int = 1,
    ) -> bool:
        payload: dict[str, Any] = {
            "action": "global_click",
            "x": round(float(x), 2),
            "y": round(float(y), 2),
            "count": max(1, min(2, int(count))),
        }
        if button and button != "left":
            payload["button"] = button
        return self._send(payload)

    def type_text(self, text: str) -> bool:
        if not text:
            return True
        return self._send({"action": "global_type", "text": text})

    def key(self, chord: str) -> bool:
        token = str(chord or "").strip()
        if not token:
            return False
        return self._send({"action": "global_key", "chord": token})

    def scroll(self, dy: int, dx: int = 0) -> bool:
        return self._send({"action": "global_scroll", "dy": int(dy), "dx": int(dx)})


_default: FastInput | None = None
_default_lock = threading.Lock()


def default_fast_input() -> FastInput:
    """Process-wide persistent helper client (safe to share across threads)."""
    global _default
    with _default_lock:
        helper = _helper_path()
        if _default is not None and _default.helper != helper:
            _default.close()
            _default = None
        if _default is None:
            _default = FastInput(helper)
            atexit.register(_default.close)
        return _default
