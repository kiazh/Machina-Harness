"""Agent turns default to fast replies without hidden reasoning tokens."""

from __future__ import annotations

import httpx
import pytest

from machina.core.config import DEFAULTS
from machina.core.provider import direct
from machina.core.provider.direct import DirectProvider
from machina.core.provider.specs import PROVIDER_SPECS


class _NoopLimiter:
    async def acquire(self) -> None:
        return None


def _provider(**kwargs) -> DirectProvider:
    provider = DirectProvider(
        PROVIDER_SPECS["opencode-go"],
        api_key="test-token",
        model="deepseek-v4.1-flash",
        **kwargs,
    )
    provider._rate_limiter = _NoopLimiter()  # type: ignore[assignment]
    return provider


def _capture(monkeypatch, requests: list[dict]) -> None:
    async def post(_client, _url, payload, **_kwargs):
        requests.append(dict(payload))
        return httpx.Response(
            200,
            request=httpx.Request("POST", "https://example.test/chat/completions"),
            json={"choices": [{"message": {"content": "fixture"}, "finish_reason": "stop"}]},
        )

    monkeypatch.setattr(direct, "_post_with_retry", post)


def test_fast_mode_is_the_default() -> None:
    assert DEFAULTS["agent_thinking"] is False


@pytest.mark.asyncio
async def test_fast_provider_disables_thinking_without_a_caller(monkeypatch) -> None:
    requests: list[dict] = []
    _capture(monkeypatch, requests)
    provider = _provider(default_thinking=False)
    try:
        await provider.complete([{"role": "user", "content": "ping"}], max_tokens=32)
    finally:
        await provider.close()
    assert requests[0]["thinking"] == {"type": "disabled"}


@pytest.mark.asyncio
async def test_explicit_request_wins_over_the_fast_default(monkeypatch) -> None:
    requests: list[dict] = []
    _capture(monkeypatch, requests)
    provider = _provider(default_thinking=False)
    try:
        await provider.complete([{"role": "user", "content": "ping"}], max_tokens=32, thinking=True)
    finally:
        await provider.close()
    assert requests[0]["thinking"] == {"type": "enabled"}


@pytest.mark.asyncio
async def test_provider_without_a_default_keeps_the_field_off(monkeypatch) -> None:
    requests: list[dict] = []
    _capture(monkeypatch, requests)
    provider = _provider()
    try:
        await provider.complete([{"role": "user", "content": "ping"}], max_tokens=32)
    finally:
        await provider.close()
    assert "thinking" not in requests[0]


@pytest.mark.asyncio
async def test_ember_effort_reaches_the_wire(monkeypatch) -> None:
    requests: list[dict] = []
    _capture(monkeypatch, requests)
    provider = DirectProvider(
        PROVIDER_SPECS["opencode-go"],
        api_key="test-token",
        model="muse-ember-1.1-free",
    )
    provider._rate_limiter = _NoopLimiter()  # type: ignore[assignment]
    try:
        await provider.complete(
            [{"role": "user", "content": "ping"}],
            max_tokens=32,
            reasoning_effort="max",
        )
    finally:
        await provider.close()
    assert requests[0]["reasoning_effort"] == "max"
    assert "thinking" not in requests[0]


@pytest.mark.asyncio
async def test_non_ember_go_route_keeps_effort_off_the_wire(monkeypatch) -> None:
    requests: list[dict] = []
    _capture(monkeypatch, requests)
    provider = _provider()
    try:
        await provider.complete(
            [{"role": "user", "content": "ping effort"}],
            max_tokens=32,
            reasoning_effort="max",
        )
    finally:
        await provider.close()
    assert "reasoning_effort" not in requests[0]
