"""The model-picker catalog path must never wait on live discovery."""

import json

import httpx
import pytest
from typer.testing import CliRunner

from machina.cli.providers import app as providers_app
from machina.core.provider import catalog
from machina.gateway.features import providers_feature as feature


class _Gateway:
    provider = "deepseek"
    model = "deepseek-v4-flash"

    def require_db(self) -> None:
        pass


@pytest.mark.asyncio
async def test_chatgpt_fast_uses_cached_catalog_without_fetch(monkeypatch) -> None:
    cached = [
        catalog.CatalogModel(
            slug="gpt-6-luna",
            display_name="GPT-6 Luna",
            description="",
            visibility="list",
            priority=1,
            context_window=272_000,
            max_context_window=272_000,
            default_effort="high",
            advertised_efforts=("low", "high"),
            supported_efforts=("low", "high"),
            source="codex-cache",
        )
    ]

    def fail_fetch(**_kwargs):
        raise AssertionError("fast catalog path touched the network")

    monkeypatch.setattr(catalog, "cached_catalog", lambda: cached)
    monkeypatch.setattr(catalog, "fetch_catalog_for_account", fail_fetch)

    result = await feature._chatgpt_models("chatgpt", False, fast=True)

    assert result["source"] == "codex-cache"
    assert [entry["id"] for entry in result["models"]] == ["gpt-6-luna"]
    assert result["fetchError"] is None


@pytest.mark.asyncio
async def test_named_fast_returns_cached_rows_without_fetch(monkeypatch) -> None:
    entry = {
        "base_url": "http://127.0.0.1:9000/v1",
        "models": [{"id": "acme-1"}],
        "models_fetched_at": "2026-11-12T00:00:00Z",
    }

    def fail_fetch(*_args, **_kwargs):
        raise AssertionError("fast catalog path touched the network")

    monkeypatch.setattr(feature.store, "get_provider_entry", lambda _name: entry)
    monkeypatch.setattr(feature.store, "fetch_models", fail_fetch)

    result = await feature._named_models("acme", True, fast=True)

    assert result["source"] == "cache"
    assert result["models"] == [{"id": "acme-1"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_cli", [True, False])
async def test_named_empty_refresh_preserves_cached_models_and_default(
    monkeypatch, tmp_path, use_cli
):
    monkeypatch.setenv("MACHINA_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    feature.store.add_provider("acme", "http://127.0.0.1:9000/v1")
    cached = [{"id": "acme-1"}, {"id": "acme-2"}]
    feature.store.save_models("acme", cached)
    previous = feature.store.get_provider_entry("acme")
    monkeypatch.setattr(feature.store, "fetch_models", lambda *_args, **_kwargs: [])

    if use_cli:
        run = CliRunner().invoke(providers_app, ["models", "acme", "--refresh", "--json"])
        assert run.exit_code == 0, run.output
        result = json.loads(run.output)
    else:
        result = await feature.models_list(_Gateway(), {"provider": "acme", "refresh": True})
        assert result["source"] == "cache"

    assert result["fetchError"]
    assert result["models"] == cached
    assert feature.store.get_provider_entry("acme") == previous


@pytest.mark.asyncio
async def test_named_refresh_discards_results_from_a_replaced_endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINA_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    old_base = "http://127.0.0.1:9000/v1"
    new_base = "http://127.0.0.1:9001/v1"
    feature.store.add_provider("acme", old_base)
    feature.store.save_models("acme", [{"id": "old"}])

    def fetch(base_url, *, api_key):
        assert base_url == old_base
        feature.store.add_provider("acme", new_base)
        feature.store.save_models("acme", [{"id": "replacement"}])
        return [{"id": "stale"}]

    monkeypatch.setattr(feature.store, "fetch_models", fetch)

    result = await feature.models_list(_Gateway(), {"provider": "acme", "refresh": True})

    assert result["fetchError"]
    assert result["source"] == "cache"
    assert result["models"] == [{"id": "replacement"}]
    entry = feature.store.get_provider_entry("acme")
    assert entry["base_url"] == new_base
    assert entry["default_model"] == "replacement"


def test_named_catalog_discards_rows_without_string_model_ids():
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            json={"data": [None, 47, False, {"id": True}, {"id": ["x"]}, "acme-1"]},
        )
    )
    with httpx.Client(transport=transport) as client:
        models = feature.store.fetch_models("http://127.0.0.1:9000/v1", client=client)

    assert models == [{"id": "acme-1"}]


@pytest.mark.asyncio
async def test_kiro_fast_serves_cache_without_a_reachability_probe(monkeypatch) -> None:
    from machina.core.provider import kiro_proxy

    def fail_fetch(*_args, **_kwargs):
        raise AssertionError("fast catalog path touched the Kiro proxy")

    monkeypatch.setattr(
        kiro_proxy, "cached_models", lambda: [{"id": "auto"}, {"id": "claude-sonnet-5"}]
    )
    monkeypatch.setattr(kiro_proxy, "fetch_models", fail_fetch)

    result = await feature._kiro_models("kiro", False, fast=True)

    assert result["source"] == "cache"
    assert [entry["id"] for entry in result["models"]] == ["auto", "claude-sonnet-5"]


@pytest.mark.asyncio
async def test_kiro_fast_falls_back_offline_when_the_cache_is_cold(monkeypatch) -> None:
    from machina.core.provider import kiro_proxy

    monkeypatch.setattr(kiro_proxy, "cached_models", lambda: None)

    result = await feature._kiro_models("kiro", False, fast=True)

    assert result["source"] == "fallback"
    assert result["models"]


@pytest.mark.asyncio
async def test_models_list_fast_is_cache_only_and_explicit_refresh_wins(monkeypatch) -> None:
    seen: list[bool] = []

    async def fake_named(provider: str, refresh: bool, *, fast: bool = False):
        seen.append(fast)
        return feature._models_payload(provider, source="cache", models=[])

    monkeypatch.setattr(feature.store, "is_named_provider", lambda _name: True)
    monkeypatch.setattr(feature, "_named_models", fake_named)

    await feature.models_list(_Gateway(), {"provider": "acme", "fast": True})
    await feature.models_list(_Gateway(), {"provider": "acme", "fast": True, "refresh": True})

    assert seen == [True, False]
