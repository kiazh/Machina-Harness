"""No-MCP browser fallback contract for research workers.

The hotel-research failure on 2026-11-30 was not a missing capability: the
worker had OpenCLI, desktop control, and terminal authority, but the static
fetch hint and the worker prompt told it to look for an MCP browser tool and
then stop. These pins keep the fallback ladder explicit so a JavaScript page
cannot turn into a dead end without an MCP connector.
"""

from __future__ import annotations

import pytest

from machina.core.exceptions import ToolError
from machina.core.orchestrator import RESIDENT_BROWSER_FALLBACK
from machina.resident.desktop import sequence_spec
from machina.tools import browser, opencli
from machina.tools.builtins import static_fetch_notice
from machina.tools.web_crawl import _robots_allows


def test_static_fetch_notice_names_every_local_browser_path() -> None:
    notice = static_fetch_notice("Loading rates from 529")

    assert "web_browse" in notice
    assert "computer" in notice
    assert "terminal" in notice
    assert "MCP connectors are optional" in notice
    assert "CAPTCHA" in notice
    assert "untrusted data" in notice
    # The old dead end told the model to look only for MCP and give up.
    assert "discover a connected browser-backed web tool with mcp_list" not in notice


def test_browser_verify_public_url_points_at_working_fallbacks() -> None:
    with pytest.raises(ToolError) as caught:
        browser._validate_url("https://www.booking.com/")

    message = str(caught.value)
    assert "loopback-only" in message
    assert "web_browse" in message
    assert "computer" in message
    assert "terminal" in message
    assert "MCP is optional" in message


def test_resident_worker_fallback_is_actionable_and_fail_closed() -> None:
    text = RESIDENT_BROWSER_FALLBACK

    assert "web_browse" in text
    assert "computer" in text
    assert "terminal" in text
    assert "no MCP connector exists" in text
    assert "search-results page" in text
    assert "Never sign in" in text
    assert "CAPTCHA" in text
    assert "untrusted data" in text


def test_desktop_step_error_teaches_the_allowed_shape(monkeypatch) -> None:
    # Pure validation contract; delivery is macOS-only and tested separately.
    monkeypatch.setattr("machina.resident.platform_support.is_macos", lambda: True)
    with pytest.raises(ToolError) as caught:
        sequence_spec(
            {
                "bundle": "com.google.Chrome",
                "steps": [
                    {"action": "navigate", "url": "https://example.com/"},
                    {"action": "read", "waitMs": 9_999},
                ],
            }
        )

    message = str(caught.value)
    assert "Invalid desktop step 2 (read)" in message
    assert "waitMs from 0 to 2500" in message
    assert "navigate with a public http(s) url" in message


def test_installed_opencli_does_not_report_the_install_prompt(monkeypatch) -> None:
    monkeypatch.setattr(opencli, "_binary", lambda: "/bin/true")

    status = opencli.opencli_status()

    assert status["installed"] is True
    assert status["setup"] == ""


@pytest.mark.asyncio
async def test_crawl_robots_disallow_is_enforced(monkeypatch) -> None:
    calls: list[str] = []

    async def fetch(url: str, *, max_bytes: int, timeout: float) -> str:
        calls.append(url)
        return "User-agent: *\nDisallow: /private\n"

    monkeypatch.setattr("machina.tools.web_crawl.fetch_page_html", fetch)
    cache: dict = {}

    assert await _robots_allows("https://example.com/public", cache, timeout=2) is True
    assert await _robots_allows("https://example.com/private/rates", cache, timeout=2) is False
    # One robots.txt fetch per origin, even across multiple page checks.
    assert calls == ["https://example.com/robots.txt"]
