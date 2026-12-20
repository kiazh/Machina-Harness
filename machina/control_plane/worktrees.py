"""Worktree-isolated delegation: pure naming/containment kernels + git runtime.

Every delegated child (sequential or parallel) can run in its own git worktree
and branch so two workers never edit the same files.  The deterministic part
(portable names, branch validation, root containment, bounds and cleanup
decisions) lives at the top and is modeled in ``ControlPlane.lean``.  The
runtime below executes *fixed argv* git commands (never a shell), disables
repository hooks/fsmonitor for its own operations, records durable rows in
``delegation_worktrees``, and cleans up or retains worktrees based on their
real git state.

Honest limits: git itself is trusted code executed as the operator.  Worktree
isolation prevents peer workers from colliding in one checkout; it is not a
filesystem sandbox (a worker with host terminal authority can still touch any
path the operator can).  Submodules are never initialized recursively; they
are counted and reported so a worker does not silently assume they exist.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from machina.core.config import config
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

WORKTREE_BRANCH_PREFIX = "machina/wt/"
MAX_ACTIVE_DEFAULT = 8
MAX_ACTIVE_HARD = 64
DEFAULT_MIN_FREE_BYTES = 256 * 1024 * 1024
MAX_LABEL_CHARS = 48
MAX_BRANCH_CHARS = 100
MAX_STATUS_FILES = 200
MAX_SIZE_SCAN_ENTRIES = 20_000
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
COMMAND_TIMEOUT_SECONDS = 60.0
_ACTIVE_STATUSES = ("creating", "active", "retained")
_WINDOWS_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
_NONCE_RE = re.compile(r"^[a-z0-9]{4,12}$")
_SLUG_RE = re.compile(r"[^a-z0-9._-]+")
_IN_PROGRESS_MARKERS = (
    "MERGE_HEAD",
    "REBASE_HEAD",
    "rebase-merge",
    "rebase-apply",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)


class WorktreeError(ValueError):
    """A worktree operation was refused or failed with a safe diagnostic."""


# ─── Pure kernels (Lean-modeled) ────────────────────────────────────────────


def clamp_max_active(value: Any) -> int:
    """Clamp the active-worktree cap to ``1..64`` (default 8 on bad input)."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return MAX_ACTIVE_DEFAULT
    if parsed < 1:
        return 1
    if parsed > MAX_ACTIVE_HARD:
        return MAX_ACTIVE_HARD
    return parsed


def is_valid_branch(name: str) -> bool:
    """Conservative git branch validation for Machina-owned branches."""
    if not isinstance(name, str) or not _BRANCH_RE.fullmatch(name):
        return False
    if len(name) > MAX_BRANCH_CHARS or name.startswith("-"):
        return False
    if name.endswith("/") or name.endswith(".") or name.startswith("."):
        return False
    if ".." in name or "//" in name or "@{" in name or name == "@":
        return False
    for part in name.split("/"):
        if not part or part.startswith(".") or part.endswith(".") or part.endswith(".lock"):
            return False
    return True


def portable_component(value: Any, max_len: int = MAX_LABEL_CHARS) -> str:
    """Return a Windows/POSIX-safe lowercase path/branch component.

    Non-ASCII text is transliterated to ASCII, unsafe characters collapse to
    ``-``, reserved DOS device names are prefixed, trailing dots/spaces are
    stripped, and the result is length-bounded.
    """
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = _SLUG_RE.sub("-", text).strip("-._")
    if not text:
        text = "task"
    limit = max(8, min(int(max_len), MAX_LABEL_CHARS))
    text = text[:limit].rstrip("-._")
    if not text:
        text = "task"
    if text.split(".", 1)[0] in _WINDOWS_RESERVED:
        text = f"w-{text}"[:limit].rstrip("-._")
    return text or "task"


def session_token(session_id: Any) -> str:
    """Short collision-resistant token for a session id."""
    cleaned = re.sub(r"[^a-z0-9]", "", str(session_id or "").lower())
    return cleaned[:8] if len(cleaned) >= 8 else "session"


def branch_name(label: str, session_id: Any, nonce: str) -> str:
    """Deterministic Machina worktree branch name for a label/session/nonce."""
    if not _NONCE_RE.fullmatch(str(nonce or "")):
        raise WorktreeError("worktree nonce must be 4-12 lowercase alphanumeric characters")
    slug = portable_component(label, max_len=32)
    name = f"{WORKTREE_BRANCH_PREFIX}{slug}-{session_token(session_id)}-{nonce}"
    if len(name) > MAX_BRANCH_CHARS:
        name = name[:MAX_BRANCH_CHARS].rstrip("/.")
    if not name.startswith(WORKTREE_BRANCH_PREFIX) or not is_valid_branch(name):
        raise WorktreeError("could not derive a valid worktree branch name")
    return name


