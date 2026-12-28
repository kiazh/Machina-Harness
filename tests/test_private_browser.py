"""The private browser is the default web backend and needs no extension."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import pytest_asyncio

from machina.tools import private_browser

_PAGE = """<!doctype html>
<html><head><title>Private browser test</title></head>
<body>
  <h1>Hello from Machina</h1>
  <button id="press" onclick="document.getElementById('out').textContent='clicked'">
    Press me
  </button>
  <input id="name" aria-label="Name">
  <div id="out">waiting</div>
</body></html>
"""


@pytest.mark.asyncio
async def test_close_worker_pages_only_closes_that_workers_tabs(monkeypatch):
    import asyncio

    class _FakeManager:
        def __init__(self) -> None:
            self.lock = asyncio.Lock()
            self.pages = {
                "maki-w1": object(),
                "maki-w1-extra": object(),
                "maki-w2": object(),
                "maki": object(),
            }
            self.closed: list[str] = []

        async def _close_locked(self, name: str) -> None:
            self.pages.pop(name, None)
            self.closed.append(name)

    fake = _FakeManager()
    monkeypatch.setattr(private_browser, "_manager", fake)
    assert await private_browser.close_worker_pages("w1") == 2
    assert sorted(fake.closed) == ["maki-w1", "maki-w1-extra"]
    assert set(fake.pages) == {"maki-w2", "maki"}


def test_private_browser_prefers_the_bundled_engine_and_honors_an_override(monkeypatch):
    monkeypatch.delenv("MACHINA_BROWSER_CHANNEL", raising=False)
    assert private_browser._channels()[0] is None
    monkeypatch.setenv("MACHINA_BROWSER_CHANNEL", "chrome")
    assert private_browser._channels() == ("chrome",)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib handler name
        body = _PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        return


@pytest.fixture
def page_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        thread.join(timeout=2)


@pytest.fixture
def allow_local(monkeypatch):
    monkeypatch.setattr(private_browser, "validate_public_url", lambda url: (url, ("127.0.0.1",)))
    monkeypatch.setattr(private_browser, "_blocked_request", lambda url: False)
    monkeypatch.setattr(private_browser, "_channels", lambda: (None,))


@pytest_asyncio.fixture(autouse=True)
async def close_browser():
    yield
    await private_browser.close()


@pytest.mark.asyncio
async def test_private_browser_reads_clicks_and_types_without_an_extension(
    page_url, allow_local, tmp_path, monkeypatch
):
    monkeypatch.setenv("MACHINA_PRIVATE_BROWSER_PROFILE", str(tmp_path / "profile"))
    try:
        opened = json.loads(
            await private_browser.run(
                site="browser", command="open", args=[page_url], session="test"
            )
        )
    except private_browser.PrivateBrowserError as error:
        pytest.skip(str(error))
    assert opened["ok"] is True
    assert opened["title"] == "Private browser test"
    assert "Hello from Machina" in opened["text"]

    state = json.loads(await private_browser.run(site="browser", command="state", session="test"))
    button = next(item for item in state["elements"] if item["name"] == "Press me")
    await private_browser.run(site="browser", command="click", args=[button["ref"]], session="test")
    clicked = json.loads(
        await private_browser.run(
            site="browser", command="get", args=["text", "#out"], session="test"
        )
    )
    assert clicked["value"] == "clicked"

    name = next(item for item in state["elements"] if item["name"] == "Name")
    await private_browser.run(
        site="browser", command="fill", args=[name["ref"], "Maki"], session="test"
    )
    filled = json.loads(
        await private_browser.run(
            site="browser", command="get", args=["value", "#name"], session="test"
        )
    )
    assert filled["value"] == "Maki"

    extracted = json.loads(
        await private_browser.run(site="browser", command="extract", session="test")
    )
    assert "clicked" in extracted["text"]

    closed = json.loads(await private_browser.run(site="browser", command="close", session="test"))
    assert closed["closed"] == "test"
