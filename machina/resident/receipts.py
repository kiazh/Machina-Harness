"""Tamper-evident, redacted-by-default receipts for every resident action.

Each resident action, commitment, handoff, desktop action, connector action,
personal cycle, approval decision, budget/channel/vault control appends one
immutable receipt row to a per-profile hash chain (``resident_receipts``).
Receipts bind the grant, exact approval id + digest, budget snapshot, redacted
action metadata (argv/cwd where relevant), artifact hash/size, outcome, and a
mandatory ``limitsDisclosed`` list. Bodies are redacted by default; secrets
are replaced before hashing and never stored in clear.

Integrity is local: every receipt carries ``prevHash``, ``payloadHash`` and
``chainHash`` (SHA-256 over canonical JSON / previous link). When a local
Ed25519 signing key is available (``~/.machina/keys/resident-receipt-signing.key``,
0600 on POSIX; user-profile ACL on Windows) the chain hash is signed and the
provenance label is ``signed-local``;
otherwise the receipt is honestly labeled ``unsigned-local``. This is local
integrity and provenance, not a third-party identity or hardware attestation.

The module intentionally keeps a clean ``emit``/``export``/``verify`` seam so
portable Machina Work Receipts can wrap resident receipts later without
changing callers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from machina.memory.redaction import redact_secrets
from machina.resident import platform_support

DEFAULT_PROFILE_KEY = "default"
RECEIPT_FORMAT = "maki-resident-receipt-v1"
BUNDLE_FORMAT = "maki-resident-receipt-bundle-v1"
GENESIS_HASH = "0" * 64
MAX_RECEIPT_TEXT = 2_000
MAX_RECEIPTS_PER_VERIFY = 100_000
EXPORT_FORMAT_VERSION = 1

RECEIPT_KINDS = frozenset(
    {
        "grant",
        "approval",
        "commitment",
        "handoff",
        "desktop",
        "connector",
        "personal_cycle",
        "channel",
        "action",
        "budget",
        "vault",
        "settings",
        "kill",
        "project",
        "memory",
        "voice",
        "receipt",
    }
)

#: Mandatory disclosures appended to every receipt. Extra action-specific limits
#: may be supplied by callers; they are deduplicated and never removed.
BASE_LIMITS_DISCLOSED: tuple[str, ...] = (
    "Local receipt: attests only what this Machina runtime recorded — grant, exact approval/claim, budget snapshot, action metadata, artifact hash/size, and outcome.",
    "Not attested: model correctness, external service behavior after handoff, untested paths, content removed by redaction, or data outside recorded artifacts.",
    "Redacted by default: bodies, prompts, recipients, and secrets are omitted or replaced with markers; hashes and sizes are recorded instead.",
    "Hash chain and local Ed25519 signer prove local integrity only (labels: unsigned-local or signed-local); the local key is not a third-party or hardware-backed identity.",
    "Irreversible sends require an explicit human approval claim bound to the exact action digest; budgets are conservative admission against configured limits.",
)

_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(?:token|secret|password|passwd|passphrase|authorization|cookie|credential|"
    r"api_?key|private_?key|access_?key|refresh_?key|session_?cookie|pairing_?code|"
    r"body|content|text|prompt|email|message|subject|value)$",
    re.IGNORECASE,
)
_ALLOWED_KEYS = frozenset(
    {
        "token_budget",
        "content_digest",
        "content_length",
        "session_id",
        "text_length",
        "body_hash",
        "body_ref",
        "message_count",
        "prompt_digest",
        "email_hash",
        "public_key",
        "signerPublicKey",
        "signerKeyId",
        "approval_id",
        "request_id",
        "grant_id",
        "receipt_id",
    }
)
_EMAIL_RE = re.compile(
    r"(?<![\w.+-])([A-Za-z0-9._%+-]{1,64})@([A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24})(?![\w.-])"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SIGNING_KEY_ENV = "MACHINA_RECEIPT_KEY_FILE"
_SIGNING_SWITCH_ENV = "MACHINA_RECEIPT_SIGNING"


class ReceiptError(RuntimeError):
    """Receipt emission, storage, or verification failed (fail closed)."""


# ─── Pure redaction / integrity helpers ─────────────────────────────────────


def receipt_limits(extra: Iterable[str] | None = None) -> list[str]:
    """Return the deduplicated mandatory + action-specific disclosure list."""
    limits: list[str] = list(BASE_LIMITS_DISCLOSED)
    for item in extra or ():
        if isinstance(item, str) and item.strip() and item.strip() not in limits:
            limits.append(item.strip())
    return limits


def redact_receipt_text(text: str, *, limit: int = MAX_RECEIPT_TEXT) -> tuple[str, bool]:
    """Redact secrets/emails/control chars and bound length. Returns (text, changed)."""
    if not isinstance(text, str):
        text = str(text)
    cleaned = _CONTROL_RE.sub("", text)
    try:
        redacted = redact_secrets(cleaned).text
    except Exception:
        # Fail closed: never emit unredacted text if the redactor itself fails.
        redacted = "[REDACTION_UNAVAILABLE]"
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)
    changed = redacted != text
    existing_marker = re.search(r"…\(\+\d+ chars omitted\)$", redacted)
    if existing_marker is not None and existing_marker.start() <= limit:
        # Already bounded by a previous redaction pass: keep it idempotent.
        return redacted, changed
    if len(redacted) > limit:
        omitted = len(redacted) - limit
        redacted = redacted[:limit] + f"…(+{omitted} chars omitted)"
        changed = True
    return redacted, changed


def _redact_value(value: Any, *, depth: int = 0) -> tuple[Any, int]:
    """Recursively redact receipt detail. Returns (value, redaction_count)."""
    if depth > 12:
        return "[TRUNCATED_DEPTH]", 1
    if value is None or isinstance(value, bool):
        return value, 0
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            return None, 1
        return value, 0
    if isinstance(value, str):
        text, changed = redact_receipt_text(value)
        return text, (1 if changed else 0)
    if isinstance(value, (list, tuple)):
        out = []
        count = 0
        for item in list(value)[:128]:
            redacted, changed = _redact_value(item, depth=depth + 1)
            out.append(redacted)
            count += changed
        if len(value) > 128:
            count += 1
        return out, count
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        count = 0
        for index, (key, item) in enumerate(value.items()):
            if index >= 128:
                count += 1
                break
            name = str(key)[:120]
            if name in _ALLOWED_KEYS:
                redacted, changed = _redact_value(item, depth=depth + 1)
                clean[name] = redacted
                count += changed
                continue
            if _SENSITIVE_KEY_RE.search(name):
                clean[name] = "[REDACTED]"
                count += 1
                continue
            redacted, changed = _redact_value(item, depth=depth + 1)
            clean[name] = redacted
            count += changed
        return clean, count
    text, changed = redact_receipt_text(str(value))
    return text, (1 if changed else 0)


def redact_receipt_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Redact an arbitrary detail mapping; returns (redacted, redaction_meta)."""
    if not isinstance(payload, dict):
        payload = {"value": payload}
    redacted, count = _redact_value(payload)
    if not isinstance(redacted, dict):
        redacted = {"value": redacted}
    meta = {
        "mode": "redacted",
        "fieldsRedacted": int(count),
        "defaultRedacted": True,
        "note": "Secrets, emails, prompt/body text and overlong strings are replaced with markers before hashing.",
    }
    return redacted, meta


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def compute_payload_hash(payload: dict[str, Any]) -> str:
    return sha256_hex(canonical_json(payload))


