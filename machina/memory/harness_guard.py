"""Shadow self-check and revert for harness self-edits.

A ``harness``-kind RSI proposal lets the agent edit the harness's own source.
That is powerful and worth it, but a bad edit could break the exact loop that
lets the agent (and the operator) see and fix mistakes. This module is the
safety net that keeps the loop recoverable:

1. Before the apply subagent runs, snapshot every tracked ``machina/*.py``
   file's bytes.
2. After the apply, run a self-check in a *fresh subprocess* that imports the
   edited source — the same thing a restart would do — and confirms the
   critical harness modules still load and the registry still builds.
3. If the self-check fails, restore the snapshot byte-for-byte and report the
   failure. The running process is never left importing broken source, because
   the check runs out-of-process against the files on disk.

This is not a full sandbox: the apply subagent still edits real files, and a
sufficiently strange edit could pass an import check and still be wrong. It
guarantees one thing only, which is the thing that matters — a self-edit that
would stop the harness from starting is caught and rolled back automatically.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

# The modules whose import proves the loop can still start: lifecycle/engine,
# the agent, the tool registry, the permission broker, and the gateway edge.
_CRITICAL_MODULES = (
    "machina.core.turn_lifecycle",
    "machina.core.turn_engine",
    "machina.core.agent",
    "machina.tools",
    "machina.permissions.broker",
    "machina.gateway.features",
)

# A self-check proves the registry still builds its model-facing surface, which
# is what a turn needs. Kept tiny so the subprocess stays fast and owns no DB.
_SELFCHECK = (
    "import importlib\n"
    "mods = " + repr(list(_CRITICAL_MODULES)) + "\n"
    "for name in mods:\n"
    "    importlib.import_module(name)\n"
    "import machina.tools as t\n"
    "t._load_tool_modules()\n"
    "from machina.tools.base import registry\n"
    "registry._ensure_tools_loaded()\n"
    "assert registry.get_tool_definitions(), 'tool registry is empty'\n"
    "print('selfcheck-ok')\n"
)


def _repo_root() -> Path:
    import machina

    return Path(machina.__file__).resolve().parent.parent


def _tracked_sources(root: Path) -> list[Path]:
    package = root / "machina"
    return sorted(p for p in package.rglob("*.py") if "__pycache__" not in p.parts)


class HarnessSnapshot:
    """Byte-exact snapshot of the harness Python source, with revert."""

    def __init__(self, files: dict[Path, bytes]) -> None:
        self._files = files

    @classmethod
    def capture(cls) -> HarnessSnapshot:
        root = _repo_root()
        captured: dict[Path, bytes] = {}
        for path in _tracked_sources(root):
            try:
                captured[path] = path.read_bytes()
            except OSError:  # unreadable file: skip, it cannot be reverted anyway
                continue
        return cls(captured)

    def revert(self) -> list[Path]:
        """Restore every snapshotted file and remove files the edit added.

        A bad self-edit can both modify existing files and create new ones. We
        restore modified files to their captured bytes and delete any tracked
        ``machina/*.py`` that did not exist at capture, so a revert leaves the
        source byte-identical to the pre-edit state.
        """
        reverted: list[Path] = []
        for path, original in self._files.items():
            try:
                if path.read_bytes() == original:
                    continue
            except OSError:
                pass
            try:
                path.write_bytes(original)
                reverted.append(path)
            except OSError as error:
                logger.error("harness revert failed for %s: %s", path, error)
        # Delete files that appeared after the snapshot (added by the edit).
        try:
            current = set(_tracked_sources(_repo_root()))
        except OSError:
            current = set()
        for path in current - set(self._files):
            try:
                path.unlink()
                reverted.append(path)
            except OSError as error:
                logger.error("harness revert could not remove added file %s: %s", path, error)
        return reverted


def selfcheck() -> tuple[bool, str]:
    """Import the edited harness source in a fresh subprocess.

    Returns ``(ok, detail)``. A fresh interpreter is used deliberately: it loads
    the files on disk, so an edit that breaks import is caught even though the
    running process already has the old modules cached.
    """
    try:
        result = subprocess.run(
            [sys.executable, "-c", _SELFCHECK],
            cwd=str(_repo_root()),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, "self-check timed out (harness source may hang on import)"
    except OSError as error:
        return False, f"self-check could not start: {error}"
    if result.returncode == 0 and "selfcheck-ok" in result.stdout:
        return True, "ok"
    detail = (result.stderr or result.stdout or "non-zero exit").strip()
    return False, detail[:2000]


__all__ = ["HarnessSnapshot", "selfcheck"]
