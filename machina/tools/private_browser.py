"""Machina's private browser: an isolated Chromium profile for web work.

This is the default browser backend behind the single ``computer`` tool. It
uses Playwright with a dedicated user-data directory, so it never touches the
operator's Chrome profile and needs no browser extension. The profile persists
cookies and logins across turns; sign-in happens in this browser, not in the
operator's daily browser.

OpenCLI remains the optional adapter for sites that require the operator's
already signed-in Chrome. The private browser handles the ordinary public web:
open, read, find, click, type, scroll, wait, and close.

Security boundary: every top-level URL is resolved and checked as public before
navigation, and a request guard blocks literal loopback/private hosts and
non-HTTP schemes for the page and its subresources. The browser profile lives
under ``~/.machina/private-browser`` (or ``MACHINA_PRIVATE_BROWSER_PROFILE``)
with owner-only permissions.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from machina.memory.redaction import redact_secrets
from machina.tools.web_browse import _blocked_request, _blocked_request_async, validate_public_url

_MAX_TEXT = 12_000
_MAX_STATE = 24_000
_MAX_ELEMENTS = 300
_MAX_PAGES = 8
_IDLE_SECONDS = 900
_MAX_TARGET_CHARS = 500
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class PrivateBrowserError(Exception):
    """A browser action failed before it could produce a result."""


_REF = re.compile(r"@?e([0-9]+)")

# The DOM walk assigns stable `data-machina-ref` attributes so a later click or
# type uses the exact element the model saw, not a positional guess. Refs stay
# stable until navigation replaces the document.
_SNAPSHOT_JS = r"""
(selector) => {
  const base = selector || [
    'a', 'button', 'input', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="textbox"]',
    '[role="checkbox"]', '[role="combobox"]', '[role="menuitem"]',
    '[contenteditable="true"]'
  ].join(',');
  let nodes;
  try { nodes = Array.from(document.querySelectorAll(base)); }
  catch (error) { return { error: 'invalid selector' }; }
  const out = [];
  let seq = window.__machinaRefSeq || 0;
  for (const el of nodes) {
    if (out.length >= 300) break;
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    if (style.display === 'none' || style.visibility === 'hidden'
        || rect.width === 0 || rect.height === 0) continue;
    let ref = el.getAttribute('data-machina-ref');
    if (!ref) {
      seq += 1;
      ref = 'e' + seq;
      el.setAttribute('data-machina-ref', ref);
    }
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || ({
      a: 'link', button: 'button', input: 'textbox',
      textarea: 'textbox', select: 'combobox'
    }[tag] || tag);
    const rawName = el.getAttribute('aria-label') || el.getAttribute('placeholder')
      || el.innerText || el.value || el.getAttribute('title') || '';
    const name = String(rawName).replace(/\s+/g, ' ').trim().slice(0, 160);
    const value = ('value' in el ? String(el.value || '') : '').slice(0, 160);
    out.push({
      ref,
      role,
      name,
      tag,
      type: el.getAttribute('type') || '',
      value,
      href: (el.getAttribute('href') || '').slice(0, 300),
      disabled: !!el.disabled
    });
  }
  window.__machinaRefSeq = seq;
  return { url: location.href, title: document.title, elements: out };
}
"""


_PROMPT_CLICK_JS = r"""
(payload) => {
  const ref = payload && payload.ref ? String(payload.ref) : '';
  const name = payload && payload.name ? String(payload.name).toLowerCase().trim() : '';
  if (ref) {
    const marked = document.querySelector(`[data-machina-ref="${CSS.escape(ref)}"]`);
    if (marked) { marked.click(); return true; }
  }
  const nodes = Array.from(document.querySelectorAll(
    'button, a, [role="button"], input[type="button"], input[type="submit"]'
  ));
  for (const el of nodes) {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    if (style.display === 'none' || style.visibility === 'hidden' ||
        rect.width === 0 || rect.height === 0) continue;
    const label = String(
      el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('title') || ''
    ).replace(/\s+/g, ' ').trim().toLowerCase();
    if (label === name) { el.click(); return true; }
  }
  return false;
}
"""


_PROMPT_JS = r"""
(choice) => {
  const wanted = String(choice || '').toLowerCase().trim();
  const actionPatterns = {
    reject: /^(?:reject(?:\s+all)?(?:\s+cookies)?|decline(?:\s+all)?(?:\s+cookies)?|deny(?:\s+all)?|refuse(?:\s+all)?|only\s+necessary(?:\s+cookies)?|necessary\s+only(?:\s+cookies)?|essential\s+only(?:\s+cookies)?|use\s+necessary\s+cookies(?:\s+only)?|continue\s+without\s+accepting|no\s+thanks|not\s+now|maybe\s+later|dismiss|close|×|✕|x)[.!]?$/i,
    accept: /^(?:accept(?:\s+all)?(?:\s+cookies)?|accept\s+all\s+cookies|allow(?:\s+all)?(?:\s+cookies)?|allow\s+all\s+cookies|agree(?:\s+to\s+all)?|i\s+agree|got\s+it|ok(?:ay)?|continue|yes(?:\s+to\s+all)?)[.!]?$/i,
    close: /^(?:close|dismiss|×|✕|x|no\s+thanks|not\s+now|got\s+it|maybe\s+later)[.!]?$/i,
  };
  const consentWords = /cookie|consent|privacy|accept|reject|decline|necessary|essential|agree|allow|dismiss|got it|no thanks|not now|maybe later|close/i;
  const nodes = Array.from(document.querySelectorAll(
    'button, a, [role="button"], input[type="button"], input[type="submit"]'
  ));
  const isActionName = (name) =>
    actionPatterns.accept.test(name) || actionPatterns.reject.test(name) || actionPatterns.close.test(name);
  const candidates = [];
  for (const el of nodes) {
    const style = window.getComputedStyle(el);
    const rect = el.getBoundingClientRect();
    if (style.display === 'none' || style.visibility === 'hidden' ||
        rect.width === 0 || rect.height === 0) continue;
    const name = String(
      el.getAttribute('aria-label') || el.innerText || el.value || el.getAttribute('title') || ''
    ).replace(/\s+/g, ' ').trim();
    if (!name || name.length > 100) continue;
    const tag = el.tagName.toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();
    const action = isActionName(name);
    if (tag === 'a' && role !== 'button') {
      // Long headlines or paragraphs that merely contain a word like "allow"
      // are not consent controls.
      if (!action && !(name.length <= 40 && consentWords.test(name))) continue;
    }
    candidates.push({ el, name });
  }
  const consent = candidates.filter(
    (item) => isActionName(item.name) || consentWords.test(item.name)
  );
  const ordered = [...consent, ...candidates.filter((item) => !consent.includes(item))];
  const names = ordered.slice(0, 60).map((item) => item.name);
  if (!wanted) return { matched: null, candidates: names };
  let match = candidates.find((item) => item.name.toLowerCase() === wanted);
  if (!match) {
    const exact = actionPatterns[wanted];
    if (exact) match = candidates.find((item) => exact.test(item.name));
  }
  if (!match && wanted.length >= 2) {
    const escaped = wanted.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const custom = new RegExp('(^|\\b)' + escaped + '(\\b|$)', 'i');
    match = ordered.find((item) => item.name.length <= 80 && custom.test(item.name));
  }
  if (!match) return { matched: null, candidates: names };
  let seq = window.__machinaRefSeq || 0;
  let ref = match.el.getAttribute('data-machina-ref');
  if (!ref) {
    seq += 1;
    ref = 'e' + seq;
    match.el.setAttribute('data-machina-ref', ref);
    window.__machinaRefSeq = seq;
  }
  return { matched: match.name, ref, candidates: names };
}
"""


def _profile_dir() -> Path:
    configured = os.environ.get("MACHINA_PRIVATE_BROWSER_PROFILE", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    home = os.environ.get("MACHINA_HOME", "").strip()
    root = Path(home).expanduser() if home else Path.home() / ".machina"
    return (root / "private-browser").resolve()


def _headless() -> bool:
    return os.environ.get("MACHINA_PRIVATE_BROWSER_HEADED", "").strip().lower() not in {
        "1",
        "true",
        "yes",
    }


def _channels() -> tuple[str | None, ...]:
    configured = os.environ.get("MACHINA_BROWSER_CHANNEL", "").strip()
    if configured:
        return (configured,)
    return (None, "chrome", "msedge")


def _session(value: str) -> str:
    name = str(value or "").strip() or "maki"
    if not _SESSION.fullmatch(name):
        raise PrivateBrowserError(
            "Browser session names must be 1-64 characters: letters, digits, dot, dash or underscore"
        )
    return name


def _safe(text: Any, limit: int) -> str:
    return redact_secrets(str(text or "")).text[:limit]


def _target(raw: str) -> str:
    value = str(raw or "").strip()
    if not value:
        raise PrivateBrowserError("This browser action requires a ref or CSS selector")
    if len(value) > _MAX_TARGET_CHARS or "\x00" in value:
        raise PrivateBrowserError("Browser target is too long or contains an invalid character")
    match = _REF.fullmatch(value)
    if match:
        return f'[data-machina-ref="e{match.group(1)}"]'
    return value


def _json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _sanitize_page_data(data: dict[str, Any]) -> dict[str, Any]:
    """Redact and bound page-derived strings before returning them to a model."""
    out = dict(data)
    if isinstance(out.get("url"), str):
        out["url"] = _safe(out["url"], 2_000)
    if isinstance(out.get("title"), str):
        out["title"] = _safe(out["title"], 300)
    elements = out.get("elements")
    if isinstance(elements, list):
        clean: list[dict[str, Any]] = []
        for item in elements[:_MAX_ELEMENTS]:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            for key, limit in (
                ("name", 160),
                ("value", 160),
                ("href", 300),
                ("role", 40),
                ("tag", 20),
                ("type", 40),
            ):
                if key in row:
                    row[key] = _safe(row[key], limit)
            clean.append(row)
        out["elements"] = clean
    return out


_DNS_CACHE: dict[str, bool] = {}


async def _guard(route) -> None:
    try:
        # Resolve every request hostname, not just literal IPs: a redirect or
        # subresource to a hostname that resolves to loopback/RFC1918 must be
        # blocked too (DNS-based SSRF).
        url = route.request.url
        if _blocked_request(url) or await _blocked_request_async(url, _DNS_CACHE):
            await route.abort()
        else:
            await route.continue_()
    except Exception:
        try:
            await route.abort()
        except Exception:
            pass


class _Manager:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.playwright = None
        self.context = None
        self.pages: dict[str, Any] = {}
        self.last_used: dict[str, float] = {}

    async def _ensure(self) -> None:
        if self.context is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise PrivateBrowserError(
                "Machina's private browser needs Playwright. Run Machina Setup with the "
                "browser component, then try again."
            ) from None
        profile = _profile_dir()
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(profile, 0o700)
        except OSError:
            pass
        self.playwright = await async_playwright().start()
        args = [
            "--disable-background-networking",
            "--dns-prefetch-disable",
            "--disable-features=Translate,MediaRouter",
        ]
        last_error: Exception | None = None
        for channel in _channels():
            kwargs: dict[str, Any] = {
                "user_data_dir": str(profile),
                "headless": _headless(),
                "args": args,
                "viewport": {"width": 1280, "height": 900},
                "locale": "en-US",
                "ignore_https_errors": False,
            }
            if channel:
                kwargs["channel"] = channel
            try:
                self.context = await self.playwright.chromium.launch_persistent_context(**kwargs)
                break
            except Exception as error:
                last_error = error
        if self.context is None:
            await self.playwright.stop()
            self.playwright = None
            detail = str(last_error or "")
            hint = (
                " The private browser profile may already be open in another Machina process."
                if "singleton" in detail.lower() or "profile" in detail.lower()
                else ""
            )
            raise PrivateBrowserError(
                "No usable Chromium is available for the private browser. Run Machina Setup "
                f"with the browser component, then retry ({type(last_error).__name__}).{hint}"
            )
        await self.context.route("**/*", _guard)
        self.context.set_default_timeout(30_000)

    async def _prune(self) -> None:
        now = time.monotonic()
        for name, used in list(self.last_used.items()):
            page = self.pages.get(name)
            if page is None or page.is_closed() or now - used > _IDLE_SECONDS:
                await self._close_locked(name)

    async def _close_locked(self, name: str) -> None:
        page = self.pages.pop(name, None)
        self.last_used.pop(name, None)
        if page is not None and not page.is_closed():
            try:
                await page.close()
            except Exception:
                pass

    async def page(self, session: str) -> Any:
        async with self.lock:
            await self._ensure()
            await self._prune()
            page = self.pages.get(session)
            if page is not None and not page.is_closed():
                self.last_used[session] = time.monotonic()
                return page
            if len(self.pages) >= _MAX_PAGES:
                oldest = min(self.last_used, key=self.last_used.get)
                await self._close_locked(oldest)
            page = await self.context.new_page()
            self.pages[session] = page
            self.last_used[session] = time.monotonic()
            return page

    async def close_session(self, session: str) -> None:
        async with self.lock:
            await self._close_locked(session)

    async def close(self) -> None:
        async with self.lock:
            for name in list(self.pages):
                await self._close_locked(name)
            if self.context is not None:
                try:
                    await self.context.close()
                except Exception:
                    pass
                self.context = None
            if self.playwright is not None:
                try:
                    await self.playwright.stop()
                except Exception:
                    pass
                self.playwright = None


_manager = _Manager()


async def close_worker_pages(worker_id: str) -> int:
    """Close private-browser tabs opened under a worker's default session name."""
    prefix = f"maki-{worker_id}"
    async with _manager.lock:
        names = [
            name for name in list(_manager.pages) if name == prefix or name.startswith(f"{prefix}-")
        ]
        for name in names:
            await _manager._close_locked(name)
    return len(names)


