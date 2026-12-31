"""The single computer-use router and its hidden backends."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid

import pytest

from machina.core.exceptions import ToolError
from machina.tools.agents import current_session_id
from machina.tools.base import registry
from machina.tools.computer import _snapshot_text, action_spec, computer


def test_model_sees_one_computer_surface() -> None:
    names = {definition.name for definition in registry.get_tool_definitions()}
    assert "computer" in names
    assert "opencli" not in names
    assert "resident_desktop_run" not in names
    assert "resident_desktop_press" not in names


def test_snapshot_summary_keeps_refs_and_values() -> None:
    payload = {
        "ok": True,
        "data": {
            "app": "Chrome",
            "snapshot_id": "s1",
            "ref_count": 2,
            "complete": True,
            "tree": {
                "role": "window",
                "children": [
                    {
                        "role": "textfield",
                        "name": "Address and search bar",
                        "value": "https://example.com",
                        "ref_id": "@s1:e1",
                        "available_actions": ["SetValue", "TypeText"],
                    },
                    {
                        "role": "button",
                        "name": "Submit",
                        "ref_id": "@s1:e2",
                        "available_actions": ["Click"],
                    },
                ],
            },
        },
    }
    text = _snapshot_text(payload)
    assert "@s1:e1" in text
    assert "https://example.com" in text
    assert "@s1:e2" in text
    assert "Submit" in text


def test_native_action_routes_to_desktop_review() -> None:
    spec = action_spec({"action": "observe", "app": "Finder"})
    assert spec["operation"] == "tool.computer"
    assert "desktop" in spec["capabilities"]
    assert spec["targets"] == ["Finder"]


def test_browser_action_defaults_to_private_browser_policy() -> None:
    spec = action_spec({"action": "browser", "command": "state", "session": "maki-test"})
    assert spec["operation"] == "tool.private_browser"
    assert "private-browser-read" in spec["capabilities"]
    content = json.loads(spec["content"])
    assert content["backend"] == "private"
    assert "Private browser" in content["description"]


def test_private_browser_click_is_a_send() -> None:
    spec = action_spec(
        {"action": "browser", "command": "click", "args": ["e1"], "session": "maki-test"}
    )
    assert spec["operation"] == "tool.private_browser"
    assert "private-browser-send" in spec["capabilities"]


def test_run_batch_inherits_nested_browser_send_review() -> None:
    from machina.permissions.policy import ActionRequest, decide

    def full_grant(session_id: str) -> list[dict]:
        return [
            {
                "session_id": session_id,
                "agent_id": "harness",
                "mode": "full",
                "capability": "session",
                "scope_type": "file",
                "grant_kind": "session",
                "digest": "full-mode-session",
            }
        ]

    cases = [
        (
            {"action": "browser", "site": "twitter", "command": "post", "args": ["hi"]},
            "opencli-send",
        ),
        (
            {"action": "browser", "backend": "private", "command": "click", "args": ["e1"]},
            "private-browser-send",
        ),
    ]
    for step, capability in cases:
        spec = action_spec({"action": "run", "steps": [step]})
        assert spec["operation"] == "tool.computer"
        assert capability in spec["capabilities"]
        req = ActionRequest(
            operation=spec["operation"],
            capabilities=list(spec["capabilities"]),
            mode="full",
            session_id="00000000-0000-0000-0000-000000000001",
            agent_id="harness",
        )
        decision = decide(req, full_grant(req.session_id))
        assert decision.verdict == "pending"
        assert "external send" in decision.reason


def test_private_browser_wait_and_close_are_reads() -> None:
    wait = action_spec(
        {
            "action": "browser",
            "command": "wait",
            "args": ["selector", "#ready"],
            "session": "maki-test",
        }
    )
    close = action_spec({"action": "browser", "command": "close", "session": "maki-test"})
    assert wait["capabilities"] == ["private-browser-read"]
    assert close["capabilities"] == ["private-browser-read"]


def test_opencli_backend_keeps_signed_in_chrome_policy() -> None:
    spec = action_spec(
        {
            "action": "browser",
            "command": "state",
            "session": "maki-test",
            "backend": "opencli",
        }
    )
    assert spec["operation"] == "tool.opencli"
    assert "opencli-read" in spec["capabilities"]


def test_opencli_get_title_rejects_a_selector() -> None:
    with pytest.raises(ToolError, match="get title takes no target"):
        action_spec(
            {
                "action": "browser",
                "backend": "opencli",
                "command": "get",
                "args": ["title", "h1"],
                "session": "fixture-tab",
            }
        )


def test_opencli_get_html_converts_positional_selector_to_the_supported_option() -> None:
    from machina.tools.opencli import plan_opencli

    plan = plan_opencli(site="browser", command="get", session="fixture-tab", args=["html", "h1"])
    assert plan.argv == (
        "browser",
        "get",
        "html",
        "--selector",
        "h1",
        "--max",
        "20000",
        "--session",
        "fixture-tab",
    )


@pytest.mark.asyncio
async def test_opencli_open_points_to_the_same_tabs_state(monkeypatch) -> None:
    async def opencli(**args):
        assert args["session"] == "fixture-tab"
        assert args["command"] == "open"
        return '{"ok":true}'

    monkeypatch.setattr("machina.tools.computer.opencli", opencli)
    result = json.loads(
        await computer(
            "open_url", url="https://example.com/", backend="opencli", session="fixture-tab"
        )
    )
    next_action = result["page_state_action"]
    assert next_action == {
        "action": "browser",
        "command": "state",
        "backend": "opencli",
        "session": "fixture-tab",
    }
    assert action_spec(next_action)["capabilities"] == ["opencli-read"]


def test_site_adapter_forces_opencli_policy() -> None:
    spec = action_spec({"action": "browser", "site": "linkedin", "command": "inbox"})
    assert spec["operation"] == "tool.opencli"
    assert "opencli-read" in spec["capabilities"]


def test_private_backend_rejects_site_adapters() -> None:
    with pytest.raises(ToolError, match="site adapters"):
        action_spec(
            {
                "action": "browser",
                "site": "linkedin",
                "command": "inbox",
                "backend": "private",
            }
        )


@pytest.fixture
def native_driver(tmp_path, monkeypatch):
    executable = tmp_path / "agent-desktop"

    def install(source: str) -> None:
        executable.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
        executable.chmod(0o755)

    monkeypatch.setenv("MACHINA_AGENT_DESKTOP_BIN", str(executable))
    monkeypatch.setenv("MACHINA_FAST_INPUT", "0")
    return install


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="fixtures exercise POSIX process-group ownership")
async def test_cancelled_native_action_stops_child_after_launcher_exits(
    native_driver, tmp_path
) -> None:
    ready = tmp_path / "child-ready"
    late_effect = tmp_path / "late-effect"
    native_driver(
        f"""import os, time
