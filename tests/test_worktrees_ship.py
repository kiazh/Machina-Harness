"""Worktree-isolated delegation and governed ship flow (real git repositories)."""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from machina.control_plane.ship import (
    ShipError,
    ShipService,
    check_command_allowed,
    execute_gate,
    normalize_check_specs,
    normalize_ship_inputs,
    ship_digest,
    valid_head_branch,
)
from machina.control_plane.worktrees import (
    CommandResult,
    WorktreeError,
    WorktreeManager,
    bounds_decision,
    branch_name,
    clamp_max_active,
    classify_status_lines,
    cleanup_decision,
    is_direct_child,
    is_valid_branch,
    path_within,
    portable_component,
    resolve_worktree_root,
    worktree_dir_name,
)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
    )
    return result.stdout.strip()


def _repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


# ─── Pure kernels ───────────────────────────────────────────────────────────


def test_portable_names_are_windows_and_posix_safe() -> None:
    assert portable_component("CON") == "w-con"
    assert portable_component("../../etc/passwd") == "etc-passwd"
    assert portable_component("Héllo Wörld!!!") == "hello-world"
    assert portable_component("   ") == "task"
    assert len(portable_component("x" * 200)) <= 48
    assert portable_component("foo.") == "foo"
    assert portable_component("LPT1.txt") == "w-lpt1.txt"
    assert portable_component("COM9") == "w-com9"
    branch = branch_name("Test label", "11111111-2222", "abc123")
    assert branch == "machina/wt/test-label-11111111-abc123"
    assert is_valid_branch(branch)
    assert not is_valid_branch("bad..name")
    assert not is_valid_branch("machina/wt/x.lock")
    assert not is_valid_branch("-leading")
    assert not is_valid_branch("a b")
    assert not is_valid_branch("refs/heads/x@{1}")
    with pytest.raises(WorktreeError):
        branch_name("x", "s", "BAD NONCE")
    assert worktree_dir_name("A/B", "s12345678", "deadbeef") == "a-b-s1234567-deadbeef"


def test_containment_and_root_validation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    root = resolve_worktree_root(repo)
    assert root.name == "repo.worktrees"
    assert is_direct_child(root, root / "child")
    assert not is_direct_child(root, root / "nested" / "child")
    assert path_within(root, root / "child")
    assert not path_within(root, root)
    assert not path_within(root, tmp_path / "other")
    with pytest.raises(WorktreeError):
        resolve_worktree_root(repo, str(repo / "inside"))
    with pytest.raises(WorktreeError):
        resolve_worktree_root(repo, str(repo))
    with pytest.raises(WorktreeError):
        resolve_worktree_root(repo, str(tmp_path))
    custom = resolve_worktree_root(repo, "sibling-root")
    assert custom == (tmp_path / "sibling-root").resolve()


def test_bounds_and_cleanup_decisions() -> None:
    assert clamp_max_active(0) == 1
    assert clamp_max_active(999) == 64
    assert clamp_max_active("bad") == 8
    assert bounds_decision(0, 2, 1000, 10) == (True, "")
    assert bounds_decision(2, 2, 1000, 10)[0] is False
    assert bounds_decision(0, 2, 5, 10)[0] is False
    assert cleanup_decision("active", False, 0) == "remove"
    assert cleanup_decision("active", True, 0) == "retain"
    assert cleanup_decision("active", False, 2) == "retain"
    assert cleanup_decision("retained", True, 1) == "noop"
    assert cleanup_decision("merged", False, 0) == "noop"
    assert cleanup_decision("removed", True, 0) == "noop"
    assert cleanup_decision("creating", False, 0) == "remove"
    assert cleanup_decision("failed", False, 0) == "remove"
    assert cleanup_decision("active", True, 0, force_discard=True) == "remove"
    assert classify_status_lines(" M a.py\n?? b.txt\nR  old -> new.py\n") == [
        "a.py",
        "b.txt",
        "new.py",
    ]


