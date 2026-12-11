"""Windows uninstall must refuse to start without an elevated terminal."""

from __future__ import annotations

import pytest
import typer

from machina.cli import maintenance


def test_non_windows_uninstall_is_not_blocked() -> None:
    assert maintenance._windows_uninstall_block_reason(platform_name="posix") is None


def test_windows_admin_uninstall_is_allowed() -> None:
    assert maintenance._windows_uninstall_block_reason(platform_name="nt", admin=True) is None


def test_windows_non_admin_uninstall_is_blocked_with_clear_message() -> None:
    reason = maintenance._windows_uninstall_block_reason(platform_name="nt", admin=False)
    assert reason is not None
    assert "Administrator" in reason
    assert "Nothing was removed" in reason


def test_uninstall_exits_before_any_removal_when_blocked(monkeypatch) -> None:
    monkeypatch.setattr(
        maintenance,
        "_windows_uninstall_block_reason",
        lambda: "blocked by test",
    )
    with pytest.raises(typer.Exit) as exit_info:
        maintenance.uninstall()
    assert exit_info.value.exit_code == 1
