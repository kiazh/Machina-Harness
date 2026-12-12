"""On-demand tool schema loading for the default agent surface."""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter

from machina.core.tool_projection import (
    CORE_TOOL_NAMES,
    compact_description,
    compact_tool_definitions,
    currently_visible_tool_names,
    mark_tools_deferred,
    mark_tools_loaded,
    searchable_tool_names,
)
from machina.tools.base import registry

logger = logging.getLogger(__name__)

_SEARCH_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
    }
)


def _tokens(text: str) -> list[str]:
    return [
        word
        for word in re.findall(r"[a-z0-9_]+", str(text).lower())
        if word not in _SEARCH_STOPWORDS and len(word) > 1
    ]


def _parameter_names(schema: object) -> list[str]:
    if not isinstance(schema, dict):
        return []
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return []
    return [str(name) for name in properties]


def _search_documents() -> dict[str, Counter[str]]:
    documents: dict[str, Counter[str]] = {}
    for definition in registry.get_tool_definitions():
        text = " ".join(
            (
                definition.name.replace("_", " "),
                definition.description,
                " ".join(_parameter_names(definition.parameters)),
            )
        )
        documents[definition.name] = Counter(_tokens(text))
    return documents


def _bm25_scores(query: str, documents: dict[str, Counter[str]]) -> list[tuple[float, str]]:
    terms = list(dict.fromkeys(_tokens(query)))
    if not terms or not documents:
        return []
    total = len(documents)
    average = sum(sum(counts.values()) for counts in documents.values()) / total
    scores: list[tuple[float, str]] = []
    for name, counts in documents.items():
        length = sum(counts.values())
        score = 0.0
        for term in terms:
            frequency = counts.get(term, 0)
            if not frequency:
                continue
            containing = sum(1 for other in documents.values() if other.get(term))
            idf = math.log(1 + (total - containing + 0.5) / (containing + 0.5))
            denominator = frequency + 1.2 * (0.25 + 0.75 * length / max(1.0, average))
            score += idf * (frequency * 2.2) / denominator
        if score:
            scores.append((score, name))
    return sorted(scores, reverse=True)


def _available_catalog() -> str:
    # Merge the live registry with the generated inventory. Some import orders
    # (and lazy tool registration) leave the registry partially populated at
    # module import; the catalog must still advertise every loadable tool.
    from machina.core.capability_catalog import TOOL_GROUPS

    names = set(registry._registered_tools)
    names |= {name for group in TOOL_GROUPS.values() for name in group}
    names.discard("tool_load")
    return ", ".join(sorted((names - CORE_TOOL_NAMES) | (names & {"computer"})))


