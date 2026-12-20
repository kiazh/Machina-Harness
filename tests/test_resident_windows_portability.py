"""Windows portability tests for Maki's resident backend (fake Windows + DPAPI boundary).

These tests run on macOS/Linux with a fake Windows platform adapter and a fake
DPAPI boundary, so Windows behavior is exercised without requiring Windows or
network access. Real Windows hosts additionally run the real DPAPI roundtrip.
"""

from __future__ import annotations

import asyncio
import json
import ntpath
import os
import subprocess
import sys
import types
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

from machina.resident import platform_support, receipts, token, vault, voice
from machina.resident.channels import adapters, policy

ROOT = Path(__file__).resolve().parents[1]
DPAPI_PREFIX = b"FAKE-DPAPI-V1:"


@pytest.fixture
def fake_windows(monkeypatch):
    """Simulate a Windows host: DPAPI wrapper, no POSIX lock/uid/mode calls."""
    state = {"protect": 0, "unprotect": 0}

    def protect(data, *, entropy=None):
        state["protect"] += 1
        return DPAPI_PREFIX + bytes(data)[::-1]

    def unprotect(blob, *, entropy=None):
        state["unprotect"] += 1
        if not isinstance(blob, (bytes, bytearray)) or not blob.startswith(DPAPI_PREFIX):
            raise platform_support.DpapiError("fake DPAPI rejected the blob")
        return bytes(blob[len(DPAPI_PREFIX) :])[::-1]

    def fail_posix_only(*_args, **_kwargs):
        raise AssertionError("POSIX-only ownership/mode call ran on fake Windows")

    monkeypatch.setattr(platform_support, "is_windows", lambda: True)
    monkeypatch.setattr(platform_support, "dpapi_available", lambda: True)
    monkeypatch.setattr(platform_support, "dpapi_protect", protect)
    monkeypatch.setattr(platform_support, "dpapi_unprotect", unprotect)
    monkeypatch.setattr(platform_support, "lock_file", lambda fd: None)
    monkeypatch.setattr(platform_support, "unlock_file", lambda fd: None)
    monkeypatch.setattr(os, "getuid", fail_posix_only, raising=False)
    monkeypatch.setattr(os, "fchmod", fail_posix_only, raising=False)
    return state


# ─── Platform helpers: strict POSIX vs Windows mode/DPAPI/locking ───────────


def test_fake_windows_skips_posix_mode_owner_checks_and_roundtrips_files(tmp_path, fake_windows):
    folder = tmp_path / "Users" / "Maki User" / "AppData" / "Local" / "Machina"
    platform_support.check_secure_directory(folder, create=True)
    if os.name != "nt":
        os.chmod(folder, 0o755)  # Windows does not enforce POSIX 0700
    platform_support.check_secure_directory(folder, create=False)
    target = folder / "state.json"
    platform_support.write_atomic_bytes(target, b'{"ok":true}', mode=0o600)
    if os.name != "nt":
        os.chmod(target, 0o644)  # Windows does not enforce POSIX 0600
    assert platform_support.read_checked_bytes(target, 0o600) == b'{"ok":true}'
    platform_support.write_atomic_bytes(target, b'{"ok":false}', mode=0o600)
    assert target.read_bytes() == b'{"ok":false}'
    assert not [path for path in folder.iterdir() if path.name.endswith(".tmp")]


@pytest.mark.skipif(os.name == "nt", reason="requires writable POSIX mode bits")
def test_posix_strict_permissions_and_links_are_still_enforced(tmp_path):
    folder = tmp_path / "strict"
    platform_support.check_secure_directory(folder, create=True)
    assert (folder.stat().st_mode & 0o777) == 0o700
    os.chmod(folder, 0o755)
    with pytest.raises(PermissionError):
        platform_support.check_secure_directory(folder, create=False)
    os.chmod(folder, 0o700)
    target = folder / "file.txt"
    platform_support.write_atomic_bytes(target, b"secret")
    assert (target.stat().st_mode & 0o777) == 0o600
    os.chmod(target, 0o644)
    with pytest.raises(PermissionError):
        platform_support.read_checked_bytes(target, 0o600)
    os.chmod(target, 0o600)
    link = folder / "link.txt"
    link.symlink_to(target)
    with pytest.raises(PermissionError):
        platform_support.read_checked_bytes(link, 0o600)
    with pytest.raises(PermissionError):
        platform_support.write_atomic_bytes(link, b"overwrite")


