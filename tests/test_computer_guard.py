"""Guardrails ported from OpenSky/Freefall: atomic batches, instant commands, lock and change gate."""

from __future__ import annotations

import threading

import pytest
from PIL import Image

from machina.tools.computer_guard import (
    ChangeGate,
    ComputerBusy,
    ComputerGuardError,
    acting_lock,
    classify_step,
    instant_command,
    locate_control,
    validate_batch,
)


def test_batch_validation_is_atomic_and_bounded():
    steps = validate_batch(
        [
            {"action": "observe", "app": "Finder"},
            {"action": "click", "ref": "@s1:e1"},
            {"action": "type", "ref": "@s1:e2", "text": "hello"},
            {"action": "press", "key": "cmd+s"},
            {"action": "wait", "waitMs": 5},
        ],
        app="Finder",
    )
    assert [step["action"] for step in steps] == ["observe", "click", "type", "press", "wait"]
    assert steps[0]["app"] == "Finder"
    assert steps[2]["risk"] == "input"
    assert steps[2]["app"] == "Finder"

    assert len(validate_batch([{"action": "wait", "waitMs": 1}] * 16)) == 16
    for invalid in (
        [],
        [{"action": "observe"}] * 17,
        [{"action": "click"}],
        [{"action": "type", "ref": "@s1:e1"}],
        [{"action": "type", "ref": "@s1:e1", "text": "x" * 501}],
        [{"action": "press", "key": "cmd+rm"}],
        [{"action": "open_url", "url": "file:///etc/passwd"}],
        [{"action": "desktop", "bundle": "x"}],
        [{"action": "observe"}, {"action": "unknown"}],
        [{"action": "observe", "extra": 1}],
        [{"action": "wait", "waitMs": 99_999}],
    ):
        with pytest.raises(ComputerGuardError):
            validate_batch(invalid)
    # "All or nothing": a bad second step refuses the first before execution.
    with pytest.raises(ComputerGuardError):
        validate_batch([{"action": "observe"}, {"action": "click"}])


def test_native_batch_controls_are_preflighted_and_classified():
    steps = validate_batch(
        [
            {"action": "list_windows", "app": "Finder"},
            {"action": "double_click", "ref": "@s1:e1"},
            {"action": "set_value", "ref": "@s1:e2", "text": "hello"},
            {"action": "select", "ref": "@s1:e3", "text": "Arial"},
            {"action": "check", "ref": "@s1:e4"},
            {"action": "scroll", "ref": "@s1:e5", "direction": "up", "amount": 4},
        ],
        app="Calculator",
    )
    assert [step["action"] for step in steps] == [
        "list_windows",
        "double_click",
        "set_value",
        "select",
        "check",
        "scroll",
    ]
    assert steps[0]["risk"] == "read"
    assert steps[1]["risk"] == "input"
    assert steps[2]["risk"] == "input" and steps[2]["app"] == "Calculator"
    assert steps[3]["text"] == "Arial"
    assert steps[5]["direction"] == "up" and steps[5]["amount"] == 4
    chained = validate_batch(
        [
            {"action": "click", "ref": "@s1:e1"},
            {"action": "type", "text": "hello"},
            {"action": "press", "key": "return"},
        ]
    )
    assert chained[1]["ref"] == "$last"
    assert chained[1]["text"] == "hello"
    located = validate_batch(
        [
            {"action": "locate", "text": "Message"},
            {"action": "click", "ref": "$last"},
            {"action": "type", "text": "hi"},
        ]
    )
    assert located[1]["ref"] == "$last"
    assert located[2]["ref"] == "$last"

    for invalid in (
        [{"action": "select", "ref": "@s1:e1"}],
        [{"action": "select", "ref": "@s1:e1", "text": "a\nb"}],
        [{"action": "scroll", "ref": "@s1:e1", "direction": "sideways"}],
        [{"action": "scroll", "ref": "@s1:e1", "amount": 0}],
        [{"action": "double_click"}],
        [{"action": "set_value", "ref": "@s1:e1", "text": "x" * 501}],
    ):
        with pytest.raises(ComputerGuardError):
            validate_batch(invalid)


