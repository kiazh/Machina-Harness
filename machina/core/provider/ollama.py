"""Ollama transport — local NDJSON chat API."""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import urlparse

import httpx

from machina.core.exceptions import ProviderError
from machina.core.images import ollama_messages
from machina.core.metrics import record_llm_call as _record_llm_call
from machina.core.models import LLMResponse, StreamEvent, ToolDefinition
from machina.core.provider._log import logger
from machina.core.provider.audit import audit_log
from machina.core.provider.base import LLMProvider
from machina.core.provider.caches import _cache_get, _cache_key, _cache_put, _caller_identity
from machina.core.provider.rate_limit import RateLimitBinding
from machina.core.provider.reasoning import _resolve_effort, normalize_reasoning_effort
from machina.core.provider.streaming import begin_stream_usage, complete_stream, fail_stream
from machina.core.provider.transport import (
    ReservationSettlement,
    _stream_with_retry,
    _tools_payload,
    _validate_messages,
    _validate_params,
)
from machina.core.provider.usage_map import parse_ollama_usage
from machina.core.usage import usage_store


def _base_url(explicit: str | None) -> str:
    endpoint = (explicit or os.environ.get("OLLAMA_HOST", "")).strip()
    if not endpoint:
        return "http://localhost:11434"
    if "://" in endpoint:
        return endpoint
    parsed = urlparse(f"http://{endpoint}")
    if parsed.port is None:
        parsed = parsed._replace(netloc=f"{parsed.netloc}:11434")
    return parsed.geturl()


def _chat_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Machina's replayed tool calls to the native Ollama chat format."""
    converted = ollama_messages(messages)
    names: dict[str, str] = {}
    for message in converted:
        if message["role"] == "assistant" and message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                function = call.get("function") or {}
                name = function.get("name")
                if call.get("id") and name:
                    names[call["id"]] = name
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except ValueError:
                        arguments = None
                if not isinstance(arguments, dict):
                    arguments = {}
                calls.append({**call, "function": {**function, "arguments": arguments}})
            message["tool_calls"] = calls
        elif message["role"] == "tool" and not message.get("tool_name"):
            name = names.get(message.get("tool_call_id"))
            if name:
                message["tool_name"] = name
    return converted


