"""Desktop input is full-authority work; only the final send confirms."""

from __future__ import annotations

import pytest

from machina.core.config import config
from machina.permissions.policy import ActionRequest, decide


def _request(operation: str, mode: str = "full") -> ActionRequest:
    return ActionRequest(
        operation=operation,
        mode=mode,
        session_id="00000000-0000-0000-0000-000000000001",
        agent_id="harness",
    )


def _full_grant(session_id: str) -> list[dict]:
    return [
        {
            "session_id": session_id,
            "agent_id": "harness",
            "mode": "full",
            "capability": "session",
            "scope_path": None,
            "scope_type": "file",
            "grant_kind": "session",
            "digest": "full-mode-session",
        }
    ]


@pytest.fixture
def desktop_mode(monkeypatch):
    def set_mode(value: str) -> None:
        monkeypatch.setattr(config, "desktop_confirmation", value)

    return set_mode


def test_full_authority_desktop_runs_without_a_card(desktop_mode) -> None:
    desktop_mode("auto")
    request = _request("tool.resident_desktop_run")
    decision = decide(request, _full_grant(request.session_id))
    assert decision.verdict == "allowed"


def test_desktop_still_asks_without_full_authority(desktop_mode) -> None:
    desktop_mode("auto")
    request = _request("tool.resident_desktop_run", mode="workspace")
    decision = decide(request, [])
    assert decision.verdict == "pending"
    assert "desktop" in decision.reason


def test_always_forces_desktop_review(desktop_mode) -> None:
    desktop_mode("always")
    request = _request("tool.resident_desktop_press")
    assert decide(request, _full_grant(request.session_id)).verdict == "pending"


def test_never_disables_desktop_review(desktop_mode) -> None:
    desktop_mode("never")
    request = _request("tool.resident_desktop_run", mode="workspace")
    decision = decide(request, [])
    assert "desktop" not in decision.reason


def test_final_send_always_confirms(desktop_mode) -> None:
    desktop_mode("never")
    request = _request("tool.apple_mail_send")
    decision = decide(request, _full_grant(request.session_id))
    assert decision.verdict == "pending"
    assert "send" in decision.reason


def test_unknown_desktop_mode_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(config, "get", lambda key: "sometimes")
    request = _request("tool.resident_desktop_run")
    assert decide(request, _full_grant(request.session_id)).verdict == "pending"


def test_private_browser_read_is_allowed_in_ask_mode() -> None:
    request = _request("tool.private_browser", mode="ask")
    request.capabilities = ["private-browser-read"]
    assert decide(request, []).verdict == "allowed"


def test_private_browser_control_asks_without_full_authority() -> None:
    request = _request("tool.private_browser", mode="workspace")
    request.capabilities = ["mutating-tool", "private-browser-control"]
    assert decide(request, []).verdict == "pending"


def test_private_browser_send_always_confirms() -> None:
    request = _request("tool.private_browser", mode="full")
    request.capabilities = ["mutating-tool", "private-browser-send"]
    assert decide(request, _full_grant(request.session_id)).verdict == "pending"
