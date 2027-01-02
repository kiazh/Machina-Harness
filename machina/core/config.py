"""Configuration system — YAML file + env var overrides + per-session overrides.

Config file: ~/.machina/config.yaml
Environment variables: MACHINA_<KEY> override file values.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from machina.core.exceptions import ValidationError
from machina.observability.diagnostics import record_failure
from machina.security.env_file import find_env_file, read_env_values, set_env_values

logger = logging.getLogger(__name__)


def default_config_path() -> Path:
    """Resolve the config file, honoring ``MACHINA_HOME``.

    ``MACHINA_HOME`` is the documented Machina state root. Tests and
    multi-profile installs use it to isolate state; on Windows ``Path.home()``
    ignores a bare ``HOME`` environment override, so the config path must
    resolve the explicit root itself instead of relying on ``HOME``.
    """
    override = os.environ.get("MACHINA_HOME", "").strip()
    if override:
        return Path(override).expanduser() / "config.yaml"
    return Path.home() / ".machina" / "config.yaml"


def _retention_marker(path: Path | None = None) -> Path:
    """One-time marker: legacy configs pre-date automatic retention defaults."""
    target = path or _resolved_config_path()
    return target.with_name(target.name + ".retention-v2")


# Canonical reasoning-effort vocabulary — the single source of truth shared by
# config validation and provider normalization (machina.core.provider.reasoning
# derives its exported set from these; config never imports the provider
# package, so the dependency stays acyclic).
#  * REASONING_EFFORTS: tiers every provider transport can map directly
#    (low|medium|high: OpenAI-style top-level param, OpenRouter
#    reasoning.effort, Anthropic thinking budget, Ollama think flag).
#  * REASONING_CATALOG_EFFORTS: wider tiers the ChatGPT catalog validates per
#    model; stored only after that validation. Transports without a mapping
#    ignore them (provider default), exactly as before.
#  * REASONING_UNSET_EFFORTS: aliases meaning "provider default" -> "".
REASONING_EFFORTS: tuple[str, ...] = ("low", "medium", "high")
REASONING_CATALOG_EFFORTS: tuple[str, ...] = ("minimal", "xhigh", "max")
REASONING_UNSET_EFFORTS: tuple[str, ...] = ("", "none", "off", "default", "auto")

# Single output-token ceiling shared with the provider transports. Every
# provider validates ``max_tokens`` against it at request time
# (machina.core.provider.transport._validate_params), so configuration accepts
# exactly the same executable range — a saved value above it could never reach
# the provider (H10 holistic review). Defined here because transport already
# imports config; config never imports the provider stack.
MAX_TOKENS = 32768

# Upper bound (UTF-8 bytes) for the versioned workspace UI state JSON string
# (plan §21). The state holds layout/URIs only and is small by construction;
# the bound keeps a runaway client from growing config.yaml without limit.
WORKSPACE_UI_STATE_MAX_BYTES = 64 * 1024

# Upper bound (UTF-8 bytes) for the global UI preferences JSON document
# (editor prefs such as syntax highlighting / soft wrap / tab width). Small by
# construction; the bound keeps a runaway client from growing config.yaml.
UI_PREFERENCES_MAX_BYTES = 16 * 1024

# Upper bound (UTF-8 bytes) for pricing_table_json (optional per-provider
# price overrides used by cost estimates). Must parse as a JSON object when
# set; the bound keeps a runaway client from growing config.yaml.
PRICING_TABLE_MAX_BYTES = 32 * 1024

# Secrets live in the environment (.env), never in config.yaml.
SECRET_KEYS = frozenset(
    {
        "openrouter_api_key",
        "openai_api_key",
        "anthropic_api_key",
        "google_api_key",
        "mistral_api_key",
        "groq_api_key",
        "together_api_key",
        "deepseek_api_key",
        "xai_api_key",
        "opencode_api_key",
        "kimi_api_key",
        "kiro_api_key",
        "hermes_proxy_api_key",
        "custom_api_key",
        "cohere_api_key",
        "database_url",
    }
)

#: Values shipped in ``.env.example``. A copied placeholder is not a credential:
#: reporting it as configured makes every provider call fail with 401.
PLACEHOLDER_SECRETS = frozenset(
    {
        "sk-or-...",
        "sk-...",
        "sk-ant-...",
        "gsk_",
        "replace-with-a-long-random-key",
        "replace-with-a-separate-long-random-key",
    }
)


def is_configured_secret(value: Any) -> bool:
    """True when *value* is real credential material, not empty/placeholder."""
    text = str(value or "").strip()
    return bool(text) and text not in PLACEHOLDER_SECRETS


# Load the nearest .env before the config singleton below is built. Uses the
# shared resolver contract (AH-028): $MACHINA_ENV_FILE override, else nearest
# .env upward, else repo .env — the same path secret management writes to.
# Real environment variables always win over .env values.
def _startup_env_path() -> str | None:
    try:
        return str(find_env_file())
    except (OSError, ValueError):
        # Keep config import a leaf: logging here invokes the global redactor,
        # which imports the security/provider stack (including httpx) during
        # module initialization. Secret lookup surfaces a clear error later.
        return None


_inherited_env_names = set(os.environ)
try:
    _env_path = _startup_env_path()
    if _env_path:
        load_dotenv(_env_path, override=False)
    else:
        load_dotenv(override=False)
except Exception:
    # Startup must never crash because an override path is unreadable;
    # secret lookup will surface a clear error later.
    try:
        load_dotenv(override=False)
    except Exception as _boundary_error:
        # Optional fallback preserves the primary outcome; report no payload.
        record_failure("config.module", _boundary_error)
_dotenv_names = os.environ.keys() - _inherited_env_names
del _inherited_env_names


def reload_environment_file(path: Path) -> None:
    """Reload file-owned values after Setup saves a new environment file."""
    for name in _dotenv_names:
        os.environ.pop(name, None)
    inherited_names = set(os.environ)
    try:
        load_dotenv(path, override=False)
    finally:
        _dotenv_names.clear()
        _dotenv_names.update(os.environ.keys() - inherited_names)


# Resolve after dotenv loading so a MACHINA_HOME defined only in .env is
# honored. The exported constant remains the explicit test/tool override seam;
# production calls resolve the environment fresh on each load/save.
_ORIGINAL_CONFIG_PATH = default_config_path()
DEFAULT_CONFIG_PATH = _ORIGINAL_CONFIG_PATH
_LEGACY_CONFIG_WARNED: set[str] = set()


def _resolved_config_path() -> Path:
    """Config path for this call, preserving an explicit constant override."""
    if DEFAULT_CONFIG_PATH is not _ORIGINAL_CONFIG_PATH:
        return DEFAULT_CONFIG_PATH
    return default_config_path()


def _warn_legacy_config_if_needed(load_path: Path) -> None:
    """Disclose a newer ``MACHINA_HOME`` root hiding an existing legacy config."""
    if DEFAULT_CONFIG_PATH is not _ORIGINAL_CONFIG_PATH:
        return
    if not os.environ.get("MACHINA_HOME", "").strip() or load_path.exists():
        return
    legacy = Path.home() / ".machina" / "config.yaml"
    key = str(load_path)
    if legacy.exists() and key not in _LEGACY_CONFIG_WARNED:
        _LEGACY_CONFIG_WARNED.add(key)
        logger.warning(
            "MACHINA_HOME is set but %s does not exist; an older config exists "
            "at %s. Copy or move the legacy file to keep its settings.",
            load_path,
            legacy,
        )


__all__ = [
    "Config",
    "DEFAULTS",
    "DEFAULT_CONFIG_PATH",
    "LEGACY_ENV_VARS",
    "MAX_TOKENS",
    "PRICING_TABLE_MAX_BYTES",
    "REASONING_CATALOG_EFFORTS",
    "REASONING_EFFORTS",
    "REASONING_UNSET_EFFORTS",
    "SECRET_KEYS",
    "UI_PREFERENCES_MAX_BYTES",
    "WORKSPACE_UI_STATE_MAX_BYTES",
    "default_config_path",
    "get_config",
    "persist_provider_fallback",
    "reload_config_file",
    "validate_value",
]

# Sensible defaults for all settings
DEFAULTS: dict[str, Any] = {
    "model": "openrouter/free",
    "provider": "openrouter",
    # Legacy storage/config compatibility only; runtime uses model context capacity.
    "context_budget": 8000,
    # Backstop deadline for one turn's compute time (approval waits excluded in
    # the gateway). Zero still disables it explicitly for an operator.
    "turn_timeout": 3600,
    "agent_id": "harness",
    "temperature": 0.7,
    # Modern reasoning models can spend a full small completion budget on
    # hidden reasoning after a tool result and return no visible content.
    # 16k leaves room for the final answer without approaching the 32k ceiling.
    "max_tokens": 16384,
    # Maximum active delegated workers per event loop. Excess work is queued.
    # Eight is the default connected-model fan-out; 64 remains the hard cap.
    "max_delegate_concurrency": 8,
    # A plan may contain up to worker_count tasks. 0 = auto: one for ordinary
    # work, 2-8 for an explicit parallel request, up to 64 when pinned.
    "worker_count": 0,
    # Keep a bounded number of distinct worker model routes per plan. Twenty
    # workers should reuse routes, not defeat cache reuse with twenty models.
    "max_worker_routes": 4,
    # Wait this long for a delegated result in the current turn. 0 disables
    # early return while leaving the child work itself uncapped.
    "delegate_inline_wait_seconds": 120,
    # Model orchestration. single_model copies the effective session route to
    # every role; multi_model selects planner/supervisor/worker routes from the
    # connected inventory. "auto" model selection may be overridden by a pin.
    "orchestration_mode": "multi_model",
    "model_selection": "auto",
    "worker_transport": "native",
    "cost_tier": "balanced",
    # A full fan-out plan is forced when the user explicitly asks for parallel
    # or independent tracks. Normal turns stay serial/small by default.
    # Single-model fan-out is opt-in because it otherwise changes the default
    # route for every explicit parallel prompt.
    "auto_parallel_delegation": True,
    "single_model_auto_parallel": False,
    # Headless verification for generated web artifacts: auto runs when a web
    # build is detected; off always skips with an explicit status.
    "browser_verification": "auto",
    # Reasoning depth for providers that support it: "" (provider default),
    # "low"/"medium"/"high" wire-wide, and "xhigh"/"max" for the ChatGPT
    # catalog tiers (per-model validated by the chatgpt provider). Sent as
    # reasoning_effort (OpenAI, DeepSeek, xAI, Groq, Together),
    # reasoning.effort (OpenRouter), a thinking budget (Anthropic) or the
    # think flag (Ollama); ignored where unsupported.
    "reasoning_effort": "",
    "rate_limit_calls_per_minute": 120,
    # Zero disables a budget. Limits include requests that fail after reaching
    # the provider; unknown token usage retains its pre-call reservation.
    "usage_session_token_limit": 0,
    "usage_session_request_limit": 0,
    "usage_agent_token_limit": 0,
    "usage_agent_request_limit": 0,
    "memory_enabled": True,
    # Query-conditioned memory digest: retrieve wider, select complementary
    # facts, render a bounded provenance-bearing view. Disabled restores the
    # pre-digest individual top-k memory chunks.
    "memory_digest_enabled": True,
    "memory_digest_max_chars": 1200,
    "memory_digest_max_facts": 6,
    "memory_digest_candidates": 16,
    # Opt-in pending a larger accuracy comparison on the production RRF path.
    "memory_digest_adaptive_dates": False,
    "personality_growth_enabled": True,
    "rsi_enabled": True,
    "persona_description": "",
    "persona_memory_enabled": True,
    "persona_default_emotion": "trust",
    "learning_review_enabled": False,
    "learning_review_max_per_session": 3,
    # Post-turn learning publishes its own bounded, source-tagged skills:
    # auto-applied skills are enabled on creation and participate in normal
    # trigger injection; there is no standing human approval gate. Post-hoc
    # review + revert (machina/skills/learning.py) is the correction path, and
    # a precision auto-disable flips the reviewer back to stage-only when
    # auto-applied proposals turn bad.
    "learning_review_auto_apply": True,
    # Rolling 24h auto-apply cap per agent; counts only auto-applied reviews.
    # 0 disables auto-apply (proposals are only staged for manual approval).
    "learning_review_auto_apply_per_day": 5,
    # Stage-aware instruction disclosure planner (spec §10/A3/A4). ON: the
    # disclosure path serves current-stage sections + prerequisites, keyed by
    # the §11 revision identities; OFF restores the pre-A3 whole-body excerpt
    # path (one-key rollback; read lazily by runtime._disclosure_planner_enabled).
    "skills_disclosure_planner": True,
    "rag_enabled": True,
    # Embedding backend for dense retrieval (RAG documents + memory).
    # Default "off": the LoCoMo archive replay showed keyword-only (recall@5
    # 0.425/MRR 0.345) beating static-model hybrids (potion 0.422/MRR 0.316)
    # and the bge-small ONNX hybrid (0.415/MRR 0.312) at k=5 — dense stays
    # opt-in until a model clears the go/no-go bars.
    # "auto": explicit embedding_base_url → onnx → model2vec → OpenAI/
    # OpenRouter key → keyword-only (local-first when enabled).
    # "onnx" forces fastembed, "local" forces model2vec, "openai" forces the
    # API adapter.
    "embedding_backend": "off",
    # Model id for the selected backend (empty = backend default:
    # text-embedding-3-small for OpenAI, BAAI/bge-small-en-v1.5 for onnx,
    # minishlab/potion-base-8M for local).
    "embedding_model": "",
    # Explicit OpenAI-compatible endpoint (llama.cpp, Ollama, LM Studio, ...).
    "embedding_base_url": "",
    # Cross-encoder reranker for retrieved candidates (local-first, zero-API).
    # Default "none": the local ONNX MiniLM-L12 reranker improved every
    # LoCoMo metric but landed below the default-on bars (keyword-only
    # Δrecall@5 +0.015, ΔMRR +0.022, rerank p50 ~250 ms) — enable with
    # "local" (or "cohere"/"http" for a llama.cpp /v1/rerank server).
    # "auto" = local ONNX when installed, then a Cohere key, else passthrough.
    # Local reranking keeps query/candidate text on-host.
    "reranker_backend": "none",
    # Local ONNX reranker model (empty = Xenova/ms-marco-MiniLM-L-12-v2).
    # Multilingual option: BAAI/bge-reranker-v2-m3-int8 (~0.6 GB).
    "reranker_local_model": "",
    # Local llama.cpp /v1/rerank endpoint used by the "http" backend
    # (e.g. http://127.0.0.1:8080 with `llama-server --reranking`).
    "reranker_http_url": "",
    "reranker_http_model": "",
    "reranker_timeout": 10.0,
    # RRF fusion weights for hybrid search (dense vs keyword branches).
    # Measured on LoCoMo with bge-small-ONNX: at 1.0 the dense branch drags
    # hybrid MRR −0.033 below keyword-only; 0.25 keeps recall +0.013 while
    # limiting the MRR trail to −0.011. Weights apply only when dense is
    # enabled (embedding_backend is "off" by default).
    "rrf_keyword_weight": 1.0,
    "rrf_dense_weight": 0.25,
    # Dense-vector backend for RAG candidate generation. PostgreSQL stays
    # canonical (text, metadata, ACLs, retention, transactions); "turbovec"
    # adds an optional local 2/4-bit TurboQuant index (linear scan, lossy)
    # and falls back to pgvector on any failure. "auto" picks turbovec for a
    # local/single-writer profile when it is installed and pgvector otherwise.
    "rag_vector_backend": "auto",
    # Host profile for the auto rule. "server" keeps pgvector (multi-writer,
    # recall-critical); "local" prefers the compact local cache.
    "rag_vector_profile": "local",
    # "postgres" keeps canonical vector columns + pgvector indexes. "compact"
    # stops writing float32 embeddings to PostgreSQL and uses turbovec 4-bit
    # as the only dense store (text/metadata/FTS remain canonical).
    "rag_vector_storage": "postgres",
    # Directory for the turbovec cache + manifest (empty = MACHINA_HOME/rag/
    # turbovec). Deleting it only forces a rebuild.
    "rag_turbovec_path": "",
    # 4-bit is the measured default (better recall); 2-bit halves the file.
    "rag_turbovec_bit_width": 4,
    # Attach provider prompt-cache breakpoints only when the capability
    # profile verifies support (Anthropic explicit breakpoints and
    # OpenRouter-to-Anthropic pass-through). Unknown providers stay
    # unsupported, so this default never sends cache fields blindly.
    "prompt_cache_enabled": True,
    # ── Optimization / caching (2026-10-17); response-path modes OFF ───────
    # Every response-path subsystem is independently gated. "off" is a no-op,
    # "shadow" computes and records a decision but sends the original request,
    # and "wired" may serve/compress after its promotion gate passes. Free
    # local startup warmers default ON because they never call a provider.
    # No setting here may change model/provider selection or authority.
    "optimization_emergency_disabled": False,
    "optimization_semantic_cache_mode": "off",
    "optimization_semantic_cache_similarity_threshold": 0.975,
    "optimization_semantic_cache_ttl_seconds": 86400,
    "optimization_semantic_cache_max_entries": 10000,
    "optimization_semantic_cache_allow_cross_session_aux": False,
    "optimization_warmers_startup_enabled": True,
    "optimization_warmers_prompt_cache_mode": "off",
    "optimization_warmers_min_prefix_tokens": 4096,
    "optimization_compression_mode": "off",
    "optimization_compression_backend": "llmlingua2",
    "optimization_compression_min_trigger_tokens": 8192,
    "optimization_compression_trigger_ratio": 0.5,
    "optimization_compression_target_ratio": 0.6,
    "optimization_compression_min_ratio": 0.4,
    "optimization_compression_min_embedding_similarity": 0.88,
    "optimization_compression_max_latency_ms": 75,
    "optimization_shadow_retention_days": 30,
    "theme": "codex",
    # Transparent canvas: ON renders the UI on the terminal's own default
    # background (no background SGR anywhere; foreground styling is unchanged
    # and selection rows switch to reverse video). OFF (default) keeps the
    # opaque theme canvas. The UI reads it at boot (env override
    # MACHINA_TRANSPARENT_BACKGROUND applied before the first frame) and via
    # the /settings Appearance row.
    "transparent_background": False,
    # API keys and service URLs
    "openrouter_api_key": "",
    "openai_api_key": "",
    "anthropic_api_key": "",
    "google_api_key": "",
    "mistral_api_key": "",
    "groq_api_key": "",
    "together_api_key": "",
    "deepseek_api_key": "",
    "xai_api_key": "",
    "opencode_api_key": "",
    "kimi_api_key": "",
    # Kiro local proxy (community interop): the gateway authenticates
    # upstream with the Kiro account login in the local Kiro CLI database.
    # KIRO_API_KEY is only the optional gateway loopback password (default:
    # dummy-local-only); KIRO_BASE_URL overrides the default port.
    "kiro_api_key": "",
    "hermes_proxy_api_key": "",
    "kiro_base_url": "",
    # Optional lifecycle for the user-installed Kiro gateway. Auto-start is
    # gated on a detected Kiro CLI login and a configured/detected checkout
    # (default detection: ~/kiro-gateway). Set kiro_autostart=false to keep
    # the process fully user-managed; /auth kiro start/stop still works.
    "kiro_gateway_command": "",
    "kiro_gateway_dir": "",
    "kiro_autostart": True,
    # Optional fallback route when Kiro credits are exhausted:
    # "provider" or "provider:model". Empty = auto-pick a signed-in provider.
    "kiro_fallback": "",
    # Hermes local OpenAI proxy (``hermes proxy start``): detected on PATH on
    # every OS and started on launch only when an upstream OAuth login exists.
    # "auto" chooses nous/xai from `hermes proxy status`; set the port when
    # 8645 is occupied. Disable autostart to keep the proxy user-managed.
    "hermes_proxy_autostart": True,
    "hermes_proxy_port": 8645,
    "hermes_proxy_provider": "auto",
    # Generic OpenAI-compatible provider ("custom"): any base URL (LM Studio,
    # vLLM, llama.cpp, the Hermes loopback proxy, ...). The key is optional —
    # local endpoints commonly run keyless.
    "custom_base_url": "",
    "custom_api_key": "",
    # Optional override for the OpenCode Zen preset base URL (default is the
    # probed-live https://opencode.ai/inference/v1).
    "opencode_base_url": "",
    "cohere_api_key": "",
    "database_url": "",
    "searxng_url": "",
    # Firecrawl/SearXNG stack lifecycle for the interactive UI (see
    # core/firecrawl_lifecycle.py): opt-in autostart, stop-on-exit on by
    # default so an enabled autostart cannot outlive the last live session.
    # ``firecrawl_home`` holds the user's up.sh launcher for the Lima
    # docker-VM stack; failures are log-only and never block the UI.
    "firecrawl_autostart": False,
    "firecrawl_stop_on_exit": True,
    "firecrawl_home": "~/firecrawl",
    "machina_home": "",
    "tmpdir": "",
    "temp": "",
    # Context compression settings
    "compression_enabled": True,
    "compression_threshold": 0.8,
    "compression_target_ratio": 0.5,
    "compression_preserve_recent": 3,
    # ── Token-efficiency policy (2026-10-16) ─────────────────────────────
    # Durable tool artifacts: oversized tool results are retained verbatim
    # (session-scoped, re-authorized reads via artifact_read/search/describe)
    # so bounded views stay recoverable. Store failure, oversize refusal, or
    # quota falls back to the legacy append cap — a lossy view is never
    # published without a stored original.
    "artifacts_enabled": True,
    # 0 disables expiry (artifacts live until the session is deleted).
    "artifact_retention_days": 30,
    # 0 disables the per-session quota (quotas refuse new stores; they never
    # evict live evidence).
    "artifact_max_per_session": 500,
    # Hard per-artifact size cap; larger results keep legacy truncation.
    "artifact_max_chars": 2000000,
    # Deterministic format reducers (tests/logs/JSON/CSV/diff/code/head+tail)
    # for oversized results. Disabled returns to blind truncation only.
    "reducers_enabled": True,
    # B2: wire the shared budgeted request projector into both live loops.
    # ON since the Track B rollout gate: a real deepseek/deepseek-chat turn
    # through run() and run_stream() accepted the projected payload (pins-first
    # system messages plus verified ``[machina view: …]`` units); see
    # internal/docs/verification/DETERMINISTIC_SKILLS_B3_EVIDENCE.md §10. Off reverts to
    # shadow-only (bounded comparison log, byte-identical outgoing payloads).
    "request_projection_enabled": True,
    # Soft target for the provider working set. Zero uses the model window.
    "request_working_set_tokens": 0,
    # Evidence projection: exact-duplicate removal plus token-budgeted
    # coverage selection across memory/RAG/archive excerpts; omissions are
    # disclosed in the prompt section. 0 tokens disables the budget.
    "retrieval_selection_enabled": True,
    "retrieval_token_budget": 6000,
    # Output policy: "legacy" keeps the existing brevity sentence; "concise"
    # appends an explicit answer-first policy that preserves requirements,
    # caveats, negations, numbers, code, commands, and paths.
    "output_policy": "legacy",
    # Deterministic per-prompt meta-harness routing. Detection and matching
    # are local (PATH/state + hashed vectors); no provider call and no harness
    # spawn. Execution remains the approval-gated harness_delegate tool.
    "meta_harness_enabled": True,
    "meta_harness_hint": True,
    # AGENTS.md project instructions (opt-in additive layer; absent files add
    # nothing to the prompt). The loader walks global -> project root -> nested
    # AGENTS.override.md/AGENTS.md with bounded bytes/count and deterministic
    # ordering for prompt-cache stability. Include/exclude are workspace-
    # relative glob lists (exclude wins; empty = all).
    "project_instructions_enabled": True,
    "project_instructions_max_bytes": 16000,
    "project_instructions_total_bytes": 24000,
    "project_instructions_max_files": 32,
    "project_instructions_include": [],
    "project_instructions_exclude": [],
    # Stateless MCP client negotiation: auto probes server/discover then falls
    # back to the legacy initialize handshake; legacy/2026-07-28 pin one era.
    "mcp_protocol_mode": "auto",
    # 2026-07-28 tasks extension: advertise capability and poll task handles
    # returned by long-running tools. Off keeps the pre-tasks client surface.
    "mcp_tasks_enabled": True,
    # Agent Plugins 1.1 portable hooks dispatch only for imported packages whose
    # reviewed capability allowlist explicitly includes hooks (none by default).
    "agent_plugin_hooks_enabled": True,
    # Optional JSON price overrides for cost estimates (USD per million
    # tokens), keyed by provider or "provider/model", e.g.
    # {"anthropic": {"input_per_mtok": 3.0, "output_per_mtok": 15.0}}.
    # Unknown models keep NULL cost — estimates are never presented as bills.
    "pricing_table_json": "",
    # ask is risk-based: routine project tools proceed; risky actions ask.
    # Execution modes: ask | workspace | sandbox | full.
    "execution_mode": "ask",
    # Ordered permission rules evaluated before a pending action becomes a
    # card. Each rule is {action, resource, effect}; the last matching rule
    # wins each identity and the strictest effect wins overall. An allow can
    # upgrade a pending action, but irreversible sends and derived risk
    # capabilities additionally need an explicit capability rule, and deny/ask
    # always win. Rules never replace the digest-bound approval and claim.
    "policy_rules": [],
    "workspace_root": "",
    # Per-turn file snapshots for explicit diff/undo. The store lives outside
    # the workspace; opaque child-process edits are outside this guarantee.
    "snapshots_enabled": True,
    # "off" or "auto": auto runs a detected formatter after file-tool writes.
    "formatter": "off",
    "terminal_sandbox": "disabled",
    "terminal_image": "machina-tool-sandbox:latest",
    "terminal_wasm_module": "",
    "approval_timeout": 0,
    # Desktop review policy: "auto" asks only when the session lacks a live
    # full grant, "always" reviews every desktop sequence, "never" lets the
    # operator opt out of desktop cards entirely. Final external sends are
    # always confirmed regardless of this setting.
    "desktop_confirmation": "auto",
    # Agent-loop reasoning budget. Disabled is the fast default for tool work:
    # the model still plans, but does not spend hidden reasoning tokens before
    # every small step. Set true when a task genuinely needs deeper thinking.
    "agent_thinking": False,
    # Factory-built agents start with core schemas and load others via
    # ``tool_load``. Direct ReActAgent construction defaults to eager schemas
    # so embedders/tests keep the historical explicit surface.
    "dynamic_tool_loading": True,
    # One extra provider call used only to enrich skill routing vocabulary.
    # The deterministic picker works from the raw request; leave this off for
    # the default fast path.
    "skill_query_expansion_enabled": False,
    # Entity/time graph expansion over durable memories. It is additive: when
    # disabled or unavailable, flat hybrid retrieval remains the whole path.
    "memory_graph_enabled": True,
    # Feature integration toggles with real enforcement.
    # Human-in-the-loop approval gate for memory writes (R4-089): when on,
    # MemoryStore.add routes writes to pending_memories for approve/reject.
    # Default OFF preserves direct durable writes.
    "memory_approval_enabled": False,
    "memory_consolidation_enabled": True,
    # Hard cap on one extraction model call. The 30s default fits fast models;
    # a max-effort reasoning model can legitimately take longer, so benchmark
    # and long-context runs raise it explicitly.
    "memory_extraction_timeout": 30.0,
    # Output budget for one extraction call. Reasoning-heavy models spend part
    # of this before emitting JSON, so long sessions need headroom.
    "memory_extraction_max_tokens": 4096,
    # Background extraction is a small structured task; low effort avoids
    # paying max-reasoning latency on every post-turn consolidation.
    "memory_extraction_effort": "low",
    # Forgetting was implemented but never scheduled, so `memories` grew
    # without bound. Eviction runs after consolidation, preserves explicitly
    # important and quarantined rows, and deletes only rows below the strength
    # threshold once the per-agent cap is exceeded.
    "memory_forgetting_enabled": True,
    "memory_eviction_threshold": 0.05,
    "memory_max_per_agent": 5000,
    # Optional model re-rank of fused memory candidates. Off by default: it
    # adds a provider call to every retrieval and keyword fusion is the
    # measured default. When on, the turn's provider is used with a 10s cap.
    "memory_rerank_enabled": False,
    # Operational retention (days; 0 keeps forever). Session rows and the
    # durable transcript stay product state; cold derived context/archive
    # rows and weak memories self-clean below.
    "audit_retention_days": 365,
    "usage_retention_days": 730,
    # Cold derived context/archive rows older than this self-clean in bounded
    # batches on the maintenance cycle; summaries, checkpoints, documents and
    # Maki's resident session survive. 0 keeps forever.
    "context_retention_days": 90,
    "context_archive_retention_days": 180,
    # 0 keeps sessions and transcripts forever. Set >0 to prune inactive
    # sessions (and their context) after that many days.
    "session_retention_days": 0,
    # Delegated subagents are reusable for related follow-ups, then cleaned
    # up. Settled/failed children expire after this age and each parent keeps
    # at most this many idle children (running/paused workers are never reaped).
    "subagent_retention_minutes": 1440,
    "subagent_max_retained": 4,
    "auto_compaction_enabled": True,
    "eviction_max_tokens": 0,
    # Versioned workspace UI state (plan §21): one JSON string document
    # ({"version": 1, "byRoot": {resolvedRoot: state}}) holding layout mode,
    # split ratio, explorer state, open non-sensitive file URIs and cursor
    # offsets only — never document text or secrets. Bounded to 64 KiB by
    # validate_value (WORKSPACE_UI_STATE_MAX_BYTES).
    "workspace_ui_state": "",
    # Versioned global UI preferences (JSON string): editor prefs that are not
    # workspace-scoped — syntax highlighting, soft wrap, tab width. Bounded to
    # 16 KiB by validate_value (UI_PREFERENCES_MAX_BYTES); never holds source
    # text or secrets.
    "ui_preferences": "",
    "keybindings": "",
    # Pinned now-playing bar (TUI): shows what is playing on this computer —
    # any app (browser video, Spotify, Music, …) — via the gateway's
    # nowplaying.get detection. Local-only: metadata never leaves the
    # machine, and the feature degrades to one honest text line when the OS
    # provides nothing. The bar hides only when this is false.
    "nowplaying_enabled": True,
    # Maki's initiative policy owns quiet hours server-side: ready
    # conversation starters are deferred instead of waking the operator.
    # Clients consume the resulting decision and do not re-apply a second window.
    "maki_quiet_hours_enabled": True,
    "maki_quiet_start_hour": 22,
    "maki_quiet_end_hour": 8,
    # Worktree-isolated delegation: "auto" isolates every delegation whose
    # parent workspace is a git repository, "on"/"required" fails a delegation
    # outside one, "off" keeps every worker in the shared workspace.
    "delegate_worktree_isolation": "auto",
    "worktree_root": "",
    "worktree_max_active": 8,
    "worktree_min_free_mb": 256,
    "worktree_retain_dirty": True,
    # Event triggers run turns only after explicit approval by default.
    "event_triggers_enabled": True,
    # Safe lifecycle hooks: list of {id, event, command: [argv...], timeout?}.
    "lifecycle_hooks": [],
    # Web Push notifications (requires MACHINA_VAPID_* keys to deliver).
    "push_notifications_enabled": True,
    # "single" keeps historical shared operator access; "team" enforces the
    # durable user/team membership and per-session ACL model.
    "team_mode": "single",
    # Optional external ACP agent command definitions: [{name, command: [...], args?: [...]}]
    "acp_agents": [],
}

# Map config keys to their legacy environment variable names
LEGACY_ENV_VARS: dict[str, str] = {
    "openrouter_api_key": "OPENROUTER_API_KEY",
    "openai_api_key": "OPENAI_API_KEY",
    "anthropic_api_key": "ANTHROPIC_API_KEY",
    "google_api_key": "GOOGLE_API_KEY",
    "mistral_api_key": "MISTRAL_API_KEY",
    "groq_api_key": "GROQ_API_KEY",
    "together_api_key": "TOGETHER_API_KEY",
    "deepseek_api_key": "DEEPSEEK_API_KEY",
    "xai_api_key": "XAI_API_KEY",
    "opencode_api_key": "OPENCODE_API_KEY",
    "kimi_api_key": "KIMI_API_KEY",
    "kiro_api_key": "KIRO_API_KEY",
    "hermes_proxy_api_key": "HERMES_PROXY_API_KEY",
    "kiro_base_url": "KIRO_BASE_URL",
    "kiro_gateway_command": "KIRO_GATEWAY_COMMAND",
    "kiro_gateway_dir": "KIRO_GATEWAY_DIR",
    "kiro_autostart": "KIRO_AUTOSTART",
    "kiro_fallback": "KIRO_FALLBACK",
    "hermes_proxy_autostart": "HERMES_PROXY_AUTOSTART",
    "hermes_proxy_port": "HERMES_PROXY_PORT",
    "hermes_proxy_provider": "HERMES_PROXY_PROVIDER",
    "custom_base_url": "CUSTOM_BASE_URL",
    "custom_api_key": "CUSTOM_API_KEY",
    "opencode_base_url": "OPENCODE_BASE_URL",
    "cohere_api_key": "COHERE_API_KEY",
    "database_url": "DATABASE_URL",
    "searxng_url": "SEARXNG_URL",
    "machina_home": "MACHINA_HOME",
    "tmpdir": "TMPDIR",
    "temp": "TEMP",
}


#: Keys whose value must be one of a fixed vocabulary. ``validate_value``
#: normalizes case/whitespace once and raises ``"<key> must be a|b|c"``.
_ENUM_VALIDATORS: dict[str, tuple[str, ...]] = {
    "execution_mode": ("ask", "workspace", "sandbox", "full"),
    "terminal_sandbox": ("disabled", "local", "docker", "gvisor", "kata", "firecracker", "wasm"),
    "orchestration_mode": ("single_model", "multi_model"),
    "model_selection": ("auto", "pinned"),
    "worker_transport": ("native", "proxy", "mcp"),
    "cost_tier": ("low", "balanced", "high"),
    "browser_verification": ("auto", "off"),
    "embedding_backend": ("auto", "local", "onnx", "openai", "off"),
    "rag_vector_backend": ("auto", "pgvector", "turbovec"),
    "rag_vector_profile": ("local", "server"),
    "rag_vector_storage": ("postgres", "compact"),
    "optimization_semantic_cache_mode": ("off", "shadow", "wired"),
    "optimization_warmers_prompt_cache_mode": ("off", "shadow", "wired"),
    "optimization_compression_mode": ("off", "shadow", "wired"),
    "optimization_compression_backend": ("llmlingua2", "none"),
    "reranker_backend": ("auto", "cohere", "local", "http", "none"),
    "output_policy": ("legacy", "concise"),
    "hermes_proxy_provider": ("auto", "nous", "xai"),
    "mcp_protocol_mode": ("auto", "legacy", "2026-07-28"),
    "delegate_worktree_isolation": ("auto", "on", "off"),
    "team_mode": ("single", "team"),
}


def _validate_value(key: str, value: Any) -> Any:
    """Coerce and bounds-check *value* for *key* (AH-AUDIT-042).

    Returns the coerced value. Raises ValueError with an actionable message
    on failure — callers must not mutate state or files when this raises.
    Rejects NaN/infinity, out-of-range numbers, and unknown enum members
    across CLI/gateway/HTTP/config-file/env paths. Intentional
    zero/unlimited semantics (usage_*_limit == 0) are preserved.
    """
    if key == "persona_description":
        if not isinstance(value, str) or len(value) > 2000:
            raise ValueError("persona_description must be a string of at most 2000 characters")
        from machina.memory.redaction import redact_secrets

        return redact_secrets(value.strip()).text
    if key == "kiro_fallback":
        if not isinstance(value, str) or len(value) > 120:
            raise ValueError("kiro_fallback must be a provider or provider:model string")
        return value.strip()
    choices = _ENUM_VALIDATORS.get(key)
    if choices is not None:
        normalized = str(value).strip().lower()
        if normalized not in choices:
            raise ValueError(f"{key} must be {'|'.join(choices)}")
        return normalized
    if key in ("reasoning_effort", "memory_extraction_effort"):
        # low/medium/high are the wire-wide transport tiers; minimal/xhigh/max
        # are live-verified wider tiers (ChatGPT Codex catalog) stored only
        # after the chatgpt provider validates them per model. The unset
        # aliases mean "provider default" and normalize to "". All three sets
        # come from the canonical vocabulary above so both surfaces agree.
        normalized = str(value).strip().lower()
        if normalized in REASONING_UNSET_EFFORTS:
            return ""
        if normalized not in REASONING_EFFORTS + REASONING_CATALOG_EFFORTS:
            tiers = "|".join(REASONING_EFFORTS + REASONING_CATALOG_EFFORTS)
            raise ValueError(f"{key} must be ''|{tiers} (or none|off|default|auto)")
        return normalized
    if key == "pricing_table_json":
        if not isinstance(value, str):
            raise ValueError("pricing_table_json must be a string")
        if len(value.encode("utf-8")) > PRICING_TABLE_MAX_BYTES:
            raise ValueError(
                f"pricing_table_json is too long (max {PRICING_TABLE_MAX_BYTES} bytes)"
            )
        if value.strip():
            try:
                parsed = json.loads(value)
            except ValueError as exc:
                raise ValueError("pricing_table_json must be valid JSON") from exc
            if not isinstance(parsed, dict):
                raise ValueError("pricing_table_json must be a JSON object")
        return value
    if key == "workspace_ui_state":
        # Versioned UI layout JSON (plan §21): a plain string, but typed and
        # byte-bounded here so config.set and every transport coercion path
        # share one refusal (AH-AUDIT-042 single-source contract).
        if not isinstance(value, str):
            raise ValueError("workspace_ui_state must be a string")
        if len(value.encode("utf-8")) > WORKSPACE_UI_STATE_MAX_BYTES:
            raise ValueError(
                f"workspace_ui_state is too long (max {WORKSPACE_UI_STATE_MAX_BYTES} bytes)"
            )
        return value
    if key == "ui_preferences":
        # Versioned global UI preferences JSON: same single-refusal contract
        # and bound as workspace_ui_state, one order of magnitude smaller.
        if not isinstance(value, str):
            raise ValueError("ui_preferences must be a string")
        if len(value.encode("utf-8")) > UI_PREFERENCES_MAX_BYTES:
            raise ValueError(f"ui_preferences is too long (max {UI_PREFERENCES_MAX_BYTES} bytes)")
        return value
    if key == "keybindings":
        if not isinstance(value, str):
            raise ValueError("keybindings must be a string")
        if len(value.encode("utf-8")) > UI_PREFERENCES_MAX_BYTES:
            raise ValueError(f"keybindings is too long (max {UI_PREFERENCES_MAX_BYTES} bytes)")
        return value
    if key == "desktop_confirmation":
        mode = str(value).strip().lower()
        if mode not in ("auto", "always", "never"):
            raise ValueError("desktop_confirmation must be auto, always, or never")
        return mode
    if key == "policy_rules":
        return _validate_policy_rules(value)
    if key in ("project_instructions_include", "project_instructions_exclude"):
        return _validate_glob_list(key, value)
    if key == "lifecycle_hooks":
        return _validate_lifecycle_hooks(value)
    if key == "acp_agents":
        return _validate_acp_agents(value)
    if key in ("worktree_max_active", "worktree_min_free_mb"):
        coerced = int(str(value).strip()) if isinstance(value, str) else int(value)
        low, high = (1, 64) if key == "worktree_max_active" else (0, 1_000_000)
        if coerced < low or coerced > high:
            raise ValueError(f"{key} must be between {low} and {high}")
        return coerced
    if key not in DEFAULTS:
        return value
    default_value = DEFAULTS[key]
    try:
        if isinstance(default_value, bool):
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in ("true", "1", "yes", "on"):
                    return True
                if lowered in ("false", "0", "no", "off"):
                    return False
                raise ValueError(f"{key} must be a boolean, got {value!r}")
            return bool(value)
        if isinstance(default_value, int) and not isinstance(default_value, bool):
            coerced = int(str(value).strip()) if isinstance(value, str) else int(value)
            _check_int_bounds(key, coerced)
            return coerced
        if isinstance(default_value, float):
            coerced_f = float(str(value).strip()) if isinstance(value, str) else float(value)
            import math as _math

            if not _math.isfinite(coerced_f):
                raise ValueError(f"{key} must be finite, got {value!r}")
            _check_float_bounds(key, coerced_f)
            return coerced_f
        return str(value)
    except ValueError as e:
        if str(e).startswith(key):
            raise
        raise ValueError(f"{key} must be {type(default_value).__name__}, got {value!r}") from e
    except (TypeError, AttributeError) as e:
        raise ValueError(f"{key} must be {type(default_value).__name__}, got {value!r}") from e


_HOOK_EVENTS = frozenset(
    {
        "turn.start",
        "turn.end",
        "tool.before",
        "tool.after",
        "session.create",
        "trigger.fire",
        "ship.before",
        "ship.after",
    }
)


def _validate_lifecycle_hooks(value: Any) -> list[dict[str, Any]]:
    """Validate the bounded lifecycle hook list (argv only, never shell strings)."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except ValueError as error:
            raise ValueError("lifecycle_hooks must be a JSON list") from error
    if not isinstance(value, (list, tuple)):
        raise ValueError("lifecycle_hooks must be a list")
    if len(value) > 64:
        raise ValueError("lifecycle_hooks may contain at most 64 hooks")
    import re as _re

    ident = _re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("lifecycle_hooks entries must be mappings")
        hook_id = str(item.get("id") or "").strip()
        if not ident.fullmatch(hook_id) or hook_id in seen:
            raise ValueError("lifecycle_hooks id must be a unique lowercase slug")
        seen.add(hook_id)
        event = str(item.get("event") or "").strip()
        if event not in _HOOK_EVENTS:
            raise ValueError(
                "lifecycle_hooks event must be one of " + ", ".join(sorted(_HOOK_EVENTS))
            )
        command = item.get("command")
        if (
            not isinstance(command, (list, tuple))
            or not command
            or len(command) > 64
            or any(not isinstance(part, str) or not part or len(part) > 1000 for part in command)
        ):
            raise ValueError("lifecycle_hooks command must be a non-empty argv list of strings")
        timeout = item.get("timeout", 5)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("lifecycle_hooks timeout must be a number of seconds")
        if not (0.1 <= float(timeout) <= 120.0):
            raise ValueError("lifecycle_hooks timeout must be between 0.1 and 120 seconds")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("lifecycle_hooks enabled must be a boolean")
        result.append(
            {
                "id": hook_id,
                "event": event,
                "command": list(command),
                "timeout": float(timeout),
                "enabled": enabled,
            }
        )
    return result


