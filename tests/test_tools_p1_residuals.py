"""Focused regressions for the remaining tool-side P1 residuals."""

from __future__ import annotations

import time
from types import SimpleNamespace


from machina.tools import repo


def test_repo_metadata_deadline_returns_pending_outcome(monkeypatch) -> None:
    skill = SimpleNamespace(name="slow-skill", file_path="/tmp/skill", skill_metadata=None)
    monkeypatch.setattr(repo, "_METADATA_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(repo.skill_registry, "get", lambda name: skill)
    monkeypatch.setattr(repo.enrich, "default_agent_seam", lambda: object())

    def slow_generate(skill, *, agent_seam, registry):
        time.sleep(0.3)
        return True

    monkeypatch.setattr(repo.enrich, "ensure_skill_metadata_sync", slow_generate)
    outcomes = repo._generate_installed_metadata(["slow-skill"])

    assert outcomes[0]["usable"] is False
    assert outcomes[0]["metadataGenerated"] is False
    assert outcomes[0]["metadataPending"] is True
    assert "0.05s" in outcomes[0]["metadataError"]
    assert "budget" in outcomes[0]["metadataError"]
    for future in list(repo._pending_metadata_futures):
        future.result(timeout=1)
