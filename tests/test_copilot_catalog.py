"""Copilot subscription catalog, session exchange, and sign-in catalog audit."""

from __future__ import annotations

import json

import httpx
import pytest

from machina.core.provider import copilot_catalog
from machina.core.provider.copilot import CopilotProvider
from machina.gateway.features import providers_feature as feature
from machina.security import copilot_auth


class _Gateway:
    provider = "deepseek"
    model = "deepseek-v4-flash"

    def require_db(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _clean_copilot_caches():
    copilot_auth.clear_session_cache()
    copilot_catalog.clear_catalog_cache()
    yield
    copilot_auth.clear_session_cache()
    copilot_catalog.clear_catalog_cache()


def _live_payload() -> dict:
    return {
        "data": [
            {
                "id": "claude-sonnet-5.5",
                "name": "Claude Sonnet 5.5",
                "vendor": "Anthropic",
                "preview": False,
                "model_picker_enabled": False,
                "policy": {"state": "enabled"},
                "supported_endpoints": ["/v1/messages", "/chat/completions"],
                "billing": {"restricted_to": ["pro", "pro_plus", "max"]},
                "capabilities": {
                    "type": "chat",
                    "family": "claude-sonnet",
                    "limits": {
                        "max_context_window_tokens": 1_000_000,
                        "max_prompt_tokens": 1_000_000,
                        "max_output_tokens": 128_000,
                    },
                    "supports": {
                        "tool_calls": True,
                        "reasoning_effort": ["low", "medium", "high"],
                    },
                },
            },
            {
                "id": "gpt-6.1-sol",
                "name": "GPT-6.1 Sol",
                "vendor": "OpenAI",
                "policy": {"state": "disabled"},
                "supported_endpoints": ["/responses"],
                "billing": {"restricted_to": ["pro_plus", "max"]},
                "capabilities": {
                    "type": "chat",
                    "limits": {
                        "max_context_window_tokens": 1_050_000,
                        "max_output_tokens": 128_000,
                    },
                    "supports": {"tool_calls": True, "reasoning_effort": ["high"]},
                },
            },
            {
                "id": "responses-only",
                "name": "Responses Only",
                "vendor": "OpenAI",
                "policy": {"state": "enabled"},
                "supported_endpoints": ["/responses"],
                "capabilities": {
                    "type": "chat",
                    "limits": {
                        "max_context_window_tokens": 400_000,
                        "max_output_tokens": 128_000,
                    },
                    "supports": {"tool_calls": True},
                },
            },
            {
                "id": "claude-haiku-4.5",
                "name": "Claude Haiku 4.5",
                "vendor": "Anthropic",
                "policy": {"state": "enabled"},
                "supported_endpoints": ["/chat/completions", "/v1/messages"],
                "billing": {"token_prices": {"default": {"input_price": 100, "output_price": 500}}},
                "capabilities": {
                    "type": "chat",
                    "limits": {"max_context_window_tokens": 200_000, "max_output_tokens": 32_000},
                    "supports": {"tool_calls": True},
                },
            },
            {
                "id": "gpt-4o",
                "name": "GPT-4o",
                "vendor": "Azure OpenAI",
                "policy": None,
                "supported_endpoints": None,
                "billing": {"token_prices": {"default": {"input_price": 0, "output_price": 0}}},
                "capabilities": {
                    "type": "chat",
                    "limits": {"max_context_window_tokens": 128_000, "max_output_tokens": 4_096},
                    "supports": {"tool_calls": True},
                },
            },
            {
                "id": "experimental-preview",
                "name": "Experimental",
                "vendor": "Experimental",
                "preview": True,
                "policy": {"state": "enabled"},
                "supported_endpoints": ["/chat/completions"],
                "capabilities": {
                    "type": "chat",
                    "limits": {"max_context_window_tokens": 128_000, "max_output_tokens": 4_096},
                    "supports": {"tool_calls": True},
                },
            },
            {
                "id": "text-embedding-3-small",
                "name": "Embeddings",
                "capabilities": {"type": "embeddings"},
            },
        ]
    }


def test_normalize_payload_filters_and_maps_copilot_rows() -> None:
    rows = copilot_catalog.normalize_payload(_live_payload(), sku="pro")
    ids = [row["id"] for row in rows]
    assert ids == ["claude-sonnet-5.5", "claude-haiku-4.5", "gpt-4o"]

    sonnet = rows[0]
    assert sonnet["displayName"] == "Claude Sonnet 5.5"
    assert sonnet["description"] == "Anthropic"
    assert sonnet["contextWindow"] == 1_000_000
    assert sonnet["maxOutputTokens"] == 128_000
    assert sonnet["efforts"] == ["low", "medium", "high"]
    assert sonnet["tools"] is True
    assert sonnet["reasoning"] is True
    assert sonnet["source"] == "copilot"

    legacy = rows[-1]
    assert legacy["contextWindow"] == 128_000
    assert legacy["efforts"] == []


def test_normalize_payload_applies_plan_and_free_price_gates() -> None:
    rows = copilot_catalog.normalize_payload(_live_payload(), sku="free_educational_quota")
    assert [row["id"] for row in rows] == ["gpt-4o"]

    # A pro_plus SKU unlocks the plan-restricted Claude row.
    pro_plus = copilot_catalog.normalize_payload(_live_payload(), sku="pro_plus")
    assert "claude-sonnet-5.5" in [row["id"] for row in pro_plus]


@pytest.mark.asyncio
async def test_copilot_picker_fast_serves_cache_without_network(monkeypatch) -> None:
    cached = [{"id": "gpt-4o", "displayName": "GPT-4o"}]
    monkeypatch.setattr(copilot_catalog, "cached_models", lambda **_kwargs: cached)
    monkeypatch.setattr(
        copilot_catalog,
        "fetch_models",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("fast path touched network")),
    )

    result = await feature._copilot_models("copilot", False, fast=True)

    assert result["source"] == "cache"
    assert result["models"] == cached
    assert result["fetchError"] is None


