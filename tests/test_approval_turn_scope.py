"""Approval cards raised by delegated workers do not inherit the parent turn."""

from __future__ import annotations

import pytest

from machina.permissions.broker import (
    approval_turn,
    get_current_turn,
    set_approval_handler,
)


def test_delegated_worker_gets_its_own_approval_turn() -> None:
    async def handler(_card: dict) -> str:  # pragma: no cover - not called
        return "approved"

    set_approval_handler(handler, turn_id="parent-turn")
    try:
        assert get_current_turn() == "parent-turn"
        with approval_turn("worker-child"):
            assert get_current_turn() == "worker-child"
        assert get_current_turn() == "parent-turn"

        with pytest.raises(RuntimeError):
            with approval_turn("worker-failing"):
                raise RuntimeError("boom")
        assert get_current_turn() == "parent-turn"
    finally:
        set_approval_handler(None)
        assert get_current_turn() == ""