def worktree_dir_name(label: str, session_id: Any, nonce: str) -> str:
    """Collision-free, portable directory name under the worktree root."""
    if not _NONCE_RE.fullmatch(str(nonce or "")):
        raise WorktreeError("worktree nonce must be 4-12 lowercase alphanumeric characters")
    slug = portable_component(label, max_len=32)
    name = f"{slug}-{session_token(session_id)}-{nonce}"
    return name[: MAX_LABEL_CHARS + 24].rstrip("-._")


def _canonical(path: str | os.PathLike[str]) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(path))))


def path_within(root: str | os.PathLike[str], candidate: str | os.PathLike[str]) -> bool:
    """True iff *candidate* resolves inside *root* (strictly below it)."""
    root_c = _canonical(root)
    candidate_c = _canonical(candidate)
    if candidate_c == root_c:
        return False
    try:
        return os.path.commonpath([root_c, candidate_c]) == root_c
    except ValueError:
        # Different Windows drives are not comparable.
        return False


def is_direct_child(root: str | os.PathLike[str], candidate: str | os.PathLike[str]) -> bool:
    """True iff *candidate* is a direct child of *root* by canonical paths."""
    root_c = _canonical(root)
    candidate_c = _canonical(candidate)
    return os.path.dirname(candidate_c) == root_c and candidate_c != root_c


def resolve_worktree_root(repo_root: str | os.PathLike[str], configured: str = "") -> Path:
    """Resolve and validate the dedicated worktree root for a repository.

    Rejects any root equal to, inside, or containing the repository so a
    cleanup sweep can never target the checkout itself.
    """
    repo = Path(_canonical(repo_root))
    raw = str(configured or "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = repo.parent / candidate
    else:
        candidate = repo.parent / f"{repo.name}.worktrees"
    if candidate.is_symlink():
        raise WorktreeError("worktree root must not be a symlink")
    root = Path(_canonical(candidate))
    if root == repo:
        raise WorktreeError("worktree root must not be the repository itself")
    if path_within(repo, root):
        raise WorktreeError("worktree root must not be inside the repository")
    if path_within(root, repo):
        raise WorktreeError("worktree root must not contain the repository")
    return root


def bounds_decision(
    active_count: int,
    max_active: int,
    free_bytes: int,
    min_free_bytes: int,
) -> tuple[bool, str]:
    """Admit a new worktree only within count and free-disk bounds."""
    limit = clamp_max_active(max_active)
    if active_count < 0:
        active_count = 0
    if active_count >= limit:
        return False, f"worktree limit reached ({active_count}/{limit} active)"
    if free_bytes < max(0, int(min_free_bytes)):
        return False, "insufficient free disk space for another worktree"
    return True, ""


def cleanup_decision(
    status: str,
    dirty: bool,
    ahead_commits: int,
    *,
    retain_dirty: bool = True,
    force_discard: bool = False,
) -> str:
    """Decide what to do with a worktree after its owner turn ends.

    Returns ``"remove"`` (clean, no work to lose — or explicit discard),
    ``"retain"`` (real changes/commits exist and must stay reviewable), or
    ``"noop"`` (already removed or an explicitly retained/merged record).
    Dirty work and commits ahead of the base are never silently discarded,
    even when ``retain_dirty`` is false: that flag only controls whether a
    clean-but-ahead worktree is auto-retained (it is).
    """
    del retain_dirty  # accepted for config compatibility; never discards work
    if status == "removed":
        return "noop"
    if status in ("creating", "failed"):
        return "remove"
    if force_discard:
        return "remove"
    if status in ("retained", "merged"):
        return "noop"
    if dirty or max(0, int(ahead_commits)) > 0:
        return "retain"
    return "remove"


def classify_status_lines(output: str, limit: int = MAX_STATUS_FILES) -> list[str]:
    """Extract bounded repo-relative paths from ``git status --porcelain``."""
    paths: list[str] = []
    seen: set[str] = set()
    for line in (output or "").splitlines():
        if len(line) < 4:
            continue
        raw = line[3:]
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1]
        raw = raw.strip().strip('"')
        if not raw or raw in seen:
            continue
        seen.add(raw)
        paths.append(raw[:500])
        if len(paths) >= limit:
            break
    return sorted(paths)


# ─── Fixed-argv subprocess runtime ──────────────────────────────────────────


def _git_argv(cwd: Path, *args: str, hooks_dir: Path | None = None) -> list[str]:
    """Fixed git argv with fsmonitor and repository hooks disabled for our ops."""
    argv = [
        "git",
        "-C",
        str(cwd),
        "-c",
        "core.fsmonitor=false",
        "-c",
        "submodule.recurse=false",
        "-c",
        "advice.detachedHead=false",
    ]
    if hooks_dir is not None:
        argv.extend(["-c", f"core.hooksPath={hooks_dir}"])
    argv.extend(args)
    return argv


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def portable_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for git/gh subprocesses: no prompts, no inherited tokens."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key
        in {
            "PATH",
            "HOME",
            "USER",
            "LOGNAME",
            "LANG",
            "LC_ALL",
            "TMPDIR",
            "TEMP",
            "TMP",
            "SYSTEMROOT",
            "COMSPEC",
            "PATHEXT",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "HOMEDRIVE",
            "HOMEPATH",
            "XDG_CONFIG_HOME",
            "GH_CONFIG_DIR",
        }
    }
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    env["LC_ALL"] = "C"
    if extra:
        env.update(extra)
    return env