async def close() -> None:
    await _manager.close()


async def _open(page: Any, url: str, timeout_ms: int) -> str:
    validate_public_url(url)
    await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
    await page.wait_for_timeout(250)
    try:
        text = await page.inner_text("body")
    except Exception:
        text = ""
    prompt_candidates: list[str] = []
    try:
        prompt_scan = await page.evaluate(_PROMPT_JS, "")
        if isinstance(prompt_scan, dict):
            prompt_candidates = [str(name) for name in (prompt_scan.get("candidates") or [])][:25]
    except Exception:
        prompt_candidates = []
    return _json(
        {
            "ok": True,
            "backend": "private",
            "url": _safe(page.url, 2_000),
            "title": _safe(await page.title(), 300),
            "text": _safe(text, _MAX_TEXT),
            "prompt_candidates": [_safe(item, 100) for item in prompt_candidates[:25]],
        }
    )


async def _state(page: Any) -> str:
    data = await page.evaluate(_SNAPSHOT_JS, None)
    if not isinstance(data, dict) or data.get("error"):
        raise PrivateBrowserError("The page could not be read. Reload it and try again.")
    data["backend"] = "private"
    data = _sanitize_page_data(data)
    while len(_json(data)) > _MAX_STATE and data["elements"]:
        data["elements"].pop()
    return _json(data)


