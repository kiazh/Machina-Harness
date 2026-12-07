"""Sensitive API responses are uncacheable and idle SSE streams stay alive."""

from __future__ import annotations

import asyncio

import pytest

from machina.api.app import NoStoreMiddleware
from machina.api.routes import streaming


@pytest.mark.asyncio
async def test_no_store_middleware_replaces_cache_control():
    seen: list[dict] = []

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-cache"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"{}"})

    async def send(message):
        seen.append(message)

    middleware = NoStoreMiddleware(app)
    await middleware({"type": "http"}, None, send)

    headers = dict(seen[0]["headers"])
    assert headers[b"cache-control"] == b"no-store"
    assert headers[b"content-type"] == b"application/json"


@pytest.mark.asyncio
async def test_heartbeat_ticks_while_a_read_is_pending(monkeypatch):
    monkeypatch.setattr(streaming, "HEARTBEAT_SECONDS", 0.01)

    async def slow_read():
        await asyncio.sleep(0.05)
        return "event"

    task = asyncio.create_task(slow_read())
    ticks = [tick async for tick in streaming._heartbeats_until(task)]

    assert ticks
    assert await task == "event"
