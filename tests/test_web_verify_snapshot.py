"""web_verify serves a filtered snapshot, never the live workspace."""

from __future__ import annotations

from pathlib import Path

from machina.tools.browser import _artifact_snapshot


def test_web_verify_snapshot_excludes_private_and_sensitive_files(tmp_path):
    root = tmp_path / "site"
    root.mkdir()
    (root / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")
    (root / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[remote]", encoding="utf-8")
    (root / "credentials").write_text("token", encoding="utf-8")

    snapshot = _artifact_snapshot(root)
    try:
        files = {
            str(path.relative_to(snapshot.name))
            for path in Path(snapshot.name).rglob("*")
            if path.is_file()
        }
    finally:
        snapshot.cleanup()

    assert files == {"index.html", "app.js"}
