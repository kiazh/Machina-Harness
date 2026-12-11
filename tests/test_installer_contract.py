"""The installer and release workflow keep their fail-closed contracts."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _run_helper_snippet(tmp_path, body: str, extra_env=None):
    """Source tools/install-helpers.sh and run a shell snippet with mocks."""
    helpers = ROOT / "tools" / "install-helpers.sh"
    script = 'set -u\n. "$1"\nlog() { :; }\nwarn() { :; }\n' + body
    return subprocess.run(
        ["bash", "-c", script, "bash", str(helpers)],
        cwd=str(tmp_path),
        env={**os.environ, **(extra_env or {})},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_npm_launcher_defers_first_run_to_the_guided_wizard() -> None:
    script = (ROOT / "distribution/npm/bin/machina.cjs").read_text(encoding="utf-8")

    assert "const hadConfig = existsSync(env.MACHINA_ENV_FILE) && pendingState === null;" in script
    assert "await acquireSetupLock(lock);" in script
    assert 'args.push("--wizard")' in script
    assert "guidedArgs(setupArgs)" in script
    assert 'if (!hadConfig && args[0] !== "doctor")' in script
    assert 'installArgs.push("--skip-init")' in script
    assert "MACHINA_SKIP_INIT" in script
    assert "if (explicitSetup && !launchAfterInstall) return 0;" in script


@pytest.mark.skipif(os.name == "nt" or not shutil.which("node"), reason="requires Node and POSIX")
def test_npm_launcher_resumes_the_wizard_without_reinstalling(tmp_path) -> None:
    npm = ROOT / "distribution/npm"
    version = json.loads((npm / "package.json").read_text(encoding="utf-8"))["version"]
    checkout = tmp_path / "package-install" / version
    executable = checkout / ".venv" / "bin" / "machina"
    executable.parent.mkdir(parents=True)
    executable.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$MACHINA_HOME/calls"\nexit "$FAKE_SETUP_STATUS"\n'
    )
    executable.chmod(0o755)
    (checkout / "install.sh").write_text(
        'printf "%s\\n" "$*" >> "$MACHINA_HOME/calls"\ntouch "$MACHINA_ENV_FILE"\n'
    )
    cmd = ["node", str(npm / "bin/machina.cjs"), "install", "--non-interactive"]
    env = {**os.environ, "MACHINA_HOME": str(tmp_path), "MACHINA_ENV_FILE": str(tmp_path / ".env")}
    first = subprocess.run(cmd, env={**env, "FAKE_SETUP_STATUS": "7"}, timeout=10)
    assert first.returncode == 7
    assert not (checkout / ".package-setup-complete").exists()
    second = subprocess.run(cmd, env={**env, "FAKE_SETUP_STATUS": "0"}, timeout=10)
    assert second.returncode == 0
    assert (checkout / ".package-setup-complete").exists()
    assert not (checkout / ".package-setup-pending").exists()
    assert (tmp_path / "calls").read_text().splitlines() == [
        "--yes --no-shell-rc --interop none --skip-init",
        "setup --non-interactive",
        "setup --non-interactive",
    ]


@pytest.mark.skipif(os.name == "nt" or not shutil.which("node"), reason="requires Node and POSIX")
def test_npm_uninstall_never_bootstraps_and_can_use_an_older_runtime(tmp_path) -> None:
    npm = ROOT / "distribution/npm"
    cmd = ["node", str(npm / "bin/machina.cjs"), "uninstall"]
    root = tmp_path / "home"
    env = {**os.environ, "MACHINA_HOME": str(root)}
    empty = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
    assert empty.returncode == 0, empty.stderr
    assert "no installed runtime" in empty.stdout
    assert not root.exists()

    checkout = root / "package-install" / "1.0.0"
    executable = checkout / ".venv" / "bin" / "machina"
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/sh\nprintf "%s\\n" "$*" "$MACHINA_INSTALL_DIR"\n')
    executable.chmod(0o755)
    installed = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=10)
    assert installed.returncode == 0, installed.stderr
    assert installed.stdout.splitlines() == ["uninstall", str(checkout)]
    assert tuple(checkout.parent.iterdir()) == (checkout,)


def test_installer_skip_init_does_not_run_a_misleading_doctor() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")

    marker = 'if [ "$SKIP_INIT" = "1" ]; then\n  log "Skipping doctor until guided Setup'
    assert marker in script
    assert '"$MACHINA_BIN" doctor || true' in script

    windows = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "Skipping doctor until guided Setup provisions the database" in windows
    assert windows.count("& $machina doctor") == 1


def test_installer_fails_when_schema_is_not_ready() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")

    marker = 'if [ "$INIT_STATE" = "failed" ] || [ "$SETUP_STATE" = "failed" ]; then'
    assert marker in script
    block = script.split(marker, 1)[1].split("\nfi", 1)[0]
    assert "exit 1" in block
    assert "NOT created" in block


def test_windows_env_is_secured_before_secret_writes() -> None:
    script = (ROOT / "install.ps1").read_text(encoding="utf-8")
    protect = script.split("function Protect-EnvFile", 1)[1].split("function Set-EnvValue", 1)[0]
    assert "throw" in protect
    assert "Write-Warn" not in protect
    assert "/reset" in protect
    assert "S-1-5-18" in protect
    assert "S-1-5-32-544" in protect

    set_env = script.split("function Set-EnvValue", 1)[1].split("function New-HexSecret", 1)[0]
    secure = set_env.index("Protect-EnvFile $Path")
    first_write = set_env.index("Set-Content")
    assert secure < first_write
    assert set_env.index("Protect-EnvFile $temp") < first_write
    assert "Move-Item" in set_env


def test_docker_password_alignment_uses_stdin_not_psql_variables() -> None:
    shell = (ROOT / "tools/install-helpers.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")

    assert ":'pwd'" not in shell
    assert ":'pwd'" not in powershell
    assert "docker exec -i" in shell
    assert "docker exec -i" in powershell


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX installer fixture")
@pytest.mark.parametrize(
    ("option", "calls"),
    [
        ("--no-docker-db", ["init:0", "setup:0", "doctor:0"]),
        ("--no-auto-db", ["init:0", "setup:0", "doctor:0"]),
        # --skip-init defers doctor until guided Setup owns the database.
        ("--skip-init", []),
    ],
)
def test_installer_passes_database_opt_out_to_cli(tmp_path, option, calls) -> None:
    checkout = tmp_path / "checkout"
    bin_dir = checkout / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("machina", "ui", "tools"):
        (checkout / name).mkdir()
    (checkout / "pyproject.toml").touch()
    shutil.copyfile(ROOT / "tools/install-helpers.sh", checkout / "tools/install-helpers.sh")
    (checkout / ".env.example").write_text(
        "DATABASE_URL=postgresql://localhost/machina\n"
        "MACHINA_API_KEY=test\nMACHINA_PROVENANCE_KEY=test\nMACHINA_OAUTH_MASTER_KEY=test\n"
    )
    venv_python = bin_dir / "python"
    venv_python.write_text('#!/bin/sh\nif [ "$1" = "-c" ]; then echo 1; fi\n')
    venv_python.chmod(0o755)
    machina = bin_dir / "machina"
    machina.write_text('#!/bin/sh\nprintf "%s:%s\\n" "$1" "$MACHINA_DB_MANAGE" >> "$CALLS"\n')
    machina.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    call_log = tmp_path / "calls"

    result = subprocess.run(
        [
            "bash",
            str(ROOT / "install.sh"),
            "--dir",
            str(checkout),
            "--no-ui",
            "--no-shell-rc",
            "--interop",
            "none",
            "--yes",
            option,
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(home),
            "MACHINA_ENV_FILE": str(checkout / ".env"),
            "MACHINA_DB_MANAGE": "auto",
            "MACHINA_NO_OPENCLI": "1",
            "CALLS": str(call_log),
        },
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    actual = call_log.read_text().splitlines() if call_log.exists() else []
    assert actual == calls


def test_noninteractive_setup_preserves_existing_values(tmp_path, monkeypatch) -> None:
    env_file = tmp_path / ".env"
    original = (
        "DATABASE_URL=postgresql://custom:secret@db.internal:5432/keep\n"
        "MACHINA_API_KEY=custom-api-key\n"
        "MACHINA_MODEL=openrouter/free\n"
    )
    env_file.write_text(original, encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))

    from machina.cli import maintenance

    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI: test")
    monkeypatch.setattr(maintenance, "reload_environment_file", lambda _target: None)
    maintenance.setup(
        force=False,
        non_interactive=True,
        interop_mode="none",
        skip_init=True,
    )

    assert env_file.read_text(encoding="utf-8") == original


def test_noninteractive_setup_fills_only_a_missing_database_url(tmp_path, monkeypatch) -> None:
    from dotenv import dotenv_values

    env_file = tmp_path / ".env"
    env_file.write_text("MACHINA_MODEL=keep-me\n", encoding="utf-8")
    monkeypatch.setenv("MACHINA_ENV_FILE", str(env_file))

    from machina.cli import maintenance

    monkeypatch.setattr(maintenance, "_setup_opencli_line", lambda: "OpenCLI: test")
    monkeypatch.setattr(maintenance, "reload_environment_file", lambda _target: None)
    maintenance.setup(
        force=False,
        non_interactive=True,
        interop_mode="none",
        skip_init=True,
    )

    values = dotenv_values(env_file)
    assert values["MACHINA_MODEL"] == "keep-me"
    assert values["DATABASE_URL"] == "postgresql://postgres:postgres@localhost:5432/machina"


def test_installer_autoconfigure_uses_noninteractive_setup(tmp_path) -> None:
    fake = tmp_path / "machina"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$SETUP_CALLS"\nexit "${FAKE_RC:-0}"\n')
    fake.chmod(0o755)
    calls = tmp_path / "calls"

    ok = _run_helper_snippet(
        tmp_path,
        "installer_autoconfigure\n",
        {"MACHINA_BIN": str(fake), "SETUP_CALLS": str(calls)},
    )
    assert ok.returncode == 0, ok.stderr
    assert calls.read_text().strip() == "setup --non-interactive --skip-init --interop none"

    failed = _run_helper_snippet(
        tmp_path,
        "if installer_autoconfigure; then echo OK; else echo FAILED; fi\n",
        {"MACHINA_BIN": str(fake), "SETUP_CALLS": str(calls), "FAKE_RC": "1"},
    )
    assert failed.returncode == 0, failed.stderr
    assert "FAILED" in failed.stdout


def test_installer_launch_policy_requires_a_terminal_and_interactive_mode(tmp_path) -> None:
    script = (
        'check() { if installer_should_launch "$@"; then echo T; else echo F; fi; }\n'
        "check 0 0 1 1 1\n"
        "check 1 0 1 1 1\n"
        "check 0 1 1 1 1\n"
        "check 0 0 0 0 1\n"
        "check 0 0 0 0 0\n"
    )
    proc = _run_helper_snippet(tmp_path, script)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == ["T", "F", "F", "T", "F"]


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX shell fixture")
def test_installer_finish_ready_execs_only_for_interactive_tty(tmp_path) -> None:
    fake = tmp_path / "machina"
    fake.write_text("#!/bin/sh\necho TUI-RAN\nexit 7\n")
    fake.chmod(0o755)
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    (shim_dir / "machina").write_text("#!/bin/sh\n")

    def finish(*args: str):
        return _run_helper_snippet(
            tmp_path,
            "installer_finish_ready " + " ".join(f'"{arg}"' for arg in args) + "\n",
        )

    launched = finish("0", "0", "1", "1", "1", "1", str(shim_dir), str(fake))
    assert launched.returncode == 7, launched.stderr
    assert "TUI-RAN" in launched.stdout

    for args in (
        ("1", "0", "1", "1", "1", "1", str(shim_dir), str(fake)),
        ("0", "1", "1", "1", "1", "1", str(shim_dir), str(fake)),
        ("0", "0", "0", "0", "0", "1", str(shim_dir), str(fake)),
    ):
        proc = finish(*args)
        assert proc.returncode == 0, proc.stderr
        assert "TUI-RAN" not in proc.stdout
        assert "Machina is ready. Start it with:" in proc.stdout
        assert "  machina" in proc.stdout

    path_fix = finish("0", "0", "0", "0", "0", "0", str(shim_dir), str(fake))
    assert path_fix.returncode == 0, path_fix.stderr
    assert f'export PATH="{shim_dir}:$PATH"' in path_fix.stdout
    assert "  machina" in path_fix.stdout


def test_installer_next_steps_are_one_action_for_incomplete_installs(tmp_path) -> None:
    skipped = _run_helper_snippet(tmp_path, "installer_next_steps skipped /checkout/README.md\n")
    assert skipped.returncode == 0, skipped.stderr
    assert skipped.stdout.count("Next action") == 1
    assert "machina init" in skipped.stdout
    assert "machina setup" not in skipped.stdout
    assert "machina doctor" not in skipped.stdout
    assert "machina chat" not in skipped.stdout

    failed = _run_helper_snippet(tmp_path, "installer_next_steps failed /checkout/README.md\n")
    assert failed.returncode == 0, failed.stderr
    assert failed.stdout.count("Next action") == 1
    assert "re-run this installer" in failed.stdout
    assert "machina setup" not in failed.stdout
    assert "machina doctor" not in failed.stdout


def test_installer_falls_back_from_docker_to_native_postgres() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    helpers = (ROOT / "tools/install-helpers.sh").read_text(encoding="utf-8")

    docker_at = script.index("start_docker_db || DOCKER_DB_RC=$?")
    pinned_at = script.index('elif [ "$DOCKER_DB" = "yes" ]; then')
    native_at = script.index("elif start_native_db")
    assert docker_at < pinned_at < native_at
    # The native permissions/planning layer is the shared Python helper, not a
    # second shell implementation.
    assert "machina.db.native_provision ensure" in helpers
    assert "export MACHINA_DB_MANAGE=0" in helpers
    assert "--env-file" in helpers


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX installer fixture")
def test_native_db_shell_helper_calls_the_python_planner(tmp_path) -> None:
    helpers = ROOT / "tools/install-helpers.sh"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    env_file = checkout / ".env"
    env_file.write_text("DATABASE_URL=postgresql://postgres:postgres@localhost:5432/machina\n")
    calls = tmp_path / "calls"
    fake_python = tmp_path / "python"
    fake_python.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$CALLS"\nexit "${FAKE_RC:-0}"\n')
    fake_python.chmod(0o755)

    script = """