def _validate_acp_agents(value: Any) -> list[dict[str, Any]]:
    """Validate optional external ACP agent command definitions (no shell)."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except ValueError as error:
            raise ValueError("acp_agents must be a JSON list") from error
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("acp_agents must be a list")
    if len(value) > 32:
        raise ValueError("acp_agents may contain at most 32 agents")
    import re as _re

    ident = _re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("acp_agents entries must be mappings")
        name = str(item.get("name") or "").strip()
        if not ident.fullmatch(name) or name in seen:
            raise ValueError("acp_agents name must be a unique lowercase slug")
        seen.add(name)
        command = item.get("command")
        if (
            not isinstance(command, (list, tuple))
            or not command
            or len(command) > 32
            or any(not isinstance(part, str) or not part or len(part) > 1000 for part in command)
        ):
            raise ValueError("acp_agents command must be a non-empty argv list of strings")
        result.append({"name": name, "command": list(command)})
    return result


def _validate_policy_rules(value: Any) -> list[dict[str, str]]:
    """Validate the ordered permission-rule list (``policy_rules``).

    Accepts a YAML list or a JSON list string (the ``MACHINA_POLICY_RULES``
    environment form). Each rule is normalized to exactly the three wire
    fields plus an optional bounded source label; malformed input is refused
    whole rather than partially applied.
    """
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            value = json.loads(text)
        except ValueError as error:
            raise ValueError("policy_rules must be a JSON list of rules") from error
    if not isinstance(value, (list, tuple)):
        raise ValueError("policy_rules must be a list of rules")
    if len(value) > 128:
        raise ValueError("policy_rules may contain at most 128 rules")
    rules: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("policy_rules entries must be mappings with action/resource/effect")
        action = str(item.get("action") or "").strip()
        resource = str(item.get("resource") or "").strip()
        effect = str(item.get("effect") or "ask").strip().lower()
        if not action or len(action) > 200:
            raise ValueError("policy_rules action must be 1-200 characters")
        if not resource or len(resource) > 500:
            raise ValueError("policy_rules resource must be 1-500 characters")
        if effect not in ("allow", "ask", "deny"):
            raise ValueError("policy_rules effect must be allow, ask, or deny")
        rule = {"action": action, "resource": resource, "effect": effect}
        source = str(item.get("source") or "").strip()
        if source:
            rule["source"] = source[:100]
        rules.append(rule)
    return rules


def _validate_glob_list(key: str, value: Any) -> list[str]:
    """Validate a bounded list of workspace-relative glob patterns."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                value = json.loads(text)
            except ValueError as error:
                raise ValueError(f"{key} must be a JSON list of glob patterns") from error
        else:
            value = [part.strip() for part in text.split(",") if part.strip()]
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{key} must be a list of glob patterns")
    if len(value) > 64:
        raise ValueError(f"{key} may contain at most 64 patterns")
    patterns: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{key} entries must be non-empty strings")
        pattern = item.strip().replace("\\", "/")
        if len(pattern) > 256:
            raise ValueError(f"{key} entry exceeds 256 characters")
        if pattern.startswith("/") or ".." in pattern.split("/"):
            raise ValueError(f"{key} entries must stay workspace-relative")
        patterns.append(pattern[2:] if pattern.startswith("./") else pattern)
    return patterns


