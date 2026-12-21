"""Unauthenticated shell for the hosted Machina web client.

Only static, non-secret browser assets are served here (HTML shell, JS/CSS
bundle, icons, manifest, service worker). Every conversation, approval, and
device action goes through the authenticated ``/api/v1/mobile/*`` facade.
The app shell exchanges a one-time pairing code for a scoped device token;
it never embeds an API key or credential in HTML, URLs, or logs.

The shell carries a strict CSP (no inline scripts/styles) and the same
nosniff/referrer protections as the rest of the API surface.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response

from machina.web import static_dir

router = APIRouter()

_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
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
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}
_MEDIA_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
    ".json": "application/json",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


def _static_file(relative: str) -> Path | None:
    root = static_dir().resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _serve_file(path: Path, *, headers: dict[str, str] | None = None) -> FileResponse:
    media = _MEDIA_TYPES.get(path.suffix.lower()) or "application/octet-stream"
    merged = {**_SECURITY_HEADERS, **(headers or {})}
    return FileResponse(path, media_type=media, headers=merged)


_BUILD_MISSING = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Machina web UI not built</title></head>
<body><main><h1>Machina web UI is not built</h1>
<p>The API is running, but this checkout has no bundled web assets. Build them with
<code>npm --prefix web ci &amp;&amp; npm --prefix web run build</code>, or use the API directly.</p>
</main></body></html>"""


@router.get("/", include_in_schema=False)
async def web_index() -> Response:
    index = _static_file("index.html")
    if index is None:
        response: Response = HTMLResponse(_BUILD_MISSING, status_code=503)
        for key, value in _SECURITY_HEADERS.items():
            response.headers[key] = value
        return response
    return _serve_file(index)


@router.get("/assets/{asset_path:path}", include_in_schema=False)
async def web_asset(asset_path: str) -> Response:
    target = _static_file(f"assets/{asset_path}")
    if target is None:
        raise HTTPException(404, "not found")
    return _serve_file(target)


@router.get("/icons/{icon_path:path}", include_in_schema=False)
async def web_icon(icon_path: str) -> Response:
    target = _static_file(f"icons/{icon_path}")
    if target is None:
        raise HTTPException(404, "not found")
    return _serve_file(target)


@router.get("/favicon.svg", include_in_schema=False)
async def web_favicon() -> Response:
    target = _static_file("favicon.svg")
    if target is None:
        raise HTTPException(404, "not found")
    return _serve_file(target)


@router.get("/manifest.webmanifest", include_in_schema=False)
async def web_manifest() -> Response:
    target = _static_file("manifest.webmanifest")
    if target is None:
        raise HTTPException(404, "not found")
    return _serve_file(target)


@router.get("/sw.js", include_in_schema=False)
async def web_service_worker() -> Response:
    target = _static_file("sw.js")
    if target is None:
        raise HTTPException(404, "not found")
    return _serve_file(target, headers={"Service-Worker-Allowed": "/"})