def test_risk_labels_cover_new_native_controls():
    assert classify_step({"action": "list_windows"}) == "read"
    assert classify_step({"action": "scroll", "key": "down"}) == "input"
    assert classify_step({"action": "check"}) == "input"
    assert classify_step({"action": "set_value", "text": "Please delete it"}) == "confirm"
    assert classify_step({"action": "select", "text": "Send invoice"}) == "confirm"
    assert classify_step({"action": "double_click", "name": "Delete account"}) == "confirm"
    assert classify_step({"action": "double_click", "name": "Save"}) == "input"


def test_risk_labels_flag_irreversible_or_credential_actions():
    assert classify_step({"action": "observe"}) == "read"
    assert classify_step({"action": "click", "name": "Save"}) == "input"
    assert classify_step({"action": "click", "name": "Delete account"}) == "confirm"
    assert classify_step({"action": "type", "text": "Please send the invoice"}) == "confirm"
    assert classify_step({"action": "type", "text": "line one\nline two"}) == "confirm"
    assert classify_step({"action": "press", "key": "cmd+q"}) == "confirm"


def test_instant_commands_are_deterministic_and_bounded():
    assert instant_command("please open Finder")["action"] == "launch"
    assert instant_command("observe") == {"action": "observe"}
    assert instant_command("open https://example.com/x") == {
        "action": "open_url",
        "url": "https://example.com/x",
    }
    assert instant_command("find Save") == {"action": "locate", "text": "Save"}
    assert instant_command("press cmd+l") == {"action": "press", "key": "cmd+l"}
    assert instant_command("type hello there") == {"action": "type", "text": "hello there"}
    with pytest.raises(ComputerGuardError):
        instant_command("scroll down a bit")
    with pytest.raises(ComputerGuardError):
        instant_command("open ../evil")
    with pytest.raises(ComputerGuardError):
        instant_command("press cmd+rm")


def _payload() -> dict:
    return {
        "ok": True,
        "data": {
            "app": "Finder",
            "snapshot_id": "s9",
            "tree": {
                "role": "window",
                "children": [
                    {"role": "button", "name": "Save", "ref_id": "@s9:e1"},
                    {"role": "button", "name": "Save As", "ref_id": "@s9:e2"},
                    {"role": "textfield", "name": "Name", "ref_id": "@s9:e3"},
                ],
            },
        },
    }


def test_locate_control_requires_unique_match_with_optional_role():
    exact = locate_control(_payload(), "save")
    assert exact["unique"] and exact["match"]["ref"] == "@s9:e1"
    ambiguous = locate_control(_payload(), "Sa")
    assert not ambiguous["unique"] and ambiguous["count"] == 2
    contains = locate_control(_payload(), "Name")
    assert contains["unique"] and contains["match"]["ref"] == "@s9:e3"
    missing = locate_control(_payload(), "Delete")
    assert not missing["unique"] and missing["count"] == 0
    assert locate_control(_payload(), "Name", role="button")["count"] == 0
    assert locate_control(_payload(), "Name", role="text field")["match"]["ref"] == "@s9:e3"
    search_payload = {
        "data": {
            "snapshot_id": "s2",
            "tree": {
                "role": "window",
                "children": [{"role": "textfield", "name": "Apple Maps", "ref_id": "@s2:e1"}],
            },
        }
    }
    found = locate_control(search_payload, "Search", role="searchField")
    assert found["unique"] and found["match"]["ref"] == "@s2:e1"
    suggestions = {
        "data": {
            "snapshot_id": "s3",
            "tree": {
                "role": "window",
                "children": [
                    {
                        "role": "button",
                        "name": "Toronto Pearson International Airport, Canada",
                        "ref_id": "@s3:e1",
                    },
                    {"role": "button", "name": "Toronto, ON Canada", "ref_id": "@s3:e2"},
                    {"role": "button", "name": "Toronto, OH United States", "ref_id": "@s3:e3"},
                ],
            },
        }
    }
    picked = locate_control(suggestions, "Toronto")
    assert picked["unique"] and picked["match"]["ref"] == "@s3:e2"


