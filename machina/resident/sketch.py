"""Bounded drawing commands for Maki's screen overlay.

The model-facing ``computer(action="sketch")`` route validates a small,
normalized drawing language here and records it as one ``resident_events`` row
(``source=overlay, kind=sketch``). The native Maki front end watches that event
stream and draws the strokes, text, chessboards, and tic-tac-toe boards in the
transparent screen overlay. The backend never opens windows or sends input.
"""

from __future__ import annotations

import json
import math
from typing import Any

MAX_STEPS = 48
MAX_TEXT = 600
MAX_PATH_POINTS = 200
_COLOR = frozenset({"paper", "vermilion", "ink"})
_SIZES = frozenset({"sm", "md", "lg", "xl"})
_ALIGN = frozenset({"left", "center", "right"})
_TONE = frozenset({"paper", "ink", "accent"})
_STYLE = frozenset({"serif", "mono"})


def _error(message: str) -> Exception:
    from machina.core.exceptions import ToolError

    return ToolError(message)


def _number(value: Any, name: str, minimum: float, maximum: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(float(value)):
        raise _error(f"sketch {name} must be a finite number")
    number = float(value)
    if not minimum <= number <= maximum:
        raise _error(f"sketch {name} must be between {minimum} and {maximum}")
    return round(number, 4)


def _int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise _error(f"sketch {name} must be an integer in {minimum}..{maximum}")
    return value


def _text(value: Any, name: str, *, maximum: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        raise _error(f"sketch {name} must be a string")
    value = value.strip("\n")
    if not value.strip():
        raise _error(f"sketch {name} must be non-empty")
    if len(value) > maximum:
        raise _error(f"sketch {name} is too long (max {maximum})")
    if any(character in value for character in ("\x00", "\r")) or any(
        not character.isprintable() and character != "\n" for character in value
    ):
        raise _error(f"sketch {name} contains unsupported characters")
    return value


def _points(value: Any) -> list[list[float]]:
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_PATH_POINTS:
        raise _error(f"sketch path needs 2..{MAX_PATH_POINTS} points")
    result = []
    for index, point in enumerate(value):
        if (
            not isinstance(point, (list, tuple))
            or len(point) != 2
            or type(point[0]) not in (int, float)
            or type(point[1]) not in (int, float)
        ):
            raise _error(f"sketch path point {index + 1} must be [x, y]")
        result.append(
            [
                _number(point[0], "x", -0.25, 1.25),
                _number(point[1], "y", -0.25, 1.25),
            ]
        )
    return result


def _normalize_step(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise _error("Every sketch step must be an object")
    op = raw.get("op")
    if not isinstance(op, str) or not op:
        raise _error("Every sketch step needs an op")
    if op == "clear":
        return {"op": "clear"}
    if op == "line":
        return {
            "op": "line",
            "x1": _number(raw.get("x1"), "x1", -0.25, 1.25),
            "y1": _number(raw.get("y1"), "y1", -0.25, 1.25),
            "x2": _number(raw.get("x2"), "x2", -0.25, 1.25),
            "y2": _number(raw.get("y2"), "y2", -0.25, 1.25),
            **({} if raw.get("color") is None else {"color": _color(raw.get("color"))}),
            **(
                {}
                if raw.get("width") is None
                else {"width": _number(raw.get("width"), "width", 1, 8)}
            ),
        }
    if op == "path":
        return {
            "op": "path",
            "points": _points(raw.get("points")),
            **({} if raw.get("color") is None else {"color": _color(raw.get("color"))}),
            **(
                {}
                if raw.get("width") is None
                else {"width": _number(raw.get("width"), "width", 1, 8)}
            ),
        }
    if op == "rect":
        return {
            "op": "rect",
            "x": _number(raw.get("x"), "x", -0.25, 1.25),
            "y": _number(raw.get("y"), "y", -0.25, 1.25),
            "w": _number(raw.get("w"), "w", 0.01, 1.5),
            "h": _number(raw.get("h"), "h", 0.01, 1.5),
            **({} if raw.get("color") is None else {"color": _color(raw.get("color"))}),
            **(
                {}
                if raw.get("width") is None
                else {"width": _number(raw.get("width"), "width", 1, 8)}
            ),
        }
    if op == "circle":
        return {
            "op": "circle",
            "x": _number(raw.get("x"), "x", -0.25, 1.25),
            "y": _number(raw.get("y"), "y", -0.25, 1.25),
            "r": _number(raw.get("r"), "r", 0.01, 0.75),
            **({} if raw.get("color") is None else {"color": _color(raw.get("color"))}),
            **(
                {}
                if raw.get("width") is None
                else {"width": _number(raw.get("width"), "width", 1, 8)}
            ),
        }
    if op == "grid":
        return {
            "op": "grid",
            "x": _number(raw.get("x"), "x", -0.25, 1.25),
            "y": _number(raw.get("y"), "y", -0.25, 1.25),
            "w": _number(raw.get("w"), "w", 0.01, 1.5),
            "h": _number(raw.get("h"), "h", 0.01, 1.5),
            "rows": _int(raw.get("rows", 2), "rows", 1, 12),
            "cols": _int(raw.get("cols", 2), "cols", 1, 12),
            **({} if raw.get("color") is None else {"color": _color(raw.get("color"))}),
            **(
                {}
                if raw.get("width") is None
                else {"width": _number(raw.get("width"), "width", 1, 8)}
            ),
        }
    if op == "text":
        step: dict[str, Any] = {
            "op": "text",
            "text": _text(raw.get("text"), "text"),
        }
        if raw.get("x") is not None:
            step["x"] = _number(raw.get("x"), "x", 0, 1)
        if raw.get("y") is not None:
            step["y"] = _number(raw.get("y"), "y", 0, 1)
        if raw.get("size") is not None:
            step["size"] = _enum(raw.get("size"), "size", _SIZES)
        if raw.get("align") is not None:
            step["align"] = _enum(raw.get("align"), "align", _ALIGN)
        if raw.get("tone") is not None:
            step["tone"] = _enum(raw.get("tone"), "tone", _TONE)
        if raw.get("style") is not None:
            step["style"] = _enum(raw.get("style"), "style", _STYLE)
        return step
    if op in {"tictactoe", "chess"}:
        step = {"op": op}
        if raw.get("x") is not None:
            step["x"] = _number(raw.get("x"), "x", 0, 1)
        if raw.get("y") is not None:
            step["y"] = _number(raw.get("y"), "y", 0, 1)
        if raw.get("size") is not None:
            step["size"] = _number(raw.get("size"), "size", 0.16, 0.86)
        if op == "tictactoe":
            marks = raw.get("marks")
            if marks is not None:
                if not isinstance(marks, list) or len(marks) != 9:
                    raise _error("sketch tictactoe marks must be 9 cells")
                normalized = []
                for mark in marks:
                    if not isinstance(mark, str) or mark.upper() not in {"", "X", "O"}:
                        raise _error("sketch tictactoe marks must be '', 'X', or 'O'")
                    normalized.append(mark.upper())
                step["marks"] = normalized
        else:
            for key in ("showPieces", "flip", "coords"):
                if raw.get(key) is not None:
                    if type(raw.get(key)) is not bool:
                        raise _error(f"sketch {key} must be a boolean")
                    step[key] = raw[key]
        return step
    raise _error(f"Unknown sketch op: {op!r}")


def _enum(value: Any, name: str, allowed: frozenset[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise _error(f"sketch {name} must be one of {', '.join(sorted(allowed))}")
    return value


def _color(value: Any) -> str:
    if not isinstance(value, str) or value not in _COLOR:
        raise _error("sketch color must be paper, vermilion, or ink")
    return value


def validate_steps(steps: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise _error(f"sketch requires 1..{MAX_STEPS} drawing steps")
    normalized = [_normalize_step(step) for step in steps]
    encoded = json.dumps({"steps": normalized}, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > 6_000:
        raise _error("sketch drawing is too large (max 6000 bytes)")
    return normalized


def sketch_spec(args: dict[str, Any]) -> dict[str, Any]:
    """Broker mapping for a visual-only overlay drawing."""

    steps = validate_steps(
        args.get("steps") if args.get("steps") is not None else args.get("sketch")
    )
    content = json.dumps({"steps": steps}, ensure_ascii=False, separators=(",", ":"))
    return {
        "operation": "context.read",
        "targets": ["Maki screen overlay"],
        "capabilities": [],
        "content": content,
    }


async def execute(steps: Any) -> str:
    normalized = validate_steps(steps)
    from machina.resident import store

    await store.log_event("overlay", "sketch", {"steps": normalized})
    cleared = sum(1 for step in normalized if step.get("op") == "clear")
    if cleared and len(normalized) == 1:
        return "Cleared the screen."
    return f"Drew {len(normalized)} mark{'s' if len(normalized) != 1 else ''} on screen."


def event_steps(payload: Any) -> list[dict[str, Any]]:
    """Re-validate overlay event payloads before trusting them in a reader."""

    if not isinstance(payload, dict):
        return []
    try:
        return validate_steps(payload.get("steps"))
    except Exception:
        return []
