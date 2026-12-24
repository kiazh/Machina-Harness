"""Auto-update integration: fetch, fast-forward, and safe dirty-checkout skip."""

from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

from machina import update


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _repo_pair(tmp_path: Path, *, bump_version: bool = True, shallow: bool = False) -> Path:
    """A clean checkout one commit behind ``origin/main``."""
    remote = tmp_path / "remote"
    remote.mkdir()
    _git(remote, "init")
    _git(remote, "checkout", "-b", "main")
    _git(remote, "config", "user.email", "test@example.com")
    _git(remote, "config", "user.name", "Test")
    (remote / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    (remote / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "initial")

    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    _git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(remote, "remote", "add", "origin", str(origin))
    _git(remote, "push", "-u", "origin", "main")

    checkout = tmp_path / "checkout"
    clone_args = ["clone"]
    if shallow:
        clone_args += ["--depth", "1"]
    clone_args += [origin.as_uri() if shallow else str(origin), str(checkout)]
    _git(tmp_path, *clone_args)
    _git(checkout, "config", "user.email", "test@example.com")
    _git(checkout, "config", "user.name", "Test")

    if bump_version:
        (remote / "pyproject.toml").write_text(
            '[project]\nname = "fixture"\nversion = "99.0.0"\n', encoding="utf-8"
        )
    (remote / "app.py").write_text("value = 2\n", encoding="utf-8")
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "remote update")
    _git(remote, "push")
    return checkout


def _enable_tty(monkeypatch) -> None:
    class Tty:
        @staticmethod
        def isatty() -> bool:
            return True

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("MACHINA_AUTO_UPDATE", raising=False)
    monkeypatch.delenv("MACHINA_UPDATE_REEXEC", raising=False)
    monkeypatch.setenv("MACHINA_UPDATE_ALLOW_UNPINNED", "1")
    monkeypatch.setattr(update.sys, "stdout", Tty())


def _capture_exec(monkeypatch) -> list[tuple[str, list[str]]]:
    exec_calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(
        update.os, "execv", lambda executable, args: exec_calls.append((executable, args))
    )
    return exec_calls


def _skip_pip(monkeypatch) -> None:
    real_run = update._run

    def run(args, *, cwd, timeout):
        if args[0] == sys.executable:
            # Do not run pip during this test; the re-exec itself is the assertion.
            return subprocess.CompletedProcess(args, 0, "", "")
        return real_run(args, cwd=cwd, timeout=timeout)

    monkeypatch.setattr(update, "_run", run)


def test_update_fast_forwards_and_reexecs_the_new_entrypoint(monkeypatch, tmp_path: Path) -> None:
    checkout = _repo_pair(tmp_path)
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    monkeypatch.setattr(update.sys, "argv", ["machina", "--mode", "full"])
    exec_calls = _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update()

    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert 'version = "99.0.0"' in (checkout / "pyproject.toml").read_text(encoding="utf-8")
    assert len(exec_calls) == 1
    executable, args = exec_calls[0]
    assert executable == sys.executable
    assert args[:3] == [sys.executable, "-m", "machina"]
    assert args[3:] == ["--mode", "full"]


def test_update_reads_checkout_setting_from_another_workspace(monkeypatch, tmp_path: Path) -> None:
    checkout = _repo_pair(tmp_path)
    _enable_tty(monkeypatch)
    monkeypatch.delenv("MACHINA_UPDATE_ALLOW_UNPINNED")
    monkeypatch.delenv("MACHINA_ENV_FILE", raising=False)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    (checkout / ".git" / "info" / "exclude").write_text(".env\n", encoding="utf-8")
    (checkout / ".env").write_text("MACHINA_UPDATE_ALLOW_UNPINNED=1\n", encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".env").write_text("MACHINA_UPDATE_ALLOW_UNPINNED=0\n", encoding="utf-8")
    monkeypatch.chdir(workspace)
    _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update()

    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert "MACHINA_UPDATE_ALLOW_UNPINNED" not in update.os.environ


