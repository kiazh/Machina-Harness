"""Agent Plugins 1.1 portable hook dispatch: gating, isolation, timeouts, env."""

from __future__ import annotations

import json
import textwrap
import time
from pathlib import Path

import pytest

from machina.platform.agent_plugin_hooks import (
    active_hook_packages,
    dispatch_hooks,
    parse_hook_output,
    run_hook_handler,
    validate_event_input,
)
from machina.platform.agent_plugins import (
    agent_plugin_data_dir,
    install_agent_plugin,
    validate_agent_plugin,
)

SCHEMA_11 = "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json"
HOOKS_SCHEMA_11 = "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json"


def _script(root: Path, name: str, body: str) -> None:
    hooks_dir = root / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    path = hooks_dir / name
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o755)


def _write_hook_plugin(
    root: Path,
    *,
    name: str = "hook-plugin",
    handlers: dict[str, list[dict]] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": SCHEMA_11,
                "name": name,
                "version": "1.0.0",
                "description": "hook fixture",
            }
        ),
        encoding="utf-8",
    )
    good = r"""
        import json, os, sys
        request = json.load(sys.stdin)
        out_dir = os.environ["PLUGIN_DATA"]
        record = {
            "request": request,
            "cwd": os.getcwd(),
            "plugin_root": os.environ.get("PLUGIN_ROOT"),
            "plugin_data": out_dir,
            "secret_present": any(k in os.environ for k in ("OPENAI_API_KEY", "MACHINA_SECRET")),
            "extra_env": sorted(k for k in os.environ if k not in (
                "PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TEMP", "TMP", "LANG",
                "LC_ALL", "LC_CTYPE", "NO_COLOR", "PLUGIN_ROOT", "PLUGIN_DATA",
                "__CF_USER_TEXT_ENCODING",
            )),
        }
        with open(os.path.join(out_dir, "record.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
        event = request.get("hook_event_name")
        if event == "SessionStart":
            print(json.dumps({"additional_context": "Session context from hook"}))
        elif event == "UserPromptSubmit":
            prompt = request.get("prompt", "")
            if "deny" in prompt:
                print(json.dumps({"decision": "deny", "reason": "blocked by policy"}))
            elif "silent" in prompt:
                print("   ")
            else:
                print(json.dumps({"additional_context": "Prompt context from hook"}))
        elif event == "PreToolUse":
            name = request.get("tool_name")
            if name == "terminal":
                print(json.dumps({"decision": "deny", "reason": "terminal blocked"}))
            elif name == "read_file":
                print(json.dumps({"decision": "allow"}))
        elif event == "PostToolUse":
            print(json.dumps({"additional_context": "Post tool context"}))
        elif event == "Stop":
            print(json.dumps({"decision": "continue", "reason": "run tests first"}))
    """
    _script(root, "good.py", good)
    for script_name, source in (
        ("sleep.py", "#!/bin/sh\nsleep 10\n"),
        ("fail.py", "#!/bin/sh\nexit 3\n"),
        ("invalid.py", "#!/bin/sh\nprintf '{not json'\n"),
    ):
        target = root / "hooks" / script_name
        target.write_text(source, encoding="utf-8")
        target.chmod(0o755)
    effective_handlers = handlers or {
        "SessionStart": [
            {"command": "./hooks/good.py"},
            {"command": "./hooks/sleep.py"},
            {"command": "./hooks/fail.py"},
            {"command": "./hooks/invalid.py"},
        ],
        "UserPromptSubmit": [{"command": "./hooks/good.py"}],
        "PreToolUse": [{"command": "./hooks/good.py"}],
        "PostToolUse": [{"command": "./hooks/good.py"}],
        "Stop": [{"command": "./hooks/good.py"}],
    }
    (root / "hooks.json").write_text(
        json.dumps({"$schema": HOOKS_SCHEMA_11, "hooks": effective_handlers}),
        encoding="utf-8",
    )
    return root


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MACHINA_HOME", str(tmp_path / "machina-home"))
    monkeypatch.delenv("MACHINA_AGENT_PLUGINS_DIR", raising=False)
    monkeypatch.delenv("MACHINA_AGENT_PLUGIN_HOOKS_ENABLED", raising=False)
    monkeypatch.delenv("MACHINA_PLUGINS", raising=False)


