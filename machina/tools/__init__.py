"""Machina tools — registry and built-in tools.

Importing this package exposes the public ``Tool``/``ToolRegistry``/``registry``
contract without importing every built-in module. Tool modules register lazily
on the first registry access (or explicit submodule import), so lightweight
CLI/package imports do not pay for RAG, browser, embeddings, or other optional
dependencies they never use.
"""

from __future__ import annotations

import importlib
from typing import Any

from machina.tools.base import Tool, ToolRegistry, registry, set_tool_loader

_TOOL_MODULES = (
    "peer_message",  # delegated worker mailbox
    "agents",  # delegate, list_agents
    "apple",  # Apple Mail draft (macOS)
    "artifacts",  # artifact_read, artifact_search, artifact_describe
    "browser",  # browser_verify (local headless checks)
    "web_browse",  # read-only public JavaScript-rendered pages
    "builtins",  # web_search, web_extract, search_files
    "code_intelligence",  # read-only workspace code intelligence
    "compute",  # deferred programmatic compute for data-heavy work
    "context_recall",  # context_search, context_read (folded history)
    "design_extract",  # reverse-engineer a site's design DNA (zero model tokens)
    "file",  # read_file, write_file, list_files
    "harness",  # read-only feature/configuration/learning inspection
    "harness_config",  # config_get, config_set (non-secret, approval-gated)
    "openspec",  # workspace spec inspection
    "plan",  # create and index an OpenSpec change
    "opencli",  # allowlisted logged-in Chrome via the opencli CLI
    "mcp",  # lazy connector catalogs and exact remote calls
    "plugins",  # installed plugin manifests and out-of-process tool calls
    "memory",  # remember, recall
    "rsi_propose",  # propose_improvement (human-gated self-improvement)
    "questions",  # ask_user (interactive multiple-choice pause)
    "meta_harness",  # approval-gated external harness execution
    "rag",  # index_document, search_documents
    "resident",  # resident memory and grant-scoped approval proxy
    "resident_learning",  # resident_learn: recall or learn unknown things from the web
    "computer",  # one routed computer-use surface (AX / browser / fallback)
    "repo",  # repo_stage, repo_activate
    "repomap",  # learn_directory
    "routing",  # route_explain, model_inventory
    "session_recall",  # transcript recall
    "skills",  # skill discovery and reading
    "terminal",  # terminal
    "web_crawl",  # bounded multi-page crawl into session RAG
    "web_form",  # inspect and review static public form submissions
    "web_research",  # session-scoped public web research
    "tool_loader",  # on-demand schemas for the rest of the registry
)

__all__ = [
    "Tool",
    "ToolRegistry",
    "registry",
    *(_TOOL_MODULES),
]


def _load_tool_modules() -> None:
    """Import every built-in tool module once (idempotent)."""
    for name in _TOOL_MODULES:
        importlib.import_module(f"{__name__}.{name}")


def __getattr__(name: str) -> Any:
    """Resolve tool module attributes lazily (``machina.tools.rag``, ...)."""
    if name in _TOOL_MODULES:
        return importlib.import_module(f"{__name__}.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    """Advertise lazy module attributes without importing them."""
    return sorted(set(globals()) | set(_TOOL_MODULES))


# The registry owns the lazy load; direct submodule imports (`machina.tools.file`)
# still register just that module, and any registry access loads the rest.
set_tool_loader(
    _load_tool_modules,
    tuple(f"{__name__}.{name}" for name in _TOOL_MODULES),
)
