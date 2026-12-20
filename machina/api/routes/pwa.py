"""Minimal installable PWA shell served under ``/pwa/`` (unauthenticated static assets only).

Every conversation, approval, push subscription, and device action goes through
the authenticated ``/api/v1/mobile/*`` facade.  The shell exchanges a one-time
pairing code for a scoped device token; it never embeds an API key.

Integration point for ``feat/web-hosting``: the hosted client owns ``/`` and
can add a service worker for its own scope; this router stays at ``/pwa/`` and
the Web Push API contract (``/api/v1/mobile/push/*``) is shared, so the parent
merge can either keep this shell as a lightweight fallback or mount its own
client at ``/pwa/`` instead.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from machina.pwa import PWA_SCOPE, pwa_asset

router = APIRouter()

_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "manifest-src 'self'; "
    "worker-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
_SECURITY_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}
_MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webmanifest": "application/manifest+json",
}


def _serve(relative: str, *, extra_headers: dict[str, str] | None = None) -> Response:
    data = pwa_asset(relative)
    if data is None:
        raise HTTPException(404, "not found")
    suffix = "." + relative.rsplit(".", 1)[-1].lower() if "." in relative else ""
    media = _MEDIA_TYPES.get(suffix, "application/octet-stream")
    headers = {**_SECURITY_HEADERS, **(extra_headers or {})}
    return Response(content=data, media_type=media, headers=headers)


@router.get("/pwa", include_in_schema=False)
@router.get("/pwa/", include_in_schema=False)
async def pwa_index() -> Response:
    return _serve("index.html")


@router.get("/pwa/manifest.webmanifest", include_in_schema=False)
async def pwa_manifest() -> Response:
    return _serve("manifest.webmanifest")


@router.get("/pwa/sw.js", include_in_schema=False)
async def pwa_service_worker() -> Response:
    return _serve("sw.js", extra_headers={"Service-Worker-Allowed": PWA_SCOPE})


@router.get("/pwa/{asset_path:path}", include_in_schema=False)
async def pwa_static(asset_path: str) -> Response:
    if asset_path not in {
        "app.js",
        "app.css",
        "icon.svg",
        "icon-192.png",
        "icon-512.png",
        "icon-192-maskable.png",
        "icon-512-maskable.png",
    }:
        raise HTTPException(404, "not found")
    return _serve(asset_path)


def integration_snippet() -> str:
    """HTML/JS registration snippet for a future full web client shell."""
    return (
        "<script>if ('serviceWorker' in navigator) "
        "navigator.serviceWorker.register('/pwa/sw.js', {scope: '/pwa/'});</script>"
    )
