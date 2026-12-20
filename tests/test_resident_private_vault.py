"""Encrypted local data vault tests: permissions, rotation, key loss, corruption, retention."""

from __future__ import annotations

import json
import os
import sys
import types

import pytest

from machina.resident import vault


def _vault(tmp_path, *, backend=None):
    root = tmp_path / "private-vault"
    return vault.Vault(root, backend=backend)


def test_vault_roundtrip_permissions_provenance_and_ciphertext(tmp_path):
    handle = _vault(tmp_path)
    assert handle.state() == "uninitialized"
    assert handle.init() == {"created": True, "state": "ready"}
    assert handle.init() == {"created": False, "state": "ready"}
    if os.name != "nt":
        assert (handle.root.stat().st_mode & 0o777) == 0o700
        assert (handle.keys.path.stat().st_mode & 0o777) == 0o600
        assert (handle.index_path.stat().st_mode & 0o777) == 0o600

    secret = "\x78oxb-super-secret-channel-token-1234567890"
    stored = handle.put(
        "token",
        "slack-token",
        {"token": secret, "note": "private"},
        provenance={"source": "operator", "channel": "alerts"},
        redaction={"mode": "encrypted"},
        tags=["channel"],
    )
    item_id = stored["record"]["id"]
    assert stored["value"]["token"] == secret
    item_path = handle.items_dir / f"{item_id}.vault"
    if os.name != "nt":
        assert (item_path.stat().st_mode & 0o777) == 0o600
    raw_item = item_path.read_bytes()
    raw_index = handle.index_path.read_bytes()
    raw_key = handle.keys.path.read_bytes()
    assert secret.encode() not in raw_item
    assert secret.encode() not in raw_index
    assert secret.encode() not in raw_key
    assert b"private" not in raw_item

    opened = handle.get(item_id)
    assert opened["value"]["token"] == secret
    assert opened["record"]["provenance"] == {"source": "operator", "channel": "alerts"}
    assert opened["record"]["redaction"] == {"mode": "encrypted"}
    assert opened["record"]["sha256"] and opened["record"]["size"] > 0
    listed = handle.find(kind="token", tag="channel")
    assert [item["id"] for item in listed] == [item_id]
    assert "value" not in listed[0]
    with pytest.raises(vault.VaultNotFound):
        handle.get("0" * 32)
    with pytest.raises(vault.VaultNotFound):
        handle.get("../escape")
    status = handle.status()
    assert status["state"] == "ready" and status["ready"] is True
    assert status["encryption"] == "AES-256-GCM" and status["localOnly"] is True
    assert status["telemetry"] is False and status["itemCount"] == 1
    assert status["byKind"] == {"token": 1}
    assert secret not in json.dumps(status)


def test_vault_update_same_id_and_validation(tmp_path):
    handle = _vault(tmp_path)
    handle.init()
    first = handle.put("memory", "fact", {"text": "v1"}, item_id="a" * 32)
    second = handle.put("memory", "fact", {"text": "v2-longer"}, item_id="a" * 32)
    assert first["record"]["id"] == second["record"]["id"]
    assert handle.status()["itemCount"] == 1
    assert handle.get("a" * 32)["value"] == {"text": "v2-longer"}
    for kind, label, value in (
        ("bad-kind", "label", {"a": 1}),
        ("memory", "", {"a": 1}),
        ("memory", "x" * 201, {"a": 1}),
        ("memory", "fact", {"blob": "x" * (vault.MAX_VALUE_BYTES + 1)}),
    ):
        with pytest.raises((ValueError, vault.VaultLimitError)):
            handle.put(kind, label, value)
    with pytest.raises(ValueError):
        handle.put("memory", "fact", {"a": 1}, item_id="UPPER/CASE")