set -u
. "$1"
VENV_PY="$2"
ENV_FILE="$3"
MACHINA_DB_MANAGE=auto
log() { :; }
warn() { :; }
start_native_db
rc=$?
printf 'rc=%s manage=%s\\n' "$rc" "$MACHINA_DB_MANAGE"
"""

    def run(fake_rc: str, family: str = "linux") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-c", script, "bash", str(helpers), str(fake_python), str(env_file)],
            cwd=str(checkout),
            env={
                **os.environ,
                "CALLS": str(calls),
                "FAKE_RC": fake_rc,
                "OS_FAMILY": family,
            },
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )

    success = run("0")
    assert success.returncode == 0, success.stderr
    assert success.stdout.strip() == "rc=0 manage=0"
    assert calls.read_text().splitlines() == [
        "-m",
        "machina.db.native_provision",
        "ensure",
        "--env-file",
        str(env_file),
    ]

    calls.unlink()
    failure = run("1")
    assert failure.stdout.strip() == "rc=1 manage=auto"
    assert calls.read_text().splitlines()[-1] == str(env_file)

    calls.unlink()
    unsupported = run("0", family="windows")
    assert unsupported.stdout.strip() == "rc=1 manage=auto"
    assert not calls.exists()


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX installer fixture")
def test_installer_native_fallback_finishes_after_init_retry(tmp_path) -> None:
    checkout = tmp_path / "checkout"
    bin_dir = checkout / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for name in ("machina", "ui", "tools"):
        (checkout / name).mkdir()
    (checkout / "pyproject.toml").touch()
    shutil.copyfile(ROOT / "tools/install-helpers.sh", checkout / "tools/install-helpers.sh")
    (checkout / ".env.example").write_text(
        "DATABASE_URL=postgresql://localhost/machina\n"
        "MACHINA_API_KEY=test\nMACHINA_PROVENANCE_KEY=test\nMACHINA_OAUTH_MASTER_KEY=test\n"
    )
    native_calls = tmp_path / "native-calls"
    fake_init_state = tmp_path / "fake-init-state"
    fake_calls = tmp_path / "fake-calls"

    # The venv python doubles as the CLI interpreter in this fixture. Record
    # the native helper invocation, then let every other -m invocation pass.
    venv_python = bin_dir / "python"
    venv_python.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then echo 1; exit 0; fi\n'
        'if [ "$1" = "-m" ] && [ "$2" = "machina.db.native_provision" ]; then\n'
        '  printf "%s\\n" "$@" > "$NATIVE_CALLS"\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    venv_python.chmod(0o755)

    # First `machina init` fails (Docker/native fallback runs); the first
    # retry succeeds, as a real native provision would.
    machina = bin_dir / "machina"
    machina.write_text(
        "#!/bin/sh\n"
        'if [ "$#" -eq 0 ]; then echo tui >> "$FAKE_CALLS"; echo TUI-RAN; exit 0; fi\n'
        'printf "cmd:%s\\n" "$*" >> "$FAKE_CALLS"\n'
        'if [ "$1" = "init" ]; then\n'
        '  count=$(cat "$FAKE_INIT_STATE" 2>/dev/null || echo 0)\n'
        "  count=$((count + 1))\n"
        '  printf "%s" "$count" > "$FAKE_INIT_STATE"\n'
        '  if [ "$count" -le 1 ]; then echo "init: database unavailable" >&2; exit 1; fi\n'
        "  exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    machina.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    # Ignore the developer's own ~/.local/bin shim so this fixture exercises
    # the normal "installer created the shim" path.
    clean_path = ":".join(
        part
        for part in os.environ.get("PATH", "").split(":")
        if part and Path(part) != Path.home() / ".local" / "bin"
    )

    result = subprocess.run(
        [
            "bash",
            str(ROOT / "install.sh"),
            "--dir",
            str(checkout),
            "--no-ui",
            "--no-docker-db",
            "--no-shell-rc",
            "--interop",
            "none",
            "--yes",
        ],
        cwd=tmp_path,
        env={
            **os.environ,
            "HOME": str(home),
            "PATH": clean_path,
            "MACHINA_ENV_FILE": str(checkout / ".env"),
            "MACHINA_NO_OPENCLI": "1",
            "NATIVE_CALLS": str(native_calls),
            "FAKE_INIT_STATE": str(fake_init_state),
            "FAKE_CALLS": str(fake_calls),
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert fake_init_state.exists(), result.stdout + result.stderr
    assert fake_init_state.read_text() == "2"
    assert native_calls.read_text().splitlines() == [
        "-m",
        "machina.db.native_provision",
        "ensure",
        "--env-file",
        str(checkout / ".env"),
    ]
    assert "Schema ready (via native PostgreSQL provisioned by Setup)" in result.stdout
    calls = fake_calls.read_text().splitlines()
    assert "cmd:setup --non-interactive --skip-init --interop none" in calls
    assert calls.count("cmd:init") == 2
    assert "cmd:doctor" in calls
    assert "tui" not in calls, "--yes must never launch the TUI"
    assert "1. machina setup" not in result.stdout
    assert "machina doctor           Check" not in result.stdout
    assert "machina chat" not in result.stdout
    assert "Machina is ready. Start it with:" in result.stdout
    one_command = result.stdout.split("Start it with:", 1)[1]
    assert "machina" in one_command


def test_installer_autoconfigure_uses_the_wizard_when_requested(tmp_path) -> None:
    fake = tmp_path / "machina"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$SETUP_CALLS"\necho "Storage prompt"\n')
    fake.chmod(0o755)
    calls = tmp_path / "calls"

    ok = _run_helper_snippet(
        tmp_path,
        "installer_autoconfigure\n",
        {
            "MACHINA_BIN": str(fake),
            "SETUP_CALLS": str(calls),
            "WIZARD_SETUP": "1",
            "MACHINA_DB_BACKEND": "native",
        },
    )
    assert ok.returncode == 0, ok.stderr
    assert "Storage prompt" in ok.stdout
    assert (
        calls.read_text().strip() == "setup --wizard --skip-init --interop none --db-backend native"
    )


def test_installer_provisions_the_private_browser_and_optional_opencli() -> None:
    shell = (ROOT / "install.sh").read_text(encoding="utf-8")
    powershell = (ROOT / "install.ps1").read_text(encoding="utf-8")

    assert "machina.browser_setup" in shell
    assert 'PYTHON_EXTRAS="browser"' in shell
    assert "MACHINA_NO_OPENCLI" in shell
    assert "npm install -g @jackwener/opencli" in shell
    assert "UV_ARGS=(export --locked" in shell
    assert "--require-hashes" in shell
    assert "refusing to fall back" in shell

    assert "machina.browser_setup" in powershell
    assert '$extras = @("browser")' in powershell
    assert "npm.cmd" in powershell
    assert "install -g @jackwener/opencli" in powershell
    assert '"export", "--locked"' in powershell
    assert "--require-hashes" in powershell
    assert "refusing to fall back" in powershell


def test_release_workflow_checks_the_tag_and_runs_tests() -> None:
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    assert "Verify the tag matches the package version" in workflow
    assert "Run the repository smoke suite" in workflow