from pathlib import Path
if os.fork():
    os._exit(0)
Path({str(ready)!r}).touch()
time.sleep(0.5)
Path({str(late_effect)!r}).touch()
"""
    )
    action = asyncio.create_task(computer("click", ref="@s1:e1"))
    try:
        async with asyncio.timeout(3):
            while not ready.exists():
                await asyncio.sleep(0.01)
        action.cancel()
        with pytest.raises(asyncio.CancelledError):
            await action
        await asyncio.sleep(0.55)
        assert not late_effect.exists()
    finally:
        if not action.done():
            action.cancel()
            await asyncio.gather(action, return_exceptions=True)


@pytest.mark.asyncio
async def test_native_output_limit_stops_unfinished_helper(native_driver, tmp_path) -> None:
    late_effect = tmp_path / "late-effect"
    native_driver(
        f"""import sys, time
from pathlib import Path
sys.stdout.write('x' * 500_000)
sys.stdout.flush()
time.sleep(0.5)
Path({str(late_effect)!r}).touch()
"""
    )
    with pytest.raises(ToolError, match="output exceeded"):
        await computer("observe", app="Finder")
    await asyncio.sleep(0.55)
    assert not late_effect.exists()


@pytest.mark.asyncio
async def test_native_snapshot_decodes_a_title_written_in_separate_utf8_chunks(native_driver):
    native_driver(
        r"""import os, time
