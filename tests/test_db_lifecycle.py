import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from machina.db import lifecycle


def test_live_database_lease_survives_multiple_days(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_DB_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(lifecycle, "_managed_container", lambda: "test-database")
    monkeypatch.setattr(lifecycle, "_start_docker_daemon", lambda: True)
    monkeypatch.setattr(lifecycle, "process_start_marker", lambda pid: "current-process")

    run = lifecycle.subprocess.run

    def docker(command, *args, **kwargs):
        if command[0] == "docker":
            return lifecycle.subprocess.CompletedProcess(command, 0, stdout="running\n")
        return run(command, *args, **kwargs)

    monkeypatch.setattr(lifecycle.subprocess, "run", docker)
    lease = lifecycle.acquire("serve")
    assert lease is not None
    age = time.time() - 3 * 24 * 60 * 60
    os.utime(lease.path, (age, age))

    assert [entry["pid"] for entry in lifecycle.live_clients()] == [os.getpid()]
    assert not lifecycle.stop_if_idle()


def test_bad_lease_document_does_not_block_reading_other_leases(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_DB_STATE_DIR", str(tmp_path))
    (tmp_path / "invalid.json").write_text("[]")
    (tmp_path / "valid.json").write_text(json.dumps({"pid": os.getpid(), "role": "serve"}))

    assert [entry["pid"] for entry in lifecycle.live_clients()] == [os.getpid()]
    assert not (tmp_path / "invalid.json").exists()


def test_lease_for_recycled_pid_is_pruned(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_DB_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(lifecycle, "process_start_marker", lambda pid: "new-process")
    path = tmp_path / "recycled.json"
    path.write_text(json.dumps({"pid": os.getpid(), "start_marker": "old-process"}))

    assert lifecycle.live_clients() == []
    assert not path.exists()


def test_lease_update_keeps_old_document_visible_until_publish(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_DB_STATE_DIR", str(tmp_path))
    path = tmp_path / "active.json"
    path.write_text(json.dumps({"pid": os.getpid(), "role": "tui"}))
    original_dump = json.dump

    def read_while_writing(data, stream):
        stream.write("{")
        stream.flush()
        assert lifecycle.live_clients()[0]["child_pid"] == 0
        stream.seek(0)
        original_dump(data, stream)

    monkeypatch.setattr(lifecycle.json, "dump", read_while_writing)
    lifecycle.set_child_pid(lifecycle.DbLease(path, "test-database"), 42)

    assert lifecycle.live_clients()[0]["child_pid"] == 42
    assert list(tmp_path.iterdir()) == [path]


def test_new_client_waits_for_in_progress_container_stop(tmp_path, monkeypatch):
    monkeypatch.setenv("MACHINA_DB_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(lifecycle, "_managed_container", lambda: "test-database")
    monkeypatch.setattr(lifecycle, "_start_docker_daemon", lambda: True)
    monkeypatch.setattr(lifecycle, "process_start_marker", lambda pid: "same-process")
    stopping, release_stop, inspecting = Event(), Event(), Event()
    running = True

    def docker(command, **kwargs):
        nonlocal running
        match command[1]:
            case "inspect":
                inspecting.set()
                return lifecycle.subprocess.CompletedProcess(
                    command, 0, stdout="running\n" if running else "exited\n"
                )
            case "stop":
                stopping.set()
                assert release_stop.wait(3)
                running = False
            case "start":
                running = True
            case _:
                raise AssertionError(command)
        return lifecycle.subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(lifecycle.subprocess, "run", docker)
    lease = lifecycle.acquire("serve")
    assert lease is not None
    inspecting.clear()
    with ThreadPoolExecutor(max_workers=2) as executor:
        closing = executor.submit(lifecycle.release, lease)
        try:
            assert stopping.wait(3)
            opening = executor.submit(lifecycle.acquire, "tui")
            inspected_during_stop = inspecting.wait(0.3)
            if inspected_during_stop:
                opening.result(timeout=3)
        finally:
            release_stop.set()
        closing.result(timeout=3)
        new_lease = opening.result(timeout=3)

    assert new_lease is not None
    assert not inspected_during_stop
    assert running


def test_unready_new_container_is_removed_before_retry(monkeypatch):
    commands = []

    def docker(command, **kwargs):
        commands.append(command[:2])
        return lifecycle.subprocess.CompletedProcess(command, int(command[1] == "exec"))

    monkeypatch.setattr(lifecycle.subprocess, "run", docker)
    monkeypatch.setattr(lifecycle.time, "sleep", lambda seconds: None)

    assert not lifecycle._create_container("test-database")
    assert commands[-1] == ["docker", "rm"]