_ELEMENT_TIMEOUT_MS = 3_000


async def _get(page: Any, args: list[str], timeout_ms: int) -> str:
    field = str(args[0] if args else "").strip().lower()
    if field in {"title", "url"}:
        value = await page.title() if field == "title" else page.url
        return _json({"ok": True, "field": field, "value": _safe(value, 2_000)})
    if field not in {"text", "value", "attributes", "html"}:
        raise PrivateBrowserError("get field must be text, value, attributes, html, title, or url")
    element_timeout = min(timeout_ms, _ELEMENT_TIMEOUT_MS)
    if len(args) < 2 and field == "text":
        value = await page.inner_text("body", timeout=element_timeout)
        return _json({"ok": True, "field": field, "value": _safe(value, _MAX_TEXT)})
    if len(args) < 2 and field == "html":
        value = await page.content()
        return _json({"ok": True, "field": field, "value": _safe(value, _MAX_TEXT)})
    if len(args) < 2:
        raise PrivateBrowserError(f"get {field} requires a ref or CSS selector")
    locator = page.locator(_target(args[1])).first
    if field == "text":
        value: Any = await locator.inner_text(timeout=element_timeout)
    elif field == "value":
        value = await locator.input_value(timeout=element_timeout)
    elif field == "html":
        value = await locator.inner_html(timeout=element_timeout)
    else:
        value = await locator.evaluate(
            "el => Object.fromEntries(Array.from(el.attributes).map(a => [a.name, a.value]))"
        )
    if isinstance(value, dict):
        bounded: dict[str, str] = {}
        for key, item in list(value.items())[:200]:
            bounded[_safe(key, 100)] = _safe(item, 4_000)
        value = bounded
    else:
        value = _safe(value, _MAX_TEXT if field in {"text", "html"} else 4_000)
    return _json({"ok": True, "field": field, "value": value})


