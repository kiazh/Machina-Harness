"""Maki's bounded screen-sketch drawing route and Windows desktop contract."""

from __future__ import annotations

import json

import pytest

from machina.core.exceptions import ToolError
from machina.resident import desktop, platform_support, sketch
from machina.tools.computer import action_spec


def test_sketch_validates_text_shapes_and_boards() -> None:
    steps = sketch.validate_steps(
        [
            {"op": "clear"},
            {"op": "text", "text": "Fine.", "x": 0.5, "y": 0.3, "size": "lg"},
            {"op": "line", "x1": 0.1, "y1": 0.2, "x2": 0.9, "y2": 0.2, "color": "vermilion"},
            {"op": "rect", "x": 0.2, "y": 0.2, "w": 0.4, "h": 0.3},
            {"op": "circle", "x": 0.5, "y": 0.5, "r": 0.2},
            {"op": "path", "points": [[0.2, 0.2], [0.4, 0.5], [0.8, 0.6]]},
            {"op": "grid", "x": 0.2, "y": 0.2, "w": 0.5, "h": 0.5, "rows": 3, "cols": 3},
            {
                "op": "tictactoe",
                "x": 0.5,
                "y": 0.5,
                "marks": ["X", "O", "", "", "", "", "", "", ""],
            },
            {"op": "chess", "x": 0.5, "y": 0.5, "size": 0.5, "showPieces": True},
        ]
    )
    assert [step["op"] for step in steps] == [
        "clear",
        "text",
        "line",
        "rect",
        "circle",
        "path",
        "grid",
        "tictactoe",
        "chess",
    ]
    assert steps[7]["marks"][0] == "X"


def test_sketch_rejects_unbounded_or_malformed_steps() -> None:
    with pytest.raises(ToolError):
        sketch.validate_steps([])
    with pytest.raises(ToolError):
        sketch.validate_steps([{"op": "nope"}])
    with pytest.raises(ToolError):
        sketch.validate_steps([{"op": "text", "text": "x" * 700}])
    with pytest.raises(ToolError):
        sketch.validate_steps([{"op": "chess", "x": 4}])
    with pytest.raises(ToolError):
        sketch.validate_steps([{"op": "tictactoe", "marks": ["X"]}])
    with pytest.raises(ToolError):
        sketch.validate_steps([{"op": "path", "points": [[0.1, 0.1]]}])


def test_sketch_action_is_a_safe_overlay_route() -> None:
    spec = action_spec(
        {
            "action": "sketch",
            "sketch": [{"op": "chess", "x": 0.5, "y": 0.5}],
        }
    )
    assert spec["operation"] == "context.read"
    assert spec["capabilities"] == []
    assert spec["targets"] == ["Maki screen overlay"]
    content = json.loads(spec["content"])
    assert content["steps"][0]["op"] == "chess"


@pytest.mark.asyncio
async def test_sketch_execute_records_an_overlay_event(monkeypatch) -> None:
    from machina.resident import store

    events: list[tuple[str, str, dict]] = []

    async def capture(source, kind, payload):
        events.append((source, kind, payload))

    monkeypatch.setattr(store, "log_event", capture)
    result = await sketch.execute([{"op": "chess", "x": 0.5, "y": 0.5}])
    assert "Drew 1 mark" in result
    assert events and events[0][0:2] == ("overlay", "sketch")
    assert events[0][2]["steps"][0]["op"] == "chess"


def test_windows_desktop_sequence_accepts_app_executable(monkeypatch) -> None:
    monkeypatch.setattr(platform_support, "is_macos", lambda: False)
    monkeypatch.setattr(platform_support, "is_windows", lambda: True)
    spec = desktop.sequence_spec(
        {
            "bundle": "mspaint.exe",
            "steps": [
                {"action": "open"},
                {"action": "click", "x": 100, "y": 200},
                {"action": "type", "text": "hello"},
            ],
        }
    )
    assert spec["operation"] == desktop.SEQUENCE_OPERATION
    assert "mspaint.exe" in spec["content"]
    with pytest.raises(ToolError, match="Windows app"):
        desktop.sequence_spec({"bundle": "../bad.exe", "steps": [{"action": "open"}]})


def test_unsupported_platform_desktop_action_still_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(platform_support, "is_macos", lambda: False)
    monkeypatch.setattr(platform_support, "is_windows", lambda: False)
    with pytest.raises(ToolError, match="desktop companion"):
        desktop.action_spec({"bundle": "com.example.App", "label": "Go"})