def test_update_fast_forwards_a_shallow_installer_clone(monkeypatch, tmp_path: Path) -> None:
    checkout = _repo_pair(tmp_path, shallow=True)
    assert update._is_shallow_repository(checkout)
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update()

    assert not update._is_shallow_repository(checkout)
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert 'version = "99.0.0"' in (checkout / "pyproject.toml").read_text(encoding="utf-8")
    assert len(exec_calls) == 1


def test_update_fast_forwards_commits_without_a_version_bump(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    checkout = _repo_pair(tmp_path, bump_version=False)
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update()

    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert 'version = "1.0.0"' in (checkout / "pyproject.toml").read_text(encoding="utf-8")
    assert len(exec_calls) == 1
    assert "1 new commit" in capsys.readouterr().err


def test_update_never_pulls_a_dirty_checkout(monkeypatch, tmp_path: Path, capsys) -> None:
    checkout = _repo_pair(tmp_path)
    (checkout / "local-work.txt").write_text("uncommitted\n", encoding="utf-8")
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)

    update.auto_update()

    assert not exec_calls
    assert "local changes" in capsys.readouterr().err
    assert '"1.0.0"' in (checkout / "pyproject.toml").read_text(encoding="utf-8")
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_update_reports_when_checkout_is_current(monkeypatch, tmp_path: Path, capsys) -> None:
    checkout = _repo_pair(tmp_path)
    _git(checkout, "pull", "--ff-only")
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)

    update.auto_update()

    assert not exec_calls
    assert "up to date" in capsys.readouterr().err


def test_update_refuses_a_short_pin_and_keeps_the_checkout(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    checkout = _repo_pair(tmp_path)
    _enable_tty(monkeypatch)
    monkeypatch.delenv("MACHINA_UPDATE_ALLOW_UNPINNED", raising=False)
    monkeypatch.setenv("MACHINA_UPDATE_PIN", "abc1234")
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update()

    assert not exec_calls
    assert "full 40-character" in capsys.readouterr().err
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_update_never_fast_forwards_over_local_commits(monkeypatch, tmp_path: Path, capsys) -> None:
    checkout = _repo_pair(tmp_path)
    (checkout / "local-work.txt").write_text("local\n", encoding="utf-8")
    _git(checkout, "add", "local-work.txt")
    _git(checkout, "commit", "-m", "local work")
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)

    update.auto_update()

    assert not exec_calls
    assert "local commits" in capsys.readouterr().err
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert '"1.0.0"' in (checkout / "pyproject.toml").read_text(encoding="utf-8")


def test_update_reexec_guard_skips_the_duplicate_check(monkeypatch, capsys) -> None:
    _enable_tty(monkeypatch)
    monkeypatch.setenv("MACHINA_UPDATE_REEXEC", "1")

    def fail_run(args, *, cwd, timeout):
        raise AssertionError("the re-exec child must not call git again")

    monkeypatch.setattr(update, "_run", fail_run)
    exec_calls = _capture_exec(monkeypatch)

    update.auto_update()

    assert not exec_calls
    assert capsys.readouterr().err == ""
    assert "MACHINA_UPDATE_REEXEC" not in update.os.environ


def test_update_spinner_animates_and_finishes(monkeypatch) -> None:
    class TtyStream:
        encoding = "utf-8"

        def __init__(self) -> None:
            self.value = ""

        @staticmethod
        def isatty() -> bool:
            return True

        def write(self, value: str) -> None:
            self.value += value

        @staticmethod
        def flush() -> None:
            pass

    stream = TtyStream()
    monkeypatch.setattr(update.sys, "stderr", stream)

    spinner = update._UpdateSpinner("Checking for updates...").start()
    deadline = time.monotonic() + 2.0
    while "\r" not in stream.value and time.monotonic() < deadline:
        time.sleep(0.02)
    spinner.finish("Machina is up to date.")

    assert "\r" in stream.value
    assert "Machina is up to date." in stream.value
    assert spinner._thread is None


