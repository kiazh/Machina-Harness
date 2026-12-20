"""Minimal installable PWA shell integration point for the mobile facade.

This module is deliberately additive: it serves the shell under ``/pwa/`` so
the hosted web client on ``feat/web-hosting`` (which owns ``/`` and
``machina/web/static``) can link to ``/pwa/`` or reuse the push/service-worker
contract without path conflicts.  When the full web client merges, it can
serve this shell's ``sw.js`` semantics through its own service worker; the
API endpoints (``/api/v1/mobile/push/*``, ``/api/v1/mobile/sessions/*``) and
the ``window.pushManager`` subscription payload shape stay unchanged.

The shell is static, carries a strict CSP (no inline script/style), embeds no
credentials, and its service worker caches only shell assets under ``/pwa/``;
API responses, transcripts, and approvals are always network-only.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["PWA_SCOPE", "STATIC_DIR", "pwa_asset", "pwa_asset_path"]

PWA_SCOPE = "/pwa/"
STATIC_DIR = Path(__file__).resolve().parent / "mobile_pwa"


def pwa_asset_path(relative: str) -> Path | None:
    """Resolve one shell asset by containment inside ``STATIC_DIR``."""
    if not isinstance(relative, str) or "\x00" in relative:
        return None
    cleaned = relative.strip().lstrip("/")
    if not cleaned or ".." in Path(cleaned).parts:
        return None
    root = STATIC_DIR.resolve()
    candidate = (root / cleaned).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    if candidate.is_symlink() or not candidate.is_file():
        return None
    return candidate


def pwa_asset(relative: str) -> bytes | None:
    path = pwa_asset_path(relative)
    if path is None:
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None
