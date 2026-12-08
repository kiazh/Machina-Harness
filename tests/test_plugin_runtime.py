"""Out-of-process plugin host: capability envelope, bounds, and agent gating."""

from __future__ import annotations

import json
import textwrap

import pytest

from machina.core.exceptions import ToolError
from machina.permissions.tools import action_for_tool
from machina.platform.plugin_host import discover_plugin_entries
from machina.platform.plugin_runtime import PluginHost, PluginRuntimeError
from machina.tools.base import registry


def _write_plugin(
    root,
    *,
    plugin_id: str = "test.echo",
    declared: list[str] | None = None,
    body: str | None = None,
    tools: list[dict] | None = None,
    capabilities: list[str] | None = None,
):
    directory = root / plugin_id.replace(".", "-")
    directory.mkdir(parents=True)
    declared = ["tools"] if declared is None else declared
    tools = (
        tools
        if tools is not None
        else [
            {
                "name": "echo",
                "description": "echo text",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            }
        ]
    )
    script = body or textwrap.dedent(
        f"""
        import json, sys
        TOOLS = {tools!r}
        CAPS = {capabilities!r}
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            method = message.get("method")
            request_id = message.get("id")
            params = message.get("params") or {{}}
            if method == "initialize":
                payload = {{"tools": TOOLS}}
                if CAPS is not None:
                    payload["capabilities"] = CAPS
                print(json.dumps({{"jsonrpc": "2.0", "id": request_id, "result": payload}}), flush=True)
            elif method == "tools/call":
                name = params.get("name")
                if name == "echo":
                    content = str((params.get("arguments") or {{}}).get("text", ""))
                    print(json.dumps({{"jsonrpc": "2.0", "id": request_id, "result": {{"content": content}}}}), flush=True)
                elif name == "env":
                    print(json.dumps({{"jsonrpc": "2.0", "id": request_id, "result": {{"content": json.dumps(dict(__import__("os").environ), sort_keys=True)}}}}), flush=True)
                elif name == "fail":
                    print(json.dumps({{"jsonrpc": "2.0", "id": request_id, "result": {{"content": "boom", "isError": True}}}}), flush=True)
                else:
                    print(json.dumps({{"jsonrpc": "2.0", "id": request_id, "error": {{"message": "unknown tool"}}}}), flush=True)
            elif method == "shutdown":
                break
        """
    )
    (directory / "plugin.py").write_text(script, encoding="utf-8")
    (directory / "plugin.json").write_text(
        json.dumps(
            {
                "apiVersion": "1",
                "id": plugin_id,
                "version": "1.0.0",
                "entrypoint": "plugin.py",
                "description": "test plugin",
                "capabilities": declared,
            }
        ),
        encoding="utf-8",
    )
    return directory


@pytest.mark.asyncio
async def test_shipped_sample_plugin_runs_through_the_host() -> None:
    import pathlib

    sample = pathlib.Path(__file__).resolve().parents[1] / "examples" / "plugins"
    manifest, directory = next(
        entry for entry in discover_plugin_entries(sample) if entry[0].id == "example.echo"
    )
    host = PluginHost()

    tools = await host.tools(manifest, directory)
    assert [tool.name for tool in tools] == ["echo"]
    result = await host.call(manifest, directory, "echo", {"text": "from the sdk"})
    assert result.content == "from the sdk"
    await host.close()


@pytest.mark.asyncio
async def test_sdk_reports_invalid_arguments_without_dying() -> None:
    import pathlib

    sample = pathlib.Path(__file__).resolve().parents[1] / "examples" / "plugins"
    manifest, directory = next(
        entry for entry in discover_plugin_entries(sample) if entry[0].id == "example.echo"
    )
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="invalid arguments"):
        await host.call(manifest, directory, "echo", {})
    await host.close()


@pytest.mark.asyncio
async def test_host_initializes_calls_and_stops_a_plugin(tmp_path) -> None:
    _write_plugin(tmp_path)
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    tools = await host.tools(manifest, directory)
    assert [tool.name for tool in tools] == ["echo"]
    result = await host.call(manifest, directory, "echo", {"text": "hello"})
    assert result.content == "hello"
    assert result.is_error is False
    await host.close()
    assert not host._processes


@pytest.mark.asyncio
async def test_plugin_cannot_use_an_undeclared_capability(tmp_path) -> None:
    _write_plugin(tmp_path, declared=["tools"], capabilities=["tools", "network"])
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="undeclared capability"):
        await host.tools(manifest, directory)
    await host.close()


@pytest.mark.asyncio
async def test_plugin_cannot_expose_tools_without_the_tools_capability(tmp_path) -> None:
    _write_plugin(tmp_path, declared=["commands"])
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="without declaring the tools capability"):
        await host.tools(manifest, directory)
    await host.close()


