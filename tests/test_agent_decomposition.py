"""The decomposed agent seams preserve their callable contracts."""

from __future__ import annotations

from machina.core.agent import ReActAgent
from machina.core.tool_results import ToolResultRecorder


def _condense_history_messages() -> list[dict]:
    content = "HEAD" + ("x" * 5000) + "TAIL"
    return [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call-1", "function": {"name": "terminal"}}],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": content},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "call-2", "function": {"name": "terminal"}}],
        },
        {"role": "tool", "tool_call_id": "call-2", "content": content},
    ]


def test_condense_history_remains_callable_on_class_and_instance():
    agent = ReActAgent(provider=object(), agent_id="harness")

    # Regression: the move dropped @staticmethod, turning `messages` into self.
    class_history = _condense_history_messages()
    ReActAgent._condense_history(class_history, stale_chars=300)
    assert class_history[1]["content"].startswith("HEAD")
    assert class_history[1]["content"].endswith("TAIL")
    assert len(class_history[1]["content"]) < 500
    assert class_history[3]["content"].startswith("HEAD" + "x" * 100)

    instance_history = _condense_history_messages()
    agent._condense_history(instance_history, stale_chars=300)
    assert instance_history[1]["content"] == class_history[1]["content"]
    assert instance_history[3]["content"] == class_history[3]["content"]


def test_fallback_final_content_is_static():
    text = ReActAgent._fallback_final_content([{"tool": "read_file"}, {"tool": "edit_file"}])

    assert "2 tool call(s)" in text
    assert "read_file" in text


def test_tool_entry_labels_a_paused_action():
    recorder = ToolResultRecorder(object())

    entry = recorder.tool_entry(
        {"name": "terminal", "args": {}, "result": "", "_needs_approval": {"id": "x"}}
    )

    assert entry["outcome"] == "paused"
    assert entry["needs_approval"] == {"id": "x"}