os.write(1, b'{"ok": true, "data": {"tree": {"role": "button", "name": "')
time.sleep(0.1)
os.write(1, b'\xe2')
time.sleep(0.1)
os.write(1, b'\x86\x92 Save"}}}')
"""
    )

    assert "Save" in await computer("observe", app="Finder")


@pytest.mark.asyncio
async def test_native_input_timeout_returns_unknown_outcome(native_driver, monkeypatch):
    from machina.core import child_process

    native_driver('raise SystemExit("test should use the timeout fixture")')
    invocations = []

    def timed_out(argv, **_kwargs):
        invocations.append(argv[1])
        return child_process.BoundedResult(-9, "", "", timed_out=True, truncated=False)

    monkeypatch.setattr(child_process, "run_bounded", timed_out)
    with pytest.raises(ToolError, match="outcome is unverified.*Observe"):
        await computer("click", ref="@s1:e1")

    assert invocations == ["click"]


@pytest.mark.asyncio
async def test_native_refs_belong_to_the_worker_that_observed_them(native_driver, tmp_path) -> None:
    log = tmp_path / "input.json"
    native_driver(
        f"""import json, sys
from pathlib import Path
args = sys.argv[1:]
session = args[args.index('--session') + 1] if '--session' in args else 'global'
ref = '@s' + session + ':e1'
if args[0] == 'snapshot':
    print(json.dumps({{'ok': True, 'data': {{'tree': {{'role': 'textfield', 'ref_id': ref}}}}}}))
elif ref not in args:
    print(json.dumps({{'ok': False, 'error': {{'code': 'SNAPSHOT_NOT_FOUND',
        'recovery': {{'requires_fresh_snapshot': True}},
        'disposition': {{'delivery': 'not_delivered', 'retry': 'safe'}}}}}}))
else:
    Path({str(log)!r}).write_text(json.dumps({{'argv': args, 'text': sys.stdin.read()}}))
    print('{{"ok": true}}')
"""
    )

    async def worker_call(session, **kwargs):
        token = current_session_id.set(session)
        try:
            return await computer(**kwargs)
        finally:
            current_session_id.reset(token)

    first, second = uuid.uuid4(), uuid.uuid4()
    observed = await asyncio.gather(
        worker_call(first, action="observe", app="Finder"),
        worker_call(second, action="observe", app="Calculator"),
    )
    assert observed[0] != observed[1]
    ref = f"@s{first}:e1"
    assert ref in observed[0]
    with pytest.raises(ToolError, match="observe.*fresh"):
        await worker_call(second, action="type", ref=ref, text="wrong worker")
    assert not log.exists()
    assert await worker_call(first, action="type", ref=ref, text="hello π") == "typed"
    typed = json.loads(log.read_text(encoding="utf-8"))
    assert typed["text"] == "hello π"
    assert "hello π" not in typed["argv"]


@pytest.mark.asyncio
async def test_native_launch_headed_controls_and_error_guidance(
    native_driver, tmp_path, monkeypatch
):
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("MACHINA_COMPUTER_LOCK", str(tmp_path / "computer.lock"))
    native_driver(
        f"""import json, sys
from pathlib import Path
args = sys.argv[1:]
if '--headed' in args:
    args.remove('--headed')
cmd = args[0]
record = {{'cmd': cmd, 'argv': sys.argv[1:], 'stdin': sys.stdin.read() if '--stdin' in args else ''}}
with Path({str(log)!r}).open('a', encoding='utf-8') as fh:
    fh.write(json.dumps(record) + '\\n')
if cmd == 'snapshot':
    print(json.dumps({{'ok': True, 'data': {{'tree': {{'role': 'statictext', 'name': 'Ready', 'value': 'Ready'}}, 'snapshot_id': 's1'}}}}))
