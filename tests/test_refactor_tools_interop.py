"""Interop refactor invariants: bounded helpers and one shared process scan."""

from __future__ import annotations

from machina import interop


def test_bounded_never_exceeds_its_limit() -> None:
    assert interop._bounded("abcdef", 100) == "abcdef"
    assert len(interop._bounded("abcdef", 4)) <= 4
    assert interop._bounded("abcdef", 4) == "\n[tr"
    assert len(interop._bounded("a" * 40, 12)) <= 12
    assert interop._bounded("a" * 40, 12).endswith("[truncated]")
    assert interop._bounded("abcdef", 0) == ""


def test_detection_sweep_uses_one_process_scan(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(interop.STATE_ENV_OVERRIDE, str(tmp_path / "state.json"))
    scans: list[list[str]] = []

    def fake_scan() -> list[str]:
        scans.append([])
        return []

    monkeypatch.setattr(interop, "_process_lines", fake_scan)
    monkeypatch.setattr(interop, "_which", lambda _spec: "fake")
    monkeypatch.setattr(interop, "_file_scopes", lambda _spec: [])
    monkeypatch.setattr(interop, "_probe_version", lambda *_args: "v1")
    monkeypatch.setattr(
        interop, "_probe_list", lambda *_args: interop._ListProbe(True, False, "", "not listed")
    )
    monkeypatch.setattr(
        interop,
        "_run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("running state must come from the shared scan")
        ),
    )

    results = interop.detect()

    assert len(scans) == 1
    assert set(results) == set(interop.PLATFORMS)
    assert all(result.installed for result in results.values())
    assert all(result.running is False for result in results.values())


def test_parallel_detection_uses_one_process_scan(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(interop.STATE_ENV_OVERRIDE, str(tmp_path / "state.json"))
    scans: list[list[str]] = []
    monkeypatch.setattr(interop, "_process_lines", lambda: scans.append([]) or [])
    monkeypatch.setattr(interop, "_which", lambda _spec: "fake")
    monkeypatch.setattr(interop, "_file_scopes", lambda _spec: [])
    monkeypatch.setattr(interop, "_probe_version", lambda *_args: "v1")
    monkeypatch.setattr(
        interop, "_probe_list", lambda *_args: interop._ListProbe(True, False, "", "not listed")
    )
    monkeypatch.setattr(
        interop,
        "_run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("running state must come from the shared scan")
        ),
    )

    results = interop.detect_parallel()

    assert len(scans) == 1
    assert set(results) == set(interop.PLATFORMS)


def test_shared_scan_matches_only_harness_processes(monkeypatch) -> None:
    lines = [
        "111 /usr/local/bin/opencode run",
        "222 node /opt/hermes/bin/hermes chat",
        "333 codex-code-mode-host",
        "444 pgrep -fl opencode|codex|hermes",
    ]
    monkeypatch.setattr(interop, "_process_lines", lambda: lines)

    assert interop._is_running(interop.PLATFORMS["opencode"], lines) is True
    assert interop._is_running(interop.PLATFORMS["hermes"], lines) is True
    assert interop._is_running(interop.PLATFORMS["codex"], lines) is False
