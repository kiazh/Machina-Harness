"""Generated, read-only inventory of everything the harness can do.

The always-on prompt gets a compact index built from the constants below; the
``harness_catalog`` tool returns the detailed sections. Names are pinned to the
live registries by ``tests/test_capability_catalog.py`` so the model's
self-knowledge cannot silently drift from the implementation.

No database, filesystem, provider request, credential, or secret is read here.
"""

from __future__ import annotations

from typing import Any

from machina.core.provider import PROVIDERS
from machina.core.routing.types import (
    COST_TIERS,
    ORCHESTRATION_MODES,
    ROLES,
    TRANSPORTS,
)
from machina.core.session_mode import MODES

SECTIONS: tuple[str, ...] = (
    "summary",
    "tools",
    "providers",
    "vocabularies",
    "surfaces",
    "workflows",
    "all",
)

SURFACES: tuple[str, ...] = (
    "terminal UI (chat, editor, explorer, approval cards)",
    "CLI (headless chat, sessions, memory, jobs, routing)",
    "HTTP API (REST + server-sent events)",
    "MCP server (inbound tools for other assistants)",
    "MCP client (outbound stdio and HTTP servers)",
    "external harness interop (OpenCode, Codex, Hermes)",
    "remote host (persistent tmux shell + loopback browser bridge)",
)

MECHANISMS: dict[str, str] = {
    "sessions": "durable conversations with pins, goals, fork, export, search, and resume",
    "steering": "queued mid-turn user guidance applied at safe tool boundaries",
    "questions": "interactive multiple-choice questions that pause and resume the current turn",
    "terminal": "foreground commands and background shell jobs with output, wait, and stop",
    "context": "typed chunks, token budget, projection, compaction/checkpoints, continuity, artifacts, reducers",
    "memory": "consolidation, scoring, dedupe, redaction/provenance, optional approval, hybrid retrieval, digest, growth/RSI",
    "permissions": "canonical digest, allow/deny/review, durable approvals and grants, modes, execution revalidation",
    "routing": "connected-model inventory; planner/supervisor/worker/utility fit; cost tiers; pins and fallbacks; native/proxy/MCP transports",
    "orchestration": "task classification, delegation, dependency-aware parallel plans, supervisor synthesis",
    "repair": "TaskRun phases, evidence tracking, turn/token caps, repeated-loop stops, verification gate",
    "jobs": "interval, cron, heartbeat, and script jobs; durable approval pause and explicit resume",
    "skills": "catalog-first, stage-aware loading, revisions, learning review, marketplace",
    "rag": "document ingestion, embeddings, hybrid search, reranking",
    "workspace": "editor, explorer, language servers, quick open, diagnostics, git review",
    "web": "search, extract, crawl, research, public browser, OpenCLI",
    "artifacts": "store-before-publish, character paging, literal search, metadata inspection",
    "mcp": "catalog-first remote tools, namespaced calls, optional OAuth",
    "interop": "register Machina's MCP server with external harnesses, or delegate bounded work to them",
    "host": "persistent remote shell; /host setup installs tmux/ttyd and a loopback browser bridge, with start/status/url/attach/stop; host-level installs need human consent",
    "media": "inline images from the UI, pinned now-playing control",
    "observability": "audit events, traces, metrics, diagnostics, safe logging",
    "accounting": "normalized usage, cache categories, pricing provenance, budgets",
}

#: End-to-end recipes for the requests users actually make. These are
#: on-demand catalog facts, not always-on prompt text.
WORKFLOWS: dict[str, str] = {
    "install_skill": (
        "GitHub repo: repo_stage(url) -> show the digest -> if the user asked to "
        "install, repo_activate(digest); its approval card confirms. Installed skills "
        "get schema-v2 metadata once. "
        "Repo agents/commands/plugins are inventory only; MCP drafts need /mcp review. "
        "Single skill file or URL: skill_learn(source) or `machina learn <source>`; "
        "both generate metadata."
    ),
    "install_mcp": (
        "HTTP endpoint: mcp_connect(url=...). Local stdio: mcp_connect(command=..., argv=[...]). "
        "A GitHub repo is not an endpoint: repo_stage reports config drafts; human reviews /mcp. "
        "Approval is required; OAuth needs browser consent."
    ),
    "change_setting": (
        "Read: config_get(key=...) or harness_status. Set a non-secret key: "
        "config_set(key, value, persist=true) with approval, or "
        "`machina config-set <key> <value> --persist`. Secrets: /keys or `machina auth`. "
        "Never guess a key."
    ),
    "add_subagent": (
        "Save a session with /agents save <name>, or write <agents dir>/<name>.yaml with "
        "name, description, system_prompt, tools[], optional model/provider, and "
        "task_families[]. Repo agent docs are inventory only and are not auto-wired. "
        "Auto-routing covers the 75 built-ins."
    ),
    "self_host": (
        "/host setup installs tmux/ttyd and a loopback browser bridge with SSH/Tailscale "
        "guidance; `machina host start|status|url|attach|stop` runs it. Host-level installs "
        "and consent are human steps; the agent cannot drive TUI overlays."
    ),
    "inspect_self": (
        "harness_catalog for workflows, surfaces, mechanisms, tools and providers; "
        "harness_status for live flags and learning state; /help for the UI command list."
    ),
}