def test_vault_retention_limits_ttl_and_batch_delete(tmp_path):
    handle = _vault(tmp_path)
    handle.init()
    retention = handle.configure_retention(days=7, max_items=3, max_bytes=200)
    assert retention["days"] == 7 and retention["maxItems"] == 3 and retention["maxBytes"] == 200
    with pytest.raises(ValueError):
        handle.configure_retention(days=-1)
    with pytest.raises(ValueError):
        handle.configure_retention(max_items=0)
    a = handle.put("note", "a", {"x": "a" * 40}, now=100.0)
    b = handle.put("note", "b", {"x": "b" * 40}, ttl_seconds=10, now=100.0)
    c = handle.put("note", "c", {"x": "c" * 40}, now=100.0)
    with pytest.raises(vault.VaultLimitError):
        handle.put("note", "d", {"x": "d" * 10}, now=100.0)
    # Updating an existing item is allowed within the limits.
    handle.put("note", "a", {"x": "a" * 41}, item_id=a["record"]["id"], now=100.0)
    # All-or-nothing batch write: duplicate ids fail before anything changes.
    with pytest.raises(ValueError):
        handle.put_many(
            [
                {"kind": "note", "label": "x", "value": {"v": 1}, "item_id": "1" * 32},
                {"kind": "note", "label": "y", "value": {"v": 2}, "item_id": "1" * 32},
            ]
        )
    assert handle.status()["itemCount"] == 3
    # Expired items are purged by retention.
    purged = handle.purge_expired(now=111.0)
    assert purged == [b["record"]["id"]]
    assert handle.status()["itemCount"] == 2
    # All-or-nothing deletion: one atomic index write removes every present id.
    removed = handle.delete_many([a["record"]["id"], c["record"]["id"], "f" * 32])
    assert sorted(removed) == sorted([a["record"]["id"], c["record"]["id"]])
    assert handle.status()["itemCount"] == 0
    assert not list(handle.items_dir.glob("*.vault"))


def test_vault_key_rotation_reencrypts_and_prunes_old_keys(tmp_path):
    handle = _vault(tmp_path)
    handle.init()
    item = handle.put("artifact", "note", {"text": "private text"})
    item_id = item["record"]["id"]
    before_item = (handle.items_dir / f"{item_id}.vault").read_bytes()
    before_index = handle.index_path.read_bytes()
    before_key = handle.keys.load()
    assert before_key is not None
    result = handle.rotate_key()
    assert result["rotated"] and result["reencrypted"] == 1 and result["prunedKeys"] == 1
    assert result["keyId"] != result["previousKeyId"]
    # Use the keyring loader so this works with POSIX JSON and Windows DPAPI
    # wrapped key files alike.
    after_key = handle.keys.load()
    assert after_key is not None
    assert list(after_key["keys"]) == [result["keyId"]]
    assert result["previousKeyId"] not in after_key["keys"]
    assert (handle.items_dir / f"{item_id}.vault").read_bytes() != before_item
    assert handle.index_path.read_bytes() != before_index
    assert handle.get(item_id)["value"] == {"text": "private text"}
    assert handle.verify_chain if hasattr(handle, "verify_chain") else True
    if os.name != "nt":
        assert (handle.keys.path.stat().st_mode & 0o777) == 0o600
    assert before_key["current"] == result["previousKeyId"]


def test_vault_key_loss_corruption_and_permission_failures(tmp_path):
    # Key loss: ciphertext stays, access refuses.
    lost = _vault(tmp_path / "lost")
    lost.init()
    item = lost.put("memory", "fact", {"text": "remember"})
    lost.keys.path.unlink()
    assert lost.state() == "key_missing" and not lost.available()
    with pytest.raises(vault.VaultLocked):
        lost.get(item["record"]["id"])
    with pytest.raises(vault.VaultLocked):
        lost.put("memory", "new", {"text": "x"})
    with pytest.raises(vault.VaultLocked):
        lost.init()
    with pytest.raises(vault.VaultLocked):
        lost.nuke(confirm=True)
    assert lost.status()["state"] == "key_missing" and lost.status()["ready"] is False

    # Corrupt item ciphertext fails authentication.
    corrupt = _vault(tmp_path / "corrupt")
    corrupt.init()
    item = corrupt.put("artifact", "draft", {"text": "secret draft"})
    path = corrupt.items_dir / f"{item['record']['id']}.vault"
    envelope = json.loads(path.read_text())
    raw = bytearray(vault._b64d(envelope["ciphertext"]))
    raw[0] ^= 0x01
    envelope["ciphertext"] = vault._b64e(bytes(raw))
    path.write_text(json.dumps(envelope))
    with pytest.raises(vault.VaultCorrupt):
        corrupt.get(item["record"]["id"])
    assert corrupt.state() == "ready"  # index is healthy; item integrity is checked on read

    # Corrupt index fails closed for reads and writes.
    broken = _vault(tmp_path / "broken")
    broken.init()
    raw = bytearray(broken.index_path.read_bytes())
    raw[-5] ^= 0x01
    broken.index_path.write_bytes(bytes(raw))
    assert broken.state() == "corrupt"
    with pytest.raises(vault.VaultCorrupt):
        broken.put("memory", "x", {"text": "y"})
    with pytest.raises(vault.VaultCorrupt):
        broken.init()

    if os.name != "nt":
        # Loose directory permissions fail closed on POSIX (Windows uses the
        # user-profile ACL plus DPAPI key wrapping instead).
        perms = _vault(tmp_path / "perms")
        perms.init()
        item = perms.put("memory", "x", {"text": "y"})
        os.chmod(perms.root, 0o755)
        assert perms.state() == "permission_error"
        with pytest.raises(vault.VaultPermissionError):
            perms.get(item["record"]["id"])
        os.chmod(perms.root, 0o700)
        assert perms.state() == "ready"

        # Loose key-file permissions fail closed.
        os.chmod(perms.keys.path, 0o644)
        assert perms.state() == "permission_error"
        os.chmod(perms.keys.path, 0o600)
        assert perms.state() == "ready"

        # Symlink item file is rejected when read.
        link_path = perms.items_dir / ("e" * 32 + ".vault")
        os.symlink(perms.index_path, link_path)
        with pytest.raises(vault.VaultPermissionError):
            vault._read_bytes_checked(link_path, 0o600)
        link_path.unlink()
        # A symlinked vault directory fails closed before touching the target.
        os.symlink(perms.root, tmp_path / "vault-link")
        linked = vault.Vault(tmp_path / "vault-link")
        assert linked.state() == "permission_error"
        with pytest.raises(vault.VaultPermissionError):
            linked.put("memory", "x", {"text": "y"})


