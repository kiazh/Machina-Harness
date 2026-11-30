"""F9: stdio writer keeps terminal/control/approval frames under backpressure."""

from __future__ import annotations

import io
import threading

import machina.gateway.__main__ as gw


def _drain_thread(out: io.StringIO, start: threading.Event, stop: threading.Event) -> None:
    start.set()
    while not stop.is_set():
        pass


def test_f9_terminal_reaches_client_when_normal_full(monkeypatch):
    out = io.StringIO()
    monkeypatch.setattr(gw, "_protocol_out", out)
    # reset queues
    while not gw._write_queue.empty():
        gw._write_queue.get()
    while not gw._write_queue_priority.empty():
        gw._write_queue_priority.get()
    # don't start the real writer; drain manually
    monkeypatch.setattr(gw, "_start_writer", lambda: None)

    # fill normal lane with droppable deltas
    for _ in range(gw._WRITE_QUEUE_MAX + 50):
        gw._write(
            {"jsonrpc": "2.0", "method": "event", "params": {"type": "message.delta", "text": "x"}}
        )
    # normal lane full; deltas dropped. queue size <= max
    assert gw._write_queue.qsize() <= gw._WRITE_QUEUE_MAX

    # terminal goes to priority lane, not dropped
    gw._write(
        {"jsonrpc": "2.0", "method": "event", "params": {"type": "message.complete", "ok": True}}
    )
    assert gw._write_queue_priority.qsize() >= 1

    # JSON-RPC response goes to priority lane
    gw._write({"jsonrpc": "2.0", "id": 7, "result": {"ok": True}})

    # drain priority; terminal present
    gw._drain_priority()
    text = out.getvalue()
    assert "message.complete" in text
    assert '"id": 7' in text or '"id":7' in text


def test_f9_is_priority_classification():
    assert gw._is_priority_frame({"jsonrpc": "2.0", "id": 1, "result": {}}) is True
    assert gw._is_priority_frame({"jsonrpc": "2.0", "id": 1, "error": {"code": 1}}) is True
    assert (
        gw._is_priority_frame(
            {"jsonrpc": "2.0", "method": "event", "params": {"type": "message.complete"}}
        )
        is True
    )
    assert (
        gw._is_priority_frame(
            {"jsonrpc": "2.0", "method": "event", "params": {"type": "needs_approval"}}
        )
        is True
    )
    assert (
        gw._is_priority_frame(
            {"jsonrpc": "2.0", "method": "event", "params": {"type": "turn.ownership_lost"}}
        )
        is True
    )
    # only text deltas droppable
    assert (
        gw._is_priority_frame(
            {"jsonrpc": "2.0", "method": "event", "params": {"type": "message.delta", "text": "x"}}
        )
        is False
    )
