"""Environment redaction values are cached, and a rotation still invalidates."""

from __future__ import annotations

import machina.security.secrets as secrets


def test_environment_snapshot_is_cached_until_invalidated(monkeypatch) -> None:
    monkeypatch.setattr(secrets, "_env_snapshot", None)
    monkeypatch.setenv("MACHINA_TEST_TOKEN", "first-value")

    assert "first-value" in secrets.known_secret_values()

    monkeypatch.setenv("MACHINA_TEST_TOKEN", "second-value")
    cached = secrets.known_secret_values()
    assert "first-value" in cached
    assert "second-value" not in cached

    secrets.invalidate_secret_cache()
    refreshed = secrets.known_secret_values()
    assert "second-value" in refreshed
