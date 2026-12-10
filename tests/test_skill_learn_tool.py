"""skill_learn creates one skill, generates metadata, and refuses repo links."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import machina.tools  # noqa: F401 — registers the tool modules
from machina.core.exceptions import ToolError
from machina.tools.base import registry


class FakeSkill:
    def __init__(self, *, usable: bool = True) -> None:
        self.name = "email-validator"
        self.file_path = Path("/tmp/email-validator/SKILL.md")
        self.description = "Validate email addresses"
        self.triggers = ["email", "regex"]
        self.skill_metadata = object() if usable else None


@pytest.mark.asyncio
async def test_skill_learn_generates_metadata(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "machina.services.learn_skill",
        lambda source, **kwargs: calls.append(source) or FakeSkill(),
    )
    monkeypatch.setattr(
        "machina.skills.enrich.ensure_skill_metadata_sync",
        lambda skill, agent_seam=None: calls.append("metadata"),
    )
    payload = json.loads(
        await registry.execute(
            "skill_learn",
            source="https://example.com/email-validator/SKILL.md",
            triggers=["email"],
        )
    )
    assert payload["usable"] is True
    assert payload["metadataError"] is None
    assert payload["name"] == "email-validator"
    assert calls == ["https://example.com/email-validator/SKILL.md", "metadata"]


@pytest.mark.asyncio
async def test_skill_learn_reports_metadata_failure(monkeypatch):
    monkeypatch.setattr(
        "machina.services.learn_skill",
        lambda source, **kwargs: FakeSkill(usable=False),
    )
    monkeypatch.setattr(
        "machina.skills.enrich.ensure_skill_metadata_sync",
        lambda skill, agent_seam=None: (_ for _ in ()).throw(RuntimeError("no provider")),
    )
    payload = json.loads(await registry.execute("skill_learn", source="/tmp/SKILL.md"))
    assert payload["usable"] is False
    assert payload["metadataError"] == "RuntimeError"
    assert "machina skills enrich" in payload["message"]


@pytest.mark.asyncio
async def test_skill_learn_refuses_repo_links_before_any_work(monkeypatch):
    called = False

    def fail(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("must not run")

    monkeypatch.setattr("machina.services.learn_skill", fail)
    with pytest.raises(ToolError, match="repo_stage"):
        await registry.execute("skill_learn", source="https://github.com/acme/skills")
    assert called is False


def test_skill_learn_declares_install_effects():
    tool = registry.get_tool("skill_learn")
    assert set(tool.effects) >= {"fs.write", "net", "delegate"}
