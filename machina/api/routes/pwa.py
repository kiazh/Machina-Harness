"""Installable PWA shells for the paired mobile and Maki resident surfaces.

Two CSP-strict static shells are served from the narrow mobile facade:

* ``/pwa/`` -- the control-plane mobile shell (sessions, approvals, durable
  turns, push registration) backed by ``machina/mobile_pwa``.
* ``/maki/`` -- Maki's privacy-first resident shell (pairing, status/budget,
  approvals, prompt, receipts, explicit approved-outbox send, voice, push)
  backed by ``machina/api/pwa``.

Both shells are credential-free static assets that talk only to the
authenticated ``/api/v1/mobile/*`` facade. Every conversation, approval, push
subscription, and device action is network-only through that API. The hosted
web client on ``feat/web-hosting`` owns ``/``; these routers stay under their
own scopes so the parent integration can link to or reuse them without path
conflicts, and the Web Push contract is shared.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse, Response

from machina.pwa import PWA_SCOPE, pwa_asset
from machina.resident.platform_support import is_link_like

router = APIRouter()

# ─── /maki/ resident shell ───────────────────────────────────────────────────

MAKI_PWA_DIR = Path(__file__).resolve().parents[1] / "pwa"
# Backwards-compatible names used by the resident PWA tests.
PWA_DIR = MAKI_PWA_DIR

_MAKI_ASSETS: dict[str, str] = {
    "index.html": "text/html; charset=utf-8",
    "app.js": "text/javascript; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
    "sw.js": "text/javascript; charset=utf-8",
    "manifest.webmanifest": "application/manifest+json; charset=utf-8",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "bricolage-grotesque.woff2": "font/woff2",
}
_ASSETS = _MAKI_ASSETS

_MAKI_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; media-src 'none'; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)


def _maki_headers(name: str) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": _MAKI_CSP,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
    }
    if name in ("index.html", "sw.js", "manifest.webmanifest"):
        headers["Cache-Control"] = "no-store"
    else:
        headers["Cache-Control"] = "public, max-age=3600"
    if name == "sw.js":
        headers["Service-Worker-Allowed"] = "/maki/"
    return headers


def _read_maki_asset(name: str) -> bytes:
    media_type = _MAKI_ASSETS.get(name)
    if media_type is None:
        raise HTTPException(404, "asset not found")
    path = PWA_DIR / name
    if is_link_like(path) or not path.is_file():
        raise HTTPException(404, "asset not found")
    try:
        return path.read_bytes()
    except OSError:
        raise HTTPException(404, "asset not found") from None


@router.get("/maki", include_in_schema=False)
async def maki_pwa_redirect() -> RedirectResponse:
    return RedirectResponse(url="/maki/", status_code=307)


@router.get("/maki/")
async def maki_pwa_index() -> Response:
    return Response(
        content=_read_maki_asset("index.html"),
        media_type=_MAKI_ASSETS["index.html"],
        headers=_maki_headers("index.html"),
    )


@router.get("/maki/{asset}", include_in_schema=False)
async def maki_pwa_asset(asset: str) -> Response:
    if asset not in _MAKI_ASSETS or asset == "index.html":
        raise HTTPException(404, "asset not found")
    return Response(
        content=_read_maki_asset(asset),
        media_type=_MAKI_ASSETS[asset],
        headers=_maki_headers(asset),
    )


# ─── /pwa/ mobile shell ──────────────────────────────────────────────────────

_PWA_CSP = (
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
_PWA_SECURITY_HEADERS = {
    "Content-Security-Policy": _PWA_CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}
_PWA_MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webmanifest": "application/manifest+json",
}
_PWA_STATIC_ASSETS = {
    "app.js",
    "app.css",
    "icon.svg",
    "icon-192.png",
    "icon-512.png",
    "icon-192-maskable.png",
    "icon-512-maskable.png",
}


def _serve_pwa(relative: str, *, extra_headers: dict[str, str] | None = None) -> Response:
    data = pwa_asset(relative)
    if data is None:
        raise HTTPException(404, "not found")
    suffix = "." + relative.rsplit(".", 1)[-1].lower() if "." in relative else ""
    media = _PWA_MEDIA_TYPES.get(suffix, "application/octet-stream")
    headers = {**_PWA_SECURITY_HEADERS, **(extra_headers or {})}
    return Response(content=data, media_type=media, headers=headers)


@router.get("/pwa", include_in_schema=False)
@router.get("/pwa/", include_in_schema=False)
async def pwa_index() -> Response:
    return _serve_pwa("index.html")


@router.get("/pwa/manifest.webmanifest", include_in_schema=False)
async def pwa_manifest() -> Response:
    return _serve_pwa("manifest.webmanifest")


@router.get("/pwa/sw.js", include_in_schema=False)
async def pwa_service_worker() -> Response:
    return _serve_pwa("sw.js", extra_headers={"Service-Worker-Allowed": PWA_SCOPE})


@router.get("/pwa/{asset_path:path}", include_in_schema=False)
async def pwa_static(asset_path: str) -> Response:
    if asset_path not in _PWA_STATIC_ASSETS:
        raise HTTPException(404, "not found")
    return _serve_pwa(asset_path)


def integration_snippet() -> str:
    """HTML/JS registration snippet for a future full web client shell."""
    return (
        "<script>if ('serviceWorker' in navigator) "
        "navigator.serviceWorker.register('/pwa/sw.js', {scope: '/pwa/'});</script>"
    )
