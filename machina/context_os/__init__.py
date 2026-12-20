"""Machina Context OS: portable, reversible context + provenance memory engine.

Context OS packages Machina's deterministic receipt compaction, structured
checkpoints, exact artifact recovery, session-scoped recall, and provenance
memory digest as a standalone, local-first product:

* a pure deterministic engine (``machina.context_os.engine``),
* a crash-safe SQLite store (``machina.context_os.store``) with strict
  project/session scoping and token authorization,
* a stateless MCP ``2026-07-28`` server (dual-era with legacy ``initialize``
  clients) over stdio and loopback Streamable HTTP
  (``machina.context_os.protocol``/``server``),
* an Agent Plugins 1.0.0/1.1.0 package, CLI, evals, and Lean-checked models.

The engine has no dependency on PostgreSQL, providers, or the network.
"""

from __future__ import annotations

__all__ = ["PRODUCT_NAME", "PRODUCT_VERSION"]

PRODUCT_NAME = "machina-context-os"
PRODUCT_VERSION = "1.0.0"
