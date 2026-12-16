"""Claude Code CLI login provider, auth status, and gateway handoff."""

from __future__ import annotations

import json
import os
import sys

import pytest

from machina.core.context_windows import context_window_for
from machina.core.provider import get_provider
from machina.core.provider.claude_code import ClaudeCodeProvider
from machina.core.provider.models_dev import provider_models
from machina.core.provider.specs import provider_names
from machina.security import claude_code_auth

requires_posix = pytest.mark.skipif(os.name == "nt", reason="fake CLI uses a POSIX shebang")


def _write_fake_cli(tmp_path, body: str, name: str = "claude") -> str:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return str(script)


def _status_cli(tmp_path, *, logged_in: bool, version: str = "2.1.150") -> str:
    payload = json.dumps(
        {
            "loggedIn": logged_in,
            "authMethod": "oauth_token" if logged_in else "none",
            "apiProvider": "firstParty",
        }
    )
    body = f"""
import sys
if sys.argv[1:] == ["--version"]:
    print("{version} (Claude Code)")
    raise SystemExit(0)
if sys.argv[1:] == ["auth", "status", "--json"]:
    print({payload!r})
    raise SystemExit(0)
raise SystemExit(1)
"""
    return _write_fake_cli(tmp_path, body)


def _stream_cli(tmp_path, *, events: list[dict], args_path, stdin_path) -> str:
    body = f"""
import json, sys
from pathlib import Path
Path({str(args_path)!r}).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
Path({str(stdin_path)!r}).write_text(sys.stdin.read(), encoding="utf-8")
events = json.loads({json.dumps(events)!r})
for event in events:
    print(json.dumps(event), flush=True)
raise SystemExit(0)
"""
    return _write_fake_cli(tmp_path, body)


def test_status_reports_installed_version_and_login(monkeypatch, tmp_path) -> None:
    binary = _status_cli(tmp_path, logged_in=True)
    monkeypatch.setenv(claude_code_auth.BINARY_ENV, binary)
    report = claude_code_auth.status()
    assert report["installed"] is True
    assert report["signed_in"] is True
    assert report["version"] == "2.1.150"
    assert report["auth_method"] == "oauth_token"
    assert report["api_provider"] == "firstParty"
    assert report["login_hint"] == ""
    assert report["binary"] == binary


def test_status_signed_out_gives_guidance(monkeypatch, tmp_path) -> None:
    binary = _status_cli(tmp_path, logged_in=False)
    monkeypatch.setenv(claude_code_auth.BINARY_ENV, binary)
    report = claude_code_auth.status()
    assert report["installed"] is True
    assert report["signed_in"] is False
    assert "claude auth login" in report["login_hint"]


def test_status_parses_signed_out_json_even_with_exit_one(monkeypatch, tmp_path) -> None:
    binary = _write_fake_cli(
        tmp_path,
        """
import sys
if sys.argv[1:] == ["--version"]:
    print("2.1.150 (Claude Code)")
    raise SystemExit(0)
if sys.argv[1:] == ["auth", "status", "--json"]:
    print('{"loggedIn": false, "authMethod": "none", "apiProvider": "firstParty"}')
    raise SystemExit(1)
raise SystemExit(1)
""",
    )
    monkeypatch.setenv(claude_code_auth.BINARY_ENV, binary)
    report = claude_code_auth.status()
    assert report["installed"] is True
    assert report["signed_in"] is False
    assert report["error"] is None
    assert "claude auth login" in report["login_hint"]


def test_status_missing_binary_is_honest(monkeypatch) -> None:
    monkeypatch.setenv(claude_code_auth.BINARY_ENV, "")
    monkeypatch.setattr(claude_code_auth.shutil, "which", lambda _name: None)
    report = claude_code_auth.status()
    assert report["installed"] is False
    assert report["signed_in"] is False
    assert claude_code_auth.INSTALL_URL in report["login_hint"]


def test_login_interactive_runs_cli_and_verifies(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))

        class _Done:
            returncode = 0

        return _Done()

    monkeypatch.setattr(claude_code_auth, "find_binary", lambda: "/usr/bin/claude")
    monkeypatch.setattr(claude_code_auth.subprocess, "run", fake_run)
    monkeypatch.setattr(
        claude_code_auth,
        "status",
        lambda _binary=None: {"installed": True, "signed_in": True, "version": "2.1.150"},
    )
    ok, message = claude_code_auth.login_interactive()
    assert ok is True
    assert "Signed in to Claude Code" in message
    assert calls == [["/usr/bin/claude", "auth", "login"]]


def test_catalog_exposes_aliases_and_anthropic_models() -> None:
    rows = provider_models("claude-code")
    ids = [row["id"] for row in rows]
    assert ids[:3] == ["sonnet", "opus", "haiku"]
    assert "claude-sonnet-5-5" in ids
    assert context_window_for("sonnet", "claude-code") == 1_000_000
    assert context_window_for("opus", "claude-code") == 1_000_000
    assert context_window_for("claude-sonnet-5-5", "claude-code") == 1_000_000


def test_factory_registers_claude_code_without_reviving_removed_name() -> None:
    provider = get_provider("claude-code")
    assert isinstance(provider, ClaudeCodeProvider)
    assert provider.model == "sonnet"
    assert "claude-code" in provider_names()
    assert "claude" not in provider_names()
    from machina.core.exceptions import ValidationError

    with pytest.raises(ValidationError):
        get_provider("claude")


