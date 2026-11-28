"""Keep the prior bundle when signing or verification fails."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="requires a POSIX shell")
@pytest.mark.parametrize("signing_fails", [False, True])
def test_existing_notch_bundle_is_replaced_only_after_signing(tmp_path, signing_fails):
    repo = Path(__file__).resolve().parents[1] / "notch"
    work = tmp_path / "notch"
    work.mkdir()
    for name in ("bundle.sh", "Info.plist", "THIRD_PARTY_NOTICES.md"):
        shutil.copy(repo / name, work / name)
    target = work / "build/MachinaNotch.app/Contents/MacOS/MachinaNotch"
    target.parent.mkdir(parents=True)
    target.write_text("installed", encoding="utf-8")
    source = work / ".build/release/MachinaNotch"
    source.parent.mkdir(parents=True)
    source.write_text("candidate", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, command in {
        "swift": "exit 0",
        "security": "echo '  1) ABCD0123 \"Apple Development: Fixture (TEST)\"'",
        "codesign": ('echo "$*" >> "$SIGN_LOG"\nif [ "${FAIL_SIGNING:-}" = 1 ]; then exit 1; fi'),
    }.items():
        launcher = bin_dir / name
        launcher.write_text(f"#!/bin/sh\n{command}\n", encoding="utf-8")
        launcher.chmod(0o755)

    log = tmp_path / "sign.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "SIGN_LOG": str(log),
        "FAIL_SIGNING": "1" if signing_fails else "",
    }
    env.pop("MACHINA_NOTCH_SIGN_IDENTITY", None)
    result = subprocess.run(
        ["bash", str(work / "bundle.sh")], env=env, capture_output=True, check=False
    )
    assert (result.returncode == 0) is not signing_fails
    assert target.read_text() == ("installed" if signing_fails else "candidate")
    assert "--sign ABCD0123" in log.read_text()
    if not signing_fails:
        assert "--verify" in log.read_text()