def validate_value(key: str, value: Any) -> Any:
    """Validate one config value, surfacing failures as typed errors.

    The coercion rules live in :func:`_validate_value`; this wrapper preserves
    their ``ValueError`` contract (``ValidationError`` subclasses it) while
    giving transports a typed failure they may report to the user. Without
    this, a malformed ``MACHINA_*`` override aborts a turn as a bare
    ``ValueError`` whose actionable message is deliberately hidden.
    """
    try:
        return _validate_value(key, value)
    except ValidationError:
        raise
    except ValueError as error:
        raise ValidationError(str(error)) from error


def _check_int_bounds(key: str, val: int) -> None:
    bounds: dict[str, tuple[int, int | None]] = {
        "turn_timeout": (0, 3600),
        # 0 waits for the human indefinitely (an away-from-keyboard approval
        # must still be there when they return).
        "approval_timeout": (0, None),
        "context_budget": (100, None),
        "max_tokens": (1, MAX_TOKENS),
        "max_delegate_concurrency": (1, 64),
        "worker_count": (0, 64),
        "memory_max_per_agent": (0, None),
        "memory_extraction_max_tokens": (256, 32768),
        "audit_retention_days": (0, 3650),
        "usage_retention_days": (0, 3650),
        "context_retention_days": (0, 3650),
        "context_archive_retention_days": (0, 3650),
        "session_retention_days": (0, 3650),
        "subagent_retention_minutes": (0, 43200),
        "subagent_max_retained": (1, 64),
        "max_worker_routes": (1, 8),
        "delegate_inline_wait_seconds": (0, 3600),
        # 0 disables throttling (AsyncTokenBucket.acquire short-circuits);
        # documented in rate_limit.py and pinned by test_f5_zero_rate.
        "rate_limit_calls_per_minute": (0, None),
        "usage_session_token_limit": (0, None),
        "usage_session_request_limit": (0, None),
        "usage_agent_token_limit": (0, None),
        "usage_agent_request_limit": (0, None),
        "compression_preserve_recent": (0, 100),
        "learning_review_max_per_session": (0, 100),
        "learning_review_auto_apply_per_day": (0, 100),
        "eviction_max_tokens": (0, None),
        "artifact_retention_days": (0, 3650),
        "artifact_max_per_session": (0, 100_000),
        "artifact_max_chars": (1000, 100_000_000),
        "retrieval_token_budget": (0, 1_000_000),
        "project_instructions_max_bytes": (0, 1_000_000),
        "project_instructions_total_bytes": (0, 1_000_000),
        "project_instructions_max_files": (0, 1024),
        "request_working_set_tokens": (0, 1_000_000),
        "memory_digest_max_chars": (200, 8000),
        "memory_digest_max_facts": (1, 20),
        "memory_digest_candidates": (1, 64),
        "optimization_semantic_cache_ttl_seconds": (0, 31_536_000),
        "optimization_semantic_cache_max_entries": (0, 1_000_000),
        "optimization_warmers_min_prefix_tokens": (0, 1_000_000),
        "optimization_compression_min_trigger_tokens": (0, 10_000_000),
        "optimization_compression_max_latency_ms": (1, 10_000),
        "optimization_shadow_retention_days": (0, 3650),
        "rag_turbovec_bit_width": (2, 4),
        "maki_quiet_start_hour": (0, 23),
        "maki_quiet_end_hour": (0, 23),
    }
    if key in bounds:
        lo, hi = bounds[key]
        if val < lo or (hi is not None and val > hi):
            hi_text = f"..{hi}" if hi is not None else "+"
            raise ValueError(f"{key} must be in range {lo}{hi_text}, got {val}")
    if key == "rag_turbovec_bit_width" and val not in (2, 4):
        raise ValueError(f"rag_turbovec_bit_width must be 2 or 4, got {val}")