elif cmd == 'list-windows':
    print(json.dumps({{'ok': True, 'data': [{{'app_name': 'Calculator', 'title': 'Calculator', 'visible': True, 'is_focused': True, 'bounds': {{'x': 1, 'y': 2, 'width': 3, 'height': 4}}}}]}}))
elif cmd == 'type' and 'deny' in record['argv']:
    print(json.dumps({{'ok': False, 'error': {{'code': 'TARGET_NOT_ACTIONABLE', 'message': 'Target is not actionable', 'suggestion': 'Use --headed for focus fallback.'}}}}))
else:
    print(json.dumps({{'ok': True, 'data': {{}}}}))
"""
    )

    assert await computer("launch", app="Calculator", headed=False) == "launched"
    assert await computer("launch", app="Calculator") == "launched"
    assert await computer("launch", bundle="com.apple.calculator", headed=False) == "launched"
    assert await computer("focus", app="Calculator") == "focused"
    assert await computer("type", ref="@s1:e1", text="hello", headed=True) == "typed"
    assert await computer("set_value", ref="@s1:e2", text="value") == "value set"
    assert await computer("focus", ref="@s1:e3") == "focused"
    assert await computer("click", ref="s1:e6") == "clicked"
    assert await computer("select", ref="@s1:e5", text="Arial", headed=True) == "selected"
    assert await computer("check", ref="@s1:e7") == "checked"
    assert await computer("uncheck", ref="@s1:e8") == "unchecked"
    assert await computer("scroll", ref="@s1:e9", direction="up", amount=5) == "scrolled"
    assert await computer("double_click", ref="@s1:e10", headed=True) == "double-clicked"
    assert "Ready" in await computer("observe", app="Calculator")
    assert "Ready" in await computer("read", app="Calculator")
    windows = await computer("list_windows", app="Calculator")
    assert "Calculator | Calculator | visible=True | focused=True" in windows

    calls = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    by_cmd: dict[str, list[dict]] = {}
    for call in calls:
        by_cmd.setdefault(call["cmd"], []).append(call)
    first_launch, second_launch, bundle_launch = by_cmd["launch"]
    assert "--activate" not in first_launch["argv"] and "--headed" not in first_launch["argv"]
    assert "--activate" in second_launch["argv"] and "--headed" in second_launch["argv"]
    assert bundle_launch["argv"][:2] == ["launch", "com.apple.calculator"]
    assert ["focus-window", "--app", "Calculator", "--headed"] == by_cmd["focus-window"][0]["argv"]
    assert by_cmd["click"][0]["argv"][1] == "@s1:e6"
    typed = by_cmd["type"][0]
    assert typed["stdin"] == "hello" and "--headed" in typed["argv"]
    assert by_cmd["set-value"][0]["stdin"] == "value"
    assert ["select", "@s1:e5", "Arial"] == by_cmd["select"][0]["argv"][:3]
    assert "--direction" in by_cmd["scroll"][0]["argv"]
    assert "up" in by_cmd["scroll"][0]["argv"] and "5" in by_cmd["scroll"][0]["argv"]
    assert "--headed" in by_cmd["double-click"][0]["argv"]
    observe_argv = by_cmd["snapshot"][0]["argv"]
    read_argv = by_cmd["snapshot"][1]["argv"]
    assert "--interactive-only" in observe_argv
    assert "--interactive-only" not in read_argv

    with pytest.raises(ToolError, match="Use --headed for focus fallback"):
        await computer("type", ref="deny", text="blocked")

    with pytest.raises(ToolError, match="scroll direction"):
        await computer("scroll", ref="@s1:e9", direction="sideways")
    with pytest.raises(ToolError, match="scroll amount"):
        await computer("scroll", ref="@s1:e9", amount=0)


def test_snapshot_summary_text_only_filters_controls_and_keeps_tail():
    children = [
        {"role": "button", "name": "Reaction button", "ref_id": "@s1:e1"},
        *[
            {"role": "statictext", "name": f"line {index}", "value": f"line {index}"}
            for index in range(300)
        ],
        {"role": "statictext", "name": "hi from bloofi", "value": "hi from bloofi"},
        {
            "role": "textfield",
            "name": "Message @Bloofi",
            "ref_id": "@s1:e999",
            "available_actions": ["SetValue", "SetFocus"],
        },
        {"role": "button", "name": "Dark", "ref_id": "@s1:e1002", "states": ["selected"]},
        {"role": "button", "name": "Auto", "ref_id": "@s1:e1004"},
        {
            "role": "radiobutton",
            "name": "Show scroll bars",
            "value": "1",
            "ref_id": "@s1:e1003",
            "states": ["checked", "selected"],
        },
    ]
    payload = {
        "ok": True,
        "data": {
            "app": "Discord",
            "snapshot_id": "s1",
            "ref_count": 2,
            "complete": True,
            "tree": {"role": "window", "name": "@Bloofi - Discord", "children": children},
        },
    }
    full = _snapshot_text(payload)
    assert "Reaction button" in full
    text_only = _snapshot_text(payload, text_only=True)
    assert "text_only=true" in text_only
    assert "Reaction button" not in text_only
    assert "lines omitted" in text_only
    assert "hi from bloofi" in text_only  # newest messages survive the cap
    assert "@s1:e999 | textfield | Message @Bloofi" in text_only  # composer survives too
    assert "@s1:e1002 | button | Dark | states=selected" in text_only
    assert (
        "@s1:e1003 | radiobutton | Show scroll bars | value=1 | states=checked,selected"
        in text_only
    )
    assert "@s1:e1004 | button | Auto" not in text_only
    assert len(text_only) <= 24_000


def test_snapshot_text_only_caps_huge_table_cells():
    payload = {
        "ok": True,
        "data": {
            "app": "Activity Monitor",
            "snapshot_id": "s1",
            "complete": False,
            "tree": {
                "role": "window",
                "name": "Activity Monitor",
                "children": [
                    {"role": "cell", "name": f"process {index}", "ref_id": f"@s1:e{index}"}
                    for index in range(120)
                ]
                + [{"role": "statictext", "name": "CPU tab active"}],
            },
        },
    }
    text_only = _snapshot_text(payload, text_only=True)
    assert "process 0" in text_only
    assert "process 59" in text_only
    assert "process 60" not in text_only
    assert "(60 cell lines omitted)" in text_only
    assert "CPU tab active" in text_only


@pytest.mark.asyncio
async def test_fast_native_input_uses_makiinput_and_preserves_batch_observations(
    native_driver, tmp_path, monkeypatch
):
    driver_log = tmp_path / "driver.jsonl"
    fast_log = tmp_path / "fast.jsonl"
    native_driver(
        f"""import json, sys
