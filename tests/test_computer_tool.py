"""The single computer-use router and its hidden backends."""

from __future__ import annotations

from machina.tools.base import registry
from machina.tools.computer import _snapshot_text, action_spec


def test_model_sees_one_computer_surface() -> None:
    names = {definition.name for definition in registry.get_tool_definitions()}
    assert "computer" in names
    assert "opencli" not in names
    assert "resident_desktop_run" not in names
    assert "resident_desktop_press" not in names


def test_snapshot_summary_keeps_refs_and_values() -> None:
    payload = {
        "ok": True,
        "data": {
            "app": "Chrome",
            "snapshot_id": "s1",
            "ref_count": 2,
            "complete": True,
            "tree": {
                "role": "window",
                "children": [
                    {
                        "role": "textfield",
                        "name": "Address and search bar",
                        "value": "https://example.com",
                        "ref_id": "@s1:e1",
                        "available_actions": ["SetValue", "TypeText"],
                    },
                    {
                        "role": "button",
                        "name": "Submit",
                        "ref_id": "@s1:e2",
                        "available_actions": ["Click"],
                    },
                ],
            },
        },
    }
    text = _snapshot_text(payload)
    assert "@s1:e1" in text
    assert "https://example.com" in text
    assert "@s1:e2" in text
    assert "Submit" in text


def test_native_action_routes_to_desktop_review() -> None:
    spec = action_spec({"action": "observe", "app": "Finder"})
    assert spec["operation"] == "tool.computer"
    assert "desktop" in spec["capabilities"]
    assert spec["targets"] == ["Finder"]


def test_browser_action_reuses_opencli_policy() -> None:
    spec = action_spec({"action": "browser", "command": "state", "session": "maki-test"})
    assert spec["operation"] == "tool.opencli"
    assert "opencli-read" in spec["capabilities"]
