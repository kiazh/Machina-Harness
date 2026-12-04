"""HarnessSnapshot capture/revert and the subprocess self-check contract."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from machina.memory import harness_guard
from machina.memory.harness_guard import HarnessSnapshot, selfcheck


def test_snapshot_detects_and_reverts_byte_changes(tmp_path: Path) -> None:
    pkg = tmp_path / "machina"
    pkg.mkdir()
    a = pkg / "a.py"
    b = pkg / "sub" / "b.py"
    b.parent.mkdir()
    a.write_text("ORIGINAL_A\n")
    b.write_text("ORIGINAL_B\n")

    with patch.object(harness_guard, "_repo_root", return_value=tmp_path):
        snap = HarnessSnapshot.capture()
        assert len(snap._files) == 2

        a.write_text("BROKEN_A\n")  # simulate a bad self-edit
        reverted = snap.revert()
        assert a in reverted and b not in reverted  # only the changed file reverted
        assert a.read_text() == "ORIGINAL_A\n"  # byte-exact restore
        assert snap.revert() == []  # already restored, nothing to do


def test_snapshot_ignores_pycache(tmp_path: Path) -> None:
    pkg = tmp_path / "machina"
    (pkg / "__pycache__").mkdir(parents=True)
    (pkg / "real.py").write_text("x\n")
    (pkg / "__pycache__" / "cached.py").write_text("y\n")
    with patch.object(harness_guard, "_repo_root", return_value=tmp_path):
        snap = HarnessSnapshot.capture()
    assert [p.name for p in snap._files] == ["real.py"]


def test_revert_removes_files_added_after_snapshot(tmp_path: Path) -> None:
    pkg = tmp_path / "machina"
    pkg.mkdir()
    existing = pkg / "existing.py"
    existing.write_text("ORIGINAL\n")
    with patch.object(harness_guard, "_repo_root", return_value=tmp_path):
        snap = HarnessSnapshot.capture()
        # A bad edit modifies one file and creates a new one.
        existing.write_text("CHANGED\n")
        added = pkg / "sneaky.py"
        added.write_text("MALWARE\n")
        reverted = snap.revert()
        assert added in reverted and existing in reverted
        assert existing.read_text() == "ORIGINAL\n"
        assert not added.exists(), "a file added by the edit must be removed on revert"


def test_selfcheck_passes_on_current_source() -> None:
    # The live checkout must import cleanly and build a non-empty registry.
    ok, detail = selfcheck()
    assert ok, detail


def test_selfcheck_reports_failure_detail() -> None:
    # A broken subprocess result is reported, not raised.
    class _Result:
        returncode = 1
        stdout = ""
        stderr = "ImportError: cannot import name 'x'"

    with patch("machina.memory.harness_guard.subprocess.run", return_value=_Result()):
        ok, detail = selfcheck()
    assert ok is False
    assert "ImportError" in detail