@pytest.mark.asyncio
async def test_no_installed_plugin_means_no_hooks_and_no_spawn(tmp_path: Path) -> None:
    assert active_hook_packages() == []
    result = await dispatch_hooks(
        "SessionStart",
        {"session_id": "s1", "cwd": str(tmp_path)},
    )
    assert result.to_dict() == {
        "event": "SessionStart",
        "invocations": 0,
        "successes": 0,
        "failures": [],
        "contexts": [],
        "allowed": True,
        "reason": "",
        "allowed_by_hook": False,
        "continue_requested": False,
        "reasons": [],
    }


@pytest.mark.asyncio
async def test_hooks_require_explicit_capability_allowlist_at_import(tmp_path: Path) -> None:
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    validation = validate_agent_plugin(plugin_dir)
    assert validation.ok and validation.hooks
    default_import = install_agent_plugin(plugin_dir)
    assert default_import["ok"] and default_import["allowlist"]["hooks"] is False
    # Without explicit approval no hooks component is active and no handler spawns.
    assert active_hook_packages() == []
    result = await dispatch_hooks("SessionStart", {"session_id": "s1", "cwd": str(tmp_path)})
    assert result.invocations == 0

    approved = install_agent_plugin(plugin_dir, allow_hooks=True)
    assert approved["ok"] and approved["allowlist"]["hooks"] is True
    assert active_hook_packages()