def test_update_scene_shows_the_phase_and_version_delta(monkeypatch) -> None:
    class TtyStream:
        encoding = "utf-8"

        def __init__(self) -> None:
            self.value = ""

        @staticmethod
        def isatty() -> bool:
            return True

        def write(self, value: str) -> None:
            self.value += value

        @staticmethod
        def flush() -> None:
            pass

    stream = TtyStream()
    monkeypatch.setattr(update.sys, "stderr", stream)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.delenv("NO_COLOR", raising=False)

    spinner = update._UpdateSpinner("Fetching origin/main", "checking for new commits")
    spinner.set("Updating checkout", "2 new commits · v1.0.0 -> v2.0.0")
    spinner._render()
    spinner.finish("Updated Machina (2 new commits).", "success")

    plain = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", stream.value)
    assert "MACHINA" in plain
    assert "Updating checkout" in plain
    assert "2 new commits" in plain
    assert "Updated Machina (2 new commits)." in plain


def test_explicit_update_ignores_the_launch_cache_and_does_not_reexec(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    checkout = _repo_pair(tmp_path)
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update(force=True)

    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert not exec_calls, "an explicit update leaves the restart to the user"
    err = capsys.readouterr().err
    assert "Updated Machina" in err
    assert "Restart Machina" in err


def test_explicit_update_ignores_the_disable_switch(monkeypatch, tmp_path: Path) -> None:
    checkout = _repo_pair(tmp_path)
    _enable_tty(monkeypatch)
    monkeypatch.setenv("MACHINA_AUTO_UPDATE", "0")
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update(force=True)

    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"


def test_every_launch_checks_origin_again(monkeypatch, tmp_path: Path) -> None:
    checkout = _repo_pair(tmp_path)
    _enable_tty(monkeypatch)
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    exec_calls = _capture_exec(monkeypatch)
    _skip_pip(monkeypatch)

    update.auto_update()
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    monkeypatch.delenv("MACHINA_UPDATE_REEXEC", raising=False)

    remote = tmp_path / "remote"
    (remote / "app.py").write_text("value = 3\n", encoding="utf-8")
    _git(remote, "add", "app.py")
    _git(remote, "commit", "-m", "second remote update")
    _git(remote, "push")

    update.auto_update()

    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 3\n"
    assert len(exec_calls) == 2, "each launch checks and restarts on a new commit"


def test_rollback_restores_the_recorded_commit(monkeypatch, tmp_path: Path, capsys) -> None:
    checkout = _repo_pair(tmp_path)
    previous = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    _git(checkout, "pull", "--ff-only")
    updated = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    update._write_update_state(
        checkout,
        previous_commit=previous,
        updated_commit=updated,
        previous_version="1.0.0",
    )
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)

    assert update.rollback() is True
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert "Rolled back" in capsys.readouterr().err
    assert update._read_update_state(checkout) is None


def test_rollback_refuses_a_dirty_checkout(monkeypatch, tmp_path: Path, capsys) -> None:
    checkout = _repo_pair(tmp_path)
    previous = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    _git(checkout, "pull", "--ff-only")
    updated = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    update._write_update_state(
        checkout,
        previous_commit=previous,
        updated_commit=updated,
        previous_version="1.0.0",
    )
    (checkout / "app.py").write_text("local work\n", encoding="utf-8")
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)

    assert update.rollback() is False
    assert "local changes" in capsys.readouterr().err
    assert (checkout / "app.py").read_text(encoding="utf-8") == "local work\n"


def test_rollback_refuses_when_head_moved_after_the_update(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    checkout = _repo_pair(tmp_path)
    previous = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    _git(checkout, "pull", "--ff-only")
    update._write_update_state(
        checkout,
        previous_commit=previous,
        updated_commit="f" * 40,
        previous_version="1.0.0",
    )
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)

    assert update.rollback() is False
    assert "HEAD no longer matches" in capsys.readouterr().err


def test_rollback_refuses_when_previous_commit_is_missing(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    checkout = _repo_pair(tmp_path)
    _git(checkout, "pull", "--ff-only")
    updated = _git(checkout, "rev-parse", "HEAD").stdout.strip()
    update._write_update_state(
        checkout,
        previous_commit="0" * 40,
        updated_commit=updated,
        previous_version="1.0.0",
    )
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)

    assert update.rollback() is False
    assert "previous commit is no longer present" in capsys.readouterr().err


