"""Routine terminal inspection in ask mode, with the approval boundary intact."""

from __future__ import annotations

import os

import pytest

from machina.core.config import config
from machina.permissions.policy import build_request, decide
from machina.permissions.tools import action_for_tool


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "subdir").mkdir()
    (root / "subdir" / "notes.txt").write_text("a\nb\n", encoding="utf-8")
    (root / "subdir" / ".git").mkdir()
    (root / "subdir" / ".git" / "config").write_text("", encoding="utf-8")
    monkeypatch.setattr(config, "workspace_root", str(root))
    monkeypatch.setattr(config, "execution_mode", "ask")
    return root


def _decision(command: str):
    return decide(
        build_request(tool="terminal", **action_for_tool("terminal", {"command": command}))
    )


@pytest.mark.parametrize(
    "command",
    [
        "python --version",
        "npm --version",
        "git --version",
        "git --no-pager branch --list",
        "git remote -v",
        "git tag -l",
        "git stash list",
        "git worktree list",
        "git submodule status",
        "git log --oneline",
        "git log --stat",
        "git show --stat",
        "git show -s HEAD",
        "git show HEAD:README.md",
        "git show HEAD:docs/notes.md",
        "git show :README.md",
        "git show :0:docs/notes.md",
        "git show :0:.env.example",
        "git diff --stat",
        "git diff --name-only",
        "git diff --check",
        "sort subdir/notes.txt",
        "uniq subdir/notes.txt",
        "sed -n '1,2p' subdir/notes.txt",
    ],
)
def test_ask_allows_supported_read_only_inspection(workspace, command):
    decision = _decision(command)
    assert decision.verdict == "allowed", decision.reason


@pytest.mark.skipif(os.name == "nt", reason="Only POSIX shell grammar is classified")
def test_ask_checks_read_only_inspection_in_a_leading_cd(workspace):
    decision = _decision("cd ./subdir && sed -n '1,2p' notes.txt")
    assert decision.verdict == "allowed", decision.reason


@pytest.mark.parametrize(
    "command",
    [
        "mv subdir/notes.txt other.txt",
        "uniq subdir/notes.txt other.txt",
        "sort -o sorted.txt subdir/notes.txt",
        "sed -i 's/a/b/' subdir/notes.txt",
        "git branch new-branch",
        "git tag new-tag",
        "git stash",
        "git remote add origin elsewhere",
        "git worktree remove subdir",
        "git log -p",
        "git log --patch",
        "git show HEAD",
        "git log -u",
        "git log --patch-with-stat",
        "git log --word-diff=plain",
        "git log -up",
        "git show --stat -p",
        "git show --stat -u",
        "git diff --name-only -p",
        "git show HEAD:config/production.env",
        "git show HEAD:certs/server.pem",
        "git show HEAD:.machina/state.json",
        "git show HEAD:.env",
        "git show :0:.ssh/id_rsa",
        "git show HEAD:secrets/api.txt",
        "git show --oneline",
        "git diff",
        "git diff --cached",
        "npm version",
        "cat subdir/notes.txt 2>/dev/null",
        "cat ~/notes.txt",
        "cd ./subdir || cat notes.txt",
        "cd ./subdir | cat notes.txt",
        "cd ./subdir; cat notes.txt",
        "cd ./subdir && cd .. && cat notes.txt",
        "cd .. && cat notes.txt",
        "cd ./subdir && ruff --fix .git/config",
    ],
)
def test_ask_still_reviews_writes_and_ambiguous_shell_commands(workspace, command):
    decision = _decision(command)
    assert decision.verdict == "pending", decision.reason
