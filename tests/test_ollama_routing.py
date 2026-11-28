"""Local Ollama is discoverable by the connected-model router.

Regression: routing called ``OllamaProvider().reachable()`` although no such
method existed. The swallowed AttributeError reported "daemon unavailable"
forever, so a running Ollama could never be selected.
"""

from __future__ import annotations

import json
import socket
from contextlib import nullcontext

import httpx
import pytest

from machina.core.prompt import _ensure_tool_call_id, append_tool_messages
from machina.core.provider.factory import get_provider
from machina.core.provider.ollama import OllamaProvider
from machina.core.routing import catalog
from machina.core.runtime import _ollama_reachable


def _listening_socket() -> socket.socket:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    return server


def test_reachable_accepts_a_listening_endpoint():
    server = _listening_socket()
    try:
        port = server.getsockname()[1]
        assert OllamaProvider.reachable(f"http://127.0.0.1:{port}", timeout=0.2) is True
    finally:
        server.close()


def test_reachable_rejects_a_closed_endpoint():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    assert OllamaProvider.reachable(f"http://127.0.0.1:{port}", timeout=0.2) is False


def test_provider_ready_reports_a_running_daemon(monkeypatch):
    monkeypatch.setattr(OllamaProvider, "reachable", staticmethod(lambda *a, **k: True))

    ready, detail = catalog._provider_ready("ollama", object(), probe_kiro=False)

    assert ready is True
    assert detail == "daemon reachable"


@pytest.mark.parametrize("endpoint", ["ollama", "custom"])
def test_local_endpoint_never_inherits_another_providers_model(monkeypatch, endpoint):
    monkeypatch.setattr(OllamaProvider, "reachable", staticmethod(lambda: True))
    config = {
        "provider": "deepseek",
        "model": "deepseek-v4-flash",
        "custom_base_url": "http://localhost:1234/v1",
    }

    inventory = catalog.build_inventory(config, providers=[endpoint])

    assert [profile.key for profile in inventory.profiles] == ["deepseek/deepseek-v4-flash"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("setting", "endpoint", "address"),
    [
        ("ollama.test:21434", "http://ollama.test:21434", ("ollama.test", 21434)),
        ("ollama.test", "http://ollama.test:11434", ("ollama.test", 11434)),
        ("http://ollama.test", "http://ollama.test", ("ollama.test", 80)),
        ("https://ollama.test", "https://ollama.test", ("ollama.test", 443)),
    ],
)
async def test_probes_and_inference_share_the_configured_host(
    monkeypatch, setting, endpoint, address
):
    def connect(target, *, timeout):
        assert target == address
        return nullcontext()

    monkeypatch.setenv("OLLAMA_HOST", setting)
    monkeypatch.setattr(socket, "create_connection", connect)

    provider = get_provider("ollama")
    try:
        assert catalog._provider_ready("ollama", object(), probe_kiro=False)[0]
        assert _ollama_reachable()
        assert str(provider.client.base_url).rstrip("/") == endpoint
    finally:
        await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("continuation_streams", [True, False])
async def test_ollama_replays_streamed_tools_in_native_chat_format(continuation_streams):
    first_message = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"function": {"index": 0, "name": "get_weather", "arguments": {"city": "Toronto"}}},
            {"function": {"index": 1, "name": "get_time"}},
        ],
    }
    messages = [{"role": "user", "content": "Get Toronto weather and the current time"}]

    def handle(request):
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        if len(payload["messages"]) == 1:
            frames = [{"message": first_message, "done": False}, {"done": True}]
            return httpx.Response(200, text="\n".join(map(json.dumps, frames)))
        assistant, weather, time = payload["messages"][1:]
        assert [call["function"]["arguments"] for call in assistant["tool_calls"]] == [
            {"city": "Toronto"},
            {},
        ]
        assert (weather["tool_name"], weather["content"]) == ("get_weather", "10°C")
        assert (time["tool_name"], time["content"]) == ("get_time", "12:30")
        answer = {"message": {"role": "assistant", "content": "It is 10°C at 12:30."}, "done": True}
        return httpx.Response(200, json=answer)

    provider = OllamaProvider(base_url="http://ollama.test")
    await provider.close()
    async with httpx.AsyncClient(
        base_url=provider.base_url, transport=httpx.MockTransport(handle)
    ) as provider.client:
        events = [event async for event in provider.stream_complete(messages)]
        response = events[-1].response
        assert response is not None
        for call, result in zip(response.tool_calls, ["10°C", "12:30"], strict=True):
            _ensure_tool_call_id(call)
            append_tool_messages(messages, response, call, result)

        if continuation_streams:
            events = [event async for event in provider.stream_complete(messages)]
            continuation = events[-1].response
        else:
            continuation = await provider.complete(messages)
        assert continuation is not None
        assert continuation.content == "It is 10°C at 12:30."

    assert "tool_name" not in messages[2]
