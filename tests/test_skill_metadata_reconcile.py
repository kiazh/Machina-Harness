"""The metadata maker works with every skill, and routing opens to any type.

Two guarantees:
1. The extended closed vocabulary accepts design/reverse-engineering families
   and capabilities, so skills of those kinds can be labeled and routed.
2. ``reconcile_unmetadata_skills`` enriches any metadata-less skill, regardless
   of how it was installed, so auto-delegation is not limited to skills that
   shipped with v2 front matter.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from machina.skills import enrich
from machina.skills.metadata import CAPABILITIES, TASK_FAMILIES, parse_skill_metadata
from machina.skills.registry import SkillRegistry


def test_design_vocabulary_is_accepted() -> None:
    assert {"design-extraction", "design-review"} <= TASK_FAMILIES
    assert {"design-taste", "visual-audit"} <= CAPABILITIES
    meta, diags = parse_skill_metadata(
        {
            "schema_version": 2,
            "skill_id": "taste",
            "task_families": ["design-extraction", "design-review"],
            "capabilities": ["design-taste", "visual-audit"],
        },
        skill_name="taste",
        content="# Taste\nReverse-engineer a site.\n",
    )
    assert meta is not None, [d.message for d in diags]
    assert meta.task_families == ("design-extraction", "design-review")
    assert meta.capabilities == ("design-taste", "visual-audit")


def _write_claude_style_skill(root: Path, name: str) -> None:
    # A Claude Code / npx-skills style SKILL.md: front matter with no
    # schema_version, exactly what lands when a design skill is dropped in.
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "description: Reverse-engineer a website's design taste.\n"
        "---\n"
        "# Taste\n\n## Extract\nCapture tokens and the why behind them.\n",
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_reconcile_enriches_metadata_less_skills(tmp_path: Path) -> None:
    _write_claude_style_skill(tmp_path, "taste")
    registry = SkillRegistry(skills_dir=tmp_path)
    registry.load_all()
    skill = registry.get("taste")
    assert skill is not None
    assert skill.skill_metadata is None, "a Claude-style skill starts unusable"

    async def seam(_prompt: str) -> str:
        return (
            "schema_version: 2\n"
            "skill_id: taste\n"
            "task_families: [design-extraction]\n"
            "capabilities: [design-taste]\n"
            "sections:\n"
            "  - id: extract\n"
            "    heading: Extract\n"
            "    stage: inspect\n"
        )

    summary = await enrich.reconcile_unmetadata_skills(agent_seam=seam, registry=registry)
    assert summary["checked"] == 1
    assert summary["enriched"] == 1
    assert summary["failed"] == 0

    registry.load_all(refresh=True)
    reloaded = registry.get("taste")
    assert reloaded is not None
    assert reloaded.skill_metadata is not None, "reconcile made the skill usable"
    assert reloaded.skill_metadata.task_families == ("design-extraction",)


@pytest.mark.asyncio
async def test_reconcile_is_idempotent_and_skips_usable_skills(tmp_path: Path) -> None:
    _write_claude_style_skill(tmp_path, "taste")
    registry = SkillRegistry(skills_dir=tmp_path)

    calls = {"n": 0}

    async def seam(_prompt: str) -> str:
        calls["n"] += 1
        return (
            "schema_version: 2\nskill_id: taste\ntask_families: [design-extraction]\n"
            "sections:\n  - id: extract\n    heading: Extract\n    stage: inspect\n"
        )

    first = await enrich.reconcile_unmetadata_skills(agent_seam=seam, registry=registry)
    assert first["enriched"] == 1 and calls["n"] == 1

    # Second pass: the skill now carries metadata, so no model call is made.
    second = await enrich.reconcile_unmetadata_skills(agent_seam=seam, registry=registry)
    assert second["checked"] == 0 and calls["n"] == 1


@pytest.mark.asyncio
async def test_enrichment_drops_sections_that_do_not_bind_to_real_headings() -> None:
    # Reliability gate: a hallucinated section heading is unverifiable
    # disclosure metadata, so it must be dropped — never persisted as a
    # confidently-wrong section — while verified sections and families survive.
    from machina.skills.enrich import generate_skill_metadata

    body = "# Taste\n\n## Extract\ntext\n\n## Audit\ntext\n"

    async def seam(_prompt: str) -> str:
        return (
            "schema_version: 2\nskill_id: taste\ntask_families: [design-extraction]\n"
            "sections:\n"
            "  - id: extract\n    heading: Extract\n    stage: inspect\n"
            "  - id: ghost\n    heading: Nonexistent Heading\n    stage: review\n"
        )

    metadata = await generate_skill_metadata(body, skill_name="taste", agent_seam=seam)
    assert metadata is not None
    assert [s.id for s in metadata.sections] == ["extract"], "unbound 'ghost' dropped"
    assert metadata.task_families == ("design-extraction",), "families still kept"


@pytest.mark.asyncio
async def test_disclosure_is_sectioned_not_whole_body_after_enrichment(tmp_path: Path) -> None:
    # The token win: an enriched section-less skill discloses the relevant
    # stage slice, not its entire body.
    from machina.core.assembler import get_token_count
    from machina.skills.runtime import automatic_skill_context

    big_body = "".join(f"## Phase {i}\n" + ("x " * 60) + "\n\n" for i in range(1, 9))
    skill_dir = tmp_path / "landing"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: landing\ntriggers:\n- landing\n- page\n"
        "description: Build a polished landing page.\n---\n# Landing\n\n" + big_body,
        encoding="utf-8",
    )
    registry = SkillRegistry(skills_dir=tmp_path)

    async def seam(_prompt: str) -> str:
        secs = "".join(
            f"  - id: phase{i}\n    heading: Phase {i}\n    stage: implement\n" for i in range(1, 9)
        )
        return (
            "schema_version: 2\nskill_id: landing\ntask_families: [web-build]\nsections:\n" + secs
        )

    await enrich.reconcile_unmetadata_skills(agent_seam=seam, registry=registry)
    registry.load_all(refresh=True)
    skill = registry.get("landing")
    assert skill is not None and skill.skill_metadata is not None
    assert len(skill.skill_metadata.sections) == 8

    disclosure = automatic_skill_context("landing page", skills=registry, budget=1200)
    full_body_tokens = get_token_count(skill.content)
    disclosure_tokens = get_token_count(disclosure)
    assert disclosure_tokens < full_body_tokens, "disclosure must be a slice, not the whole body"
    assert not ("Phase 1" in disclosure and "Phase 8" in disclosure), "whole body not dumped"
