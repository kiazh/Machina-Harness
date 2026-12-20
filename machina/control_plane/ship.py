"""Governed ship flow: branch diff, checks, rule review, commit, push, and PR.

Shipping is a two-step, operator-confirmed action:

1. ``plan()`` reads the current workspace/branch (read-only git commands),
   computes the bounded diff, deterministic rule-review findings, check specs,
   OpenSpec change evidence, and a digest over every action-relevant fact.
2. ``execute()`` requires ``confirm=true`` *and* the matching digest, recomputes
   the plan and refuses if the repository changed, then runs checks, commits
   with ``git commit --no-verify`` (repository hooks disabled), optionally
   pushes the feature branch, and opens a draft PR through fixed ``gh`` argv.

No step ever invokes a shell: every external command is an argv list executed
without ``shell=True``; shell interpreters are rejected as check commands.
Failure before commit leaves the workspace untouched (staging is reset); a
failed check stops before any commit/push/PR.  External authority (git/gh
credentials, network) remains the operator's; Machina reports the exact step
that failed rather than assuming an effect succeeded.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from machina.control_plane.worktrees import (
    CommandResult,
    WorktreeManager,
    _git_argv,
    _safe_text,
    is_valid_branch,
    portable_env,
    run_argv,
    worktree_manager,
)
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

logger = logging.getLogger(__name__)

MAX_TITLE_CHARS = 240
MAX_BODY_CHARS = 60_000
MAX_CHECKS = 16
MAX_CHECK_ARGV = 64
MAX_CHANGED_FILES = 500
MAX_DIFF_BYTES = 512 * 1024
CHECK_TIMEOUT_SECONDS = 300.0
GIT_TIMEOUT_SECONDS = 90.0
PUSH_TIMEOUT_SECONDS = 180.0
DEFAULT_BRANCHES = ("main", "master")
_SHELL_INTERPRETERS = frozenset(
    {
        "sh",
        "bash",
        "zsh",
        "fish",
        "dash",
        "ksh",
        "csh",
        "tcsh",
        "ash",
        "busybox",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "wsl",
        "wsl.exe",
        "env",
        "xargs",
    }
)
_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_PR_URL_RE = re.compile(r"https://github\.com/[^\s]+/pull/[1-9][0-9]*")
_CHECK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/-]{0,63}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


class ShipError(ValueError):
    """A ship request was refused (validation, stale digest, or conflict)."""


# ─── Pure kernels (Lean-modeled) ────────────────────────────────────────────


def default_branch_name(branch: str) -> bool:
    """True for a protected default branch that cannot be a ship head."""
    return str(branch or "").strip().lower() in DEFAULT_BRANCHES


def valid_head_branch(branch: str) -> bool:
    """A ship head must be a valid, non-default, non-detached feature branch."""
    name = str(branch or "")
    if not name or name == "HEAD" or default_branch_name(name):
        return False
    return is_valid_branch(name)


def check_command_allowed(argv: list[str]) -> bool:
    """Reject shell interpreters and malformed argv for ship checks."""
    if not isinstance(argv, list) or not argv or len(argv) > MAX_CHECK_ARGV:
        return False
    if any(not isinstance(part, str) or not part or len(part) > 4000 for part in argv):
        return False
    if any("\x00" in part or "\n" in part for part in argv):
        return False
    executable = os.path.basename(argv[0].strip()).lower()
    if executable in _SHELL_INTERPRETERS:
        return False
    return bool(executable) and executable not in {"", ".", ".."}


def normalize_check_specs(value: Any) -> list[dict[str, Any]]:
    """Validate/normalize operator-supplied check argv lists (bounded)."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_CHECKS:
        raise ShipError(f"checks must be a list of at most {MAX_CHECKS} command specs")
    checks: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if isinstance(item, dict):
            name = str(item.get("name") or f"check-{index + 1}").strip()
            argv = item.get("argv")
        else:
            name = f"check-{index + 1}"
            argv = item
        if not _CHECK_NAME_RE.fullmatch(name):
            raise ShipError("check name must be a short slug")
        if not isinstance(argv, list) or not check_command_allowed(argv):
            raise ShipError(
                "each check must be a non-empty argv list of strings; "
                "shell interpreters are not allowed"
            )
        checks.append({"name": name, "argv": [str(part) for part in argv]})
    return checks


