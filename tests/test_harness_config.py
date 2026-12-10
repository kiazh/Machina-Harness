"""Non-secret config tools: bounded reads, validated writes, secret refusal."""

from __future__ import annotations

import json

import pytest

import machina.tools  # noqa: F401 — registers the tool modules
from machina.core.config import config
from machina.core.exceptions import ToolError
from machina.tools.base import registry


def test_config_tools_are_grouped_and_effectful():
    assert (
        "settings"
        in __import__("machina.core.capability_catalog", fromlist=["TOOL_GROUPS"]).TOOL_GROUPS
    )
    assert registry.get_tool("config_get").effects == ()
    assert registry.get_tool("config_set").effects == ("fs.write",)


@pytest.mark.asyncio
async def test_config_get_reads_values_and_redacts_secrets(monkeypatch):
    monkeypatch.setattr(config, "temperature", 0.2, raising=False)
    value = json.loads(await registry.execute("config_get", key="temperature"))
    assert value["value"] == 0.2 and value["secret"] is False

    monkeypatch.setenv("CUSTOM_API_KEY", "sentinel-secret")
    secret = json.loads(await registry.execute("config_get", key="custom_api_key"))
    assert secret == {"key": "custom_api_key", "secret": True, "set": True}
    assert "sentinel-secret" not in json.dumps(secret)


@pytest.mark.asyncio
async def test_config_get_lists_names_without_values():
    payload = json.loads(await registry.execute("config_get", query="temperature"))
    assert "temperature" in payload["keys"]
    assert "value" not in payload


@pytest.mark.asyncio
async def test_config_set_validates_and_persists(monkeypatch):
    saved: list[bool] = []
    monkeypatch.setattr(config, "save", lambda: saved.append(True))
    monkeypatch.setattr(config, "temperature", 0.7, raising=False)
    result = json.loads(
        await registry.execute("config_set", key="temperature", value="0.25", persist=True)
    )
    assert result == {"key": "temperature", "value": 0.25, "persisted": True}
    assert saved == [True]
    assert config.get("temperature") == 0.25


@pytest.mark.asyncio
async def test_config_set_refuses_secrets_and_unknown_keys(monkeypatch):
    with pytest.raises(ToolError, match="secret"):
        await registry.execute("config_set", key="custom_api_key", value="x")
    with pytest.raises(ToolError, match="Unknown config key"):
        await registry.execute("config_set", key="temprature", value="0.2")


@pytest.mark.asyncio
async def test_config_set_syncs_model_env_shadow(monkeypatch):
    monkeypatch.setattr(config, "save", lambda: None)
    monkeypatch.delenv("MACHINA_MODEL", raising=False)
    await registry.execute("config_set", key="model", value="qwen-test", persist=True)
    assert __import__("os").environ["MACHINA_MODEL"] == "qwen-test"