def test_validate_batch_accepts_common_model_spellings_and_app_context() -> None:
    plan = validate_batch(
        [
            {"action": "launch"},
            {"action": "waitMs", "text": "800"},
            {"action": "type", "text": "17*23"},
            {"action": "read", "text_only": True},
        ],
        app="Calculator",
    )
    assert [step["action"] for step in plan] == ["launch", "wait", "type", "read"]
    assert plan[0]["app"] == "Calculator"
    assert plan[1]["waitMs"] == 800
    assert plan[2]["app"] == "Calculator" and "ref" not in plan[2]
    assert plan[3]["text_only"] is True
    aliased = validate_batch(
        [
            {"action": "set_value", "ref": "@s1:e1", "value": "Toronto"},
            {"action": "wait", "ms": 900},
        ]
    )
    assert aliased[0]["text"] == "Toronto" and aliased[1]["waitMs"] == 900

    settings = validate_batch(
        [
            {"action": "launch", "bundle": "com.apple.systempreferences"},
            {"action": "wait", "ms": 1200},
            {"action": "locate", "text": "Appearance", "role": "cell"},
            {"action": "click"},
            {"action": "read"},
        ]
    )
    assert settings[0]["bundle"] == "com.apple.systempreferences"
    assert settings[1]["waitMs"] == 1200
    assert settings[2]["role"] == "cell"
    assert settings[3]["ref"] == "$last"
    both = validate_batch(
        [
            {"action": "launch", "app": "Calculator", "bundle": "com.apple.calculator"},
            {"action": "type", "text": "1+1"},
        ]
    )
    assert both[0]["app"] == "Calculator" and both[0]["bundle"] == "com.apple.calculator"
    assert both[1]["app"] == "Calculator" and "ref" not in both[1]
    keyed = validate_batch(
        [
            {"action": "launch", "app": "Calculator", "headed": True},
            {"action": "press", "key": "Escape"},
            {"action": "type", "text": "17*23"},
            {"action": "press", "key": "return"},
        ]
    )
    assert keyed[2]["action"] == "type" and "ref" not in keyed[2]


def test_acting_lock_serializes_desktop_control(tmp_path):
    lock_path = tmp_path / "acting.lock"
    entered = threading.Event()
    release = threading.Event()
    outcome: list[str] = []

    def holder() -> None:
        with acting_lock(lock_path):
            entered.set()
            release.wait(timeout=5)

    worker = threading.Thread(target=holder)
    worker.start()
    assert entered.wait(timeout=2)
    try:
        with pytest.raises(ComputerBusy):
            with acting_lock(lock_path):
                outcome.append("should not enter")
    finally:
        release.set()
        worker.join(timeout=5)
    with acting_lock(lock_path):
        outcome.append("released")
    assert outcome == ["released"]


def test_change_gate_keeps_changed_frames_and_heartbeats():
    gate = ChangeGate(threshold=1.5, heartbeat_s=2.0)
    black = Image.new("RGB", (64, 48), "black")
    white = Image.new("RGB", (64, 48), "white")
    assert gate.check(black, 0.0) == (True, True, 255.0)
    keep, changed, score = gate.check(black, 0.5)
    assert not keep and not changed and score == 0.0
    keep, changed, score = gate.check(black, 2.5)
    assert keep and not changed, "heartbeat keeps a stable screen fresh"
    keep, changed, score = gate.check(white, 3.0)
    assert keep and changed and score > 200
    gate.reset()
    assert gate.check(white, 4.0)[0] is True