async def _find(page: Any, selector: str) -> str:
    data = await page.evaluate(_SNAPSHOT_JS, selector)
    if not isinstance(data, dict) or data.get("error"):
        raise PrivateBrowserError("find requires a valid CSS selector")
    data["backend"] = "private"
    data = _sanitize_page_data(data)
    return _json(data)


async def _wait(page: Any, args: list[str], timeout_ms: int) -> str:
    kind = str(args[0] if args else "").strip().lower()
    value = str(args[1] if len(args) > 1 else "").strip()
    if kind == "selector":
        if not value:
            raise PrivateBrowserError("wait selector requires a selector")
        await page.wait_for_selector(value, timeout=timeout_ms)
    elif kind == "text":
        if not value:
            raise PrivateBrowserError("wait text requires text")
        await page.wait_for_function(
            "text => document.body && document.body.innerText.includes(text)",
            arg=value,
            timeout=timeout_ms,
        )
    elif kind == "time":
        try:
            seconds = max(0.0, min(float(value or "1"), 10.0))
        except ValueError:
            raise PrivateBrowserError("wait time requires a number of seconds") from None
        await page.wait_for_timeout(seconds * 1000)
    elif kind in {"xhr", "download"}:
        raise PrivateBrowserError(f"wait {kind} is not available in Machina's private browser")
    else:
        raise PrivateBrowserError("wait kind must be selector, text, or time")
    return _json({"ok": True, "waited": kind, "value": _safe(value, 500)})


