"""Platform metadata must not leak into prompts, memory, or token budgets."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TOKEN_AND_MEMORY_PATHS = (
    "machina/core/prompt.py",
    "machina/core/assembler.py",
    "machina/core/compression.py",
    "machina/memory/store.py",
    "machina/memory/consolidator.py",
    "machina/memory/retriever.py",
)


def test_platform_metadata_is_not_in_the_prompt_or_memory_path() -> None:
    for relative in TOKEN_AND_MEMORY_PATHS:
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "machina.platform" not in text, relative


def test_platform_contract_has_a_live_gateway_consumer() -> None:
    registry = (ROOT / "machina/gateway/features/__init__.py").read_text(encoding="utf-8")
    assert "from machina.gateway.features.platform_feature import platform_contract" in registry
    assert '"platform.contract": platform_contract' in registry
