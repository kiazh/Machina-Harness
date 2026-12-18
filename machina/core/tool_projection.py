"""Wire-level tool schema projection.

The registry keeps complete, validated schemas and descriptions for execution,
tests, and the capability catalog. Provider requests do not need every
sentence of that documentation in every turn: the model needs the tool name,
the action, required arguments, and constraints. This projection trims prose
at the wire boundary while preserving every parameter, type, required field,
enum, range, and default.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from machina.core.models import ToolDefinition
from machina.core.rsi_context import rsi_choice

__all__ = [
    "CORE_TOOL_NAMES",
    "active_tool_definitions",
    "compact_description",
    "compact_tool_definitions",
    "currently_visible_tool_names",
    "deferred_tool_names",
    "is_deferred_tool",
    "mark_tools_deferred",
    "mark_tools_loaded",
    "reset_dynamic_tool_state",
    "searchable_tool_names",
    "set_searchable_tool_names",
]

# The small always-on surface. These are the tools needed for orientation,
# local inspection/edit/test loops, memory, and interactive clarification.
# Everything else is loaded on demand so a 45-tool registry does not consume
# the stable prompt on every turn.
CORE_TOOL_NAMES = frozenset(
    {
        "read_file",
        "write_file",
        "list_files",
        "search_files",
        "terminal",
        "terminal_job",
        "ask_user",
        "peer_message",
        "tool_load",
        "tool_search",
        "tool_invoke",
        # One routed computer-use surface. The old opencli/desktop tools stay
        # callable as internal backends but are hidden from the model.
        "computer",
    }
)

# A mutable per-turn set, never a frozenset. Tool execution runs in a child
# asyncio task; child tasks copy the context, so assigning a new value there
# would be invisible to the parent. Mutating the inherited set in place is
# visible across that boundary, which is what lets tool_load widen the next
# model step's schema surface.
_loaded_tool_names: ContextVar[set[str] | None] = ContextVar(
    "machina_loaded_tool_names", default=None
)
_allowed_tool_names: ContextVar[frozenset[str] | None] = ContextVar(
    "machina_allowed_tool_names", default=None
)
# Tools discovered through ``tool_search`` but deliberately kept out of the
# provider tool list. ``tool_invoke`` expands to these at execution time, so the
# cached tool prefix stays byte-identical while schemas travel as tool results.
_deferred_tool_names: ContextVar[set[str] | None] = ContextVar(
    "machina_deferred_tool_names", default=None
)
# Role-filtered tools the agent may search/invoke. This is captured before the
# dynamic core projection so search cannot reveal tools hidden from a delegated
# agent (delegate, peer_message, personality, ...).
_searchable_tool_names: ContextVar[frozenset[str] | None] = ContextVar(
    "machina_searchable_tool_names", default=None
)


def reset_dynamic_tool_state() -> None:
    """Start a turn with only the core schemas; tool_load adds more."""
    _loaded_tool_names.set(set())
    _allowed_tool_names.set(None)
    _deferred_tool_names.set(set())
    _searchable_tool_names.set(None)


def set_searchable_tool_names(names: set[str] | frozenset[str]) -> None:
    _searchable_tool_names.set(frozenset(names))


def searchable_tool_names() -> frozenset[str]:
    return _searchable_tool_names.get() or frozenset()


def mark_tools_deferred(names: list[str], available: set[str]) -> tuple[list[str], list[str]]:
    """Remember searchable tools without adding them to the provider schema."""
    allowed = _allowed_tool_names.get()
    deferred: list[str] = []
    rejected: list[str] = []
    for name in names:
        if name in available and (allowed is None or name in allowed):
            deferred.append(name)
        else:
            rejected.append(name)
    if deferred:
        current = _deferred_tool_names.get()
        if current is None:
            current = set()
            _deferred_tool_names.set(current)
        current.update(deferred)
    return deferred, rejected


def deferred_tool_names() -> frozenset[str]:
    return frozenset(_deferred_tool_names.get() or ())


def is_deferred_tool(name: str) -> bool:
    return name in (_deferred_tool_names.get() or ())


def set_dynamic_allowed_tools(names: list[str] | None) -> None:
    _allowed_tool_names.set(None if names is None else frozenset(names))


def mark_tools_loaded(names: list[str], available: set[str]) -> tuple[list[str], list[str]]:
    """Record requested schemas; never widen an explicit allow-list."""
    allowed = _allowed_tool_names.get()
    loaded: list[str] = []
    rejected: list[str] = []
    for name in names:
        if name in available and (allowed is None or name in allowed):
            loaded.append(name)
        else:
            rejected.append(name)
    if loaded:
        loaded_names = _loaded_tool_names.get()
        if loaded_names is None:
            loaded_names = set()
            _loaded_tool_names.set(loaded_names)
        loaded_names.update(loaded)
    return loaded, rejected


def currently_visible_tool_names(available: set[str] | None = None) -> set[str]:
    """Names already visible this turn (core or loaded), honoring the allow-list."""
    allowed = _allowed_tool_names.get()
    visible = set(CORE_TOOL_NAMES) | set(_loaded_tool_names.get() or ())
    if available is not None:
        visible &= set(available)
    if allowed is not None:
        visible &= set(allowed)
    if "tool_load" in visible:
        visible -= _deferred_core_tools()
    return visible


def active_tool_definitions(definitions: list[ToolDefinition]) -> list[ToolDefinition]:
    """Project a registry definition list to the current turn's tool surface."""
    loaded = _loaded_tool_names.get() or frozenset()
    core = CORE_TOOL_NAMES
    if any(definition.name == "tool_load" for definition in definitions):
        core = core - _deferred_core_tools()
    selected = [
        definition
        for definition in definitions
        if definition.name in core or definition.name in loaded or definition.name == "tool_load"
    ]
    # Fail open for tiny/custom registries (tests and embedders) so a registry
    # that has no core names is not silently emptied.
    return selected or definitions


