"""Pin the model's capability self-knowledge to the live registries."""

from __future__ import annotations

import json

import pytest

import machina.tools  # noqa: F401 — registers every built-in tool
from machina.core import capability_catalog as catalog_module
from machina.core.provider import PROVIDERS
from machina.core.routing.types import COST_TIERS, ORCHESTRATION_MODES, ROLES, TRANSPORTS
from machina.core.self_knowledge import capability_context, compact_capability_context
from machina.core.session_mode import MODES
from machina.tools.base import registry


def test_tool_groups_cover_every_registered_tool() -> None:
    grouped = {name for names in catalog_module.TOOL_GROUPS.values() for name in names}
    assert grouped == set(registry.visible_tools)
    assert len(grouped) == len(registry.visible_tools)


def test_catalog_matches_live_registries() -> None:
    payload = catalog_module.catalog("all")
    assert {row["name"] for row in payload["tools"]} == set(registry.visible_tools)
    assert payload["providers"] == list(PROVIDERS)
    vocab = payload["vocabularies"]
    assert vocab["modes"] == list(MODES)
    assert vocab["orchestration_modes"] == list(ORCHESTRATION_MODES)
    assert vocab["route_roles"] == list(ROLES)
    assert vocab["transports"] == list(TRANSPORTS)
    assert vocab["cost_tiers"] == list(COST_TIERS)
    assert {
        "install_skill",
        "install_mcp",
        "change_setting",
        "add_provider",
        "add_subagent",
        "self_host",
    } <= set(payload["workflows"])


def test_capability_index_names_every_tool_and_provider() -> None:
    text = catalog_module.capability_index(offered={"read_file"})
    for name in registry.visible_tools:
        assert name in text
    for provider in PROVIDERS:
        assert provider in text
    for mechanism in catalog_module.MECHANISMS:
        assert mechanism in text
    assert "Offered to this agent now: read_file" in text
    assert "Only offered tools are callable now" in text


def test_prompt_capability_context_carries_the_index() -> None:
    class FakeSession:
        execution_mode = "ask"

    text = capability_context(
        FakeSession(), tool_names={"read_file"}, growth_state="none", self_query=True
    )
    assert "Machina self-model" in text
    assert "Canonical counts" in text
    assert "harness_catalog" in text
    assert "## Identity and scope" in text


def test_default_capability_context_is_a_bounded_feature_brief() -> None:
    from machina.core.assembler import get_token_count

    class FakeSession:
        execution_mode = "ask"

    text = capability_context(FakeSession(), tool_names={"harness_status"}, growth_state="none")
    assert "Feature details:" in text
    assert "harnesses:" in text
    assert "machina harnesses enable opencode" in text
    assert "machina providers add" in text
    assert "Never edit OpenCode/Codex/Hermes configs for a Machina provider" in text
    assert "Use harness_status" in text
    assert "Machina self-model" not in text
    assert get_token_count(text) <= 2500


def test_compact_prompt_capability_context_is_bounded_but_complete() -> None:
    from machina.core.assembler import get_token_count

    class FakeSession:
        execution_mode = "ask"

    text = compact_capability_context(
        FakeSession(), tool_names={"read_file", "harness_status"}, growth_state="none"
    )
    assert "Harness capabilities" in text
    assert "harness_catalog" in text
    assert "harness_status" in text
    assert "no code or weights" in text  # RSI scope is stated in the compact brief
    assert "Machina self-model" not in text  # deep model is not repeated
    assert get_token_count(text) < 220


def test_catalog_sections_are_present_and_bounded() -> None:
    assert set(catalog_module.SECTIONS) >= {
        "summary",
        "deep",
        "identity",
        "architecture",
        "tools",
        "providers",
        "authority",
        "context",
        "delegation",
        "limitations",
        "self_change",
        "vocabularies",
        "surfaces",
        "workflows",
        "all",
    }
    # Resident and plan tools add names; keep the generated catalog bounded.
    assert len(json.dumps(catalog_module.catalog("all"))) <= 23_500
    assert len(catalog_module.capability_index()) <= 3_100


def test_catalog_summary_carries_the_workflow_recipes() -> None:
    summary = catalog_module.catalog("summary")
    assert {"install_skill", "install_mcp", "change_setting", "add_provider", "self_host"} <= set(
        summary["workflows"]
    )
    assert "repo_stage" in summary["workflows"]["install_skill"]
    assert "machina config-set" in summary["workflows"]["change_setting"]
    assert "machina providers add" in summary["workflows"]["add_provider"]
    assert "opencode" in summary["workflows"]["add_provider"].lower()
    assert "~/.machina/providers.json" in summary["workflows"]["add_provider"]


def test_catalog_rejects_unknown_sections() -> None:
    with pytest.raises(ValueError):
        catalog_module.catalog("nope")


def test_catalog_has_no_secret_material() -> None:
    text = json.dumps(catalog_module.catalog("all"))
    for marker in ("sk-", "api_key", "ANTHROPIC_API_KEY", "password"):
        assert marker not in text


def test_harness_catalog_tool_is_registered() -> None:
    from machina.core.prompt import tool_message_limit

    tool = registry._tools.get("harness_catalog")
    assert tool_message_limit("harness_catalog") == 9000
    assert tool is not None
    assert tool.effects == ()
    assert "capability catalog" in tool.description
    section = tool.parameters["properties"]["section"]
    assert section["enum"] == list(catalog_module.SECTIONS)
