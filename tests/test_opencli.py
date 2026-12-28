"""OpenCLI integration: allowlist, JSON contract, bounds and permissions."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path

import pytest

from machina.core.exceptions import ToolError
from machina.permissions.policy import build_request, decide
from machina.permissions.tools import action_for_tool
from machina.tools import opencli as opencli_module
from machina.tools.agents import current_session_id
from machina.tools.computer import computer
from machina.tools.opencli import opencli, opencli_status

_FAKE = """\
#!/usr/bin/env python3
import json
import os
import sys
import time

args = sys.argv[1:]
log = os.environ.get("OPENCLI_TEST_LOG")
if log:
    with open(log, "w", encoding="utf-8") as handle:
        json.dump(args, handle)

mode = os.environ.get("OPENCLI_TEST_MODE", "ok")
if args == ["--version"]:
    print("opencli 1.2.3")
    raise SystemExit(0)
if args and args[0] == "doctor":
    connected = mode != "disconnected"
    print(json.dumps({"ok": True, "data": {
        "daemonRunning": True,
        "extensionConnected": connected,
        "connectivity": {"ok": connected},
    }}))
    raise SystemExit(0)
if mode == "sleep":
    with open(os.environ["OPENCLI_TEST_PID"], "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))
    time.sleep(30)
if mode == "exited-launcher":
    if os.fork():
        os._exit(0)
    with open(log, "w", encoding="utf-8") as handle:
        handle.write("child ready")
    time.sleep(0.7)
    with open(log, "w", encoding="utf-8") as handle:
        handle.write("late effect")
    raise SystemExit(0)
if mode == "huge":
    print(json.dumps({"ok": True, "data": "x" * 300000}))
    raise SystemExit(0)
if mode == "error":
    print(json.dumps({"ok": False, "error": {"code": "auth_required", "message": "login"}}))
    raise SystemExit(77)
print(json.dumps({"ok": True, "data": {"argv": args}}))
"""


@pytest.fixture
def fake_opencli(tmp_path, monkeypatch) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "opencli"
    executable.write_text(_FAKE, encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.delenv("MACHINA_OPENCLI_BIN", raising=False)
    log = tmp_path / "argv.json"
    monkeypatch.setenv("OPENCLI_TEST_LOG", str(log))
    return {"bin": bin_dir, "log": log, "pid": tmp_path / "pid"}


def test_browser_get_text_without_selector_reads_page_body() -> None:
    plan = opencli_module.plan_opencli(
        site="browser", command="get", args=["text"], session="study"
    )
    assert plan.argv == ("browser", "get", "text", "--session", "study")
    html = opencli_module.plan_opencli(
        site="browser", command="get", args=["html"], session="study"
    )
    assert html.argv[:4] == ("browser", "get", "html", "--max")


def test_browser_prompt_is_allowlisted_for_private_browser() -> None:
    plan = opencli_module.plan_opencli(
        site="browser", command="prompt", args=["reject"], session="study"
    )
    assert plan.risk == "control"
    assert plan.argv == ("browser", "prompt", "reject", "--session", "study")
    listing = opencli_module.plan_opencli(site="browser", command="prompt", session="study")
    assert listing.argv == ("browser", "prompt", "--session", "study")
    with pytest.raises(ToolError, match="takes 0-1"):
        opencli_module.plan_opencli(
            site="browser", command="prompt", args=["accept", "extra"], session="study"
        )


@pytest.mark.asyncio
async def test_allowlisted_browser_command_returns_json_and_session(fake_opencli) -> None:
    payload = json.loads(await opencli("browser", "state", session="research"))

    assert payload["ok"] is True
    assert payload["data"]["argv"] == ["browser", "state", "--session", "research"]
    assert json.loads(fake_opencli["log"].read_text(encoding="utf-8")) == [
        "browser",
        "state",
        "--session",
        "research",
    ]


@pytest.mark.asyncio
async def test_computer_browser_defaults_are_scoped_to_each_worker(fake_opencli) -> None:
    async def browser_session(worker_id, name=""):
        token = current_session_id.set(worker_id)
        try:
            result = json.loads(
                await computer("browser", command="state", session=name, backend="opencli")
            )
            assert result["ok"], result
            return result["data"]["argv"][-1]
        finally:
            current_session_id.reset(token)

    first, second = uuid.uuid4(), uuid.uuid4()
    assert await asyncio.gather(browser_session(first), browser_session(second)) == [
        f"maki-{first}",
        f"maki-{second}",
    ]
    assert await browser_session(first, "named-existing-session") == "named-existing-session"


@pytest.mark.asyncio
async def test_site_adapter_uses_positional_args_only(fake_opencli) -> None:
    payload = json.loads(await opencli("linkedin", "search", args=["staff engineer"], timeout=30))

    assert payload["data"]["argv"] == ["linkedin", "search", "staff engineer"]


@pytest.mark.asyncio
async def test_opencli_rejects_flags_and_unknown_operations(fake_opencli) -> None:
    with pytest.raises(ToolError, match="flags are not accepted"):
        await opencli("browser", "state", session="research", args=["--session", "evil"])
    with pytest.raises(ToolError, match="not allowlisted"):
        await opencli("browser", "eval", session="research")
    with pytest.raises(ToolError, match="not allowlisted"):
        await opencli("myspace", "top")
    with pytest.raises(ToolError, match="not allowlisted"):
        await opencli("linkedin", "apply")
    with pytest.raises(ToolError, match="explicit `session`"):
        await opencli("browser", "state")
    with pytest.raises(ToolError, match="session names"):
        await opencli("browser", "state", session="research; rm -rf /")


@pytest.mark.asyncio
async def test_browser_open_only_accepts_public_https(fake_opencli) -> None:
    with pytest.raises(ToolError, match="HTTPS"):
        await opencli("browser", "open", args=["javascript:alert(1)"], session="research")
    with pytest.raises(ToolError, match="local or private"):
        await opencli("browser", "open", args=["https://127.0.0.1/"], session="research")
    with pytest.raises(ToolError, match="HTTPS"):
        await opencli("browser", "open", args=["http://example.com/"], session="research")


@pytest.mark.asyncio
async def test_no_shell_interpretation(fake_opencli, tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    payload = json.loads(
        await opencli(
            "browser",
            "fill",
            args=["#search", "$(touch pwned); `id`"],
            session="research",
        )
    )

    assert payload["data"]["argv"][-3] == "$(touch pwned); `id`"
    assert not (tmp_path / "pwned").exists()
    source = Path(opencli_module.__file__).read_text(encoding="utf-8")
    assert "create_subprocess_exec" in source
    assert "shell=True" not in source


@pytest.mark.asyncio
async def test_timeout_terminates_the_process_and_session(fake_opencli, monkeypatch) -> None:
    monkeypatch.setenv("OPENCLI_TEST_MODE", "sleep")
    monkeypatch.setenv("OPENCLI_TEST_PID", str(fake_opencli["pid"]))

    with pytest.raises(ToolError, match="timed out"):
        await opencli("browser", "state", session="research", timeout=5)

    pid = int(fake_opencli["pid"].read_text(encoding="utf-8"))
    for _ in range(40):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("timed-out OpenCLI process was not terminated")


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="fixtures exercise POSIX process-group ownership")
async def test_cancel_computer_browser_stops_group_after_launcher_exits(
    fake_opencli, monkeypatch
) -> None:
    monkeypatch.setenv("OPENCLI_TEST_MODE", "exited-launcher")
    log = fake_opencli["log"]
    action = asyncio.create_task(
        computer("browser", command="state", session="fixture", backend="opencli")
    )
    try:
        async with asyncio.timeout(3):
            while not log.exists() or log.read_text(encoding="utf-8") != "child ready":
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        action.cancel()
        with pytest.raises(asyncio.CancelledError):
            await action
        await asyncio.sleep(0.75)
        assert log.read_text(encoding="utf-8") == "child ready"
    finally:
        if not action.done():
            action.cancel()
            await asyncio.gather(action, return_exceptions=True)


@pytest.mark.asyncio
async def test_output_cap_rejects_oversized_stdout(fake_opencli, monkeypatch) -> None:
    monkeypatch.setenv("OPENCLI_TEST_MODE", "huge")

    with pytest.raises(ToolError, match="safety cap"):
        await opencli("hackernews", "top")


@pytest.mark.asyncio
async def test_missing_binary_returns_actionable_setup(fake_opencli, tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("MACHINA_OPENCLI_BIN", raising=False)

    with pytest.raises(ToolError) as error:
        await opencli("browser", "state", session="research")
    message = str(error.value)
    assert "npm install -g @jackwener/opencli" in message
    assert "Browser Bridge" in message
    assert "opencli doctor" in message


@pytest.mark.asyncio
async def test_command_error_json_is_returned(fake_opencli, monkeypatch) -> None:
    monkeypatch.setenv("OPENCLI_TEST_MODE", "error")

    payload = json.loads(await opencli("linkedin", "inbox"))

    assert payload["ok"] is False
    assert payload["error"]["code"] == "auth_required"


def test_status_reports_version_and_bridge(fake_opencli) -> None:
    status = opencli_status(doctor=True)

    assert status["installed"] is True
    assert status["version"] == "opencli 1.2.3"
    assert status["bridge"] == "connected"


def test_setup_reports_a_verified_browser_connection(fake_opencli) -> None:
    from machina.cli.maintenance import _setup_opencli_line

    line = _setup_opencli_line()

    assert "opencli 1.2.3" in line
    assert "Browser Bridge connected" in line


def test_successful_doctor_command_can_report_an_unavailable_bridge(fake_opencli, monkeypatch):
    from machina.cli.maintenance import _setup_opencli_line

    monkeypatch.setenv("OPENCLI_TEST_MODE", "disconnected")
    assert opencli_status(doctor=True)["bridge"] == "unavailable"
    assert "Browser Bridge unavailable" in _setup_opencli_line()


def test_status_missing_binary_is_actionable(tmp_path, monkeypatch) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("MACHINA_OPENCLI_BIN", raising=False)

    status = opencli_status()

    assert status["installed"] is False
    assert "npm install -g @jackwener/opencli" in status["setup"]


def _request(tool_args: dict, mode: str):
    return build_request(
        **action_for_tool("opencli", tool_args),
        tool="opencli",
        mode=mode,
        session_id="00000000-0000-0000-0000-000000000001",
        agent_id="harness",
    )


def _full_grants(request) -> list[dict]:
    return [
        {
            "session_id": request.session_id,
            "agent_id": "harness",
            "mode": "full",
            "capability": "session",
            "scope_path": None,
            "scope_type": "file",
            "grant_kind": "session",
            "digest": "full-mode-session",
        }
    ]


def test_permission_mapping_reads_controls_and_sends() -> None:
    read = action_for_tool("opencli", {"site": "linkedin", "command": "inbox"})
    control = action_for_tool(
        "opencli",
        {"site": "browser", "command": "fill", "args": ["#q", "hello"], "session": "research"},
    )
    send = action_for_tool(
        "opencli",
        {"site": "linkedin", "command": "safe-send", "args": ["hi"], "session": ""},
    )

    assert read["operation"] == "tool.opencli"
    assert read["capabilities"] == ["opencli-read"]
    assert read["network"] == ["https://www.linkedin.com"]
    assert "description" in json.loads(read["content"])

    assert control["operation"] == "tool.opencli"
    assert "mutating-tool" in control["capabilities"]
    assert "opencli-control" in control["capabilities"]

    assert send["operation"] == "tool.opencli"
    assert "mutating-tool" in send["capabilities"]
    assert "opencli-send" in send["capabilities"]


def test_read_only_policy_by_mode() -> None:
    args = {"site": "browser", "command": "state", "session": "research"}

    assert decide(_request(args, "workspace")).verdict == "allowed"
    assert decide(_request(args, "ask")).verdict == "pending"
    assert decide(_request(args, "sandbox")).verdict == "pending"
    full = _request(args, "full")
    assert decide(full, _full_grants(full)).verdict == "allowed"
    assert decide(full).verdict == "pending"


def test_control_writes_require_approval_except_full() -> None:
    args = {
        "site": "browser",
        "command": "type",
        "args": ["#q", "hello"],
        "session": "research",
    }

    assert decide(_request(args, "ask")).verdict == "pending"
    assert decide(_request(args, "workspace")).verdict == "pending"
    full = _request(args, "full")
    assert decide(full, _full_grants(full)).verdict == "allowed"


@pytest.mark.parametrize("mode", ["ask", "workspace", "full"])
def test_irreversible_sends_are_never_auto_approved(mode: str) -> None:
    request = _request({"site": "linkedin", "command": "safe-send", "args": ["hello"]}, mode)
    grants = _full_grants(request) if mode == "full" else []

    decision = decide(request, grants)

    assert decision.verdict == "pending"
    assert "external send" in decision.reason


def test_browser_click_is_reviewed_even_in_full() -> None:
    request = _request(
        {"site": "browser", "command": "click", "args": ["12"], "session": "research"},
        "full",
    )

    assert decide(request, _full_grants(request)).verdict == "pending"
