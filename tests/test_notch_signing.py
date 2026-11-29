"""The signing helper must pick or create a stable identity, never ad-hoc."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "notch" / "signing.sh"
LOCAL_HASH = "1111111111111111111111111111111111111111"
APPLE_HASH = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
OTHER_APPLE_HASH = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"


def _fake_security(tmp_path: Path, *, apples: int, local: bool) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    lines = []
    if apples >= 1:
        lines.append(f'  1) {APPLE_HASH} "Apple Development: Fixture (TESTTEAM)"')
    if apples >= 2:
        lines.append(f'  2) {OTHER_APPLE_HASH} "Developer ID Application: Fixture (TESTTEAM)"')
    global_output = "\n".join(lines) if lines else "     0 valid identities found"
    local_flag = "1" if local else "0"
    script = f"""#!/bin/sh
printf '%s\\n' "$*" >> "$SECURITY_LOG"
keychain=""
for arg in "$@"; do
    case "$arg" in *.keychain-db) keychain="$arg" ;; esac
done
case "$1" in
    find-identity)
        if [ -n "$keychain" ] && [ -f "$IMPORTED" ]; then
            echo '  1) {LOCAL_HASH} "Machina Notch Local Signing"'
        elif [ -n "$keychain" ] && [ "{local_flag}" = 1 ]; then
            echo '  1) {LOCAL_HASH} "Machina Notch Local Signing"'
        else
            echo '{global_output}'
        fi
        ;;
    find-certificate)
        if [ -f "$IMPORTED" ]; then
            echo 'SHA-1 hash: {LOCAL_HASH.upper()}'
            exit 0
        fi
        exit 1
        ;;
    list-keychains)
        echo '    "/Users/fixture/Library/Keychains/login.keychain-db"'
        ;;
    create-keychain)
        touch "$4"
        ;;
    import)
        touch "$IMPORTED"
        ;;
esac
exit 0
"""
    path = bin_dir / "security"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _fake_openssl(tmp_path: Path, *, fail_creation: bool = False) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    failure = "exit 1" if fail_creation else ""
    script = f"""#!/bin/sh
printf '%s\\n' "$*" >> "$OPENSSL_LOG"
case "$1" in
    rand)
        echo '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff'
        ;;
    req)
        {failure}
        key=""; out=""
        while [ "$#" -gt 0 ]; do
            case "$1" in
                -keyout) key="$2"; shift ;;
                -out) out="$2"; shift ;;
            esac
            shift
        done
        [ -n "$key" ] && printf 'private' > "$key" && chmod 600 "$key"
        [ -n "$out" ] && printf 'certificate' > "$out"
        ;;
    pkcs12)
        out=""
        while [ "$#" -gt 0 ]; do
            case "$1" in -out) out="$2"; shift ;; esac
            shift
        done
        [ -n "$out" ] && printf 'pkcs12' > "$out"
        ;;
