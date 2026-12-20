"""Portable secret redaction for the standalone Context OS engine.

Self-contained (stdlib only) so the engine can run without importing the full
Machina harness. Context OS redacts before persistence: stored artifacts,
chunks, compression sources, checkpoints, and memories never retain recognized
credential patterns. This is a defense-in-depth aid, not a guarantee that every
unknown or transformed secret is detected.
"""

from __future__ import annotations

import re

__all__ = ["REDACTION_MARKER", "redact_text"]

REDACTION_MARKER = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----[\s\S]{0,20000}?-----END [A-Z0-9 ]{0,32}PRIVATE KEY-----"
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{16,512}"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"sk-(?:proj|svcacct|admin)-[A-Za-z0-9_-]{16,512}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9]{20,512}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,512}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,512}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,512}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{16,512}"), r"\1 [REDACTED_TOKEN]"),
    (
        re.compile(
            r"(?i)\b((?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\s*[=:]\s*)([\"']?)([^\s\"',;]{8,256})\2"
        ),
        r"\1\2[REDACTED_VALUE]\2",
    ),
    (
        re.compile(r"\b[a-z][a-z0-9+.-]{0,15}://[^/\s:@]{1,64}:[^@\s/]{1,128}@"),
        "[REDACTED_URL_CREDENTIALS]@",
    ),
    (re.compile(r"\bhf_[A-Za-z0-9]{20,512}\b"), "[REDACTED_HF_TOKEN]"),
    (re.compile(r"\b(?:sk|rk)_live_[A-Za-z0-9]{16,512}\b"), "[REDACTED_STRIPE_KEY]"),
)

_MARKER_RE = re.compile(r"\[REDACTED[A-Z_]*\]")


def redact_text(text: str) -> str:
    """Return *text* with recognized secret patterns replaced.

    Already-redacted markers are preserved; the function is idempotent.
    Non-string input is coerced with ``str`` except ``None`` -> ``""``.
    """
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    if not text:
        return text
    out = text
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def was_redacted(original: str, redacted: str) -> bool:
    """Return True when redaction changed *original*."""
    return original != redacted