def test_ship_pure_validators_and_digest() -> None:
    assert valid_head_branch("feature/x")
    assert not valid_head_branch("main")
    assert not valid_head_branch("HEAD")
    assert not valid_head_branch("bad..branch")
    assert check_command_allowed(["pytest", "-q"])
    assert not check_command_allowed(["sh", "-c", "rm -rf /"])
    assert not check_command_allowed(["/bin/bash", "-lc", "true"])
    assert not check_command_allowed(["cmd.exe", "/c", "dir"])
    assert not check_command_allowed([])
    with pytest.raises(ShipError):
        normalize_check_specs([["sh", "-c", "echo hi"]])
    checks = normalize_check_specs([{"name": "tests", "argv": ["pytest", "-q"]}])
    assert checks == [{"name": "tests", "argv": ["pytest", "-q"]}]
    inputs = normalize_ship_inputs(
        title="  Fix   parser \n",
        body="Body",
        base_branch="main",
        checks=[["pytest", "-q"]],
        commit=True,
        push=False,
        pr=False,
        repo="owner/repo",
        draft=True,
    )
    assert inputs["title"] == "Fix parser"
    assert inputs["actions"] == {"commit": True, "push": False, "pr": False, "draft": True}
    assert inputs["repo"] == "owner/repo"
    with pytest.raises(ShipError):
        normalize_ship_inputs(
            title="x",
            body="y",
            base_branch="main",
            checks=[],
            commit=False,
            push=False,
            pr=True,
            repo=None,
            draft=True,
        )
    with pytest.raises(ShipError):
        normalize_ship_inputs(
            title="x",
            body="y",
            base_branch="main",
            checks=[],
            commit=True,
            push=False,
            pr=False,
            repo="not-a-slug",
            draft=True,
        )
    base = {"digest": "x", "changedFiles": ["a"], "checks": []}
    assert ship_digest(base) == ship_digest(dict(base))
    assert ship_digest(base) != ship_digest({**base, "changedFiles": ["b"]})
    ok, reason = execute_gate(
        stored_digest="d",
        provided_digest="d",
        current_digest="d",
        confirm=True,
        status="planned",
        blockers=[],
    )
    assert ok and reason == ""
    assert not execute_gate(
        stored_digest="d",
        provided_digest="d",
        current_digest="d",
        confirm=False,
        status="planned",
        blockers=[],
    )[0]
    assert (
        "stale"
        in execute_gate(
            stored_digest="d",
            provided_digest="d",
            current_digest="other",
            confirm=True,
            status="planned",
            blockers=[],
        )[1]
    )
    assert (
        "conflict"
        in execute_gate(
            stored_digest="d",
            provided_digest="d",
            current_digest="d",
            confirm=True,
            status="planned",
            blockers=["conflict"],
        )[1]
    )