@requires_posix
@pytest.mark.asyncio
async def test_provider_streams_text_and_maps_usage(monkeypatch, tmp_path) -> None:
    args_path = tmp_path / "args.json"
    stdin_path = tmp_path / "stdin.txt"
    events = [
        {"type": "system", "subtype": "init", "session_id": "s"},
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": "Hello "},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": "world"},
            },
        },
        {
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": "Hello world"}]},
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "Hello world",
            "usage": {
                "input_tokens": 10,
                "output_tokens": 2,
                "cache_read_input_tokens": 3,
                "cache_creation_input_tokens": 0,
            },
            "total_cost_usd": 0.01,
        },
    ]
    binary = _stream_cli(tmp_path, events=events, args_path=args_path, stdin_path=stdin_path)
    monkeypatch.setenv(claude_code_auth.BINARY_ENV, binary)
    provider = ClaudeCodeProvider(model="sonnet")
    stream = [
        event
        async for event in provider.stream_complete(
            [
                {"role": "system", "content": "You are terse."},
                {"role": "user", "content": "Say hello"},
            ],
            model="sonnet",
        )
    ]
    texts = [event.content for event in stream if event.type == "text"]
    assert texts == ["Hello ", "world"]
    done = next(event for event in stream if event.type == "done")
    assert done.response.content == "Hello world"
    assert done.response.model == "sonnet"
    assert done.response.usage["prompt_tokens"] == 13
    assert done.response.usage["completion_tokens"] == 2
    assert done.response.usage["cache_read_tokens"] == 3
    assert stdin_path.read_text(encoding="utf-8") == "Say hello"
    args = json.loads(args_path.read_text(encoding="utf-8"))
    assert args[0] == "-p"
    assert args[args.index("--model") + 1] == "sonnet"
    assert args[args.index("--system-prompt") + 1] == "You are terse."
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--setting-sources") + 1] == ""
    assert args[args.index("--settings") + 1] == '{"disableAllHooks": true}'
    assert "--strict-mcp-config" in args
    assert "--disable-slash-commands" in args
    assert "--no-session-persistence" in args
    assert "--include-partial-messages" in args


@requires_posix
@pytest.mark.asyncio
async def test_provider_maps_auth_error_without_emitting_error_text(monkeypatch, tmp_path) -> None:
    args_path = tmp_path / "args.json"
    stdin_path = tmp_path / "stdin.txt"
    events = [
        {
            "type": "assistant",
            "error": "authentication_failed",
            "message": {"content": [{"type": "text", "text": "Not logged in · Please run /login"}]},
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "Not logged in · Please run /login",
            "usage": {"input_tokens": 0, "output_tokens": 0},
        },
    ]
    binary = _stream_cli(tmp_path, events=events, args_path=args_path, stdin_path=stdin_path)
    monkeypatch.setenv(claude_code_auth.BINARY_ENV, binary)
    provider = ClaudeCodeProvider(model="sonnet")
    emitted = []
    from machina.core.exceptions import ProviderError

    with pytest.raises(ProviderError) as excinfo:
        async for event in provider.stream_complete([{"role": "user", "content": "hi"}]):
            emitted.append(event)
    message = str(excinfo.value)
    assert "not signed in" in message
    assert "claude auth login" in message
    assert emitted == []


@pytest.mark.asyncio
async def test_gateway_auth_claude_status_login_logout(monkeypatch) -> None:
    from machina.gateway.features import auth_claude

    base = {
        "installed": True,
        "signed_in": False,
        "version": "2.1.150",
        "auth_method": "none",
        "api_provider": "firstParty",
        "binary": "/usr/bin/claude",
        "login_command": "claude auth login",
        "login_hint": "Run `claude auth login` in a terminal, then retry `/login claude status`.",
        "error": None,
    }
    monkeypatch.setattr(claude_code_auth, "status", lambda *_args, **_kwargs: dict(base))
    monkeypatch.setattr(
        claude_code_auth, "open_login_terminal", lambda *_args: (True, "Sign-in terminal opened.")
    )
    status = await auth_claude.auth_claude_status(object(), {})
    assert status["status"]["installed"] is True
    assert status["status"]["signedIn"] is False
    assert status["status"]["version"] == "2.1.150"

    login = await auth_claude.auth_claude_login(object(), {})
    assert login["started"] is True
    assert "Sign-in terminal opened." in login["message"]
    assert login["command"] == "claude auth login"

    no_window = await auth_claude.auth_claude_login(object(), {"no_window": True})
    assert no_window["started"] is False
    assert "claude auth login" in no_window["message"]

    signed_in = dict(base, signed_in=True, auth_method="oauth_token")
    monkeypatch.setattr(claude_code_auth, "status", lambda *_args, **_kwargs: signed_in)
    already = await auth_claude.auth_claude_login(object(), {})
    assert already["started"] is False
    assert "already signed in" in already["message"]

    monkeypatch.setattr(claude_code_auth, "logout", lambda: (True, "Signed out of Claude Code."))
    out = await auth_claude.auth_claude_logout(object(), {})
    assert out["removed"] is True
    assert out["status"]["signedIn"] is True  # status came from the stubbed signed_in report


def test_cli_cc_status_and_removed_name_compatibility(monkeypatch) -> None:
    from typer.testing import CliRunner

    from machina.cli import auth as auth_cli

    monkeypatch.setattr(
        claude_code_auth,
        "status",
        lambda *_args, **_kwargs: {
            "installed": True,
            "signed_in": True,
            "version": "2.1.150",
            "auth_method": "oauth_token",
            "api_provider": "firstParty",
            "login_command": "claude auth login",
        },
    )
    runner = CliRunner()
    result = runner.invoke(auth_cli.app, ["cc", "status", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["signed_in"] is True
    # Preserve the pinned removal contract: the old bare provider/command names
    # stay absent.
    gone = runner.invoke(auth_cli.app, ["claude"])
    assert gone.exit_code == 2
    assert "No such command 'claude'" in gone.output
    help_text = runner.invoke(auth_cli.app, ["--help"]).output
    assert "claude" not in help_text