def test_replace_with_retry_retries_sharing_violations_only_on_windows(monkeypatch):
    calls = []
    sleeps = []

    def flaky(source, destination):
        calls.append((source, destination))
        if len(calls) < 3:
            raise PermissionError("sharing violation")

    monkeypatch.setattr(platform_support, "is_windows", lambda: True)
    platform_support.replace_with_retry(
        Path("source.tmp"),
        Path("target"),
        replace_fn=flaky,
        sleep_fn=sleeps.append,
    )
    assert len(calls) == 3 and len(sleeps) == 2 and sleeps[0] > 0

    calls.clear()
    monkeypatch.setattr(platform_support, "is_windows", lambda: False)
    with pytest.raises(PermissionError):
        platform_support.replace_with_retry(
            Path("source.tmp"),
            Path("target"),
            replace_fn=flaky,
            sleep_fn=sleeps.append,
        )
    assert len(calls) == 1


def test_msvcrt_byte_range_lock_retries_unlocks_and_times_out(tmp_path):
    class FakeMsvcrt:
        LK_NBLCK = 2
        LK_UNLCK = 1

        def __init__(self, *, always_busy=False):
            self.calls = []
            self.busy_left = 1
            self.always_busy = always_busy

        def locking(self, fd, mode, nbytes):
            self.calls.append((mode, nbytes))
            if mode == self.LK_NBLCK and (self.always_busy or self.busy_left > 0):
                self.busy_left -= 1
                raise OSError(13, "busy")

    fd = os.open(tmp_path / "lock.bin", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fake = FakeMsvcrt()
        ticks = [0.0]

        def monotonic():
            ticks[0] += 0.01
            return ticks[0]

        sleeps = []
        platform_support._lock_with_msvcrt(
            fd,
            fake,
            timeout=1.0,
            poll=0.01,
            sleep=sleeps.append,
            monotonic=monotonic,
        )
        assert os.fstat(fd).st_size == 1 and len(sleeps) == 1
        platform_support._unlock_with_msvcrt(fd, fake)
        assert fake.calls == [(2, 1), (2, 1), (1, 1)]

        busy = FakeMsvcrt(always_busy=True)
        with pytest.raises(TimeoutError):
            platform_support._lock_with_msvcrt(
                fd,
                busy,
                timeout=0.02,
                poll=0.01,
                sleep=lambda _seconds: None,
                monotonic=monotonic,
            )
    finally:
        os.close(fd)


def test_lock_file_roundtrip_works_on_current_host(tmp_path):
    path = tmp_path / "lock.test"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        platform_support.lock_file(fd)
        platform_support.unlock_file(fd)
    finally:
        os.close(fd)


def test_dpapi_unavailable_off_windows_is_explicit():
    if os.name == "nt":
        pytest.skip("Windows host has real DPAPI")
    with pytest.raises(platform_support.DpapiUnavailable):
        platform_support.dpapi_protect(b"secret")
    with pytest.raises(platform_support.DpapiUnavailable):
        platform_support.dpapi_unprotect(b"blob")
    with pytest.raises(TypeError):
        platform_support.dpapi_protect("not-bytes")  # type: ignore[arg-type]


@pytest.mark.skipif(os.name != "nt", reason="real Windows DPAPI integration")
def test_real_windows_dpapi_roundtrip():
    protected = platform_support.dpapi_protect(b"maki-windows-secret")
    assert protected and b"maki-windows-secret" not in protected
    assert platform_support.dpapi_unprotect(protected) == b"maki-windows-secret"


# ─── Vault on fake Windows (DPAPI key wrapping, rotation, failure modes) ─────


def test_vault_windows_dpapi_roundtrip_rotation_export_and_nuke(tmp_path, fake_windows):
    root = tmp_path / "Users" / "Maki User" / "AppData" / "Local" / "Machina" / "private-vault"
    handle = vault.Vault(root)
    assert handle.state() == "uninitialized"
    assert handle.init() == {"created": True, "state": "ready"}
    status = handle.status()
    assert status["state"] == "ready" and status["keyProtection"] == "windows-dpapi"
    assert status["backend"] == "file" and status["encryption"] == "AES-256-GCM"

    wrapper = json.loads(handle.keys.path.read_text(encoding="utf-8"))
    assert wrapper["format"] == vault.WINDOWS_KEY_FORMAT
    assert wrapper["protection"] == "dpapi"
    assert "keys" not in wrapper and "current" not in wrapper
    inner = json.loads(platform_support.dpapi_unprotect(vault._b64d(wrapper["blob"])))
    assert inner["keys"] and inner["current"] in inner["keys"]
    wrapper_text = handle.keys.path.read_text(encoding="utf-8")
    assert all(encoded not in wrapper_text for encoded in inner["keys"].values())

    item = handle.put(
        "token",
        "slack-transport",
        {"token": "\x78oxb-synthetic-windows-secret-1234"},
        provenance={"source": "test"},
    )
    item_id = item["record"]["id"]
    assert handle.get(item_id)["value"]["token"] == "\x78oxb-synthetic-windows-secret-1234"
    assert "\x78oxb-synthetic-windows-secret-1234" not in handle.keys.path.read_text()
    assert (
        "\x78oxb-synthetic-windows-secret-1234"
        not in (handle.items_dir / f"{item_id}.vault").read_text()
    )

    rotated = handle.rotate_key()
    assert rotated["rotated"] and rotated["reencrypted"] == 1 and rotated["prunedKeys"] == 1
    assert handle.get(item_id)["value"]["token"] == "\x78oxb-synthetic-windows-secret-1234"
    assert fake_windows["protect"] >= 3 and fake_windows["unprotect"] >= 2

    export_path = tmp_path / "Users" / "Maki User" / "exports" / "vault export.json"
    written = handle.export_to_file(export_path, ids=[item_id])
    assert written["itemCount"] == 1
    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert exported["items"][0]["value"]["token"] == "\x78oxb-synthetic-windows-secret-1234"

    removed = handle.delete_many([item_id])
    assert removed == [item_id] and handle.status()["itemCount"] == 0
    nuked = handle.nuke(confirm=True)
    assert nuked["deleted"] is True and not handle.keys.path.exists()
    assert handle.state() == "uninitialized"


def test_vault_windows_key_loss_corruption_and_dpapi_failure_fail_closed(
    tmp_path, fake_windows, monkeypatch
):
    # Key loss.
    lost = vault.Vault(tmp_path / "lost")
    lost.init()
    item = lost.put("memory", "fact", {"text": "remember"})
    lost.keys.path.unlink()
    assert lost.state() == "key_missing" and not lost.available()
    with pytest.raises(vault.VaultLocked):
        lost.get(item["record"]["id"])
    with pytest.raises(vault.VaultLocked):
        lost.init()
    with pytest.raises(vault.VaultLocked):
        lost.nuke(confirm=True)

    # Corrupt wrapper and legacy plaintext key file are rejected on Windows.
    corrupt = vault.Vault(tmp_path / "corrupt")
    corrupt.init()
    corrupt.keys.path.write_text("{not json", encoding="utf-8")
    assert corrupt.state() == "corrupt"
    with pytest.raises(vault.VaultCorrupt):
        corrupt.require_ready()
    legacy = vault.Vault(tmp_path / "legacy")
    legacy.init()
    legacy.keys.path.write_text(
        json.dumps({"version": 1, "current": "k", "keys": {"k": "AAAA"}}), encoding="utf-8"
    )
    assert legacy.state() == "corrupt"

    # DPAPI unprotect failure -> corrupt; DPAPI absent -> unavailable.
    failing = vault.Vault(tmp_path / "unprotect-fail")
    failing.init()
    with monkeypatch.context() as mp:
        mp.setattr(
            platform_support,
            "dpapi_unprotect",
            lambda blob, entropy=None: (_ for _ in ()).throw(
                platform_support.DpapiError("cannot decrypt")
            ),
        )
        assert failing.state() == "corrupt"
        with pytest.raises(vault.VaultCorrupt):
            failing.require_ready()
    with monkeypatch.context() as mp:
        mp.setattr(
            platform_support,
            "dpapi_unprotect",
            lambda blob, entropy=None: (_ for _ in ()).throw(
                platform_support.DpapiUnavailable("no DPAPI")
            ),
        )
        assert failing.state() == "unavailable"
        with pytest.raises(vault.VaultUnavailable):
            failing.require_ready()

    # DPAPI protect failure during init fails closed and leaves no key file.
    protect_fail = vault.Vault(tmp_path / "protect-fail")
    with monkeypatch.context() as mp:
        mp.setattr(
            platform_support,
            "dpapi_protect",
            lambda data, entropy=None: (_ for _ in ()).throw(
                platform_support.DpapiError("cannot protect")
            ),
        )
        with pytest.raises(vault.VaultUnavailable):
            protect_fail.init()
    assert not protect_fail.keys.path.exists()
    assert protect_fail.state() == "uninitialized"

    # DPAPI unavailable during init fails closed too.
    unavailable = vault.Vault(tmp_path / "unavailable")
    with monkeypatch.context() as mp:
        mp.setattr(
            platform_support,
            "dpapi_protect",
            lambda data, entropy=None: (_ for _ in ()).throw(
                platform_support.DpapiUnavailable("no DPAPI")
            ),
        )
        with pytest.raises(vault.VaultUnavailable):
            unavailable.init()
    assert not unavailable.keys.path.exists()


def test_vault_windows_keyring_backend_and_graceful_failure(tmp_path, fake_windows, monkeypatch):
    store: dict[tuple[str, str], str] = {}
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, username: store.get((service, username))
    fake.set_password = lambda service, username, value: store.__setitem__(
        (service, username), value
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    handle = vault.Vault(tmp_path / "keyring", backend="keyring")
    assert handle.init()["created"] is True
    item = handle.put("token", "t", {"token": "secret"})
    assert handle.get(item["record"]["id"])["value"]["token"] == "secret"
    assert handle.status()["keyProtection"] == "os-keyring"
    assert not handle.keys.path.exists()
    assert handle.rotate_key()["rotated"] is True
    store.clear()
    assert handle.state() == "key_missing"
    with pytest.raises(vault.VaultLocked):
        handle.get(item["record"]["id"])

    monkeypatch.setitem(sys.modules, "keyring", None)
    stranded = vault.Vault(tmp_path / "missing-keyring", backend="keyring")
    with pytest.raises(vault.VaultUnavailable):
        stranded.init()
    assert stranded.state() == "unavailable"


# ─── Receipts signing key/export + notch token on fake Windows ──────────────


def test_receipts_signing_key_and_export_work_on_fake_windows(tmp_path, fake_windows, monkeypatch):
    home = tmp_path / "Users" / "Maki User" / ".machina"
    monkeypatch.setenv("MACHINA_HOME", str(home))
    monkeypatch.delenv("MACHINA_RECEIPT_KEY_FILE", raising=False)
    monkeypatch.delenv("MACHINA_RECEIPT_SIGNING", raising=False)
    monkeypatch.setenv("MACHINA_CHANNEL_SPOOL_DIR", str(tmp_path / "spool"))
    signer = receipts._load_or_create_signing_key()
    assert signer is not None
    key_path = home / "keys" / "resident-receipt-signing.key"
    assert key_path.exists()
    assert receipts._load_or_create_signing_key() is not None
    key_path.write_text("not-json", encoding="utf-8")
    assert receipts._load_or_create_signing_key() is None

    bundle = {"format": receipts.BUNDLE_FORMAT, "version": 1, "receipts": [], "count": 0}
    target = tmp_path / "Users" / "Maki User" / "Desktop" / "Maki receipts" / "bundle.json"
    result = receipts.export_bundle_to_file(bundle, target)
    assert result["path"] == str(target) and result["count"] == 0
    assert json.loads(target.read_text(encoding="utf-8"))["format"] == receipts.BUNDLE_FORMAT
    # Overwrite existing file atomically (no direct-truncate 0600-only path).
    receipts.export_bundle_to_file({**bundle, "count": 1}, target)
    assert json.loads(target.read_text(encoding="utf-8"))["count"] == 1
    link = tmp_path / "bundle-link.json"
    try:
        link.symlink_to(target)
    except OSError:
        return
    with pytest.raises(receipts.ReceiptError):
        receipts.export_bundle_to_file(bundle, link)


def test_notch_token_roundtrip_and_link_rejection_on_fake_windows(
    tmp_path, fake_windows, monkeypatch
):
    target = tmp_path / "Users" / "Maki User" / ".machina" / "notch.token"
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(target))
    monkeypatch.delenv("MACHINA_NOTCH_TOKEN", raising=False)
    first = token.ensure_notch_token()
    second = token.ensure_notch_token()
    assert first == second and token.is_notch_token(first)
    assert target.read_text(encoding="utf-8").strip() == first
    if os.name != "nt":
        os.chmod(target, 0o644)  # Windows branch ignores POSIX mode bits
    assert token.read_notch_token() == first
    assert token.is_notch_token(" " + first + "\n")
    assert not token.is_notch_token("wrong")

    unrelated = tmp_path / "other.txt"
    unrelated.write_text("not a token", encoding="utf-8")
    link = tmp_path / "linked.token"
    try:
        link.symlink_to(unrelated)
    except OSError:
        return
    monkeypatch.setenv("MACHINA_NOTCH_TOKEN_FILE", str(link))
    assert token.read_notch_token() is None
    replacement = token.ensure_notch_token()
    assert token.is_notch_token(replacement) and not link.is_symlink()
    assert unrelated.read_text(encoding="utf-8") == "not a token"


# ─── Local spool transport + Windows path validation ────────────────────────


def test_local_spool_and_windows_paths_work_on_fake_windows(tmp_path, fake_windows):
    spool_dir = tmp_path / "Users" / "Maki User" / "AppData" / "Local" / "Machina" / "spool"
    transport = adapters.LocalSpoolTransport(spool_dir)
    result = transport.send(
        "email", {"channel": "email", "text": "hello from windows"}, idempotency_key="win-1"
    )
    assert result["status"] == "sent" and result["transportId"].startswith("local-email-")
    files = list((spool_dir / "email").glob("*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload["idempotencyKey"] == "win-1"
    assert payload["envelope"]["text"] == "hello from windows"

    link = tmp_path / "spool-link"
    try:
        link.symlink_to(spool_dir)
    except OSError:
        pass
    else:
        with pytest.raises(adapters.TransportRejected):
            adapters.LocalSpoolTransport(link).send("email", {}, idempotency_key="win-2")

    # Windows drive-letter and UNC spool paths are accepted as bounded strings;
    # channel names are never used as filenames (spool files are uuid-named).
    drive_path = r"C:\Users\Maki\AppData\Local\Machina\spool"
    unc_path = r"\\server\share\machina\spool"
    assert (
        policy.validate_transport_options(
            "slack", "local", {"transport": "local", "spoolDir": drive_path}
        )["spoolDir"]
        == drive_path
    )
    assert (
        policy.validate_transport_options(
            "webhook", "local", {"transport": "local", "spoolDir": unc_path}
        )["spoolDir"]
        == unc_path
    )
    assert ntpath.splitdrive(drive_path)[0] == "C:"
    assert ntpath.splitdrive(unc_path)[0] == r"\\server\share"
    for bad in ("C:\\bad\x00path", "C:\\bad\npath"):
        with pytest.raises(ValueError):
            policy.validate_transport_options(
                "slack", "local", {"transport": "local", "spoolDir": bad}
            )


# ─── Voice: Windows SAPI adapter and honest text-only fallback ──────────────


def _fake_powershell(*, present: bool = True):
    path = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"

    def which(name):
        if present and name in ("powershell.exe", "powershell"):
            return path
        return None

    return which, path


def test_windows_voice_capability_matrix_is_honest_and_never_claims_say(monkeypatch):
    caps = voice.capability_matrix(
        platform="win32",
        say_present=False,
        on_device_stt=False,
        notch_tts=False,
        sapi_present=True,
    )
    ids = {item["id"]: item for item in caps["tts"]}
    assert caps["platform"] == "win32" and caps["preferredTts"] == "windows-sapi"
    assert ids["windows-sapi"]["available"] is True
    assert ids["macos-say"]["available"] is False
    assert ids["notch-avspeech"]["available"] is False
    assert "apple-speech-on-device" in {item["id"] for item in caps["stt"]}
    assert caps["preferredStt"] == "manual-text"
    # Alias "windows" normalizes; missing SAPI/any TTS falls back to text-only.
    assert voice.capability_matrix(platform="windows", sapi_present=True)["platform"] == "win32"
    fallback = voice.capability_matrix(platform="win32", sapi_present=False)
    assert fallback["preferredTts"] == "text-only"

    which, _path = _fake_powershell(present=True)
    monkeypatch.setattr(voice.shutil, "which", which)
    detected = voice.detect_capabilities(platform="win32")
    assert detected["preferredTts"] == "windows-sapi"
    monkeypatch.setattr(voice.shutil, "which", lambda name: None)
    # Real Windows also probes the SystemRoot fallback; force that probe
    # unavailable too so this emulates a host with no PowerShell/SAPI.
    monkeypatch.setattr(voice, "_windows_powershell", lambda: None)
    no_sapi = voice.detect_capabilities(platform="win32")
    assert no_sapi["preferredTts"] == "text-only"
    assert not any(item["id"] == "macos-say" and item["available"] for item in no_sapi["tts"])


def test_windows_voice_synthesize_uses_powershell_argv_stdin_and_text_fallback(monkeypatch):
    which, powershell_path = _fake_powershell(present=True)
    monkeypatch.setattr(voice.shutil, "which", which)
    calls = []

    def runner(argv, text):
        calls.append((argv, text))
        return {"returncode": 0}

    settings = {**voice.DEFAULT_VOICE_SETTINGS, "outputEnabled": True, "rate": 1.0}
    spoken = asyncio.run(
        voice.synthesize(
            "hello \x73k-abcdefghijklmnopqrstuvwx",
            runner=runner,
            settings=settings,
            platform="win32",
        )
    )
    assert spoken["spoken"] is True and spoken["adapter"] == "windows-sapi"
    assert spoken["fallback"] is False and spoken["redacted"] is True
    assert len(calls) == 1
    argv, text = calls[0]
    assert argv[0] == powershell_path and argv[0] != "/usr/bin/say"
    assert argv[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
    assert "System.Speech" in argv[4] and "ReadToEnd" in argv[4]
    assert "sk-abcdef" not in text and "sk-abcdef" not in " ".join(argv)
    assert "hello" not in " ".join(argv)  # user text only travels on stdin
    assert spoken["argv"] == argv

    failed = asyncio.run(
        voice.synthesize(
            "hello",
            runner=lambda argv, text: {"returncode": 1},
            settings=settings,
            platform="win32",
        )
    )
    assert failed["spoken"] is False and failed["adapter"] == "text-only"
    assert failed["reason"] == "tts_failed" and failed["argv"] == []
    raising = asyncio.run(
        voice.synthesize(
            "hello",
            runner=lambda argv, text: (_ for _ in ()).throw(RuntimeError("no speech")),
            settings=settings,
            platform="win32",
        )
    )
    assert raising["adapter"] == "text-only" and raising["reason"].startswith("tts_failed:")
    disabled = asyncio.run(
        voice.synthesize(
            "hello",
            runner=runner,
            settings={**settings, "outputEnabled": False},
            platform="win32",
        )
    )
    assert disabled["spoken"] is False and disabled["adapter"] == "disabled"

    # Missing PowerShell/SAPI reports text-only and never touches macOS say.
    monkeypatch.setattr(voice.shutil, "which", lambda name: None)
    monkeypatch.setattr(voice, "_windows_powershell", lambda: None)
    monkeypatch.setattr(
        voice,
        "say_argv",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("say_argv called on Windows")),
    )
    no_sapi = asyncio.run(
        voice.synthesize("hello", runner=runner, settings=settings, platform="win32")
    )
    assert no_sapi["spoken"] is False and no_sapi["adapter"] == "text-only"
    assert no_sapi["reason"] == "windows_sapi_unavailable" and len(calls) == 1


def test_windows_voice_status_reports_local_tts_or_text_only(monkeypatch):
    async def fake_settings(**_kwargs):
        return dict(voice.DEFAULT_VOICE_SETTINGS)

    monkeypatch.setattr(voice, "get_settings", fake_settings)
    which, _path = _fake_powershell(present=True)
    monkeypatch.setattr(voice.shutil, "which", which)
    local = asyncio.run(voice.status(platform="win32"))
    assert local["capabilities"]["preferredTts"] == "windows-sapi"
    assert local["state"]["ttsAvailable"] is True and local["state"]["ttsMode"] == "local_tts"

    monkeypatch.setattr(voice.shutil, "which", lambda name: None)
    monkeypatch.setattr(voice, "_windows_powershell", lambda: None)
    fallback = asyncio.run(voice.status(platform="win32"))
    assert fallback["capabilities"]["preferredTts"] == "text-only"
    assert fallback["state"]["ttsAvailable"] is False
    assert fallback["state"]["ttsMode"] == "text_only"


# ─── macOS-only notch setup/desktop guard + life fallback + PWA serving ─────


def test_macos_only_notch_setup_and_desktop_fail_cleanly_on_non_macos(monkeypatch):
    from machina.core.exceptions import ToolError
    from machina.resident import desktop
    from machina.resident import setup as resident_setup

    monkeypatch.setattr(resident_setup, "sys", types.SimpleNamespace(platform="win32"))
    assert resident_setup.supported() is False
    called = []
    monkeypatch.setattr(resident_setup, "_ensure_gateway", lambda *a: called.append(1))
    with pytest.raises(resident_setup.DesktopSetupError) as caught:
        resident_setup.setup_desktop(Path("unused.env"), allow_consent=False)
    assert "macOS-only" in str(caught.value) and called == []

    monkeypatch.setattr(platform_support, "is_macos", lambda: False)
    with pytest.raises(ToolError) as caught:
        desktop.action_spec({"bundle": "com.example.App", "label": "Go"})
    assert "macOS" in str(caught.value)
    with pytest.raises(ToolError):
        desktop.sequence_spec({"bundle": "com.example.App", "steps": [{"action": "read"}]})


def test_life_artifact_recovery_works_without_dir_fd_tables(tmp_path, monkeypatch):
    from machina.resident import life

    workspace = tmp_path / "resident-life"
    workspace.mkdir()
    monkeypatch.setattr(life, "workspace", lambda: workspace)
    monkeypatch.setattr(life.fsops, "dir_fd_supported", lambda *operations: False)
    present = uuid.uuid4()
    absent = uuid.uuid4()
    (workspace / f"{present}.txt").write_text("durable", encoding="utf-8")
    ids = [present, absent]
    linked = tmp_path / "linked-workspace"
    link_run = uuid.uuid4()
    try:
        (workspace / f"{link_run}.md").symlink_to(workspace / "missing")
    except OSError:
        pass
    else:
        ids.append(link_run)
    assert life._runs_without_artifacts(ids) == [absent]
    monkeypatch.setattr(life, "workspace", lambda: tmp_path / "missing-workspace")
    assert sorted(str(item) for item in life._runs_without_artifacts(ids)) == sorted(
        str(item) for item in ids
    )
    try:
        linked.symlink_to(workspace, target_is_directory=True)
    except OSError:
        return
    monkeypatch.setattr(life, "workspace", lambda: linked)
    assert life._runs_without_artifacts([absent]) == []


def test_pwa_assets_serve_from_windows_style_path_and_reject_traversal(tmp_path, monkeypatch):
    from machina.api.routes import pwa as pwa_routes

    original = pwa_routes.PWA_DIR
    assert original.is_absolute()
    assert all((original / name).is_file() for name in pwa_routes._ASSETS)
    folder = tmp_path / "Users" / "Maki User" / "AppData" / "Local" / "Machina" / "pwa"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text(
        "<!doctype html><title>Maki Windows</title>", encoding="utf-8"
    )
    (folder / "app.js").write_text("console.log('maki-windows');", encoding="utf-8")
    (folder / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    monkeypatch.setattr(pwa_routes, "PWA_DIR", folder)

    index = asyncio.run(pwa_routes.maki_pwa_index())
    assert b"<title>Maki Windows</title>" in index.body
    assert "default-src 'self'" in index.headers["content-security-policy"]
    asset = asyncio.run(pwa_routes.maki_pwa_asset("app.js"))
    assert asset.body == b"console.log('maki-windows');"
    with pytest.raises(HTTPException) as caught:
        asyncio.run(pwa_routes.maki_pwa_asset("../index.html"))
    assert caught.value.status_code == 404
    with pytest.raises(HTTPException) as caught:
        asyncio.run(pwa_routes.maki_pwa_asset("missing.js"))
    assert caught.value.status_code == 404

    # A link-like asset path is refused even without relying on OS symlink rights.
    with monkeypatch.context() as mp:
        mp.setattr(
            pwa_routes,
            "is_link_like",
            lambda path: Path(path).name == "icon-192.png",
        )
        with pytest.raises(HTTPException) as caught:
            asyncio.run(pwa_routes.maki_pwa_asset("icon-192.png"))
        assert caught.value.status_code == 404


# ─── Import hygiene: resident modules never require POSIX-only modules ──────


def test_resident_modules_import_without_posix_only_modules():
    script = r"""
import importlib
import importlib.util
import sys

BLOCKED = {"fcntl", "pwd", "grp", "resource", "termios", "tty", "pty"}

class Blocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ImportError("blocked POSIX-only module: " + fullname)
        return None

sys.meta_path.insert(0, Blocker())
for name in (
    "machina.resident.platform_support",
    "machina.resident.vault",
    "machina.resident.receipts",
    "machina.resident.voice",
    "machina.resident.channels.adapters",
    "machina.resident.channels.policy",
    "machina.resident.setup",
    "machina.resident.desktop",
    "machina.resident.life",
):
    importlib.import_module(name)
spec = importlib.util.spec_from_file_location("pwa_route_probe", "machina/api/routes/pwa.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print("ok")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