from pathlib import Path
args = sys.argv[1:]
if '--headed' in args:
    args.remove('--headed')
cmd = args[0]
with Path({str(driver_log)!r}).open('a', encoding='utf-8') as fh:
    fh.write(json.dumps({{'cmd': cmd, 'argv': args}}) + '\\n')
if cmd == 'get':
    print(json.dumps({{'ok': True, 'data': {{'value': {{'x': 100, 'y': 200, 'width': 40, 'height': 20}}}}}}))
elif cmd == 'snapshot':
    print(json.dumps({{'ok': True, 'data': {{'tree': {{'role': 'statictext', 'name': 'Ready', 'value': 'Ready'}}, 'snapshot_id': 's1'}}}}))
else:
    print(json.dumps({{'ok': True, 'data': {{}}}}))
"""
    )
    helper = tmp_path / "MakiInput"
    helper.write_text(
        f"""#!{sys.executable}
import json, sys
from pathlib import Path
for line in sys.stdin:
    request = json.loads(line)
    with Path({str(fast_log)!r}).open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(request) + '\\n')
    print(json.dumps({{'outcome': 'ok'}}), flush=True)
""",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    monkeypatch.setenv("MACHINA_FAST_INPUT", "1")
    monkeypatch.setenv("MACHINA_MAKI_INPUT", str(helper))

    assert await computer("press", key="return", app="FakeApp") == "pressed"
    assert await computer("type", ref="@s1:e1", text="hello", app="FakeApp") == "typed"
    result = json.loads(
        await computer(
            "run",
            app="FakeApp",
            steps=[
                {"action": "click", "ref": "@s1:e2"},
                {"action": "type", "text": "hi"},
                {"action": "press", "key": "return"},
            ],
        )
    )
    assert result["ok"] is True and result["completed"] == 3

    driver_cmds = [
        json.loads(line)["cmd"]
        for line in driver_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert "press" not in driver_cmds
    assert "type" not in driver_cmds
    assert "click" not in driver_cmds
    assert driver_cmds.count("focus-window") == 3
    focus_calls = [
        json.loads(line)["argv"]
        for line in driver_log.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line)["cmd"] == "focus-window"
    ]
    assert all("--timeout-ms" not in argv for argv in focus_calls)
    # Every batch input still gets a fresh post-action observation.
    assert driver_cmds.count("snapshot") == 3
    assert driver_cmds.count("get") == 3  # single type + two batch bounds lookups

    fast_calls = [
        call
        for call in (
            json.loads(line)
            for line in fast_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        )
        if call.get("action") != "frontmost"
    ]
    assert [call["action"] for call in fast_calls] == [
        "global_key",  # press return
        "global_click",  # focus/click the text field
        "global_type",
        "global_click",  # batch click
        "global_click",  # batch type focuses its field
        "global_type",
        "global_key",  # batch press return
    ]
    assert fast_calls[0]["chord"] == "return"
    assert all(
        call.get("x") == 120.0 and call.get("y") == 210.0
        for call in fast_calls
        if call["action"] == "global_click"
    )


@pytest.mark.asyncio
async def test_locate_instant_and_guarded_batch_verify_fresh_observation(
    native_driver, tmp_path, monkeypatch
):

    from machina.tools.computer_guard import acting_lock

    log = tmp_path / "calls.jsonl"
    state = tmp_path / "state.json"
    monkeypatch.setenv("MACHINA_COMPUTER_LOCK", str(tmp_path / "computer.lock"))
    native_driver(
        f"""import json, sys
