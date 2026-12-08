"""Out-of-process plugin host: capability envelope, bounds, and agent gating."""

from __future__ import annotations

import asyncio
import json
import shutil
import textwrap
import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from machina.core.exceptions import ToolError
from machina.permissions.tools import action_for_tool
from machina.platform.plugin_host import discover_plugin_entries
from machina.platform.plugin_runtime import (
    HOOK_SESSION_END,
    HOOK_SESSION_START,
    PluginHost,
    PluginRuntimeError,
    emit_plugin_hook,
)
from machina.tools.base import registry


def _write_plugin(
    root,
    *,
    plugin_id: str = "test.echo",
    declared: list[str] | None = None,
    body: str | None = None,
    tools: list[dict] | None = None,
    capabilities: list[str] | None = None,
    hooks: list[str] | None = None,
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
        HOOKS = {hooks!r}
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
                if HOOKS is not None:
                    payload["hooks"] = HOOKS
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


def _write_hook_plugin(
    root,
    *,
    plugin_id: str,
    events: list[str],
    output,
    mode: str = "receive",
) -> None:
    """Write a hooks-only plugin that records hook notifications (or fails)."""
    script = textwrap.dedent(
        f"""
        import json, os, sys, time
        OUTPUT = {str(output)!r}
        EVENTS = {events!r}
        MODE = {mode!r}
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            method = message.get("method")
            if method == "initialize":
                print(json.dumps({{"jsonrpc": "2.0", "id": message.get("id"), "result": {{"tools": [], "hooks": EVENTS}}}}), flush=True)
                if MODE == "close-stdin":
                    sys.stdin.close()
                    time.sleep(30)
                elif MODE == "exit":
                    os._exit(0)
            elif method == "hook":
                with open(OUTPUT, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(message.get("params")) + "\\n")
            elif method == "shutdown":
                break
        """
    )
    _write_plugin(
        root,
        plugin_id=plugin_id,
        declared=["hooks"],
        tools=[],
        hooks=events,
        body=script,
    )


async def _wait_for_file(path, expected: str | None = None, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            if expected is None or expected in text:
                return text
        await asyncio.sleep(0.02)
    raise AssertionError(f"hook output not observed in {path}")


def _install_session_service(monkeypatch) -> AsyncMock:
    """Replace shared session creation with an in-memory session."""
    import machina.core.session_service as session_service_module
    import machina.gateway.features.mode as mode
    from machina.core.models import Session

    async def create(**kwargs):
        return Session(
            id=uuid.uuid4(),
            title=kwargs.get("title"),
            agent_id=kwargs.get("agent_id") or "harness",
            state=kwargs.get("state") or {},
            goal=kwargs.get("goal"),
            model=kwargs.get("model"),
            provider=kwargs.get("provider"),
        )

    monkeypatch.setattr(
        session_service_module,
        "session_manager",
        SimpleNamespace(create=AsyncMock(side_effect=create)),
    )
    monkeypatch.setattr(
        session_service_module,
        "agent_registry",
        SimpleNamespace(get=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(
        session_service_module,
        "config",
        SimpleNamespace(get=lambda key: 4321 if key == "context_budget" else None),
    )
    grant = AsyncMock(return_value=True)
    monkeypatch.setattr(mode, "grant_full_default", grant)
    return grant


def _fake_gateway() -> SimpleNamespace:
    return SimpleNamespace(
        require_db=lambda: None,
        _config_lock=asyncio.Lock(),
        model="gateway-model",
        provider="openrouter",
        _desktop_workspace_root=None,
        _opened_session_id=None,
    )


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
async def test_typescript_sample_plugin_runs_through_the_host() -> None:
    if shutil.which("node") is None:
        pytest.skip("node is required for the TypeScript plugin sample")
    import pathlib

    sample = pathlib.Path(__file__).resolve().parents[1] / "examples" / "plugins"
    manifest, directory = next(
        entry for entry in discover_plugin_entries(sample) if entry[0].id == "example.echo-ts"
    )
    host = PluginHost()

    tools = await host.tools(manifest, directory)
    assert [tool.name for tool in tools] == ["echo"]
    result = await host.call(manifest, directory, "echo", {"text": "from the ts sdk"})
    assert result.content == "from the ts sdk"
    assert host._processes[manifest.id].hooks == {HOOK_SESSION_START, HOOK_SESSION_END}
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


@pytest.mark.asyncio
async def test_hook_subscription_requires_the_hooks_capability(tmp_path) -> None:
    _write_plugin(tmp_path, declared=["tools"], hooks=[HOOK_SESSION_START])
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="without declaring the hooks capability"):
        await host.tools(manifest, directory)
    await host.close()


@pytest.mark.asyncio
async def test_hook_subscription_rejects_unknown_events(tmp_path) -> None:
    _write_plugin(
        tmp_path,
        declared=["hooks"],
        tools=[],
        hooks=[HOOK_SESSION_START, "turn.before"],
    )
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="unknown plugin hook"):
        await host.tools(manifest, directory)
    await host.close()


@pytest.mark.asyncio
async def test_hook_capability_does_not_grant_tool_authority(tmp_path) -> None:
    _write_plugin(tmp_path, declared=["hooks"], hooks=[HOOK_SESSION_START])
    manifest, directory = discover_plugin_entries(tmp_path)[0]
    host = PluginHost()

    with pytest.raises(PluginRuntimeError, match="without declaring the tools capability"):
        await host.tools(manifest, directory)
    await host.close()


@pytest.mark.asyncio
async def test_hook_activation_skips_plugins_without_the_capability(tmp_path) -> None:
    marker = tmp_path / "started.marker"
    _write_plugin(
        tmp_path,
        body=textwrap.dedent(
            f"""
            import json, sys
            from pathlib import Path
            Path({str(marker)!r}).write_text("started")
            for line in sys.stdin:
                message = json.loads(line)
                if message.get("method") == "initialize":
                    print(json.dumps({{"jsonrpc": "2.0", "id": message.get("id"), "result": {{"tools": []}}}}), flush=True)
                elif message.get("method") == "shutdown":
                    break
            """
        ),
    )
    host = PluginHost()

    assert await host.activate_hooks(tmp_path) == ()
    assert not marker.exists()
    await host.close()


@pytest.mark.asyncio
async def test_hook_plugins_receive_only_subscribed_events(tmp_path) -> None:
    starts = tmp_path / "starts.log"
    ends = tmp_path / "ends.log"
    _write_hook_plugin(
        tmp_path,
        plugin_id="test.hook-start",
        events=[HOOK_SESSION_START],
        output=starts,
    )
    _write_hook_plugin(
        tmp_path,
        plugin_id="test.hook-end",
        events=[HOOK_SESSION_END],
        output=ends,
    )
    host = PluginHost()

    active = await host.activate_hooks(tmp_path)
    assert active == ("test.hook-end", "test.hook-start")

    assert host.emit(HOOK_SESSION_START, {"sessionId": "s-1"}) == 1
    await host.wait_for_hooks()
    start_text = await _wait_for_file(starts, HOOK_SESSION_START)
    payload = json.loads(start_text.strip().splitlines()[-1])
    assert payload == {
        "event": HOOK_SESSION_START,
        "payload": {"sessionId": "s-1"},
    }
    assert not ends.exists()

    assert host.emit(HOOK_SESSION_END, {"sessionId": "s-1", "deleted": True}) == 1
    await host.wait_for_hooks()
    await _wait_for_file(ends, HOOK_SESSION_END)
    await host.close()


@pytest.mark.asyncio
async def test_hook_notification_timeout_is_bounded(tmp_path, monkeypatch) -> None:
    output = tmp_path / "hooks.log"
    _write_hook_plugin(
        tmp_path,
        plugin_id="test.hook-slow",
        events=[HOOK_SESSION_START],
        output=output,
    )
    host = PluginHost()
    await host.activate_hooks(tmp_path)
    process = host._processes["test.hook-slow"]

    async def never_returns(event, payload):
        await asyncio.sleep(30)

    monkeypatch.setattr(process, "notify", never_returns)
    started = time.monotonic()
    assert host.emit(HOOK_SESSION_START, {"sessionId": "s-1"}) == 1
    await host.wait_for_hooks(timeout=3)
    assert time.monotonic() - started < 3
    await host.close()


@pytest.mark.asyncio
async def test_session_start_hook_fires_on_gateway_session_creation(tmp_path, monkeypatch) -> None:
    output = tmp_path / "starts.log"
    _write_hook_plugin(
        tmp_path,
        plugin_id="test.hook-start",
        events=[HOOK_SESSION_START],
        output=output,
    )
    host = PluginHost()
    import machina.platform.plugin_runtime as plugin_runtime

    monkeypatch.setattr(plugin_runtime, "plugin_host", host)
    await host.activate_hooks(tmp_path)
    _install_session_service(monkeypatch)

    from machina.gateway.server import Gateway

    result = await Gateway._session_create(_fake_gateway(), {"title": "Hooked", "agent": "harness"})
    assert result["session"]["title"] == "Hooked"
    payload = json.loads(
        (await _wait_for_file(output, HOOK_SESSION_START)).strip().splitlines()[-1]
    )
    assert payload["event"] == HOOK_SESSION_START
    assert payload["payload"]["sessionId"] == result["session"]["id"]
    assert payload["payload"]["agentId"] == "harness"
    await host.close()


@pytest.mark.asyncio
async def test_session_end_hook_fires_on_gateway_session_delete(tmp_path, monkeypatch) -> None:
    output = tmp_path / "ends.log"
    _write_hook_plugin(
        tmp_path,
        plugin_id="test.hook-end",
        events=[HOOK_SESSION_END],
        output=output,
    )
    host = PluginHost()
    import machina.core.session_service as session_service_module
    import machina.core.turns as turns
    import machina.gateway.features.sessions as sessions_feature
    import machina.platform.plugin_runtime as plugin_runtime

    monkeypatch.setattr(plugin_runtime, "plugin_host", host)
    await host.activate_hooks(tmp_path)
    session_id = uuid.uuid4()
    monkeypatch.setattr(turns, "turn_active", AsyncMock(return_value=False))
    monkeypatch.setattr(turns, "begin_mutation", AsyncMock(return_value="token"))
    monkeypatch.setattr(turns, "end_mutation", AsyncMock(return_value=None))
    monkeypatch.setattr(
        session_service_module,
        "session_manager",
        SimpleNamespace(delete=AsyncMock(return_value=True)),
    )
    gateway = SimpleNamespace(
        require_db=lambda: None,
        get_session=AsyncMock(return_value=SimpleNamespace(id=session_id)),
    )

    result = await sessions_feature.session_delete(gateway, {})
    assert result == {"deleted": True}
    payload = json.loads((await _wait_for_file(output, HOOK_SESSION_END)).strip().splitlines()[-1])
    assert payload == {
        "event": HOOK_SESSION_END,
        "payload": {"sessionId": str(session_id), "deleted": True},
    }
    await host.close()


@pytest.mark.asyncio
async def test_hook_failure_does_not_alter_gateway_session_creation(tmp_path, monkeypatch) -> None:
    output = tmp_path / "starts.log"
    _write_hook_plugin(
        tmp_path,
        plugin_id="test.hook-broken",
        events=[HOOK_SESSION_START],
        output=output,
    )
    host = PluginHost()
    import machina.platform.plugin_runtime as plugin_runtime

    monkeypatch.setattr(plugin_runtime, "plugin_host", host)
    await host.activate_hooks(tmp_path)
    process = host._processes["test.hook-broken"]

    async def explode(event, payload):
        raise RuntimeError("hook exploded")

    monkeypatch.setattr(process, "notify", explode)
    _install_session_service(monkeypatch)
    from machina.gateway.server import Gateway

    result = await Gateway._session_create(_fake_gateway(), {"title": "Unaffected"})
    await host.wait_for_hooks(timeout=3)
    assert result["session"]["title"] == "Unaffected"
    assert not output.exists()
    await host.close()


def test_emit_without_a_running_loop_is_a_noop() -> None:
    host = PluginHost()
    assert host.emit(HOOK_SESSION_START, {"sessionId": "s-1"}) == 0
    with pytest.raises(ValueError, match="unknown plugin hook"):
        host.emit("session.unknown", {})


def test_emit_plugin_hook_never_raises(monkeypatch) -> None:
    import machina.platform.plugin_runtime as plugin_runtime

    class Broken:
        def emit(self, event, payload):
            raise RuntimeError("host is gone")

    monkeypatch.setattr(plugin_runtime, "plugin_host", Broken())
    assert emit_plugin_hook(HOOK_SESSION_START, {"sessionId": "s-1"}) == 0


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
