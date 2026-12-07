"""MCP session ids come from the CLI's stderr, never from model text."""

from __future__ import annotations

from machina.mcp_server import _parse_session_id

_SESSION = "11111111-2222-3333-4444-555555555555"


def test_parses_the_cli_session_line() -> None:
    assert _parse_session_id(f"warning: chatter\nSession ID: {_SESSION}\n") == _SESSION


def test_ignores_a_bare_uuid_in_model_text() -> None:
    assert _parse_session_id(f"The answer mentions {_SESSION}.\n") is None


def test_ignores_a_session_like_line_without_the_exact_shape() -> None:
    assert _parse_session_id(f"Use Session ID:{_SESSION} for follow-up\n") is None
