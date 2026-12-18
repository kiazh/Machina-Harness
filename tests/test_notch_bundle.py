"""Keep the prior bundle when signing or verification fails."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

IDENTITY = "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
REQUIREMENT = (
    'designated => identifier "com.machina.notch" and certificate root = '
    'H"abcdef0123456789abcdef0123456789abcdef01"'
)


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = Path(__file__).resolve().parents[1] / "notch"
    work = tmp_path / "notch"
    work.mkdir()
    for name in ("bundle.sh", "signing.sh", "Info.plist"):
        shutil.copy(repo / name, work / name)
    target = work / "build/MachinaNotch.app/Contents/MacOS/MachinaNotch"
    target.parent.mkdir(parents=True)
    target.write_text("installed", encoding="utf-8")
    source = work / ".build/release/MachinaNotch"
    source.parent.mkdir(parents=True)
    source.write_text("candidate", encoding="utf-8")
    return work, target, source


def _fake_tools(tmp_path: Path, *, identities: str, fail_openssl: bool = False) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    security = {
        "apple": f"echo '  1) {IDENTITY} \"Apple Development: Fixture (TESTTEAM)\"'",
        "none": "echo '     0 valid identities found'",
    }[identities]
    (bin_dir / "security").write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$SECURITY_LOG"\n'
        'case "$1" in\n'
        f"  find-identity) {security} ;;\n"
        "  list-keychains) echo '    \"/Users/fixture/Library/Keychains/login.keychain-db\"' ;;\n"
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    openssl = "#!/bin/sh\nexit 1\n" if fail_openssl else "#!/bin/sh\nexit 0\n"
    (bin_dir / "openssl").write_text(openssl, encoding="utf-8")
    (bin_dir / "codesign").write_text(
        "#!/bin/sh\n"
        'echo "$*" >> "$SIGN_LOG"\n'
        'case "$1" in\n'
        f"  -dr) echo '{REQUIREMENT}' ;;\n"
        "esac\n"
        'if [ "${FAIL_SIGNING:-}" = 1 ] && [ "$1" = "--force" ]; then exit 1; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    for launcher in bin_dir.iterdir():
        launcher.chmod(0o755)
    return bin_dir


def _run(work: Path, bin_dir: Path, tmp_path: Path, **extra_env: str):
    log = tmp_path / "sign.log"
    security_log = tmp_path / "security.log"
    env = {key: value for key, value in os.environ.items() if key != "MACHINA_NOTCH_SIGN_IDENTITY"}
    env.update(
        {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "SIGN_LOG": str(log),
            "SECURITY_LOG": str(security_log),
            "MACHINA_NOTCH_SIGNING_DIR": str(tmp_path / "signing"),
            "MACHINA_NOTCH_SECURITY_BIN": str(bin_dir / "security"),
            "MACHINA_NOTCH_OPENSSL_BIN": str(bin_dir / "openssl"),
            **extra_env,
        }
    )
    result = subprocess.run(
        ["bash", str(work / "bundle.sh")], env=env, capture_output=True, check=False
    )
    return result, log, security_log


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="requires a POSIX shell")
@pytest.mark.parametrize("signing_fails", [False, True])
def test_existing_notch_bundle_is_replaced_only_after_signing(tmp_path, signing_fails):
    work, target, _source = _fixture(tmp_path)
    bin_dir = _fake_tools(tmp_path, identities="apple")
    result, log, _ = _run(
        work,
        bin_dir,
        tmp_path,
        MACHINA_NOTCH_SIGN_IDENTITY=IDENTITY,
        FAIL_SIGNING="1" if signing_fails else "",
    )
    assert (result.returncode == 0) is not signing_fails
    assert target.read_text() == ("installed" if signing_fails else "candidate")
    signed = log.read_text()
    assert f"--sign {IDENTITY}" in signed
    assert "--sign -" not in signed
    if not signing_fails:
        assert "--verify" in signed
        assert "-dr -" in signed


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="requires a POSIX shell")
def test_missing_stable_identity_fails_without_ad_hoc_fallback(tmp_path):
    work, target, _source = _fixture(tmp_path)
    bin_dir = _fake_tools(tmp_path, identities="none", fail_openssl=True)
    result, log, _ = _run(work, bin_dir, tmp_path)

    assert result.returncode != 0
    assert target.read_text() == "installed"
    assert "stable code-signing identity" in result.stderr.decode()
    assert not log.exists() or "--sign" not in log.read_text()