@registry.register(
    name="tool_search",
    description=(
        "Search deferred tools by natural-language query. Returns matching names, "
        "short descriptions, and JSON parameter schemas without changing the tool "
        "list. Invoke a result with tool_invoke(name, arguments). This keeps the "
        "cached prompt prefix stable while exposing tools on demand."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What capability you need, e.g. 'browser screenshot'",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 8,
                "default": 5,
                "description": "Maximum matches to return",
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)
def tool_search(query: str, limit: int = 5) -> str:
    """Rank deferred tool schemas; never mutates the provider tool list."""
    text = str(query or "").strip()
    if not text:
        return "Provide a query, for example 'browser screenshot' or 'memory search'."
    available = set(searchable_tool_names()) or set(registry.visible_tools)
    visible = currently_visible_tool_names(available)
    named = [token for token in _tokens(text) if token in visible]
    if named:
        # The caller already has the tool. Saying "invoke with tool_invoke"
        # sent agents into a tool_search -> tool_load round trip for core tools
        # such as terminal. Keep the answer short and actionable.
        return "Already available; call directly: " + ", ".join(dict.fromkeys(named))
    documents = {name: counts for name, counts in _search_documents().items() if name in available}
    ranked = [name for _, name in _bm25_scores(text, documents)]
    exact = text.lower().replace(" ", "_")
    if exact in available and exact in documents:
        ranked = [exact] + [name for name in ranked if name != exact]
    selected = list(dict.fromkeys(ranked))[: max(1, min(int(limit), 8))]
    if not selected:
        return (
            "No matching tools. Call tool_load with no arguments for the full "
            "name catalog, or try a shorter capability phrase."
        )
    visible = currently_visible_tool_names(available)
    already = [name for name in selected if name in visible]
    deferred_names = [name for name in selected if name not in visible]
    deferred, rejected = mark_tools_deferred(deferred_names, available)
    definitions = {
        tool.name: tool for tool in compact_tool_definitions(registry.get_tool_definitions())
    }
    lines: list[str] = []
    if already:
        lines.append("Already available; call directly: " + ", ".join(already))
    if deferred:
        lines.append("Matching deferred tools (invoke with tool_invoke):")
        for name in deferred:
            definition = definitions.get(name)
            if definition is None:
                continue
            lines.append(f"- {name}: {compact_description(definition.description, 180)}")
            lines.append(
                "  arguments: "
                + json.dumps(definition.parameters, ensure_ascii=False, separators=(",", ":"))
            )
    if rejected:
        lines.append("Not available to this agent: " + ", ".join(rejected))
    if deferred:
        lines.append("Call tool_invoke(name=<tool>, arguments=<object>) to run one.")
    elif already:
        lines.append("No tool_load is needed for tools already on the surface.")
    return "\n".join(lines)


@registry.register(
    name="tool_invoke",
    description=(
        "Invoke a tool returned by tool_search. Pass its exact name and an "
        "arguments object matching that tool's JSON schema. The harness expands "
        "this call to the target tool before permission checks, so target "
        "effects and approvals are preserved."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Exact target tool name"},
            "arguments": {
                "type": "object",
                "additionalProperties": True,
                "default": {},
                "description": "Arguments object matching the target tool schema",
            },
        },
        "required": ["name"],
        "additionalProperties": False,
    },
)
def tool_invoke(name: str, arguments: dict | None = None) -> str:
    """Defensive fallback; the tool batch expands this before execution."""
    return (
        f"Error: tool_invoke({name!r}) must be expanded by the harness before "
        "execution. Call it with a name returned by tool_search."
    )


@registry.register(
    description=(
        "Load schemas directly into the next model step. Call with "
        "tools=[name, ...]; omit tools to list the available catalog. Prefer "
        "tool_search + tool_invoke: direct loading mutates the tool list and "
        "can invalidate the cached prompt prefix."
    ),
    parameters={
        "type": "object",
        "properties": {
            "tools": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 12,
                "default": [],
                "description": "Tool names to load; omit to list available tools",
            }
        },
        "additionalProperties": False,
    },
)
def tool_load(tools: list[str] | None = None) -> str:
    """Load schemas by name; execution permissions are still enforced later."""
    available = set(registry.visible_tools)
    requested = list(dict.fromkeys(tools or []))
    if not requested:
        return "Available to load: " + _available_catalog()
    visible = currently_visible_tool_names(available)
    already = [name for name in requested if name in visible]
    pending = [name for name in requested if name not in visible]
    loaded, rejected = mark_tools_loaded(pending, available)
    # The model retries tool_load indefinitely when a schema it wants is not on
    # the surface. Record what it asked for so the loop is diagnosable after the
    # fact without dumping arguments or prompts.
    logger.info(
        "tool_load requested=%s loaded=%s already=%s rejected=%s",
        requested,
        loaded,
        already,
        rejected,
    )
    parts: list[str] = []
    if loaded:
        from machina.core.tool_projection import compact_description

        definitions = {tool.name: tool for tool in registry.get_tool_definitions()}
        summaries = [
            f"- {name}: {compact_description(definitions[name].description, 240)}"
            for name in loaded
            if name in definitions
        ]
        parts.append(
            "Loaded schemas for: "
            + ", ".join(loaded)
            + ". They are callable on this next model step; call them directly."
            + ("\n" + "\n".join(summaries) if summaries else "")
        )
    if already:
        parts.append(
            "Already available in the current tool surface: "
            + ", ".join(already)
            + ". No reload is needed; call them directly."
        )
    if rejected:
        parts.append(
            "Not loaded (unknown or outside this agent's allow-list): " + ", ".join(rejected)
        )
    return " ".join(parts) or "No tools requested."
