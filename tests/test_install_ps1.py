"""PowerShell installer syntax and ACL contract checks."""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INSTALL_PS1 = REPO / "install.ps1"


def test_install_ps1_parses_cleanly():
    pwsh = subprocess.run(["which", "pwsh"], capture_output=True, text=True)
    if pwsh.returncode != 0:
        # No PowerShell available; skip gracefully.
        return
    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-Command",
            f"$errors = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile({str(INSTALL_PS1)!r}, [ref]$null, [ref]$errors); if ($errors) {{ $errors | ForEach-Object {{ Write-Error $_.Message }}; exit 1 }}",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout


def test_install_ps1_restricts_env_acl():
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "Protect-EnvFile" in text
    assert "/inheritance:r" in text
    assert "/grant:r" in text
    # Applied both per-write and at the end of env generation.
    assert text.count("Protect-EnvFile $Path") >= 1
    assert "Protect-EnvFile $envFile" in text


def test_install_ps1_tolerates_release_archives_without_git():
    text = INSTALL_PS1.read_text(encoding="utf-8")
    assert "function Get-GitHead" in text
    assert 'if (-not (Test-Path (Join-Path $AppDir ".git"))) { return }' in text
    assert "Get-GitHead $AppDir" in text
    assert "$PreviousHead = (& git -C $AppDir rev-parse HEAD" not in text