def _check_float_bounds(key: str, val: float) -> None:
    if key == "temperature" and not 0.0 <= val <= 2.0:
        raise ValueError(f"temperature must be in range 0.0..2.0, got {val}")
    if key in ("compression_threshold", "compression_target_ratio") and not 0.0 < val <= 1.0:
        raise ValueError(f"{key} must be in range 0.0<..1.0, got {val}")
    if (
        key
        in (
            "optimization_semantic_cache_similarity_threshold",
            "optimization_compression_trigger_ratio",
            "optimization_compression_target_ratio",
            "optimization_compression_min_ratio",
            "optimization_compression_min_embedding_similarity",
        )
        and not 0.0 < val <= 1.0
    ):
        raise ValueError(f"{key} must be in range 0.0<..1.0, got {val}")
    if key == "reranker_timeout" and not 1.0 <= val <= 120.0:
        raise ValueError(f"reranker_timeout must be in range 1..120, got {val}")
    if key == "memory_extraction_timeout" and not 1.0 <= val <= 600.0:
        raise ValueError(f"memory_extraction_timeout must be in range 1..600, got {val}")
    if key == "memory_eviction_threshold" and not 0.0 <= val <= 1.0:
        raise ValueError(f"memory_eviction_threshold must be in range 0..1, got {val}")
    if key in ("rrf_keyword_weight", "rrf_dense_weight") and not 0.0 <= val <= 10.0:
        raise ValueError(f"{key} must be in range 0..10, got {val}")


