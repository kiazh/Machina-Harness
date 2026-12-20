"""Pure channel authorization, pairing, and limit policies.

These functions are deterministic and side-effect free: the channel service,
CLI/RPC validation, conformance fixtures, and the Lean ``PrivateResident``
model all share the same rules.

Scopes are capability-separated, not cumulative privilege levels:
- ``read``    -> status, receipt list, help
- ``prompt``  -> send a prompt to Maki (never approves anything)
- ``approve`` -> list/approve/deny exact pending approvals (never prompts)

No channel scope combination can ever create/revoke grants, change budgets or
widen scopes, kill the resident, touch the vault, or manage channels/pairings;
those are operator-only surfaces. Pairing codes are single-use, channel-bound,
sender-bound, expiring and revocable. Every action is bounded by message size,
rate limits, replay/idempotency, resident budget envelopes, and receipts.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

CHANNEL_KINDS = ("email", "slack", "telegram", "webhook")
CHANNEL_TRANSPORTS: dict[str, tuple[str, ...]] = {
    "email": ("local", "smtp"),
    "slack": ("local", "slack_api"),
    "telegram": ("local", "telegram_api"),
    "webhook": ("local", "https"),
}
DEFAULT_CHANNEL_TRANSPORT = "local"
PRODUCTION_TRANSPORTS = frozenset({"smtp", "slack_api", "telegram_api", "https"})
TRANSPORT_OPTION_KEYS = frozenset(
    {
        "transport",
        "smtpHost",
        "smtpPort",
        "smtpTls",
        "url",
        "transportTimeoutSeconds",
        "spoolDir",
    }
)
TRANSPORT_CREDENTIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "smtp": ("username", "password"),
    "slack_api": ("botToken",),
    "telegram_api": ("botToken",),
    "https": ("signingSecret",),
}
SMTP_TLS_MODES = ("starttls", "ssl")
DEFAULT_TRANSPORT_TIMEOUT_SECONDS = 15
MAX_TRANSPORT_TIMEOUT_SECONDS = 60
MAX_WEBHOOK_URL_CHARS = 2_048
_BLOCKED_WEBHOOK_HOSTS = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
        "metadata.azure.internal",
        "instance-data",
        "169.254.169.254",
    }
)
_SMTP_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")
_SLACK_BOT_TOKEN_RE = re.compile(r"^xoxb-[A-Za-z0-9-]{16,508}$")
_TELEGRAM_BOT_TOKEN_RE = re.compile(r"^[0-9]{3,20}:[A-Za-z0-9_-]{20,128}$")
CHANNEL_SCOPES = ("read", "prompt", "approve")
READ_ACTIONS = frozenset({"status", "receipts", "help"})
PROMPT_ACTIONS = frozenset({"prompt"})
APPROVE_ACTIONS = frozenset({"approve", "deny", "approvals"})
OPERATOR_ONLY_ACTIONS = frozenset(
    {
        "grant",
        "grant_create",
        "grant_revoke",
        "budget_set",
        "budget_expand",
        "widen_scope",
        "scope_expand",
        "self_grant",
        "kill",
        "vault_export",
        "vault_delete",
        "vault_rotate",
        "vault_retention",
        "channel_create",
        "channel_revoke",
        "pairing_create",
        "pairing_revoke",
        "sender_revoke",
        "profile_set",
        "setup",
        "desktop_claim",
        "kill_switch",
    }
)
ALL_CHANNEL_ACTIONS = READ_ACTIONS | PROMPT_ACTIONS | APPROVE_ACTIONS | OPERATOR_ONLY_ACTIONS

PAIRING_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_PAIRING_RE = re.compile(r"^MPAIR(?:-[A-Z2-9]{4}){3}$")
SENDER_RE = re.compile(r"^[A-Za-z0-9._+@:/\-]{1,254}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,63}$")
MIN_PAIRING_TTL_MINUTES = 1
MAX_PAIRING_TTL_MINUTES = 1_440
MAX_MESSAGE_BYTES = 65_536
MIN_MESSAGE_BYTES = 1
MAX_ATTACHMENT_BYTES_CAP = 8 * 1024 * 1024
MAX_RATE_LIMIT_PER_MINUTE = 600
MIN_RATE_LIMIT_PER_MINUTE = 1
MAX_COOLDOWN_SECONDS = 86_400

_SENSITIVE_CONFIG_KEY_RE = re.compile(
    r"(?:token|secret|password|passwd|passphrase|credential|api_?key|private_?key|"
    r"access_?key|cookie|authorization|bearer|webhook_?secret|signing_?key)",
    re.IGNORECASE,
)


# ─── Scope authorization ────────────────────────────────────────────────────


def normalize_scopes(scopes: Any) -> list[str]:
    """Validate and canonicalize channel scopes. Raises ValueError when invalid."""
    if isinstance(scopes, str):
        raw = [part.strip().lower() for part in scopes.split(",") if part.strip()]
    elif isinstance(scopes, (list, tuple, set, frozenset)):
        raw = [str(part).strip().lower() for part in scopes if str(part).strip()]
    else:
        raise ValueError("scopes must be a list or comma-separated string")
    if not raw:
        raise ValueError("at least one channel scope is required")
    unknown = sorted(set(raw) - set(CHANNEL_SCOPES))
    if unknown:
        raise ValueError(f"unsupported channel scope(s): {', '.join(unknown)}")
    return [scope for scope in CHANNEL_SCOPES if scope in set(raw)]


def channel_action_allowed(scopes: Any, action: str) -> tuple[bool, str]:
    """Return (allowed, reason) for a normalized channel action.

    Reasons:
    - ``operator_only_action`` for any operator-only/unknown privileged action
    - ``scope_read_required`` / ``scope_prompt_required`` / ``scope_approve_required``
    - ``unknown_action``
    - ``ok``
    """
    try:
        clean = set(normalize_scopes(scopes))
    except ValueError:
        clean = set()
    name = str(action or "").strip().lower()
    if name in OPERATOR_ONLY_ACTIONS or name not in ALL_CHANNEL_ACTIONS:
        if name in OPERATOR_ONLY_ACTIONS:
            return False, "operator_only_action"
        return False, "unknown_action"
    if name in READ_ACTIONS:
        return (True, "ok") if "read" in clean else (False, "scope_read_required")
    if name in PROMPT_ACTIONS:
        return (True, "ok") if "prompt" in clean else (False, "scope_prompt_required")
    if name in APPROVE_ACTIONS:
        return (True, "ok") if "approve" in clean else (False, "scope_approve_required")
    return False, "unknown_action"


def read_only(scopes: Any) -> bool:
    """True when a sender holds no write-capable scope."""
    try:
        clean = set(normalize_scopes(scopes))
    except ValueError:
        return True
    return not (clean & {"prompt", "approve"})


def parse_command(text: str) -> dict[str, Any]:
    """Map an inbound message body to a channel action + arguments.

    Plain text (or ``/prompt ...``) is a prompt request. Slash commands map to
    explicit actions; anything that resembles an operator surface maps to an
    operator-only action so it is denied (never silently treated as a prompt).
    """
    raw = (text or "").strip()
    if not raw:
        return {"action": "prompt", "text": "", "error": "empty_message"}
    if not raw.startswith("/"):
        return {"action": "prompt", "text": raw}
    parts = raw.split(None, 2)
    command = parts[0][1:].lower()
    rest = raw[len(parts[0]) :].strip()
    args = rest.split()
    if command == "prompt":
        return {"action": "prompt", "text": rest}
    if command == "status":
        return {"action": "status"}
    if command == "help":
        return {"action": "help"}
    if command == "receipts":
        limit = 5
        if args:
            if not args[0].isdigit() or not 1 <= int(args[0]) <= 20:
                return {"action": "receipts", "error": "invalid_limit"}
            limit = int(args[0])
        return {"action": "receipts", "limit": limit}
    if command in ("approvals", "pending"):
        return {"action": "approvals"}
    if command in ("approve", "deny"):
        if not args:
            return {"action": command, "error": "missing_request_id"}
        if len(args) > 2:
            return {"action": command, "error": "unexpected_arguments"}
        request_id = args[0]
        if len(request_id) > 64 or not re.fullmatch(r"[A-Za-z0-9_\-]+", request_id):
            return {"action": command, "error": "invalid_request_id"}
        digest = args[1] if len(args) > 1 else ""
        if digest and not re.fullmatch(r"[A-Za-z0-9_\-]{1,128}", digest):
            return {"action": command, "error": "invalid_digest"}
        return {"action": command, "requestId": request_id, "digest": digest}
    if command in OPERATOR_ONLY_ACTIONS or command in {
        "grant",
        "budget",
        "kill",
        "vault",
        "channel",
        "channels",
        "pair",
        "pairing",
        "sender",
        "senders",
        "profile",
        "setup",
        "desktop",
        "self",
    }:
        return {"action": "operator_only", "requested": command[:40]}
    return {"action": "operator_only", "requested": "unsupported_command"}


# ─── Pairing / senders / identity ───────────────────────────────────────────


def normalize_sender(sender: Any, kind: str = "webhook") -> str:
    if not isinstance(sender, str):
        raise ValueError("sender must be a string")
    value = sender.strip()
    if kind == "email":
        value = value.lower()
    if not value or len(value) > 254 or not SENDER_RE.fullmatch(value):
        raise ValueError("sender identity is malformed")
    if kind == "email" and not EMAIL_RE.fullmatch(value):
        raise ValueError("email sender must be a valid address")
    return value


def sender_ok(sender: Any, kind: str = "webhook") -> bool:
    try:
        normalize_sender(sender, kind)
        return True
    except ValueError:
        return False


def generate_pairing_code() -> str:
    chunks = ["".join(secrets.choice(PAIRING_CODE_ALPHABET) for _ in range(4)) for _ in range(3)]
    return "MPAIR-" + "-".join(chunks)


def normalize_pairing_code(code: Any) -> str:
    if not isinstance(code, str):
        raise ValueError("pairing code must be a string")
    value = re.sub(r"\s+", "", code).upper()
    if not _PAIRING_RE.fullmatch(value):
        raise ValueError("pairing code format is invalid")
    return value


def pairing_code_valid(code: Any) -> bool:
    try:
        normalize_pairing_code(code)
        return True
    except ValueError:
        return False


def hash_pairing_code(code: str) -> str:
    normalized = normalize_pairing_code(code)
    return hashlib.sha256(f"maki-channel-pairing:{normalized}".encode()).hexdigest()


def pairing_redeem_denial(
    pairing: dict[str, Any] | None,
    *,
    channel_active: bool,
    sender: str,
    now: float,
    used_count: int | None = None,
) -> str:
    """Return ``"ok"`` or a deterministic denial reason for redeeming a code.

    Order: unknown -> channel -> revoked -> expired -> exhausted -> sender.
    """
    if pairing is None:
        return "unknown_code"
    if not channel_active:
        return "channel_inactive"
    if pairing.get("revoked"):
        return "code_revoked"
    expires = pairing.get("expires_at")
    if isinstance(expires, (int, float)) and float(expires) <= now:
        return "code_expired"
    uses = int(pairing.get("uses") or 0)
    if used_count is not None:
        uses = max(uses, int(used_count))
    max_uses = int(pairing.get("max_uses") or 1)
    if uses >= max_uses or pairing.get("used"):
        return "code_already_used"
    if str(pairing.get("sender") or "") != str(sender or ""):
        return "sender_mismatch"
    return "ok"


def sender_active(sender_row: dict[str, Any] | None) -> bool:
    return (
        bool(sender_row)
        and sender_row.get("status") == "active"
        and not sender_row.get("revoked_at")
    )


def sender_allowlisted(
    sender: str, *, sender_row: dict[str, Any] | None, allowed: list[str] | None
) -> bool:
    if not sender_active(sender_row):
        return False
    if allowed and sender not in allowed:
        return False
    return True


def validate_pairing_ttl(ttl_minutes: Any) -> int:
    if (
        type(ttl_minutes) is not int
        or not MIN_PAIRING_TTL_MINUTES <= ttl_minutes <= MAX_PAIRING_TTL_MINUTES
    ):
        raise ValueError(
            f"ttlMinutes must be an integer in {MIN_PAIRING_TTL_MINUTES}..{MAX_PAIRING_TTL_MINUTES}"
        )
    return ttl_minutes


# ─── Size, rate, and human approval rules ───────────────────────────────────


def message_size_ok(
    *,
    body_bytes: int,
    text_bytes: int,
    max_message_bytes: int,
    attachment_bytes: int = 0,
    max_attachment_bytes: int = 0,
) -> tuple[bool, str]:
    if body_bytes > max_message_bytes or text_bytes > max_message_bytes:
        return False, "message_too_large"
    if attachment_bytes > max_attachment_bytes:
        return False, "attachment_too_large"
    return True, "ok"


def rate_limit_ok(recent_count: int, limit_per_minute: int) -> bool:
    """``recent_count`` includes the current message; allow up to the limit."""
    return recent_count <= limit_per_minute


def human_approval_principal_ok(principal: str, *, channel_id: str | None = None) -> bool:
    """Only humans resolve channel approvals: operator surfaces or paired channel identities."""
    value = str(principal or "").strip()
    if not value or len(value) > 200:
        return False
    lowered = value.lower()
    if lowered in {"resident", "assistant", "model", "agent", "system", "maki"}:
        return False
    if lowered.startswith(("agent", "resident:", "policy:", "model:", "system:", "auto")):
        return False
    if lowered.startswith("channel:"):
        if channel_id is not None and not value.startswith(f"channel:{channel_id}:"):
            return False
        return len(value.split(":", 2)) == 3 and bool(value.split(":", 2)[2])
    if lowered.startswith("device:"):
        return len(value) > len("device:") and len(value) <= 200
    return lowered in {"tui", "http", "notch", "operator", "cli"}


def outbound_send_authorized(
    *,
    approval_status: str,
    approval_digest_matches: bool,
    principal: str,
    channel_id: str | None = None,
    claimed: bool = False,
) -> tuple[bool, str]:
    """Irreversible sends require an explicit human approval for this exact action."""
    if approval_status in ("denied", "cancelled", "expired"):
        return False, f"approval_{approval_status}"
    if not human_approval_principal_ok(principal, channel_id=channel_id):
        return False, "human_approval_required"
    if approval_status != "approved" and not (claimed and approval_status == "claimed"):
        return False, "approval_not_approved"
    if not approval_digest_matches:
        return False, "approval_digest_mismatch"
    return True, "ok"


def validate_channel_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("channel name must be a string")
    value = name.strip()
    if not NAME_RE.fullmatch(value):
        raise ValueError("channel name must be 1..64 printable characters")
    return value


def validate_channel_limits(
    *,
    rate_limit_per_minute: Any = 20,
    max_message_bytes: Any = 4096,
    max_attachment_bytes: Any = 0,
    cooldown_seconds: Any = 0,
) -> dict[str, int]:
    checks = (
        (
            "rateLimitPerMinute",
            rate_limit_per_minute,
            MIN_RATE_LIMIT_PER_MINUTE,
            MAX_RATE_LIMIT_PER_MINUTE,
        ),
        ("maxMessageBytes", max_message_bytes, MIN_MESSAGE_BYTES, MAX_MESSAGE_BYTES),
        ("maxAttachmentBytes", max_attachment_bytes, 0, MAX_ATTACHMENT_BYTES_CAP),
        ("cooldownSeconds", cooldown_seconds, 0, MAX_COOLDOWN_SECONDS),
    )
    out: dict[str, int] = {}
    for name, value, minimum, maximum in checks:
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
        out[name] = value
    return out


def validate_channel_config(kind: str, config: Any) -> dict[str, Any]:
    """Validate non-secret channel config. Rejects any secret-looking key.

    Only display/transport addressing belongs in the database row; channel
    shared secrets live exclusively in the encrypted vault and are referenced
    by an opaque ``secretRef``. Operators must never place tokens, passwords,
    cookies, or API keys here.
    """
    if kind not in CHANNEL_KINDS:
        raise ValueError("channel kind must be email|slack|telegram|webhook")
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("channel config must be an object")
    clean: dict[str, Any] = {}
    for raw_key, value in config.items():
        if not isinstance(raw_key, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", raw_key):
            raise ValueError("channel config key is malformed")
        if raw_key in ("secretRef", "transportRef"):
            raise ValueError(f"{raw_key} is assigned by the vault; do not set it in config")
        if _SENSITIVE_CONFIG_KEY_RE.search(raw_key):
            raise ValueError(
                f"channel config must not contain secret material ({raw_key}); secrets stay in the encrypted vault"
            )
        if not isinstance(value, (str, int, float, bool, list, dict)) or value is None:
            raise ValueError("channel config values must be JSON scalars/objects")
        if isinstance(value, str):
            if len(value) > 512:
                raise ValueError("channel config strings are bounded to 512 characters")
            if any(ord(ch) < 32 for ch in value):
                raise ValueError("channel config must not contain control characters")
        clean[raw_key] = value
    # Transport mode is explicit per channel. Default remains local spool; any
    # transport option key without an explicit transport setting is rejected so
    # a half-configured production transport can never be silently ignored.
    option_keys = {key for key in clean if key in TRANSPORT_OPTION_KEYS and key != "transport"}
    if "transport" in clean:
        mode = normalize_transport(kind, clean["transport"])
        validated = validate_transport_options(kind, mode, clean)
        cleaned_config = {k: v for k, v in clean.items() if k not in TRANSPORT_OPTION_KEYS}
        clean = {**cleaned_config, **validated}
    elif option_keys:
        raise ValueError("transport options require an explicit transport setting")
    if kind == "email":
        address = str(clean.get("address") or "").strip().lower()
        if not address or len(address) > 254 or not EMAIL_RE.fullmatch(address):
            raise ValueError("email channel requires a valid address")
        clean["address"] = address
        depth = clean.get("mailbox", "INBOX")
        if not isinstance(depth, str) or len(depth) > 64 or any(ord(ch) < 32 for ch in depth):
            raise ValueError("email mailbox must be a short printable string")
        clean["mailbox"] = depth
        folders = clean.get("folders")
        if folders is not None:
            if not isinstance(folders, list) or not all(
                isinstance(item, str) and 0 < len(item) <= 64 for item in folders
            ):
                raise ValueError("email folders must be a bounded list of strings")
        allowed = clean.get("allowedSenders")
        if allowed is not None:
            if not isinstance(allowed, list) or len(allowed) > 200:
                raise ValueError("allowedSenders must be a bounded list")
            clean["allowedSenders"] = [
                normalize_sender(item, "email") for item in allowed if sender_ok(item, "email")
            ]
            if len(clean["allowedSenders"]) != len(allowed):
                raise ValueError("allowedSenders contains an invalid email address")
    elif kind == "slack":
        workspace = clean.get("workspace")
        if workspace is not None:
            if not isinstance(workspace, str) or not 1 <= len(workspace) <= 64:
                raise ValueError("slack workspace must be 1..64 characters")
        allow = clean.get("allowedSenders")
        if allow is not None:
            if not isinstance(allow, list) or len(allow) > 200:
                raise ValueError("allowedSenders must be a bounded list")
            clean["allowedSenders"] = [normalize_sender(item, "slack") for item in allow]
        if clean.get("signingSecret") is not None:
            raise ValueError("slack signing secret belongs in the encrypted vault")
    elif kind == "telegram":
        username = clean.get("botUsername")
        if username is not None:
            if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{3,32}", username):
                raise ValueError("telegram botUsername is invalid")
        allow = clean.get("allowedSenders")
        if allow is not None:
            if not isinstance(allow, list) or len(allow) > 200:
                raise ValueError("allowedSenders must be a bounded list")
            clean["allowedSenders"] = [normalize_sender(item, "telegram") for item in allow]
    else:
        allow = clean.get("allowedSenders")
        if allow is not None:
            if not isinstance(allow, list) or len(allow) > 200:
                raise ValueError("allowedSenders must be a bounded list")
            clean["allowedSenders"] = [normalize_sender(item, "webhook") for item in allow]
    clean.pop("secret", None)
    return clean


def allowed_senders_from_config(config: dict[str, Any]) -> list[str]:
    raw = config.get("allowedSenders") if isinstance(config, dict) else None
    return [str(item) for item in raw] if isinstance(raw, list) else []


def public_channel_config(config: dict[str, Any]) -> dict[str, Any]:
    """Config safe to show/list: never exposes secret material or vault refs."""
    if not isinstance(config, dict):
        return {}
    safe = {
        key: value
        for key, value in config.items()
        if key not in {"secretRef", "transportRef", "secret", "token"}
        and not _SENSITIVE_CONFIG_KEY_RE.search(str(key))
    }
    return safe


# ─── Production transport configuration and credentials (pure validation) ───


def normalize_transport(kind: str, transport: Any) -> str:
    """Validate the explicit per-channel transport mode for a channel kind."""
    if kind not in CHANNEL_TRANSPORTS:
        raise ValueError("channel kind must be email|slack|telegram|webhook")
    if not isinstance(transport, str):
        raise ValueError("transport must be a string")
    mode = transport.strip().lower()
    if mode not in CHANNEL_TRANSPORTS[kind]:
        allowed = "|".join(CHANNEL_TRANSPORTS[kind])
        raise ValueError(f"transport for {kind} must be {allowed}")
    return mode


def transport_requires_credentials(transport: str) -> bool:
    return transport in PRODUCTION_TRANSPORTS


def webhook_url_denial(url: Any) -> str:
    """Deterministic HTTPS webhook URL policy (literal target blocking).

    Returns ``"ok"`` or a stable reason. Runtime transports additionally
    resolve DNS and reject any non-global address before connecting.
    """
    if not isinstance(url, str) or not 1 <= len(url) <= MAX_WEBHOOK_URL_CHARS:
        return "invalid_url"
    if any(ord(ch) <= 32 or ord(ch) == 127 or ch == "\\" for ch in url):
        return "invalid_url"
    try:
        parsed = urlsplit(url)
    except ValueError:
        return "invalid_url"
    if parsed.scheme.lower() != "https":
        return "https_required"
    if parsed.username is not None or parsed.password is not None:
        return "credentials_not_allowed"
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return "host_missing"
    try:
        port = parsed.port
    except ValueError:
        return "port_invalid"
    if port == 0:
        return "port_invalid"
    if host in _BLOCKED_WEBHOOK_HOSTS or host.endswith((".localhost", ".local")):
        return "blocked_host"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        return "blocked_host"
    return "ok"


def validate_transport_options(kind: str, transport: Any, options: Any) -> dict[str, Any]:
    """Validate non-secret transport settings and return a normalized copy.

    ``options`` may be a full channel config; only transport option keys are
    inspected so callers can pass merged config safely. Secret-looking keys and
    vault references are always rejected here.
    """
    mode = normalize_transport(kind, transport)
    if not isinstance(options, dict):
        raise ValueError("transport options must be an object")
    for raw_key in options:
        key = str(raw_key)
        if key == "transportRef":
            raise ValueError("transportRef is assigned by the vault; do not set it in config")
        if _SENSITIVE_CONFIG_KEY_RE.search(key):
            raise ValueError(
                "transport config must not contain secret material; credentials stay in the encrypted vault"
            )
    present = {key for key in options if key in TRANSPORT_OPTION_KEYS and key != "transport"}
    if "spoolDir" in present and mode != "local":
        raise ValueError("spoolDir is only valid for the local transport")
    if any(key in present for key in ("smtpHost", "smtpPort", "smtpTls")) and mode != "smtp":
        raise ValueError("SMTP options require transport=smtp")
    if "url" in present and mode != "https":
        raise ValueError("url is only valid for transport=https on a webhook channel")
    timeout = options.get("transportTimeoutSeconds", DEFAULT_TRANSPORT_TIMEOUT_SECONDS)
    if type(timeout) is not int or not 1 <= timeout <= MAX_TRANSPORT_TIMEOUT_SECONDS:
        raise ValueError(
            f"transportTimeoutSeconds must be an integer in 1..{MAX_TRANSPORT_TIMEOUT_SECONDS}"
        )
    clean: dict[str, Any] = {"transport": mode, "transportTimeoutSeconds": timeout}
    if mode == "local":
        if "spoolDir" in present:
            spool = options.get("spoolDir")
            if (
                not isinstance(spool, str)
                or not 1 <= len(spool) <= 512
                or any(ord(ch) < 32 for ch in spool)
            ):
                raise ValueError("spoolDir must be a bounded printable path string")
            clean["spoolDir"] = spool
    elif mode == "smtp":
        host = options.get("smtpHost")
        if (
            not isinstance(host, str)
            or len(host) > 253
            or not _SMTP_HOST_RE.fullmatch(host.strip())
        ):
            raise ValueError("smtpHost must be a valid hostname or IP address")
        host = host.strip()
        tls_mode = options.get("smtpTls", "starttls")
        if not isinstance(tls_mode, str) or tls_mode.strip().lower() not in SMTP_TLS_MODES:
            raise ValueError("smtpTls must be starttls|ssl (plaintext SMTP is not allowed)")
        tls_mode = tls_mode.strip().lower()
        default_port = 465 if tls_mode == "ssl" else 587
        port = options.get("smtpPort", default_port)
        if type(port) is not int or not 1 <= port <= 65_535:
            raise ValueError("smtpPort must be an integer in 1..65535")
        clean.update({"smtpHost": host, "smtpPort": port, "smtpTls": tls_mode})
    elif mode == "https":
        url = options.get("url")
        reason = webhook_url_denial(url)
        if reason != "ok":
            raise ValueError(f"webhook url rejected: {reason}")
        clean["url"] = str(url).strip()
    # slack_api and telegram_api use fixed provider HTTPS endpoints; only the
    # timeout is configurable because runtime credentials supply the bot token.
    return clean


def validate_transport_credentials(transport: Any, credentials: Any) -> dict[str, str]:
    """Validate transport credentials before they are sealed in the vault."""
    mode = str(transport or "").strip().lower()
    if mode not in PRODUCTION_TRANSPORTS:
        if credentials in (None, {}):
            return {}
        raise ValueError("local transport does not use credentials")
    if not isinstance(credentials, dict):
        raise ValueError("transport credentials must be an object")
    expected = TRANSPORT_CREDENTIAL_FIELDS[mode]
    unknown = sorted(set(credentials) - set(expected))
    if unknown:
        raise ValueError(f"unexpected credential field(s): {', '.join(str(k) for k in unknown)}")
    missing = [
        key
        for key in expected
        if not isinstance(credentials.get(key), str) or not credentials.get(key)
    ]
    if missing:
        raise ValueError(f"missing or invalid credential field(s): {', '.join(missing)}")

    def _printable(
        value: str, *, field: str, minimum: int, maximum: int, allow_space: bool = False
    ) -> str:
        if not minimum <= len(value) <= maximum:
            raise ValueError(f"{field} length must be {minimum}..{maximum}")
        for ch in value:
            code = ord(ch)
            if code < 32 or code == 127 or (not allow_space and ch.isspace()):
                raise ValueError(f"{field} contains forbidden characters")
        return value

    clean: dict[str, str] = {}
    if mode == "smtp":
        clean["username"] = _printable(
            credentials["username"], field="username", minimum=1, maximum=254
        )
        clean["password"] = _printable(
            credentials["password"], field="password", minimum=1, maximum=512, allow_space=True
        )
    elif mode == "slack_api":
        token = _printable(credentials["botToken"], field="botToken", minimum=20, maximum=512)
        if not _SLACK_BOT_TOKEN_RE.fullmatch(token):
            raise ValueError("botToken must be a Slack xoxb- bot token")
        clean["botToken"] = token
    elif mode == "telegram_api":
        token = _printable(credentials["botToken"], field="botToken", minimum=24, maximum=160)
        if not _TELEGRAM_BOT_TOKEN_RE.fullmatch(token):
            raise ValueError("botToken must be a Telegram bot token (<id>:<secret>)")
        clean["botToken"] = token
    else:  # https webhook
        clean["signingSecret"] = _printable(
            credentials["signingSecret"],
            field="signingSecret",
            minimum=16,
            maximum=256,
            allow_space=True,
        )
    return clean


def sign_webhook_request(secret: str, timestamp: str | int, body: bytes) -> str:
    """HMAC-SHA256 over ``<timestamp>.<body>`` for outbound HTTPS webhooks."""
    if isinstance(timestamp, bool) or not isinstance(timestamp, (str, int)):
        raise ValueError("timestamp must be a string or integer")
    stamp = str(timestamp)
    if not stamp or len(stamp) > 32 or any(ord(ch) < 33 or ord(ch) > 126 for ch in stamp):
        raise ValueError("timestamp must be short ASCII text")
    return sign_payload(secret, stamp.encode("ascii") + b"." + bytes(body))


def sign_payload(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    if not isinstance(secret, str) or not secret or not isinstance(signature, str):
        return False
    value = signature.strip()
    if value.lower().startswith("sha256="):
        value = value[7:]
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    try:
        return hmac.compare_digest(expected, value.strip().lower())
    except (TypeError, ValueError):
        return False


def recipient_ok(kind: str, recipient: Any) -> bool:
    if not isinstance(recipient, str):
        return False
    value = recipient.strip()
    if not value or len(value) > 254 or any(ord(ch) < 32 for ch in value):
        return False
    if kind == "email":
        return bool(EMAIL_RE.fullmatch(value.lower()))
    if kind == "telegram":
        return bool(re.fullmatch(r"-?[0-9]{1,20}|@[A-Za-z0-9_]{3,32}", value))
    if kind == "slack":
        return bool(re.fullmatch(r"[A-Za-z0-9#@._\-]{1,80}", value))
    return bool(re.fullmatch(r"[A-Za-z0-9._+/:@\-]{1,254}", value))