def compute_chain_hash(prev_hash: str, payload_hash: str) -> str:
    return sha256_hex(f"{prev_hash}:{payload_hash}")


def validate_provenance(provenance: Any, signature: str) -> tuple[bool, list[str]]:
    """A receipt cannot claim signed-local without a well-formed signature."""
    errors: list[str] = []
    if not isinstance(provenance, dict):
        return False, ["provenance missing"]
    label = provenance.get("label")
    if label not in ("unsigned-local", "signed-local"):
        errors.append("provenance label must be unsigned-local or signed-local")
    if provenance.get("level") != "runtime_bound":
        errors.append("provenance level must be runtime_bound")
    if label == "signed-local":
        if not isinstance(signature, str) or len(signature) < 32:
            errors.append("signed-local receipt is missing its signature")
        if not provenance.get("signerPublicKey") or not provenance.get("signerKeyId"):
            errors.append("signed-local receipt is missing signer identity")
    elif label == "unsigned-local":
        if signature:
            errors.append("unsigned-local receipt must not carry a signature")
        if provenance.get("signerPublicKey"):
            errors.append("unsigned-local receipt must not claim a signer key")
    return not errors, errors


def _verify_signature(public_key_text: str, signature_text: str, message: str) -> bool:
    try:
        public_raw = _b64d(public_key_text)
        signature_raw = _b64d(signature_text)
        if len(public_raw) != 32 or len(signature_raw) != 64:
            return False
        Ed25519PublicKey.from_public_bytes(public_raw).verify(
            signature_raw, message.encode("utf-8")
        )
        return True
    except (InvalidSignature, ValueError, TypeError, KeyError):
        return False


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def verify_receipt_document(
    doc: dict[str, Any],
    *,
    expect_prev: str | None = None,
    expected_seq: int | None = None,
) -> dict[str, Any]:
    """Deterministically verify one exported receipt document (no DB/network)."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return {"valid": False, "errors": ["receipt is not an object"], "label": "", "seq": None}
    payload = doc.get("payload")
    if not isinstance(payload, dict):
        return {"valid": False, "errors": ["payload missing"], "label": "", "seq": None}
    if doc.get("format") != RECEIPT_FORMAT:
        errors.append("unsupported receipt format")
    if payload.get("receiptVersion") != RECEIPT_FORMAT:
        errors.append("payload receiptVersion mismatch")
    seq = doc.get("seq")
    if type(seq) is not int or seq < 1:
        errors.append("seq must be a positive integer")
    elif expected_seq is not None and seq != expected_seq:
        errors.append("receipt sequence gap")
    prev_hash = doc.get("prevHash")
    payload_hash = doc.get("payloadHash")
    chain_hash = doc.get("chainHash")
    if not isinstance(prev_hash, str) or len(prev_hash) != 64:
        errors.append("prevHash must be 64 hex characters")
    if expect_prev is not None and prev_hash != expect_prev:
        errors.append("receipt does not link to the previous chain hash")
    recomputed_payload = compute_payload_hash(payload)
    if payload_hash != recomputed_payload:
        errors.append("payload hash mismatch")
    if not isinstance(prev_hash, str) or not isinstance(payload_hash, str):
        errors.append("missing chain inputs")
    else:
        recomputed_chain = compute_chain_hash(prev_hash, recomputed_payload)
        if chain_hash != recomputed_chain:
            errors.append("chain hash mismatch")
    limits = payload.get("limitsDisclosed")
    if (
        not isinstance(limits, list)
        or not limits
        or not all(isinstance(item, str) and item.strip() for item in limits)
    ):
        errors.append("limitsDisclosed must be a non-empty list of strings")
    if BASE_LIMITS_DISCLOSED[0] not in (limits or []):
        errors.append("mandatory local-receipt limit disclosure is missing")
    redaction = payload.get("redaction")
    if not isinstance(redaction, dict) or redaction.get("mode") not in ("redacted", "none"):
        errors.append("redaction disclosure missing")
    provenance = payload.get("provenance")
    signature = doc.get("signature")
    if not isinstance(signature, str):
        signature = ""
    provenance_ok, provenance_errors = validate_provenance(provenance, signature)
    if not provenance_ok:
        errors.extend(provenance_errors)
    elif provenance.get("label") == "signed-local":
        if not _verify_signature(
            str(provenance.get("signerPublicKey") or ""),
            signature,
            str(chain_hash or ""),
        ):
            errors.append("signature verification failed")
    if doc.get("signatureStatus") not in (None, (provenance or {}).get("label")):
        errors.append("signatureStatus does not match provenance label")
    if doc.get("signerKeyId") and doc.get("signerKeyId") != (provenance or {}).get("signerKeyId"):
        errors.append("signerKeyId mismatch")
    label = str((provenance or {}).get("label") or "")
    return {
        "valid": not errors,
        "errors": errors,
        "label": label,
        "seq": seq if isinstance(seq, int) else None,
        "receiptId": str(payload.get("receiptId") or ""),
        "chainHash": chain_hash if isinstance(chain_hash, str) else "",
    }


def verify_bundle(bundle: dict[str, Any]) -> dict[str, Any]:
    """Verify an exported receipt bundle: chain links, hashes, limits, signatures."""
    errors: list[str] = []
    if not isinstance(bundle, dict) or bundle.get("format") != BUNDLE_FORMAT:
        return {
            "valid": False,
            "checked": 0,
            "signed": 0,
            "unsigned": 0,
            "errors": ["unsupported bundle format"],
        }
    receipts = bundle.get("receipts")
    if not isinstance(receipts, list):
        return {
            "valid": False,
            "checked": 0,
            "signed": 0,
            "unsigned": 0,
            "errors": ["bundle receipts missing"],
        }
    if len(receipts) > MAX_RECEIPTS_PER_VERIFY:
        errors.append("bundle exceeds verification bound")
        receipts = receipts[:MAX_RECEIPTS_PER_VERIFY]
    start = bundle.get("chainStart") if isinstance(bundle.get("chainStart"), dict) else {}
    expect_prev = start.get("prevHash") if isinstance(start.get("prevHash"), str) else None
    first_seq = start.get("seq") if type(start.get("seq")) is int else None
    signed = 0
    unsigned = 0
    checked = 0
    last_chain = None
    last_seq = None
    for index, doc in enumerate(receipts):
        expected_seq = (first_seq + index) if first_seq is not None else None
        result = verify_receipt_document(
            doc if isinstance(doc, dict) else {},
            expect_prev=expect_prev,
            expected_seq=expected_seq,
        )
        checked += 1
        if result["valid"]:
            if result["label"] == "signed-local":
                signed += 1
            else:
                unsigned += 1
        else:
            for error in result["errors"]:
                errors.append(f"receipt[{index}]: {error}")
        expect_prev = result["chainHash"] or None
        last_chain = result["chainHash"] or None
        last_seq = result["seq"]
    if receipts and start.get("seq") is None:
        # A bundle without an explicit chainStart may begin anywhere in the
        # chain; internal links are still verified, and head must match.
        pass
    if not receipts and start.get("prevHash") not in (None, GENESIS_HASH):
        errors.append("empty bundle has a non-genesis chain start")
    head = bundle.get("head")
    if isinstance(head, dict) and receipts:
        if head.get("seq") != last_seq or head.get("chainHash") != last_chain:
            errors.append("bundle head does not match the final receipt")
    return {
        "valid": not errors,
        "checked": checked,
        "signed": signed,
        "unsigned": unsigned,
        "errors": errors,
        "head": {"seq": last_seq, "chainHash": last_chain} if receipts else head,
    }


# ─── Local Ed25519 signer (0600, optional) ──────────────────────────────────


def _home() -> Path:
    override = os.environ.get("MACHINA_HOME", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".machina"


def signing_key_path() -> Path:
    override = os.environ.get(_SIGNING_KEY_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    return _home() / "keys" / "resident-receipt-signing.key"


def signing_enabled() -> bool:
    raw = os.environ.get(_SIGNING_SWITCH_ENV, "").strip().lower()
    return raw not in ("0", "false", "off", "no", "disabled")


def _atomic_write_0600(path: Path, data: bytes) -> None:
    platform_support.write_atomic_bytes(path, data, mode=0o600, create_parents=True)


def _load_or_create_signing_key() -> tuple[Ed25519PrivateKey, str, str] | None:
    """Return (private key, public b64, keyId) or None when unavailable."""
    if not signing_enabled():
        return None
    try:
        path = signing_key_path()
        raw: bytes | None = None
        if path.exists() or platform_support.is_link_like(path):
            if platform_support.is_link_like(path):
                return None
            try:
                content = platform_support.read_checked_bytes(path, 0o600, max_bytes=4096)
            except (OSError, PermissionError):
                return None
            try:
                parsed = json.loads(content.decode("utf-8"))
                raw = _b64d(str(parsed.get("privateKey") or ""))
            except Exception:
                return None
        else:
            raw = os.urandom(32)
            private = Ed25519PrivateKey.from_private_bytes(raw)
            public_raw = private.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
            key_id = sha256_hex(public_raw)[:16]
            payload = json.dumps(
                {
                    "version": 1,
                    "alg": "Ed25519",
                    "keyId": key_id,
                    "privateKey": _b64e(raw),
                    "createdAt": datetime.now(UTC).isoformat(),
                },
                sort_keys=True,
            ).encode("utf-8")
            _atomic_write_0600(path, payload)
        if raw is None or len(raw) != 32:
            return None
        private = Ed25519PrivateKey.from_private_bytes(raw)
        public_raw = private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return private, _b64e(public_raw), sha256_hex(public_raw)[:16]
    except Exception:
        return None


def _sign_chain_hash(
    chain_hash: str, signer: tuple[Ed25519PrivateKey, str, str] | None
) -> tuple[str, str, str]:
    if signer is None:
        return "", "", ""
    private, public_text, key_id = signer
    try:
        signature = private.sign(chain_hash.encode("utf-8"))
        return _b64e(signature), public_text, key_id
    except Exception:
        return "", "", ""


# ─── DB access helpers ──────────────────────────────────────────────────────


def _database() -> Any:
    from machina.db.connection import db

    return db


def _row_to_document(row: Any) -> dict[str, Any]:
    item = dict(row)
    payload = item.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    return {
        "format": RECEIPT_FORMAT,
        "seq": int(item["seq"]),
        "prevHash": item["prev_hash"],
        "payloadHash": item["payload_hash"],
        "chainHash": item["chain_hash"],
        "signature": item.get("signature") or "",
        "signatureStatus": item.get("signature_status") or "",
        "signerKeyId": item.get("signer_key_id") or "",
        "payload": payload if isinstance(payload, dict) else {},
    }


def receipt_id_of(document: dict[str, Any]) -> str:
    return str((document.get("payload") or {}).get("receiptId") or "")


def receipt_summary(document: dict[str, Any]) -> dict[str, Any]:
    """Small wire view for local/mobile receipt lists (already redacted)."""
    payload = document.get("payload") or {}
    return {
        "receiptId": payload.get("receiptId"),
        "seq": document.get("seq"),
        "createdAt": payload.get("createdAt"),
        "kind": payload.get("kind"),
        "action": payload.get("action"),
        "outcome": payload.get("outcome"),
        "grantId": payload.get("grantId"),
        "approval": payload.get("approval"),
        "budget": payload.get("budget"),
        "artifact": payload.get("artifact"),
        "provenance": payload.get("provenance"),
        "chainHash": document.get("chainHash"),
        "prevHash": document.get("prevHash"),
        "signatureStatus": document.get("signatureStatus"),
    }


async def emit(
    kind: str,
    action: str,
    *,
    subject: str = "",
    session_id: str | None = None,
    grant_id: str | None = None,
    approval_id: str | None = None,
    approval_digest: str = "",
    budget_snapshot: dict[str, Any] | None = None,
    action_detail: dict[str, Any] | None = None,
    artifact_hash: str = "",
    artifact_size: int = 0,
    outcome: str = "",
    payload: dict[str, Any] | None = None,
    limits_disclosed: Iterable[str] | None = None,
    provenance: dict[str, Any] | None = None,
    profile_key: str = DEFAULT_PROFILE_KEY,
    source_ref: str = "",
    connection: Any = None,
    sign: bool = True,
    vault: Any = None,
) -> dict[str, Any]:
    """Append one redacted receipt to the durable chain and return its document.

    Fails closed (``ReceiptError``) when the database is unavailable or the
    append cannot be committed: callers must not perform a gated action whose
    receipt could not be recorded.
    """
    clean_kind = str(kind or "").strip().lower()
    if clean_kind not in RECEIPT_KINDS:
        clean_kind = "action"
    clean_action = re.sub(r"[^A-Za-z0-9_.:\-]", "_", str(action or "").strip())[:120] or "action"
    conn = connection if connection is not None else _database()
    try:
        if conn is None or not getattr(conn, "connected", True):
            raise ReceiptError("receipt store is unavailable")
        signer = _load_or_create_signing_key() if sign else None
        label = "signed-local" if signer is not None else "unsigned-local"
        surface = str((provenance or {}).get("surface") or "resident")
        level = "runtime_bound"
        prov: dict[str, Any] = {
            "label": label,
            "level": level,
            "producer": "machina-resident",
            "surface": surface[:80],
            "signatureStatus": label,
        }
        if signer is not None:
            prov["signerKeyId"] = signer[2]
            prov["signerPublicKey"] = signer[1]
        if not sign:
            prov["signingNote"] = "signing disabled by caller"
        elif signer is None:
            prov["signingNote"] = "local signing key unavailable; recorded unsigned-local"
        if provenance:
            for key, value in provenance.items():
                if key in ("surface", "extra") and isinstance(value, (str, dict, list)):
                    if key == "extra" and isinstance(value, dict):
                        prov["extra"] = value
                    elif key == "surface":
                        prov["surface"] = str(value)[:80]
        if budget_snapshot is None:
            try:
                from machina.resident import budgets

                budget_snapshot = await budgets.snapshot_or_unavailable(connection=conn)
            except Exception:
                budget_snapshot = {"available": False, "reason": "budget snapshot unavailable"}
        redacted_detail, detail_meta = redact_receipt_payload(action_detail or {})
        redacted_payload, payload_meta = redact_receipt_payload(payload or {})
        subject_text, _subject_changed = redact_receipt_text(str(subject or ""), limit=400)
        clean_outcome = re.sub(r"[^A-Za-z0-9_.:\- ]", "_", str(outcome or ""))[:120]
        receipt_uuid = uuid.uuid4()
        created_at_dt = datetime.now(UTC)
        created_at = created_at_dt.isoformat()
        doc_payload: dict[str, Any] = {
            "receiptVersion": RECEIPT_FORMAT,
            "receiptId": str(receipt_uuid),
            "profile": profile_key,
            "createdAt": created_at,
            "kind": clean_kind,
            "action": clean_action,
            "subject": subject_text,
            "sessionId": str(session_id) if session_id else None,
            "grantId": str(grant_id) if grant_id else None,
            "approval": {
                "id": str(approval_id) if approval_id else "",
                "digest": str(approval_digest or ""),
                "claimed": bool(approval_id),
            },
            "budget": budget_snapshot if isinstance(budget_snapshot, dict) else {},
            "actionDetail": redacted_detail,
            "artifact": {
                "sha256": str(artifact_hash or ""),
                "size": max(0, int(artifact_size or 0)),
            },
            "outcome": clean_outcome,
            "limitsDisclosed": receipt_limits(limits_disclosed),
            "redaction": {
                **detail_meta,
                "fieldsRedacted": int(detail_meta.get("fieldsRedacted", 0))
                + int(payload_meta.get("fieldsRedacted", 0)),
            },
            "provenance": prov,
            "payload": redacted_payload,
        }
        payload_hash = compute_payload_hash(doc_payload)

        async def _append(
            acquired: Any,
        ) -> tuple[int, str, str, str, str, str, str, dict[str, Any]]:
            async with acquired.transaction():
                await acquired.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('machina.resident.receipts'))"
                )
                last = await acquired.fetchrow(
                    "SELECT seq, chain_hash FROM resident_receipts "
                    "WHERE profile_key=$1 ORDER BY seq DESC LIMIT 1",
                    profile_key,
                )
                seq_value = int(last["seq"]) + 1 if last is not None else 1
                prev_value = str(last["chain_hash"]) if last is not None else GENESIS_HASH
                chain_value = compute_chain_hash(prev_value, payload_hash)
                sig_value, _pub, key_id_value = _sign_chain_hash(chain_value, signer)
                provenance_value = doc_payload["provenance"]
                current_payload_hash = payload_hash
                # A signing failure after choosing signed-local must downgrade
                # honestly before persisting: rebuild as unsigned-local.
                if signer is not None and not sig_value:
                    provenance_value = {
                        "label": "unsigned-local",
                        "level": level,
                        "producer": "machina-resident",
                        "surface": prov["surface"],
                        "signatureStatus": "unsigned-local",
                        "signingNote": "signing failed; recorded unsigned-local",
                    }
                    doc_payload["provenance"] = provenance_value
                    current_payload_hash = compute_payload_hash(doc_payload)
                    chain_value = compute_chain_hash(prev_value, current_payload_hash)
                    sig_value = ""
                    key_id_value = ""
                    status_value = "unsigned-local"
                else:
                    status_value = label
                await acquired.execute(
                    """INSERT INTO resident_receipts
                       (id, profile_key, seq, created_at, kind, action, subject, session_id,
                        grant_id, approval_id, approval_digest, budget_snapshot, action_detail,
                        artifact_hash, artifact_size, outcome, limits_disclosed, redaction,
                        provenance, payload, payload_hash, prev_hash, chain_hash, signature,
                        signature_status, signer_key_id, source_ref)
                       VALUES ($1,$2,$3,$4::timestamptz,$5,$6,$7,$8::uuid,$9::uuid,$10,$11,
                               $12::jsonb,$13::jsonb,$14,$15,$16,$17::jsonb,$18::jsonb,
                               $19::jsonb,$20::jsonb,$21,$22,$23,$24,$25,$26,$27)""",
                    receipt_uuid,
                    profile_key,
                    seq_value,
                    created_at_dt,
                    clean_kind,
                    clean_action,
                    subject_text,
                    _uuid_or_none(session_id),
                    _uuid_or_none(grant_id),
                    str(approval_id) if approval_id else None,
                    str(approval_digest or ""),
                    json.dumps(doc_payload["budget"], default=str),
                    json.dumps(redacted_detail, default=str),
                    str(artifact_hash or ""),
                    max(0, int(artifact_size or 0)),
                    clean_outcome,
                    json.dumps(doc_payload["limitsDisclosed"], ensure_ascii=False),
                    json.dumps(doc_payload["redaction"], ensure_ascii=False),
                    json.dumps(provenance_value, ensure_ascii=False),
                    json.dumps(doc_payload, ensure_ascii=False, default=str),
                    current_payload_hash,
                    prev_value,
                    chain_value,
                    sig_value,
                    status_value,
                    key_id_value if status_value == "signed-local" else "",
                    str(source_ref or "")[:200],
                )
                return (
                    seq_value,
                    prev_value,
                    current_payload_hash,
                    chain_value,
                    sig_value,
                    status_value,
                    key_id_value if status_value == "signed-local" else "",
                    doc_payload,
                )

        if hasattr(conn, "acquire"):
            async with conn.acquire() as acquired:
                (
                    seq,
                    prev_hash,
                    payload_hash,
                    chain_hash,
                    signature,
                    signature_status,
                    signer_key_id,
                    doc_payload,
                ) = await _append(acquired)
        elif hasattr(conn, "transaction"):
            (
                seq,
                prev_hash,
                payload_hash,
                chain_hash,
                signature,
                signature_status,
                signer_key_id,
                doc_payload,
            ) = await _append(conn)
        else:
            raise ReceiptError("receipt store connection is unavailable")
        document = {
            "format": RECEIPT_FORMAT,
            "seq": seq,
            "prevHash": prev_hash,
            "payloadHash": payload_hash,
            "chainHash": chain_hash,
            "signature": signature if signature_status == "signed-local" else "",
            "signatureStatus": signature_status,
            "signerKeyId": signer_key_id if signature_status == "signed-local" else "",
            "payload": doc_payload,
        }
    except ReceiptError:
        raise
    except Exception as error:
        raise ReceiptError(f"receipt emission failed: {type(error).__name__}") from error
    # Mirror the redacted receipt into the encrypted local vault when a ready
    # vault (or an explicitly supplied vault handle) is present. The durable
    # chain above is the source of truth; callers that gate private data check
    # vault readiness before acting.
    try:
        from machina.resident import vault as vault_module

        handle = vault if isinstance(vault, vault_module.Vault) else vault_module.Vault()
        if handle is not None and handle.state() == "ready":
            handle.put(
                "receipt",
                f"receipt:{clean_kind}:{clean_action}:{seq}",
                {"document": document, "summary": receipt_summary(document)},
                provenance={
                    "source": "resident_receipts",
                    "seq": seq,
                    "kind": clean_kind,
                    "action": clean_action,
                },
                redaction={"mode": "redacted"},
                tags=["receipt", clean_kind],
            )
    except Exception:
        pass
    return document


def _uuid_or_none(value: Any) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        return None


async def list_receipts(
    *,
    profile_key: str = DEFAULT_PROFILE_KEY,
    kind: str | None = None,
    action: str | None = None,
    limit: int = 100,
    after_seq: int = 0,
    connection: Any = None,
    summaries: bool = False,
) -> list[dict[str, Any]]:
    """Return newest receipts first (bounded), already redacted."""
    conn = connection if connection is not None else _database()
    limit = max(1, min(int(limit), 500))
    clauses = ["profile_key=$1", "seq > $2"]
    args: list[Any] = [profile_key, max(0, int(after_seq))]
    if kind:
        args.append(str(kind))
        clauses.append(f"kind=${len(args)}")
    if action:
        args.append(str(action))
        clauses.append(f"action=${len(args)}")
    args.append(limit)
    rows = await conn.fetch(
        "SELECT seq, prev_hash, payload_hash, chain_hash, signature, signature_status, "
        "signer_key_id, payload FROM resident_receipts WHERE "
        + " AND ".join(clauses)
        + f" ORDER BY seq DESC LIMIT ${len(args)}",
        *args,
    )
    documents = [_row_to_document(row) for row in rows]
    if summaries:
        return [receipt_summary(doc) for doc in documents]
    return documents


async def count_receipts(*, profile_key: str = DEFAULT_PROFILE_KEY, connection: Any = None) -> int:
    conn = connection if connection is not None else _database()
    return int(
        await conn.fetchval(
            "SELECT count(*) FROM resident_receipts WHERE profile_key=$1", profile_key
        )
        or 0
    )


async def verify_stored_chain(
    *, profile_key: str = DEFAULT_PROFILE_KEY, connection: Any = None
) -> dict[str, Any]:
    """Verify the durable chain end to end (links, hashes, limits, signatures)."""
    conn = connection if connection is not None else _database()
    rows = await conn.fetch(
        "SELECT seq, prev_hash, payload_hash, chain_hash, signature, signature_status, "
        "signer_key_id, payload FROM resident_receipts WHERE profile_key=$1 "
        "ORDER BY seq ASC LIMIT $2",
        profile_key,
        MAX_RECEIPTS_PER_VERIFY,
    )
    documents = [_row_to_document(row) for row in rows]
    errors: list[str] = []
    expect_prev = GENESIS_HASH
    expect_seq = 1
    for index, doc in enumerate(documents):
        result = verify_receipt_document(doc, expect_prev=expect_prev, expected_seq=expect_seq)
        if not result["valid"]:
            errors.extend(f"receipt[{index}]: {error}" for error in result["errors"])
        expect_prev = result["chainHash"] or ""
        expect_seq += 1
    head = (
        {"seq": documents[-1]["seq"], "chainHash": documents[-1]["chainHash"]}
        if documents
        else {"seq": 0, "chainHash": GENESIS_HASH}
    )
    return {
        "valid": not errors,
        "checked": len(documents),
        "errors": errors[:50],
        "head": head,
        "profile": profile_key,
    }


async def export_bundle(
    *,
    profile_key: str = DEFAULT_PROFILE_KEY,
    limit: int | None = None,
    connection: Any = None,
) -> dict[str, Any]:
    """Export an independently verifiable bundle of receipts (redacted)."""
    conn = connection if connection is not None else _database()
    bounded = None if limit is None else max(1, min(int(limit), 10_000))
    if bounded is None:
        rows = await conn.fetch(
            "SELECT seq, prev_hash, payload_hash, chain_hash, signature, signature_status, "
            "signer_key_id, payload FROM resident_receipts WHERE profile_key=$1 "
            "ORDER BY seq ASC LIMIT $2",
            profile_key,
            MAX_RECEIPTS_PER_VERIFY,
        )
    else:
        rows = await conn.fetch(
            """SELECT seq, prev_hash, payload_hash, chain_hash, signature, signature_status,
                      signer_key_id, payload FROM (
                   SELECT * FROM resident_receipts WHERE profile_key=$1
                   ORDER BY seq DESC LIMIT $2
               ) tail ORDER BY seq ASC""",
            profile_key,
            bounded,
        )
    documents = [_row_to_document(row) for row in rows]
    chain_start = (
        {"seq": documents[0]["seq"], "prevHash": documents[0]["prevHash"]}
        if documents
        else {"seq": 1, "prevHash": GENESIS_HASH}
    )
    head = (
        {"seq": documents[-1]["seq"], "chainHash": documents[-1]["chainHash"]}
        if documents
        else {"seq": 0, "chainHash": GENESIS_HASH}
    )
    bundle = {
        "format": BUNDLE_FORMAT,
        "version": EXPORT_FORMAT_VERSION,
        "exportedAt": datetime.now(UTC).isoformat(),
        "profile": profile_key,
        "chainStart": chain_start,
        "head": head,
        "count": len(documents),
        "receipts": documents,
    }
    verification = verify_bundle(bundle)
    bundle["verifiedAtExport"] = {
        "valid": verification["valid"],
        "checked": verification["checked"],
        "signed": verification["signed"],
        "unsigned": verification["unsigned"],
    }
    if not verification["valid"]:
        raise ReceiptError(
            "stored receipt chain failed verification: " + "; ".join(verification["errors"][:3])
        )
    return bundle


def export_bundle_to_file(bundle: dict[str, Any], path: Path) -> dict[str, Any]:
    target = Path(path).expanduser()
    data = json.dumps(bundle, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        platform_support.write_atomic_bytes(target, data, mode=0o600, create_parents=True)
    except PermissionError:
        raise ReceiptError("refusing to overwrite a symlink receipt export") from None
    except OSError as error:
        raise ReceiptError(f"receipt export could not be written: {error}") from None
    verification = verify_bundle(bundle)
    return {
        "path": str(target),
        "count": bundle.get("count", len(bundle.get("receipts") or [])),
        "valid": verification["valid"],
    }


def verify_bundle_file(path: Path) -> dict[str, Any]:
    target = Path(path).expanduser()
    try:
        raw = target.read_text(encoding="utf-8")
        bundle = json.loads(raw)
    except (OSError, ValueError) as error:
        return {
            "valid": False,
            "checked": 0,
            "signed": 0,
            "unsigned": 0,
            "errors": [f"bundle could not be read: {type(error).__name__}"],
        }
    return verify_bundle(bundle)
