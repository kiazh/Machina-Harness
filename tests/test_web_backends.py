"""Optional web backend detection stays local and never exposes credentials."""

from __future__ import annotations

import json

from machina.core.web_backends import web_backend_status


def test_web_backends_report_configured_options(monkeypatch, tmp_path) -> None:
    binary = tmp_path / "lightpanda"
    binary.write_text("", encoding="utf-8")
    monkeypatch.setenv("MACHINA_LIGHTPANDA_BIN", str(binary))
    monkeypatch.setenv("SKYVERN_BASE_URL", "https://skyvern.test")
    monkeypatch.setenv("SKYVERN_API_KEY", "do-not-print")

    status = web_backend_status()

    assert status["lightpanda"]["installed"] is True
    assert status["lightpanda"]["binary"] == str(binary)
    assert status["skyvern"]["configured"] is True
    assert "do-not-print" not in json.dumps(status)


def test_web_backends_absent_by_default(monkeypatch) -> None:
    monkeypatch.delenv("MACHINA_LIGHTPANDA_BIN", raising=False)
    monkeypatch.delenv("SKYVERN_BASE_URL", raising=False)
    monkeypatch.delenv("SKYVERN_API_URL", raising=False)
    monkeypatch.delenv("SKYVERN_API_KEY", raising=False)
    monkeypatch.setattr("machina.core.web_backends.shutil.which", lambda _name: None)

    status = web_backend_status()

    assert status["lightpanda"]["installed"] is False
    assert status["skyvern"]["configured"] is False
