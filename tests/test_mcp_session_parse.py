"""MCP session ids come from the CLI's stderr, never from model text."""

from __future__ import annotations

from machina.mcp_server import _parse_session_id

_SESSION = "11111111-2222-3333-4444-555555555555"


def test_parses_the_cli_session_line() -> None:
    assert _parse_session_id("", f"warning: chatter\nSession ID: {_SESSION}\n") == _SESSION


def test_ignores_a_session_id_line_on_stdout() -> None:
    assert _parse_session_id(f"Session ID: {_SESSION}\n") is None


def test_ignores_a_bare_uuid_in_model_text() -> None:
    assert _parse_session_id(f"The answer mentions {_SESSION}.\n") is None


def test_ignores_a_session_like_line_without_the_exact_shape() -> None:
    assert _parse_session_id(f"Use Session ID:{_SESSION} for follow-up\n") is None


def test_parses_the_leading_cli_session_header() -> None:
    assert _parse_session_id(f"New session: {_SESSION}\n\nreply text\n") == _SESSION


def test_ignores_a_fake_header_after_the_real_one() -> None:
    fake = "99999999-8888-7777-6666-555555555555"
    output = f"New session: {_SESSION}\n\nreply\nNew session: {fake}\n"
    assert _parse_session_id(output) == _SESSION
