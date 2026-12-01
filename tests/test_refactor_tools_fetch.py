"""Pinned fetcher: validated-address fallback and bounded cleanup."""

from __future__ import annotations

import pytest

from machina.security import fetch


class _FakeSocket:
    """Minimal socket double for one HTTP/1.1 response."""

    def __init__(self, *, refuse: bool = False, response: bytes = b"") -> None:
        self.refuse = refuse
        self.connected: list[tuple[str, int]] = []
        self.timeouts: list[float] = []
        self.sent = b""
        self.closed = False
        self._response = bytearray(response or b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

    def settimeout(self, value: float) -> None:
        self.timeouts.append(value)

    def connect(self, address: tuple[str, int]) -> None:
        self.connected.append(address)
        if self.refuse:
            raise ConnectionRefusedError("connection refused")

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, size: int) -> bytes:
        chunk = bytes(self._response[:size])
        del self._response[:size]
        return chunk

    def close(self) -> None:
        self.closed = True


def _install_sockets(monkeypatch, sockets: list[_FakeSocket]) -> list[_FakeSocket]:
    created: list[_FakeSocket] = []

    def factory(_family, _type):
        created.append(sockets[len(created)])
        return created[-1]

    monkeypatch.setattr(fetch.socket, "socket", factory)
    monkeypatch.setattr(
        fetch, "_bounded_resolve", lambda _host, timeout=None: ["93.184.216.34", "1.1.1.1"]
    )
    return created


def test_second_validated_address_is_tried_when_first_refuses(monkeypatch) -> None:
    refused = _FakeSocket(refuse=True)
    usable = _FakeSocket()
    created = _install_sockets(monkeypatch, [refused, usable])

    assert fetch.pinned_fetch("http://example.com/page") == "ok"
    assert len(created) == 2
    assert refused.connected == [("93.184.216.34", 80)]
    assert refused.closed is True
    assert usable.connected == [("1.1.1.1", 80)]
    assert usable.closed is True
    assert usable.sent.startswith(b"GET /page HTTP/1.1\r\nHost: example.com")
    assert all(value > 0 for value in usable.timeouts)


def test_all_validated_addresses_failing_is_a_typed_fetch_error(monkeypatch) -> None:
    first = _FakeSocket(refuse=True)
    second = _FakeSocket(refuse=True)
    _install_sockets(monkeypatch, [first, second])

    with pytest.raises(fetch.FetchError, match="connection to example.com failed"):
        fetch.pinned_fetch("http://example.com/")
    assert first.closed is True
    assert second.closed is True


def test_oversized_body_is_refused_during_transfer(monkeypatch) -> None:
    body = b"x" * 64
    socket = _FakeSocket(
        response=b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body
    )
    _install_sockets(monkeypatch, [socket])

    with pytest.raises(fetch.FetchError, match="byte cap"):
        fetch.pinned_fetch("http://example.com/", max_bytes=16)