def test_fetch_creates_origin_main_for_a_tag_pinned_installer_clone(
    tmp_path: Path,
) -> None:
    remote = tmp_path / "remote"
    remote.mkdir()
    _git(remote, "init")
    _git(remote, "checkout", "-b", "main")
    _git(remote, "config", "user.email", "test@example.com")
    _git(remote, "config", "user.name", "Test")
    (remote / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "1.0.0"\n', encoding="utf-8"
    )
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "initial")
    _git(remote, "tag", "v-test")

    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", str(origin))
    _git(origin, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(remote, "remote", "add", "origin", str(origin))
    _git(remote, "push", "-u", "origin", "main", "--tags")

    checkout = tmp_path / "tag-checkout"
    _git(tmp_path, "clone", "--depth", "1", "--branch", "v-test", str(origin), str(checkout))
    assert (
        subprocess.run(
            ["git", "rev-parse", "origin/main"],
            cwd=checkout,
            capture_output=True,
        ).returncode
        != 0
    )

    (remote / "app.py").write_text("value = 2\n", encoding="utf-8")
    _git(remote, "add", ".")
    _git(remote, "commit", "-m", "advance main")
    _git(remote, "push")
    remote_head = _git(remote, "rev-parse", "HEAD").stdout.strip()

    result = update._fetch_origin(checkout)

    assert result is not None and result.returncode == 0
    assert _git(checkout, "rev-parse", "origin/main").stdout.strip() == remote_head


def _background_env(monkeypatch, tmp_path: Path, env_text: str = "") -> Path:
    env_file = tmp_path / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))
    for name in (
        "MACHINA_AUTO_UPDATE",
        "MACHINA_SERVICE_AUTO_UPDATE",
        "MACHINA_INSTALL_DIR",
        "MACHINA_LAUNCHER",
        "MACHINA_NODE",
        "MACHINA_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    return env_file


def test_background_update_delegates_to_launcher_and_reports_new_version(
    monkeypatch, tmp_path: Path
) -> None:
    _background_env(monkeypatch, tmp_path)
    launcher = tmp_path / "machina.cjs"
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_LAUNCHER", str(launcher))
    monkeypatch.setenv("MACHINA_NODE", "/usr/bin/node")
    monkeypatch.setenv("MACHINA_SERVICE_AUTO_UPDATE", "1")
    monkeypatch.setattr(update, "_repo_root", lambda: None)
    calls: list[list[str]] = []

    def fake_run(args, *, cwd, timeout):
        calls.append(list(args))
        if args[-1] == "update":
            return subprocess.CompletedProcess(args, 0, "Updated Machina v2.10.19 -> v99.0.0\n", "")
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, "Machina 99.0.0\n", "")
        raise AssertionError(args)

    monkeypatch.setattr(update, "_run", fake_run)

    assert update.auto_update_background() == "99.0.0"
    assert calls == [
        ["/usr/bin/node", str(launcher), "update"],
        ["/usr/bin/node", str(launcher), "--version"],
    ]


def test_background_update_respects_disable_settings(monkeypatch, tmp_path: Path) -> None:
    _background_env(monkeypatch, tmp_path, "MACHINA_AUTO_UPDATE=0\n")
    launcher = tmp_path / "machina.cjs"
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_LAUNCHER", str(launcher))
    monkeypatch.setenv("MACHINA_NODE", "/usr/bin/node")
    monkeypatch.setattr(update, "_repo_root", lambda: None)
    monkeypatch.setattr(
        update,
        "_run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("update ran")),
    )

    assert update.auto_update_background() is None

    _background_env(monkeypatch, tmp_path)
    monkeypatch.setenv("MACHINA_LAUNCHER", str(launcher))
    monkeypatch.setenv("MACHINA_NODE", "/usr/bin/node")
    monkeypatch.setenv("MACHINA_SERVICE_AUTO_UPDATE", "off")
    assert update.auto_update_background() is None


def test_background_update_old_launcher_child_guard_still_allows_env_file(
    monkeypatch, tmp_path: Path
) -> None:
    _background_env(monkeypatch, tmp_path, "# MACHINA_AUTO_UPDATE=1\n")
    monkeypatch.setenv("MACHINA_AUTO_UPDATE", "0")
    monkeypatch.setenv("MACHINA_INSTALL_DIR", str(tmp_path / "package-install" / "2.10.20"))

    assert update._background_auto_update_enabled(tmp_path) is True


