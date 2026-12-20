"""Shared service facade used by CLI, gateway RPC, MCP tools, and UI."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from machina.receipts import store
from machina.receipts.bundle import export_bundle, load_bundle
from machina.receipts.capture import finalize_turn_capture
from machina.receipts.signing import machina_home, unsigned_receipt_hash
from machina.receipts.verify import verify_bundle


class ReceiptServiceError(ValueError):
    """User-facing receipt operation error (missing turn/receipt, bad params)."""


def _uuid(value: Any, label: str = "session") -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value).strip())
    except (TypeError, ValueError, AttributeError) as error:
        raise ReceiptServiceError(f"invalid {label} id") from error


def summarize_capture(capture: dict[str, Any]) -> dict[str, Any]:
    """Bounded receipt summary for lists and Evidence UI (no raw receipt body)."""
    receipt = capture.get("receipt") if isinstance(capture.get("receipt"), dict) else {}
    workspace = receipt.get("workspace") if isinstance(receipt.get("workspace"), dict) else {}
    task = receipt.get("task") if isinstance(receipt.get("task"), dict) else {}
    authority = receipt.get("authority") if isinstance(receipt.get("authority"), dict) else {}
    usage = receipt.get("usage") if isinstance(receipt.get("usage"), dict) else {}
    cost = usage.get("cost") if isinstance(usage.get("cost"), dict) else {}
    checks = receipt.get("checks") if isinstance(receipt.get("checks"), list) else []
    disclosures = receipt.get("disclosures") if isinstance(receipt.get("disclosures"), dict) else {}
    return {
        "turnId": capture.get("turn_id"),
        "sessionId": capture.get("session_id"),
        "status": capture.get("status"),
        "outcome": capture.get("outcome") or task.get("outcome") or "",
        "provenanceLevel": capture.get("provenance_level") or receipt.get("provenance_level") or "",
        "receiptVersion": capture.get("receipt_version") or receipt.get("receipt_version") or "",
        "receiptId": receipt.get("receipt_id") or "",
        "receiptHash": capture.get("receipt_hash") or "",
        "finalizedAt": capture.get("finalized_at"),
        "startedAt": capture.get("started_at"),
        "filesCount": len(workspace.get("files") or []),
        "coverageGaps": len(workspace.get("coverage_gaps") or capture.get("coverage_gaps") or []),
        "checks": {
            "total": len(checks),
            "passed": sum(1 for c in checks if isinstance(c, dict) and c.get("result") == "pass"),
            "finalDiff": sum(
                1 for c in checks if isinstance(c, dict) and c.get("on_final_diff") is True
            ),
        },
        "approvals": len(authority.get("approvals") or []),
        "usage": {
            "requests": usage.get("requests", 0),
            "usageBasis": usage.get("usage_basis", "missing"),
            "costKnown": bool(cost.get("known")),
            "costUsd": cost.get("usd"),
        },
        "disclosures": {
            "complete": bool(disclosures.get("complete")),
            "flags": list(disclosures.get("flags") or []),
        },
        "hasReceipt": bool(receipt),
        "limitsDisclosed": len(
            capture.get("limits_disclosed") or receipt.get("limits_disclosed") or []
        ),
    }


async def _ensure_final_capture(session_id: str, turn_id: str | None) -> dict[str, Any]:
    sid = _uuid(session_id)
    if turn_id:
        capture = await store.get_capture(sid, turn_id)
        if capture is None:
            raise ReceiptServiceError("no receipt capture exists for that turn")
        if capture.get("status") != "final" or not capture.get("receipt"):
            capture = await finalize_turn_capture(
                sid,
                str(turn_id),
                boundary="receipt.export",
                surface="cli",
                reconstructed=True,
                outcome="unknown",
            )
            if capture is None:
                raise ReceiptServiceError("could not finalize receipt capture for that turn")
        return capture
    latest = await store.latest_receipt(sid)
    if latest is None:
        raise ReceiptServiceError("no turn receipts exist for that session")
    if latest.get("status") != "final" or not latest.get("receipt"):
        latest = await finalize_turn_capture(
            sid,
            str(latest.get("turn_id") or ""),
            boundary="receipt.export",
            surface="cli",
            reconstructed=True,
            outcome="unknown",
        )
        if latest is None:
            raise ReceiptServiceError("could not finalize the latest receipt for that session")
    return latest


def _evidence_files(capture: dict[str, Any]) -> dict[str, str]:
    receipt = capture.get("receipt") or {}
    workspace = receipt.get("workspace") or {}
    snapshot = workspace.get("snapshot") if isinstance(workspace.get("snapshot"), dict) else None
    files = workspace.get("files") or []
    manifest = {
        "files": [
            {
                "path": item.get("path"),
                "change": item.get("change"),
                "before_sha256": item.get("before_sha256"),
                "after_sha256": item.get("after_sha256"),
                "binary": bool(item.get("binary")),
                "size_after": item.get("size_after", 0),
            }
            for item in files
            if isinstance(item, dict)
        ],
        "note": "Opt-in evidence summary; raw diff content is never included by default.",
    }
    evidence = {"evidence/manifest.json": json.dumps(manifest, indent=2, sort_keys=True) + "\n"}
    if snapshot and snapshot.get("snapshot_id"):
        # Optional redacted diff text from the durable per-turn snapshot store.
        try:
            from machina.workspace import snapshots

            workspace_root = Path(str(capture.get("workspace_root") or ".")).expanduser().resolve()
            found = snapshots.snapshot_by_id(str(snapshot["snapshot_id"]), workspace=workspace_root)
            if found is not None:
                payload, _manifest = found
                diff_text = snapshots.diff_snapshot(payload, max_chars=120_000)
                if diff_text:
                    from machina.receipts.canonical import redact_text

                    evidence["evidence/diff.patch"] = redact_text(diff_text, limit=200_000)
        except Exception:
            pass
    return evidence


async def export_turn_receipt(
    *,
    session_id: str,
    turn_id: str | None = None,
    out_dir: str | Path | None = None,
    signer: str = "local",
    include_evidence: bool = False,
    key: Any | None = None,
    key_path: Path | None = None,
    sign: bool = True,
) -> dict[str, Any]:
    """Finalize (if needed), sign, and export a bundle for one turn/session."""
    capture = await _ensure_final_capture(str(session_id), str(turn_id) if turn_id else None)
    receipt = capture.get("receipt") if isinstance(capture.get("receipt"), dict) else None
    if not receipt:
        raise ReceiptServiceError("stored receipt payload is missing or unreadable")
    target = (
        Path(out_dir).expanduser()
        if out_dir
        else machina_home() / "receipts" / str(receipt.get("receipt_id") or "receipt")
    )
    evidence = _evidence_files(capture) if include_evidence else None
    extra_limits = None
    if include_evidence:
        extra_limits = [
            "Opt-in evidence attachments were included in this bundle; redaction is best-effort and raw diff text may contain sensitive repository content."
        ]
    summary = export_bundle(
        receipt,
        target,
        sign=sign,
        signer=signer,
        key=key,
        key_path=key_path,
        include_evidence=include_evidence,
        evidence_files=evidence,
        extra_limits=extra_limits,
    )
    summary["receipt"] = receipt
    summary["sessionId"] = capture.get("session_id")
    summary["turnId"] = capture.get("turn_id")
    return summary


async def receipt_status(
    *, session_id: str | None = None, turn_id: str | None = None, limit: int = 20
) -> dict[str, Any]:
    """List receipt capture rows with bounded summaries."""
    if session_id:
        sid = _uuid(session_id)
        if turn_id:
            capture = await store.get_capture(sid, str(turn_id))
            rows = [summarize_capture(capture)] if capture else []
        else:
            captures = await store.list_receipts(sid, limit=limit)
            rows = [summarize_capture(item) for item in captures]
    else:
        if turn_id:
            raise ReceiptServiceError("turn_id requires session_id")
        captures = await store.list_receipts(None, limit=limit)
        rows = [summarize_capture(item) for item in captures]
    return {
        "receipts": rows,
        "count": len(rows),
        "database": "connected" if store.db_available() else "unavailable",
    }


async def get_turn_receipt_document(
    *, session_id: str, turn_id: str | None = None
) -> dict[str, Any]:
    """Return the stored receipt document + summary for one turn/session."""
    capture = await _ensure_final_capture(str(session_id), str(turn_id) if turn_id else None)
    receipt = capture.get("receipt") if isinstance(capture.get("receipt"), dict) else {}
    return {
        "sessionId": capture.get("session_id"),
        "turnId": capture.get("turn_id"),
        "status": capture.get("status"),
        "receipt": receipt,
        "summary": summarize_capture(capture),
        "receiptHash": unsigned_receipt_hash(receipt) if receipt else "",
        "limitsDisclosed": capture.get("limits_disclosed") or [],
    }


def verify_receipt_path(
    bundle_path: str | Path,
    *,
    policy_path: str | Path | None = None,
    policy_ref: str | None = None,
    repo_policy_path: str | None = None,
    repo: str | Path = ".",
    reexecute: bool = False,
    reexecute_timeout: int | None = None,
    policy: dict[str, Any] | None = None,
    policy_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Verify a bundle path with policy loaded from file/base-ref/default."""
    kwargs: dict[str, Any] = {
        "repo": repo,
        "reexecute": reexecute,
        "policy_path": str(policy_path) if policy_path else None,
        "policy_ref": policy_ref,
        "repo_policy_path": repo_policy_path,
        "policy": policy,
        "policy_source": policy_source,
    }
    if reexecute_timeout is not None:
        kwargs["reexecute_timeout"] = reexecute_timeout
    return verify_bundle(bundle_path, **kwargs)


def read_receipt_file(path: str | Path) -> dict[str, Any]:
    """Load a receipt JSON file or bundle directory (strict parsing)."""
    return load_bundle(path).receipt


def bundle_receipt_json(path: str | Path) -> str:
    from machina.receipts.canonical import pretty_json

    return pretty_json(read_receipt_file(path))


__all__ = [
    "ReceiptServiceError",
    "bundle_receipt_json",
    "export_turn_receipt",
    "get_turn_receipt_document",
    "read_receipt_file",
    "receipt_status",
    "summarize_capture",
    "verify_receipt_path",
]