def _decode(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", "replace")[:MAX_OUTPUT_BYTES]


async def run_argv(
    argv: list[str],
    cwd: Path | str,
    *,
    timeout: float = COMMAND_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
) -> CommandResult:
    """Run one fixed argv array (never a shell) with bounded output/time."""
    if not argv or any(not isinstance(part, str) for part in argv):
        raise WorktreeError("command must be a non-empty argv list of strings")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        env=env if env is not None else portable_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=os.name != "nt",
        creationflags=creationflags,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        return CommandResult(process.returncode or 0, _decode(stdout), _decode(stderr))
    except TimeoutError:
        _kill_process_tree(process)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=5.0)
        return CommandResult(124, "", "command timed out", timed_out=True)
    except asyncio.CancelledError:
        _kill_process_tree(process)
        raise


def _kill_process_tree(process: asyncio.subprocess.Process) -> None:
    try:
        if os.name != "nt" and process.pid:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        else:
            process.kill()
    except ProcessLookupError:
        pass
    with contextlib.suppress(ProcessLookupError, OSError):
        process.kill()


# ─── Git inspection and worktree management ─────────────────────────────────


@dataclass
class RepoInfo:
    repo_root: Path
    git_dir: str
    common_dir: str
    head: str
    dirty: bool
    in_progress: str
    submodule_count: int
    unmerged: bool


def _safe_text(text: str, limit: int = 300) -> str:
    """Redact secrets and bound a diagnostic line."""
    try:
        from machina.memory.redaction import redact_diagnostic

        cleaned = redact_diagnostic(text)
    except Exception:
        cleaned = " ".join(str(text or "").split())
    return " ".join(cleaned.split())[:limit]


def _read_git_dir(repo_root: Path) -> str:
    """Best-effort git dir path for in-progress operation detection."""
    dot_git = repo_root / ".git"
    try:
        if dot_git.is_dir():
            return str(dot_git)
        if dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:"):
                target = raw.split(":", 1)[1].strip()
                candidate = Path(target)
                if not candidate.is_absolute():
                    candidate = (repo_root / candidate).resolve()
                return str(candidate)
    except OSError:
        pass
    return str(dot_git)


def _in_progress_operation(git_dir: str) -> str:
    root = Path(git_dir)
    for marker in _IN_PROGRESS_MARKERS:
        if (root / marker).exists():
            return marker
    return ""


def _count_submodules(repo_root: Path) -> int:
    gitmodules = repo_root / ".gitmodules"
    if not gitmodules.is_file():
        return 0
    count = 0
    try:
        for line in gitmodules.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("[submodule "):
                count += 1
            if count >= 256:
                break
    except OSError:
        return 0
    return count


def _directory_size_bounded(root: Path) -> int:
    total = 0
    entries = 0
    if root.is_symlink() or not root.is_dir():
        return 0
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if name != ".git"]
        for name in files:
            entries += 1
            if entries > MAX_SIZE_SCAN_ENTRIES:
                return total
            try:
                info = os.lstat(os.path.join(current, name))
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
            except OSError:
                continue
    return total


