"""Bounds, protocol identifiers, and error codes for Context OS.

Every user-facing limit lives here so tool schemas, engine validation, the
protocol layer, docs, and conformance fixtures share one source of truth.
"""

from __future__ import annotations

# ── Protocol ────────────────────────────────────────────────────────────────
PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_PROTOCOL_VERSIONS = (PROTOCOL_VERSION,)
LEGACY_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LEGACY_DEFAULT_VERSION = "2025-11-25"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
TOOLS_LIST_TTL_MS = 300_000
DISCOVER_TTL_MS = 300_000
CACHE_SCOPE_PUBLIC = "public"

# JSON-RPC / MCP error codes (application codes stay outside -32768..-32000).
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
HEADER_MISMATCH = -32020
MISSING_REQUIRED_CLIENT_CAPABILITY = -32021
UNSUPPORTED_PROTOCOL_VERSION = -32022
ERROR_UNSUPPORTED_PROTOCOL_VERSION = UNSUPPORTED_PROTOCOL_VERSION
ERROR_AUTH_REQUIRED = -31001
ERROR_FORBIDDEN = -31003
ERROR_REQUEST_TIMEOUT = -31008
ERROR_PAYLOAD_TOO_LARGE = -31013
ERROR_RATE_LIMITED = -31029
ERROR_SERVICE_UNAVAILABLE = -31053

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
META_CLIENT_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

# ── Tool names (deterministic order; paginated tools/list) ─────────────────
TOOL_NAMES = (
    "context_checkpoint",
    "context_compress",
    "context_decompress",
    "context_search",
    "context_read",
    "artifact_read",
    "artifact_search",
    "memory_digest",
    "memory_remember",
    "memory_recall",
)
TOOL_LIST_PAGE_SIZE = 5

# ── Store / scoping ─────────────────────────────────────────────────────────
STORE_SCHEMA_VERSION = 1
CURSOR_VERSION = 1
CURSOR_PREFIX = "v1."
STORE_FILENAME = "context_os.sqlite3"
SCOPE_NAME_MAX_CHARS = 64
SCOPE_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
DEFAULT_PROJECT = "local"
DEFAULT_SESSION = "default"
SOURCE_LABEL_MAX_CHARS = 64

# ── Input / output bounds ──────────────────────────────────────────────────
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_LINE_BYTES = MAX_BODY_BYTES
MAX_QUERY_CHARS = 2_000
MAX_CONTENT_CHARS = 400_000
MAX_ENTRY_CHARS = 400_000
MAX_ENTRIES = 200
MAX_MEMORY_CONTENT_CHARS = 4_000
MAX_MEMORY_FACTS = 20
MAX_MEMORY_DIGEST_CHARS = 4_000
MIN_MEMORY_DIGEST_CHARS = 120
MAX_CHECKPOINT_FIELD_CHARS = 500
MAX_CHECKPOINT_TASK_BRIEF_CHARS = 1_600
MAX_CHECKPOINT_CONSTRAINTS = 20
MAX_CHECKPOINT_FINDINGS = 30
MAX_CHECKPOINT_QUESTIONS = 20
MAX_CHECKPOINT_LIST_ITEM_CHARS = 300
MAX_ADAPTIVE_CHARS = 6_000
MAX_CURSOR_CHARS = 512
MIN_BUDGET_CHARS = 640
MAX_BUDGET_CHARS = 8_000
DEFAULT_BUDGET_CHARS = 3_000
MAX_SEARCH_LIMIT = 20
DEFAULT_SEARCH_LIMIT = 6
MAX_BODY_READ_LIMIT = 20_000
DEFAULT_BODY_READ_LIMIT = 4_000
MIN_OUTPUT_CHARS = 720
MAX_OUTPUT_CHARS = 20_000
DEFAULT_OUTPUT_CHARS = 6_000
MAX_ARTIFACT_CHARS = 2_000_000
ARTIFACT_THRESHOLD_CHARS = 1_200
ARTIFACT_SCAN_LIMIT = 50
MAX_RECEIPTS = 64
MAX_RECEIPT_ENTRIES = 200
RECEIPT_EXCERPT_CHARS = 220
ARGS_MAX_CHARS = 180
MAX_ARG_VALUE_CHARS = 90
MAX_LEDGER_ARTIFACTS = 12
MAX_LEDGER_TARGETS = 12
MAX_LEDGER_FAILURES = 6
MAX_LEDGER_OUTCOMES = 12
MAX_LEDGER_NOTES = 12
FOOTER_RESERVE_CHARS = 220
HEADER_LABEL_CHARS = 32

# ── Tool error codes (CallToolResult.isError) ──────────────────────────────
ERR_INVALID_ARGUMENT = "invalid_argument"
ERR_NOT_FOUND = "not_found"
ERR_SCOPE_DENIED = "scope_denied"
ERR_READ_ONLY = "read_only_token"
ERR_STALE_CURSOR = "stale_cursor"
ERR_INVALID_CURSOR = "invalid_cursor"
ERR_OVERSIZED = "oversized"
ERR_LIMIT_EXCEEDED = "limit_exceeded"
ERR_STORE_CORRUPT = "store_corrupt"
ERR_STORE_UNAVAILABLE = "store_unavailable"
ERR_CONFLICT = "conflict"
ERR_CANCELLED = "cancelled"
ERR_FORBIDDEN = "forbidden"
ERR_INTERNAL = "internal_error"

# ── Read-only/write classification (for scoped read-only tokens) ───────────
WRITE_TOOLS = frozenset({"context_checkpoint", "context_compress", "memory_remember"})
READ_TOOLS = frozenset(TOOL_NAMES) - WRITE_TOOLS

# ── Store role names ────────────────────────────────────────────────────────
ROLE_RW = "rw"
ROLE_RO = "ro"

# ── Server defaults ─────────────────────────────────────────────────────────
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8765
DEFAULT_REQUEST_TIMEOUT_SECONDS = 15.0
DEFAULT_RATE_LIMIT_REQUESTS = 240
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 60.0
MAX_REQUEST_TIMEOUT_SECONDS = 120.0
MIN_REQUEST_TIMEOUT_SECONDS = 0.5
DEFAULT_MAX_CONCURRENCY = 32
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# ── Checkpoint modes ────────────────────────────────────────────────────────
COMPRESSION_MODES = ("receipts", "adaptive")
COMPRESSION_TIERS = ("exact", "L1", "L2")
MEMORY_CATEGORIES = ("preference", "decision", "fact", "event", "transient")
ENTRY_KINDS = ("user", "assistant", "tool", "result", "memory", "system", "note", "chunk")
FAILURE_STATUSES = ("error", "failed", "failure", "denied", "permission denied")

AGENT_PLUGIN_VERSIONS = {
    "1.1.0": {
        "plugin_schema": "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json",
        "mcp_schema": "https://agent-plugins.org/schemas/1.1.0/mcp.schema.json",
        "hooks_schema": "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json",
        "hooks": True,
    },
    "1.0.0": {
        "plugin_schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "mcp_schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "hooks_schema": None,
        "hooks": False,
    },
}
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