# ─── Real git worktrees ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_worktree_lifecycle_dirty_main_cleanup_and_branch_isolation(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    # A dirty main checkout is allowed but never leaks into the worktree.
    (repo / "a.txt").write_text("dirty-main\n", encoding="utf-8")
    manager = WorktreeManager()
    record = await manager.create(
        repo_root=repo, label="worker one", session_id="11111111-2222", parent_session_id="parent"
    )
    assert record["status"] == "active"
    assert record["dirty_at_create"] is True
    assert record["branch"].startswith("machina/wt/worker-one-11111111-")
    path = Path(record["worktree_path"])
    assert path.is_dir() and path.parent == (tmp_path / "repo.worktrees").resolve()
    assert (path / "a.txt").read_text(encoding="utf-8") == "base\n"
    assert _git(path, "rev-parse", "--abbrev-ref", "HEAD") == record["branch"]
    # No hook execution: a malicious post-checkout hook in the common repo is ignored.
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text('#!/bin/sh\ntouch "$HOOK_MARKER"\n', encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
    marker = tmp_path / "hook-ran"
    old_marker = os.environ.get("HOOK_MARKER")
    os.environ["HOOK_MARKER"] = str(marker)
    try:
        rec2 = await manager.create(repo_root=repo, label="worker two", session_id="22222222-3333")
    finally:
        if old_marker is None:
            os.environ.pop("HOOK_MARKER", None)
        else:
            os.environ["HOOK_MARKER"] = old_marker
    assert not marker.exists(), "repository hooks must not execute during worktree creation"
    assert rec2["worktree_path"] != record["worktree_path"]
    assert rec2["branch"] != record["branch"]
    # Edits and commits are isolated per worktree.
    (path / "b.txt").write_text("worker one\n", encoding="utf-8")
    (Path(rec2["worktree_path"]) / "c.txt").write_text("worker two\n", encoding="utf-8")
    live = await manager.inspect(record)
    assert live["dirty"] is True
    assert live["changedFiles"] == ["b.txt"]
    assert live["aheadCommits"] == 0
    assert not (repo / "b.txt").exists()
    _git(path, "add", "b.txt")
    _git(path, "commit", "-q", "-m", "worker one commit")
    live = await manager.inspect(record)
    assert live["dirty"] is False
    assert live["aheadCommits"] == 1
    assert live["behindCommits"] == 0
    # Dirty work is retained, not discarded automatically.
    retained = await manager.cleanup(record["id"])
    assert retained["status"] == "retained"
    assert path.exists()
    # Clean worktree is removed with its branch.
    clean_rec = clean = await manager.cleanup(rec2["id"])
    assert clean_rec["status"] == "retained" or clean["status"] == "retained"
    # Dirty rec2 (untracked c.txt) retains; discard removes both worktree and branch.
    discarded = await manager.cleanup(rec2["id"], force_discard=True)
    assert discarded["status"] == "removed"
    assert not Path(rec2["worktree_path"]).exists()
    assert rec2["branch"] not in _git(repo, "branch", "--list")
    discarded_one = await manager.cleanup(record["id"], force_discard=True)
    assert discarded_one["status"] == "removed"
    assert record["branch"] not in _git(repo, "branch", "--list")

    # Clean auto-removal deletes the worktree and branch without retaining work.
    clean_record = await manager.create(repo_root=repo, label="clean", session_id="33333333")
    clean_path = Path(clean_record["worktree_path"])
    removed = await manager.cleanup(clean_record["id"])
    assert removed["status"] == "removed"
    assert not clean_path.exists()
    assert clean_record["branch"] not in _git(repo, "branch", "--list")


@pytest.mark.asyncio
async def test_parallel_worktree_creation_is_collision_free(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    manager = WorktreeManager(max_active=8)
    records = await asyncio.gather(
        *(
            manager.create(repo_root=repo, label="parallel", session_id=f"{i:08d}-aaaa")
            for i in range(6)
        )
    )
    assert len({record["worktree_path"] for record in records}) == 6
    assert len({record["branch"] for record in records}) == 6
    for index, record in enumerate(records):
        target = Path(record["worktree_path"]) / f"file-{index}.txt"
        target.write_text(f"worker {index}\n", encoding="utf-8")
    for record in records:
        live = await manager.inspect(record)
        assert live["dirty"] is True
        assert len(live["changedFiles"]) == 1
    await asyncio.gather(*(manager.cleanup(record["id"], force_discard=True) for record in records))
    assert _git(repo, "branch", "--list").strip() == "* main"


@pytest.mark.asyncio
async def test_bounds_symlink_submodule_conflict_in_progress_and_rollback(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    # Count bound.
    limited = WorktreeManager(max_active=1)
    first = await limited.create(repo_root=repo, label="one", session_id="aaaaaaaa")
    with pytest.raises(WorktreeError, match="limit"):
        await limited.create(repo_root=repo, label="two", session_id="bbbbbbbb")
    await limited.cleanup(first["id"], force_discard=True)
    # Disk bound.
    no_space = WorktreeManager(min_free_bytes=10**18)
    with pytest.raises(WorktreeError, match="disk"):
        await no_space.create(repo_root=repo, label="big", session_id="cccccccc")
    # Symlinked worktree root is refused.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link_root = tmp_path / "link-root"
    link_root.symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(WorktreeError, match="symlink"):
        await WorktreeManager(root_override=str(link_root)).create(
            repo_root=repo, label="sym", session_id="dddddddd"
        )
    # Submodule count is recorded; submodules are not recursively initialized.
    (repo / ".gitmodules").write_text(
        '[submodule "libs/dep"]\n\tpath = libs/dep\n\turl = https://example.invalid/dep.git\n',
        encoding="utf-8",
    )
    _git(repo, "add", ".gitmodules")
    _git(repo, "commit", "-q", "-m", "add gitmodules")
    manager = WorktreeManager()
    sub_record = await manager.create(repo_root=repo, label="sub", session_id="eeeeeeee")
    assert sub_record["submodule_count"] == 1
    await manager.cleanup(sub_record["id"], force_discard=True)
    # Unmerged conflict refuses creation.
    _git(repo, "checkout", "-q", "-b", "conflict-side", "HEAD~1")
    (repo / "a.txt").write_text("side\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "side")
    _git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("main-change\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "main change")
    merge = subprocess.run(
        ["git", "-C", str(repo), "merge", "conflict-side"], capture_output=True, text=True
    )
    assert merge.returncode != 0
    with pytest.raises(WorktreeError, match="unmerged"):
        await manager.create(repo_root=repo, label="conflict", session_id="ffffffff")
    # Repository without commits is refused.
    empty = tmp_path / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(empty)], check=True)
    with pytest.raises(WorktreeError, match="no commits"):
        await manager.create(repo_root=empty, label="empty", session_id="abababab")
    # Rollback when git worktree add fails: no directory, no branch, failed record.
    clean_repo = _repo(tmp_path, "rollback")
    calls: list[list[str]] = []

    async def failing_runner(argv: list[str], cwd: Path):
        calls.append(argv)
        if "worktree" in argv and "add" in argv:
            return CommandResult(1, "", "simulated failure")
        return await __import__("machina.control_plane.worktrees", fromlist=["run_argv"]).run_argv(
            argv, cwd
        )

    failing = WorktreeManager(runner=failing_runner)
    with pytest.raises(WorktreeError, match="git worktree add failed"):
        await failing.create(repo_root=clean_repo, label="rollback", session_id="12121212")
    root = (tmp_path / "rollback.worktrees").resolve()
    assert not any(root.iterdir()) or all(p.name == ".machina-hooks" for p in root.iterdir())
    assert _git(clean_repo, "branch", "--list").strip() == "* main"
    # Commands are argv arrays, never a shell.
    assert all(isinstance(call, list) for call in calls)
    assert any("worktree" in call and "add" in call for call in calls)


@pytest.mark.asyncio
async def test_cleanup_never_follows_replaced_symlink_or_foreign_branch(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    manager = WorktreeManager()
    record = await manager.create(repo_root=repo, label="safe", session_id="99999999")
    path = Path(record["worktree_path"])
    # Replace the worktree directory with a symlink to an outside victim dir.
    shutil.rmtree(path)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("safe", encoding="utf-8")
    path.symlink_to(victim, target_is_directory=True)
    await manager.cleanup(record["id"], force_discard=True)
    assert (victim / "keep.txt").exists(), "cleanup must not recursively delete a symlink target"
    # A record whose branch is outside the Machina namespace keeps the branch.
    foreign = await manager.create(repo_root=repo, label="foreign", session_id="89898989")
    _git(repo, "branch", "user-precious", foreign["base_commit"])
    stored = await manager.get_record(foreign["id"])
    assert stored is not None
    stored["branch"] = "user-precious"
    await manager._persist(stored)
    await manager.cleanup(foreign["id"], force_discard=True)
    assert "user-precious" in _git(repo, "branch", "--list")


# ─── Ship flow (real git + fixture gh) ──────────────────────────────────────


@pytest.fixture()
def fake_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    target = bindir / "gh"
    log = tmp_path / "gh.log"
    fail_flag = tmp_path / "gh.fail"
    target.write_text(
        "#!" + sys.executable + "\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        f"open({str(log)!r}, 'a', encoding='utf-8').write(json.dumps(args) + '\\n')\n"
        f"if os.name != 'nt' and os.path.exists({str(fail_flag)!r}):\n"
        "    sys.stderr.write('simulated gh failure\\n'); sys.exit(1)\n"
        "if args[:2] == ['pr', 'create']:\n"
        "    title = args[args.index('--title') + 1] if '--title' in args else ''\n"
        "    if title == 'Existing':\n"
        "        sys.stderr.write('a pull request for branch already exists\\n'); sys.exit(1)\n"
        "    print('https://github.com/example/repo/pull/42'); sys.exit(0)\n"
        "if args[:2] == ['pr', 'list']:\n"
        "    print('https://github.com/example/repo/pull/42'); sys.exit(0)\n"
        "sys.stderr.write(f'unsupported fake gh invocation: {args}\\n'); sys.exit(2)\n",
        encoding="utf-8",
    )
    target.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    return SimpleNamespace(log=log, fail_flag=fail_flag)


@pytest.mark.asyncio
async def test_ship_plan_is_read_only_and_execute_requires_confirmation(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature/ship")
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    (repo / "new.py").write_text(
        "password = '\x73k-ant-supersecretvalue1234567890'\n<<<<<<< HEAD\n", encoding="utf-8"
    )
    service = ShipService(persist=False)
    plan = await service.plan(
        repo,
        title="Fix ship",
        body="Body",
        checks=[{"name": "version", "argv": ["git", "--version"]}],
        commit=True,
        push=False,
        pr=False,
    )
    body = plan["plan"]
    assert plan["status"] == "planned"
    assert body["branch"] == "feature/ship"
    assert body["baseBranch"] == "main"
    assert "a.txt" in body["changedFiles"] and "new.py" in body["changedFiles"]
    assert body["review"]["total"] > 0, "untracked secrets/conflict markers are reviewed"
    assert body["blockers"] == []
    assert body["checks"] == [{"name": "version", "argv": ["git", "--version"]}]
    assert _git(repo, "rev-parse", "HEAD") == body["headCommit"]
    assert _git(repo, "diff", "--cached", "--name-only") == "", "planning never stages files"
    # Digest is deterministic for identical state.
    plan2 = await service.plan(
        repo,
        title="Fix ship",
        body="Body",
        checks=[{"name": "version", "argv": ["git", "--version"]}],
        commit=True,
        push=False,
        pr=False,
    )
    assert plan2["digest"] == plan["digest"] != plan2["id"]
    with pytest.raises(ShipError, match="confirmation"):
        await service.execute(plan["id"], confirm=False, digest=plan["digest"])
    with pytest.raises(ShipError, match="digest"):
        await service.execute(plan["id"], confirm=True, digest="wrong")
    # Stale plan: mutate the repository after planning.
    (repo / "late.txt").write_text("late\n", encoding="utf-8")
    with pytest.raises(ShipError, match="stale"):
        await service.execute(plan["id"], confirm=True, digest=plan["digest"])
    (repo / "late.txt").unlink()
    # Execute the confirmed plan: check runs, commit succeeds using fixed argv.
    executed = await service.execute(plan["id"], confirm=True, digest=plan["digest"])
    assert executed["status"] == "committed"
    assert executed["result"]["commit"]
    assert [step["name"] + ":" + step["status"] for step in executed["result"]["steps"]] == [
        "checks:ok",
        "commit:ok",
    ]
    assert _git(repo, "log", "-1", "--pretty=%s") == "Fix ship"
    assert _git(repo, "status", "--porcelain") == ""
    # Re-executing a finished ship is refused.
    with pytest.raises(ShipError, match="not planned"):
        await service.execute(plan["id"], confirm=True, digest=plan["digest"])


@pytest.mark.asyncio
async def test_ship_failed_check_leaves_worktree_untouched_and_hooks_are_disabled(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature/checks")
    (repo / "b.txt").write_text("work\n", encoding="utf-8")
    service = ShipService(persist=False)
    plan = await service.plan(
        repo,
        title="Should not commit",
        checks=[{"name": "failing", "argv": ["git", "rev-parse", "--verify", "missing-ref"]}],
        commit=True,
    )
    result = await service.execute(plan["id"], confirm=True, digest=plan["digest"])
    assert result["status"] == "failed"
    assert result["result"]["failedStep"] == "checks"
    assert result["result"]["commit"] is None
    assert _git(repo, "rev-parse", "HEAD") == plan["plan"]["headCommit"]
    assert _git(repo, "diff", "--cached", "--name-only") == ""
    assert (repo / "b.txt").exists()
    # A repository pre-commit hook must not execute (core.hooksPath + --no-verify).
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    plan2 = await service.plan(repo, title="Hooks disabled", checks=[], commit=True)
    executed = await service.execute(plan2["id"], confirm=True, digest=plan2["digest"])
    assert executed["status"] == "committed"
    assert _git(repo, "log", "-1", "--pretty=%s") == "Hooks disabled"


@pytest.mark.asyncio
async def test_ship_push_and_pr_use_fixed_gh_argv_after_confirmation(
    tmp_path: Path, fake_gh: SimpleNamespace
) -> None:
    repo = _repo(tmp_path)
    remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "checkout", "-q", "-b", "feature/pr")
    (repo / "pr.txt").write_text("ship me\n", encoding="utf-8")
    service = ShipService(persist=False)
    plan = await service.plan(
        repo,
        title="Add PR file",
        body="Draft body",
        checks=[{"name": "status", "argv": ["git", "status", "--porcelain"]}],
        commit=True,
        push=True,
        pr=True,
        draft=True,
    )
    executed = await service.execute(plan["id"], confirm=True, digest=plan["digest"])
    assert executed["status"] == "pr_opened", executed
    assert executed["result"]["prUrl"] == "https://github.com/example/repo/pull/42"
    assert executed["result"]["commit"]
    branches = _git(remote, "branch", "--list").replace("*", "").split()
    assert "feature/pr" in branches
    invocations = [line for line in fake_gh.log.read_text(encoding="utf-8").splitlines() if line]
    argv = __import__("json").loads(invocations[0])
    assert argv[:3] == ["pr", "create", "--draft"]
    assert "--base" in argv and "--head" in argv and "feature/pr" in argv
    assert "--title" in argv and "Add PR file" in argv
    assert "--body" in argv and "Draft body" in argv
    assert "Add PR file" not in argv[0]  # argv array, never a single shell string
    # Simulated gh failure records failure after commit/push without pretending success.
    _git(repo, "checkout", "-q", "-b", "feature/fail-pr")
    (repo / "fail.txt").write_text("x\n", encoding="utf-8")
    fake_gh.fail_flag.write_text("1", encoding="utf-8")
    plan_fail = await service.plan(
        repo, title="PR fails", body="Body", checks=[], commit=True, push=True, pr=True
    )
    failed = await service.execute(plan_fail["id"], confirm=True, digest=plan_fail["digest"])
    assert failed["status"] == "failed"
    assert failed["result"]["failedStep"] == "pr"
    assert failed["result"]["commit"] and failed["result"]["pushed"] is True
    # "already exists" recovers the existing PR URL via gh pr list (fixed argv).
    fake_gh.fail_flag.unlink()
    _git(repo, "checkout", "-q", "-b", "feature/existing")
    (repo / "existing.txt").write_text("x\n", encoding="utf-8")
    plan_existing = await service.plan(
        repo, title="Existing", body="Body", checks=[], commit=True, push=True, pr=True
    )
    existing = await service.execute(
        plan_existing["id"], confirm=True, digest=plan_existing["digest"]
    )
    assert existing["status"] == "pr_opened"
    assert existing["result"]["prUrl"] == "https://github.com/example/repo/pull/42"


@pytest.mark.asyncio
async def test_ship_blockers_abort_and_worktree_source(
    tmp_path: Path, fake_gh: SimpleNamespace
) -> None:
    repo = _repo(tmp_path)
    service = ShipService(persist=False)
    # Default branch is refused as a ship head (blocker recorded, execute refuses).
    (repo / "b.txt").write_text("x\n", encoding="utf-8")
    plan_main = await service.plan(repo, title="Main", checks=[], commit=True)
    assert any("default branch" in blocker for blocker in plan_main["plan"]["blockers"])
    with pytest.raises(ShipError, match="default branch"):
        await service.execute(plan_main["id"], confirm=True, digest=plan_main["digest"])
    # Abort: planned -> aborted, then execute refuses.
    _git(repo, "checkout", "-q", "-b", "feature/abort")
    (repo / "abort.txt").write_text("x\n", encoding="utf-8")
    plan = await service.plan(repo, title="Abort", checks=[], commit=True)
    aborted = await service.abort(plan["id"])
    assert aborted["status"] == "aborted"
    with pytest.raises(ShipError, match="not planned"):
        await service.execute(plan["id"], confirm=True, digest=plan["digest"])
    # Invalid checks are refused at plan time (no shell interpretation).
    with pytest.raises(ShipError, match="shell interpreters"):
        await service.plan(repo, checks=[["sh", "-c", "echo hi"]])
    missing_title = await service.plan(
        repo, title="", body="", checks=[], commit=False, push=True, pr=True
    )
    assert any("title" in blocker for blocker in missing_title["plan"]["blockers"])
    with pytest.raises(ShipError, match="title"):
        await service.execute(missing_title["id"], confirm=True, digest=missing_title["digest"])
    # Ship directly from a retained worktree: plan diff covers worktree changes.
    manager = WorktreeManager()
    record = await manager.create(repo_root=repo, label="shipper", session_id="abcdabcd")
    wt_path = Path(record["worktree_path"])
    (wt_path / "wt.txt").write_text("from worktree\n", encoding="utf-8")
    wt_service = ShipService(persist=False, worktrees=manager)
    wt_plan = await wt_service.plan(
        wt_path,
        worktree_id=record["id"],
        title="Ship worktree",
        body="Body",
        checks=[{"name": "ok", "argv": ["git", "status", "--porcelain"]}],
        commit=True,
        push=False,
        pr=False,
    )
    assert wt_plan["worktreeId"] == record["id"]
    assert wt_plan["plan"]["changedFiles"] == ["wt.txt"]
    executed = await wt_service.execute(wt_plan["id"], confirm=True, digest=wt_plan["digest"])
    assert executed["status"] == "committed"
    assert _git(wt_path, "log", "-1", "--pretty=%s") == "Ship worktree"
    assert _git(repo, "log", "-1", "--pretty=%s") == "initial"  # main branch untouched
    cleaned = await manager.cleanup(record["id"], force_discard=True)
    assert cleaned["status"] == "removed"


@pytest.mark.asyncio
async def test_orchestrator_worktree_helpers_pin_child_and_finalize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from machina.core import orchestrator as orchestrator_module
    from machina.core.orchestrator import Orchestrator
    from machina.core.session import session_manager

    repo = _repo(tmp_path)
    (repo / "README.md").write_text("demo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "readme")
    parent = SimpleNamespace(
        id=__import__("uuid").uuid4(),
        state={"desktop_workspace_root": str(repo)},
    )
    child_id = __import__("uuid").uuid4()
    child = SimpleNamespace(id=child_id, agent_id="harness", state={})
    updates: list[dict] = []

    async def get_fresh(session_id):
        return parent if session_id == parent.id else None

    async def update_state_fields(session_id, fields):
        assert session_id == child_id
        updates.append(dict(fields))
        child.state.update(fields)

    async def no_events(*args, **kwargs):
        return None

    async def resolve_mode(_session_id):
        return "ask"

    monkeypatch.setattr(session_manager, "get_fresh", get_fresh)
    monkeypatch.setattr(session_manager, "update_state_fields", update_state_fields)
    monkeypatch.setattr(orchestrator_module, "_record_team_event", no_events)
    from machina.core import execution_context

    monkeypatch.setattr(execution_context, "configured_workspace", lambda: repo)
    orch = Orchestrator()
    record = await orch._maybe_create_worktree(child, parent.id, "build feature", True)
    assert record is not None and record["status"] == "active"
    path = Path(record["worktree_path"])
    assert child.state["desktop_workspace_root"] == str(path)
    assert child.state["delegation_worktree"]["branch"] == record["branch"]
    assert updates and updates[0]["delegation_worktree"]["id"] == record["id"]
    # Disabled policy creates nothing.
    assert await orch._maybe_create_worktree(child, parent.id, "x", False) is None
    # Paused child keeps its worktree retained; finalize reports clean removal otherwise.
    (path / "work.txt").write_text("dirty\n", encoding="utf-8")
    paused = await orch._finalize_worktree(record, child_id, parent.id, paused=True)
    assert paused["status"] == "retained"
    assert path.exists()
    final = await orch._finalize_worktree(record, child_id, parent.id)
    assert final["status"] == "retained"
    assert final["changedFiles"] == ["work.txt"]
    from machina.control_plane.worktrees import worktree_manager

    await worktree_manager.cleanup(record["id"], force_discard=True)
