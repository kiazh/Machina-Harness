"""The installer and release workflow keep their fail-closed contracts."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_installer_fails_when_schema_is_not_ready() -> None:
    script = (ROOT / "install.sh").read_text(encoding="utf-8")

    marker = 'if [ "$INIT_STATE" = "failed" ]; then'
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
        ("--no-docker-db", ["init:0", "doctor:0"]),
        ("--no-auto-db", ["init:0", "doctor:0"]),
        ("--skip-init", ["doctor:0"]),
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
    assert call_log.read_text().splitlines() == calls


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
            "MACHINA_ENV_FILE": str(checkout / ".env"),
            "MACHINA_NO_OPENCLI": "1",
            "NATIVE_CALLS": str(native_calls),
            "FAKE_INIT_STATE": str(fake_init_state),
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