@dataclass
class Config:
    """Machina configuration.

    Values are resolved in priority order:
    1. Per-session overrides (highest)
    2. Environment variables (MACHINA_<KEY>)
    3. Config file (~/.machina/config.yaml)
    4. Defaults (lowest)
    """

    model: str = "openrouter/free"
    provider: str = "openrouter"
    context_budget: int = 8000
    turn_timeout: int = 3600
    agent_id: str = "harness"
    temperature: float = 0.7
    max_tokens: int = 16384
    max_delegate_concurrency: int = 8
    worker_count: int = 0
    max_worker_routes: int = 4
    delegate_inline_wait_seconds: int = 120
    orchestration_mode: str = "multi_model"
    model_selection: str = "auto"
    worker_transport: str = "native"
    cost_tier: str = "balanced"
    auto_parallel_delegation: bool = True
    single_model_auto_parallel: bool = False
    browser_verification: str = "auto"
    reasoning_effort: str = ""
    rate_limit_calls_per_minute: int = 120
    usage_session_token_limit: int = 0
    usage_session_request_limit: int = 0
    usage_agent_token_limit: int = 0
    usage_agent_request_limit: int = 0
    memory_enabled: bool = True
    memory_digest_enabled: bool = True
    memory_digest_max_chars: int = 1200
    memory_digest_max_facts: int = 6
    memory_digest_candidates: int = 16
    memory_digest_adaptive_dates: bool = False
    personality_growth_enabled: bool = True
    rsi_enabled: bool = True
    persona_description: str = ""
    persona_memory_enabled: bool = True
    persona_default_emotion: str = "trust"
    learning_review_enabled: bool = False
    learning_review_max_per_session: int = 3
    # Auto-apply is the default: proposals publish themselves (no standing
    # approval gate) within the documented caps; stage-only is the fallback.
    learning_review_auto_apply: bool = True
    # Rolling 24h auto-apply cap per agent; counts only auto-applied reviews.
    learning_review_auto_apply_per_day: int = 5
    # Stage-aware instruction disclosure planner (spec §10; default ON,
    # one-key rollback); contract documented in DEFAULTS.
    skills_disclosure_planner: bool = True
    rag_enabled: bool = True
    # Embedding backend selection for dense retrieval (RAG + memory).
    # Default "off": LoCoMo measurement kept dense models opt-in (see DEFAULTS).
    embedding_backend: str = "off"
    embedding_model: str = ""
    embedding_base_url: str = ""
    # Cross-encoder reranker selection (local-first, zero-API; opt-in).
    reranker_backend: str = "none"
    reranker_local_model: str = ""
    reranker_http_url: str = ""
    reranker_http_model: str = ""
    reranker_timeout: float = 10.0
    # RRF fusion weights for hybrid search (dense vs keyword branches).
    rrf_keyword_weight: float = 1.0
    rrf_dense_weight: float = 0.25
    rag_vector_backend: str = "auto"
    rag_vector_profile: str = "local"
    rag_vector_storage: str = "postgres"
    rag_turbovec_path: str = ""
    rag_turbovec_bit_width: int = 4
    prompt_cache_enabled: bool = True
    # Optimization/caching modes (see DEFAULTS for the contract).
    optimization_emergency_disabled: bool = False
    optimization_semantic_cache_mode: str = "off"
    optimization_semantic_cache_similarity_threshold: float = 0.975
    optimization_semantic_cache_ttl_seconds: int = 86400
    optimization_semantic_cache_max_entries: int = 10000
    optimization_semantic_cache_allow_cross_session_aux: bool = False
    optimization_warmers_startup_enabled: bool = True
    optimization_warmers_prompt_cache_mode: str = "off"
    optimization_warmers_min_prefix_tokens: int = 4096
    optimization_compression_mode: str = "off"
    optimization_compression_backend: str = "llmlingua2"
    optimization_compression_min_trigger_tokens: int = 8192
    optimization_compression_trigger_ratio: float = 0.5
    optimization_compression_target_ratio: float = 0.6
    optimization_compression_min_ratio: float = 0.4
    optimization_compression_min_embedding_similarity: float = 0.88
    optimization_compression_max_latency_ms: int = 75
    optimization_shadow_retention_days: int = 30
    theme: str = "codex"
    # Transparent canvas (default OFF = opaque theme background); contract in
    # DEFAULTS. Config.save() reads getattr(self, key) once per DEFAULTS key, so
    # this typed field is mandatory — without it every save() raises.
    transparent_background: bool = False
    # API keys and service URLs
    openrouter_api_key: str = field(default="", repr=False)
    openai_api_key: str = field(default="", repr=False)
    anthropic_api_key: str = field(default="", repr=False)
    google_api_key: str = field(default="", repr=False)
    mistral_api_key: str = field(default="", repr=False)
    groq_api_key: str = field(default="", repr=False)
    together_api_key: str = field(default="", repr=False)
    deepseek_api_key: str = field(default="", repr=False)
    xai_api_key: str = field(default="", repr=False)
    opencode_api_key: str = field(default="", repr=False)
    kimi_api_key: str = field(default="", repr=False)
    kiro_api_key: str = field(default="", repr=False)
    hermes_proxy_api_key: str = field(default="", repr=False)
    kiro_base_url: str = ""
    # User-installed gateway lifecycle (optional; see core/provider/kiro_gateway).
    kiro_gateway_command: str = ""
    kiro_gateway_dir: str = ""
    kiro_autostart: bool = True
    kiro_fallback: str = ""
    # Hermes local OpenAI proxy lifecycle/catalog.
    hermes_proxy_autostart: bool = True
    hermes_proxy_port: int = 8645
    hermes_proxy_provider: str = "auto"
    # "custom" provider: any OpenAI-compatible base URL; key optional.
    custom_base_url: str = ""
    custom_api_key: str = field(default="", repr=False)
    # Optional base-url override for the opencode preset.
    opencode_base_url: str = ""
    cohere_api_key: str = field(default="", repr=False)
    database_url: str = field(default="", repr=False)
    searxng_url: str = ""
    # Firecrawl/SearXNG stack lifecycle for the interactive UI (opt-in; see
    # DEFAULTS for the contract).
    firecrawl_autostart: bool = False
    firecrawl_stop_on_exit: bool = True
    firecrawl_home: str = "~/firecrawl"
    machina_home: str = ""
    tmpdir: str = ""
    temp: str = ""
    # Context compression settings
    compression_enabled: bool = True
    compression_threshold: float = 0.8
    compression_target_ratio: float = 0.5
    compression_preserve_recent: int = 3
    # ── Token-efficiency policy (2026-10-16); see DEFAULTS for contracts ──
    artifacts_enabled: bool = True
    artifact_retention_days: int = 30
    artifact_max_per_session: int = 500
    artifact_max_chars: int = 2000000
    reducers_enabled: bool = True
    # B2: wire the shared request projector (both loops). Default ON since the
    # Track B live-provider rollout gate succeeded; see DEFAULTS for evidence.
    request_projection_enabled: bool = True
    request_working_set_tokens: int = 0
    retrieval_selection_enabled: bool = True
    retrieval_token_budget: int = 6000
    output_policy: str = "legacy"
    meta_harness_enabled: bool = True
    meta_harness_hint: bool = True
    project_instructions_enabled: bool = True
    project_instructions_max_bytes: int = 16000
    project_instructions_total_bytes: int = 24000
    project_instructions_max_files: int = 32
    project_instructions_include: list[str] = field(default_factory=list)
    project_instructions_exclude: list[str] = field(default_factory=list)
    mcp_protocol_mode: str = "auto"
    mcp_tasks_enabled: bool = True
    agent_plugin_hooks_enabled: bool = True
    pricing_table_json: str = ""
    # Execution modes (Phase 5)
    execution_mode: str = "ask"
    policy_rules: list[dict[str, str]] = field(default_factory=list)
    workspace_root: str = ""
    snapshots_enabled: bool = True
    formatter: str = "off"
    terminal_sandbox: str = "disabled"
    terminal_image: str = "machina-tool-sandbox:latest"
    terminal_wasm_module: str = ""
    approval_timeout: int = 0
    desktop_confirmation: str = "auto"
    agent_thinking: bool = False
    dynamic_tool_loading: bool = True
    skill_query_expansion_enabled: bool = False
    memory_graph_enabled: bool = True
    # Human-in-the-loop memory writes: ON routes MemoryStore.add to
    # pending_memories (approve/reject via CLI/gateway); OFF writes directly.
    memory_approval_enabled: bool = False
    memory_consolidation_enabled: bool = True
    memory_extraction_timeout: float = 30.0
    memory_extraction_max_tokens: int = 4096
    memory_extraction_effort: str = "low"
    memory_forgetting_enabled: bool = True
    memory_eviction_threshold: float = 0.05
    memory_max_per_agent: int = 5000
    memory_rerank_enabled: bool = False
    audit_retention_days: int = 365
    usage_retention_days: int = 730
    context_retention_days: int = 90
    context_archive_retention_days: int = 180
    session_retention_days: int = 0
    subagent_retention_minutes: int = 1440
    subagent_max_retained: int = 4
    auto_compaction_enabled: bool = True
    eviction_max_tokens: int = 0
    # Pinned now-playing bar: show what is playing on this computer.
    nowplaying_enabled: bool = True
    # Maki's initiative policy owns quiet hours server-side: ready
    # conversation starters are deferred instead of waking the operator.
    # Clients consume the resulting decision and do not re-apply a second window.
    maki_quiet_hours_enabled: bool = True
    maki_quiet_start_hour: int = 22
    maki_quiet_end_hour: int = 8
    # Versioned, non-sensitive workspace UI state (plan §21); see DEFAULTS for
    # the document contract and WORKSPACE_UI_STATE_MAX_BYTES for the bound.
    workspace_ui_state: str = ""
    # Versioned global UI preferences (editor prefs); see DEFAULTS and
    # UI_PREFERENCES_MAX_BYTES for the bound.
    ui_preferences: str = ""
    keybindings: str = ""
    # Control-plane governance settings (defaults mirror DEFAULTS above).
    delegate_worktree_isolation: str = "auto"
    worktree_root: str = ""
    worktree_max_active: int = 8
    worktree_min_free_mb: int = 256
    worktree_retain_dirty: bool = True
    event_triggers_enabled: bool = True
    lifecycle_hooks: list[dict[str, Any]] = field(default_factory=list)
    push_notifications_enabled: bool = True
    team_mode: str = "single"
    acp_agents: list[dict[str, Any]] = field(default_factory=list)
    # n4: compaction_check_enabled was dead config surface (no production
    # reader); it was removed rather than kept as a misleading toggle.

    # Per-session overrides (not persisted to file).
    # n4 note: no production code writes this dict — tests exercise the
    # precedence path by setting it directly. Wiring a per-session setter
    # would need a real caller; until then it stays as documented surface.
    _session_overrides: dict[str, Any] = field(default_factory=dict, repr=False)

    def get(self, key: str) -> Any:
        """Live precedence: override, explicit env, legacy env, backend, file, default."""
        if key in self._session_overrides:
            return validate_value(key, self._session_overrides[key])
        explicit = f"MACHINA_{key.upper()}"
        legacy = LEGACY_ENV_VARS.get(key)
        names = (explicit, legacy) if legacy else (explicit,)
        if key in SECRET_KEYS:
            from machina.security.secrets import get_secret

            secret = get_secret(legacy or explicit, env_names=names)
            if secret is not None:
                return secret
        else:
            for name in names:
                value = os.environ.get(name)
                if value is None:
                    continue
                # Empty env values are absent for normal keys; only
                # reasoning_effort="" is an explicit provider-default signal.
                if key != "reasoning_effort" and str(value).strip() == "":
                    continue
                return validate_value(key, value)
        value = getattr(self, key, None)
        return value if value is not None and value != "" else DEFAULTS.get(key)

    def set(self, key: str, value: Any, persist: bool = False) -> None:
        """Set a config value.

        Args:
            key: Config key to set.
            value: New value.
            persist: If True, write to config file. If False, only set in-memory.

        AH-AUDIT-042: validation is centralized in validate_value(): a
        failure raises with an actionable error and mutates nothing — no
        partial state, no partial file writes.
        """
        if key.startswith("_"):
            raise ValueError(f"Cannot set private key: {key}")
        if key not in DEFAULTS:
            valid = ", ".join(sorted(DEFAULTS.keys()))
            raise ValueError(f"Unknown config key: {key!r}. Valid keys: {valid}")
        coerced = validate_value(key, value)
        previous = getattr(self, key, None)
        setattr(self, key, coerced)
        if persist:
            try:
                self.save()
            except Exception:
                setattr(self, key, previous)
                raise

    def to_dict(self) -> dict[str, Any]:
        """Export config as a dict (excluding private fields)."""
        result = {}
        for key in DEFAULTS:
            result[key] = "" if key in SECRET_KEYS else self.get(key)
        return result

    def save(self, path: str | Path | None = None) -> None:
        """Save config to YAML file."""
        save_path = Path(path) if path else _resolved_config_path()
        save_path.parent.mkdir(parents=True, exist_ok=True)

        data = {}
        for key in DEFAULTS:
            # Secrets belong in .env / the environment, not a plain-text file.
            data[key] = "" if key in SECRET_KEYS else getattr(self, key)

        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=save_path.parent,
                prefix=".config-",
                suffix=".tmp",
                delete=False,
            ) as f:
                temporary_path = Path(f.name)
                yaml.dump(data, f, default_flow_style=False, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary_path, save_path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        try:
            _retention_marker(save_path).write_text("1", encoding="utf-8")
        except OSError:
            pass
        logger.debug("Config saved to %s", save_path)

    @classmethod
    def load(cls, path: str | Path | None = None, *, _target: Config | None = None) -> Config:
        """Load config from YAML file, merging with env vars and defaults."""
        config = _target if _target is not None else cls()
        load_path = Path(path) if path else _resolved_config_path()
        if path is None:
            _warn_legacy_config_if_needed(load_path)

        # Load from file if it exists. AH-AUDIT-042: invalid values are
        # rejected with a warning and the default kept — never activated.
        # Per-key isolation: one unreadable key (e.g. a startup import-cycle
        # failure) must never discard the entire file.
        try:
            config_exists = load_path.exists()
        except OSError as e:
            logger.warning("Failed to stat config %s: %s", load_path, e)
            config_exists = False
        if config_exists:
            file_data: dict = {}
            try:
                if load_path.is_dir():
                    raise IsADirectoryError(f"Is a directory: {load_path}")
                with open(load_path, encoding="utf-8") as f:
                    file_data = yaml.safe_load(f) or {}
            except Exception as e:
                logger.warning("Failed to load config from %s: %s", load_path, e, exc_info=True)
            else:
                logger.debug("Config loaded from %s", load_path)
            # A YAML root that is not a mapping (list/scalar) must never crash
            # the caller: keep the defaults and say exactly what was ignored.
            if not isinstance(file_data, dict):
                logger.warning(
                    "Ignoring config file %s: expected a YAML mapping at the top level, got %s",
                    load_path,
                    type(file_data).__name__,
                )
                file_data = {}
            for key, value in file_data.items():
                if key in DEFAULTS and key not in SECRET_KEYS:
                    try:
                        setattr(config, key, validate_value(key, value))
                    except ValueError as e:
                        logger.warning("Ignoring invalid config %s in %s: %s", key, load_path, e)
                    except Exception as e:
                        logger.warning(
                            "Ignoring unreadable config %s in %s: %s",
                            key,
                            load_path,
                            type(e).__name__,
                            exc_info=True,
                        )

        # Existing configs generated before automatic retention carry explicit
        # zeros from the old defaults. Migrate those once and persist the new
        # values so a later process sees the same policy; a later explicit
        # zero (after the marker/save) keeps its documented "keep forever"
        # meaning. The marker lives beside config.yaml so no schema key or
        # extra config surface is needed.
        if config_exists:
            marker = _retention_marker(load_path)
            try:
                marker_exists = marker.exists()
            except OSError:
                marker_exists = True
            if not marker_exists:
                changed = False
                if getattr(config, "context_retention_days", None) == 0:
                    config.context_retention_days = int(DEFAULTS["context_retention_days"])
                    changed = True
                if getattr(config, "context_archive_retention_days", None) == 0:
                    config.context_archive_retention_days = int(
                        DEFAULTS["context_archive_retention_days"]
                    )
                    changed = True
                if changed:
                    # save() also records the marker after the atomic replace.
                    try:
                        config.save(load_path)
                    except Exception as save_error:
                        logger.warning(
                            "Could not persist migrated retention defaults to %s: %s",
                            load_path,
                            save_error,
                        )
                else:
                    try:
                        marker.write_text("1", encoding="utf-8")
                    except OSError:
                        pass
        # Environment and backends are resolved live by get(), so rotation
        # never leaves a stale credential copied into file configuration.
        return config

    @classmethod
    def reset(cls) -> None:
        """Reset the global config singleton."""
        global _config
        _config = None


# Lazy singleton: the config is only loaded on first access, not at import
# time.  This avoids side-effects (file I/O, env-var reads) when the module
# is merely imported (e.g. by tests or by tools that only need DEFAULTS).
_config: Config | None = None


def get_config() -> Config:
    """Return the global config singleton, loading it on first call."""
    global _config
    if _config is None:
        # Persona validation imports the memory package, which imports
        # providers and config again. Publish the object before loading so
        # those imports retain the same live configuration, not a second copy.
        _config = Config()
        try:
            Config.load(_target=_config)
        except BaseException:
            _config = None
            raise
    return _config


def reload_config_file(path: str | Path | None = None) -> dict[str, Any]:
    """Re-read ``config.yaml`` into the live config singleton (in place).

    Restart-like semantics for file-backed non-secret values: keys removed from
    the file return to defaults, invalid values are ignored with a warning, and
    env/secret resolution stays live through ``Config.get``. In-process session
    overrides and explicit gateway routes are not touched. Returns only key
    names that changed (never secret values).
    """
    target = get_config()
    before_attrs = {key: getattr(target, key, None) for key in DEFAULTS if key not in SECRET_KEYS}
    fresh = Config.load(path)
    for key in DEFAULTS:
        if key in SECRET_KEYS:
            continue
        setattr(target, key, getattr(fresh, key, DEFAULTS.get(key)))
    changed = sorted(
        key
        for key in DEFAULTS
        if key not in SECRET_KEYS and before_attrs.get(key) != getattr(fresh, key, None)
    )
    return {"changed": changed}


def persist_provider_fallback(provider: str = "openrouter", model: str | None = None) -> None:
    """Persist the provider/model safe defaults and sync shadowing env entries.

    Shared removal fallback (see machina/cli/providers.py and the gateway's
    ``providers.remove``): config.yaml keeps the durable default, and
    MACHINA_PROVIDER/MACHINA_MODEL are updated wherever they already exist in
    the process environment or ``.env`` — ``Config.get`` checks the
    environment before config.yaml, so a stale line would otherwise resurrect
    a removed provider across restarts. ``.env`` lines are only updated in
    place, never appended (an absent line cannot shadow the config file).
    """
    resolved_model = model or DEFAULTS["model"]
    current = get_config()
    current.set("provider", provider, persist=True)
    current.set("model", resolved_model, persist=True)
    os.environ["MACHINA_PROVIDER"] = provider
    os.environ["MACHINA_MODEL"] = resolved_model
    try:
        present = read_env_values()
        updates = {
            key: value
            for key, value in (
                ("MACHINA_PROVIDER", provider),
                ("MACHINA_MODEL", resolved_model),
            )
            if key in present
        }
        if updates:
            set_env_values(updates)
    except (OSError, ValueError) as error:
        # Optional fallback preserves the primary outcome (the config file
        # already carries the default); report the class, never payloads.
        logger.warning(
            "provider fallback: .env sync failed (%s); edit MACHINA_PROVIDER/"
            "MACHINA_MODEL manually",
            type(error).__name__,
        )


def __getattr__(name: str) -> Any:
    """PEP 562 module-level __getattr__ for lazy config access.

    ``from machina.core.config import config`` continues to work, but the actual
    Config.load() call is deferred until the attribute is first accessed.
    """
    if name == "config":
        return get_config()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
