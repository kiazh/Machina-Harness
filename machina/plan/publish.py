"""Explicit, confirmed publication of plan tasks and PR handoffs.

Only the operator-facing Work action calls this module. Commands are fixed
argv arrays (never a shell), run in the plan's workspace, and are bound to the
exact change/task text. Issue creation is additive; PR creation is draft-only
and refuses dirty trees or the default branch.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from typing import Any

_GH_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_ISSUE_URL = re.compile(r"https://github\.com/[^\s]+/issues/[1-9][0-9]*")
_BRANCH = re.compile(r"[A-Za-z0-9._/-]+\Z")

Runner = Callable[[list[str], str], str]


def _run(argv: list[str], cwd: str) -> str:
    result = subprocess.run(
        argv,
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise ValueError(detail[:500] or f"{argv[0]} failed")
    return (result.stdout or "").strip()


def repo_slug(workspace: str, runner: Runner = _run) -> str:
    try:
        value = runner(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], workspace
        )
        if _GH_REPO.fullmatch(value):
            return value
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        remote = runner(["git", "remote", "get-url", "origin"], workspace)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ValueError("no GitHub repository is configured for this workspace") from error
    match = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$", remote.strip())
    if not match or not _GH_REPO.fullmatch(match.group(1)):
        raise ValueError("origin is not a GitHub repository")
    return match.group(1)


def issue_text(change: dict[str, Any], task: dict[str, Any]) -> tuple[str, str]:
    title = str(task.get("title") or "").strip()
    if not title:
        raise ValueError("task title is required")
    marker = f"<!-- machina-plan-task:{task.get('task_key', '')} -->"
    body = (
        f"Plan: {change.get('title') or change.get('change_id')}\n"
        f"Change: `openspec/changes/{change.get('change_id')}`\n"
        f"Task: {title}\n"
    )
    acceptance = task.get("acceptance") or []
    if isinstance(acceptance, str):
        acceptance = []
    if acceptance:
        body += "\nAcceptance:\n" + "\n".join(f"- {item}" for item in acceptance) + "\n"
    if task.get("verify_command"):
        body += f"\nVerification: `{task['verify_command']}`\n"
    body += f"\n{marker}\n"
    return title[:240], body


def publish_issues(
    workspace: str,
    change: dict[str, Any],
    tasks: list[dict[str, Any]],
    *,
    repo: str | None = None,
    runner: Runner = _run,
) -> list[dict[str, Any]]:
    slug = repo or repo_slug(workspace, runner)
    if not _GH_REPO.fullmatch(slug):
        raise ValueError("repo must be owner/name")
    published = []
    for task in tasks:
        if task.get("status") == "cancelled" or task.get("issue_url"):
            continue
        title, body = issue_text(change, task)
        output = runner(
            [
                "gh",
                "issue",
                "create",
                "--repo",
                slug,
                "--title",
                title,
                "--body",
                body,
            ],
            workspace,
        )
        match = _ISSUE_URL.search(output)
        if not match:
            raise ValueError(f"gh did not return an issue URL for {title!r}")
        published.append({"taskId": task["id"], "url": match.group(0)})
    return published


def pr_text(change: dict[str, Any], tasks: list[dict[str, Any]]) -> tuple[str, str]:
    title = f"Plan: {change.get('title') or change.get('change_id')}"
    body = [
        f"## {change.get('title') or change.get('change_id')}",
        "",
        f"OpenSpec change: `openspec/changes/{change.get('change_id')}`",
        "",
        "## Tasks",
    ]
    for task in tasks:
        body.append(f"- [x] {task.get('title')}")
        if task.get("issue_url"):
            body.append(f"  - Issue: {task['issue_url']}")
    body.append("")
    body.append("Draft PR created from the Machina plan graph.")
    return title[:240], "\n".join(body)


def publish_pr(
    workspace: str,
    change: dict[str, Any],
    tasks: list[dict[str, Any]],
    *,
    runner: Runner = _run,
) -> str:
    if any(task.get("status") != "done" for task in tasks):
        raise ValueError("every task must be done before opening a PR")
    branch = runner(["git", "rev-parse", "--abbrev-ref", "HEAD"], workspace).strip()
    if not _BRANCH.fullmatch(branch) or branch in {"main", "master", "HEAD"}:
        raise ValueError("switch to a feature branch before opening a PR")
    if runner(["git", "status", "--porcelain"], workspace).strip():
        raise ValueError("commit or stash the working tree before opening a PR")
    title, body = pr_text(change, tasks)
    output = runner(
        ["gh", "pr", "create", "--draft", "--title", title, "--body", body],
        workspace,
    )
    match = re.search(r"https://github\.com/[^\s]+/pull/[1-9][0-9]*", output)
    if not match:
        raise ValueError("gh did not return a pull-request URL")
    return match.group(0)
