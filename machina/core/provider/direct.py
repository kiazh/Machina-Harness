"""OpenAI-compatible direct transport for every PROVIDER_SPECS family."""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from machina.core.config import config
from machina.core.exceptions import ProviderError, ValidationError
from machina.core.metrics import record_llm_call as _record_llm_call
from machina.core.models import LLMResponse, StreamEvent, ToolDefinition
from machina.core.provider._log import logger
from machina.core.provider.audit import audit_log
from machina.core.provider.base import LLMProvider
from machina.core.provider.caches import _cache_get, _cache_key, _cache_put, _caller_identity
from machina.core.provider.rate_limit import RateLimitBinding
from machina.core.provider.reasoning import normalize_reasoning_effort
from machina.core.provider.specs import ProviderSpec
from machina.core.provider.streaming import (
    OpenAIStreamState,
    begin_stream_usage,
    complete_stream,
    fail_stream,
    openai_stream_events,
)
from machina.core.provider.thinking import effective_thinking, effort_payload, session_headers
from machina.core.provider.transport import (
    _MAX_TRANSPORT_RETRIES,
    ReservationSettlement,
    TruncatedStreamError,
    _is_retryable_transport_error,
    _post_with_retry,
    _stream_with_retry,
    _tools_payload,
    _transport_retry_delay,
    _truncated_stream_error,
    _validate_messages,
    _validate_params,
)
from machina.core.provider.usage_map import parse_openai_usage
from machina.core.usage import usage_store