async def _click(page: Any, target: str, timeout_ms: int) -> str:
    await page.locator(_target(target)).first.click(timeout=min(timeout_ms, _ELEMENT_TIMEOUT_MS))
    await page.wait_for_timeout(300)
    return _json(
        {"ok": True, "url": _safe(page.url, 2_000), "title": _safe(await page.title(), 300)}
    )


async def _type(page: Any, args: list[str], timeout_ms: int, *, fill: bool) -> str:
    if len(args) < 2:
        raise PrivateBrowserError(
            f"{'fill' if fill else 'type'} requires a ref or selector and text"
        )
    locator = page.locator(_target(args[0])).first
    element_timeout = min(timeout_ms, _ELEMENT_TIMEOUT_MS)
    if fill:
        await locator.fill(str(args[1]), timeout=element_timeout)
    else:
        await locator.focus(timeout=element_timeout)
        await page.keyboard.type(str(args[1]))
    return _json({"ok": True, "chars": len(str(args[1]))})


async def run(
    *,
    site: str,
    command: str,
    args: list[str] | None = None,
    session: str = "",
    timeout: int = 90,
) -> str:
    """Execute one allowlisted browser command in the private profile."""
    if str(site or "browser").strip().lower() != "browser":
        raise PrivateBrowserError("Machina's private browser serves the `browser` site only")
    name = _session(session)
    values = [str(value) for value in (args or [])]
    command = str(command or "").strip().lower()
    timeout_ms = max(1_000, min(int(timeout or 90), 180) * 1_000)
    try:
        page = await _manager.page(name)
        if command == "open":
            if len(values) != 1:
                raise PrivateBrowserError("browser open takes exactly one URL")
            return await _open(page, values[0], timeout_ms)
        if command == "state":
            if values:
                raise PrivateBrowserError("browser state takes no arguments")
            return await _state(page)
        if command == "get":
            return await _get(page, values, timeout_ms)
        if command == "find":
            if len(values) != 1:
                raise PrivateBrowserError("browser find takes exactly one CSS selector")
            return await _find(page, values[0])
        if command == "extract":
            selector = values[0] if values else "body"
            text = await page.inner_text(selector, timeout=timeout_ms)
            return _json(
                {"ok": True, "url": _safe(page.url, 2_000), "text": _safe(text, _MAX_TEXT)}
            )
        if command == "wait":
            return await _wait(page, values, timeout_ms)
        if command == "scroll":
            direction = str(values[0] if values else "").strip().lower()
            if direction not in {"up", "down"}:
                raise PrivateBrowserError("browser scroll requires up or down")
            await page.evaluate(
                "(delta) => window.scrollBy(0, delta)", 800 if direction == "down" else -800
            )
            return _json({"ok": True, "scrolled": direction})
        if command == "back":
            if values:
                raise PrivateBrowserError("browser back takes no arguments")
            response = await page.go_back(wait_until="domcontentloaded", timeout=timeout_ms)
            if response is None:
                raise PrivateBrowserError("There is no previous page in this browser tab.")
            return _json(
                {"ok": True, "url": _safe(page.url, 2_000), "title": _safe(await page.title(), 300)}
            )
        if command == "close":
            await _manager.close_session(name)
            return _json({"ok": True, "closed": name})
        if command == "click":
            if len(values) != 1:
                raise PrivateBrowserError("browser click takes exactly one ref or selector")
            return await _click(page, values[0], timeout_ms)
        if command == "prompt":
            if len(values) > 1:
                raise PrivateBrowserError(
                    "browser prompt takes at most one choice (accept, reject, close, or a label)"
                )
            data = await page.evaluate(_PROMPT_JS, values[0] if values else "")
            if (not isinstance(data, dict) or not data.get("matched")) and values:
                # Consent scripts sometimes inject their banner just after load;
                # one short rescan catches late banners without slowing matches.
                await page.wait_for_timeout(350)
                data = await page.evaluate(_PROMPT_JS, values[0])
            if not isinstance(data, dict) or not data.get("matched"):
                return _json(
                    {
                        "ok": True,
                        "matched": None,
                        "candidates": list(data.get("candidates") or [])[:40]
                        if isinstance(data, dict)
                        else [],
                    }
                )
            ref = str(data["ref"])
            matched_name = str(data["matched"])
            try:
                await page.locator(f'[data-machina-ref="{ref}"]').first.click(
                    timeout=min(timeout_ms, 3_000)
                )
            except Exception:
                # Re-rendered banners can replace the marked node between the
                # scan and click; click the current equivalent directly.
                clicked = await page.evaluate(_PROMPT_CLICK_JS, {"ref": ref, "name": matched_name})
                if not clicked:
                    raise PrivateBrowserError(
                        f"Could not click browser prompt button {matched_name!r}"
                    ) from None
            await page.wait_for_timeout(300)
            check = await page.evaluate(_PROMPT_JS, "")
            remaining = check.get("candidates") if isinstance(check, dict) else []
            matched = str(data["matched"]).strip().casefold()
            dismissed = not any(str(item).strip().casefold() == matched for item in remaining or [])
            return _json(
                {
                    "ok": True,
                    "clicked": True,
                    "matched": data["matched"],
                    "dismissed": dismissed,
                    "url": _safe(page.url, 2_000),
                    "title": _safe(await page.title(), 300),
                }
            )
        if command == "type":
            return await _type(page, values, timeout_ms, fill=False)
        if command == "fill":
            return await _type(page, values, timeout_ms, fill=True)
        raise PrivateBrowserError(
            "Private browser command is not available. Supported: open, state, get, find, "
            "extract, wait, scroll, back, close, click, type, fill, prompt"
        )
    except PrivateBrowserError:
        raise
    except Exception as error:
        detail = _safe(f"{type(error).__name__}: {error}", 300)
        raise PrivateBrowserError(f"Private browser {command} failed: {detail}") from None


__all__ = ["PrivateBrowserError", "close", "close_worker_pages", "run"]
