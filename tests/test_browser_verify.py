"""Browser verification tool contract (real browser optional in CI)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from machina.core.exceptions import ToolError
from machina.tools import browser


def test_browser_verify_is_loopback_only() -> None:
    with pytest.raises(ToolError, match="loopback"):
        browser._validate_url("https://example.com")
    with pytest.raises(ToolError, match="loopback"):
        browser._validate_url("http://0.0.0.0:8000")
    assert browser._validate_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000"
    assert browser._validate_url("http://localhost:3000/app") == "http://localhost:3000/app"


@pytest.mark.asyncio
async def test_real_browser_keeps_redirects_in_the_loopback_allowlist() -> None:
    pytest.importorskip("playwright.async_api")
    requested = []

    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)
            if self.path in {"/local", "/out-of-scope"}:
                host = "localhost" if self.path == "/local" else "fixture.localhost"
                self.send_response(302)
                self.send_header("Location", f"http://{host}:{self.server.server_port}/destination")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<p>Local fixture</p>")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            local = await browser._verify(url + "/local", [], timeout_ms=4_000, viewport=None)
            if "no usable headless browser" in str(local.get("error") or ""):
                pytest.skip("No headless Chromium channel is installed")
            assert local["ok"]
            assert requested.count("/destination") == 1
            blocked = await browser._verify(
                url + "/out-of-scope", [], timeout_ms=4_000, viewport=None
            )
            assert not blocked["ok"]
            assert requested.count("/destination") == 1
        finally:
            server.shutdown()
            thread.join()


def test_compact_report_keeps_failures_and_drops_passing_noise() -> None:
    report = browser._compact_report(
        {
            "ok": False,
            "status": "failed",
            "url": "http://127.0.0.1:8000/",
            "checks": [
                {"check": "hero", "ok": True, "detail": "found"},
                {"check": "filter", "ok": False, "detail": "timed out"},
            ],
            "console_errors": ["boom"],
            "duration_ms": 42,
        }
    )

    assert report["checks_total"] == 2
    assert report["checks_passed"] == 1
    assert report["failed_checks"] == [{"check": "filter", "detail": "timed out"}]
    assert report["console_errors"] == ["boom"]
    assert "rerun web_verify" in report["next"]
    assert "checks" not in report


def test_verification_and_artifact_results_are_not_preview_capped() -> None:
    from machina.core.prompt import tool_message_limit

    assert tool_message_limit("web_verify") >= 9000
    assert tool_message_limit("browser_verify") >= 9000
    assert tool_message_limit("artifact_read") >= 9000
    assert tool_message_limit("artifact_search") >= 9000


class _Locator:
    async def count(self) -> int:
        return 4


class _Page:
    async def inner_text(self, selector: str) -> str:
        return "Designing calm tools" if selector == "#hero" else "unrelated body copy"

    def locator(self, _selector: str) -> _Locator:
        return _Locator()


@pytest.mark.asyncio
async def test_assert_text_is_scoped_to_its_selector() -> None:
    checks = [
        {"action": "assert_text", "selector": "#hero", "expected": "Designing calm"},
        {"action": "assert_text", "selector": "#hero", "expected": "unrelated body copy"},
    ]
    results = await browser._run_checks(_Page(), checks, 1000)
    assert results[0]["ok"] is True
    assert results[1]["ok"] is False


@pytest.mark.asyncio
async def test_assert_selector_supports_count_and_unknown_actions_fail_fast() -> None:
    results = await browser._run_checks(
        _Page(), [{"action": "assert_selector", "selector": ".card", "count": 4}], 1000
    )
    assert results[0]["ok"] is True
    with pytest.raises(ValueError, match="unknown action 'assert'"):
        await browser._run_checks(_Page(), [{"action": "assert", "selector": "h1"}], 1000)


@pytest.mark.asyncio
async def test_browser_verify_returns_structured_report(monkeypatch) -> None:
    seen = {}

    async def fake_verify(url, checks, *, timeout_ms, viewport):
        seen.update(url=url, checks=checks, timeout_ms=timeout_ms, viewport=viewport)
        return {
            "ok": True,
            "status": "passed",
            "url": url,
            "checks": [{"check": "page_has_body", "ok": True}],
            "console_errors": [],
            "page_errors": [],
            "duration_ms": 12,
        }

    monkeypatch.setattr(browser, "_verify", fake_verify)
    payload = json.loads(
        await browser.browser_verify(
            "http://127.0.0.1:8000",
            checks=[{"action": "click", "selector": "#theme", "name": "toggle"}],
            viewport={"width": 375, "height": 812},
            timeout_ms=5000,
        )
    )

    assert payload["ok"] is True
    assert seen["viewport"] == {"width": 375, "height": 812}
    assert seen["checks"][0]["selector"] == "#theme"
    assert seen["timeout_ms"] == 5000
