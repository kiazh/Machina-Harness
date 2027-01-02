"""Local ed25519 signing for Work Receipts plus an optional Sigstore hook.

Local receipts are labeled ``unsigned-local`` / ``untrusted-local-identity``:
the per-install key proves integrity against accidental edits, not who
produced the receipt. Trust is decided by verifier policy (pinned keys, CI
OIDC/Sigstore identity, or a base-branch policy), never by the producer's
self-description.
"""

from __future__ import annotations

import base64
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from machina.receipts.canonical import canonical_bytes, sha256_bytes, sha256_json

LOCAL_KEY_FILENAME = "receipt_ed25519.key"
LOCAL_KEY_DIRNAME = "keys"
LOCAL_SIGNATURE_SCHEME = "work-receipt-ed25519-v1"
SIGSTORE_SIGNATURE_SCHEME = "work-receipt-sigstore-v1"


class SigningError(RuntimeError):
    """Signing or key handling failed."""


def machina_home() -> Path:
    override = os.environ.get("MACHINA_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    try:
        from machina.core.config import config  # type: ignore

        value = str(config.get("machina_home") or "").strip()
        if value:
            return Path(value).expanduser()
    except Exception:
        pass
    return Path.home() / ".machina"


def local_key_dir() -> Path:
    return machina_home() / LOCAL_KEY_DIRNAME


def local_key_path() -> Path:
    return local_key_dir() / LOCAL_KEY_FILENAME


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise SigningError("key directory must not be a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise SigningError("key directory is not a directory")
        if stat.S_IMODE(info.st_mode) & 0o077:
            os.chmod(path, 0o700)
    except OSError as error:
        raise SigningError(f"could not secure key directory: {error}") from error


def _ensure_private_file(path: Path) -> None:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SigningError("local signing key must be a regular file")
    if stat.S_IMODE(info.st_mode) != 0o600:
        os.chmod(path, 0o600)


def _load_private(key_path: Path | None = None):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = key_path or local_key_path()
    if path.is_symlink():
        raise SigningError("local signing key must not be a symlink")
    if not path.exists():
        raise SigningError("local signing key does not exist")
    _ensure_private_file(path)
    raw = path.read_bytes()
    if len(raw) > 8192:
        raise SigningError("local signing key is malformed")
    try:
        key = serialization.load_pem_private_key(raw, password=None)
    except Exception as error:
        raise SigningError(f"could not read local signing key: {type(error).__name__}") from error
    if not isinstance(key, Ed25519PrivateKey):
        raise SigningError("local signing key is not ed25519")
    return key


def load_or_create_local_key(key_path: Path | None = None):
    """Return the per-install ed25519 private key, creating it 0600 if absent."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = key_path or local_key_path()
    if path.is_symlink():
        raise SigningError("local signing key must not be a symlink")
    if path.exists():
        return _load_private(path)
    _ensure_private_dir(path.parent)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, pem)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def public_key_bytes(key: Any) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )


def public_key_b64(key: Any) -> str:
    return base64.b64encode(public_key_bytes(key)).decode("ascii")


def key_fingerprint(public_key: str | bytes) -> str:
    raw = base64.b64decode(public_key) if isinstance(public_key, str) else bytes(public_key)
    return sha256_bytes(raw)[:16]


def local_public_key_info(key_path: Path | None = None) -> dict[str, Any]:
    path = key_path or local_key_path()
    key = load_or_create_local_key(path)
    public = public_key_b64(key)
    return {
        "key_path": str(path),
        "public_key": public,
        "key_id": key_fingerprint(public),
        "label": "unsigned-local",
        "identity": "untrusted-local-identity",
    }


def unsigned_receipt_hash(receipt: dict[str, Any]) -> str:
    """Canonical SHA-256 over the receipt excluding signatures and receipt_hash."""
    body = {
        key: value for key, value in receipt.items() if key not in ("signatures", "receipt_hash")
    }
    return sha256_json(body)


def receipt_hash(receipt: dict[str, Any]) -> str:
    """Hash of the canonical unsigned body; equals receipt_hash when present."""
    return unsigned_receipt_hash(receipt)


def sign_receipt(
    receipt: dict[str, Any], *, key: Any | None = None, key_path: Path | None = None
) -> dict[str, Any]:
    """Return a copy of *receipt* with ``receipt_hash`` and a local signature.

    Signing is deterministic for a given key and receipt body.
    """
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = key or load_or_create_local_key(key_path)
    if not isinstance(private, Ed25519PrivateKey):
        raise SigningError("signer key is not ed25519")
    body = {
        name: value for name, value in receipt.items() if name not in ("signatures", "receipt_hash")
    }
    digest = unsigned_receipt_hash(body)
    signature = private.sign(canonical_bytes(body))
    public = public_key_b64(private)
    entry = {
        "alg": "ed25519",
        "scheme": LOCAL_SIGNATURE_SCHEME,
        "key_id": key_fingerprint(public),
        "public_key": public,
        "signature": base64.b64encode(signature).decode("ascii"),
        "signed_hash": digest,
        "trust_anchor": "local-key",
        "label": "unsigned-local",
        "identity": "untrusted-local-identity",
        "identity_verified": False,
    }
    signed = dict(body)
    signed["receipt_hash"] = digest
    existing = [
        item
        for item in (receipt.get("signatures") or [])
        if isinstance(item, dict)
        and not (item.get("alg") == "ed25519" and item.get("key_id") == entry["key_id"])
    ]
    signed["signatures"] = [*existing, entry]
    return signed


def verify_ed25519_signature(
    receipt: dict[str, Any], signature: dict[str, Any]
) -> tuple[bool, str]:
    """Verify one local ed25519 signature entry against the receipt body."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except Exception as error:  # pragma: no cover - dependency missing
        return False, f"cryptography unavailable: {type(error).__name__}"
    try:
        if signature.get("scheme") != LOCAL_SIGNATURE_SCHEME:
            return False, "unsupported ed25519 signature scheme"
        public_raw = base64.b64decode(str(signature.get("public_key") or ""), validate=True)
        signature_raw = base64.b64decode(str(signature.get("signature") or ""), validate=True)
        if len(public_raw) != 32 or len(signature_raw) != 64:
            return False, "malformed key or signature length"
        body = {
            name: value
            for name, value in receipt.items()
            if name not in ("signatures", "receipt_hash")
        }
        digest = sha256_json(body)
        if str(signature.get("signed_hash") or "") != digest:
            return False, "signed_hash does not match canonical receipt body"
        if receipt.get("receipt_hash") not in (None, digest):
            return False, "receipt_hash does not match canonical receipt body"
        Ed25519PublicKey.from_public_bytes(public_raw).verify(signature_raw, canonical_bytes(body))
        expected_key_id = key_fingerprint(public_raw)
        if signature.get("key_id") not in (None, expected_key_id):
            return False, "key_id does not match public key"
        return True, "ed25519 signature valid"
    except InvalidSignature:
        return False, "ed25519 signature invalid"
    except Exception as error:
        return False, f"signature verification failed: {type(error).__name__}"


def sigstore_available() -> bool:
    """True when a Sigstore CLI and an explicit opt-in are present locally."""
    if os.environ.get("MACHINA_RECEIPT_SIGSTORE", "").strip().lower() not in {"1", "true", "yes"}:
        return False
    return bool(shutil.which("cosign"))


def sign_with_sigstore(
    receipt: dict[str, Any], *, key_path: Path | None = None, runner=None
) -> dict[str, Any]:
    """Optional CI/OIDC path: sign the canonical receipt with ``cosign sign-blob``.

    Only invoked when explicitly requested. Without ``cosign`` and
    ``MACHINA_RECEIPT_SIGSTORE=1`` this raises :class:`SigningError` honestly
    instead of pretending a Sigstore signature exists.
    """
    if not sigstore_available():
        raise SigningError(
            "Sigstore signer unavailable: install cosign and set MACHINA_RECEIPT_SIGSTORE=1 "
            "with OIDC credentials; local receipts remain labeled unsigned-local"
        )
    import tempfile

    body = {
        name: value for name, value in receipt.items() if name not in ("signatures", "receipt_hash")
    }
    digest = unsigned_receipt_hash(body)
    payload = canonical_bytes(body)
    run = runner or (
        lambda argv, cwd=None, input_bytes=None: subprocess.run(
            argv, cwd=cwd, input=input_bytes, capture_output=True, timeout=120, check=False
        )
    )
    with tempfile.TemporaryDirectory(prefix="machina-sigstore-") as tmp:
        blob = Path(tmp) / "receipt.canonical.json"
        bundle = Path(tmp) / "receipt.sigstore.bundle"
        blob.write_bytes(payload)
        result = run(
            ["cosign", "sign-blob", "--yes", "--bundle", str(bundle), str(blob)], None, None
        )
        if getattr(result, "returncode", 1) != 0 or not bundle.is_file():
            raise SigningError("cosign sign-blob failed; no signature attached")
        bundle_text = bundle.read_text(encoding="utf-8")
        entry = {
            "alg": "sigstore",
            "scheme": SIGSTORE_SIGNATURE_SCHEME,
            "key_id": "sigstore-oidc",
            "signed_hash": digest,
            "trust_anchor": "sigstore-oidc",
            "label": "ci-sigstore",
            "bundle": bundle_text,
            "identity": str(
                os.environ.get("MACHINA_RECEIPT_SIGSTORE_IDENTITY") or "oidc-unverified"
            ),
        }
    signed = dict(body)
    signed["receipt_hash"] = digest
    signed["signatures"] = [entry]
    return signed


def verify_sigstore_signature(
    receipt: dict[str, Any],
    signature: dict[str, Any],
    *,
    identities: list[str] | None = None,
    runner=None,
) -> tuple[bool, str]:
    """Verify a Sigstore bundle locally when cosign is available; fail closed."""
    if not shutil.which("cosign"):
        return False, "sigstore signature present but cosign is unavailable for verification"
    if str(signature.get("signed_hash") or "") != unsigned_receipt_hash(receipt):
        return False, "signed_hash does not match canonical receipt body"
    bundle_text = str(signature.get("bundle") or "")
    if not bundle_text:
        return False, "sigstore signature missing bundle"
    import tempfile

    body = {
        name: value for name, value in receipt.items() if name not in ("signatures", "receipt_hash")
    }
    run = runner or (
        lambda argv: subprocess.run(argv, capture_output=True, timeout=60, check=False)
    )
    with tempfile.TemporaryDirectory(prefix="machina-sigstore-verify-") as tmp:
        blob = Path(tmp) / "receipt.canonical.json"
        bundle = Path(tmp) / "receipt.sigstore.bundle"
        blob.write_bytes(canonical_bytes(body))
        bundle.write_text(bundle_text, encoding="utf-8")
        argv = [
            "cosign",
            "verify-blob",
            "--bundle",
            str(bundle),
            "--insecure-ignore-tlog=true",
            str(blob),
        ]
        identities = identities or []
        if not identities:
            return (
                False,
                "sigstore verification requires an explicit pinned identity in policy.trust.sigstore_identities",
            )
        # Anchor the pinned identity matcher to the full certificate subject:
        # passing an unanchored pattern would let a lookalike identity (for
        # example the same prefix plus a suffix) satisfy the pin. Multiple
        # pins are combined into one exact-match alternation.
        import re as _re

        anchored = (
            "^(?:" + "|".join(_re.escape(str(item)) for item in identities if str(item)) + ")$"
        )
        if anchored == "^(?:)$":
            return False, "sigstore identity pins are empty"
        argv[1:1] = ["--certificate-identity-regexp", anchored]
        result = run(argv)
        if getattr(result, "returncode", 1) != 0:
            return False, "cosign verify-blob rejected the signature"
    return True, "sigstore signature verified with pinned identity"


def signature_rows(
    receipt: dict[str, Any], policy: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Summarize signature verification without deciding trust policy."""
    rows: list[dict[str, Any]] = []
    for index, sig in enumerate(receipt.get("signatures") or []):
        if not isinstance(sig, dict):
            rows.append(
                {
                    "index": index,
                    "ok": False,
                    "alg": "unknown",
                    "detail": "malformed signature entry",
                }
            )
            continue
        if sig.get("alg") == "ed25519":
            ok, detail = verify_ed25519_signature(receipt, sig)
            rows.append(
                {
                    "index": index,
                    "ok": ok,
                    "alg": "ed25519",
                    "detail": detail,
                    "trust_anchor": sig.get("trust_anchor"),
                    "label": sig.get("label"),
                    "identity": sig.get("identity"),
                    "key_id": sig.get("key_id"),
                    "public_key": sig.get("public_key"),
                }
            )
        elif sig.get("alg") == "sigstore":
            trust = (policy or {}).get("trust") or {}
            ok, detail = verify_sigstore_signature(
                receipt, sig, identities=list(trust.get("sigstore_identities") or [])
            )
            rows.append(
                {
                    "index": index,
                    "ok": ok,
                    "alg": "sigstore",
                    "detail": detail,
                    "trust_anchor": sig.get("trust_anchor"),
                    "label": sig.get("label"),
                    "identity": sig.get("identity"),
                }
            )
        else:
            rows.append(
                {
                    "index": index,
                    "ok": False,
                    "alg": str(sig.get("alg")),
                    "detail": "unknown signature algorithm",
                }
            )
    return rows


__all__ = [
    "LOCAL_KEY_DIRNAME",
    "LOCAL_KEY_FILENAME",
    "LOCAL_SIGNATURE_SCHEME",
    "SIGSTORE_SIGNATURE_SCHEME",
    "SigningError",
    "key_fingerprint",
    "load_or_create_local_key",
    "local_key_dir",
    "local_key_path",
    "local_public_key_info",
    "machina_home",
    "public_key_b64",
    "receipt_hash",
    "sha256_bytes",
    "sign_receipt",
    "sign_with_sigstore",
    "signature_rows",
    "sigstore_available",
    "unsigned_receipt_hash",
    "verify_ed25519_signature",
    "verify_sigstore_signature",
]
