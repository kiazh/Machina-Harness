"""Deep self-model brief and safe current flags, shared by prompts and inspection.

No filesystem, database, provider requests or secret configuration enumeration
at import time. Feature facts are distinct from configuration and observed
learning evidence.

The canonical prose, inventories, and generation contract live in
:mod:`machina.core.self_model`. This module owns the prompt-facing composition:
the compact orientation paid on ordinary turns, the deep sectioned brief paid
only for self-knowledge questions, and the allowlisted live flags shared with
``harness_status``. Keep the compact string stable: it is pinned by the token
budget and ordinary-turn prompt tests.
"""

from __future__ import annotations

import json

from machina.core.config import config
from machina.core.models import Session
from machina.core.self_model import FEATURE_BRIEFS, render_deep_brief
from machina.core.session_mode import MODES
from machina.memory.persona import EmotionTopology
from machina.workspace.service import (
    CODE_INTELLIGENCE_OPERATIONS,
    active_workspace_service,
)

# ``harness_status`` serializes this map alongside live learning state inside
# its 8,500-byte budget. Keep entries compact; the deep answer-bearing detail
# lives in ``self_model.SECTIONS`` and is paid only for self-knowledge turns.
FEATURES = FEATURE_BRIEFS


def compact_capability_context(session: Session, *, tool_names: set[str], growth_state: str) -> str:
    """Bounded capability orientation for ordinary turns.

    The full feature manual is intentionally not repeated in every request.
    Normal turns get the current flags and a pointer to ``harness_catalog``
    and ``harness_status``. The model reads the catalog when a feature
    question actually needs it, instead of paying for every brief up front.
    """
    flags = {**configuration(session), "growth_turn": growth_state}
    inspection = (
        " Call harness_status for live settings or learning state."
        if "harness_status" in tool_names
        else " Live inspection is unavailable to this agent; offer the relevant UI command."
    )
    catalog = (
        "" if "harness_catalog" in tool_names else " Load it with tool_load if it is not visible."
    )
    return (
        "\n\nHarness capabilities: you are Machina (not OpenCode/Codex/Hermes). Change your "
        "own settings/providers/MCP/skills with Machina tools/commands (config_get/config_set, "
        "mcp_connect, skill_learn/repo_stage, /provider /settings /mcp /skills, `machina` CLI); "
        "never edit another harness's config unless asked. Feature facts: harness_catalog, not "
        "guesses. Current config (enabled ≠ learned; RSI: no code or weights; /growth shows evidence): "
        + json.dumps(flags, separators=(",", ":"))
        + _mcp_connector_summary(tool_names)
        + catalog
        + inspection
    )


def configuration(session: Session) -> dict:
    """Allowlisted knobs only; enabled configuration does not prove readiness."""
    memory = bool(config.get("memory_enabled"))
    growth = memory and bool(config.get("personality_growth_enabled"))
    emotion = config.get("persona_default_emotion")
    # This string setting is not enum-validated on input. Never expose arbitrary
    # text in the always-on prompt; unknown values use the topology's neutral profile.
    emotion = emotion.strip().lower() if isinstance(emotion, str) else ""
    if emotion not in EmotionTopology.EMOTION_PROFILES:
        emotion = "unrecognized (neutral fallback)"
    mode = getattr(session, "execution_mode", None)
    mode = mode if mode in MODES else "unknown"
    return {
        "memory": memory,
        "growth": growth,
        "rsi": growth and bool(config.get("rsi_enabled")),
        "persona_lenses": bool(config.get("persona_memory_enabled")),
        "default_emotion": emotion,
        "persona_set": bool(config.get("persona_description")),
        "learning_review": bool(config.get("learning_review_enabled")),
        "rag": bool(config.get("rag_enabled")),
        "compaction": bool(config.get("compression_enabled")),
        "mode": mode,
        "workspace": _workspace_summary(),
    }


def _workspace_summary() -> object:
    """Live workspace facts for this process, never file or buffer text.

    Computed from the active service's truth (``status_facts``): availability,
    root *label* (basename only — full private paths stay out of the prompt),
    per-language server states and the operation names the read-only
    ``code_intelligence`` tool exposes. ``"none"`` when no workspace is open
    in this process; a failure to read live facts is reported as
    ``"unavailable"`` rather than as an absent workspace.
    """
    try:
        service = active_workspace_service()
        facts = service.status_facts() if service is not None else None
    except Exception:
        return "unavailable"
    if facts is None:
        return "none"
    return {
        "available": True,
        "root_label": facts["root_label"],
        "trusted": facts["trusted"],
        "profiles": {language: row["state"] for language, row in facts["profiles"].items()},
        "operations": list(CODE_INTELLIGENCE_OPERATIONS),
    }


def _mcp_connector_summary(tool_names: set[str]) -> str:
    """Bounded connected-connector inventory for automatic MCP routing.

    Reads only the in-process registry and connection state: no refresh,
    network call, connection launch, secret material or tool schema. When the
    runtime has not created its connector service yet, the section is omitted.
    """
    if not {"mcp_list", "mcp_call"} <= tool_names:
        return ""
    try:
        from machina.core.runtime import runtime_services

        service = getattr(runtime_services, "_connector_service", None)
        if service is None:
            return ""
        rows: list[str] = []
        for config in service.registry.list():
            if not getattr(config, "enabled", True):
                continue
            status = service.manager.status(config.id)
            state = str(status.get("state") or "unknown")
            tools = service.registry.tools_for(config.id)
            names = [str(tool.remote_name or tool.name) for tool in tools[:8]]
            suffix = f"; tools: {', '.join(names)}" if names else "; no catalog cached"
            rows.append(f"- {config.id} ({state}{suffix})")
        if not rows:
            return ""
        return (
            "\n\nMCP connectors in this runtime (use them automatically when the "
            "request needs their app or service):\n"
            + "\n".join(rows)
            + "\nCall mcp_list with connector=<id> for the full tool page, "
            "mcp_describe for the exact schema, then mcp_call. A connected "
            "connector must not be reported as unavailable."
        )
    except Exception:
        return ""


# Compatibility surface for external harness tests and custom-agent callers.
# The default stays the bounded feature brief callers already know; the deep
# sectioned model is opt-in and is what production pays for a detected
# self-knowledge question.
def capability_context(
    session: Session,
    *,
    tool_names: set[str],
    growth_state: str,
    self_query: bool = False,
) -> str:
    """Bounded feature brief by default; the deep self-model for self questions."""
    flags = {**configuration(session), "growth_turn": growth_state}
    if self_query:
        return render_deep_brief(
            offered=tool_names,
            flags=flags,
            extras=_mcp_connector_summary(tool_names),
            self_query=True,
        )
    facts = "\n".join(f"{name}: {description}" for name, description in FEATURES.items())
    inspection = (
        " Use harness_status only for requested live settings or learning state."
        if "harness_status" in tool_names
        else " Live inspection is unavailable to this agent; offer the relevant UI command."
    )
    return (
        "\n\nHarness capabilities (implementation facts):\n"
        "Feature details:\n"
        + facts
        + "\nCurrent configuration (enabled is not proof of successful learning): "
        + json.dumps(flags, separators=(",", ":"))
        + _mcp_connector_summary(tool_names)
        + "\nAnswer from this brief. Do not infer features from chat or empty notes, "
        "claim unobserved improvement, or invent unavailable tools." + inspection
    )