class WorktreeManager:
    """Create, inspect, retain, and clean up per-child git worktrees.

    DB rows persist in ``delegation_worktrees`` when PostgreSQL is connected;
    the in-memory map keeps DB-less tests/CLI use working with the same API.
    """

    def __init__(
        self,
        *,
        runner: Callable[..., Any] | None = None,
        max_active: int | None = None,
        min_free_bytes: int | None = None,
        retain_dirty: bool | None = None,
        root_override: str | None = None,
    ) -> None:
        self._runner = runner or run_argv
        self._max_active = clamp_max_active(
            max_active if max_active is not None else config.get("worktree_max_active")
        )
        if min_free_bytes is None:
            try:
                min_free_bytes = int(config.get("worktree_min_free_mb") or 256) * 1024 * 1024
            except (TypeError, ValueError):
                min_free_bytes = DEFAULT_MIN_FREE_BYTES
        self._min_free_bytes = max(0, int(min_free_bytes))
        self._retain_dirty = bool(
            config.get("worktree_retain_dirty") if retain_dirty is None else retain_dirty
        )
        self._root_override = (
            root_override if root_override is not None else str(config.get("worktree_root") or "")
        )
        self._records: dict[str, dict[str, Any]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # ── runner helpers ───────────────────────────────────────────────────
    async def _git(
        self,
        cwd: Path,
        *args: str,
        hooks_dir: Path | None = None,
        timeout: float = COMMAND_TIMEOUT_SECONDS,
    ) -> CommandResult:
        argv = _git_argv(cwd, *args, hooks_dir=hooks_dir)
        env = portable_env()
        if hooks_dir is not None:
            env["GIT_HOOKS_DISABLED"] = "1"
        return await self._runner_argv(argv, cwd, env, timeout)

    async def _runner_argv(
        self, argv: list[str], cwd: Path, env: dict[str, str], timeout: float
    ) -> CommandResult:
        if self._runner is run_argv:
            return await run_argv(argv, cwd, timeout=timeout, env=env)
        result = self._runner(argv, cwd)
        if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
            result = await result
        if isinstance(result, CommandResult):
            return result
        if isinstance(result, tuple) and len(result) == 3:
            return CommandResult(int(result[0]), str(result[1]), str(result[2]))
        raise WorktreeError("worktree runner returned an unsupported result")

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    # ── record persistence ───────────────────────────────────────────────
    def _remember(self, record: dict[str, Any]) -> dict[str, Any]:
        self._records[str(record["id"])] = dict(record)
        return dict(record)

    async def _persist(self, record: dict[str, Any]) -> None:
        self._remember(record)
        if not db.connected:
            return
        try:
            await db.execute(
                """
                INSERT INTO delegation_worktrees
                    (id, session_id, parent_session_id, plan_task_id, label, repo_root,
                     worktree_root, worktree_path, branch, base_commit, status,
                     dirty_at_create, submodule_count, changed_files, diff_stat,
                     head_commit, ahead_commits, size_bytes, error, removed_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13,
                        $14::jsonb, $15, $16, $17, $18, $19, $20)
                ON CONFLICT (id) DO UPDATE SET
                    status = EXCLUDED.status,
                    changed_files = EXCLUDED.changed_files,
                    diff_stat = EXCLUDED.diff_stat,
                    head_commit = EXCLUDED.head_commit,
                    ahead_commits = EXCLUDED.ahead_commits,
                    size_bytes = EXCLUDED.size_bytes,
                    error = EXCLUDED.error,
                    removed_at = EXCLUDED.removed_at,
                    updated_at = now()
                """,
                uuid.UUID(str(record["id"])),
                record.get("session_id"),
                record.get("parent_session_id"),
                record.get("plan_task_id"),
                str(record.get("label") or ""),
                str(record["repo_root"]),
                str(record["worktree_root"]),
                str(record["worktree_path"]),
                str(record["branch"]),
                str(record.get("base_commit") or ""),
                str(record.get("status") or "creating"),
                bool(record.get("dirty_at_create")),
                int(record.get("submodule_count") or 0),
                json.dumps(record.get("changed_files") or []),
                str(record.get("diff_stat") or ""),
                str(record.get("head_commit") or ""),
                int(record.get("ahead_commits") or 0),
                int(record.get("size_bytes") or 0),
                str(record.get("error") or ""),
                record.get("removed_at"),
            )
        except Exception as error:
            record_failure("worktrees.persist", error)

    async def get_record(self, worktree_id: str) -> dict[str, Any] | None:
        key = str(worktree_id)
        if db.connected:
            try:
                row = await db.fetchrow(
                    "SELECT * FROM delegation_worktrees WHERE id::text = $1", key
                )
                if row is not None:
                    record = _row_to_record(row)
                    self._remember(record)
                    return record
            except Exception as error:
                record_failure("worktrees.get", error)
        found = self._records.get(key)
        return dict(found) if found else None

    async def active_records(self, repo_root: str | Path | None = None) -> list[dict[str, Any]]:
        records: dict[str, dict[str, Any]] = dict(self._records)
        if db.connected:
            try:
                if repo_root is None:
                    rows = await db.fetch(
                        "SELECT * FROM delegation_worktrees WHERE status = ANY($1::text[])",
                        list(_ACTIVE_STATUSES),
                    )
                else:
                    rows = await db.fetch(
                        """SELECT * FROM delegation_worktrees
                           WHERE repo_root = $2 AND status = ANY($1::text[])""",
                        list(_ACTIVE_STATUSES),
                        _canonical(repo_root),
                    )
                for row in rows:
                    record = _row_to_record(row)
                    records[str(record["id"])] = record
            except Exception as error:
                record_failure("worktrees.list", error)
        values = [record for record in records.values() if record.get("status") in _ACTIVE_STATUSES]
        if repo_root is not None:
            target = _canonical(repo_root)
            values = [record for record in values if _canonical(record["repo_root"]) == target]
        return values

    async def list_records(
        self, repo_root: str | Path | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        records: dict[str, dict[str, Any]] = dict(self._records)
        if db.connected:
            try:
                if repo_root is None:
                    rows = await db.fetch(
                        "SELECT * FROM delegation_worktrees ORDER BY created_at DESC LIMIT $1",
                        max(1, min(int(limit), 500)),
                    )
                else:
                    rows = await db.fetch(
                        """SELECT * FROM delegation_worktrees WHERE repo_root = $2
                           ORDER BY created_at DESC LIMIT $1""",
                        max(1, min(int(limit), 500)),
                        _canonical(repo_root),
                    )
                for row in rows:
                    record = _row_to_record(row)
                    records[str(record["id"])] = record
            except Exception as error:
                record_failure("worktrees.list", error)
        values = list(records.values())
        if repo_root is not None:
            target = _canonical(repo_root)
            values = [record for record in values if _canonical(record["repo_root"]) == target]
        values.sort(key=lambda record: str(record.get("created_at") or ""), reverse=True)
        return [dict(record) for record in values[: max(1, min(int(limit), 500))]]

    # ── detection ────────────────────────────────────────────────────────
    async def detect_repo(self, workspace: str | Path) -> RepoInfo | None:
        """Return repository facts for *workspace*, or None when not a git repo."""
        candidate = Path(workspace).expanduser()
        try:
            candidate = candidate.resolve()
        except OSError:
            return None
        if not candidate.is_dir():
            return None
        top = await self._git(candidate, "rev-parse", "--show-toplevel")
        if top.returncode != 0 or not top.stdout.strip():
            return None
        repo_root = Path(top.stdout.strip().splitlines()[0]).resolve()
        if not repo_root.is_dir():
            return None
        git_dir = await self._git(repo_root, "rev-parse", "--absolute-git-dir")
        common = await self._git(repo_root, "rev-parse", "--git-common-dir")
        head_res = await self._git(repo_root, "rev-parse", "--verify", "HEAD")
        head = head_res.stdout.strip() if head_res.returncode == 0 else ""
        status = await self._git(repo_root, "status", "--porcelain", "--untracked-files=no")
        if status.returncode != 0:
            raise WorktreeError(f"git status failed: {_safe_text(status.stderr)}")
        dirty = bool(status.stdout.strip())
        unmerged = await self._git(repo_root, "ls-files", "--unmerged")
        git_dir_path = git_dir.stdout.strip() or _read_git_dir(repo_root)
        in_progress = _in_progress_operation(git_dir_path)
        return RepoInfo(
            repo_root=repo_root,
            git_dir=git_dir_path,
            common_dir=common.stdout.strip() or git_dir_path,
            head=head,
            dirty=dirty,
            in_progress=in_progress,
            submodule_count=_count_submodules(repo_root),
            unmerged=bool(unmerged.stdout.strip()),
        )

    # ── creation ─────────────────────────────────────────────────────────
    async def create(
        self,
        *,
        repo_root: str | Path,
        label: str = "task",
        session_id: str | uuid.UUID,
        parent_session_id: str | uuid.UUID | None = None,
        plan_task_id: str | uuid.UUID | None = None,
        allow_dirty: bool = True,
        root: str | None = None,
    ) -> dict[str, Any]:
        """Create a worktree+branch for a child session; rollback on failure."""
        info = await self.detect_repo(repo_root)
        if info is None:
            raise WorktreeError("workspace is not a git repository")
        repo = info.repo_root
        canonical_repo = Path(_canonical(repo))
        if info.unmerged:
            raise WorktreeError("repository has unmerged paths; resolve conflicts first")
        if info.in_progress:
            raise WorktreeError(
                f"repository has an operation in progress ({info.in_progress}); finish it first"
            )
        if not info.head:
            raise WorktreeError("repository has no commits yet; create an initial commit first")
        if info.dirty and not allow_dirty:
            raise WorktreeError("repository working tree is dirty")
        worktree_root = resolve_worktree_root(
            canonical_repo, self._root_override if root is None else root
        )
        lock = self._lock(str(worktree_root))
        async with lock:
            self._ensure_root(worktree_root)
            active = await self.active_records(canonical_repo)
            try:
                free_bytes = int(shutil.disk_usage(worktree_root).free)
            except OSError as error:
                raise WorktreeError("could not inspect worktree root disk space") from error
            allowed, reason = bounds_decision(
                len(active), self._max_active, free_bytes, self._min_free_bytes
            )
            if not allowed:
                raise WorktreeError(reason)
            hooks_dir = worktree_root / ".machina-hooks"
            with contextlib.suppress(OSError):
                hooks_dir.mkdir(mode=0o700, exist_ok=True)
            slug = portable_component(label, max_len=32)
            chosen: tuple[str, str, Path, str] | None = None
            for attempt in range(6):
                nonce = secrets.token_hex(3 if attempt < 4 else 5)
                name = worktree_dir_name(label, session_id, nonce)
                branch = branch_name(label, session_id, nonce)
                candidate = worktree_root / name
                if not is_direct_child(worktree_root, candidate):
                    continue
                if candidate.exists() or candidate.is_symlink():
                    continue
                exists = await self._git(
                    canonical_repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"
                )
                if exists.returncode == 0:
                    continue
                if exists.returncode not in (0, 1):
                    raise WorktreeError(f"git show-ref failed: {_safe_text(exists.stderr)}")
                chosen = (name, branch, candidate, nonce)
                break
            if chosen is None:
                raise WorktreeError("could not allocate a collision-free worktree name")
            name, branch, candidate, _nonce = chosen
            record_id = uuid.uuid4()
            record: dict[str, Any] = {
                "id": str(record_id),
                "session_id": str(session_id),
                "parent_session_id": str(parent_session_id) if parent_session_id else None,
                "plan_task_id": str(plan_task_id) if plan_task_id else None,
                "label": slug,
                "repo_root": str(canonical_repo),
                "worktree_root": str(worktree_root),
                "worktree_path": str(candidate),
                "branch": branch,
                "base_commit": info.head,
                "status": "creating",
                "dirty_at_create": info.dirty,
                "submodule_count": info.submodule_count,
                "changed_files": [],
                "diff_stat": "",
                "head_commit": info.head,
                "ahead_commits": 0,
                "size_bytes": 0,
                "error": "",
                "removed_at": None,
            }
            try:
                await self._persist(record)
                add = await self._git(
                    canonical_repo,
                    "worktree",
                    "add",
                    "-b",
                    branch,
                    str(candidate),
                    "HEAD",
                    hooks_dir=hooks_dir,
                )
                if add.returncode != 0:
                    raise WorktreeError(f"git worktree add failed: {_safe_text(add.stderr)}")
                if candidate.is_symlink() or not candidate.is_dir():
                    raise WorktreeError("git worktree add produced an unsafe directory")
                if not is_direct_child(worktree_root, candidate):
                    raise WorktreeError("worktree path escaped the configured root")
                head = await self._git(candidate, "rev-parse", "HEAD")
                record["base_commit"] = info.head
                record["head_commit"] = head.stdout.strip() if head.returncode == 0 else info.head
                record["status"] = "active"
                record["size_bytes"] = _directory_size_bounded(candidate)
                await self._persist(record)
                return dict(record)
            except Exception as error:
                await self._rollback_failed_create(
                    record, canonical_repo, candidate, branch, hooks_dir, error
                )
                if isinstance(error, WorktreeError):
                    raise
                raise WorktreeError(
                    f"worktree creation failed: {_safe_text(str(error))}"
                ) from error

    def _ensure_root(self, worktree_root: Path) -> None:
        if worktree_root.is_symlink():
            raise WorktreeError("worktree root must not be a symlink")
        if worktree_root.exists():
            if not worktree_root.is_dir():
                raise WorktreeError("worktree root exists and is not a directory")
            return
        try:
            worktree_root.parent.mkdir(parents=True, exist_ok=True)
            worktree_root.mkdir(mode=0o700, exist_ok=False)
        except FileExistsError:
            if worktree_root.is_symlink() or not worktree_root.is_dir():
                raise WorktreeError("worktree root is not a safe directory") from None
        except OSError as error:
            raise WorktreeError("could not create worktree root") from error
        if worktree_root.is_symlink() or not worktree_root.is_dir():
            raise WorktreeError("worktree root is not a safe directory")

    async def _rollback_failed_create(
        self,
        record: dict[str, Any],
        repo: Path,
        candidate: Path,
        branch: str,
        hooks_dir: Path,
        error: BaseException,
    ) -> None:
        try:
            await self._remove_worktree(repo, candidate, hooks_dir)
            if branch.startswith(WORKTREE_BRANCH_PREFIX) and is_valid_branch(branch):
                await self._git(repo, "branch", "-D", branch, hooks_dir=hooks_dir)
        except Exception as cleanup_error:
            record_failure("worktrees.rollback", cleanup_error)
        record["status"] = "failed"
        record["error"] = _safe_text(str(error))
        record["worktree_path"] = ""
        record["removed_at"] = _now()
        self._records[str(record["id"])] = dict(record)
        if db.connected:
            try:
                await db.execute(
                    """UPDATE delegation_worktrees
                       SET status = 'failed', error = $2, worktree_path = $1,
                           removed_at = now(), updated_at = now()
                       WHERE id = $3""",
                    f"removed:{record['id']}",
                    record["error"],
                    uuid.UUID(str(record["id"])),
                )
            except Exception as persist_error:
                record_failure("worktrees.rollback_persist", persist_error)

    async def _remove_worktree(self, repo: Path, path: Path, hooks_dir: Path | None) -> None:
        if not path.exists() and not path.is_symlink():
            await self._git(repo, "worktree", "prune", hooks_dir=hooks_dir)
            return
        if path.is_symlink():
            # A symlink replacement is never followed or recursively deleted.
            path.unlink(missing_ok=True)
            await self._git(repo, "worktree", "prune", hooks_dir=hooks_dir)
            return
        removed = await self._git(
            repo, "worktree", "remove", "--force", str(path), hooks_dir=hooks_dir
        )
        if removed.returncode != 0 and path.exists() and not path.is_symlink():
            # Only remove a plain directory that is a direct child of our root.
            root = path.parent
            if path.is_dir() and is_direct_child(root, path):
                shutil.rmtree(path, ignore_errors=True)
        await self._git(repo, "worktree", "prune", hooks_dir=hooks_dir)

    # ── inspection and cleanup ───────────────────────────────────────────
    async def inspect(self, record: dict[str, Any]) -> dict[str, Any]:
        """Read real git state of a worktree (bounded; no shell)."""
        path = Path(str(record.get("worktree_path") or ""))
        base = str(record.get("base_commit") or "")
        result = {
            "dirty": False,
            "changedFiles": [],
            "aheadCommits": 0,
            "behindCommits": 0,
            "headCommit": str(record.get("head_commit") or ""),
            "diffStat": str(record.get("diff_stat") or ""),
            "unmerged": False,
        }
        if not record.get("worktree_path") or not path.is_dir() or path.is_symlink():
            return result
        status = await self._git(path, "status", "--porcelain", "--untracked-files=all")
        if status.returncode == 0:
            result["dirty"] = bool(status.stdout.strip())
            result["changedFiles"] = classify_status_lines(status.stdout)
            for line in status.stdout.splitlines():
                if len(line) >= 2 and (line[0] in "UUDD" or line[1] in "UUDD") and line[0] != "?":
                    if line[:2] in ("UU", "AA", "DD", "AU", "UA", "DU", "UD"):
                        result["unmerged"] = True
        head = await self._git(path, "rev-parse", "HEAD")
        if head.returncode == 0 and head.stdout.strip():
            result["headCommit"] = head.stdout.strip()
        if base and result["headCommit"] and base != result["headCommit"]:
            ahead = await self._git(path, "rev-list", "--count", f"{base}..HEAD")
            if ahead.returncode == 0:
                with contextlib.suppress(ValueError):
                    result["aheadCommits"] = max(0, int(ahead.stdout.strip() or "0"))
            stat = await self._git(path, "diff", "--stat", f"{base}..HEAD")
            if stat.returncode == 0:
                result["diffStat"] = stat.stdout.strip()[-4000:]
        for base_ref in ("main", "master"):
            exists = await self._git(
                Path(str(record.get("repo_root") or path)),
                "rev-parse",
                "--verify",
                f"refs/heads/{base_ref}",
            )
            if exists.returncode == 0:
                behind = await self._git(path, "rev-list", "--count", f"HEAD..{base_ref}")
                if behind.returncode == 0:
                    with contextlib.suppress(ValueError):
                        result["behindCommits"] = max(0, int(behind.stdout.strip() or "0"))
                break
        return result

    async def cleanup(
        self,
        worktree_id: str,
        *,
        force_discard: bool = False,
        reason: str = "",
    ) -> dict[str, Any]:
        """Retain work with changes or remove a clean/rolled-back worktree."""
        record = await self.get_record(worktree_id)
        if record is None:
            raise WorktreeError("worktree not found")
        if record.get("status") == "removed":
            return record
        hooks_dir = Path(str(record.get("worktree_root") or "")) / ".machina-hooks"
        repo = Path(str(record.get("repo_root") or ""))
        path = Path(str(record.get("worktree_path") or ""))
        root = Path(str(record.get("worktree_root") or ""))
        status_info = await self.inspect(record)
        dirty = bool(status_info["dirty"])
        ahead = int(status_info["aheadCommits"])
        decision = cleanup_decision(
            str(record.get("status") or "active"),
            dirty,
            ahead,
            retain_dirty=self._retain_dirty,
            force_discard=force_discard,
        )
        record.update(
            {
                "changed_files": status_info["changedFiles"],
                "diff_stat": status_info["diffStat"],
                "head_commit": status_info["headCommit"],
                "ahead_commits": ahead,
            }
        )
        if decision == "noop":
            await self._persist(record)
            return dict(record)
        if decision == "retain":
            record["status"] = "retained"
            if record.get("worktree_path") and path.is_dir() and not path.is_symlink():
                record["size_bytes"] = _directory_size_bounded(path)
            await self._persist(record)
            return dict(record)
        # remove
        if path.is_symlink():
            # Never follow a symlink that replaced the worktree directory:
            # unlink only the link itself and prune git metadata.
            path.unlink(missing_ok=True)
            await self._git(repo, "worktree", "prune", hooks_dir=hooks_dir)
        elif path.exists():
            if not record.get("worktree_path") or not is_direct_child(root, path):
                record["error"] = "refused cleanup outside the configured worktree root"
                await self._persist(record)
                raise WorktreeError(record["error"])
            await self._remove_worktree(repo, path, hooks_dir)
        else:
            await self._git(repo, "worktree", "prune", hooks_dir=hooks_dir)
        branch = str(record.get("branch") or "")
        keep_branch = ahead > 0 and not force_discard
        if (
            branch.startswith(WORKTREE_BRANCH_PREFIX)
            and is_valid_branch(branch)
            and not keep_branch
        ):
            await self._git(repo, "branch", "-D", branch, hooks_dir=hooks_dir)
        record["status"] = "removed"
        record["worktree_path"] = ""
        record["removed_at"] = _now()
        record["error"] = _safe_text(reason, 200) if reason else str(record.get("error") or "")
        await self._persist(record)
        return dict(record)

    async def mark_merged(self, worktree_id: str) -> dict[str, Any]:
        record = await self.get_record(worktree_id)
        if record is None:
            raise WorktreeError("worktree not found")
        record["status"] = "merged"
        await self._persist(record)
        return record

    async def sweep_stale(self, *, max_records: int = 50) -> list[dict[str, Any]]:
        """Clean up ``creating``/``failed`` rows left behind by a dead process."""
        records = await self.list_records(limit=max_records)
        cleaned: list[dict[str, Any]] = []
        for record in records:
            if record.get("status") not in ("creating", "failed"):
                continue
            path = str(record.get("worktree_path") or "")
            if not path:
                continue
            root = str(record.get("worktree_root") or "")
            if not path_within(root, path):
                continue
            try:
                await self.cleanup(str(record["id"]), force_discard=True, reason="stale sweep")
                cleaned.append({"id": str(record["id"]), "status": "removed"})
            except Exception as error:
                record_failure("worktrees.sweep", error)
        return cleaned


def _now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def _row_to_record(row: Any) -> dict[str, Any]:
    def get(name: str, default: Any = None) -> Any:
        try:
            value = row[name]
        except Exception:
            return default
        return default if value is None else value

    changed = get("changed_files", [])
    if isinstance(changed, str):
        try:
            changed = json.loads(changed)
        except (TypeError, ValueError):
            changed = []
    if not isinstance(changed, list):
        changed = []
    return {
        "id": str(get("id", "")),
        "session_id": str(get("session_id", "")) if get("session_id") else None,
        "parent_session_id": (
            str(get("parent_session_id", "")) if get("parent_session_id") else None
        ),
        "plan_task_id": str(get("plan_task_id", "")) if get("plan_task_id") else None,
        "label": str(get("label", "")),
        "repo_root": str(get("repo_root", "")),
        "worktree_root": str(get("worktree_root", "")),
        "worktree_path": str(get("worktree_path", "")),
        "branch": str(get("branch", "")),
        "base_commit": str(get("base_commit", "")),
        "status": str(get("status", "active")),
        "dirty_at_create": bool(get("dirty_at_create", False)),
        "submodule_count": int(get("submodule_count", 0) or 0),
        "changed_files": changed,
        "diff_stat": str(get("diff_stat", "")),
        "head_commit": str(get("head_commit", "")),
        "ahead_commits": int(get("ahead_commits", 0) or 0),
        "size_bytes": int(get("size_bytes", 0) or 0),
        "error": str(get("error", "")),
        "created_at": get("created_at"),
        "removed_at": get("removed_at"),
    }


def worktree_public(record: dict[str, Any] | None) -> dict[str, Any] | None:
    """JSON-safe view of a worktree record for RPC/results/team context."""
    if not record:
        return None
    created = record.get("created_at")
    return {
        "id": str(record.get("id") or ""),
        "sessionId": record.get("session_id"),
        "parentSessionId": record.get("parent_session_id"),
        "label": str(record.get("label") or ""),
        "repoRoot": str(record.get("repo_root") or ""),
        "worktreeRoot": str(record.get("worktree_root") or ""),
        "path": str(record.get("worktree_path") or ""),
        "branch": str(record.get("branch") or ""),
        "baseCommit": str(record.get("base_commit") or ""),
        "headCommit": str(record.get("head_commit") or ""),
        "status": str(record.get("status") or ""),
        "dirtyAtCreate": bool(record.get("dirty_at_create")),
        "submoduleCount": int(record.get("submodule_count") or 0),
        "changedFiles": list(record.get("changed_files") or []),
        "aheadCommits": int(record.get("ahead_commits") or 0),
        "behindCommits": int(record.get("behind_commits") or 0),
        "diffStat": str(record.get("diff_stat") or ""),
        "sizeBytes": int(record.get("size_bytes") or 0),
        "error": str(record.get("error") or ""),
        "createdAt": created.isoformat() if hasattr(created, "isoformat") else created,
    }


worktree_manager = WorktreeManager()
