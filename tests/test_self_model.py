"""Pin the deep self-model to the live implementation and prompt budget."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import machina.tools  # noqa: F401 - registers every built-in tool
from machina.core import self_model
from machina.core.assembler import get_token_count
from machina.core.capability_catalog import SECTIONS, catalog
from machina.core.config import DEFAULTS
from machina.core.playbooks import PLAYBOOKS
from machina.core.prompt import build_capability_section, build_system_prompt
from machina.core.provider import PROVIDERS
from machina.core.self_knowledge import capability_context, compact_capability_context
from machina.core.self_query import is_self_knowledge_question
from machina.core.session_mode import MODES
from machina.soulspec.schema import SoulSpec
from machina.tools.base import registry

ROOT = Path(__file__).resolve().parents[1]
SELF_QUESTIONS = (
    "What is Machina?",
    "What can you do?",
    "Tell me about yourself",
    "What are your limitations?",
    "What are your non-goals?",
    "How does your turn lifecycle work?",
    "What are your surfaces?",
    "What is your terminal UI?",
    "What is your CLI?",
    "What HTTP endpoints do you expose?",
    "How does your MCP server work?",
    "How does your MCP client work?",
    "What tools do you have?",
    "Which of your tools can write files?",
    "What tool effects exist?",
    "Which providers do you support?",
    "What models do you use?",
    "How does routing work?",
    "What are your cost tiers?",
    "How is your usage counted?",
    "What permission modes do you have?",
    "How do your approvals work?",
    "What does your full mode allow?",
    "How does your memory work?",
    "How does your RAG work?",
    "How does your compaction work?",
    "How do your artifacts and reducers work?",
    "What are your playbooks?",
    "How do your skills work?",
    "How does your delegation work?",
    "How do your jobs work?",
    "How does your OpenSpec planning work?",
    "How do your plugins work?",
    "How does your external harness interop work?",
    "How do your install and update work?",
    "How is your configuration stored?",
    "Can you change yourself?",
    "What must you never do?",
    "What are your canonical counts?",
)
NOT_QUESTIONS = (
    "fix the feature flag",
    "implement a feature",
    "what is the feature flag",
    "what is a monad",
    "what is your code doing",
    "read README.md and summarize it",
    "how does this Python function work",
    "Can you update the config?",
    "Can you fix this bug?",
    "Visit http://127.0.0.1:8080/product.html and extract the price. Do not guess.",
)


class _Session:
    execution_mode = "ask"
    context_budget = 8000
    goal = None


def _brief() -> str:
    return capability_context(
        _Session(),
        tool_names=set(registry.visible_tools),
        growth_state="active",
        self_query=True,
    )


def _compact() -> str:
    return compact_capability_context(
        _Session(), tool_names=set(registry.visible_tools), growth_state="active"
    )


def test_deep_model_covers_every_live_tool_provider_surface_and_workflow() -> None:
    text = _brief()
    grouped = {name for names in self_model.TOOL_GROUPS.values() for name in names}
    assert grouped == set(registry.visible_tools)
    for name in registry.visible_tools:
        line = next(line for line in text.splitlines() if line.startswith(f"- `{name}` (effects="))
        assert "effects=" in line, name
    for name in PROVIDERS:
        assert f"`{name}`" in text, name
    for row in self_model.SURFACE_ROWS:
        assert row[0] in text and row[1] in text, row[0]
    for name in self_model.MECHANISMS:
        assert name in text, name
    for name in PLAYBOOKS:
        assert name in text, name
    for name in MODES:
        assert name in text, name
    for name in self_model.WORKFLOWS:
        assert name in text, name
    for group in self_model.TOOL_GROUPS:
        assert f"{group} (Tools:" in text, group


def test_canonical_counts_match_live_sources() -> None:
    counts = self_model.canonical_counts()
    assert counts["tools"] == len(registry.visible_tools) == 89
    assert counts["tool_groups"] == len(self_model.TOOL_GROUPS) == 16
    assert counts["providers"] == len(PROVIDERS) == 20
    assert counts["surfaces"] == len(self_model.SURFACES) == 9
    assert counts["mechanisms"] == len(self_model.MECHANISMS) == 23
    assert counts["playbooks"] == len(PLAYBOOKS) == 11
    assert counts["modes"] == len(MODES) == 4
    assert counts["workflows"] == len(self_model.WORKFLOWS) == 8

    from machina.core.agent_def import frozen_roster

    assert counts["agents"] == len(frozen_roster()) == 75
    assert counts["core_agents"] + counts["specialist_agents"] == counts["agents"]

    theme = (ROOT / "ui" / "src" / "design" / "theme.ts").read_text(encoding="utf-8")
    block = theme.split("const SKINS: Record<string, SkinDef> = {", 1)[1].split("\n};", 1)[0]
    skin_names = {
        line.strip().split(":", 1)[0].strip('"')
        for line in block.splitlines()
        if re.match(r'^\t("[^"]+"|[A-Za-z0-9_-]+): \{', line)
    }
    assert counts["ui_skins"] == len(skin_names) == 72

    commands_doc = (ROOT / "docs" / "COMMAND_SURFACE.md").read_text(encoding="utf-8")
    slash_names = set(re.findall(r"^\| `/([a-z0-9-]+)`", commands_doc, re.M))
    assert counts["slash_commands"] == len(slash_names) == 60

    from machina import cli

    assert counts["cli_commands"] == len(cli.app.registered_commands) == 49
    assert counts["cli_groups"] == len(cli.app.registered_groups) == 23

    # Known drift found by the audit: the old map claimed 53 skins and omitted
    # two supported subscription auth flows.
    assert "one of 72 UI skins" in self_model.FEATURE_BRIEFS["theme"]
    assert "53 UI skins" not in self_model.FEATURE_BRIEFS["theme"]
    for flow in ("chatgpt", "copilot", "grok", "opencode-go", "claude-code"):
        assert flow in self_model.FEATURE_BRIEFS["auth"]


def test_named_providers_config_keys_and_playbooks_exist() -> None:
    from machina.core.routing.types import ORCHESTRATION_MODES

    assert [name for name, _ in self_model.PROVIDER_ROWS] == list(PROVIDERS)
    assert set(self_model.MODE_DETAILS) == set(MODES)
    assert set(self_model.VOCABULARIES["modes"]) == set(MODES)
    assert set(self_model.VOCABULARIES["orchestration_modes"]) == set(ORCHESTRATION_MODES)
    for keys in self_model.CONFIG_KEY_GROUPS.values():
        for key in keys:
            assert key in DEFAULTS, key
    assert set(self_model.TOOL_GROUP_GUIDANCE) == set(self_model.TOOL_GROUPS)


def test_no_invented_backticked_names() -> None:
    """Every backticked snake_case identifier is a real tool, key, or term."""
    allowed = (
        set(registry.visible_tools)
        | set(DEFAULTS)
        | set(PROVIDERS)
        | {value for values in self_model.VOCABULARIES.values() for value in values}
    )
    allowed |= {
        "assembler",
        "config-set",
        "context-os",
        "context.read",
        "context_prep",
        "context_prompt",
        "continuity",
        "exec",
        "fs.read",
        "fs.write",
        "machina.core.capability_router.route_prompt",
        "machina.core.prompt.build_capability_section",
        "machina.core.self_query.is_self_knowledge_question",
        "machina.tools.base.registry.visible_tools",
        "memory",
        "net",
        "none",
        "rag.read",
        "request_gate",
        "request_projection",
        "resident",
        "skill.read",
        "upgrade",
    }
    text = self_model.render_markdown() + self_model.render_deep_brief()
    tokens = set(re.findall(r"`([a-z][a-z0-9_.\-]*)`", text))
    assert tokens - allowed == set()


def test_deep_brief_has_no_secrets_or_private_paths() -> None:
    text = _brief() + self_model.render_markdown()
    for marker in ("sk-or-", "sk-ant-", "ghp_", "xoxb-", "BEGIN PRIVATE KEY", "password="):
        assert marker not in text
    for path in ("/Users/", "/home/", "/private/", "/var/folders/", "C:\\\\Users"):
        assert path not in text


def test_deep_brief_size_and_depth_budget() -> None:
    text = _brief()
    # Context OS (standalone server/CLI/plugin) adds ~300 chars of surface prose.
    assert len(text) <= 34_600
    assert get_token_count(text) <= 7_750
    for required in (
        "## Identity and scope",
        "## Architecture and request lifecycle",
        "## Surfaces and entry points",
        "## Tools, effects, and permissions",
        "## Providers, models, routing, and accounting",
        "## Modes, permissions, approvals, and trust",
        "## Context, memory, RAG, artifacts, reducers, and cache",
        "## Playbooks, routing, skills, and repair control",
        "## Delegation, agents, jobs, and OpenSpec",
        "## MCP, plugins, and external interop",
        "## Install, update, configuration, and uninstall",
        "## Limitations, failure modes, and non-goals",
        "## Self-change boundaries",
        "TurnLifecycle",
        "owner token",
        "digest",
        "context_search",
        "compression_threshold",
        "artifact_read",
        "head_tail",
        "SKILL.md",
        "max_delegate_concurrency",
        "paused_approval",
        "plan_write",
        "mcp_connect",
        "plugin_call",
        "harness_delegate",
        "machina install",
        "machina update",
        "config_set",
        "must not",
    ):
        assert required.lower() in text.lower(), required


def test_compact_normal_turn_stays_small_and_does_not_carry_the_model() -> None:
    text = _compact()
    assert "Machina self-model" not in text
    assert "Harness capabilities" in text
    assert "harness_catalog" in text
    assert "not OpenCode/Codex/Hermes" in text
    assert "never edit another harness's config unless asked" in text
    assert len(text) <= 600
    assert get_token_count(text) <= 145


def test_own_installation_guidance_keeps_settings_in_machina() -> None:
    from machina.core.agent_prompts import SYSTEM_PROMPT

    assert "Own installation" in SYSTEM_PROMPT
    assert "not OpenCode/Codex/Hermes" in SYSTEM_PROMPT
    assert "~/.machina" in SYSTEM_PROMPT
    assert "edit another harness's config only when asked" in SYSTEM_PROMPT

    session = _Session()
    _role, compact = build_capability_section(
        session,
        {"config_get", "config_set", "harness_catalog", "harness_status", "mcp_connect"},
        "none",
        "add a qwen-home provider",
    )
    assert "you are Machina, not OpenCode/Codex/Hermes" in compact
    assert "never edit another harness's config unless asked" in compact
    assert "harness_catalog" in compact

    from machina.core.playbooks import task_playbook

    recipe = task_playbook("add a qwen-home provider")
    assert "Harness playbook: self configuration" in recipe
    assert "machina providers add" in recipe
    assert "~/.machina/providers.json" in recipe
    assert "never edit ~/.config/opencode/opencode.json" in recipe.lower()

    workflows = self_model.WORKFLOWS
    assert "add_provider" in workflows
    recipe = workflows["add_provider"].lower()
    assert "machina providers add" in recipe
    assert "/provider add" in recipe
    assert "~/.machina/providers.json" in recipe
    assert "opencode" in recipe
    assert "change_setting" in workflows
    assert "opencode" in workflows["change_setting"].lower()


def test_self_prompt_selects_deep_brief_and_normal_prompt_stays_compact() -> None:
    session = _Session()
    _role, deep = build_capability_section(
        session,
        {"harness_catalog", "harness_status", "read_file"},
        "active",
        "What are your limitations?",
    )
    assert "Machina self-model" in deep
    assert "## Self-change boundaries" in deep
    assert "Harness playbook" not in deep

    _role, compact = build_capability_section(
        session,
        {"harness_catalog", "harness_status", "read_file"},
        "active",
        "read README.md and summarize it",
    )
    assert "Machina self-model" not in compact
    assert "Harness capabilities" in compact


def test_self_questions_route_without_playbook_tools_or_clarification() -> None:
    from machina.core.capability_router import route_prompt

    for question in SELF_QUESTIONS:
        assert is_self_knowledge_question(question), question
        route = route_prompt(question)
        assert route.self_knowledge is True, question
        assert route.playbook == "", question
        assert route.tools == (), question
        assert route.ambiguous is False, question
        assert route.needs_clarification is False, question
        assert route.confidence >= 0.9, question


def test_engineering_prompts_do_not_take_the_self_path() -> None:
    from machina.core.capability_router import route_prompt

    for prompt in NOT_QUESTIONS:
        assert not is_self_knowledge_question(prompt), prompt
    route = route_prompt("fix the feature flag")
    assert route.self_knowledge is False
    assert route.playbook == "feature"


def test_self_system_prompt_has_no_playbook_or_verification_preamble() -> None:
    soul = SoulSpec(name="t", persona=SoulSpec.Persona(name="t", system_prompt="CORE IDENTITY"))
    prompt = build_system_prompt(
        soul,
        None,
        _Session(),
        "What are your limitations?",
        [],
        None,
        "skipped",
        {},
        [],
        set(),
    )
    assert "Machina self-model" in prompt
    assert "Harness playbook" not in prompt
    assert "This is a read-only" not in prompt
    assert "I cannot inspect" not in prompt


def test_catalog_returns_deep_sections_and_index() -> None:
    assert set(SECTIONS) >= set(self_model.SECTION_IDS)
    assert "deep" in SECTIONS
    index = catalog("deep")
    assert index["sections"] == list(self_model.SECTION_IDS)
    for section in self_model.SECTION_IDS:
        payload = catalog(section)
        assert payload["section"] == section
        assert payload["content"]
    with pytest.raises(ValueError):
        catalog("nope")


def test_generated_markdown_is_current_and_grounded() -> None:
    rendered = self_model.render_markdown()
    checked_in = (ROOT / "docs" / "SELF_MODEL.md").read_text(encoding="utf-8")
    assert checked_in == rendered
    assert len(rendered) > 30_000
    for heading in (
        "## Canonical counts",
        "## Identity and scope",
        "## Architecture and request lifecycle",
        "### Every built-in tool",
        "## Provider inventory",
        "## Mode inventory",
        "## Mechanisms",
        "## Configuration keys named by this model",
        "## Self-knowledge routing",
    ):
        assert heading in rendered, heading


def test_catalog_still_serializes_without_secret_material() -> None:
    text = json.dumps(catalog("all"))
    for marker in ("sk-", "api_key", "ANTHROPIC_API_KEY", "password"):
        assert marker not in text