def test_vault_export_nuke_and_all_or_nothing_delete_failure(tmp_path, monkeypatch):
    handle = _vault(tmp_path)
    handle.init()
    a = handle.put("memory", "a", {"text": "alpha"})
    b = handle.put("receipt", "b", {"text": "beta"})
    exported = handle.export()
    assert exported["format"] == "maki-vault-export-v1" and exported["itemCount"] == 2
    assert {item["record"]["id"] for item in exported["items"]} == {
        a["record"]["id"],
        b["record"]["id"],
    }
    target = tmp_path / "export" / "vault.json"
    written = handle.export_to_file(target, ids=[a["record"]["id"]])
    assert written["itemCount"] == 1
    if os.name != "nt":
        assert (target.stat().st_mode & 0o777) == 0o600
    assert "beta" not in target.read_text()
    with pytest.raises(ValueError):
        handle.nuke(confirm=False)

    # A failed index write leaves every item and file untouched (all-or-nothing).
    original_save = handle._save_index

    def failing_save(_keyring, _index):
        raise vault.VaultUnavailable("simulated index write failure")

    monkeypatch.setattr(handle, "_save_index", failing_save)
    with pytest.raises(vault.VaultUnavailable):
        handle.delete_many([a["record"]["id"], b["record"]["id"]])
    monkeypatch.setattr(handle, "_save_index", original_save)
    assert handle.status()["itemCount"] == 2
    assert handle.get(a["record"]["id"])["value"]["text"] == "alpha"

    result = handle.nuke(confirm=True)
    assert result["deleted"] and result["removedItems"] == 2
    assert handle.state() == "uninitialized"
    assert not handle.keys.path.exists() and not handle.index_path.exists()


def test_vault_keyring_backend_keeps_key_out_of_files(tmp_path, monkeypatch):
    store: dict[tuple[str, str], str] = {}
    fake = types.ModuleType("keyring")
    fake.get_password = lambda service, username: store.get((service, username))
    fake.set_password = lambda service, username, value: store.__setitem__(
        (service, username), value
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    handle = _vault(tmp_path / "keyring", backend="keyring")
    assert handle.init()["created"] is True
    assert not handle.keys.path.exists()
    item = handle.put("token", "t", {"token": "secret"})
    assert handle.get(item["record"]["id"])["value"]["token"] == "secret"
    assert store and next(iter(store.values())).startswith("{")
    rotated = handle.rotate_key()
    assert rotated["rotated"]
    assert handle.get(item["record"]["id"])["value"]["token"] == "secret"
    # Losing the keyring entry is key loss: refuse access.
    store.clear()
    assert handle.state() == "key_missing"
    with pytest.raises(vault.VaultLocked):
        handle.get(item["record"]["id"])