# ---------------------------------------------------------------------------
# Ollama provider
# ---------------------------------------------------------------------------
class OllamaProvider(LLMProvider, RateLimitBinding):
    """Local Ollama provider — free, self-hosted."""

    owns_usage_reservation = True

    @staticmethod
    def reachable(base_url: str | None = None, timeout: float = 0.5) -> bool:
        """Return True when something is listening on the Ollama endpoint.

        Routing probes readiness synchronously while it builds the model
        inventory. Constructing a provider (and its AsyncClient) just to ask
        this question leaked a client and, because no ``reachable`` method
        existed, made local Ollama permanently absent from auto-routing.
        A short TCP connect is enough to distinguish a running daemon from a
        stopped one without issuing a model call.
        """
        try:
            parsed = urlparse(_base_url(base_url))
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return False
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except (OSError, ValueError):
            return False

    def __init__(
        self,
        model: str = "llama3.1",
        base_url: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        self.model = model
        self.base_url = _base_url(base_url)
        self._default_effort = normalize_reasoning_effort(reasoning_effort)
        self._rate_limit_key = "ollama"
        self.client = httpx.AsyncClient(base_url=self.base_url, timeout=120.0)

    @staticmethod
    def _think_flag(effort: str) -> bool | None:
        """Map effort to Ollama's boolean ``think`` flag (None = omit, model default)."""
        if not effort:
            return None
        return effort != "low"

    def _cache_key_for(self, messages, tools, model: str, request=None, identity=None) -> str:
        # Namespace by normalized endpoint (mirror DirectProvider): identical
        # calls against two Ollama servers must not share a cache entry
        # within the TTL (review round 5, finding 11). Trailing slashes name
        # the same server, so they still share. ``getattr`` keeps the key
        # buildable for doubles constructed without ``__init__``.
        endpoint = str(getattr(self, "base_url", "") or "").rstrip("/")
        scope = f"ollama:{endpoint}:{model}"
        return _cache_key(messages, tools, scope, request, identity)

    async def complete(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        tools: list[ToolDefinition] | None = None,
        reasoning_effort: str | None = None,
        session_id: uuid.UUID | None = None,
        agent_id: str | None = None,
        usage_reserved: bool = False,
    ) -> LLMResponse:
        # Input validation
        _validate_messages(messages)
        _validate_params(temperature, max_tokens)

        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": _chat_messages(messages),
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        if tools:
            payload["tools"] = _tools_payload(tools)

        think = self._think_flag(_resolve_effort(reasoning_effort, self._default_effort))
        if think is not None:
            payload["think"] = think

        # Check cache before making any HTTP request
        ckey = self._cache_key_for(
            messages,
            tools,
            model or self.model,
            payload,
            _caller_identity(session_id, agent_id),
        )
        cached = _cache_get(ckey)
        if cached is not None:
            logger.debug("cache hit for ollama model=%s", model or self.model)
            return cached
        await self._rate_limiter.acquire()

        audit_log(
            "llm_call_start",
            provider="ollama",
            model=model or self.model,
            message_count=len(messages),
        )

        # Reserve usage if session_id and agent_id are provided
        reservation_id = None
        if not usage_reserved and session_id is not None and agent_id is not None:
            reservation_id = await usage_store.reserve(
                session_id,
                agent_id,
                "ollama",
                model or self.model,
                messages,
                tools or [],
                max_tokens,
            )
        settlement = ReservationSettlement(reservation_id, usage_store)

        start = time.monotonic()
        try:
            resp = await self.client.post("/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            # HTTP 200 can still contain an error or omit the required message.
            if isinstance(data, dict) and "error" in data:
                raise ProviderError(f"Ollama error: {data['error']}")
            message = data.get("message") if isinstance(data, dict) else None
            if not isinstance(message, dict):
                detail = data if isinstance(data, dict) else "empty response"
                raise ProviderError(
                    f"Ollama returned no message for {model or self.model}: {detail}"
                )
        except BaseException as e:
            duration_ms = (time.monotonic() - start) * 1000
            _record_llm_call(model or self.model, duration_ms, is_error=True)
            await settlement.fail()
            if not isinstance(e, Exception):
                raise
            audit_log("llm_call_error", provider="ollama", model=model or self.model, error=str(e))
            raise

        duration_ms = (time.monotonic() - start) * 1000
        content = message.get("content", "")
        tool_calls = message.get("tool_calls", []) or []
        usage = parse_ollama_usage(data.get("prompt_eval_count"), data.get("eval_count"))

        _record_llm_call(
            data.get("model", model or self.model),
            duration_ms,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
        )

        # Finish usage reservation
        await settlement.settle(usage, model=data.get("model", model or self.model))

        audit_log(
            "llm_call_complete",
            provider="ollama",
            model=data.get("model", model or self.model),
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            tool_calls=len(tool_calls),
        )

        response = LLMResponse(
            content=content,
            model=data.get("model", model or self.model),
            usage=usage,
            raw=data,
            tool_calls=tool_calls,
        )
        _cache_put(ckey, response)
        return response

    async def stream_complete(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        tools: list[ToolDefinition] | None = None,
        reasoning_effort: str | None = None,
        session_id: uuid.UUID | None = None,
        agent_id: str | None = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream completion via newline-delimited JSON."""
        # Input validation
        _validate_messages(messages)
        _validate_params(temperature, max_tokens)

        # Rate limiting
        await self._rate_limiter.acquire()

        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": _chat_messages(messages),
            "stream": True,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        if tools:
            payload["tools"] = _tools_payload(tools)
        think = self._think_flag(_resolve_effort(reasoning_effort, self._default_effort))
        if think is not None:
            payload["think"] = think

        settlement = await begin_stream_usage(
            store=usage_store,
            provider_name="ollama",
            model=model or self.model,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            session_id=session_id,
            agent_id=agent_id,
        )
        start = time.monotonic()

        content_parts: list[str] = []
        tool_calls: list[dict] = []
        saw_terminal = False
        resolved_model = model or self.model
        usage: dict[str, int] = {}

        try:
            async with _stream_with_retry(self.client, "/api/chat", payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        # Ollama streams NDJSON; stray keep-alive lines are
                        # benign and must not fail the stream.
                        continue
                    if not isinstance(data, dict):
                        continue
                    if data.get("error"):
                        # Explicit error frame: fail honestly instead of
                        # reporting a truncated stream as success.
                        raise ProviderError(
                            f"Ollama stream error for {model or self.model}: {data['error']}"
                        )

                    message = data.get("message", {})
                    content = message.get("content", "")
                    if content:
                        content_parts.append(content)
                        yield StreamEvent(type="text", content=content)

                    # Ollama streaming tool calls
                    tc = message.get("tool_calls", [])
                    if tc:
                        for call in tc:
                            if isinstance(call, dict):
                                fn = call.get("function", {}) or {}
                                args = fn.get("arguments", "")
                                if isinstance(args, dict):
                                    # Normalize structured args to a string so
                                    # downstream json.loads / concat keeps working.
                                    call = {
                                        **call,
                                        "function": {**fn, "arguments": json.dumps(args)},
                                    }
                                elif not args:
                                    # Zero-argument tool: never leave "" for
                                    # json.loads on the continuation round.
                                    call = {
                                        **call,
                                        "function": {**fn, "arguments": "{}"},
                                    }
                            tool_calls.append(call)

                    if data.get("done"):
                        saw_terminal = True
                        if isinstance(data.get("model"), str) and data["model"]:
                            resolved_model = data["model"]
                        for source, target in (
                            ("prompt_eval_count", "prompt_tokens"),
                            ("eval_count", "completion_tokens"),
                        ):
                            value = data.get(source)
                            if type(value) is int and value >= 0:
                                usage[target] = value
                        if "prompt_tokens" in usage and "completion_tokens" in usage:
                            usage["total_tokens"] = (
                                usage["prompt_tokens"] + usage["completion_tokens"]
                            )
                        break
            if not saw_terminal:
                # A clean EOF without a ``done: true`` frame is a truncation:
                # partial text and tool calls must not be reported as a
                # successful completion.
                raise ProviderError(
                    f"Ollama stream ended without a terminal done frame for {model or self.model}"
                )
        except BaseException as e:
            await fail_stream(
                settlement,
                provider_name="ollama",
                audit_model=model or self.model,
                resolved_model=resolved_model,
                started=start,
                error=e,
            )
            raise

        response = await complete_stream(
            settlement,
            provider_name="ollama",
            requested_model=model or self.model,
            resolved_model=resolved_model,
            messages=messages,
            tools=tools,
            content="".join(content_parts),
            tool_calls=tool_calls,
            usage=parse_ollama_usage(usage.get("prompt_tokens"), usage.get("completion_tokens")),
            started=start,
        )
        yield StreamEvent(type="done", response=response)

    async def close(self) -> None:
        # Close the shared client (it will be recreated if needed)
        await self.client.aclose()