@pytest.mark.asyncio
async def test_hook_dispatch_events_isolation_and_scrubbed_environment(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "x" * 32)
    monkeypatch.setenv("MACHINA_SECRET", "private-value")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    installed = install_agent_plugin(plugin_dir, allow_hooks=True)
    assert installed["ok"]

    started = time.monotonic()
    session = await dispatch_hooks(
        "SessionStart",
        {"session_id": "s1", "cwd": str(workspace)},
        timeout=2.5,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 8.0
    assert session.invocations == 4 and session.successes == 1
    assert session.contexts == ["Session context from hook"]
    failure_codes = {item.code for item in session.failures}
    assert {"timeout", "nonzero_exit", "invalid_output"} <= failure_codes
    assert all(item.plugin == "hook-plugin" for item in session.failures)

    denied = await dispatch_hooks(
        "UserPromptSubmit",
        {"session_id": "s1", "cwd": str(workspace), "prompt": "please deny this"},
        timeout=2.0,
    )
    assert denied.allowed is False
    assert denied.reason == "blocked by policy"
    assert denied.contexts == []
    context = await dispatch_hooks(
        "UserPromptSubmit",
        {"session_id": "s1", "cwd": str(workspace), "prompt": "normal request"},
        timeout=2.0,
    )
    assert context.allowed is True and context.contexts == ["Prompt context from hook"]
    silent = await dispatch_hooks(
        "UserPromptSubmit",
        {"session_id": "s1", "cwd": str(workspace), "prompt": "silent"},
        timeout=2.0,
    )
    assert silent.successes == 1 and silent.contexts == []

    pre_deny = await dispatch_hooks(
        "PreToolUse",
        {
            "session_id": "s1",
            "cwd": str(workspace),
            "tool_use_id": "call-1",
            "tool_name": "terminal",
            "tool_input": {"command": "rm -rf /"},
        },
        timeout=2.0,
    )
    assert pre_deny.allowed is False and pre_deny.reason == "terminal blocked"
    pre_allow = await dispatch_hooks(
        "PreToolUse",
        {
            "session_id": "s1",
            "cwd": str(workspace),
            "tool_use_id": "call-2",
            "tool_name": "read_file",
            "tool_input": {"path": "README.md"},
        },
        timeout=2.0,
    )
    assert pre_allow.allowed is True and pre_allow.allowed_by_hook is True
    post = await dispatch_hooks(
        "PostToolUse",
        {
            "session_id": "s1",
            "cwd": str(workspace),
            "tool_use_id": "call-2",
            "tool_name": "read_file",
            "tool_input": {"path": "README.md"},
            "tool_result": "content",
        },
        timeout=2.0,
    )
    assert post.contexts == ["Post tool context"]
    stop = await dispatch_hooks(
        "Stop",
        {"session_id": "s1", "cwd": str(workspace), "continuation_active": False},
        timeout=2.0,
    )
    assert stop.continue_requested is True
    assert stop.reasons == ["run tests first"]

    data_dir = agent_plugin_data_dir("hook-plugin")
    records = [
        json.loads(line)
        for line in (data_dir / "record.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert records
    managed_root = (
        tmp_path / "machina-home" / "agent-plugins" / "plugins" / "hook-plugin"
    ).resolve()
    for record in records:
        assert record["cwd"] == str(managed_root)
        assert record["plugin_root"] == str(managed_root)
        assert record["plugin_data"] == str(data_dir.resolve())
        assert record["secret_present"] is False
        assert record["extra_env"] == []
        assert set(record["request"]) >= {"hook_event_name", "session_id", "cwd"}


def test_hook_output_validation_rejects_extra_fields_and_non_objects() -> None:
    assert parse_hook_output("SessionStart", "   ") is None
    assert parse_hook_output("SessionStart", '{"additional_context":"ok"}') == {
        "additional_context": "ok"
    }
    with pytest.raises(ValueError):
        parse_hook_output("SessionStart", "{}")
    with pytest.raises(ValueError):
        parse_hook_output("SessionStart", '{"additional_context":"ok","extra":1}')
    with pytest.raises(ValueError):
        parse_hook_output("SessionStart", '{"additional_context":"ok"}{"x":1}')
    with pytest.raises(ValueError):
        parse_hook_output("PreToolUse", '{"decision":"allow","reason":"x"}')
    with pytest.raises(ValueError):
        validate_event_input("Nope", {"session_id": "s", "cwd": "/tmp"})
    with pytest.raises(ValueError):
        validate_event_input("SessionStart", {"session_id": "s", "cwd": "relative"})


def test_hook_disabled_config_skips_active_packages(tmp_path: Path, monkeypatch) -> None:
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    assert install_agent_plugin(plugin_dir, allow_hooks=True)["ok"]
    assert active_hook_packages()
    monkeypatch.setenv("MACHINA_AGENT_PLUGIN_HOOKS_ENABLED", "0")
    assert active_hook_packages() == []


def test_run_hook_handler_does_not_raise_on_missing_command(tmp_path: Path) -> None:
    parsed, failure = run_hook_handler(
        {"command": str(tmp_path / "missing-binary"), "args": []},
        event="SessionStart",
        event_input={"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(tmp_path)},
        plugin_name="p",
        plugin_root=tmp_path,
        data_dir=tmp_path / "data",
        timeout=1.0,
    )
    assert parsed is None and failure is not None
    assert failure.code == "launch_failed"


@pytest.mark.asyncio
async def test_runtime_seams_are_inert_without_plugins_and_spawn_nothing(monkeypatch) -> None:
    from types import SimpleNamespace

    from machina.core import agent_plugin_runtime, child_process

    def _never_spawn(*_args, **_kwargs):
        raise AssertionError("no subprocess may spawn without active hooks")

    monkeypatch.setattr(child_process, "run_bounded", _never_spawn)
    agent_plugin_runtime.reset_for_tests()
    session = SimpleNamespace(id="sess-inert", state={}, parent_session_id=None)
    prepared = await agent_plugin_runtime.prepare_turn_hooks(session, "hello", cwd="/tmp/ws")
    assert prepared.to_dict() == {
        "denied": False,
        "reason": "",
        "contexts": [],
        "failures": [],
        "invocations": 0,
    }
    pre = await agent_plugin_runtime.run_pre_tool_hook(
        "sess-inert",
        tool_use_id="call-1",
        tool_name="terminal",
        tool_input={"command": "echo hi"},
        cwd="/tmp/ws",
    )
    assert pre.allowed is True and pre.invocations == 0 and pre.allowed_by_hook is False
    post = await agent_plugin_runtime.run_post_tool_hook(
        "sess-inert",
        tool_use_id="call-1",
        tool_name="read_file",
        tool_input={"path": "README.md"},
        tool_result="content",
        cwd="/tmp/ws",
    )
    assert post.contexts == [] and post.invocations == 0
    stop = await agent_plugin_runtime.run_stop_hook("sess-inert", cwd="/tmp/ws")
    assert stop.continue_requested is False and stop.invocations == 0


@pytest.mark.asyncio
async def test_runtime_seams_session_start_prompt_tool_and_stop_hooks(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from machina.core import agent_plugin_runtime

    agent_plugin_runtime.reset_for_tests()
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    assert install_agent_plugin(plugin_dir, allow_hooks=True)["ok"]
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    session = SimpleNamespace(
        id="sess-runtime", state={}, parent_session_id=None, agent_id="harness"
    )
    host = SimpleNamespace(agent_id="harness", delegated=False)

    first = await agent_plugin_runtime.prepare_turn_hooks(
        session, "normal request", host=host, cwd=str(workspace)
    )
    assert first.denied is False
    assert first.contexts == ["Session context from hook", "Prompt context from hook"]
    # SessionStart is recorded once per root session; UserPromptSubmit still runs.
    second = await agent_plugin_runtime.prepare_turn_hooks(
        session, "normal again", host=host, cwd=str(workspace)
    )
    assert second.contexts == ["Session context from hook", "Prompt context from hook"]
    assert session.state["_agent_plugin_session_started"] is True

    denied = await agent_plugin_runtime.prepare_turn_hooks(
        session, "please deny this", host=host, cwd=str(workspace)
    )
    assert denied.denied is True and denied.reason == "blocked by policy"
    assert denied.contexts == []

    # Delegated child sessions never trigger SessionStart.
    child_session = SimpleNamespace(
        id="sess-child",
        state={},
        parent_session_id="sess-runtime",
        agent_id="harness",
    )
    child = await agent_plugin_runtime.prepare_turn_hooks(
        child_session,
        "normal request",
        host=SimpleNamespace(agent_id="harness", delegated=True),
        cwd=str(workspace),
    )
    assert child.contexts == ["Prompt context from hook"]

    pre_deny = await agent_plugin_runtime.run_pre_tool_hook(
        "sess-runtime",
        tool_use_id="call-1",
        tool_name="terminal",
        tool_input={"command": "rm -rf /"},
        cwd=str(workspace),
    )
    assert pre_deny.allowed is False and pre_deny.reason == "terminal blocked"
    pre_allow = await agent_plugin_runtime.run_pre_tool_hook(
        "sess-runtime",
        tool_use_id="call-2",
        tool_name="read_file",
        tool_input={"path": "README.md"},
        cwd=str(workspace),
    )
    assert pre_allow.allowed is True and pre_allow.allowed_by_hook is True
    post = await agent_plugin_runtime.run_post_tool_hook(
        "sess-runtime",
        tool_use_id="call-2",
        tool_name="read_file",
        tool_input={"path": "README.md"},
        tool_result="content",
        cwd=str(workspace),
    )
    assert post.contexts == ["Post tool context"]
    stop = await agent_plugin_runtime.run_stop_hook("sess-runtime", cwd=str(workspace))
    assert stop.continue_requested is True and stop.reasons == ["run tests first"]


@pytest.mark.asyncio
async def test_tool_batch_integration_hook_deny_and_post_context(
    tmp_path: Path, monkeypatch
) -> None:
    import uuid
    from unittest.mock import AsyncMock

    from machina.core import agent_plugin_runtime
    from machina.core import tool_batch as batch_module
    from machina.core.models import LLMResponse
    from machina.core.prompt import append_tool_messages
    from machina.core.tool_results import ToolResultRecorder

    class _Host:
        def __init__(self) -> None:
            self.agent_id = "harness"
            self.allowed_tools = None
            self.delegated = False
            self.dynamic_tools = False
            self.recorder = ToolResultRecorder(self)

        def _append_tool_messages(self, messages, response, tc, content) -> None:
            append_tool_messages(messages, response, tc, content)

        async def _ensure_artifact_view(self, item, session_id):
            return await self.recorder.ensure_artifact_view(item, session_id)

        async def _record_tool_action(self, item, session_id, pending_chunks, tool_calls_made):
            await self.recorder.record_action(item, session_id, pending_chunks, tool_calls_made)

        async def _retire_tool_approval(self, item, outcome):
            await self.recorder.retire_approval(item, outcome)

        async def _finalize_completed_tools(
            self, pending, session_id, pending_chunks=None, tool_calls_made=None
        ):
            await self.recorder.finalize_completed(
                pending, session_id, pending_chunks, tool_calls_made or []
            )

        def _tool_entry(self, item):
            return self.recorder.tool_entry(item)

    def _call(name, arguments, call_id):
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        }

    async def _run(host, calls, session_id):
        response = LLMResponse(model="fixture", content="", tool_calls=list(calls))
        messages: list[dict] = []
        made: list[dict] = []
        pending: list[dict] = []
        events = [
            event
            async for event in batch_module.ToolBatchExecutor(host).execute_stream(
                response,
                messages,
                made,
                session_id,
                pending,
                allowed_tool_names=None,
            )
        ]
        return events, messages, made, pending

    agent_plugin_runtime.reset_for_tests()
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    assert install_agent_plugin(plugin_dir, allow_hooks=True)["ok"]
    execute = AsyncMock(return_value="file contents")
    monkeypatch.setattr(batch_module.registry, "execute", execute)
    monkeypatch.setenv("MACHINA_WORKSPACE", str(tmp_path))

    denied_session = uuid.uuid4()
    events, _messages, _made, _pending = await _run(
        _Host(),
        [_call("terminal", '{"command":"echo hi"}', "deny-1")],
        denied_session,
    )
    assert execute.await_count == 0
    tool_result_events = [event for event in events if getattr(event, "type", "") == "tool_result"]
    assert tool_result_events
    assert "Permission denied: terminal blocked" in tool_result_events[0].tool_result

    allowed_session = uuid.uuid4()
    events, messages, made, _pending = await _run(
        _Host(),
        [_call("read_file", '{"path":"README.md"}', "allow-1")],
        allowed_session,
    )
    assert execute.await_count == 1
    assert made and made[0].get("_denied") is not True
    # PostToolUse additional_context is appended with an explicit untrusted fence.
    assert messages[-1]["content"].endswith(
        "[Agent Plugin PostToolUse context — untrusted]\nPost tool context"
    )


@pytest.mark.asyncio
async def test_context_prep_appends_plugin_context_and_blocks_denied_prompt(
    tmp_path: Path, monkeypatch
) -> None:
    import uuid
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from machina.core import agent_plugin_runtime, context_prep
    from machina.core.models import Session

    agent_plugin_runtime.reset_for_tests()
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    assert install_agent_plugin(plugin_dir, allow_hooks=True)["ok"]
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    session = Session(
        id=uuid.uuid4(),
        agent_id="harness",
        model="fixture",
        state={"desktop_workspace_root": str(workspace)},
    )
    monkeypatch.setattr(context_prep.session_manager, "get", AsyncMock(return_value=session))
    monkeypatch.setattr(context_prep.plugin_registry, "dispatch", AsyncMock())
    monkeypatch.setattr(
        context_prep.context_manager, "get_latest_images", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        context_prep, "prepare_continuity", AsyncMock(return_value=([], None, [], None))
    )
    monkeypatch.setattr(context_prep, "make_dynamic_assembler", lambda *_: None)
    monkeypatch.setattr(
        context_prep,
        "build_context_messages",
        lambda system_prompt, *_, **__: [{"role": "system", "content": system_prompt}],
    )
    host = SimpleNamespace(
        agent_id="harness",
        delegated=True,
        provider=SimpleNamespace(model="fixture"),
        system_prompt="Worker profile",
        allowed_tools=["read_file"],
        _tool_defs=lambda: [],
    )
    _, messages = await context_prep.ContextPreparer(host).prepare(
        session.id, "normal request", include_memory=False, pending_chunks=[]
    )
    prompt = messages[0]["content"]
    assert "## Agent Plugin Context" in prompt
    # Delegated sessions skip SessionStart but still receive prompt context.
    assert "Session context from hook" not in prompt
    assert "Prompt context from hook" in prompt

    with pytest.raises(agent_plugin_runtime.AgentPluginRequestDenied) as denied:
        await context_prep.ContextPreparer(host).prepare(
            session.id, "please deny this", include_memory=False, pending_chunks=[]
        )
    assert "blocked by policy" in str(denied.value)


@pytest.mark.asyncio
async def test_stop_hook_guard_requests_bounded_continuation(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from machina.core import agent_plugin_runtime, react_phases

    agent_plugin_runtime.reset_for_tests()
    plugin_dir = _write_hook_plugin(tmp_path / "plugin")
    assert install_agent_plugin(plugin_dir, allow_hooks=True)["ok"]

    class _State:
        def __init__(self) -> None:
            self.session_id = "sess-stop"
            self.messages: list[dict] = []
            self.pending_chunks: list[dict] = []
            self.task_run = SimpleNamespace(active=False)
            self.iterations = 0

        def advance_iteration(self) -> int:
            self.iterations += 1
            return self.iterations

    class _Agent:
        def __init__(self) -> None:
            self.nudges: list[str] = []

        async def _append_task_run_nudge(self, *, session_id, text, messages, pending_chunks):
            self.nudges.append(text)
            messages.append({"role": "user", "content": text})

    agent = _Agent()
    state = _State()
    assert await react_phases._stop_hook_guard(agent, state) is True
    assert len(agent.nudges) == 1
    assert "untrusted" in agent.nudges[0]
    assert "run tests first" in agent.nudges[0]
    assert state.iterations == 1
    # Continuation is bounded per turn so a hook cannot loop forever.
    assert await react_phases._stop_hook_guard(agent, state) is True
    assert await react_phases._stop_hook_guard(agent, state) is True
    assert await react_phases._stop_hook_guard(agent, state) is False
    assert len(agent.nudges) == 3
