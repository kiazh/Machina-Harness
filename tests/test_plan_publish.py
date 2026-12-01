"""Explicit plan publication: issue bodies, argv, and PR guards."""

from __future__ import annotations

import pytest

from machina.plan import publish

CHANGE = {"change_id": "demo", "title": "Demo plan"}
TASK = {
    "id": "task-1",
    "task_key": "abc123",
    "title": "Add restart coverage",
    "status": "pending",
    "acceptance": ["Restart restores the draft"],
    "verify_command": "pytest -q tests/test_editor.py",
}


def test_issue_text_binds_change_task_and_marker():
    title, body = publish.issue_text(CHANGE, TASK)
    assert title == "Add restart coverage"
    assert "openspec/changes/demo" in body
    assert "Restart restores the draft" in body
    assert "pytest -q tests/test_editor.py" in body
    assert "<!-- machina-plan-task:abc123 -->" in body


def test_publish_issues_uses_fixed_argv_and_returns_urls():
    calls: list[list[str]] = []

    def runner(argv, cwd):
        calls.append(argv)
        return "https://github.com/owner/repo/issues/42\n"

    result = publish.publish_issues(
        "/tmp/workspace", CHANGE, [TASK], repo="owner/repo", runner=runner
    )
    assert result == [{"taskId": "task-1", "url": "https://github.com/owner/repo/issues/42"}]
    assert calls[0][:5] == ["gh", "issue", "create", "--repo", "owner/repo"]
    assert "--body" in calls[0]


def test_repo_slug_parses_origin_when_gh_is_unavailable():
    def runner(argv, cwd):
        if argv[:3] == ["gh", "repo", "view"]:
            raise ValueError("gh unavailable")
        return "git@github.com:owner/repo.git\n"

    assert publish.repo_slug("/tmp/workspace", runner) == "owner/repo"


def test_publish_pr_refuses_default_branch_and_dirty_tree():
    def branch_runner(argv, cwd):
        return "main" if argv[:3] == ["git", "rev-parse", "--abbrev-ref"] else ""

    with pytest.raises(ValueError, match="feature branch"):
        publish.publish_pr(
            "/tmp/workspace", CHANGE, [{**TASK, "status": "done"}], runner=branch_runner
        )

    def dirty_runner(argv, cwd):
        if argv[:2] == ["git", "rev-parse"]:
            return "feature/plan\n"
        if argv[:2] == ["git", "status"]:
            return " M file.py\n"
        return ""

    with pytest.raises(ValueError, match="commit or stash"):
        publish.publish_pr(
            "/tmp/workspace", CHANGE, [{**TASK, "status": "done"}], runner=dirty_runner
        )


def test_publish_pr_creates_a_draft_only_after_all_tasks_done():
    calls: list[list[str]] = []

    def runner(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["git", "rev-parse"]:
            return "feature/plan\n"
        if argv[:2] == ["git", "status"]:
            return ""
        return "https://github.com/owner/repo/pull/7\n"

    url = publish.publish_pr("/tmp/workspace", CHANGE, [{**TASK, "status": "done"}], runner=runner)
    assert url == "https://github.com/owner/repo/pull/7"
    assert calls[-1][:3] == ["gh", "pr", "create"]
    assert "--draft" in calls[-1]

    with pytest.raises(ValueError, match="every task"):
        publish.publish_pr("/tmp/workspace", CHANGE, [{**TASK, "status": "pending"}], runner=runner)