class DirectProvider(LLMProvider, RateLimitBinding):
    """OpenAI-compatible chat API for a single vendor (see PROVIDER_SPECS)."""

    owns_usage_reservation = True

    def __init__(
        self,
        spec: ProviderSpec,
        api_key: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        extra_headers: dict[str, str] | None = None,
        default_thinking: bool | None = None,
        read_timeout: float | None = None,
    ) -> None:
        self.spec = spec
        self._default_thinking = default_thinking
        self.api_key = api_key or config.get(spec.config_key) or ""
        headers = {"Content-Type": "application/json"}
        if extra_headers:
            headers.update(extra_headers)
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        elif spec.requires_key:
            # Hosted vendors fail fast on a missing key. Keyless local
            # endpoints (custom spec) simply send no Authorization header.
            raise ValidationError(f"{spec.api_key_env} not set")
        self.model = model or spec.default_model
        self._default_effort = normalize_reasoning_effort(reasoning_effort, provider=spec.name)
        self._rate_limit_key = spec.name
        # Reasoning-heavy benchmark runs (e.g. max effort) can exceed the
        # vendor's normal read budget; callers may widen it without changing
        # the shared provider spec.
        timeout = (
            float(read_timeout)
            if read_timeout is not None
            else getattr(spec, "read_timeout", 300.0)
        )
        self.client = httpx.AsyncClient(
            base_url=spec.base_url,
            headers=headers,
            # Reasoning models can take over two minutes after a tool result.
            # The provider spec may lower the body-read budget for a fast
            # subscription route so a stalled stream fails instead of holding
            # the turn for five minutes.
            timeout=httpx.Timeout(timeout, connect=15.0),
        )

    def _effort_payload(
        self, reasoning_effort: str | None, model: str | None = None
    ) -> dict[str, Any]:
        return effort_payload(self, reasoning_effort, model or self.model)

    @property
    def supports_thinking_toggle(self) -> bool:
        return self.spec.name == "opencode-go" and self.model == "deepseek-v4.1-flash"

    def _cache_key_for(self, messages, tools, model: str, request=None, identity=None) -> str:
        # Namespace by provider so identical model ids on two vendors can't
        # collide, and by endpoint + credential generation so a provider
        # updated to another base URL (or with a rotated key) can never be
        # answered from the previous endpoint's cached body within the TTL
        # (review round 3, F6). The credential enters only as a short digest.
        endpoint = str(self.spec.base_url or "").rstrip("/")
        credential = hashlib.sha256((self.api_key or "").encode("utf-8")).hexdigest()[:16]
        scope = f"{self.spec.name}:{endpoint}:{credential}:{model}"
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
        thinking: bool | None = None,
    ) -> LLMResponse:
        _validate_messages(messages)
        _validate_params(temperature, max_tokens)
        thinking = effective_thinking(self, thinking)
        model = model or self.model
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            **(self._effort_payload(reasoning_effort, model) if thinking is not False else {}),
        }
        if thinking is not None:
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
        if tools:
            payload["tools"] = _tools_payload(tools)

        ckey = self._cache_key_for(
            messages, tools, model, payload, _caller_identity(session_id, agent_id)
        )
        cached = _cache_get(ckey)
        if cached is not None:
            logger.debug("cache hit for %s model=%s", self.spec.name, model)
            return cached
        await self._rate_limiter.acquire()

        audit_log(
            "llm_call_start", provider=self.spec.name, model=model, message_count=len(messages)
        )

        reservation_id = None
        if not usage_reserved and session_id is not None and agent_id is not None:
            reservation_id = await usage_store.reserve(
                session_id, agent_id, self.spec.name, model, messages, tools or [], max_tokens
            )
        settlement = ReservationSettlement(reservation_id, usage_store)

        start = time.monotonic()
        try:
            resp = await _post_with_retry(
                self.client,
                "/chat/completions",
                payload,
                headers=session_headers(self.spec.name, session_id),
                retry_429=self.spec.name != "kiro",
            )
            if self.spec.name == "kiro" and resp.status_code in (402, 429):
                raise ProviderError(
                    f"Kiro usage limit reached (HTTP {resp.status_code}): "
                    f"{resp.text[:500] or 'monthly quota exhausted'}"
                )
            resp.raise_for_status()
            data = resp.json()
        except BaseException as e:
            duration_ms = (time.monotonic() - start) * 1000
            _record_llm_call(model, duration_ms, is_error=True)
            await settlement.fail()
            if not isinstance(e, Exception):
                raise
            audit_log("llm_call_error", provider=self.spec.name, model=model, error=str(e))
            raise

        duration_ms = (time.monotonic() - start) * 1000
        choices = data.get("choices")
        if not choices or not isinstance(choices, list):
            error = data.get("error") or {}
            detail = error.get("message") if isinstance(error, dict) else str(error)
            message = (
                f"provider returned no choices for {model}: {detail or data or 'empty response'}"
            )
            _record_llm_call(model, duration_ms, is_error=True)
            await settlement.fail()
            audit_log("llm_call_error", provider=self.spec.name, model=model, error="no_choices")
            raise ProviderError(message)

        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content", "")
        tool_calls = message.get("tool_calls", []) or []
        usage = parse_openai_usage(data.get("usage", {}))

        _record_llm_call(
            data.get("model", model),
            duration_ms,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
        )
        await settlement.settle(usage, model=data.get("model", model))
        audit_log(
            "llm_call_complete",
            provider=self.spec.name,
            model=data.get("model", model),
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            tool_calls=len(tool_calls),
        )
        response = LLMResponse(
            content=content,
            model=data.get("model", model),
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
        thinking: bool | None = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream completion via SSE — yields text deltas as they arrive."""
        _validate_messages(messages)
        _validate_params(temperature, max_tokens)
        thinking = effective_thinking(self, thinking)
        await self._rate_limiter.acquire()

        model = model or self.model
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            **self._effort_payload(reasoning_effort, model),
        }
        if thinking is not None:
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
        # stream_options.include_usage is only sent for vendors whose docs
        # confirm it — others 400 on the param.
        if self.spec.stream_usage:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = _tools_payload(tools)

        settlement = await begin_stream_usage(
            store=usage_store,
            provider_name=self.spec.name,
            model=model,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            session_id=session_id,
            agent_id=agent_id,
        )
        start = time.monotonic()
        state = OpenAIStreamState(resolved_model=model)
        try:
            transport_attempt = 0
            while True:
                emitted = False
                try:
                    async with _stream_with_retry(
                        self.client,
                        "/chat/completions",
                        payload,
                        headers=session_headers(self.spec.name, session_id),
                        retry_429=self.spec.name != "kiro",
                        # This loop owns the whole attempt (open + body), so the
                        # helper must not multiply the transport retry budget.
                        transport_retries=0,
                    ) as resp:
                        if self.spec.name == "kiro" and resp.status_code in (402, 429):
                            detail = (await resp.aread()).decode("utf-8", "replace")[:500]
                            raise ProviderError(
                                f"Kiro usage limit reached (HTTP {resp.status_code}): "
                                f"{detail or 'monthly quota exhausted'}"
                            )
                        resp.raise_for_status()
                        async for event in openai_stream_events(resp, state):
                            # Mark before handing the event out: once the caller
                            # has it, replaying the stream would duplicate text.
                            emitted = True
                            yield event
                    if not state.saw_terminal:
                        raise _truncated_stream_error(self.spec.name, state.resolved_model)
                    if state.truncated:
                        raise _truncated_stream_error(self.spec.name, state.resolved_model)
                    break
                except Exception as exc:
                    # A TLS/socket failure before the first event may be a stale
                    # keepalive connection: retry from scratch on a fresh socket.
                    # httpcore closes the failed connection, so the next open
                    # cannot reuse it. Anything after output is never replayed.
                    truncated = isinstance(exc, TruncatedStreamError)
                    # A read timeout before the first event is a stalled
                    # connection, not partial output. One fresh-socket retry is
                    # safe; a second timeout is reported to the turn instead of
                    # holding it for another full read budget.
                    timeout_before_output = (
                        isinstance(exc, httpx.ReadTimeout) and not emitted and transport_attempt < 1
                    )
                    if (
                        emitted
                        or transport_attempt >= _MAX_TRANSPORT_RETRIES
                        or not (
                            truncated or timeout_before_output or _is_retryable_transport_error(exc)
                        )
                    ):
                        raise
                    delay = _transport_retry_delay(transport_attempt)
                    transport_attempt += 1
                    logger.warning(
                        "%s (%s, provider=%s, model=%s), retrying from scratch in "
                        "%.1fs (attempt %d/%d).",
                        "truncated stream before output"
                        if truncated
                        else "stream read timeout before output"
                        if timeout_before_output
                        else "transient stream transport error",
                        type(exc).__name__,
                        self.spec.name,
                        state.resolved_model,
                        delay,
                        transport_attempt,
                        _MAX_TRANSPORT_RETRIES,
                    )
                    await asyncio.sleep(delay)
                    # Discard any partial decode state so a failed attempt
                    # cannot contaminate the retried stream.
                    state = OpenAIStreamState(resolved_model=model)
        except BaseException as exc:
            # GeneratorExit/CancelledError are BaseException: settle before
            # re-raising so an early close cannot strand the reservation.
            await fail_stream(
                settlement,
                provider_name=self.spec.name,
                audit_model=model,
                resolved_model=state.resolved_model,
                started=start,
                error=exc,
            )
            raise

        response = await complete_stream(
            settlement,
            provider_name=self.spec.name,
            requested_model=model,
            resolved_model=state.resolved_model,
            messages=messages,
            tools=tools,
            content="".join(state.content_parts),
            tool_calls=state.tool_calls(),
            usage=parse_openai_usage(state.stream_usage),
            started=start,
            missing_usage="estimate",
            total_tokens="sum",
        )
        yield StreamEvent(type="done", response=response)

    async def close(self) -> None:
        await self.client.aclose()
