"""Read-only catalog over the canonical self-model and live registries.

The prose, inventories, generated tool table, and deep section renderer live in
:mod:`machina.core.self_model`. This module keeps the compact always-on index
and the ``harness_catalog`` section payloads. Names are pinned to the live
registries by ``tests/test_capability_catalog.py`` and
``tests/test_self_model.py``; do not duplicate the prose here.

No database, filesystem, provider request, credential, or secret is read here.
"""

from __future__ import annotations

from typing import Any

from machina.core.provider import PROVIDERS
from machina.core.self_model import (
    CATALOG_SECTIONS,
    MECHANISMS,
    SECTION_IDS,
    SURFACES,
    TOOL_GROUPS,
    VOCABULARIES,
    WORKFLOWS,
    canonical_counts,
    deep_index,
    render_section,
    tool_entries,
)

SECTIONS: tuple[str, ...] = CATALOG_SECTIONS

HUMAN_SURFACES: dict[str, str] = {
    "slash commands": (
        "/help lists the terminal UI command registry; /help <command> shows usage and "
        "options; typing / filters it"
    ),
    "CLI": "`machina --help` and `<command> --help` list the command surface",
    "remote host": "/host setup; `machina host start|status|url|attach|stop`",
}


def capability_index(*, offered: set[str] | None = None) -> str:
    """Compact always-on index; ``offered`` is the exact callable set."""
    offered = set(offered or ())
    tool_groups = "; ".join(f"{group}: {', '.join(names)}" for group, names in TOOL_GROUPS.items())
    vocab = "; ".join(f"{name}: {'/'.join(values)}" for name, values in VOCABULARIES.items())
    surfaces = "; ".join(SURFACES)
    mechanisms = ", ".join(MECHANISMS)
    offered_text = ", ".join(sorted(offered)) if offered else "none"
    return (
        "Capability index\n"
        f"Surfaces: {surfaces}.\n"
        f"Mechanisms: {mechanisms}.\n"
        f"Built-in tools: {tool_groups}.\n"
        f"Providers: {', '.join(PROVIDERS)}.\n"
        f"Vocabularies: {vocab}.\n"
        f"Offered to this agent now: {offered_text}.\n"
        "Only offered tools are callable now. "
        "Use harness_catalog for workflows, tool effects, and descriptions. "
        "Help: /help and `machina --help`."
    )


def catalog(section: str = "summary") -> dict[str, Any]:
    """Return one catalog section, or ``all`` for the complete inventory."""
    if section not in SECTIONS:
        raise ValueError(f"section must be one of: {', '.join(SECTIONS)}")
    counts = canonical_counts()
    payload: dict[str, Any] = {"tool_effect": "read-only inspection", "section": section}
    if section in SECTION_IDS:
        payload["content"] = render_section(section, markdown=False)
        payload["counts"] = counts
        return payload
    if section == "deep":
        payload["index"] = deep_index()
        payload["sections"] = list(SECTION_IDS)
        payload["counts"] = counts
        return payload
    tools = tool_entries(limit=110 if section == "all" else 160)
    if section in {"summary", "all"}:
        payload["tool_groups"] = {group: list(names) for group, names in TOOL_GROUPS.items()}
        payload["deep_sections"] = list(SECTION_IDS)
    if section in {"tools", "all"}:
        payload["tools"] = tools
    if section in {"summary", "providers", "all"}:
        payload["providers"] = list(PROVIDERS)
    if section in {"summary", "vocabularies", "all"}:
        payload["vocabularies"] = {name: list(values) for name, values in VOCABULARIES.items()}
    if section in {"summary", "surfaces", "all"}:
        payload["surfaces"] = list(SURFACES)
        payload["mechanisms"] = dict(MECHANISMS)
        payload["human_surfaces"] = dict(HUMAN_SURFACES)
    if section in {"summary", "workflows", "all"}:
        payload["workflows"] = dict(WORKFLOWS)
    payload["counts"] = {
        "tools": counts["tools"],
        "providers": counts["providers"],
        "surfaces": counts["surfaces"],
        "mechanisms": counts["mechanisms"],
        "playbooks": counts["playbooks"],
        "agents": counts["agents"],
    }
    return payload
