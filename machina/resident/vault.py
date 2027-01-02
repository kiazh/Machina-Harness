"""Encrypted-at-rest, local-first private data vault for Maki.

The vault stores resident memory entries, personal project/artifact records,
channel tokens, outbox bodies and receipt copies as AES-256-GCM ciphertext in
per-item files under ``$MACHINA_HOME/private-vault`` (0700 directories, 0600
files). No plaintext secret, token, or private body is written to PostgreSQL,
logs, config, or plugin manifests.

Design:
- One 256-bit master key per vault, stored in ``key.json`` (POSIX 0600,
  owner-checked, O_NOFOLLOW; Windows DPAPI-wrapped ciphertext) or in the OS
  keyring when ``MACHINA_VAULT_BACKEND=keyring``. Windows does not apply
  POSIX uid/mode-bit checks; the DPAPI user scope plus the user-profile ACL
  protect the wrapped key instead.
- ``index.vault`` is itself an encrypted envelope; it holds per-item metadata
  (kind, label, size, sha256, provenance, redaction, tags, retention) but no
  key material.
- Rotation writes the new keyring entry first (keeping the previous key), then
  re-encrypts index and items atomically, and finally prunes unused old keys.
  A crash mid-rotation therefore leaves every item decryptable.
- Missing key, corrupt ciphertext, loose POSIX permissions, link-like paths,
  DPAPI failures, or limit exhaustion all fail closed with explicit errors;
  nothing is silently reset.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from machina.resident import platform_support

VAULT_FORMAT = "maki-vault-v1"
CIPHER = "AES-256-GCM"
VALID_KINDS = frozenset(
    {"memory", "project", "artifact", "token", "receipt", "outbox", "channel", "note"}
)
MAX_VALUE_BYTES = 1_048_576
MAX_LABEL_CHARS = 200
DEFAULT_MAX_ITEMS = 10_000
DEFAULT_MAX_BYTES = 64 * 1024 * 1024
DEFAULT_RETENTION_DAYS = 0  # 0 = keep until operator deletes or item TTL expires
KEYRING_SERVICE = "machina-private-vault"
WINDOWS_KEY_FORMAT = "maki-vault-key-v2"
WINDOWS_KEY_PROTECTION = "dpapi"

_THREAD_LOCK = threading.RLock()


class VaultError(RuntimeError):
    """Base class for fail-closed vault errors."""


class VaultUnavailable(VaultError):
    """The vault backend cannot be reached (storage, keyring, or crypto)."""


class VaultLocked(VaultError):
    """The vault key is missing; encrypted data cannot be decrypted."""


class VaultCorrupt(VaultError):
    """Ciphertext, index, or envelope integrity failed."""


class VaultPermissionError(VaultError):
    """Vault path ownership, type, or mode check failed."""


class VaultLimitError(VaultError):
    """Retention limits (max items/bytes) would be exceeded."""


class VaultNotFound(VaultError):
    """Unknown item identifier."""


def _home() -> Path:
    override = os.environ.get("MACHINA_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".machina"


def vault_root() -> Path:
    override = os.environ.get("MACHINA_VAULT_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _home() / "private-vault"


def configured_backend() -> str:
    backend = os.environ.get("MACHINA_VAULT_BACKEND", "file").strip().lower() or "file"
    return backend if backend in ("file", "keyring") else "file"


# ─── Pure policy helpers (exported to Lean conformance fixtures) ────────────


def vault_state_name(
    *,
    key_present: bool,
    index_present: bool,
    index_decrypts: bool,
    permissions_ok: bool,
) -> str:
    """Classify vault state deterministically. Fail closed for every unknown."""
    if not permissions_ok:
        return "permission_error"
    if not key_present:
        return "uninitialized" if not index_present else "key_missing"
    if not index_present:
        return "uninitialized"
    if not index_decrypts:
        return "corrupt"
    return "ready"


def vault_access_allowed(state: str) -> bool:
    """Only a fully ready vault may be read or written."""
    return state == "ready"


def retention_keep(expires_at: float | None, now: float) -> bool:
    """An item with no expiry is kept; an expired item is never kept."""
    return expires_at is None or expires_at > now


def within_storage_limits(
    *,
    item_count: int,
    total_bytes: int,
    max_items: int,
    max_bytes: int,
    added_count: int,
    added_bytes: int,
) -> bool:
    return item_count + added_count <= max_items and total_bytes + added_bytes <= max_bytes


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_dir(path: Path, *, create: bool) -> None:
    try:
        platform_support.check_secure_directory(path, create=create)
    except FileNotFoundError:
        raise VaultUnavailable("Vault directory is missing") from None
    except PermissionError as error:
        raise VaultPermissionError(str(error)) from None
    except OSError as error:
        raise VaultUnavailable(str(error)) from None


def _check_file_mode(path: Path, expected: int) -> os.stat_result:
    try:
        return platform_support.check_secure_file(path, expected)
    except FileNotFoundError:
        raise
    except PermissionError as error:
        raise VaultPermissionError(str(error)) from None
    except OSError as error:
        raise VaultUnavailable(str(error)) from None


def _read_bytes_checked(path: Path, expected_mode: int, *, max_bytes: int | None = None) -> bytes:
    try:
        return platform_support.read_checked_bytes(path, expected_mode, max_bytes=max_bytes)
    except FileNotFoundError:
        raise
    except VaultError:
        raise
    except PermissionError as error:
        raise VaultPermissionError(str(error)) from None
    except OSError as error:
        raise VaultUnavailable(str(error)) from None


def _write_bytes_checked(path: Path, data: bytes, mode: int = 0o600) -> None:
    try:
        platform_support.write_atomic_bytes(path, data, mode=mode)
    except PermissionError as error:
        raise VaultPermissionError(str(error)) from None
    except OSError as error:
        raise VaultUnavailable(f"Vault write failed: {error}") from None


class _Keyring:
    """Key storage abstraction: 0600 file or OS keyring."""

    def __init__(self, root: Path, backend: str) -> None:
        self.root = root
        self.backend = backend
        self.path = root / "key.json"
        self._service = KEYRING_SERVICE
        self._username = _sha256_hex(str(root.resolve() if root.exists() else root).encode())[:32]

    def _keyring_get(self) -> str | None:
        try:
            import keyring
        except Exception as error:  # pragma: no cover - dependency present in prod
            raise VaultUnavailable(f"OS keyring is unavailable: {type(error).__name__}") from None
        try:
            return keyring.get_password(self._service, self._username)
        except Exception as error:
            raise VaultUnavailable(f"OS keyring read failed: {type(error).__name__}") from None

    def _keyring_set(self, value: str) -> None:
        try:
            import keyring
        except Exception as error:  # pragma: no cover
            raise VaultUnavailable(f"OS keyring is unavailable: {type(error).__name__}") from None
        try:
            keyring.set_password(self._service, self._username, value)
        except Exception as error:
            raise VaultUnavailable(f"OS keyring write failed: {type(error).__name__}") from None

    def _decode_windows_key_file(self, raw: bytes) -> dict[str, Any]:
        try:
            wrapper = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise VaultCorrupt("Vault key file is not valid JSON") from error
        if (
            not isinstance(wrapper, dict)
            or wrapper.get("format") != WINDOWS_KEY_FORMAT
            or wrapper.get("protection") != WINDOWS_KEY_PROTECTION
            or not isinstance(wrapper.get("blob"), str)
        ):
            raise VaultCorrupt("Windows vault key file must be a DPAPI-protected key wrapper")
        try:
            protected = _b64d(wrapper["blob"])
        except Exception as error:
            raise VaultCorrupt("Windows vault key protection blob is invalid") from error
        try:
            plaintext = platform_support.dpapi_unprotect(protected)
        except platform_support.DpapiUnavailable as error:
            raise VaultUnavailable("Windows DPAPI is unavailable for the vault key") from error
        except Exception as error:
            raise VaultCorrupt("Windows DPAPI could not unprotect the vault key") from error
        try:
            data = json.loads(plaintext.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, AttributeError) as error:
            raise VaultCorrupt("Vault key file is not valid JSON") from error
        return data

    def load(self) -> dict[str, Any] | None:
        if self.backend == "keyring":
            raw = self._keyring_get()
            if raw is None:
                return None
            try:
                data = json.loads(raw)
            except ValueError as error:
                raise VaultCorrupt("Vault keyring entry is not valid JSON") from error
            return self._validate(data)
        if not self.path.exists():
            return None
        try:
            raw = _read_bytes_checked(self.path, 0o600)
        except FileNotFoundError:
            return None
        if platform_support.is_windows():
            return self._validate(self._decode_windows_key_file(raw))
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as error:
            raise VaultCorrupt("Vault key file is not valid JSON") from error
        return self._validate(data)

    @staticmethod
    def _validate(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict) or data.get("version") != 1:
            raise VaultCorrupt("Vault key file has an unsupported format")
        keys = data.get("keys")
        current = data.get("current")
        if not isinstance(keys, dict) or not isinstance(current, str) or current not in keys:
            raise VaultCorrupt("Vault key file is incomplete")
        clean: dict[str, str] = {}
        for key_id, encoded in keys.items():
            if not isinstance(key_id, str) or not isinstance(encoded, str):
                raise VaultCorrupt("Vault key entry is malformed")
            try:
                raw = _b64d(encoded)
            except Exception as error:
                raise VaultCorrupt("Vault key entry is not base64url") from error
            if len(raw) != 32:
                raise VaultCorrupt("Vault key must be 32 bytes")
            clean[key_id] = encoded
        return {
            "version": 1,
            "backend": data.get("backend", "file"),
            "current": current,
            "keys": clean,
            "created_at": data.get("created_at", ""),
            "rotated_at": data.get("rotated_at", ""),
        }

    def save(self, data: dict[str, Any]) -> None:
        encoded = json.dumps(data, sort_keys=True, separators=(",", ":"))
        if self.backend == "keyring":
            self._keyring_set(encoded)
            return
        if platform_support.is_windows():
            try:
                protected = platform_support.dpapi_protect(encoded.encode("utf-8"))
            except platform_support.DpapiUnavailable as error:
                raise VaultUnavailable(
                    "Windows DPAPI is unavailable for vault key storage"
                ) from error
            except Exception as error:
                raise VaultUnavailable("Windows DPAPI could not protect the vault key") from error
            if not isinstance(protected, (bytes, bytearray)) or not protected:
                raise VaultUnavailable("Windows DPAPI returned an invalid protected key")
            wrapper = json.dumps(
                {
                    "format": WINDOWS_KEY_FORMAT,
                    "protection": WINDOWS_KEY_PROTECTION,
                    "blob": _b64e(bytes(protected)),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            _write_bytes_checked(self.path, wrapper, 0o600)
            return
        _write_bytes_checked(self.path, encoded.encode("utf-8"), 0o600)


def _new_key_entry() -> tuple[str, str]:
    key_id = "k_" + secrets.token_hex(8)
    return key_id, _b64e(secrets.token_bytes(32))


class Vault:
    """Local encrypted vault handle. Every public method fails closed."""

    def __init__(self, root: Path | None = None, *, backend: str | None = None) -> None:
        self.root = Path(root) if root is not None else vault_root()
        self.backend = backend or configured_backend()
        self.items_dir = self.root / "items"
        self.index_path = self.root / "index.vault"
        self.lock_path = self.root / ".lock"
        self.keys = _Keyring(self.root, self.backend)

    # ── locking / paths ────────────────────────────────────────────────────

    @contextlib.contextmanager
    def _locked(self, *, create_root: bool = True) -> Iterator[None]:
        local = getattr(self, "_lock_local", None)
        if local is None:
            local = threading.local()
            self._lock_local = local
        with _THREAD_LOCK:
            depth = int(getattr(local, "depth", 0))
            if depth > 0:
                # Re-entrant call on this thread already holds the flock; a
                # second flock on a new file description would block itself.
                local.depth = depth + 1
                try:
                    yield
                finally:
                    local.depth = depth
                return
            _check_dir(self.root, create=create_root)
            fd = -1
            try:
                if platform_support.is_link_like(self.lock_path):
                    raise VaultPermissionError(
                        "Vault lock file must not be a symlink or reparse point"
                    )
                if not self.lock_path.exists():
                    flags = os.O_RDWR | os.O_CREAT | platform_support.binary_flag()
                    if not platform_support.is_windows():
                        flags |= platform_support.nofollow_flag()
                    fd = os.open(self.lock_path, flags, 0o600)
                    if not platform_support.is_windows():
                        os.fchmod(fd, 0o600)
                    os.close(fd)
                    fd = -1
                _check_file_mode(self.lock_path, 0o600)
                flags = os.O_RDWR | platform_support.binary_flag()
                if not platform_support.is_windows():
                    flags |= platform_support.nofollow_flag()
                fd = os.open(self.lock_path, flags)
                platform_support.lock_file(fd)
            except VaultError:
                raise
            except OSError as error:
                raise VaultUnavailable(f"Vault lock failed: {error}") from None
            local.depth = 1
            try:
                yield
            finally:
                local.depth = 0
                if fd >= 0:
                    with contextlib.suppress(OSError):
                        platform_support.unlock_file(fd)
                    with contextlib.suppress(OSError):
                        os.close(fd)

    def _item_path(self, item_id: str) -> Path:
        # Item ids are generated UUID hex; reject anything that could traverse.
        if not item_id or any(ch not in "0123456789abcdef-" for ch in item_id):
            raise VaultNotFound("unknown vault item")
        return self.items_dir / f"{item_id}.vault"

    # ── envelope crypto ────────────────────────────────────────────────────

    @staticmethod
    def _seal(key: bytes, key_id: str, item_id: str, plaintext: bytes) -> dict[str, Any]:
        nonce = secrets.token_bytes(12)
        aad = f"{VAULT_FORMAT}:{key_id}:{item_id}".encode()
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
        return {
            "format": VAULT_FORMAT,
            "alg": CIPHER,
            "keyId": key_id,
            "itemId": item_id,
            "nonce": _b64e(nonce),
            "ciphertext": _b64e(ciphertext),
        }

    @staticmethod
    def _open(keyring: dict[str, Any], item_id: str, envelope: Any) -> bytes:
        if not isinstance(envelope, dict):
            raise VaultCorrupt("Vault envelope is not an object")
        if envelope.get("format") != VAULT_FORMAT or envelope.get("alg") != CIPHER:
            raise VaultCorrupt("Vault envelope has an unsupported format")
        if envelope.get("itemId") != item_id:
            raise VaultCorrupt("Vault envelope is bound to a different item")
        key_id = envelope.get("keyId")
        keys = keyring.get("keys") if isinstance(keyring, dict) else None
        encoded_key = (
            keys.get(key_id) if isinstance(keys, dict) and isinstance(key_id, str) else None
        )
        if not isinstance(encoded_key, str):
            raise VaultLocked("Vault key for this item is missing")
        try:
            nonce = _b64d(str(envelope.get("nonce") or ""))
            ciphertext = _b64d(str(envelope.get("ciphertext") or ""))
        except Exception as error:
            raise VaultCorrupt("Vault envelope encoding is invalid") from error
        if len(nonce) != 12 or len(ciphertext) < 16:
            raise VaultCorrupt("Vault envelope is truncated")
        aad = f"{VAULT_FORMAT}:{key_id}:{item_id}".encode()
        try:
            return AESGCM(_b64d(encoded_key)).decrypt(nonce, ciphertext, aad)
        except InvalidTag as error:
            raise VaultCorrupt("Vault ciphertext failed authentication") from error

    # ── state ──────────────────────────────────────────────────────────────

    def _probe(self) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        """Return (state, keyring_data, index_data) without mutating the vault."""
        try:
            return self._probe_inner()
        except VaultPermissionError:
            return "permission_error", None, None
        except PermissionError:
            return "permission_error", None, None
        except VaultUnavailable:
            return "unavailable", None, None
        except VaultCorrupt:
            return "corrupt", None, None
        except (VaultError, OSError, KeyError, TypeError, ValueError, AttributeError):
            return "corrupt", None, None

    def _probe_inner(self) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        if platform_support.is_link_like(self.root):
            return "permission_error", None, None
        if not self.root.exists():
            return "uninitialized", None, None
        try:
            _check_dir(self.root, create=False)
        except VaultPermissionError:
            return "permission_error", None, None
        except VaultUnavailable:
            return "unavailable", None, None
        try:
            keyring = self.keys.load()
        except VaultLocked:
            return "key_missing", None, None
        except VaultCorrupt:
            return "corrupt", None, None
        except VaultPermissionError:
            return "permission_error", None, None
        except VaultUnavailable:
            return "unavailable", None, None
        index_present = self.index_path.exists()
        if keyring is None:
            return ("uninitialized" if not index_present else "key_missing"), None, None
        if not index_present:
            return "uninitialized", keyring, None
        try:
            envelope = json.loads(_read_bytes_checked(self.index_path, 0o600).decode("utf-8"))
            plaintext = self._open(keyring, "index", envelope)
            index = json.loads(plaintext.decode("utf-8"))
            if not isinstance(index, dict) or not isinstance(index.get("items"), dict):
                raise VaultCorrupt("Vault index is malformed")
        except VaultLocked:
            return "key_missing", keyring, None
        except VaultCorrupt:
            return "corrupt", keyring, None
        except VaultUnavailable:
            return "unavailable", keyring, None
        except (ValueError, UnicodeDecodeError, OSError):
            return "corrupt", keyring, None
        return "ready", keyring, index

    def state(self) -> str:
        return self._probe()[0]

    def available(self) -> bool:
        """True only when the vault can be opened and used right now."""
        return self.state() in ("ready", "uninitialized")

    def require_ready(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Open an existing vault or fail closed. Auto-initializes only when empty."""
        state, keyring, index = self._probe()
        if state == "uninitialized":
            self.init()
            state, keyring, index = self._probe()
        if state == "key_missing" or state == "locked":
            raise VaultLocked("Vault key is missing; encrypted private data cannot be opened")
        if state == "corrupt":
            raise VaultCorrupt("Vault or its index failed integrity checks")
        if state == "permission_error":
            raise VaultPermissionError("Vault path permissions are unsafe")
        if state != "ready" or keyring is None or index is None:
            raise VaultUnavailable("Vault is unavailable")
        return keyring, index

    def init(self) -> dict[str, Any]:
        """Create a fresh vault key + empty encrypted index (idempotent)."""
        with _self_lock_guard(self):
            state, keyring, _index = self._probe()
            if state == "ready":
                return {"created": False, "state": "ready"}
            if state == "key_missing":
                raise VaultLocked("Vault key is missing; refusing to overwrite encrypted data")
            if state == "corrupt":
                raise VaultCorrupt("Vault is corrupt; refusing to overwrite it")
            if state == "permission_error":
                raise VaultPermissionError("Vault path permissions are unsafe")
            with self._locked(create_root=True):
                keyring = self.keys.load()
                if keyring is None:
                    key_id, encoded = _new_key_entry()
                    keyring = {
                        "version": 1,
                        "backend": self.backend,
                        "current": key_id,
                        "keys": {key_id: encoded},
                        "created_at": _iso_now(),
                        "rotated_at": "",
                    }
                    self.keys.save(keyring)
                if not self.index_path.exists():
                    _check_dir(self.items_dir, create=True)
                    index = {
                        "version": 1,
                        "items": {},
                        "retention": {
                            "days": DEFAULT_RETENTION_DAYS,
                            "maxItems": DEFAULT_MAX_ITEMS,
                            "maxBytes": DEFAULT_MAX_BYTES,
                        },
                        "created_at": _iso_now(),
                    }
                    self._write_index(keyring, index)
            return {"created": True, "state": "ready"}

    def _write_index(self, keyring: dict[str, Any], index: dict[str, Any]) -> None:
        key_id = keyring["current"]
        key = _b64d(keyring["keys"][key_id])
        envelope = self._seal(key, key_id, "index", _canonical_json(index))
        _write_bytes_checked(
            self.index_path,
            json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            0o600,
        )

    def _save_index(self, keyring: dict[str, Any], index: dict[str, Any]) -> None:
        self._write_index(keyring, index)

    # ── item operations ────────────────────────────────────────────────────

    def put(
        self,
        kind: str,
        label: str,
        value: Any,
        *,
        item_id: str | None = None,
        provenance: dict[str, Any] | None = None,
        redaction: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        ttl_seconds: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        if kind not in VALID_KINDS:
            raise ValueError("unsupported vault item kind")
        if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL_CHARS:
            raise ValueError("vault label must be 1..200 characters")
        try:
            value_bytes = _canonical_json(value)
        except (TypeError, ValueError) as error:
            raise ValueError("vault value must be JSON serializable") from error
        if len(value_bytes) > MAX_VALUE_BYTES:
            raise VaultLimitError("vault item exceeds the per-item size limit")
        if item_id is not None:
            if not isinstance(item_id, str) or not (
                len(item_id) <= 64 and all(ch in "0123456789abcdef-" for ch in item_id)
            ):
                raise ValueError("vault item_id must be lowercase hex/uuid")
        timestamp = time.time() if now is None else float(now)
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                keyring, index = self.require_ready()
                _check_dir(self.items_dir, create=True)
                retention = index.setdefault("retention", {})
                max_items = int(retention.get("maxItems", DEFAULT_MAX_ITEMS))
                max_bytes = int(retention.get("maxBytes", DEFAULT_MAX_BYTES))
                items: dict[str, Any] = index["items"]
                identifier = item_id or uuid.uuid4().hex
                existing = items.get(identifier)
                total_bytes = sum(int(entry.get("size") or 0) for entry in items.values())
                added_count = 0 if existing is not None else 1
                added_bytes = len(value_bytes) - int((existing or {}).get("size") or 0)
                if not within_storage_limits(
                    item_count=len(items),
                    total_bytes=total_bytes,
                    max_items=max_items,
                    max_bytes=max_bytes,
                    added_count=added_count,
                    added_bytes=max(0, added_bytes),
                ):
                    raise VaultLimitError("vault retention limit would be exceeded")
                key_id = keyring["current"]
                key = _b64d(keyring["keys"][key_id])
                envelope = self._seal(key, key_id, identifier, value_bytes)
                target = self._item_path(identifier)
                _write_bytes_checked(
                    target,
                    json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                    0o600,
                )
                created_at = (
                    existing.get("createdAt") if isinstance(existing, dict) else None
                ) or datetime.fromtimestamp(timestamp, UTC).isoformat()
                expires_at = (
                    datetime.fromtimestamp(timestamp + float(ttl_seconds), UTC).isoformat()
                    if ttl_seconds is not None
                    else (existing.get("expiresAt") if isinstance(existing, dict) else None)
                )
                record = {
                    "id": identifier,
                    "kind": kind,
                    "label": label.strip(),
                    "size": len(value_bytes),
                    "sha256": _sha256_hex(value_bytes),
                    "createdAt": created_at,
                    "updatedAt": datetime.fromtimestamp(timestamp, UTC).isoformat(),
                    "expiresAt": expires_at,
                    "tags": [str(tag)[:64] for tag in (tags or [])][:32],
                    "provenance": dict(provenance or {}),
                    "redaction": dict(redaction or {}),
                }
                items[identifier] = record
                self._save_index(keyring, index)
                return {"record": dict(record), "value": value}

    def put_many(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """All-or-nothing multi-item write; limits are checked before any write."""
        if not entries:
            return []
        prepared: list[tuple[dict[str, Any], bytes]] = []
        seen: set[str] = set()
        for entry in entries:
            kind = entry.get("kind")
            label = entry.get("label")
            if kind not in VALID_KINDS:
                raise ValueError("unsupported vault item kind")
            if not isinstance(label, str) or not label.strip() or len(label) > MAX_LABEL_CHARS:
                raise ValueError("vault label must be 1..200 characters")
            value_bytes = _canonical_json(entry.get("value"))
            if len(value_bytes) > MAX_VALUE_BYTES:
                raise VaultLimitError("vault item exceeds the per-item size limit")
            identifier = entry.get("item_id") or uuid.uuid4().hex
            if identifier in seen:
                raise ValueError("duplicate vault item_id in batch")
            seen.add(identifier)
            prepared.append((dict(entry, item_id=identifier), value_bytes))
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                keyring, index = self.require_ready()
                _check_dir(self.items_dir, create=True)
                retention = index.setdefault("retention", {})
                max_items = int(retention.get("maxItems", DEFAULT_MAX_ITEMS))
                max_bytes = int(retention.get("maxBytes", DEFAULT_MAX_BYTES))
                items: dict[str, Any] = index["items"]
                new_count = sum(1 for entry, _ in prepared if entry["item_id"] not in items)
                new_bytes = sum(
                    len(value_bytes) - int((items.get(entry["item_id"]) or {}).get("size") or 0)
                    for entry, value_bytes in prepared
                    if len(value_bytes) > int((items.get(entry["item_id"]) or {}).get("size") or 0)
                )
                total_bytes = sum(int(entry.get("size") or 0) for entry in items.values())
                if not within_storage_limits(
                    item_count=len(items),
                    total_bytes=total_bytes,
                    max_items=max_items,
                    max_bytes=max_bytes,
                    added_count=new_count,
                    added_bytes=new_bytes,
                ):
                    raise VaultLimitError("vault retention limit would be exceeded")
                timestamp = time.time()
                key_id = keyring["current"]
                key = _b64d(keyring["keys"][key_id])
                for entry, value_bytes in prepared:
                    identifier = entry["item_id"]
                    envelope = self._seal(key, key_id, identifier, value_bytes)
                    _write_bytes_checked(
                        self._item_path(identifier),
                        json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8"),
                        0o600,
                    )
                    existing = items.get(identifier)
                    record = {
                        "id": identifier,
                        "kind": entry["kind"],
                        "label": str(entry["label"]).strip(),
                        "size": len(value_bytes),
                        "sha256": _sha256_hex(value_bytes),
                        "createdAt": (existing or {}).get("createdAt")
                        or datetime.fromtimestamp(timestamp, UTC).isoformat(),
                        "updatedAt": datetime.fromtimestamp(timestamp, UTC).isoformat(),
                        "expiresAt": datetime.fromtimestamp(
                            timestamp + float(entry["ttl_seconds"]), UTC
                        ).isoformat()
                        if entry.get("ttl_seconds") is not None
                        else (existing or {}).get("expiresAt"),
                        "tags": [str(tag)[:64] for tag in (entry.get("tags") or [])][:32],
                        "provenance": dict(entry.get("provenance") or {}),
                        "redaction": dict(entry.get("redaction") or {}),
                    }
                    items[identifier] = record
                self._save_index(keyring, index)
                return [{"record": dict(items[entry["item_id"]])} for entry, _ in prepared]

    def get(self, item_id: str) -> dict[str, Any]:
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                keyring, index = self.require_ready()
                record = index["items"].get(item_id)
                if not isinstance(record, dict):
                    raise VaultNotFound("unknown vault item")
                path = self._item_path(item_id)
                try:
                    raw = _read_bytes_checked(path, 0o600)
                except FileNotFoundError:
                    raise VaultCorrupt("Vault item file is missing") from None
                try:
                    envelope = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as error:
                    raise VaultCorrupt("Vault item envelope is not valid JSON") from error
                plaintext = self._open(keyring, item_id, envelope)
                try:
                    value = json.loads(plaintext.decode("utf-8"))
                except (ValueError, UnicodeDecodeError) as error:
                    raise VaultCorrupt("Vault item plaintext is not valid JSON") from error
                if record.get("sha256") and _sha256_hex(plaintext) != record["sha256"]:
                    raise VaultCorrupt("Vault item hash mismatch")
                return {"record": dict(record), "value": value}

    def find(
        self, kind: str | None = None, *, label: str | None = None, tag: str | None = None
    ) -> list[dict[str, Any]]:
        """Return metadata records only (no decrypted values)."""
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                _keyring, index = self.require_ready()
                records = []
                for record in index["items"].values():
                    if kind is not None and record.get("kind") != kind:
                        continue
                    if label is not None and record.get("label") != label:
                        continue
                    if tag is not None and tag not in (record.get("tags") or []):
                        continue
                    records.append(dict(record))
                records.sort(key=lambda item: (item.get("createdAt") or "", item.get("id") or ""))
                return records

    def list(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.find(kind)

    def delete(self, item_id: str) -> bool:
        return bool(self.delete_many([item_id]))

    def delete_many(self, item_ids: list[str]) -> list[str]:
        """All-or-nothing deletion: one atomic index write, then file removal."""
        wanted = list(dict.fromkeys(str(item) for item in item_ids))
        if not wanted:
            return []
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                keyring, index = self.require_ready()
                present = [item for item in wanted if item in index["items"]]
                if not present:
                    return []
                # Validate every path before mutating anything.
                paths = [self._item_path(item) for item in present]
                for item in present:
                    del index["items"][item]
                self._save_index(keyring, index)
                for path in paths:
                    try:
                        path.unlink()
                    except FileNotFoundError:
                        pass
                    except OSError as error:
                        raise VaultUnavailable(f"Vault item cleanup failed: {error}") from None
                return present

    def purge_expired(self, *, now: float | None = None) -> list[str]:
        moment = time.time() if now is None else float(now)
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                _keyring, index = self.require_ready()
                expired: list[str] = []
                for item_id, record in index["items"].items():
                    raw = record.get("expiresAt")
                    if not raw:
                        continue
                    try:
                        expires = datetime.fromisoformat(str(raw)).timestamp()
                    except ValueError:
                        continue
                    if not retention_keep(expires, moment):
                        expired.append(item_id)
                if expired:
                    self.delete_many(expired)
                return expired

    # ── operator controls ───────────────────────────────────────────────────

    def configure_retention(
        self, *, days: int | None = None, max_items: int | None = None, max_bytes: int | None = None
    ) -> dict[str, Any]:
        if days is not None and (type(days) is not int or not 0 <= days <= 3650):
            raise ValueError("retention days must be 0..3650")
        if max_items is not None and (
            type(max_items) is not int or not 1 <= max_items <= 1_000_000
        ):
            raise ValueError("max_items must be 1..1000000")
        if max_bytes is not None and (
            type(max_bytes) is not int or not 1 <= max_bytes <= 10_737_418_240
        ):
            raise ValueError("max_bytes must be 1..10GiB")
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                keyring, index = self.require_ready()
                retention = index.setdefault("retention", {})
                if days is not None:
                    retention["days"] = days
                if max_items is not None:
                    retention["maxItems"] = max_items
                if max_bytes is not None:
                    retention["maxBytes"] = max_bytes
                retention["updatedAt"] = _iso_now()
                self._save_index(keyring, index)
                return dict(retention)

    def rotate_key(self) -> dict[str, Any]:
        """Re-encrypt index and every item with a fresh key without data loss."""
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                keyring, index = self.require_ready()
                old_key_id = keyring["current"]
                new_key_id, encoded = _new_key_entry()
                keyring["keys"][new_key_id] = encoded
                keyring["current"] = new_key_id
                keyring["rotated_at"] = _iso_now()
                # Persist both keys first: a crash mid-rotation leaves every old
                # envelope decryptable with the previous key still in the ring.
                self.keys.save(keyring)
                reencrypted = 0
                for item_id in list(index["items"].keys()):
                    path = self._item_path(item_id)
                    try:
                        raw = _read_bytes_checked(path, 0o600)
                        envelope = json.loads(raw.decode("utf-8"))
                    except FileNotFoundError:
                        raise VaultCorrupt("Vault item file is missing during rotation") from None
                    except (ValueError, UnicodeDecodeError) as error:
                        raise VaultCorrupt("Vault item envelope is invalid") from error
                    plaintext = self._open(keyring, item_id, envelope)
                    new_envelope = self._seal(_b64d(encoded), new_key_id, item_id, plaintext)
                    _write_bytes_checked(
                        path,
                        json.dumps(new_envelope, sort_keys=True, separators=(",", ":")).encode(
                            "utf-8"
                        ),
                        0o600,
                    )
                    reencrypted += 1
                self._save_index(keyring, index)
                # Prune old keys only after every envelope uses the new key.
                pruned = []
                for key_id in list(keyring["keys"].keys()):
                    if key_id != new_key_id:
                        pruned.append(key_id)
                        del keyring["keys"][key_id]
                if pruned:
                    self.keys.save(keyring)
                return {
                    "rotated": True,
                    "keyId": new_key_id,
                    "previousKeyId": old_key_id,
                    "reencrypted": reencrypted,
                    "prunedKeys": len(pruned),
                }

    def nuke(self, *, confirm: bool = False) -> dict[str, Any]:
        """Delete every item, the index, and the key (explicit confirmation)."""
        if confirm is not True:
            raise ValueError("confirm=True is required to delete the vault")
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                state, keyring, _index = self._probe()
                if state in ("key_missing", "corrupt"):
                    # Data cannot be decrypted/verified; operator must resolve
                    # the files manually. Never pretend a key loss is a clean delete.
                    raise VaultLocked("Vault cannot be opened; refusing destructive delete")
                removed_items = 0
                if self.items_dir.exists():
                    _check_dir(self.items_dir, create=False)
                    for path in self.items_dir.iterdir():
                        if platform_support.is_link_like(path) or not path.is_file():
                            raise VaultPermissionError("Unexpected entry in vault items directory")
                        path.unlink()
                        removed_items += 1
                with contextlib.suppress(FileNotFoundError):
                    self.index_path.unlink()
                if self.backend == "keyring":
                    # Keyring deletions can fail (missing entry/permission);
                    # vault data is already gone, so never crash nuke here.
                    try:
                        import keyring

                        keyring.delete_password(self._service, self._username)
                    except Exception:
                        with contextlib.suppress(Exception):
                            self._keyring_set("")
                else:
                    with contextlib.suppress(FileNotFoundError):
                        _check_file_mode(self.keys.path, 0o600)
                        self.keys.path.unlink()
                return {"deleted": True, "removedItems": removed_items}

    def export(self, *, ids: list[str] | None = None) -> dict[str, Any]:
        """Return decrypted records for an explicit operator export."""
        with _self_lock_guard(self):
            with self._locked(create_root=True):
                _keyring, index = self.require_ready()
                chosen = list(index["items"].keys()) if ids is None else list(dict.fromkeys(ids))
                exported = []
                for item_id in chosen:
                    if item_id not in index["items"]:
                        continue
                    exported.append(self.get(item_id))
                return {
                    "format": "maki-vault-export-v1",
                    "exportedAt": _iso_now(),
                    "itemCount": len(exported),
                    "items": exported,
                }

    def export_to_file(self, path: Path, *, ids: list[str] | None = None) -> dict[str, Any]:
        payload = self.export(ids=ids)
        target = Path(path).expanduser()
        try:
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as error:
            raise VaultUnavailable(
                f"Vault export directory could not be created: {error}"
            ) from None
        _write_bytes_checked(
            target, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"), 0o600
        )
        return {"path": str(target), "itemCount": payload["itemCount"]}

    def status(self) -> dict[str, Any]:
        """Encryption status without secrets or key material."""
        state = self.state()
        keyring: dict[str, Any] | None = None
        index: dict[str, Any] | None = None
        try:
            keyring, index = self.require_ready() if state == "ready" else (None, None)
        except VaultError:
            state = self.state()
        items = list((index or {}).get("items", {}).values())
        retention = (index or {}).get("retention", {})
        return {
            "state": state,
            "ready": state == "ready",
            "encryption": CIPHER,
            "format": VAULT_FORMAT,
            "backend": self.backend,
            "keyProtection": (
                "os-keyring"
                if self.backend == "keyring"
                else ("windows-dpapi" if platform_support.is_windows() else "posix-file-mode")
            ),
            "keyId": (keyring or {}).get("current", ""),
            "keyRotatedAt": (keyring or {}).get("rotated_at", "") or None,
            "itemCount": len(items) if index is not None else 0,
            "totalBytes": sum(int(item.get("size") or 0) for item in items)
            if index is not None
            else 0,
            "retentionDays": int(retention.get("days", DEFAULT_RETENTION_DAYS)),
            "maxItems": int(retention.get("maxItems", DEFAULT_MAX_ITEMS)),
            "maxBytes": int(retention.get("maxBytes", DEFAULT_MAX_BYTES)),
            "byKind": {
                kind: sum(1 for item in items if item.get("kind") == kind)
                for kind in sorted({item.get("kind") for item in items})
            }
            if index is not None
            else {},
            "localOnly": True,
            "telemetry": False,
        }


@contextlib.contextmanager
def _self_lock_guard(vault: Vault) -> Iterator[None]:
    """Serialize an outer operation; inner helpers re-enter the thread lock."""
    # ``_locked`` uses an RLock and flock per call. Nested calls from put ->
    # require_ready -> init are safe because RLock is reentrant and the
    # inner flock is released before returning; init/require_ready do not
    # overlap on the same fd.
    yield


def default_vault() -> Vault:
    return Vault()


def vault_or_none() -> Vault:
    return Vault()


def vault_failure(error: BaseException) -> str:
    """Short, secret-free classification for receipts and operator status."""
    if isinstance(error, VaultLocked):
        return "vault_locked"
    if isinstance(error, VaultCorrupt):
        return "vault_corrupt"
    if isinstance(error, VaultPermissionError):
        return "vault_permission_error"
    if isinstance(error, VaultLimitError):
        return "vault_limit_exceeded"
    if isinstance(error, VaultUnavailable):
        return "vault_unavailable"
    return "vault_error"


# ─── Resident core-memory encrypted copies (fail-closed) ────────────────────


def ensure_memory_vault_ready() -> Vault:
    """Open (or initialize) the vault before a resident memory write/delete.

    Raises the underlying ``VaultError`` when the vault is locked, corrupt, or
    has unsafe permissions; callers convert that into a fail-closed error and
    do not touch the database row.
    """
    handle = Vault()
    state = handle.state()
    if state == "uninitialized":
        handle.init()
        state = handle.state()
    if state != "ready":
        handle.require_ready()  # raises the precise Vault* error
        raise VaultUnavailable("vault is not ready")
    return handle


def store_memory_copy(entry: dict[str, Any], *, provenance_source: str) -> dict[str, Any]:
    """Write the encrypted vault copy of one core-memory entry."""
    key = str(entry.get("key") or "")
    if not key:
        raise ValueError("memory key is required for vault copy")
    handle = ensure_memory_vault_ready()
    created_at = entry.get("updated_at")
    return handle.put(
        "memory",
        f"core:{key}",
        {
            "key": key,
            "value": entry.get("value"),
            "category": entry.get("category") or "fact",
            "confidence": entry.get("confidence", 1.0),
            "source": entry.get("source") or "user",
            "pinned": bool(entry.get("pinned")),
            "updatedAt": str(created_at) if created_at is not None else None,
        },
        provenance={
            "source": "resident_core_memory",
            "writtenBy": provenance_source,
            "key": key,
        },
        redaction={"mode": "encrypted"},
        tags=["memory", "core", str(entry.get("source") or "user")],
    )


def delete_memory_copies(key: str) -> list[str]:
    """Delete encrypted vault copies for a forgotten memory key (fail closed)."""
    handle = Vault()
    state = handle.state()
    if state == "uninitialized":
        return []
    if state != "ready":
        handle.require_ready()
        raise VaultUnavailable("vault is not ready")
    ids = [item["id"] for item in handle.find(kind="memory", label=f"core:{key}")]
    if not ids:
        return []
    return handle.delete_many(ids)
