"""The claim guard releases when Starlette never starts the SSE body."""

from __future__ import annotations

import pytest

from machina.api.routes.streaming import (
    _ClaimGuardedStream,
    _ClaimGuardedStreamingResponse,
)


class _Source:
    def __init__(self) -> None:
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        raise StopAsyncIteration

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_unstarted_body_response_releases_the_turn_claim():
    source = _Source()
    released: list[str] = []

    async def release() -> None:
        released.append("released")

    response = _ClaimGuardedStreamingResponse(
        _ClaimGuardedStream(source, release),
        media_type="text/event-stream",
    )

    async def receive() -> dict:
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        raise RuntimeError("client disconnected before headers")

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "http_version": "1.1",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    }

    with pytest.raises(RuntimeError, match="client disconnected"):
        await response(scope, receive, send)

    assert source.closed is True
    assert released == ["released"]


@pytest.mark.asyncio
async def test_started_explicit_aclose_releases_the_claim():
    class OneItem:
        def __init__(self) -> None:
            self._sent = False

        def __aiter__(self):
            return self

        async def __anext__(self) -> str:
            if self._sent:
                raise StopAsyncIteration
            self._sent = True
            return "data"

        async def aclose(self) -> None:
            return None

    released: list[str] = []

    async def release() -> None:
        released.append("released")

    stream = _ClaimGuardedStream(OneItem(), release)
    assert await stream.__anext__() == "data"
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()
    await stream.aclose()

    # Explicit teardown is stale-safe and releases; a normal completed stream
    # is not aclosed by the response wrapper, so deferred retention is intact.
    assert released == ["released"]
