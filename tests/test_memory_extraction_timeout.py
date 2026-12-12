"""Extraction-call timeout configuration."""

from __future__ import annotations

import pytest

from machina.core.config import DEFAULTS, validate_value


def test_extraction_timeout_default_and_bounds() -> None:
    assert DEFAULTS["memory_extraction_timeout"] == 30.0
    assert validate_value("memory_extraction_timeout", "180") == 180.0
    assert validate_value("memory_extraction_timeout", 1.5) == 1.5
    with pytest.raises(ValueError, match="memory_extraction_timeout"):
        validate_value("memory_extraction_timeout", 0.5)
    with pytest.raises(ValueError, match="memory_extraction_timeout"):
        validate_value("memory_extraction_timeout", 601)


def test_extraction_effort_defaults_to_low_and_is_validated() -> None:
    assert DEFAULTS["memory_extraction_effort"] == "low"
    assert validate_value("memory_extraction_effort", "LOW") == "low"
    assert validate_value("memory_extraction_effort", "high") == "high"
    assert validate_value("memory_extraction_effort", "default") == ""
    with pytest.raises(ValueError, match="memory_extraction_effort"):
        validate_value("memory_extraction_effort", "extreme")


def test_extraction_output_budget_default_and_bounds() -> None:
    assert DEFAULTS["memory_extraction_max_tokens"] == 4096
    assert validate_value("memory_extraction_max_tokens", "8192") == 8192
    with pytest.raises(ValueError, match="memory_extraction_max_tokens"):
        validate_value("memory_extraction_max_tokens", 100)
    with pytest.raises(ValueError, match="memory_extraction_max_tokens"):
        validate_value("memory_extraction_max_tokens", 40000)
