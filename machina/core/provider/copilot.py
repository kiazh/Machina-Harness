"""GitHub Copilot subscription provider — the Copilot API, no API key required.

Speaks the OpenAI-compatible endpoint the Copilot CLI / VS Code use against
``https://api.githubcopilot.com`` with the user's GitHub token (see
:mod:`machina.security.copilot_auth`). Wire facts confirmed live on
2026-10-14 (see ``internal/docs/verification/proofs/oauth_research_2026-10-14/``):

* The API accepts the GitHub OAuth token directly as
  ``Authorization: Bearer <gho_…>``. For ``ghu_`` device-flow tokens the
  short-lived ``copilot_internal/v2/token`` session exchange is used (see
  :func:`machina.security.copilot_auth.resolve_session`) so the API honors
  the VS Code identity headers and model entitlement; a failed exchange falls
  back to the raw token. The legacy exchange still answers HTTP 403 for
  OAuth-app tokens, so those are sent raw.
* Requests self-identify with ``Copilot-Integration-Id``, ``Editor-Version``,
  ``User-Agent``, ``Openai-Intent`` and ``x-initiator`` (the same headers VS
  Code's Copilot Chat sends); ``Accept: text/event-stream`` selects SSE.
* The model menu is per-account: ``GET /models`` lists what the seat serves
  and an unserved id fails with a typed ``copilot_model_not_supported`` error
  naming the fix. Model availability is checked live, not hardcoded.
* A clean EOF without ``[DONE]`` or a ``finish_reason`` raises the typed
  truncated-stream error (same discipline as the other transports).

Credential resolution order: ``~/.machina/auth/copilot.json`` -> import from
``gh auth token`` (read-only; the gh store is never modified) ->
:class:`CopilotAuthError` with the login hint. There is no refresh: the
GitHub token is long-lived and a revoked one surfaces as a typed 401.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import httpx

from machina import __version__
from machina.core.background_tasks import joined_teardown
from machina.core.exceptions import ProviderError, RateLimitError, ValidationError
from machina.core.models import LLMResponse, StreamEvent, ToolDefinition
from machina.core.provider.base import LLMProvider
from machina.core.provider.rate_limit import RateLimitBinding
from machina.core.provider.streaming import (
    OpenAIStreamState,
    begin_stream_usage,
    complete_stream,
    fail_stream,
    openai_stream_events,
)
from machina.core.provider.transport import (
    _tools_payload,
    _truncated_stream_error,
    _validate_messages,
    _validate_params,
)
from machina.core.provider.usage_map import parse_openai_usage
from machina.core.usage import usage_store
from machina.security import copilot_auth

_PROVIDER_NAME = "copilot"
_DEFAULT_BASE_URL = "https://api.githubcopilot.com"
# The VS Code Copilot Chat identity; probed live on 2026-10-14.
_UA = "GitHubCopilotChat/0.26.7"
_EDITOR_VERSION = "vscode/1.104.1"
_INTEGRATION_ID = "vscode-chat"


def _rate_limit_error(model: str) -> RateLimitError:
    """Copilot seat quota exhausted (429). Credentials stay valid."""
    return RateLimitError(
        f"Copilot usage limit reached (HTTP 429) for {model}; the GitHub credential is "
        "still valid. Retry after the usage window resets.",
        reset_at=None,
    )


class _ToolCallAccumulator:
    """Accumulate OpenAI streaming tool-call deltas, indexed like the wire."""

    def __init__(self) -> None:
        self._calls: dict[int, dict[str, str]] = {}
        self._order: list[int] = []

    def add(self, index: int, delta: dict[str, Any]) -> None:
        entry = self._calls.get(index)
        if entry is None:
            entry = {"id": "", "name": "", "arguments": ""}
            self._calls[index] = entry
            self._order.append(index)
        call_id = delta.get("id")
        if isinstance(call_id, str) and call_id:
            entry["id"] = call_id
        function = delta.get("function") if isinstance(delta.get("function"), dict) else {}
        name = function.get("name")
        if isinstance(name, str) and name:
            entry["name"] = name
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        if isinstance(arguments, str) and arguments:
            entry["arguments"] += arguments

    def result(self) -> list[dict[str, Any]]:
        calls: list[dict[str, Any]] = []
        for index in self._order:
            entry = self._calls[index]
            if not entry["name"]:
                continue
            calls.append(
                {
                    "id": entry["id"] or f"call_{index}",
                    "type": "function",
                    "function": {
                        "name": entry["name"],
                        "arguments": entry["arguments"] or "{}",
                    },
                }
            )
        return calls


class CopilotProvider(LLMProvider, RateLimitBinding):
    """OpenAI-compatible Copilot API over the user's Copilot subscription."""

    owns_usage_reservation = True
    DEFAULT_MODEL = "gpt-6.1-sol"  # live Copilot catalog, 2026-10-15

    def __init__(
        self,
        model: str | None = None,
        reasoning_effort: str | None = None,
        *,
        auth_path: str | None = None,
        base_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = self._normalize_model(model) or self.DEFAULT_MODEL
        self._rate_limit_key = _PROVIDER_NAME
        self._auth_path = auth_path
        override = base_url or os.environ.get("MACHINA_COPILOT_BASE_URL", "").strip().rstrip("/")
        self._base_url_override = override or ""
        base = override or _DEFAULT_BASE_URL
        self.client = httpx.AsyncClient(
            base_url=base,
            headers={
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
                "User-Agent": _UA,
                "Copilot-Integration-Id": _INTEGRATION_ID,
                "Editor-Version": _EDITOR_VERSION,
                "Openai-Intent": "conversation-edits",
                "x-initiator": "agent",
            },
            transport=transport,
            timeout=httpx.Timeout(300.0, connect=15.0),
        )

    @staticmethod
    def _normalize_model(model: str | None) -> str:
        """Accept bare model ids and ``copilot/``-prefixed ids."""
        name = str(model or "").strip()
        if name.lower().startswith("copilot/"):
            return name[len("copilot/") :]
        return name

    async def _resolve_tokens(self) -> dict[str, Any]:
        return await asyncio.to_thread(copilot_auth.resolve_tokens, path=self._auth_path)

    def _headers(self, tokens: dict[str, Any]) -> dict[str, str]:
        return {"Authorization": f"Bearer {tokens['token']}"}

    @staticmethod
    def _identity_headers() -> dict[str, str]:
        return {
            "User-Agent": _UA,
            "Editor-Version": _EDITOR_VERSION,
            "Copilot-Integration-Id": _INTEGRATION_ID,
        }

    def _payload(
        self,
        messages: list[dict[str, Any]],
        model: str,
        temperature: float,
        max_tokens: int,
        tools: list[ToolDefinition] | None,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if tools:
            payload["tools"] = _tools_payload(tools)
            payload["tool_choice"] = "auto"
        return payload

    def _model_not_supported(self, body: str, model: str) -> ProviderError:
        return ProviderError(
            f"copilot model {model!r} is not served for this GitHub account "
            f"(HTTP 400 model_not_supported). Pick a model the seat serves "
            f"(the account's menu is on GET /models): {body[:200]}"
        )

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
        usage_reserved: bool = False,
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream a Copilot chat completion as Machina StreamEvents."""
        del reasoning_effort  # the Copilot API exposes no effort knob
        _validate_messages(messages)
        _validate_params(temperature, max_tokens)
        await self._rate_limiter.acquire()

        resolved_model = model or self.model
        resolved_model = self._normalize_model(resolved_model)
        if not resolved_model:
            raise ValidationError("copilot provider requires a model id")
        payload = self._payload(messages, resolved_model, temperature, max_tokens, tools, True)
        settlement = await begin_stream_usage(
            store=usage_store,
            provider_name=_PROVIDER_NAME,
            model=resolved_model,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            session_id=session_id,
            agent_id=agent_id,
            usage_reserved=usage_reserved,
        )

        accumulator = _ToolCallAccumulator()
        state = OpenAIStreamState(resolved_model=resolved_model)
        start = time.monotonic()
        try:
            tokens = await self._resolve_tokens()
            raw_token = str(tokens.get("token") or "").strip()
            auth_token = raw_token
            request_url = "/chat/completions"
            if not getattr(self, "_base_url_override", ""):
                session = await asyncio.to_thread(
                    copilot_auth.resolve_session,
                    tokens,
                    headers=self._identity_headers(),
                )
                auth_token = str(session.get("token") or raw_token)
                if session.get("session") and session.get("api_base"):
                    request_url = f"{str(session['api_base']).rstrip('/')}/chat/completions"
            async with self.client.stream(
                "POST",
                request_url,
                json=payload,
                headers=self._headers({"token": auth_token}),
            ) as response:
                if response.status_code == 401:
                    await response.aread()
                    raise copilot_auth.CopilotAuthError(
                        f"Copilot rejected the stored GitHub credential (HTTP 401) for "
                        f"{resolved_model}; {copilot_auth.LOGIN_HINT}",
                        code="copilot_unauthorized",
                    )
                if response.status_code == 403:
                    body = (await response.aread()).decode("utf-8", "replace")[:300]
                    raise ProviderError(
                        f"copilot provider HTTP 403 for {resolved_model}: the GitHub "
                        f"account may not have a Copilot seat ({body})"
                    )
                if response.status_code == 429:
                    await response.aread()
                    raise _rate_limit_error(resolved_model)
                if response.status_code == 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:400]
                    if "model_not_supported" in body or "not supported" in body:
                        raise self._model_not_supported(body, resolved_model)
                    raise ProviderError(f"copilot provider HTTP 400 for {resolved_model}: {body}")
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", "replace")[:300]
                    raise ProviderError(
                        f"copilot provider HTTP {response.status_code} for {resolved_model}: {body}"
                    )
                async for event in openai_stream_events(
                    response,
                    state,
                    add_tool_call=accumulator.add,
                    stop_on_done=False,
                    track_model=False,
                ):
                    yield event
            if not state.saw_terminal:
                raise _truncated_stream_error(_PROVIDER_NAME, resolved_model)
            if state.truncated:
                raise _truncated_stream_error(_PROVIDER_NAME, resolved_model)
        except BaseException as exc:
            await fail_stream(
                settlement,
                provider_name=_PROVIDER_NAME,
                audit_model=resolved_model,
                resolved_model=resolved_model,
                started=start,
                error=exc,
            )
            raise

        response_obj = await complete_stream(
            settlement,
            provider_name=_PROVIDER_NAME,
            requested_model=resolved_model,
            resolved_model=resolved_model,
            messages=messages,
            tools=tools,
            content="".join(state.content_parts),
            tool_calls=accumulator.result(),
            usage=parse_openai_usage(state.stream_usage),
            started=start,
            missing_usage="estimate",
            total_tokens="max",
            audit_model=resolved_model,
            debug_label="copilot",
            raw={"provider": _PROVIDER_NAME, "version": __version__},
        )
        yield StreamEvent(type="done", response=response_obj)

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
        """Non-streaming call: drain the stream and return the terminal response."""
        response: LLMResponse | None = None
        async with joined_teardown(
            stream=self.stream_complete(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=tools,
                reasoning_effort=reasoning_effort,
                session_id=session_id,
                agent_id=agent_id,
                usage_reserved=usage_reserved,
            )
        ) as events:
            async for event in events:
                if event.type == "done" and isinstance(event.response, LLMResponse):
                    response = event.response
        if response is None:
            raise ProviderError("copilot stream produced no terminal response")
        return response

    async def close(self) -> None:
        await self.client.aclose()