@pytest.mark.asyncio
async def test_copilot_picker_cold_signed_in_uses_bundled_fallback(monkeypatch) -> None:
    monkeypatch.setattr(copilot_catalog, "cached_models", lambda **_kwargs: None)
    monkeypatch.setattr(copilot_auth, "resolve_tokens", lambda **_kwargs: {"token": "ghu_x"})
    monkeypatch.setattr(
        copilot_catalog,
        "fallback_models",
        lambda: [{"id": "gpt-6.1-sol", "displayName": "GPT-6.1 Sol"}],
    )

    result = await feature._copilot_models("copilot", False, fast=True)

    assert result["source"] == "fallback"
    assert [row["id"] for row in result["models"]] == ["gpt-6.1-sol"]


@pytest.mark.asyncio
async def test_copilot_picker_signed_out_stays_empty(monkeypatch) -> None:
    monkeypatch.setattr(copilot_catalog, "cached_models", lambda **_kwargs: None)

    def missing(**_kwargs):
        raise copilot_auth.CopilotAuthError("not signed in", code="copilot_auth_missing")

    monkeypatch.setattr(copilot_auth, "resolve_tokens", missing)
    monkeypatch.setattr(copilot_catalog, "fetch_models", missing)

    result = await feature._copilot_models("copilot", False, fast=True)

    assert result["source"] == "none"
    assert result["models"] == []


@pytest.mark.asyncio
async def test_copilot_models_list_fetches_live_and_falls_back_on_failure(monkeypatch) -> None:
    live = [{"id": "gpt-4o", "displayName": "GPT-4o"}]
    monkeypatch.setattr(copilot_catalog, "fetch_models", lambda **_kwargs: live)
    result = await feature.models_list(_Gateway(), {"provider": "copilot"})
    assert result["provider"] == "copilot"
    assert result["source"] == "live"
    assert result["models"] == live

    monkeypatch.setattr(copilot_catalog, "cached_models", lambda **_kwargs: None)
    monkeypatch.setattr(copilot_auth, "resolve_tokens", lambda **_kwargs: {"token": "ghu_x"})
    monkeypatch.setattr(
        copilot_catalog,
        "fallback_models",
        lambda: [{"id": "claude-haiku-4.5", "displayName": "Claude Haiku 4.5"}],
    )
    monkeypatch.setattr(
        copilot_catalog,
        "fetch_models",
        lambda **_kwargs: (_ for _ in ()).throw(copilot_catalog.CopilotCatalogError("HTTP 503")),
    )
    fallback = await feature.models_list(_Gateway(), {"provider": "copilot", "refresh": True})
    assert fallback["source"] == "fallback"
    assert fallback["fetchError"] == "HTTP 503"
    assert [row["id"] for row in fallback["models"]] == ["claude-haiku-4.5"]


def _exchange_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_resolve_session_exchanges_ghu_tokens_and_caches_the_result() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert str(request.url) == copilot_auth.TOKEN_EXCHANGE_URL
        assert request.headers["authorization"] == "token ghu_device"
        return httpx.Response(
            200,
            json={
                "token": "tid=session",
                "expires_at": 2_000_000_000,
                "sku": "pro",
                "endpoints": {"api": "https://api.individual.githubcopilot.com"},
            },
        )

    with _exchange_client(handler) as client:
        session = copilot_auth.resolve_session(
            {"token": "ghu_device"}, client=client, now=1_000_000.0
        )
        assert session["session"] is True
        assert session["token"] == "tid=session"
        assert session["api_base"] == "https://api.individual.githubcopilot.com"
        assert session["sku"] == "pro"
        # A second call inside the cache window performs no exchange request.
        again = copilot_auth.resolve_session(
            {"token": "ghu_device"}, client=client, now=1_000_100.0
        )
        assert again["token"] == "tid=session"
    assert len(seen) == 1


def test_resolve_session_keeps_raw_tokens_for_oauth_app_tokens() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise AssertionError("gho tokens must not attempt the session exchange")

    with _exchange_client(fail) as client:
        session = copilot_auth.resolve_session({"token": "gho_oauth"}, client=client)
    assert session["session"] is False
    assert session["token"] == "gho_oauth"
    assert session["api_base"] == copilot_auth.DEFAULT_API_BASE_URL


