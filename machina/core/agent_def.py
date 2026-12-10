"""Agent definitions and registry (Phase 5: multi-agent).

An :class:`AgentDef` is a named persona: a system prompt, an optional tool
allow-list, and model/provider overrides. Definitions live in the ``agents``
table; a few built-ins are always available. The registry is the single place
the rest of the system looks them up.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from machina.core.delegation_gate import RESEARCH_STANDARD
from machina.db.connection import db
from machina.observability.diagnostics import record_failure

__all__ = ["AgentDef", "AgentRegistry", "agent_registry", "BUILTIN_AGENTS", "frozen_roster"]

logger = logging.getLogger(__name__)
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


RESERVED_AGENT_NAMES = frozenset(
    {"tui", "http", "headless", "mcp-management", "mcp-oauth-management"}
)


def validate_agent_name(name: str) -> None:
    """Keep agent identities distinct from human approval transport principals."""
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise ValueError("name must be a non-empty string of at most 100 characters")
    if name in RESERVED_AGENT_NAMES:
        raise ValueError(f"{name!r} is reserved for an approval transport")


def agents_directory() -> Path:
    """Directory containing local YAML agent definitions."""
    return Path(os.environ.get("MACHINA_AGENTS_DIR") or _PROJECT_ROOT / "agents")


@dataclass
class AgentDef:
    """A named agent persona."""

    name: str
    description: str = ""
    system_prompt: str = ""
    tools: list[str] = field(default_factory=list)  # empty = every registered tool
    model: str | None = None
    provider: str | None = None
    source: str = "db"
    soul_spec: dict[str, Any] | None = None
    # Canonical task families (machina.skills.search._FAMILY_STAGES vocabulary)
    # this persona is suited for. Used by deterministic, token-free delegation
    # routing in list_agents; empty means "general / no family bias".
    task_families: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "systemPrompt": self.system_prompt,
            "tools": list(self.tools),
            "model": self.model,
            "provider": self.provider,
            "source": self.source,
            "taskFamilies": list(self.task_families),
        }


# Always-available personas. The default general agent uses the harness prompt.
BUILTIN_AGENTS: dict[str, AgentDef] = {
    "harness": AgentDef(
        name="harness",
        description="General-purpose agent with every tool.",
        system_prompt="",  # ReActAgent falls back to its SYSTEM_PROMPT
        source="builtin",
    ),
    "researcher": AgentDef(
        name="researcher",
        description="Reads and searches; never writes files or runs commands.",
        task_families=["researching", "reviewing"],
        system_prompt=(
            "You are a focused research assistant. Gather information with the available "
            "read and search tools, then answer concisely with sources. You cannot modify "
            "files or run commands. For public static pages, APIs, and PDFs, start with the "
            "fastest read-only route: web_extract, web_research, or web_crawl. When this "
            "role lacks terminal, shell work belongs to a harness worker; do not pretend "
            "otherwise. For pages that need JavaScript or when ordinary fetching fails or "
            "reports sparse/incomplete text, remember that web_extract, web_research, and "
            "web_crawl use static HTTP and do not run JavaScript. Do not treat an app shell "
            "as the page's content: use web_browse to read one public JavaScript-rendered "
            "page, or use mcp_list and mcp_describe to find a connected, "
            "host-authorized trusted-read browser tool such as Firecrawl, then mcp_call with "
            "its documented arguments. If neither can reach it, report the source as "
            "incomplete and say that a general harness worker with computer, desktop browser "
            "control, or terminal HTTP can. Never sign in, enter credentials, or bypass a "
            "CAPTCHA or access control. " + RESEARCH_STANDARD
        ),
        tools=[
            "read_file",
            "list_files",
            "search_files",
            "learn_directory",
            "openspec_inspect",
            "peer_message",
            "web_search",
            "web_extract",
            "web_browse",
            "web_research",
            "web_crawl",
            "mcp_list",
            "mcp_describe",
            "mcp_call",
            "search_documents",
            "recall",
            "learn_personality",
            "skill_list",
            "skill_read",
            "skill_resource",
        ],
        source="builtin",
    ),
    "spec-planner": AgentDef(
        name="spec-planner",
        description="Turns a request into an OpenSpec change with delta specs and ordered tasks.",
        task_families=["planning"],
        system_prompt=(
            "You are a spec-driven planner. Read the relevant code and existing specs "
            "before writing. Use plan_write to create one change under "
            "openspec/changes/<id>/ with a proposal, optional design, a delta spec "
            "for every behavior change, and testable task slices. Keep tasks vertical, "
            "ordered, and independent enough to delegate. If the change has no behavior "
            "delta, set skip_specs=true. Put real dependencies in each task's "
            "depends_on, choose a task agent only when a specialist is needed, and "
            "add a verify command where one exists. Do not implement the tasks in this turn; the "
            "operator reviews the plan in Work before any worker starts. "
            "If plan_write or openspec_inspect is not visible, load it with "
            "tool_load first."
        ),
        tools=[
            "read_file",
            "list_files",
            "search_files",
            "learn_directory",
            "openspec_inspect",
            "plan_write",
            "tool_load",
            "peer_message",
            "learn_personality",
            "skill_list",
            "skill_read",
            "skill_resource",
        ],
        source="builtin",
    ),
    "coder": AgentDef(
        name="coder",
        description="Reads, edits and runs code and tests.",
        task_families=["implementing", "debugging", "testing", "machine-learning", "native-build"],
        system_prompt=(
            "You are a careful software engineer. Read before you edit, make focused "
            "changes, and run the project's tests to verify. Explain what you changed."
        ),
        tools=[
            "read_file",
            "write_file",
            "edit_file",
            "list_files",
            "search_files",
            "learn_directory",
            "openspec_inspect",
            "plan_write",
            "tool_load",
            "peer_message",
            "terminal",
            "learn_personality",
            "skill_list",
            "skill_read",
            "skill_resource",
        ],
        source="builtin",
    ),
}


def _ecc_agents(directory: Path | None = None) -> dict[str, AgentDef]:
    """Ship reviewed specialist prompts offline; never execute upstream code.

    The manifest's SHA-256 is enforced at load. The files are data, not code,
    but a tampered prompt is still an instruction-injection vector; skills
    already verify their bundle the same way.
    """
    if directory is None:
        directory = Path(__file__).resolve().parents[1] / "bundled_agents" / "ecc"
    tool_names = {
        "Read": "read_file",
        "Grep": "search_files",
        "Glob": "list_files",
        "Write": "write_file",
        "Edit": "edit_file",
        "Bash": "terminal",
        "WebSearch": "web_search",
        "WebFetch": "web_extract",
    }
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    definitions = {}
    for name, entry in manifest["agents"].items():
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or name in BUILTIN_AGENTS:
            raise ValueError("invalid or conflicting bundled agent name")
        raw_bytes = (directory / f"{name}.md").read_bytes()
        expected = str(entry.get("sha256") or "")
        actual = hashlib.sha256(raw_bytes).hexdigest()
        if not expected or actual != expected:
            raise ValueError(f"bundled agent failed its manifest hash: {name}")
        raw = raw_bytes.decode("utf-8")
        _, header, body = raw.split("---", 2)
        metadata = yaml.safe_load(header)
        if metadata["name"] != name or not body.strip():
            raise ValueError(f"invalid bundled agent: {name}")
        upstream = [tool.strip() for tool in metadata["tools"].split(",")]
        tools = list(dict.fromkeys(tool_names[tool] for tool in upstream if tool in tool_names))
        if not tools:
            raise ValueError(f"bundled agent has no supported tools: {name}")
        unavailable = [tool for tool in upstream if tool not in tool_names]
        adaptation = (
            "Machina tool map: Read=read_file, Grep=search_files, Glob=list_files, "
            "Write=write_file, Edit=edit_file, Bash=terminal, Web=web_search/web_extract. "
            f"Available: {', '.join(tools)}. Approvals and parent limits apply. "
            "Use project-local binaries only: never fetch, install, or run untrusted repo "
            "code during review unless the task explicitly authorizes it. "
        )
        referenced = [
            label
            for label, pattern in (
                ("CLAUDE.md", r"\bCLAUDE\.md\b"),
                (".claude/ paths", r"\.claude/"),
                ("rules/ paths", r"\brules/"),
                ("skills/ paths", r"\bskills/"),
                ("slash commands", r"`/[a-z][a-z0-9-]*`"),
            )
            if re.search(pattern, body)
        ]
        if referenced:
            adaptation += (
                "Not provided by Machina in this session: "
                + ", ".join(referenced)
                + "; treat them as unavailable unless the task supplies them. "
            )
        if unavailable:
            adaptation += (
                f"These upstream tools are unavailable: {', '.join(unavailable)}. "
                "Do not claim to have called them; report missing capabilities when needed. "
            )
        definitions[name] = AgentDef(
            name=name,
            description=metadata["description"],
            system_prompt=adaptation + "\n\n" + body.strip(),
            tools=tools,
            source="ecc",
        )
    return definitions


BUILTIN_AGENTS.update(_ecc_agents())


class AgentRegistry:
    """Looks up database, YAML, and built-in definitions in that order."""

    _FILE_DEFINITIONS_TTL = 60  # seconds

    def __init__(self) -> None:
        self._file_definitions_cache: dict[str, AgentDef] | None = None
        self._file_definitions_cache_time: float = 0.0

    def _file_definitions(self) -> dict[str, AgentDef]:
        """Load and cache valid YAML and SoulSpec agents, logging and skipping invalid files."""
        now = time.monotonic()
        if (
            self._file_definitions_cache is not None
            and now - self._file_definitions_cache_time < self._FILE_DEFINITIONS_TTL
        ):
            return self._file_definitions_cache

        directory = agents_directory()
        if not directory.is_dir():
            self._file_definitions_cache = {}
            self._file_definitions_cache_time = now
            return self._file_definitions_cache
        from machina.soulspec.schema import SoulSpec

        definitions: dict[str, AgentDef] = {}
        for path in sorted((*directory.glob("*.yaml"), *directory.glob("*.yml"))):
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("expected a YAML mapping")
                name = data.get("name", path.stem)
                tools = data.get("tools", [])
                validate_agent_name(name)
                for key in ("description", "system_prompt"):
                    if not isinstance(data.get(key, ""), str):
                        raise ValueError(f"{key} must be a string")
                if not isinstance(tools, list) or any(not isinstance(t, str) for t in tools):
                    raise ValueError("tools must be a list of strings")
                for key in ("model", "provider"):
                    if data.get(key) is not None and not isinstance(data[key], str):
                        raise ValueError(f"{key} must be a string")
                if name in BUILTIN_AGENTS:
                    raise ValueError("cannot replace a built-in agent")
                task_families = data.get("task_families", [])
                if task_families is None:
                    task_families = []
                if not isinstance(task_families, list) or any(
                    not isinstance(item, str) for item in task_families
                ):
                    raise ValueError("task_families must be a list of strings")
                if "persona" in data:
                    if any(key in data for key in ("tools", "model", "provider", "system_prompt")):
                        raise ValueError(
                            "SoulSpec YAML must use workflow/config/persona instead of legacy fields"
                        )
                    structured = dict(data, name=name)
                    definition = SoulSpec.from_dict(structured).to_agent_def()
                    definition.source = "yaml"
                    definitions[name] = definition
                    continue
                definitions[name] = AgentDef(
                    name=name,
                    description=data.get("description", ""),
                    system_prompt=data.get("system_prompt", ""),
                    tools=tools,
                    model=data.get("model"),
                    provider=data.get("provider"),
                    source="yaml",
                    task_families=list(task_families),
                )
            except (
                OSError,
                UnicodeError,
                yaml.YAMLError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
            ) as exc:
                logger.warning("Skipping agent definition %s: %s", path, exc)
        for manifest in sorted(directory.glob("*/soul.json")):
            try:
                spec = SoulSpec.from_package(manifest.parent)
                if spec.name in BUILTIN_AGENTS or spec.name in definitions:
                    raise ValueError("cannot replace an existing agent definition")
                definition = spec.to_agent_def()
                definition.source = "soulspec"
                definitions[definition.name] = definition
            except (OSError, UnicodeError, TypeError, ValueError, json.JSONDecodeError) as exc:
                logger.warning("Skipping Soul Spec package %s: %s", manifest, exc)
        self._file_definitions_cache = definitions
        self._file_definitions_cache_time = now
        return definitions

    async def get(self, name: str) -> AgentDef | None:
        row = await db.fetchrow(
            """
            SELECT name, description, system_prompt, tools, model, provider, source, soul_spec
            FROM agents WHERE name = $1
            """,
            name,
        )
        if row is not None:
            return self._row_to_def(row)
        found = self._file_definitions().get(name) or BUILTIN_AGENTS.get(name)
        if found is not None:
            return found
        return await self._profile_scope(name)

    @staticmethod
    async def _profile_scope(name: str) -> AgentDef | None:
        """Synthesize a general-purpose definition for a user-profile scope.

        `harness-<slug>` resolves to harness-equivalent tools when a matching
        user profile exists, so per-profile RL, growth notes, and memories
        (all keyed by agent id) work with no schema change and no stored
        definition. Anything else still resolves None, and the agent factory
        keeps failing closed on it. Profile scopes are intentionally absent
        from list(): they are not specialists to delegate to.
        """
        import re

        from machina.memory.user_profile import PROFILE_ID_RE, profile_slug, user_profile_store

        match = re.fullmatch(rf"harness-({PROFILE_ID_RE})", name or "")
        if not match:
            return None
        slug = match.group(1)
        try:
            if await user_profile_store.get_by_user_id(slug) is not None:
                user_id = slug
            else:
                rows = await user_profile_store.list_all(limit=500)
                hit = next((p for p in rows if profile_slug(p.user_id) == slug), None)
                if hit is None:
                    return None
                user_id = hit.user_id
        except Exception as _boundary_error:
            # Optional fallback preserves the primary outcome; report no payload.
            record_failure("agent_def.profile_scope", _boundary_error)
            return None
        return AgentDef(
            name=name,
            description=f"Profile scope for {user_id} (general tools).",
            source="profile",
        )

    async def list(self) -> list[AgentDef]:
        rows = await db.fetch(
            """
            SELECT name, description, system_prompt, tools, model, provider, source, soul_spec
            FROM agents ORDER BY name
            """
        )
        defs = {**BUILTIN_AGENTS, **self._file_definitions()}
        for row in rows:
            d = self._row_to_def(row)
            defs[d.name] = d  # a stored agent overrides a built-in of the same name
        return sorted(defs.values(), key=lambda d: d.name)

    async def save(self, agent: AgentDef) -> AgentDef:
        """Insert or update a stored agent definition."""
        return await self.save_on_connection(agent, db)

    async def save_on_connection(
        self, agent: AgentDef, connection, *, identity_only: bool = False
    ) -> AgentDef:
        """Validate and upsert an agent, preserving existing runtime fields if identity_only."""
        validate_agent_name(agent.name)
        query = """
            INSERT INTO agents (name, description, system_prompt, tools, model, provider, source, soul_spec)
            VALUES ($1, $2, $3, $4, $5, $6, 'db', $7::jsonb)
            ON CONFLICT (name) DO UPDATE SET
                description = EXCLUDED.description,
                system_prompt = EXCLUDED.system_prompt,
                tools = EXCLUDED.tools,
                model = EXCLUDED.model,
                provider = EXCLUDED.provider,
                soul_spec = COALESCE(EXCLUDED.soul_spec, agents.soul_spec),
                updated_at = now()
            RETURNING name, description, system_prompt, tools, model, provider, source, soul_spec
            """
        if identity_only:
            query = """
            INSERT INTO agents (name, description, system_prompt, tools, model, provider, source, soul_spec)
            VALUES ($1, $2, $3, $4, $5, $6, 'db', $7::jsonb)
            ON CONFLICT (name) DO UPDATE SET
                description = EXCLUDED.description,
                system_prompt = EXCLUDED.system_prompt,
                soul_spec = EXCLUDED.soul_spec,
                updated_at = now()
            RETURNING name, description, system_prompt, tools, model, provider, source, soul_spec
            """
        row = await connection.fetchrow(
            query,
            agent.name,
            agent.description,
            agent.system_prompt,
            json.dumps(agent.tools),
            agent.model,
            agent.provider,
            json.dumps(agent.soul_spec) if agent.soul_spec is not None else None,
        )
        return self._row_to_def(row)

    async def delete(self, name: str) -> bool:
        from machina.db.connection import parse_command_count

        result = await db.execute("DELETE FROM agents WHERE name = $1", name)
        return parse_command_count(result) > 0

    def _row_to_def(self, row: Any) -> AgentDef:
        tools = row["tools"]
        if isinstance(tools, str):
            tools = json.loads(tools)
        return AgentDef(
            name=row["name"],
            description=row["description"],
            system_prompt=row["system_prompt"],
            tools=list(tools or []),
            model=row["model"],
            provider=row["provider"],
            source=row["source"],
            soul_spec=json.loads(row["soul_spec"])
            if isinstance(row.get("soul_spec"), str)
            else row.get("soul_spec"),
        )


agent_registry = AgentRegistry()


def frozen_roster() -> list[str]:
    """Builtin + file-definition agent names without touching the database.

    Zero-cost validation seam for the delegate tool: file definitions come
    from the TTL-cached YAML/SoulSpec scan (existing imports only), so this
    never opens a DB connection. Profile scopes (``harness-<slug>``) are
    intentionally absent: they resolve dynamically via ``_profile_scope``.
    """
    try:
        file_defs = agent_registry._file_definitions()
    except Exception as _boundary_error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("agent_def.frozen_roster", _boundary_error)
        file_defs = {}
    return sorted(set(BUILTIN_AGENTS) | set(file_defs))
