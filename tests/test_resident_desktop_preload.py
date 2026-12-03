"""Desktop workers get the approved tool schema on their first model step."""

import uuid
from types import SimpleNamespace

from machina.core.context_prep import ContextPreparer
from machina.core.tool_projection import currently_visible_tool_names
from machina.resident import desktop


def test_desktop_tools_preload_only_in_an_owned_desktop_worker():
    prep = ContextPreparer(
        SimpleNamespace(
            dynamic_tools=True,
            delegated=True,
            allowed_tools=["resident_desktop_run", "tool_load"],
        )
    )
    prep._reset_dynamic_tool_state_if_needed()
    assert "resident_desktop_run" not in currently_visible_tool_names()
    token = desktop.worker_turn.set((uuid.uuid4(), "fixture-claim"))
    try:
        prep._reset_dynamic_tool_state_if_needed()
        assert "resident_desktop_run" in currently_visible_tool_names()
        assert "resident_desktop_press" not in currently_visible_tool_names()
    finally:
        desktop.worker_turn.reset(token)
        prep._reset_dynamic_tool_state_if_needed()


def test_desktop_tools_preload_when_the_worker_has_every_tool():
    """allowed_tools=None means the whole registry; still preload desktop."""
    prep = ContextPreparer(
        SimpleNamespace(
            dynamic_tools=True,
            delegated=True,
            allowed_tools=None,
            _tool_defs=lambda: [
                SimpleNamespace(name="resident_desktop_run"),
                SimpleNamespace(name="resident_desktop_press"),
                SimpleNamespace(name="calendar_find_slot"),
                SimpleNamespace(name="web_form_submit"),
            ],
        )
    )
    token = desktop.worker_turn.set((uuid.uuid4(), "fixture-claim"))
    try:
        prep._reset_dynamic_tool_state_if_needed()
        visible = currently_visible_tool_names()
        assert "resident_desktop_run" in visible
        assert "resident_desktop_press" in visible
        assert "calendar_find_slot" in visible
        assert "web_form_submit" in visible
    finally:
        desktop.worker_turn.reset(token)
        prep._reset_dynamic_tool_state_if_needed()