def normalize_repo_slug(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    slug = str(value).strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ShipError("repo must be owner/name")
    return slug


def normalize_ship_inputs(
    *,
    title: str,
    body: str,
    base_branch: str | None,
    checks: Any,
    commit: bool,
    push: bool,
    pr: bool,
    repo: str | None,
    draft: bool,
) -> dict[str, Any]:
    """Validate and bound every operator-supplied ship parameter."""
    clean_title = " ".join(str(title or "").replace("\x00", "").split()).strip()
    if len(clean_title) > MAX_TITLE_CHARS:
        clean_title = clean_title[:MAX_TITLE_CHARS]
    clean_body = str(body or "").replace("\x00", "")
    if len(clean_body) > MAX_BODY_CHARS:
        raise ShipError(f"body must be at most {MAX_BODY_CHARS} characters")
    clean_base = str(base_branch or "").strip()
    if clean_base and not _BRANCH_RE.fullmatch(clean_base):
        raise ShipError("baseBranch is not a valid branch name")
    for flag_name, flag in (("commit", commit), ("push", push), ("pr", pr), ("draft", draft)):
        if not isinstance(flag, bool):
            raise ShipError(f"{flag_name} must be a boolean")
    if pr and not (commit or push):
        raise ShipError("pr requires commit or push so the branch has shippable work")
    return {
        "title": clean_title,
        "body": clean_body,
        "baseBranch": clean_base,
        "checks": normalize_check_specs(checks),
        "actions": {"commit": commit, "push": push, "pr": pr, "draft": draft},
        "repo": normalize_repo_slug(repo),
    }


def ship_digest(plan: dict[str, Any]) -> str:
    """Stable SHA-256 over every action-relevant field of a ship plan."""
    binding = {
        "workspaceRoot": plan.get("workspaceRoot"),
        "repoRoot": plan.get("repoRoot"),
        "worktreeId": plan.get("worktreeId"),
        "sessionId": plan.get("sessionId"),
        "branch": plan.get("branch"),
        "baseBranch": plan.get("baseBranch"),
        "baseCommit": plan.get("baseCommit"),
        "headCommit": plan.get("headCommit"),
        "dirty": bool(plan.get("dirty")),
        "unmerged": bool(plan.get("unmerged")),
        "changedFiles": list(plan.get("changedFiles") or []),
        "diffDigest": plan.get("diffDigest"),
        "commitsAhead": int(plan.get("commitsAhead") or 0),
        "checks": list(plan.get("checks") or []),
        "actions": dict(plan.get("actions") or {}),
        "title": plan.get("title"),
        "body": plan.get("body"),
        "repo": plan.get("repo"),
        "changeId": plan.get("changeId"),
        "taskId": plan.get("taskId"),
    }
    encoded = json.dumps(binding, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def execute_gate(
    *,
    stored_digest: str,
    provided_digest: str,
    current_digest: str,
    confirm: bool,
    status: str,
    blockers: list[str],
) -> tuple[bool, str]:
    """Decide whether execute may run (explicit confirm + exact digest + no blockers)."""
    if not confirm:
        return False, "explicit confirmation required (confirm=true)"
    if status != "planned":
        return False, f"ship run is {status}, not planned"
    if not provided_digest or provided_digest != stored_digest:
        return False, "confirmation digest does not match the planned ship"
    if current_digest != stored_digest:
        return False, "ship plan is stale; the repository or inputs changed — create a new plan"
    if blockers:
        return False, "; ".join(blockers[:3])
    return True, ""


def ship_next_status(step_results: list[dict[str, Any]]) -> str:
    """Derive the terminal ship status from ordered step outcomes."""
    for step in step_results:
        if step.get("status") == "failed":
            return "failed"
    completed = [str(step.get("name") or "") for step in step_results if step.get("status") == "ok"]
    if "pr" in completed:
        return "pr_opened"
    if "push" in completed:
        return "pushed"
    if "commit" in completed:
        return "committed"
    return "planned"


def redact_ship_result_text(text: str, limit: int = 800) -> str:
    return _safe_text(text, limit)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── Runtime service ────────────────────────────────────────────────────────


class ShipService:
    """Plan, confirm, execute, inspect, and abort governed ship runs."""

    def __init__(
        self,
        *,
        runner: Callable[..., Any] | None = None,
        worktrees: WorktreeManager | None = None,
        persist: bool = True,
    ) -> None:
        self._runner = runner
        self._worktrees = worktrees or worktree_manager
        self._persist_enabled = persist
        self._memory: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def _run(self, argv: list[str], cwd: Path, *, timeout: float) -> CommandResult:
        if self._runner is not None:
            result = self._runner(argv, cwd)
            if asyncio.iscoroutine(result) or hasattr(result, "__await__"):
                result = await result
            if isinstance(result, CommandResult):
                return result
            if isinstance(result, tuple) and len(result) == 3:
                return CommandResult(int(result[0]), str(result[1]), str(result[2]))
            raise ShipError("ship runner returned an unsupported result")
        return await run_argv(argv, cwd, timeout=timeout, env=portable_env())

    async def _git(
        self,
        cwd: Path,
        *args: str,
        hooks_dir: Path | None = None,
        timeout: float = GIT_TIMEOUT_SECONDS,
    ) -> CommandResult:
        argv = _git_argv(cwd, *args, hooks_dir=hooks_dir)
        return await self._run(argv, cwd, timeout=timeout)

    # ── persistence ──────────────────────────────────────────────────────
    async def _save(self, row: dict[str, Any]) -> dict[str, Any]:
        self._memory[str(row["id"])] = dict(row)
        if not self._persist_enabled or not db.connected:
            return dict(row)
        completed = row.get("completedAt") or row.get("completed_at")
        try:
            await db.execute(
                """
                INSERT INTO ship_runs
                    (id, session_id, worktree_id, workspace_root, repo_root, branch,
                     base_branch, base_commit, status, digest, title, plan, result,
                     actor_principal, error, completed_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::jsonb,
                        $13::jsonb, $14, $15, $16)
                ON CONFLICT (id) DO UPDATE SET
                    status = EXCLUDED.status,
                    digest = EXCLUDED.digest,
                    title = EXCLUDED.title,
                    plan = EXCLUDED.plan,
                    result = EXCLUDED.result,
                    error = EXCLUDED.error,
                    completed_at = EXCLUDED.completed_at,
                    updated_at = now()
                """,
                uuid.UUID(str(row["id"])),
                uuid.UUID(str(row["sessionId"])) if row.get("sessionId") else None,
                uuid.UUID(str(row["worktreeId"])) if row.get("worktreeId") else None,
                str(row.get("workspaceRoot") or ""),
                str(row.get("repoRoot") or ""),
                str(row.get("branch") or ""),
                str(row.get("baseBranch") or ""),
                str(row.get("baseCommit") or ""),
                str(row.get("status") or "planned"),
                str(row.get("digest") or ""),
                str(row.get("title") or ""),
                json.dumps(row.get("plan") or {}),
                json.dumps(row.get("result") or {}),
                str(row.get("actorPrincipal") or ""),
                str(row.get("error") or ""),
                completed,
            )
        except Exception as error:
            record_failure("ship.persist", error)
        return dict(row)

    async def get(self, ship_id: str) -> dict[str, Any] | None:
        key = str(ship_id)
        if db.connected and self._persist_enabled:
            try:
                row = await db.fetchrow("SELECT * FROM ship_runs WHERE id::text = $1", key)
                if row is not None:
                    return _row_to_ship(row)
            except Exception as error:
                record_failure("ship.get", error)
        found = self._memory.get(key)
        return dict(found) if found else None

    async def list(self, *, session_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        rows_by_id: dict[str, dict[str, Any]] = dict(self._memory)
        if db.connected and self._persist_enabled:
            try:
                bounded = max(1, min(int(limit), 200))
                if session_id:
                    rows = await db.fetch(
                        "SELECT * FROM ship_runs WHERE session_id::text = $1 "
                        "ORDER BY created_at DESC LIMIT $2",
                        str(session_id),
                        bounded,
                    )
                else:
                    rows = await db.fetch(
                        "SELECT * FROM ship_runs ORDER BY created_at DESC LIMIT $1", bounded
                    )
                for row in rows:
                    item = _row_to_ship(row)
                    rows_by_id[str(item["id"])] = item
            except Exception as error:
                record_failure("ship.list", error)
        values = list(rows_by_id.values())
        if session_id:
            values = [
                item for item in values if str(item.get("sessionId") or "") == str(session_id)
            ]
        values.sort(key=lambda item: str(item.get("createdAt") or ""), reverse=True)
        return values[: max(1, min(int(limit), 200))]

    # ── planning ─────────────────────────────────────────────────────────
    async def _resolve_repo(self, workspace: Path) -> tuple[Path, Path]:
        workspace = Path(str(workspace)).expanduser()
        try:
            workspace = workspace.resolve()
        except OSError as error:
            raise ShipError("workspace is unavailable") from error
        if not workspace.is_dir():
            raise ShipError("workspace is not a directory")
        info = await self._worktrees.detect_repo(workspace)
        if info is None:
            raise ShipError("workspace is not a git repository")
        return info.repo_root, workspace

    async def _review_diff(self, workspace: Path, base_commit: str) -> dict[str, Any]:
        """Deterministic rules review over the bounded working-tree diff."""
        from machina.workspace import reviews

        diff = await self._git(workspace, "diff", "--no-color", base_commit)
        text = diff.stdout if diff.returncode == 0 else ""
        status = await self._git(workspace, "status", "--porcelain", "--untracked-files=all")
        if status.returncode == 0:
            for line in status.stdout.splitlines():
                if not line.startswith("?? "):
                    continue
                relative = line[3:].strip().strip('"')
                if not relative or relative.startswith("/") or ".." in Path(relative).parts:
                    continue
                target = workspace / relative
                try:
                    if target.is_symlink() or not target.is_file():
                        continue
                    payload = target.read_bytes()[: 64 * 1024].decode("utf-8", "replace")
                except OSError:
                    continue
                synthetic = [f"diff --git a/{relative} b/{relative}", f"+++ b/{relative}"]
                synthetic.extend("+" + added for added in payload.splitlines()[:2000])
                text += "\n" + "\n".join(synthetic) + "\n"
        truncated = len(text.encode("utf-8", "replace")) > MAX_DIFF_BYTES
        if truncated:
            text = text.encode("utf-8", "replace")[:MAX_DIFF_BYTES].decode("utf-8", "ignore")
        files = [{"path": "diff", "text": text}] if text else []
        findings = reviews.findings_from_files(files) if files else []
        if truncated:
            findings.append(
                {
                    "rule": "diff-truncated",
                    "severity": "info",
                    "title": "Ship review covered a truncated diff",
                    "path": "",
                    "line": 0,
                    "fingerprint": "ship-diff-truncated",
                }
            )
        counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
        for finding in findings:
            severity = str(finding.get("severity") or "info")
            counts[severity] = counts.get(severity, 0) + 1
        return {
            "engine": "rules",
            "findings": findings[:40],
            "counts": counts,
            "total": len(findings),
            "truncated": truncated,
        }

    @staticmethod
    def _discover_openspec_changes(workspace: Path) -> list[dict[str, Any]]:
        changes_dir = workspace / "openspec" / "changes"
        found: list[dict[str, Any]] = []
        if not changes_dir.is_dir():
            return found
        try:
            entries = sorted(changes_dir.iterdir(), key=lambda item: item.name)[:20]
        except OSError:
            return found
        for entry in entries:
            if not entry.is_dir() or entry.name == "archive":
                continue
            task_file = entry / "tasks.md"
            if task_file.is_file():
                found.append({"changeId": entry.name, "hasTasks": True})
        return found

    async def plan(
        self,
        workspace: str | Path,
        *,
        base_branch: str | None = None,
        title: str = "",
        body: str = "",
        checks: Any = None,
        commit: bool = True,
        push: bool = False,
        pr: bool = False,
        draft: bool = True,
        repo: str | None = None,
        session_id: str | None = None,
        worktree_id: str | None = None,
        change_id: str | None = None,
        task_id: str | None = None,
        actor: str = "",
        persist: bool = True,
    ) -> dict[str, Any]:
        inputs = normalize_ship_inputs(
            title=title,
            body=body,
            base_branch=base_branch,
            checks=checks,
            commit=commit,
            push=push,
            pr=pr,
            repo=repo,
            draft=draft,
        )
        worktree_record: dict[str, Any] | None = None
        if worktree_id:
            worktree_record = await self._worktrees.get_record(worktree_id)
            if worktree_record is None:
                raise ShipError("worktree not found")
            if worktree_record.get("status") not in ("active", "retained", "merged"):
                raise ShipError(f"worktree is {worktree_record.get('status')}, not shippable")
            wt_path = str(worktree_record.get("worktree_path") or "")
            if not wt_path:
                raise ShipError("worktree has been removed")
            workspace = wt_path
        repo_root, ws = await self._resolve_repo(Path(workspace))
        branch_res = await self._git(ws, "rev-parse", "--abbrev-ref", "HEAD")
        branch = branch_res.stdout.strip() if branch_res.returncode == 0 else ""
        blockers: list[str] = []
        if not valid_head_branch(branch):
            if branch == "HEAD" or not branch:
                blockers.append("detached HEAD; checkout a feature branch before shipping")
            elif default_branch_name(branch):
                blockers.append(f"refusing to ship from default branch {branch!r}")
            else:
                blockers.append("current branch name is not a valid ship branch")
        base = inputs["baseBranch"]
        if not base:
            for candidate in DEFAULT_BRANCHES:
                check = await self._git(
                    repo_root, "rev-parse", "--verify", f"refs/heads/{candidate}"
                )
                if check.returncode == 0:
                    base = candidate
                    break
        if base and not _BRANCH_RE.fullmatch(base):
            raise ShipError("baseBranch is not a valid branch name")
        base_commit = ""
        if base:
            verify_base = await self._git(repo_root, "rev-parse", "--verify", f"refs/heads/{base}")
            if verify_base.returncode != 0:
                raise ShipError(f"base branch {base!r} does not exist")
            merge_base = await self._git(repo_root, "merge-base", base, "HEAD")
            if merge_base.returncode != 0 or not merge_base.stdout.strip():
                raise ShipError(f"no common ancestor between {base!r} and {branch or 'HEAD'}")
            base_commit = merge_base.stdout.strip()
        head_res = await self._git(ws, "rev-parse", "HEAD")
        head_commit = head_res.stdout.strip() if head_res.returncode == 0 else ""
        if not base_commit:
            base_commit = head_commit or str(worktree_record.get("base_commit") or "")
        status = await self._git(ws, "status", "--porcelain", "--untracked-files=all")
        status_text = status.stdout if status.returncode == 0 else ""
        dirty = bool(status_text.strip())
        unmerged = False
        for line in status_text.splitlines():
            if (
                len(line) >= 2
                and line[0] != "?"
                and line[:2]
                in {
                    "UU",
                    "AA",
                    "DD",
                    "AU",
                    "UA",
                    "DU",
                    "UD",
                }
            ):
                unmerged = True
        if unmerged:
            blockers.append("merge conflicts present; resolve unmerged paths first")
        commits_ahead = 0
        if base_commit and head_commit:
            count_res = await self._git(ws, "rev-list", "--count", f"{base_commit}..HEAD")
            if count_res.returncode == 0:
                with contextlib.suppress(ValueError):
                    commits_ahead = max(0, int(count_res.stdout.strip() or "0"))
        diff_stat = ""
        if base_commit:
            stat = await self._git(ws, "diff", "--stat", "--no-color", base_commit)
            diff_stat = stat.stdout.strip()[-4000:] if stat.returncode == 0 else ""
        changed = await self._git(ws, "diff", "--name-only", "--no-color", base_commit)
        changed_files = [
            line.strip()[:500]
            for line in changed.stdout.splitlines()
            if line.strip() and changed.returncode == 0
        ][:MAX_CHANGED_FILES]
        # Include untracked files not in `git diff`.
        if status.returncode == 0:
            for line in status_text.splitlines():
                if line.startswith("?? "):
                    path = line[3:].strip().strip('"')[:500]
                    if path and path not in changed_files:
                        changed_files.append(path)
        changed_files = sorted(set(changed_files))[:MAX_CHANGED_FILES]
        diff_res = await self._git(ws, "diff", "--no-color", base_commit)
        diff_digest = hashlib.sha256(
            (diff_res.stdout if diff_res.returncode == 0 else "").encode("utf-8", "replace")
        ).hexdigest()
        if dirty:
            untracked = [
                line[3:].strip().strip('"')
                for line in status_text.splitlines()
                if line.startswith("?? ") and line[3:].strip()
            ]
            extra = hashlib.sha256()
            for relative in sorted(untracked)[:200]:
                extra.update(relative.encode("utf-8", "replace"))
                target = ws / relative
                try:
                    if target.is_file() and not target.is_symlink():
                        with target.open("rb") as stream:
                            extra.update(stream.read(1024 * 1024))
                except OSError:
                    continue
            diff_digest = hashlib.sha256(
                (diff_digest + ":" + extra.hexdigest()).encode("utf-8")
            ).hexdigest()
        review = (
            await self._review_diff(ws, base_commit)
            if base_commit
            else {
                "engine": "rules",
                "findings": [],
                "counts": {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0},
                "total": 0,
                "truncated": False,
            }
        )
        actions = inputs["actions"]
        if actions["pr"] and not inputs["title"]:
            blockers.append("a PR title is required")
        if actions["pr"] and not inputs["body"]:
            blockers.append("a PR body is required")
        if actions["pr"] and not actions["push"]:
            blockers.append("opening a PR requires push=true")
        if actions["push"] and not actions["commit"] and commits_ahead == 0:
            blockers.append("nothing to push: no commits ahead and commit=false")
        if actions["commit"] and not dirty and commits_ahead == 0:
            blockers.append("nothing to ship: working tree is clean and no commits are ahead")
        if actions["push"] and not inputs["title"]:
            # Push itself needs no title; only PR does.
            pass
        plan: dict[str, Any] = {
            "workspaceRoot": str(ws),
            "repoRoot": str(repo_root),
            "worktreeId": worktree_id,
            "sessionId": session_id,
            "branch": branch,
            "baseBranch": base,
            "baseCommit": base_commit,
            "headCommit": head_commit,
            "dirty": dirty,
            "unmerged": unmerged,
            "changedFiles": changed_files,
            "diffStat": diff_stat,
            "diffDigest": diff_digest,
            "commitsAhead": commits_ahead,
            "review": review,
            "checks": inputs["checks"],
            "actions": actions,
            "title": inputs["title"],
            "body": inputs["body"],
            "repo": inputs["repo"],
            "changeId": str(change_id or "")[:80] or None,
            "taskId": str(task_id or "")[:64] or None,
            "openSpecChanges": self._discover_openspec_changes(ws),
            "blockers": blockers,
            "generatedAt": _now(),
        }
        plan["digest"] = ship_digest(plan)
        ship_id = uuid.uuid4().hex
        row = {
            "id": ship_id,
            "sessionId": session_id,
            "worktreeId": worktree_id,
            "workspaceRoot": str(ws),
            "repoRoot": str(repo_root),
            "branch": branch,
            "baseBranch": base,
            "baseCommit": base_commit,
            "status": "planned",
            "digest": plan["digest"],
            "title": inputs["title"],
            "actorPrincipal": actor,
            "plan": plan,
            "result": {},
            "error": "",
            "createdAt": _now(),
            "completedAt": None,
        }
        if persist:
            await self._save(_row_to_persistence(row))
        return row

    # ── execution ────────────────────────────────────────────────────────
    async def execute(
        self,
        ship_id: str,
        *,
        confirm: bool = False,
        digest: str = "",
        actor: str = "",
    ) -> dict[str, Any]:
        row = await self.get(ship_id)
        if row is None:
            raise ShipError("ship run not found")
        stored_plan = dict(row.get("plan") or {})
        stored_digest = str(row.get("digest") or stored_plan.get("digest") or "")
        if not confirm:
            raise ShipError("explicit confirmation required (confirm=true)")
        if str(digest or "") != stored_digest:
            raise ShipError("confirmation digest does not match the planned ship")
        if row.get("status") != "planned":
            raise ShipError(f"ship run is {row.get('status')}, not planned")
        lock = self._lock_for(str(ship_id))
        async with lock:
            row = await self.get(ship_id)
            assert row is not None
            if row.get("status") != "planned":
                raise ShipError(f"ship run is {row.get('status')}, not planned")
            ws = Path(str(row.get("workspaceRoot") or ""))
            # Recompute the read-only plan and compare digests before any effect.
            fresh = await self.plan(
                ws,
                base_branch=stored_plan.get("baseBranch") or None,
                title=str(stored_plan.get("title") or ""),
                body=str(stored_plan.get("body") or ""),
                checks=stored_plan.get("checks") or [],
                commit=bool((stored_plan.get("actions") or {}).get("commit")),
                push=bool((stored_plan.get("actions") or {}).get("push")),
                pr=bool((stored_plan.get("actions") or {}).get("pr")),
                draft=bool((stored_plan.get("actions") or {}).get("draft", True)),
                repo=stored_plan.get("repo"),
                session_id=row.get("sessionId"),
                worktree_id=row.get("worktreeId"),
                change_id=stored_plan.get("changeId"),
                task_id=stored_plan.get("taskId"),
                actor=actor,
                persist=False,
            )
            current_digest = str((fresh.get("plan") or {}).get("digest") or "")
            blockers = list((fresh.get("plan") or {}).get("blockers") or [])
            allowed, reason = execute_gate(
                stored_digest=stored_digest,
                provided_digest=str(digest or ""),
                current_digest=current_digest,
                confirm=True,
                status=str(row.get("status") or ""),
                blockers=blockers,
            )
            if not allowed:
                raise ShipError(reason)
            plan = dict(fresh.get("plan") or {})
            actions = dict(plan.get("actions") or {})
            result: dict[str, Any] = {
                "steps": [],
                "checks": [],
                "startedAt": _now(),
                "commit": None,
                "prUrl": None,
                "pushed": False,
                "cleanup": [],
            }
            row["status"] = "running"
            row["actorPrincipal"] = actor or row.get("actorPrincipal") or ""
            await self._save(_row_to_persistence(row))
            await self._hook("ship.before", {"shipId": str(ship_id), "plan": _public_plan(plan)})
            hooks_dir: Path | None = None
            try:
                hooks_dir = Path(tempfile.mkdtemp(prefix="machina-ship-hooks-"))
                with contextlib.suppress(OSError):
                    os.chmod(hooks_dir, 0o700)
                # 1. checks
                checks = list(plan.get("checks") or [])
                if checks:
                    check_steps = []
                    for spec in checks:
                        started = asyncio.get_running_loop().time()
                        outcome = await self._run(
                            list(spec["argv"]), ws, timeout=CHECK_TIMEOUT_SECONDS
                        )
                        elapsed_ms = int((asyncio.get_running_loop().time() - started) * 1000)
                        entry = {
                            "name": str(spec["name"]),
                            "argv": list(spec["argv"]),
                            "returncode": outcome.returncode,
                            "timedOut": outcome.timed_out,
                            "durationMs": elapsed_ms,
                            "status": "ok" if outcome.returncode == 0 else "failed",
                            "stdoutTail": redact_ship_result_text(outcome.stdout[-4000:]),
                            "stderrTail": redact_ship_result_text(outcome.stderr[-2000:]),
                        }
                        result["checks"].append(entry)
                        check_steps.append(entry)
                        if outcome.returncode != 0:
                            result["steps"].append(
                                {"name": "checks", "status": "failed", "detail": spec["name"]}
                            )
                            break
                    else:
                        result["steps"].append({"name": "checks", "status": "ok"})
                    if result["steps"][-1]["status"] == "failed":
                        result["failedStep"] = "checks"
                        result["error"] = f"check failed: {check_steps[-1]['name']}"
                        row["status"] = "failed"
                        row["error"] = result["error"]
                        row["result"] = result
                        row["completedAt"] = _now()
                        await self._save(_row_to_persistence(row))
                        await self._hook(
                            "ship.after",
                            {"shipId": str(ship_id), "status": "failed", "step": "checks"},
                        )
                        return _ship_view(await self.get(str(ship_id)) or row)
                # 2. commit (all working-tree changes in the ship workspace)
                if actions.get("commit"):
                    commit_step = await self._commit(
                        ws, str(plan.get("title") or ""), hooks_dir=hooks_dir
                    )
                    result["steps"].append(commit_step)
                    if commit_step["status"] == "failed":
                        result["failedStep"] = "commit"
                        result["error"] = str(commit_step.get("detail") or "commit failed")
                        result["cleanup"].append("index reset after failed commit")
                        row["status"] = "failed"
                        row["error"] = result["error"]
                        row["result"] = result
                        row["completedAt"] = _now()
                        await self._save(_row_to_persistence(row))
                        await self._hook(
                            "ship.after",
                            {"shipId": str(ship_id), "status": "failed", "step": "commit"},
                        )
                        return _ship_view(await self.get(str(ship_id)) or row)
                    if commit_step.get("commit"):
                        result["commit"] = commit_step["commit"]
                # 3. push
                if actions.get("push"):
                    branch = str(plan.get("branch") or "")
                    push_res = await self._run(
                        [
                            "git",
                            "-C",
                            str(plan.get("repoRoot") or ws),
                            "-c",
                            "core.fsmonitor=false",
                            "push",
                            "--porcelain",
                            "--set-upstream",
                            "origin",
                            branch,
                        ],
                        ws,
                        timeout=PUSH_TIMEOUT_SECONDS,
                    )
                    push_step = {
                        "name": "push",
                        "status": "ok" if push_res.returncode == 0 else "failed",
                        "returncode": push_res.returncode,
                        "detail": redact_ship_result_text(push_res.stderr or push_res.stdout),
                    }
                    result["steps"].append(push_step)
                    if push_res.returncode != 0:
                        result["failedStep"] = "push"
                        result["error"] = "git push failed"
                        row["status"] = "failed"
                        row["error"] = result["error"]
                        result["pushed"] = False
                        row["result"] = result
                        row["completedAt"] = _now()
                        await self._save(_row_to_persistence(row))
                        await self._hook(
                            "ship.after",
                            {"shipId": str(ship_id), "status": "failed", "step": "push"},
                        )
                        return _ship_view(await self.get(str(ship_id)) or row)
                    result["pushed"] = True
                # 4. draft PR via fixed gh argv
                if actions.get("pr"):
                    pr_step, pr_url = await self._open_pr(plan, ws)
                    result["steps"].append(pr_step)
                    if pr_step["status"] != "ok":
                        result["failedStep"] = "pr"
                        result["error"] = str(pr_step.get("detail") or "PR creation failed")
                        row["status"] = "failed"
                        row["error"] = result["error"]
                        row["result"] = result
                        row["completedAt"] = _now()
                        await self._save(_row_to_persistence(row))
                        await self._hook(
                            "ship.after",
                            {"shipId": str(ship_id), "status": "failed", "step": "pr"},
                        )
                        return _ship_view(await self.get(str(ship_id)) or row)
                    result["prUrl"] = pr_url
                # Derive terminal status.
                steps = result["steps"]
                names = [step["name"] for step in steps if step["status"] == "ok"]
                if actions.get("pr") and "pr" in names:
                    final_status = "pr_opened"
                elif actions.get("push") and "push" in names:
                    final_status = "pushed"
                elif actions.get("commit") and "commit" in names:
                    final_status = "committed"
                else:
                    final_status = "committed" if names else "planned"
                result["finishedAt"] = _now()
                row["status"] = final_status
                row["result"] = result
                row["error"] = ""
                row["completedAt"] = _now()
                await self._save(_row_to_persistence(row))
                await self._record_evidence(plan, row, result)
                await self._hook(
                    "ship.after",
                    {
                        "shipId": str(ship_id),
                        "status": final_status,
                        "prUrl": result.get("prUrl"),
                    },
                )
                return _ship_view(await self.get(str(ship_id)) or row)
            except asyncio.CancelledError:
                row["status"] = "failed"
                row["error"] = "ship cancelled"
                row["result"] = result
                row["completedAt"] = _now()
                with contextlib.suppress(Exception):
                    await self._save(_row_to_persistence(row))
                raise
            except ShipError:
                raise
            except Exception as error:
                record_failure("ship.execute", error)
                result["error"] = redact_ship_result_text(str(error), 300)
                row["status"] = "failed"
                row["error"] = result["error"]
                row["result"] = result
                row["completedAt"] = _now()
                await self._save(_row_to_persistence(row))
                return _ship_view(await self.get(str(ship_id)) or row)
            finally:
                if hooks_dir is not None:
                    import shutil

                    shutil.rmtree(hooks_dir, ignore_errors=True)

    def _lock_for(self, ship_id: str) -> asyncio.Lock:
        locks = getattr(self, "_locks", None)
        if locks is None:
            locks = {}
            self._locks = locks
        lock = locks.get(ship_id)
        if lock is None:
            lock = asyncio.Lock()
            locks[ship_id] = lock
        return lock

    async def _commit(self, ws: Path, title: str, *, hooks_dir: Path | None) -> dict[str, Any]:
        # Re-check for unmerged paths immediately before staging.
        unmerged = await self._git(ws, "ls-files", "--unmerged")
        if unmerged.returncode != 0 or unmerged.stdout.strip():
            return {"name": "commit", "status": "failed", "detail": "unmerged paths present"}
        status = await self._git(ws, "status", "--porcelain", "--untracked-files=all")
        if status.returncode != 0:
            return {"name": "commit", "status": "failed", "detail": "git status failed"}
        if not status.stdout.strip():
            head = await self._git(ws, "rev-parse", "HEAD")
            return {
                "name": "commit",
                "status": "ok",
                "skipped": True,
                "detail": "working tree clean; nothing to commit",
                "commit": head.stdout.strip() if head.returncode == 0 else None,
            }
        add = await self._git(ws, "add", "-A", "--", ".", hooks_dir=hooks_dir)
        if add.returncode != 0:
            await self._git(ws, "reset", "--quiet", hooks_dir=hooks_dir)
            return {
                "name": "commit",
                "status": "failed",
                "detail": redact_ship_result_text(add.stderr or "git add failed", 300),
            }
        staged = await self._git(ws, "diff", "--cached", "--quiet")
        if staged.returncode == 0:
            await self._git(ws, "reset", "--quiet", hooks_dir=hooks_dir)
            return {
                "name": "commit",
                "status": "failed",
                "detail": "nothing staged to commit after git add",
            }
        message = title.strip() or "chore: machina ship"
        commit = await self._git(
            ws,
            "commit",
            "--no-verify",
            "--quiet",
            "-m",
            message,
            hooks_dir=hooks_dir,
        )
        if commit.returncode != 0:
            await self._git(ws, "reset", "--quiet", hooks_dir=hooks_dir)
            return {
                "name": "commit",
                "status": "failed",
                "detail": redact_ship_result_text(commit.stderr or commit.stdout, 300),
            }
        head = await self._git(ws, "rev-parse", "HEAD")
        return {
            "name": "commit",
            "status": "ok",
            "commit": head.stdout.strip() if head.returncode == 0 else None,
            "detail": message[:200],
        }

    async def _open_pr(self, plan: dict[str, Any], ws: Path) -> tuple[dict[str, Any], str | None]:
        title = str(plan.get("title") or "").strip()
        body = str(plan.get("body") or "")
        branch = str(plan.get("branch") or "")
        base = str(plan.get("baseBranch") or "")
        repo = plan.get("repo")
        argv = ["gh", "pr", "create"]
        if bool((plan.get("actions") or {}).get("draft", True)):
            argv.append("--draft")
        argv.extend(["--base", base, "--head", branch])
        if repo:
            argv.extend(["--repo", str(repo)])
        argv.extend(["--title", title, "--body", body])
        created = await self._run(argv, ws, timeout=GIT_TIMEOUT_SECONDS)
        if created.returncode == 0:
            match = _PR_URL_RE.search(created.stdout)
            if match:
                return (
                    {
                        "name": "pr",
                        "status": "ok",
                        "url": match.group(0),
                        "argv": [part if part != body else f"<{len(body)} chars>" for part in argv],
                    },
                    match.group(0),
                )
            return (
                {
                    "name": "pr",
                    "status": "failed",
                    "detail": "gh did not return a pull-request URL",
                },
                None,
            )
        detail = redact_ship_result_text(created.stderr or created.stdout, 400)
        if "already exists" in detail.lower():
            lookup = await self._run(
                [
                    "gh",
                    "pr",
                    "list",
                    "--head",
                    branch,
                    "--json",
                    "url",
                    "--jq",
                    ".[0].url",
                ],
                ws,
                timeout=GIT_TIMEOUT_SECONDS,
            )
            match = _PR_URL_RE.search(lookup.stdout) if lookup.returncode == 0 else None
            if match:
                return (
                    {
                        "name": "pr",
                        "status": "ok",
                        "url": match.group(0),
                        "existing": True,
                        "detail": "existing PR reused",
                    },
                    match.group(0),
                )
        return ({"name": "pr", "status": "failed", "detail": detail or "gh pr create failed"}, None)

    async def _record_evidence(
        self, plan: dict[str, Any], row: dict[str, Any], result: dict[str, Any]
    ) -> None:
        task_id = plan.get("taskId")
        change_id = plan.get("changeId")
        if not task_id and not change_id:
            return
        try:
            checks_ok = all(item.get("status") == "ok" for item in result.get("checks") or [])
            lines = [
                f"ship {row['id']}: {row.get('status')}",
                f"branch {plan.get('branch')} base {plan.get('baseBranch')}",
                f"checks {'passed' if checks_ok else 'failed'} ({len(result.get('checks') or [])})",
                f"review findings {int((plan.get('review') or {}).get('total') or 0)}",
            ]
            if result.get("commit"):
                lines.append(f"commit {result['commit']}")
            if result.get("prUrl"):
                lines.append(f"pr {result['prUrl']}")
            evidence = "; ".join(lines)[:1800]
            from machina.plan import store as plan_store

            if task_id:
                await plan_store.append_task_evidence(task_id, evidence)
            if change_id and result.get("prUrl"):
                await plan_store.attach_pr_url(
                    change_id, str(result["prUrl"]), plan.get("repoRoot")
                )
        except Exception as error:
            record_failure("ship.evidence", error)

    async def _hook(self, event: str, payload: dict[str, Any]) -> None:
        try:
            from machina.control_plane.hooks import run_configured_hooks

            await run_configured_hooks(event, payload)
        except Exception as error:
            # Hooks are contained by contract; a shipping effect already made
            # must not be reported as failed by an auxiliary hook error.
            record_failure("ship.hook", error)

    async def abort(self, ship_id: str, *, actor: str = "") -> dict[str, Any]:
        row = await self.get(ship_id)
        if row is None:
            raise ShipError("ship run not found")
        if row.get("status") != "planned":
            raise ShipError(f"ship run is {row.get('status')}, not planned")
        row["status"] = "aborted"
        row["error"] = "aborted by operator"
        row["actorPrincipal"] = actor or row.get("actorPrincipal") or ""
        row["completedAt"] = _now()
        await self._save(_row_to_persistence(row))
        return _ship_view(await self.get(ship_id) or row)


def _public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in plan.items() if key != "body"}


def _row_to_persistence(row: dict[str, Any]) -> dict[str, Any]:
    return dict(row)


def _row_to_ship(row: Any) -> dict[str, Any]:
    def get(name: str, default: Any = None) -> Any:
        try:
            value = row[name]
        except Exception:
            return default
        return default if value is None else value

    def decode_json(value: Any) -> Any:
        if isinstance(value, str):
            try:
                return json.loads(value)
            except (TypeError, ValueError):
                return {}
        return value if isinstance(value, (dict, list)) else {}

    created = get("created_at")
    completed = get("completed_at")
    return {
        "id": str(get("id", "")),
        "sessionId": str(get("session_id", "")) if get("session_id") else None,
        "worktreeId": str(get("worktree_id", "")) if get("worktree_id") else None,
        "workspaceRoot": str(get("workspace_root", "")),
        "repoRoot": str(get("repo_root", "")),
        "branch": str(get("branch", "")),
        "baseBranch": str(get("base_branch", "")),
        "baseCommit": str(get("base_commit", "")),
        "status": str(get("status", "planned")),
        "digest": str(get("digest", "")),
        "title": str(get("title", "")),
        "actorPrincipal": str(get("actor_principal", "")),
        "plan": decode_json(get("plan", {})),
        "result": decode_json(get("result", {})),
        "error": str(get("error", "")),
        "createdAt": created.isoformat() if hasattr(created, "isoformat") else created,
        "completedAt": completed.isoformat() if hasattr(completed, "isoformat") else completed,
    }


def _ship_view(row: dict[str, Any]) -> dict[str, Any]:
    plan = dict(row.get("plan") or {})
    return {
        "id": str(row.get("id") or ""),
        "sessionId": row.get("sessionId"),
        "worktreeId": row.get("worktreeId"),
        "status": str(row.get("status") or ""),
        "digest": str(row.get("digest") or ""),
        "branch": str(row.get("branch") or ""),
        "baseBranch": str(row.get("baseBranch") or ""),
        "title": str(row.get("title") or ""),
        "workspaceRoot": str(row.get("workspaceRoot") or ""),
        "plan": {
            **plan,
            "body": plan.get("body") if plan.get("body") else "",
        },
        "result": dict(row.get("result") or {}),
        "error": str(row.get("error") or ""),
        "createdAt": row.get("createdAt"),
        "completedAt": row.get("completedAt"),
    }


ship_service = ShipService()
