"""Child-process environment and terminal invocation across platforms."""

from __future__ import annotations

import asyncio
import os

import pytest

from machina.core import shell_jobs
from machina.core.child_process import sanitized_env
from machina.core.config import config
from machina.permissions import shell as shell_parser
from machina.tools import builtins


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
