"""Fast post-edit syntax checks catch broken writes without a test run."""

from __future__ import annotations

import asyncio

import pytest

from machina.core.config import config
from machina.tools import file as file_tools


def _workspace(monkeypatch: pytest.MonkeyPatch, tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(config, "workspace_root", str(root))
    return root


def test_write_reports_a_python_syntax_error(monkeypatch, tmp_path) -> None:
    _workspace(monkeypatch, tmp_path)

    result = asyncio.run(file_tools.write_file("broken.py", "def f(:\n    pass\n"))

    assert "Post-edit check failed: SyntaxError" in result


def test_write_accepts_valid_python(monkeypatch, tmp_path) -> None:
    _workspace(monkeypatch, tmp_path)

    result = asyncio.run(file_tools.write_file("good.py", "def f():\n    return 1\n"))

    assert "Post-edit check failed" not in result


def test_edit_reports_broken_json(monkeypatch, tmp_path) -> None:
    root = _workspace(monkeypatch, tmp_path)
    target = root / "data.json"
    target.write_text('{"ok": true}\n', encoding="utf-8")

    result = asyncio.run(file_tools.edit_file("data.json", '"ok": true', '"ok":'))

    assert "Post-edit check failed: JSONDecodeError" in result


def test_edit_accepts_valid_json(monkeypatch, tmp_path) -> None:
    root = _workspace(monkeypatch, tmp_path)
    target = root / "data.json"
    target.write_text('{"ok": true}\n', encoding="utf-8")

    result = asyncio.run(file_tools.edit_file("data.json", "true", "false"))

    assert "Post-edit check failed" not in result
    assert '"ok": false' in target.read_text(encoding="utf-8")