def _deferred_core_tools() -> frozenset[str]:
    economy = (rsi_choice.get() or {}).get("economy", {})
    if economy.get("defer_computer") and "computer" not in (_loaded_tool_names.get() or ()):
        return frozenset({"computer"})
    return frozenset()


_DEFAULT_TOOL_CHARS = 80
# Parameter descriptions are guidance, not capability. Names, types, required
# sets, enums and ranges stay on the wire; prose moves to tool_load/catalog.


def compact_description(value: str, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    cut = text[: max(1, limit - 3)]
    for separator in (". ", "; ", ", "):
        index = cut.rfind(separator)
        if index >= limit // 2:
            return cut[: index + 1].rstrip()
    return cut.rstrip() + "..."


def _compact_schema(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        projected: dict[str, Any] = {}
        for child_key, child in value.items():
            if child_key == "description" and isinstance(child, str):
                # Names, types and constraints are sufficient to call the tool;
                # long prose is available through tool_load/harness_catalog.
                continue
            else:
                projected[child_key] = _compact_schema(child, child_key)
        return projected
    if isinstance(value, list):
        return [_compact_schema(item, key) for item in value]
    return value


#: The registry returns stable definition objects until it changes. Projection
#: runs once per model step, so reuse the last few results instead of rebuilding
#: every schema. The key includes the object identity and the fields that alter
#: the projection; a rebuilt registry naturally misses.
_COMPACT_CACHE: dict[
    tuple[tuple[int, str, int, int], ...],
    tuple[list[ToolDefinition], tuple[ToolDefinition, ...]],
] = {}
_MAX_COMPACT_CACHE = 8


def compact_tool_definitions(definitions: list[ToolDefinition]) -> list[ToolDefinition]:
    """Return provider-safe copies with bounded prose and full JSON constraints."""
    key = tuple(
        (id(definition), definition.name, len(definition.description), len(definition.parameters))
        for definition in definitions
    )
    cached = _COMPACT_CACHE.get(key)
    if cached is not None:
        return list(cached[0])
    projected = [
        ToolDefinition(
            name=definition.name,
            # tool_load is the discovery surface; its full name catalog is
            # returned by the call itself, so the wire description stays short.
            description=(
                "Load schemas for tools not currently visible. Call with no args to list "
                "available tools; loaded schemas are callable on the next step."
                if definition.name == "tool_load"
                else compact_description(definition.description, _DEFAULT_TOOL_CHARS)
            ),
            parameters=_compact_schema(definition.parameters),
        )
        for definition in definitions
    ]
    if len(_COMPACT_CACHE) >= _MAX_COMPACT_CACHE:
        _COMPACT_CACHE.clear()
    # Keep the source objects alive so their ids cannot be reused while the
    # cache entry is valid.
    _COMPACT_CACHE[key] = (projected, tuple(definitions))
    return list(projected)
