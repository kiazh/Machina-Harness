"""SWE issue-repair prompt protocol and project-environment preservation."""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest

from machina.core import shell_jobs
from machina.core.assembler import PromptAssembler
from machina.core.child_process import sanitized_env
from machina.core.config import config
from machina.core.continuity import build_context_messages
from machina.core.models import Session
from machina.core.playbooks import PLAYBOOKS, task_playbook
from machina.core.prompt import build_system_prompt
from machina.permissions import shell as shell_parser
from machina.soulspec.schema import SoulSpec
from machina.tools import builtins


def _soul_spec() -> SoulSpec:
    return SoulSpec(
        name="t",
        persona=SoulSpec.Persona(name="t", system_prompt="CORE IDENTITY"),
    )


def _build(message: str) -> str:
    session = Session(id=uuid.uuid4())
    session.context_budget = 8000
    return build_system_prompt(
        _soul_spec(),
        None,
        session,
        message,
        [],
        None,
        "skipped",
        {},
        [],
        set(),
    )


def test_bug_fix_playbook_is_selected_for_a_code_issue() -> None:
    protocol = task_playbook("Fix the failing test in src/app.py")
    assert "Harness playbook: bug fix" in protocol
    assert "first wrong decision" in protocol
    assert "smallest source change" in protocol
    assert "evidence" in protocol
    assert len(protocol) < 1200


def test_playbooks_are_small_and_distinct() -> None:
    assert all(text and len(text) < 1200 for text in PLAYBOOKS.values())
    assert len(set(PLAYBOOKS.values())) == len(PLAYBOOKS)


def test_no_playbook_for_greeting_or_plain_read() -> None:
    assert task_playbook("hello") == ""
    assert task_playbook("Read README.md and reply with its first heading") == ""


def test_playbook_is_added_to_issue_prompts() -> None:
    assert "Harness playbook: feature" in _build("pytest --collect-only needs a shortcut")
    assert "Harness playbook: bug fix" in _build("Fix the traceback in src/app.py")


def test_playbook_selection_is_deterministic() -> None:
    assert "bug fix" in task_playbook("Fix the crash in app.py")
    assert "feature" in task_playbook("Add a --json flag to export")
    assert "refactor" in task_playbook("Refactor the session store")
    assert "performance" in task_playbook("Make the export 50% faster")
    assert "review" in task_playbook("Review this PR for correctness")
    assert "research" in task_playbook("Research the best approach and cite sources")
    assert "complex" in task_playbook("Plan a multi-phase migration across the codebase")


def test_harness_playbook_tool_lists_and_returns_a_playbook() -> None:
    from machina.tools.harness import harness_playbook
    from machina.tools.tool_loader import tool_load

    assert "harness_playbook" in tool_load()
    listed = asyncio.run(harness_playbook())
    assert "bug-fix:" in listed
    text = asyncio.run(harness_playbook("bug-fix"))
    assert "Harness playbook: bug fix" in text


def test_playbook_survives_system_prompt_truncation() -> None:
    protocol = task_playbook("Fix the failing test in src/app.py")
    messages = build_context_messages(
        "PERSONA " * 10000,
        None,
        [],
        PromptAssembler(),
        None,
        [],
        [],
        "q",
        0,
        [],
        8000,
        required_tail=protocol,
    )
    assert "Harness playbook: bug fix" in messages[0]["content"]
    assert "first wrong decision" in messages[0]["content"]


def test_sanitized_env_preserves_project_pythonpath(monkeypatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "src")
    monkeypatch.setenv("VIRTUAL_ENV", "venv")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    env = sanitized_env()
    assert env["PYTHONPATH"] == "src"
    assert env["VIRTUAL_ENV"] == "venv"
    assert env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


@pytest.mark.skipif(os.name != "nt", reason="Git Bash PATH is Windows-specific")
def test_git_bash_adds_unix_tool_directory_to_child_path(tmp_path, monkeypatch) -> None:
    git = tmp_path / "Git"
    bin_dir = git / "bin"
    usr_bin = git / "usr" / "bin"
    bin_dir.mkdir(parents=True)
    usr_bin.mkdir(parents=True)
    (bin_dir / "bash.exe").write_text("", encoding="utf-8")
    monkeypatch.setenv("MACHINA_GIT_BASH", str(bin_dir / "bash.exe"))
    monkeypatch.setenv("PATH", r"C:\Windows\system32")

    from machina.tools.terminal import _sanitized_env

    env = _sanitized_env()
    assert str(usr_bin) in env["PATH"].split(os.pathsep)


def test_windows_launch_args_resolve_against_child_path(monkeypatch) -> None:
    monkeypatch.setattr(
        shell_jobs.shutil,
        "which",
        lambda name, path=None: rf"C:\task-venv\Scripts\{name}.exe" if name == "python" else None,
    )
    args = shell_jobs._resolve_windows_launch_args(
        ["python", "-m", "pytest"], {"PATH": r"C:\task-venv\Scripts"}, windows=True
    )
    assert args == [r"C:\task-venv\Scripts\python.exe", "-m", "pytest"]
    assert shell_jobs._resolve_windows_launch_args(["python"], {}, windows=False) == ["python"]


def test_terminal_parser_can_use_posix_shell_on_windows(monkeypatch) -> None:
    monkeypatch.setattr(shell_parser.os, "name", "nt")
    monkeypatch.setattr(
        shell_parser,
        "_bash_executable",
        lambda: r"C:\Program Files\Git\bin\bash.exe",
    )
    monkeypatch.setenv("MACHINA_TERMINAL_SHELL", "bash")
    parsed = shell_parser.parse_terminal_command("python -m pytest; echo done")
    assert parsed.argv == [
        r"C:\Program Files\Git\bin\bash.exe",
        "-c",
        "python -m pytest; echo done",
    ]
    assert parsed.shell == "bash"


def test_terminal_parser_keeps_cmd_when_posix_shell_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(shell_parser.os, "name", "nt")
    monkeypatch.setattr(shell_parser, "_bash_executable", lambda: None)
    monkeypatch.setenv("MACHINA_TERMINAL_SHELL", "bash")
    parsed = shell_parser.parse_terminal_command("python -m pytest; echo done")
    assert parsed.argv[:4] == ["cmd.exe", "/d", "/s", "/c"]
    assert parsed.shell == "cmd"


def test_search_files_is_recursive(monkeypatch, tmp_path) -> None:
    root = tmp_path / "workspace"
    nested = root / "src" / "pkg"
    nested.mkdir(parents=True)
    (nested / "module.py").write_text("needle = 1\n", encoding="utf-8")
    monkeypatch.setattr(config, "workspace_root", str(root))

    result = asyncio.run(builtins.search_files("needle", "."))

    assert "Found 1 matches:" in result
    assert "src" in result and "pkg" in result and "module.py:1" in result


def test_search_files_accepts_a_file_path(monkeypatch, tmp_path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "plan.md").write_text("accent color\nspacing\n", encoding="utf-8")
    monkeypatch.setattr(config, "workspace_root", str(root))

    result = asyncio.run(builtins.search_files("accent|color", "plan.md", file_glob="plan.md"))

    assert "plan.md:1" in result