esac
exit 0
"""
    path = bin_dir / "openssl"
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _run(tmp_path: Path, mode: str, **extra_env: str) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "MACHINA_NOTCH_SIGN_IDENTITY"}
    env.update(
        {
            "MACHINA_NOTCH_SIGNING_DIR": str(tmp_path / "signing"),
            "MACHINA_NOTCH_SECURITY_BIN": str(tmp_path / "bin" / "security"),
            "MACHINA_NOTCH_OPENSSL_BIN": str(tmp_path / "bin" / "openssl"),
            "SECURITY_LOG": str(tmp_path / "security.log"),
            "OPENSSL_LOG": str(tmp_path / "openssl.log"),
            "IMPORTED": str(tmp_path / "imported"),
            **extra_env,
        }
    )
    return subprocess.run(
        ["bash", str(SCRIPT), mode], env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_explicit_identity_wins(tmp_path):
    _fake_security(tmp_path, apples=2, local=False)
    _fake_openssl(tmp_path)
    result = _run(tmp_path, "resolve", MACHINA_NOTCH_SIGN_IDENTITY=OTHER_APPLE_HASH)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == OTHER_APPLE_HASH


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_single_apple_identity_is_preferred(tmp_path):
    _fake_security(tmp_path, apples=1, local=False)
    _fake_openssl(tmp_path)
    result = _run(tmp_path, "resolve")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == APPLE_HASH


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_existing_local_identity_stays_stable(tmp_path):
    _fake_security(tmp_path, apples=2, local=True)
    _fake_openssl(tmp_path)
    (tmp_path / "signing").mkdir()
    (tmp_path / "signing" / "machina-notch-signing.keychain-db").write_text(
        "fixture", encoding="utf-8"
    )
    (tmp_path / "signing" / "keychain-password").write_text("fixture-password", encoding="utf-8")
    result = _run(tmp_path, "resolve")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == LOCAL_HASH


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_keychain_is_unlocked_before_any_lookup(tmp_path):
    _fake_security(tmp_path, apples=0, local=True)
    _fake_openssl(tmp_path)
    signing = tmp_path / "signing"
    signing.mkdir()
    keychain = signing / "machina-notch-signing.keychain-db"
    keychain.write_text("fixture", encoding="utf-8")
    (signing / "keychain-password").write_text("fixture-password", encoding="utf-8")

    result = _run(tmp_path, "resolve")
    assert result.returncode == 0, result.stderr
    lines = (tmp_path / "security.log").read_text().splitlines()
    unlock = next(i for i, line in enumerate(lines) if line.startswith("unlock-keychain"))
    lookup = next(
        i
        for i, line in enumerate(lines)
        if line.startswith("find-identity") or line.startswith("find-certificate")
    )
    assert unlock < lookup
    assert "fixture-password" in lines[unlock]


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_unlock_mode_prepares_signing_without_a_lookup(tmp_path):
    _fake_security(tmp_path, apples=0, local=False)
    _fake_openssl(tmp_path)
    signing = tmp_path / "signing"
    signing.mkdir()
    (signing / "machina-notch-signing.keychain-db").write_text("fixture", encoding="utf-8")
    (signing / "keychain-password").write_text("fixture-password", encoding="utf-8")

    result = _run(tmp_path, "unlock")
    assert result.returncode == 0, result.stderr
    lines = (tmp_path / "security.log").read_text().splitlines()
    assert lines == [
        f"unlock-keychain -p fixture-password {signing / 'machina-notch-signing.keychain-db'}"
    ]


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_missing_keychain_password_fails_closed_without_a_lookup(tmp_path):
    _fake_security(tmp_path, apples=1, local=False)
    _fake_openssl(tmp_path)
    signing = tmp_path / "signing"
    signing.mkdir()
    (signing / "machina-notch-signing.keychain-db").write_text("fixture", encoding="utf-8")

    result = _run(tmp_path, "resolve")
    assert result.returncode != 0
    assert "password file is missing" in result.stderr
    assert "Do not enter your login password" in result.stderr
    log = tmp_path / "security.log"
    assert not log.exists() or "find-identity" not in log.read_text()


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_missing_identity_is_created_outside_the_repository(tmp_path):
    _fake_security(tmp_path, apples=0, local=False)
    _fake_openssl(tmp_path)
    result = _run(tmp_path, "ensure")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == LOCAL_HASH

    signing = tmp_path / "signing"
    assert (signing / "identity.key").exists()
    assert (signing / "identity.crt").exists()
    assert (signing / "keychain-password").exists()
    assert (signing / "identity.key").stat().st_mode & 0o777 == 0o600
    assert (signing / "keychain-password").stat().st_mode & 0o777 == 0o600
    assert signing.stat().st_mode & 0o777 == 0o700

    log = (tmp_path / "security.log").read_text()
    assert "create-keychain" in log
    assert "-T /usr/bin/codesign" in log
    assert "set-key-partition-list" in log
    assert "list-keychains -d user -s" in log
    assert "set-keychain-settings" not in log


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_resolve_does_not_create_an_identity(tmp_path):
    _fake_security(tmp_path, apples=0, local=False)
    _fake_openssl(tmp_path)
    result = _run(tmp_path, "resolve")
    assert result.returncode != 0
    assert "No stable Machina Notch signing identity" in result.stderr
    assert not (tmp_path / "signing" / "identity.key").exists()


@pytest.mark.skipif(not shutil.which("bash"), reason="requires a POSIX shell")
def test_creation_failure_is_actionable_and_never_uses_ad_hoc(tmp_path):
    _fake_security(tmp_path, apples=0, local=False)
    _fake_openssl(tmp_path, fail_creation=True)
    result = _run(tmp_path, "ensure")
    assert result.returncode != 0
    assert result.stdout == ""
    assert "could not create" in result.stderr
    assert "ad-hoc" not in result.stdout
