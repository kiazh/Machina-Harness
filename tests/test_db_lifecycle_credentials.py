"""Managed database credentials never silently diverge from the volume."""

from __future__ import annotations

from machina.db import lifecycle


def test_custom_password_is_reused(monkeypatch):
    url = "postgresql://postgres:chosen-secret@127.0.0.1:5544/machina"
    monkeypatch.setattr(lifecycle, "_database_url", lambda: url)

    resolved, password, port = lifecycle._managed_url_and_password()

    assert resolved == url
    assert password == "chosen-secret"
    assert port == 5544


def test_default_password_is_replaced_and_persisted(monkeypatch):
    monkeypatch.setattr(
        lifecycle,
        "_database_url",
        lambda: "postgresql://postgres:postgres@127.0.0.1:5432/machina",
    )

    resolved, password, port = lifecycle._managed_url_and_password()

    assert password != "postgres"
    assert password in resolved
    assert port == 5432
