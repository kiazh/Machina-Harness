"""Focused regressions for the tools/integrations audit P1 fixes."""

from __future__ import annotations

import io
import json

import pytest

from machina.connectors.models import CallOutcome
from machina.core.exceptions import ToolError, ValidationError
from machina.permissions.policy import build_request, decide
from machina.permissions.tools import action_for_tool
from machina.tools import agents, browser, repo, web_form
from machina.tools import opencli as opencli_module
from machina.tools.base import ToolRegistry, registry
from machina.tools.file import _READ_OFFSET_SCAN_BYTES, _read_page

_SESSION = "00000000-0000-0000-0000-000000000001"


def _addresses(*ips: str) -> list[tuple]:
    return [("", 0, 0, "", (ip, 0)) for ip in ips]


def _decision(tool: str, args: dict, *, approved: bool = False):
    spec = action_for_tool(tool, args)
    request = build_request(
        **spec,
        tool=tool,
        mode="ask",
        session_id=_SESSION,
        agent_id="harness",
    )
    grants = []
    if approved:
        grants = [
            {
                "session_id": _SESSION,
                "agent_id": "harness",
                "mode": "ask",
                "capability": "mutating-tool",
                "scope_path": None,
                "scope_type": "file",
                "grant_kind": "once",
                "digest": request.digest,
            }
        ]
    return request, decide(request, grants)


def test_opencli_resolves_all_answers_and_rejects_private_dns(monkeypatch):
    monkeypatch.setattr(
        opencli_module,
        "_getaddrinfo",
        lambda *a, **k: _addresses("93.184.216.34", "127.0.0.1"),
    )
    with pytest.raises(ToolError, match="local or private"):
        opencli_module.plan_opencli(
            site="browser", command="open", args=["https://127.0.0.1.nip.io/x"], session="task"
        )


def test_opencli_accepts_public_ipv4_and_ipv6(monkeypatch):
    monkeypatch.setattr(
        opencli_module,
        "_getaddrinfo",
        lambda *a, **k: _addresses("93.184.216.34", "2606:4700::1111"),
    )
    plan = opencli_module.plan_opencli(
        site="browser", command="open", args=["https://public.example/x"], session="task"
    )
    assert plan.resolved_ips == ("2606:4700::1111", "93.184.216.34")


