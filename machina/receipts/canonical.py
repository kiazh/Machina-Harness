"""Canonical JSON, hashing, bounded redaction, and safe-path helpers.

Work Receipts v0.1 uses a strict, deterministic canonical JSON profile:
UTF-8, object keys sorted by Unicode code point, no insignificant whitespace,
lowercase JSON literals, no NaN/Infinity, and shortest round-trip float
formatting (Python's ``repr`` matches ECMAScript/JCS for the finite values the
receipt schema allows). Hashes are lowercase SHA-256 hex strings (64 chars).

Nothing in this module performs network or model calls.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "work-receipt-v0.1"
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
SHA256_PREFIXED_RE = re.compile(r"^(?:sha256:)?([0-9a-f]{64})$")
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_HASH_FILE_BYTES = 256 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024
MAX_EXCERPT_CHARS = 240
MAX_PATH_CHARS = 4096


class CanonicalError(ValueError):
    """Value cannot be represented as strict canonical JSON."""


def _validate_json_value(value: Any, depth: int = 0) -> None:
    if depth > 64:
        raise CanonicalError("JSON nesting exceeds 64 levels")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int) and not isinstance(value, bool):
        if abs(value) > 2**53 - 1:
            # The schema keeps numeric fields within the IEEE-754 exact range
            # so canonical bytes agree with independent implementations.
            raise CanonicalError("integer exceeds canonical exact range")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalError("non-finite floats are not canonical JSON")
        return
    if isinstance(value, str):
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_json_value(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalError("object keys must be strings")
            _validate_json_value(item, depth + 1)
        return
    raise CanonicalError(f"unsupported JSON value type: {type(value).__name__}")


def canonical_json(value: Any) -> str:
    """Return the strict canonical JSON text for *value*."""
    _validate_json_value(value)
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def pretty_json(value: Any) -> str:
    """Deterministic human-readable JSON (sorted keys, 2-space indent)."""
    _validate_json_value(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(str(text).encode("utf-8", errors="replace"))


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical_bytes(value))


def sha256_file(path: str | os.PathLike[str], *, max_bytes: int = MAX_HASH_FILE_BYTES) -> str:
    """Stream-hash a regular file without following symlinks; bounded by size."""
    target = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags)
    try:
        info = os.fstat(fd)
        import stat as _stat

        if not _stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        if info.st_size > max_bytes:
            raise ValueError(f"file exceeds hash size bound ({max_bytes} bytes)")
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def sha256_file_or_none(path: str | os.PathLike[str]) -> tuple[str | None, int | None]:
    """Return (sha256, byte_size) for a regular bounded file, else (None, None)."""
    try:
        target = Path(path)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(target, flags)
    except OSError:
        return None, None
    try:
        info = os.fstat(fd)
        import stat as _stat

        if not _stat.S_ISREG(info.st_mode) or info.st_size > MAX_HASH_FILE_BYTES:
            return None, None
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, HASH_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
        return digest.hexdigest(), total
    finally:
        os.close(fd)


def normalize_hash(value: Any) -> str | None:
    """Return bare lowercase 64-hex for a hash-shaped value, else None."""
    if not isinstance(value, str):
        return None
    match = SHA256_PREFIXED_RE.fullmatch(value.strip())
    return match.group(1) if match else None


def is_hash(value: Any) -> bool:
    return normalize_hash(value) is not None


# ─── redaction / minimization ───────────────────────────────────────────────

_SECRET_PATTERNS = (
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S
    ),
    re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret|password|passwd|pwd)\b\s*[:=]\s*['\"]?[A-Za-z0-9_./+=:@-]{6,}"
    ),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", re.S),
)
_URL_USERINFO_RE = re.compile(
    r"(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<user>[^/@\s:]+):(?P<pw>[^/@\s]+)@", re.I
)
_BEARER_HEADER_RE = re.compile(r"(?i)(authorization\s*:\s*)(?:bearer|basic|token)\s+\S+")
_REDACTED = "[REDACTED]"


def redact_text(value: Any, *, limit: int = MAX_EXCERPT_CHARS) -> str:
    """Redact secret-looking material, then bound to *limit* chars.

    Uses the project's secret redactor when available and fails closed to a
    marker if that optional import breaks. Never raises on string-like input.
    """
    text = "" if value is None else str(value)
    if not text:
        return ""
    try:
        from machina.memory.redaction import redact_secrets  # type: ignore

        result = redact_secrets(text)
        if getattr(result, "text", None) is not None:
            text = str(result.text)
        elif isinstance(result, str):
            text = result
    except Exception:
        # Fail closed: never emit unredacted text because the shared redactor
        # could not be imported or crashed.
        text = "[redaction unavailable]"
    text = _URL_USERINFO_RE.sub(lambda m: f"{m.group('scheme')}[REDACTED]@", text)
    text = _BEARER_HEADER_RE.sub(lambda m: f"{m.group(1)}[REDACTED]", text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(_REDACTED, text)
    text = text.replace("\x00", "")
    if limit > 0 and len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text


def redact_value(value: Any, *, limit: int = MAX_EXCERPT_CHARS) -> Any:
    """Recursively redact string leaves with bounded output structure."""
    if isinstance(value, str):
        return redact_text(value, limit=limit)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 200:
                break
            out[str(key)] = redact_value(item, limit=limit)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_value(item, limit=limit) for item in list(value)[:200]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_text(value, limit=limit)


def safe_relative_path(raw: Any) -> str | None:
    """Normalize a repository-relative path, rejecting traversal/absolute NUL."""
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH_CHARS:
        return None
    if "\x00" in raw or "\\" in raw:
        return None
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def resolve_inside(root: Path, relative: str) -> Path | None:
    """Resolve *relative* under *root* without escaping via symlinks.

    Every existing component is checked with ``lstat``: a symlink anywhere on
    the path is rejected (verification must not follow repo symlinks outside
    the workspace or hash a target the receipt never named).
    """
    normalized = safe_relative_path(relative)
    if normalized is None:
        return None
    try:
        base = root.resolve()
        current = base
        for part in normalized.split("/"):
            current = current / part
            if current.is_symlink():
                return None
        resolved = current.resolve()
        if not resolved.is_relative_to(base):
            return None
        return resolved
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class RedactionPolicy:
    mode: str = "minimized"  # minimized | raw_opt_in
    raw_content_included: bool = False
    include_evidence: bool = False
    max_excerpt_chars: int = MAX_EXCERPT_CHARS

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "raw_content_included": self.raw_content_included,
            "limits": (
                "Receipts contain hashes, counts, and redacted bounded summaries by default; "
                "raw prompts, raw tool output, and raw diffs are excluded unless explicitly "
                "opted in. Secret scanning is best-effort and cannot prove absence of secrets."
            ),
        }


LIMITS_DISCLOSED_BASE = (
    "Process evidence only: a Work Receipt attests what this harness observed during the turn; "
    "it does not prove the code is correct, secure, or complete.",
    "The receipt cannot attest model reasoning or unobserved side effects performed by opaque "
    "child processes, network peers, or code outside captured actions.",
    "Checks prove only that the named commands exited with the recorded status under the recorded "
    "environment at that time; untested paths remain unverified and flaky tests can mislead.",
    "Redaction and data minimization are best-effort; raw content is excluded by default, and "
    "absence of secret-looking strings is not guaranteed.",
    "Cancellation-resistant effects and external side effects may have unknown outcomes even when "
    "the harness recorded a terminal status.",
)
