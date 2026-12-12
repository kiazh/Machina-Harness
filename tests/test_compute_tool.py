"""Compute tool: schema, binding, sandbox refusal, output retention, agent loop."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

from machina.core import tool_batch as batch_module
from machina.core.exceptions import ToolError, ValidationError
from machina.core.models import LLMResponse
from machina.core.prompt import append_tool_messages
from machina.core.shell_jobs import shell_jobs as global_shell_jobs
from machina.core.tool_results import ToolResultRecorder
from machina.tools import compute as compute_module
from machina.tools.base import registry


def test_compute_schema_and_zero_resident_surface() -> None:
    tool = registry.get_tool("compute")
    assert tool is not None
    assert set(tool.parameters["required"]) == {"language", "code"}
    assert tool.parameters["properties"]["language"]["enum"] == ["python", "shell", "node"]
    from machina.core.tool_projection import CORE_TOOL_NAMES

    assert "compute" not in CORE_TOOL_NAMES


def test_build_argv_keeps_code_as_one_argument() -> None:
    argv, payload = compute_module.build_compute_argv(
        "python", "print('a'); import os; os.system('nope')", container=False
    )
    assert argv[1:] == ["-c", "print('a'); import os; os.system('nope')"]
    assert payload == ""
    shell_argv, shell_payload = compute_module.build_compute_argv(
        "shell", "echo hi && rm -rf /", container=False
    )
    assert shell_payload == "echo hi && rm -rf /"
    assert shell_argv[-1] == "echo hi && rm -rf /"


def _patch_workspace(monkeypatch, tmp_path) -> None:
    from machina.core import execution_context as context_module
    from machina.tools import file as file_module

    monkeypatch.setattr(
        context_module,
        "execution_context",
        lambda tool="", workspace_override=None: SimpleNamespace(
            workspace=tmp_path, mode="full", backend="host"
        ),
    )
    monkeypatch.setattr(file_module, "_base_dir", lambda: tmp_path)


def test_cwd_and_input_path_stay_inside_the_workspace(monkeypatch, tmp_path) -> None:
    _patch_workspace(monkeypatch, tmp_path)
    assert compute_module._resolve_workdir(".") == str(tmp_path.resolve())
    with pytest.raises(ValidationError):
        compute_module._resolve_workdir("..")
    (tmp_path / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    assert compute_module._resolve_input("data.csv") == str((tmp_path / "data.csv").resolve())
    with pytest.raises(ValidationError):
        compute_module._resolve_input("../outside.csv")


def test_snapshot_binds_program_cwd_argv_and_timeout(monkeypatch) -> None:
    from machina.permissions import broker

    argv = ["python", "-c", "print(1)"]
    snapshot = {
        "operation": "process.exec",
        "argv": argv,
        "cwd": "/tmp/work",
        "timeout": 60,
        "shell_payload": "",
    }
    monkeypatch.setattr(broker, "get_execution_context", lambda: snapshot)
    assert (
        compute_module._validate_snapshot(argv=argv, cwd="/tmp/work", timeout=60, shell_payload="")
        == snapshot
    )
    with pytest.raises(ValidationError):
        compute_module._validate_snapshot(
            argv=["python", "-c", "print(2)"], cwd="/tmp/work", timeout=60, shell_payload=""
        )
    with pytest.raises(ValidationError):
        compute_module._validate_snapshot(
            argv=argv, cwd="/tmp/elsewhere", timeout=60, shell_payload=""
        )
    with pytest.raises(ValidationError):
        compute_module._validate_snapshot(argv=argv, cwd="/tmp/work", timeout=30, shell_payload="")
    monkeypatch.setattr(broker, "get_execution_context", lambda: None)
    with pytest.raises(ValidationError):
        compute_module._validate_snapshot(argv=argv, cwd="/tmp/work", timeout=60, shell_payload="")


def test_permission_spec_binds_the_actual_code() -> None:
    from machina.permissions.policy import build_request
    from machina.permissions.tools import action_for_tool

    spec = action_for_tool(
        "compute",
        {"language": "python", "code": "print(1)", "workdir": ".", "timeout": 30},
    )
    assert spec["operation"] == "process.exec"
    assert spec["content"] == "print(1)"
    other = action_for_tool(
        "compute",
        {"language": "python", "code": "print(2)", "workdir": ".", "timeout": 30},
    )
    common = dict(mode="ask", backend="host", workspace=".", session_id="s", agent_id="a")
    first = build_request(
        operation="process.exec",
        argv=spec["argv"],
        cwd=".",
        content=spec["content"],
        timeout=30,
        **common,
    )
    second = build_request(
        operation="process.exec",
        argv=other["argv"],
        cwd=".",
        content=other["content"],
        timeout=30,
        **common,
    )
    assert first.digest != second.digest


def test_policy_asks_without_authority_and_allows_a_full_grant() -> None:
    from machina.permissions.policy import build_request, decide

    argv = ["/usr/bin/python3", "-c", "print(1)"]
    request = build_request(
        operation="process.exec",
        argv=argv,
        cwd=".",
        content="print(1)",
        timeout=30,
        mode="full",
        backend="host",
        workspace=".",
        session_id="session",
        agent_id="agent",
    )
    assert decide(request, []).verdict == "pending"
    grant = {
        "session_id": "session",
        "agent_id": "agent",
        "mode": "full",
        "capability": "session",
        "digest": "full-mode-session",
        "revoked": False,
    }
    assert decide(request, [grant]).verdict == "allowed"


def _fake_job(monkeypatch, *, output: str, returncode: int = 0, truncated: bool = False):
    async def start(*args, **kwargs):
        return SimpleNamespace(id="job-1")

    async def wait(*args, **kwargs):
        return {
            "foreground": True,
            "output": output,
            "returncode": returncode,
            "truncated": truncated,
            "timedOut": False,
        }

    monkeypatch.setattr(global_shell_jobs, "start", start)
    monkeypatch.setattr(global_shell_jobs, "wait_foreground", wait)


async def _run_compute(monkeypatch, tmp_path, code: str = "print(1)"):
    _patch_workspace(monkeypatch, tmp_path)
    monkeypatch.setattr(
        compute_module,
        "_validate_snapshot",
        lambda **kwargs: {"mode": "full", "backend": "host"},
    )
    monkeypatch.setattr(compute_module, "_active_scope", _async_value(("agent", uuid.uuid4())))
    stored: list[dict] = []

    async def store(kind, content, **kwargs):
        stored.append({"kind": kind, "content": content, **kwargs})
        return {"artifact_id": "00000000-0000-0000-0000-000000000001"}

    from machina.core import artifacts as artifacts_module
    from machina.tools.agents import current_session_id

    monkeypatch.setattr(artifacts_module.artifact_store, "store", store)
    token = current_session_id.set(uuid.uuid4())
    try:
        return await compute_module.compute("python", code), stored
    finally:
        current_session_id.reset(token)


def _async_value(value):
    async def inner(*args, **kwargs):
        return value

    return inner


@pytest.mark.asyncio
async def test_small_output_is_returned_verbatim_and_retained(monkeypatch, tmp_path) -> None:
    _fake_job(monkeypatch, output="rows=10\nnorth_total=42.5\n")
    view, stored = await _run_compute(monkeypatch, tmp_path)
    assert "north_total=42.5" in view
    assert stored and stored[0]["content"] == "rows=10\nnorth_total=42.5\n"
    assert stored[0]["upstream_truncated"] is False


@pytest.mark.asyncio
async def test_large_output_returns_bounded_view_with_artifact_pointer(
    monkeypatch, tmp_path
) -> None:
    _fake_job(monkeypatch, output="\n".join(f"data row {index}" for index in range(500)))
    view, stored = await _run_compute(monkeypatch, tmp_path)
    assert len(view) <= 900
    assert "00000000-0000-0000-0000-000000000001" in view
    for line in view.splitlines():
        if line.startswith("[") or line.startswith("…") or not line:
            continue
        assert line.startswith("data row ") or line.startswith("compute ")
    assert len(stored[0]["content"]) > 5_000


@pytest.mark.asyncio
async def test_capture_truncation_is_disclosed(monkeypatch, tmp_path) -> None:
    _fake_job(monkeypatch, output="tail only\n", truncated=True)
    view, stored = await _run_compute(monkeypatch, tmp_path)
    assert "output capture truncated" in view
    assert stored[0]["upstream_truncated"] is True
    assert stored[0]["complete"] is False


@pytest.mark.asyncio
async def test_timeout_raises_tool_error(monkeypatch, tmp_path) -> None:
    _patch_workspace(monkeypatch, tmp_path)
    monkeypatch.setattr(
        compute_module,
        "_validate_snapshot",
        lambda **kwargs: {"mode": "full", "backend": "host"},
    )

    async def start(*args, **kwargs):
        return SimpleNamespace(id="job")

    async def wait(*args, **kwargs):
        return {"foreground": True, "output": "", "returncode": 0, "timedOut": True}

    monkeypatch.setattr(global_shell_jobs, "start", start)
    monkeypatch.setattr(global_shell_jobs, "wait_foreground", wait)
    from machina.tools.agents import current_session_id

    token = current_session_id.set(uuid.uuid4())
    try:
        with pytest.raises(ToolError, match="timed out"):
            await compute_module.compute("python", "print(1)")
    finally:
        current_session_id.reset(token)


@pytest.mark.asyncio
async def test_cancellation_propagates(monkeypatch, tmp_path) -> None:
    _patch_workspace(monkeypatch, tmp_path)
    monkeypatch.setattr(
        compute_module,
        "_validate_snapshot",
        lambda **kwargs: {"mode": "full", "backend": "host"},
    )

    async def start(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(global_shell_jobs, "start", start)
    from machina.tools.agents import current_session_id

    token = current_session_id.set(uuid.uuid4())
    try:
        with pytest.raises(asyncio.CancelledError):
            await compute_module.compute("python", "print(1)")
    finally:
        current_session_id.reset(token)


@pytest.mark.asyncio
async def test_sandbox_mode_refuses_host_execution(monkeypatch, tmp_path) -> None:
    _patch_workspace(monkeypatch, tmp_path)
    monkeypatch.setattr(
        compute_module,
        "_validate_snapshot",
        lambda **kwargs: {"mode": "sandbox", "backend": "host"},
    )
    from machina.core import config as config_module

    monkeypatch.setattr(
        config_module.config, "get", lambda key: "disabled" if key == "terminal_sandbox" else None
    )
    with pytest.raises(ValidationError, match="sandbox execution requires"):
        await compute_module.compute("python", "print(1)")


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


@pytest.mark.asyncio
async def test_agent_loop_discovers_expands_runs_and_retains(monkeypatch, tmp_path) -> None:
    from machina.core.tool_projection import reset_dynamic_tool_state, set_dynamic_allowed_tools
    from machina.permissions.broker import permission_broker
    from machina.tools.tool_loader import tool_search

    reset_dynamic_tool_state()
    set_dynamic_allowed_tools(None)
    assert "compute" in tool_search("large csv aggregate compute", limit=5)

    _patch_workspace(monkeypatch, tmp_path)
    _fake_job(monkeypatch, output="rows=24000\nnorth_total=123456.78\n")
    monkeypatch.setattr(
        compute_module, "_validate_snapshot", lambda **kwargs: {"mode": "full", "backend": "host"}
    )
    monkeypatch.setattr(compute_module, "_active_scope", _async_value(("harness", uuid.uuid4())))
    stored: list[dict] = []

    async def store(kind, content, **kwargs):
        stored.append({"kind": kind, "content": content, **kwargs})
        return {"artifact_id": "00000000-0000-0000-0000-000000000002"}

    from machina.core import artifacts as artifacts_module

    monkeypatch.setattr(artifacts_module.artifact_store, "store", store)

    async def allow(request):
        return request

    monkeypatch.setattr(permission_broker, "guard", allow)
    response = LLMResponse(
        content="",
        model="test",
        tool_calls=[
            {
                "id": "call-1",
                "function": {
                    "name": "tool_invoke",
                    "arguments": json.dumps(
                        {
                            "name": "compute",
                            "arguments": {
                                "language": "python",
                                "code": "import csv; print('rows=24000')",
                                "intent": "row count",
                            },
                        }
                    ),
                },
            }
        ],
    )
    messages: list[dict] = []
    made: list[dict] = []
    pending: list[dict] = []
    events = [
        event
        async for event in batch_module.ToolBatchExecutor(_Host()).execute_stream(
            response,
            messages,
            made,
            uuid.uuid4(),
            pending,
            allowed_tool_names={"tool_invoke", "tool_search", "compute"},
        )
    ]
    names = [event.tool_name for event in events if event.type == "tool_call"]
    assert names == ["compute"]
    assert stored and stored[0]["content"].startswith("rows=24000")
    assert messages[-1]["role"] == "tool"
    assert "rows=24000" in messages[-1]["content"]


@pytest.mark.asyncio
async def test_compute_retains_full_output_for_artifact_recovery(
    disposable_postgres, monkeypatch, tmp_path
):
    from machina.core import artifacts as artifacts_module
    from machina.core import session
    from machina.tools import agents as agents_module
    from machina.tools.artifacts import artifact_search

    database = disposable_postgres
    monkeypatch.setattr(artifacts_module, "db", database)
    monkeypatch.setattr(session, "db", database)
    monkeypatch.setattr(agents_module, "db", database)
    owner = await session.session_manager.create()
    _patch_workspace(monkeypatch, tmp_path)
    _fake_job(
        monkeypatch,
        output="\n".join(f"row {index} retained-needle-7788" for index in range(300)),
    )
    monkeypatch.setattr(
        compute_module, "_validate_snapshot", lambda **kwargs: {"mode": "full", "backend": "host"}
    )
    from machina.tools.agents import current_agent_id, current_session_id

    agent_token = current_agent_id.set(owner.agent_id)
    session_token = current_session_id.set(owner.id)
    try:
        view = await compute_module.compute("python", "print('data')", intent="needle scan")
        assert "artifact" in view
        found = await artifact_search("retained-needle-7788", limit=5, mode="auto")
    finally:
        current_session_id.reset(session_token)
        current_agent_id.reset(agent_token)
    assert "retained-needle-7788" in found
    artifact_id = view.split("artifact ", 1)[1].split(";", 1)[0].strip()
    page = await artifacts_module.artifact_store.read(
        artifact_id, session_id=owner.id, agent_id=owner.agent_id, limit=500
    )
    assert "retained-needle-7788" in page["content"]