def test_discover_package_launcher_skips_shell_shim_and_finds_node_launcher(
    monkeypatch, tmp_path: Path
) -> None:
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    shim = shim_dir / "machina"
    shim.write_text('#!/usr/bin/env sh\nexec "/tmp/runtime/machina" "$@"\n', encoding="utf-8")
    launcher_dir = tmp_path / "launcher"
    launcher_dir.mkdir()
    launcher = launcher_dir / "machina"
    launcher.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_NODE", "/usr/bin/node")
    monkeypatch.setenv("PATH", f"{shim_dir}{update.os.pathsep}{launcher_dir}")

    assert update._discover_package_launcher() == ["/usr/bin/node", str(launcher.resolve())]


def test_background_update_fast_forwards_checkout_without_restart_message(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    checkout = _repo_pair(tmp_path)
    _background_env(monkeypatch, tmp_path, "MACHINA_UPDATE_ALLOW_UNPINNED=1\n")
    monkeypatch.setattr(update, "_repo_root", lambda: checkout)
    monkeypatch.setattr(update, "_package_launcher_command", lambda: None)
    monkeypatch.setattr(update, "_discover_package_launcher", lambda: None)
    _skip_pip(monkeypatch)

    assert update.auto_update_background() == "99.0.0"
    assert (checkout / "app.py").read_text(encoding="utf-8") == "value = 2\n"
    assert "Restart Machina" not in capsys.readouterr().err


def test_service_auto_updater_restarts_after_update(monkeypatch, tmp_path: Path) -> None:
    updater = update.ServiceAutoUpdater()
    monkeypatch.setenv("MACHINA_SERVICE_MANAGED", "1")
    monkeypatch.setenv("MACHINA_AUTO_UPDATE_INITIAL_DELAY_SECONDS", "0")
    monkeypatch.setenv("MACHINA_AUTO_UPDATE_INTERVAL_SECONDS", "0")
    monkeypatch.setattr(update, "auto_update_background", lambda: "99.0.0")
    monkeypatch.setattr(
        update,
        "_restart_target",
        lambda version: (["new-machina", "service", "restart"], {"MACHINA_UI_DIR": "/new/ui"}),
    )
    calls: list[tuple[list[str], dict]] = []

    def fake_popen(command, **kwargs):
        calls.append((list(command), kwargs))
        return object()

    monkeypatch.setattr(update.subprocess, "Popen", fake_popen)

    assert updater.start() is True
    assert updater._thread is not None
    updater._thread.join(timeout=2)
    assert not updater._thread.is_alive()
    assert len(calls) == 1
    command, kwargs = calls[0]
    assert command == ["new-machina", "service", "restart"]
    assert kwargs["env"]["MACHINA_UI_DIR"] == "/new/ui"
    assert kwargs["stdin"] == update.subprocess.DEVNULL
    assert kwargs["stdout"] == update.subprocess.DEVNULL
    assert kwargs["stderr"] == update.subprocess.DEVNULL
    if update.os.name == "nt":
        assert kwargs["creationflags"]
    else:
        assert kwargs["start_new_session"] is True


def test_service_auto_updater_requires_managed_service(monkeypatch) -> None:
    monkeypatch.delenv("MACHINA_SERVICE_MANAGED", raising=False)

    assert update.ServiceAutoUpdater().start() is False


def test_restart_target_prefers_installed_runtime_with_env_overrides(
    monkeypatch, tmp_path: Path
) -> None:
    home = tmp_path / ".machina"
    checkout = home / "package-install" / "99.0.0"
    executable = update._runtime_executable(checkout)
    executable.parent.mkdir(parents=True)
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("MACHINA_HOME", str(home))
    monkeypatch.setattr(update, "_repo_root", lambda: None)

    target = update._restart_target("99.0.0")

    assert target is not None
    command, overrides = target
    assert command == [str(executable), "service", "restart"]
    assert overrides == {
        "MACHINA_UI_DIR": str(checkout / "ui"),
        "MACHINA_INSTALL_DIR": str(checkout),
    }
