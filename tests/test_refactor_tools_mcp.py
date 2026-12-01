"""MCP result normalization never exceeds the configured byte budget."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

mcp_types = pytest.importorskip("mcp.types")

from machina.connectors.mcp_client import MCPConnection  # noqa: E402
from machina.connectors.models import ConnectorConfig  # noqa: E402


@dataclass
class _Result:
    content: list
    structuredContent: object = None
    isError: bool = False


def _connection(*, result_limit: int) -> MCPConnection:
    config = ConnectorConfig(
        id="demo",
        transport="streamable_http",
        endpoint="https://example.com/mcp",
        result_limit=result_limit,
    )
    return MCPConnection(config)


def test_structured_truncation_respects_the_byte_limit() -> None:
    limit = 120
    connection = _connection(result_limit=limit)
    result = _Result(
        content=[mcp_types.TextContent(type="text", text="t" * 100)],
        structuredContent={"blob": "y" * 120},
    )

    outcome = connection._normalize("demo__tool", result, mcp_types)

    assert outcome.truncated is True
    assert outcome.structured is None
    assert len(outcome.text.encode("utf-8")) <= limit


def test_small_limits_still_emit_a_bounded_result() -> None:
    connection = _connection(result_limit=5)
    result = _Result(
        content=[mcp_types.TextContent(type="text", text="abcdefghij")],
        structuredContent={"blob": "y" * 50},
    )

    outcome = connection._normalize("demo__tool", result, mcp_types)

    assert len(outcome.text.encode("utf-8")) <= 5
    assert outcome.truncated is True


@dataclass
class _NoStructuredResult:
    content: list
    isError: bool = False


def test_text_only_result_is_capped() -> None:
    connection = _connection(result_limit=40)
    result = _NoStructuredResult(content=[mcp_types.TextContent(type="text", text="z" * 200)])

    outcome = connection._normalize("demo__tool", result, mcp_types)

    assert len(outcome.text.encode("utf-8")) <= 40
    assert outcome.truncated is True


def test_unstructured_normalize_ignores_missing_structured_content() -> None:
    connection = _connection(result_limit=1000)
    result = SimpleNamespace(
        content=[mcp_types.TextContent(type="text", text="short")],
        isError=False,
    )
    outcome = connection._normalize("demo__tool", result, mcp_types)
    assert outcome.ok is True
    assert outcome.text == "short"
    assert outcome.truncated is False