def test_opencli_dns_failure_fails_closed(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("resolver down")

    monkeypatch.setattr(opencli_module, "_getaddrinfo", fail)
    with pytest.raises(ToolError, match="could not verify"):
        opencli_module.plan_opencli(
            site="browser", command="open", args=["https://internal.example/x"], session="task"
        )


def test_opencli_rejects_metadata_address(monkeypatch):
    monkeypatch.setattr(
        opencli_module, "_getaddrinfo", lambda *a, **k: _addresses("169.254.169.254")
    )
    with pytest.raises(ToolError, match="local or private"):
        opencli_module.plan_opencli(
            site="browser", command="open", args=["https://metadata.example/x"], session="task"
        )


def test_opencli_rechecks_destination_before_execution(monkeypatch):
    answers = iter([_addresses("93.184.216.34"), _addresses("10.0.0.5")])
    monkeypatch.setattr(opencli_module, "_getaddrinfo", lambda *a, **k: next(answers))
    monkeypatch.setattr(opencli_module, "_binary", lambda: "/usr/bin/true")

    def forbidden(*args, **kwargs):
        raise AssertionError("execution must not start after DNS changed")

    monkeypatch.setattr(opencli_module, "_run_plan", forbidden)
    with pytest.raises(ToolError, match="local or private"):
        import asyncio

        asyncio.run(
            opencli_module.opencli(
                site="browser", command="open", args=["https://public.example/x"], session="task"
            )
        )


def test_opencli_download_wait_is_not_a_read():
    with pytest.raises(ToolError):
        opencli_module.plan_opencli(
            site="browser",
            command="wait",
            args=["download", "invoice.pdf"],
            session="task",
        )


def test_index_document_requires_review_and_carries_write_effect():
    request, decision = _decision("index_document", {"path": "notes.md"})
    assert decision.verdict == "pending"
    assert "fx:rag.write" in request.capabilities
    assert "rag.write" in registry.get_tool("index_document").effects
    _, approved = _decision("index_document", {"path": "notes.md"}, approved=True)
    assert approved.verdict == "allowed"


def test_delegate_and_browser_tools_require_review():
    for tool, args in (
        ("delegate", {"agent": "builder", "task": "ship it"}),
        ("browser_verify", {"url": "http://127.0.0.1:8000"}),
        ("web_verify", {"path": "."}),
    ):
        request, decision = _decision(tool, args)
        assert decision.verdict == "pending", tool
        assert "mutating-tool" in request.capabilities
        _, approved = _decision(tool, args, approved=True)
        assert approved.verdict == "allowed", tool


def test_non_overwriting_workspace_move_is_routine(tmp_path):
    from machina.permissions.commands import routine_project_command

    root = tmp_path / "workspace"
    root.mkdir()
    (root / "source.txt").write_text("sample", encoding="utf-8")
    (root / "directory").mkdir()
    assert routine_project_command(["mv", "-n", "source.txt", "target.txt"], str(root), root)
    assert not routine_project_command(["mv", "source.txt", "target.txt"], str(root), root)
    assert not routine_project_command(["mv", "-n", "source.txt", "../target.txt"], str(root), root)
    assert not routine_project_command(["mv", "-n", "directory", "target"], str(root), root)


def test_delegate_wait_is_bounded_by_the_tool_contract():
    assert agents._delegate_wait_limit(3600) == agents._INLINE_WAIT_MAX
    assert agents._delegate_wait_limit(None) == agents._INLINE_WAIT_DEFAULT
    assert agents._delegate_wait_limit(0, headless=True) == 0
    assert action_for_tool("delegate", {"agent": "x"})["timeout"] == (
        agents._SETUP_WAIT_SECONDS + agents._INLINE_WAIT_MAX
    )


def test_web_form_schema_accepts_fields_object():
    tool = registry.get_tool("web_form_submit")
    args = {
        "url": "https://jobs.example.test/roles/analyst",
        "action": "https://jobs.example.test/applications",
        "revision": "abc123",
        "fields": {"email": "a@example.com"},
        "confirmation": "Application received",
        "receipt_key": "key-1",
    }
    registry._validate_tool_args(tool, args)
    with pytest.raises(ValidationError, match="expected type 'object'"):
        registry._validate_tool_args(tool, {**args, "fields": "email=a@example.com"})


def test_web_form_unknown_outcome_is_typed_failure():
    report = web_form._submission_report(
        CallOutcome(ok=False, outcome_unknown=True, error="timeout"), "Application received"
    )
    assert report.is_error is True
    assert report.outcome_unknown is True
    assert json.loads(report)["confirmed"] is False


def test_browser_effects_are_declared():
    assert browser.registry.get_tool("browser_verify").effects == ("exec",)
    assert browser.registry.get_tool("web_verify").effects == ("exec", "net")


def test_duplicate_registration_preserves_effects():
    local = ToolRegistry()

    @local.register(name="effectful", description="first", effects=("exec", "delegate"))
    def first() -> str:
        return "first"

    @local.register(name="effectful", description="override")
    def second() -> str:
        return "second"

    assert set(local.get_tool("effectful").effects) == {"exec", "delegate"}


def test_repo_activate_declares_provider_network_effect():
    assert set(repo.registry.get_tool("repo_activate").effects) >= {"fs.write", "net", "delegate"}


class _CountingStream(io.StringIO):
    def __init__(self, text: str):
        super().__init__(text)
        self.reads = 0

    def readline(self, size=-1):
        self.reads += 1
        return super().readline(size)


def test_read_file_offset_scan_is_bounded():
    stream = _CountingStream("x\n" * 1_000_000)
    _, _, _, _, scan_limited = _read_page(
        stream, offset=10_000_000, limit=1, max_bytes=1024, path="huge.txt"
    )
    assert scan_limited is True
    assert stream.reads * 2 <= _READ_OFFSET_SCAN_BYTES + 2
