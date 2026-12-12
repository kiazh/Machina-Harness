"""Read-only, session-bound inspection of harness settings and learning state."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from machina import interop as interop_mod
from machina.core.exceptions import ToolError
from machina.core.self_knowledge import FEATURES, configuration
from machina.core.session import session_manager
from machina.memory.growth import growth_store
from machina.memory.redaction import redact_value
from machina.observability.diagnostics import record_failure
from machina.tools.agents import active_agent_scope
from machina.tools.base import registry
from machina.workspace.service import (
    CODE_INTELLIGENCE_OPERATIONS,
    active_workspace_service,
)

_MAX_STATUS_BYTES = 8500


def _blocking_status_sections() -> dict:
    """Filesystem/registry scans that cannot be interrupted on the loop."""
    # Deferred: keeps the tools -> core module-level import census flat.
    from machina.core.web_backends import web_backend_status

    return {
        "installed": _installed_inventory(),
        "harnesses": interop_mod.state_summary(),
        "harness_features": _harness_features_summary(),
        "web_backends": web_backend_status(),
    }


@registry.register(
    name="harness_status",
    description="Read current harness configuration, persona, and this agent's saved learning/RSI state. Use for live feature/settings questions; read-only, no secrets or other agents' state.",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)
async def harness_status() -> str:
    async def snapshot() -> dict:
        agent_id, session_id = await active_agent_scope()
        session = await session_manager.get(session_id)
        if session is None or session.agent_id != agent_id:
            raise ToolError("harness_status requires an owned active session")
        from machina.core.config import config

        growth = await growth_store.get(agent_id)
        rsi = await growth_store.rsi_status(agent_id)
        # Run the blocking filesystem/registry scans in a worker so the 2 s
        # deadline below is real (the old inline call ignored wait_for).
        blocking = await asyncio.to_thread(_blocking_status_sections)
        persona = await _persona_summary(agent_id, growth["notes"])
        return {
            # This is a property of the status inspection tool, not a
            # restriction on the session. Keep the name explicit so a model
            # does not read it as "the whole turn is read-only".
            "tool_effect": "read-only inspection",
            # Compatibility alias for older callers/tests; the tool never writes.
            "read_only": True,
            "session": {
                "agent_id": agent_id,
                "session_id": str(session_id),
                "mode": session.execution_mode,
                "writes_allowed": session.execution_mode in {"workspace", "sandbox", "full"},
            },
            "configuration": configuration(session),
            "persona_description": config.get("persona_description"),
            "effective_persona": persona,
            "learning": {
                "notes": growth["notes"],
                "note_count": len(growth["notes"]),
                "interactions": growth["interactions"],
                "human_feedback_count": growth["feedback_count"],
                "rsi": {
                    key: rsi[key]
                    for key in (
                        "enabled",
                        "revision",
                        "trial",
                        "observations",
                        "automatic_observations",
                        "human_ratings",
                    )
                    if key in rsi
                },
            },
            "features": FEATURES,
            "installed": blocking["installed"],
            # Spawn-free (state file + PATH lookup only): lets the agent answer
            # "are you connected to opencode?" truthfully without a live probe.
            "harnesses": blocking["harnesses"],
            # Cached feature inventory (models/agents/MCP) from the last
            # explicit probe. No subprocess is spawned on this status path.
            "harness_features": blocking["harness_features"],
            "workspace": _workspace_section(),
        }

    try:
        result = await asyncio.wait_for(snapshot(), timeout=2)
    except ToolError:
        raise
    except Exception:
        # Driver failures can contain credential-bearing DSNs; never echo them.
        raise ToolError("Harness status unavailable; current state could not be verified") from None
    safe = redact_value(result)

    def _shrink() -> str:
        return json.dumps(safe, ensure_ascii=False, separators=(",", ":"))

    # Truncation ladder, lowest-value context first: duplicated/recoverable
    # detail (inventory names, the FEATURE_BRIEFS duplicate, workspace profiles,
    # persona display config) shrinks before live learning state (notes, then
    # the pinned RSI trial). The final guard refuses rather than emitting
    # truncated JSON; every omitted field is marked so absence is never
    # misread as emptiness.
    serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES and "installed" in safe:
        # Inventory names are detail; the per-source counts remain.
        installed = safe["installed"]
        for source, entry in (installed.get("skills_by_source") or {}).items():
            if isinstance(entry, dict) and entry.pop("names", None) is not None:
                installed.setdefault("installed_omitted", []).append(source)
        serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES and safe.get("features"):
        # The feature map is recoverable from the deep self-model and catalog;
        # live learning state cannot be recovered from them, so the map is
        # dropped before notes (never silently: absence is disclosed).
        safe["features"] = {}
        safe["features_omitted"] = (
            "See harness_catalog(section='deep') or docs/SELF_MODEL.md; omitted for response size"
        )
        serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES:
        workspace = safe.get("workspace")
        if isinstance(workspace, dict) and workspace.pop("profiles", None):
            workspace["profiles_omitted"] = "Inspect /lsp status"
            serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES:
        # Recoverable display config: the /persona editor holds the real value.
        # Drop it before live learning notes (which are evidence, not config).
        safe["persona_description"] = None
        safe["persona_description_omitted"] = "Inspect description in the /persona Add editor"
        serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES:
        # Keep JSON valid for the agent's bounded tool-message budget. Never
        # turn omitted notes into evidence that learning has no saved state.
        safe["learning"]["notes"] = {}
        safe["learning"]["notes_omitted"] = "Inspect full notes with /growth show"
        serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES and safe["learning"]["rsi"].get("trial") is not None:
        safe["learning"]["rsi"]["trial"] = None
        safe["learning"]["rsi"]["trial_omitted"] = "Inspect full trial with /growth show"
        serialized = _shrink()
    if len(serialized) > _MAX_STATUS_BYTES:
        # Corrupt/legacy state must not defeat the tool-message bound and yield
        # truncated JSON. Refuse safely instead of implying omitted data is empty.
        raise ToolError("Harness status exceeds the response limit; inspect /persona and /growth")
    return serialized


@registry.register(
    name="harness_features",
    description=(
        "Inspect the live capability inventory of installed external harnesses: "
        "available models, agents, MCP servers, auth providers, and plugins. "
        "Read-only. Use refresh=true for a fresh bounded probe; otherwise returns "
        "the cached inventory with its age and staleness."
    ),
    parameters={
        "type": "object",
        "properties": {
            "refresh": {
                "type": "boolean",
                "description": "Run a fresh bounded probe instead of reading the cache",
            }
        },
        "additionalProperties": False,
    },
)
async def harness_features(refresh: bool = False) -> str:
    """Return cached or freshly probed harness capabilities."""
    from machina.core import harness_inventory

    try:
        if refresh:
            payload = await asyncio.wait_for(
                asyncio.to_thread(harness_inventory.cached, refresh=True),
                timeout=40,
            )
        else:
            payload = harness_inventory.cached(refresh=False)
    except TimeoutError:
        raise ToolError("harness feature probe timed out") from None
    except Exception:
        raise ToolError("harness feature inventory unavailable") from None
    return json.dumps(redact_value(payload), ensure_ascii=False, separators=(",", ":"))


def _catalog_sections() -> tuple[str, ...]:
    """Deferred so the tool registry does not add a module-level core import."""
    from machina.core.self_model import CATALOG_SECTIONS

    return CATALOG_SECTIONS


@registry.register(
    name="harness_catalog",
    description=(
        "Return Machina's capability catalog: the deep section index, workflows, surfaces, "
        "mechanisms, every built-in tool with effects, providers, modes, job types, approval "
        "states, route roles, transports, cost tiers, memory categories, and reducer formats. "
        "Use section=deep for the section index; section=identity|architecture|tools|"
        "providers|authority|context|workflows|delegation|extensions|operations|limitations|"
        "self_change for one precise page; section=all for the original inventory. "
        "Read-only; no secrets."
    ),
    parameters={
        "type": "object",
        "properties": {
            "section": {
                "type": "string",
                "enum": list(_catalog_sections()),
                "description": "Catalog section to return (default summary)",
            }
        },
        "additionalProperties": False,
    },
)
async def harness_catalog(section: str = "summary") -> str:
    """Return one section of the generated capability catalog."""
    from machina.core.capability_catalog import SECTIONS, catalog

    normalized = (section or "summary").strip().lower()
    if normalized not in SECTIONS:
        raise ToolError(f"section must be one of: {', '.join(SECTIONS)}")
    try:
        payload = catalog(normalized)
    except Exception:
        raise ToolError("Capability catalog unavailable") from None
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _harness_features_summary() -> dict:
    try:
        from machina.core import harness_inventory

        return harness_inventory.summary()
    except Exception as error:
        record_failure("tools.harness.harness_features", error)
        return {"available": False}


def _installed_inventory() -> dict:
    """Bounded skill inventory by provenance for self-knowledge questions.

    Bundled skills are reported by count only (hundreds of names would
    exhaust the tool-message budget); custom sources list names. Skills
    installed from repo links carry an install manifest: they report as
    url provenance with their source link instead of merging into local.
    A registry failure is marked unavailable rather than reported as an
    empty inventory.
    """
    try:
        import machina.skills.registry as skills_module

        registry = skills_module.skill_registry
        registry.load_all()
        by_source: dict[str, list[str]] = {}
        for skill in registry.list_skills():
            if not skill.enabled:
                continue
            by_source.setdefault(_provenance_of(registry, skill), []).append(skill.name)
        inventory: dict[str, dict] = {}
        for source, names in sorted(by_source.items()):
            entry: dict = {"count": len(names)}
            if source != "builtin-ecc":
                entry["names"] = sorted(names)[:30]
            inventory[source] = entry
        return {"skills_by_source": inventory}
    except Exception:
        return {"skills_by_source": {}, "inventory_unavailable": True}


def _provenance_of(registry, skill) -> str:
    """Resolve display provenance, consulting install manifests for locals."""
    if (skill.source_type or "local") != "local":
        return skill.source_type
    candidates = {Path(skill.file_path).parent}
    try:
        candidates.add(registry.skills_dir / skill.name.lower())
    except (OSError, ValueError):
        pass
    for directory in candidates:
        try:
            manifest = json.loads(
                (directory / ".install-manifest.json").read_text(encoding="utf-8")
            )
        except (ValueError, OSError):
            continue
        source = manifest.get("source", "")
        if isinstance(source, str) and source.startswith("https://github.com/"):
            return f"url:{source}"
    return "local"


def _workspace_section() -> dict:
    """Live workspace facts for the T10 status surface (plan §20).

    Reads the process's active :class:`WorkspaceService` — the same instance
    the gateway opened — and reports labels/states/counts only: the root
    *label* (never the full private path), trust/epoch, per-language server
    states with generations, the open-mirror count and the operations the
    read-only ``code_intelligence`` tool exposes. File contents, diagnostics
    text and unsaved buffer text never appear here.
    """
    try:
        service = active_workspace_service()
        facts = service.status_facts() if service is not None else None
    except Exception as error:
        record_failure("tools.harness.workspace", error)
        return {"available": False, "state_unavailable": True}
    if facts is None:
        return {"available": False}
    return {
        "available": True,
        "root_label": facts["root_label"],
        "trusted": facts["trusted"],
        "epoch": facts["epoch"],
        "mirrors": facts["mirrors"],
        "profiles": facts["profiles"],
        "operations": list(CODE_INTELLIGENCE_OPERATIONS),
    }


async def _persona_summary(agent_id: str, notes: dict) -> dict:
    """Bounded, owned identity status.

    "No agent definition" and "resolution failed" are distinct typed states
    (``reason`` is machine-readable, never the exception text), so an
    unreadable persona is never reported as an absent one.
    """
    try:
        from machina.core.agent_def import agent_registry
        from machina.core.config import config
        from machina.soulspec.adapters import MachinaAdapter
        from machina.soulspec.runtime import resolve_persona

        definition = await agent_registry.get(agent_id)
        if definition is None:
            return {"available": False, "reason": "no_agent_definition"}
        spec = MachinaAdapter.to_soulspec(definition)
        effective = resolve_persona(
            spec,
            requested_style=config.get("persona_description")
            or (spec.persona.requested_style if spec.persona else ""),
            notes=notes,
            growth_enabled=bool(
                config.get("memory_enabled") and config.get("personality_growth_enabled")
            ),
        )
        p = effective.persona
        return {
            "available": True,
            "format": "SoulSpec",
            "agent_id": agent_id,
            "name": p.name[:100],
            "source": definition.source,
            "values_count": len(p.values),
            "traits_count": len(p.traits),
            "voice": {"tone": str(p.voice.tone)[:100], "style": str(p.voice.style)[:100]}
            if p.voice
            else None,
            "human_style_set": bool(p.requested_style),
            "active_learned_notes": len(p.learned_notes),
            "learning_enabled": effective.learning_enabled,
        }
    except Exception as error:
        # Resolution failure is a distinct typed state; the exception text is
        # never echoed (driver errors can carry credential-bearing details).
        record_failure("tools.harness.persona", error)
        return {"available": False, "reason": "persona_resolution_failed"}


@registry.register(
    name="harness_playbook",
    description=(
        "Read a deterministic quality checklist for a task type: bug-fix, feature, "
        "refactor, perf, review, research, explore. Omit name to list them."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "default": "",
                "description": "Playbook name; omit to list available playbooks",
            }
        },
        "additionalProperties": False,
    },
)
async def harness_playbook(name: str = "") -> str:
    """Return one compact harness playbook or the list."""
    from machina.core.playbooks import PLAYBOOK_SUMMARIES, PLAYBOOKS

    normalized = (name or "").strip().lower().replace("_", "-")
    if not normalized:
        return "\n".join(f"{key}: {PLAYBOOK_SUMMARIES[key]}" for key in PLAYBOOKS)
    text = PLAYBOOKS.get(normalized)
    if text is None:
        raise ToolError("name must be one of: " + ", ".join(PLAYBOOKS))
    return text