from pathlib import Path
args = sys.argv[1:]
cmd = args[0]
session = args[args.index('--session') + 1] if '--session' in args else 'global'
ref = '@s' + session + ':e1'
log = Path({str(log)!r})
state = Path({str(state)!r})
record = {{'cmd': cmd, 'argv': args, 'stdin': sys.stdin.read() if '--stdin' in args else ''}}
with log.open('a', encoding='utf-8') as fh:
    fh.write(json.dumps(record) + '\\n')
clicked = state.exists()
if cmd == 'snapshot':
    label = 'Saved' if clicked else 'Save'
    print(json.dumps({{'ok': True, 'data': {{'app': 'Finder', 'snapshot_id': 'snap-' + session, 'ref_count': 1, 'complete': True, 'tree': {{'role': 'button', 'name': label, 'ref_id': ref}}}}}}))
elif cmd == 'click':
    assert args[1] == ref, args
    state.write_text('clicked')
    print('{{"ok": true}}')
elif cmd == 'press':
    print('{{"ok": true}}')
elif cmd == 'launch':
    print('{{"ok": true}}')
else:
    print('{{"ok": true}}')
"""
    )
    worker = uuid.uuid4()
    token = current_session_id.set(worker)
    try:
        located = await computer("locate", app="Finder", text="Save")
        assert located.startswith(f"ref=@s{worker}:e1")
        assert "unique=true" in located

        observed = await computer("instant", text="observe", app="Finder")
        assert "Save" in observed

        assert await computer("instant", text="open Finder") == "launched"
        # Deterministic find command returns the same grounded ref.
        found = await computer("instant", text="find Save", app="Finder")
        assert f"@s{worker}:e1" in found
        with pytest.raises(ToolError, match="Not a deterministic instant command"):
            await computer("instant", text="scroll down a bit")

        # Preflight rejects the entire malformed batch before invoking anything.
        log.write_text("")
        with pytest.raises(ToolError, match="requires a snapshot ref"):
            await computer("run", app="Finder", steps=[{"action": "observe"}, {"action": "click"}])
        assert log.read_text() == ""

        result = json.loads(
            await computer(
                "run",
                app="Finder",
                steps=[
                    {"action": "locate", "text": "Save"},
                    {"action": "click", "ref": "$last"},
                    {"action": "press", "key": "cmd+s"},
                ],
            )
        )
        assert result["ok"] is True and result["completed"] == 3
        assert result["steps"][0]["action"] == "locate"
        assert result["steps"][1]["output"] == "clicked"
        assert result["steps"][1]["changed"] is True
        assert result["steps"][2]["changed"] is False
        calls = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
        assert [call["cmd"] for call in calls] == [
            "snapshot",  # locate
            "click",
            "snapshot",  # post-click observation
            "press",
            "snapshot",  # post-press observation
        ]
        assert calls[1]["argv"][1] == f"@s{worker}:e1"

        # A second computer-use task cannot act while the desktop lock is held.
        held = acting_lock(tmp_path / "computer.lock")
        held.__enter__()
        try:
            with pytest.raises(ToolError, match="already acting|Another computer-use task"):
                await computer("instant", text="open Finder")
        finally:
            held.__exit__(None, None, None)
    finally:
        current_session_id.reset(token)


@pytest.mark.asyncio
async def test_read_and_observe_default_to_the_active_app(monkeypatch):
    from contextlib import contextmanager

    from machina.tools import computer as computer_mod

    @contextmanager
    def fake_lock():
        yield

    calls = []

    async def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[0] == "launch":
            return {"ok": True, "data": {}}
        if args[0] == "snapshot":
            assert "--app" in args and args[args.index("--app") + 1] == "Discord", args
            return {
                "ok": True,
                "data": {
                    "app": "Discord",
                    "snapshot_id": "s1",
                    "ref_count": 0,
                    "complete": True,
                    "tree": {"role": "window", "name": "Discord", "children": []},
                },
            }
        raise AssertionError(args)

    monkeypatch.setattr(computer_mod, "acting_lock", fake_lock)
    monkeypatch.setattr(computer_mod, "_run_agent_desktop", fake_run)

    async def check():
        token = computer_mod._active_app.set("")
        try:
            await computer_mod.computer(action="launch", app="Discord", headed=False)
            await computer_mod.computer(action="read", headed=False)
            await computer_mod.computer(action="observe", headed=False)
        finally:
            computer_mod._active_app.reset(token)


    await check()
    snapshots = [call for call in calls if call[0] == "snapshot"]
    assert len(snapshots) == 2
    assert all(call[call.index("--app") + 1] == "Discord" for call in snapshots)


@pytest.mark.asyncio
async def test_read_falls_back_to_frontmost_app_when_global_inventory_times_out(monkeypatch):

    from machina.tools import computer as computer_mod

    calls = []

    async def fake_run(args, **kwargs):
        calls.append(list(args))
        if args[0] == "snapshot" and "--app" not in args:
            raise ToolError(
                "Global application window inventory did not stabilize before deadline. "
                "Use observe for a fresh reference."
            )
        return {
            "ok": True,
            "data": {
                "app": "Discord",
                "snapshot_id": "s1",
                "ref_count": 0,
                "complete": True,
                "tree": {"role": "window", "name": "Discord", "children": []},
            },
        }

    async def fake_hint():
        return "Discord"

    monkeypatch.setattr(computer_mod, "_run_agent_desktop", fake_run)
    monkeypatch.setattr(computer_mod, "_frontmost_app_hint", fake_hint)
    token = computer_mod._active_app.set("")
    try:
        await computer_mod.computer(action="read", headed=False)
    finally:
        computer_mod._active_app.reset(token)
    snapshots = [call for call in calls if call[0] == "snapshot"]
    assert len(snapshots) == 1
    assert snapshots[0][snapshots[0].index("--app") + 1] == "Discord"