#: Every built-in tool, grouped for the prompt index. ``catalog`` also unions
#: the live registry, so a newly registered tool cannot disappear from the
#: detailed catalog; the test pins this map to the registry.
TOOL_GROUPS: dict[str, tuple[str, ...]] = {
    "files and repo": (
        "read_file",
        "write_file",
        "edit_file",
        "list_files",
        "search_files",
        "repo_stage",
        "repo_activate",
        "learn_directory",
        "openspec_inspect",
        "plan_write",
    ),
    "terminal": ("terminal", "terminal_job", "compute"),
    "web and browser": (
        "web_search",
        "web_extract",
        "web_research",
        "web_crawl",
        "web_browse",
        "design_extract",
        "browser_verify",
        "web_verify",
        "web_form_inspect",
        "web_form_submit",
        "computer",
    ),
    "docs and RAG": ("index_document", "search_documents", "context_search", "context_read"),
    "apple": ("apple_mail_draft", "apple_mail_send", "apple_calendar_agenda", "calendar_find_slot"),
    "memory and recall": (
        "remember",
        "recall",
        "session_recall",
        "session_recall_window",
        "share_memory",
        "learn_personality",
        "propose_improvement",
    ),
    "skills": ("skill_list", "skill_read", "skill_resource", "skill_learn"),
    "settings": ("config_get", "config_set"),
    "agents and harnesses": (
        "delegate",
        "delegate_status",
        "peer_message",
        "list_agents",
        "harness_delegate",
        "harness_team",
        "harness_job",
        "harness_status",
        "harness_features",
        "harness_catalog",
        "harness_playbook",
    ),
    "routing": ("route_explain", "model_inventory"),
    "artifacts": ("artifact_describe", "artifact_read", "artifact_search"),
    "MCP": (
        "mcp_call",
        "mcp_connect",
        "mcp_describe",
        "mcp_disconnect",
        "mcp_list",
        "mcp_receipt_status",
    ),
    "plugins": ("plugin_list", "plugin_call"),
    "workspace": ("code_intelligence",),
    "interaction": ("ask_user", "tool_load", "tool_search", "tool_invoke"),
}

VOCABULARIES: dict[str, tuple[str, ...]] = {
    "modes": MODES,
    "terminal_backends": ("disabled", "local", "docker"),
    "orchestration_modes": ORCHESTRATION_MODES,
    "route_roles": ROLES,
    "transports": TRANSPORTS,
    "cost_tiers": COST_TIERS,
    "job_schedules": ("interval", "cron", "heartbeat"),
    "job_content": ("prompt", "script"),
    "job_states": ("idle", "running", "error", "paused_approval"),
    "approval_states": (
        "pending",
        "approved",
        "denied",
        "expired",
        "cancelled",
        "claimed",
        "completed",
        "failed",
    ),
    "session_states": ("active", "idle", "archived"),
    "delegation_states": (
        "queued",
        "running",
        "pending",
        "complete",
        "error",
        "cancelled",
        "waiting_approval",
        "interrupted",
    ),
    "memory_categories": ("preference", "decision", "fact", "event", "transient"),
    "usage_bases": ("provider", "provider_partial", "local_estimate", "missing", "failed"),
    "reducer_formats": ("tests", "diff", "json", "csv", "logs", "code", "head_tail"),
}

HUMAN_SURFACES: dict[str, str] = {
    "slash commands": "/help lists the terminal UI command registry; /help <command> shows usage and options; typing / filters it",
    "CLI": "`machina --help` and `<command> --help` list the command surface",
    "remote host": "/host setup; `machina host start|status|url|attach|stop`",
}


def _registry_tools() -> dict[str, Any]:
    """Lazy registry read: avoids an import cycle with ``tools.harness``."""
    try:
        import machina.tools  # noqa: F401 - registers every built-in tool
        from machina.tools.base import registry

        return dict(registry.visible_tools)
    except Exception:
        return {}


def _tool_entries(description_limit: int = 160) -> list[dict[str, Any]]:
    tools = _registry_tools()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group, names in TOOL_GROUPS.items():
        for name in names:
            tool = tools.get(name)
            seen.add(name)
            rows.append(
                {
                    "name": name,
                    "group": group,
                    "effects": list(getattr(tool, "effects", ())),
                    "description": _one_line(getattr(tool, "description", ""), description_limit),
                }
            )
    for name in sorted(set(tools) - seen):
        rows.append(
            {
                "name": name,
                "group": "other",
                "effects": list(getattr(tools[name], "effects", ())),
                "description": _one_line(
                    getattr(tools[name], "description", ""), description_limit
                ),
            }
        )
    return rows


def _one_line(text: Any, limit: int = 160) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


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
        "Use harness_catalog for workflows, tool effects, and descriptions. Help: /help and `machina --help`."
    )


def catalog(section: str = "summary") -> dict[str, Any]:
    """Return one catalog section, or ``all`` for the complete inventory."""
    if section not in SECTIONS:
        raise ValueError(f"section must be one of: {', '.join(SECTIONS)}")
    tools = _tool_entries(description_limit=110 if section == "all" else 160)
    payload: dict[str, Any] = {"tool_effect": "read-only inspection", "section": section}
    if section in {"summary", "all"}:
        payload["tool_groups"] = {group: list(names) for group, names in TOOL_GROUPS.items()}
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
        "tools": len(tools),
        "providers": len(PROVIDERS),
        "surfaces": len(SURFACES),
        "mechanisms": len(MECHANISMS),
    }
    return payload
