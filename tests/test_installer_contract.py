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