def test_resolve_session_falls_back_to_raw_token_when_exchange_fails() -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(403, json={"message": "forbidden"})

    with _exchange_client(handler) as client:
        first = copilot_auth.resolve_session(
            {"token": "ghu_device"}, client=client, now=1_000_000.0
        )
        second = copilot_auth.resolve_session(
            {"token": "ghu_device"}, client=client, now=1_000_010.0
        )
    assert first["session"] is False
    assert first["token"] == "ghu_device"
    assert second["token"] == "ghu_device"
    assert calls["count"] == 1


@pytest.mark.asyncio
async def test_copilot_provider_uses_the_session_token_and_api_base(monkeypatch, tmp_path) -> None:
    store = tmp_path / "copilot.json"
    copilot_auth.save_tokens({"token": "ghu_test"}, store)
    monkeypatch.setenv(copilot_auth.AUTH_FILE_ENV, str(store))
    monkeypatch.delenv("MACHINA_COPILOT_BASE_URL", raising=False)
    monkeypatch.setattr(
        copilot_auth,
        "resolve_session",
        lambda tokens, **_kwargs: {
            "token": "tid=session",
            "api_base": "https://api.individual.githubcopilot.com",
            "sku": "pro",
            "session": True,
            "expires_at": 2_000_000_000.0,
        },
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == "api.individual.githubcopilot.com"
        assert request.url.path == "/chat/completions"
        assert request.headers["authorization"] == "Bearer tid=session"
        body = "".join(
            "data: " + json.dumps(chunk) + "\n\n"
            for chunk in (
                {"choices": [{"index": 0, "delta": {"content": "ok"}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            )
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    provider = CopilotProvider(model="gpt-4o", transport=httpx.MockTransport(handler))
    try:
        events = [
            event
            async for event in provider.stream_complete(
                [{"role": "user", "content": "hi"}], model="gpt-4o"
            )
        ]
    finally:
        await provider.close()
    assert seen, "provider made no request"
    done = events[-1].response
    assert done is not None and done.content == "ok"


def test_grok_catalog_includes_every_subscription_model() -> None:
    from machina.core.provider.models_dev import provider_models
    from machina.security.grok_auth import MODELS

    rows = provider_models("grok")
    ids = [row["id"] for row in rows]
    assert set(MODELS) <= set(ids)
    build_fast = next(row for row in rows if row["id"] == "grok-4.7-build-fast")
    assert build_fast["displayName"] == "Grok 4.7 Build Fast"
    assert build_fast["contextWindow"] == 500_000


@pytest.mark.asyncio
async def test_every_signin_option_has_its_own_catalog(monkeypatch) -> None:
    """Each /login account/proxy option resolves a non-empty catalog."""
    from machina.core import hermes_proxy
    from machina.core.provider import catalog, kiro_proxy, opencode_go_catalog

    catalog_model = catalog.CatalogModel(
        slug="gpt-6.1-sol",
        display_name="GPT-6.1 Sol",
        description="",
        visibility="list",
        priority=1,
        context_window=500_000,
        max_context_window=872_000,
        default_effort="high",
        advertised_efforts=("high",),
        supported_efforts=("high",),
        source="fallback",
    )
    monkeypatch.setattr(catalog, "cached_catalog", lambda *_args, **_kwargs: [catalog_model])
    monkeypatch.setattr(
        copilot_catalog,
        "cached_models",
        lambda **_kwargs: [{"id": "gpt-4o", "displayName": "GPT-4o"}],
    )
    monkeypatch.setattr(
        hermes_proxy,
        "cached_models",
        lambda: [{"id": "nous-hermes-5", "displayName": "Hermes"}],
    )

    catalogs: dict[str, list[dict]] = {}
    for provider in (
        "chatgpt",
        "grok",
        "copilot",
        "claude-code",
        "opencode-go",
        "kiro",
        "hermes",
    ):
        result = await feature.models_list(_Gateway(), {"provider": provider, "fast": True})
        assert result["provider"] == provider
        assert result["models"], f"{provider} has no catalog"
        catalogs[provider] = result["models"]
    assert all(row.get("id") for rows in catalogs.values() for row in rows)
    assert opencode_go_catalog.cached_models()
    assert kiro_proxy.fallback_models()


def test_cli_providers_models_lists_copilot_catalog(monkeypatch) -> None:
    from typer.testing import CliRunner

    from machina.cli.providers import app as providers_app

    monkeypatch.setattr(
        copilot_catalog,
        "fetch_models",
        lambda **_kwargs: [{"id": "gpt-4o", "displayName": "GPT-4o", "contextWindow": 128_000}],
    )
    result = CliRunner().invoke(providers_app, ["models", "copilot", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["provider"] == "copilot"
    assert payload["source"] == "live"
    assert [row["id"] for row in payload["models"]] == ["gpt-4o"]
