"""Postgres-safe text sanitization for context search_text.

Regression for CharacterNotInRepertoireError: binary/raw tool output (ffmpeg
logs, hex dumps) contains NUL and C0 control bytes that Postgres text/tsvector
columns reject, which otherwise failed every context flush for the turn.
"""

from __future__ import annotations

from machina.core.context import _pg_safe_text, _search_text_for


def test_strips_nul_byte() -> None:
    assert _pg_safe_text("hello\x00world") == "helloworld"
    assert "\x00" not in _pg_safe_text("\x00\x00binary\x00output")


def test_strips_c0_controls_but_keeps_tab_newline_cr() -> None:
    assert _pg_safe_text("a\x07b\x1bc") == "abc"  # BEL, ESC dropped
    assert _pg_safe_text("keep\ttab\nnewline\rcr") == "keep\ttab\nnewline\rcr"


def test_clean_text_is_returned_unchanged() -> None:
    value = "ordinary text with punctuation: 123, ok!"
    assert _pg_safe_text(value) is value or _pg_safe_text(value) == value


def test_search_text_for_output_is_pg_safe() -> None:
    st = _search_text_for({"content": "out\x00put", "result": "more\x1fdata"})
    assert st is not None
    assert "\x00" not in st and "\x1f" not in st


def test_empty_and_none_safe() -> None:
    assert _pg_safe_text("") == ""
    assert _search_text_for({}) is None