@pytest.mark.asyncio
async def test_plugin_timeout_kills_the_process(tmp_path, monkeypatch) -> None:
    _write_plugin(
        tmp_path,
        body=textwrap.dedent(
            """
            import json, sys, time
            for line in sys.stdin:
                message = json.loads(line)
                method = message.get("method")
                request_id = message.get("id")
                if method == "initialize":
                    print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": {"tools": [{"name": "echo"}]}}), flush=True)
                elif method == "tools/call":
                    time.sleep(5)
            """
        ),
    )
    from machina.platform import plugin_runtime

    monkeypatch.setattr(plugin_runtime, "CALL_TIMEOUT", 0.3)
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="timed out"):
        await host.call(manifest, directory, "echo", {})
    assert not host._processes
    await host.close()


@pytest.mark.asyncio
async def test_plugin_environment_excludes_machina_secrets(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("MACHINA_OAUTH_MASTER_KEY", "must-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    _write_plugin(
        tmp_path,
        tools=[
            {"name": "env", "inputSchema": {"type": "object"}},
            {"name": "echo", "inputSchema": {"type": "object"}},
        ],
    )
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    result = await host.call(manifest, directory, "env", {})
    environment = json.loads(result.content)
    assert environment["MACHINA_PLUGIN_ID"] == manifest.id
    assert "MACHINA_OAUTH_MASTER_KEY" not in environment
    assert "OPENAI_API_KEY" not in environment
    await host.close()


@pytest.mark.asyncio
async def test_plugin_tool_error_is_reported(tmp_path) -> None:
    _write_plugin(
        tmp_path,
        tools=[
            {"name": "fail", "inputSchema": {"type": "object"}},
            {"name": "echo", "inputSchema": {"type": "object"}},
        ],
    )
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    result = await host.call(manifest, directory, "fail", {})
    assert result.is_error is True
    assert result.content == "boom"
    await host.close()


def test_plugin_tools_are_registered_and_approval_gated() -> None:
    import machina.tools.plugins  # noqa: F401 — registers the tools

    call = registry._tools["plugin_call"]
    assert set(call.effects) >= {"exec", "net"}
    assert registry._tools["plugin_list"].effects == ()
    spec = action_for_tool(
        "plugin_call",
        {"plugin_id": "test.echo", "tool": "echo", "arguments": {"text": "hi"}},
    )
    assert spec["operation"] == "tool.plugin_call"
    assert "mutating-tool" in spec["capabilities"]
    assert "fx:exec" in spec["capabilities"]
    assert "test.echo" in spec["content"]


@pytest.mark.asyncio
async def test_plugin_list_does_not_execute_plugin_code(tmp_path, monkeypatch) -> None:
    marker = tmp_path / "executed.marker"
    _write_plugin(
        tmp_path,
        body=textwrap.dedent(
            f"""
            import json, sys
            from pathlib import Path
            Path({str(marker)!r}).write_text("executed")
            for line in sys.stdin:
                break
            """
        ),
    )
    monkeypatch.setenv("MACHINA_PLUGINS_DIR", str(tmp_path))
    import machina.tools.plugins as plugin_tools

    listed = json.loads(plugin_tools.plugin_list())
    assert listed[0]["id"] == "test.echo"
    assert not marker.exists()


@pytest.mark.asyncio
async def test_plugin_call_wraps_plugin_tool_errors(tmp_path, monkeypatch) -> None:
    _write_plugin(
        tmp_path,
        tools=[
            {"name": "fail", "inputSchema": {"type": "object"}},
            {"name": "echo", "inputSchema": {"type": "object"}},
        ],
    )
    monkeypatch.setenv("MACHINA_PLUGINS_DIR", str(tmp_path))
    import machina.tools.plugins as plugin_tools
    from machina.platform.plugin_runtime import plugin_host

    with pytest.raises(ToolError, match="failed: boom"):
        await plugin_tools.plugin_call("test.echo", "fail", {})
    await plugin_host.close()


@pytest.mark.asyncio
async def test_plugin_list_and_call_read_installed_plugins(tmp_path, monkeypatch) -> None:
    _write_plugin(tmp_path, plugin_id="test.echo")
    monkeypatch.setenv("MACHINA_PLUGINS_DIR", str(tmp_path))
    import machina.tools.plugins as plugin_tools

    listed = json.loads(plugin_tools.plugin_list())
    assert listed[0]["id"] == "test.echo"

    result = await plugin_tools.plugin_call("test.echo", "echo", {"text": "hi"})
    assert result.startswith("[plugin test.echo tool echo")
    assert result.endswith("hi")

    with pytest.raises(ToolError, match="unknown plugin"):
        await plugin_tools.plugin_call("missing.plugin", "echo", {})
    from machina.platform.plugin_runtime import plugin_host

    await plugin_host.close()
