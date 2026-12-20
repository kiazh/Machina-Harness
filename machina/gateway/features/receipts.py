"""Work Receipt RPCs: receipt.get, receipt.export, receipt.verify."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from machina.gateway.errors import INVALID_PARAMS, NOT_FOUND, RpcError
from machina.gateway.features._common import _bool, _require_local_transport, _str

_SIGNERS = ("local", "sigstore", "none")


async def _workspace_for(gw: Any, params: dict[str, Any]) -> Path:
    from machina.core.execution_context import configured_workspace

    session_id = params.get("sessionId")
    if isinstance(session_id, str) and session_id.strip():
        try:
            from machina.gateway.features.desktop_workspace import WORKSPACE_STATE_KEY

            session = await gw.get_session({"sessionId": session_id.strip()})
            pinned = session.state.get(WORKSPACE_STATE_KEY)
            if isinstance(pinned, str) and pinned.strip():
                root = Path(pinned).expanduser()
                if root.is_absolute() and root.is_dir():
                    return root.resolve()
        except Exception:
            pass
    return configured_workspace()


async def _turn_from_snapshot(params: dict[str, Any], workspace: Path) -> str:
    snapshot_id = _str(params, "snapshotId", required=False, max_len=64)
    if not snapshot_id:
        return ""
    from machina.workspace import snapshots

    try:
        found = snapshots.snapshot_by_id(snapshot_id, workspace=workspace)
    except Exception:
        found = None
    if found is None:
        raise RpcError(NOT_FOUND, "snapshot not found for this workspace")
    payload, _manifest = found
    turn_id = str(payload.get("turn_id") or "")
    if not turn_id:
        raise RpcError(NOT_FOUND, "snapshot has no Work Receipt binding")
    return turn_id


async def receipt_get(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Return the stored Work Receipt for a turn/snapshot (or latest in session)."""
    gw.require_db()
    session = await gw.get_session(params)
    workspace = await _workspace_for(gw, params)
    turn_id = _str(params, "turnId", required=False, max_len=128)
    if not turn_id:
        turn_id = await _turn_from_snapshot(params, workspace)
    from machina.receipts import service

    try:
        document = await service.get_turn_receipt_document(
            session_id=str(session.id), turn_id=turn_id or None
        )
        document["available"] = True
        return document
    except service.ReceiptServiceError as error:
        from machina.gateway.errors import RpcError as _RpcError

        message = str(error)
        if "no turn receipts exist" in message or "no receipt capture" in message:
            if turn_id:
                # A snapshot with no finalized receipt yet is a normal empty
                # Evidence state; surface it instead of failing the UI.
                return {
                    "sessionId": str(session.id),
                    "turnId": turn_id,
                    "status": "missing",
                    "receipt": {},
                    "summary": None,
                    "receiptHash": "",
                    "limitsDisclosed": [],
                    "available": False,
                }
            return {
                "sessionId": str(session.id),
                "turnId": "",
                "status": "missing",
                "receipt": {},
                "summary": None,
                "receiptHash": "",
                "limitsDisclosed": [],
                "available": False,
            }
        raise _RpcError(NOT_FOUND, message) from None


async def receipt_export(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Export a signed receipt bundle (receipt.json, HTML, attestations, manifest)."""
    _require_local_transport(gw, "receipt.export")
    gw.require_db()
    session = await gw.get_session(params)
    workspace = await _workspace_for(gw, params)
    turn_id = _str(params, "turnId", required=False, max_len=128)
    if not turn_id:
        turn_id = await _turn_from_snapshot(params, workspace)
    signer = _str(params, "signer", required=False, max_len=16) or "local"
    if signer not in _SIGNERS:
        raise RpcError(INVALID_PARAMS, "signer must be local, sigstore, or none")
    include_evidence = _bool(params, "includeEvidence", default=False)
    out_dir = _str(params, "outDir", required=False, max_len=1024)
    target: Path | None = None
    if out_dir:
        target = Path(out_dir).expanduser()
        if not target.is_absolute():
            target = workspace / target
    from machina.receipts import service

    try:
        summary = await service.export_turn_receipt(
            session_id=str(session.id),
            turn_id=turn_id or None,
            out_dir=target,
            signer=signer,
            include_evidence=include_evidence,
        )
    except Exception as error:
        raise RpcError(INVALID_PARAMS, str(error)[:400]) from None
    return {
        "outDir": summary.get("outDir"),
        "receiptId": summary.get("receiptId"),
        "receiptHash": summary.get("receiptHash"),
        "files": summary.get("files") or [],
        "bytes": summary.get("bytes", 0),
        "signatureLabels": summary.get("signatureLabels") or [],
        "sessionId": str(session.id),
        "turnId": summary.get("turnId") or turn_id or "",
    }


async def receipt_verify(gw: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Verify a bundle locally (deterministic; optional clean-copy re-execution)."""
    _require_local_transport(gw, "receipt.verify")
    gw.require_db()
    workspace = await _workspace_for(gw, params)
    bundle = _str(params, "bundlePath", required=False, max_len=2048)
    session_id = params.get("sessionId")
    if not bundle:
        if not (isinstance(session_id, str) and session_id.strip()):
            raise RpcError(INVALID_PARAMS, "bundlePath is required")
        turn_id = _str(params, "turnId", required=False, max_len=128)
        if not turn_id:
            turn_id = await _turn_from_snapshot(params, workspace)
        export = await receipt_export(
            gw,
            {
                **params,
                "signer": _str(params, "signer", required=False, max_len=16) or "local",
                "includeEvidence": False,
            },
        )
        bundle = str(export.get("outDir") or "")
        if not bundle:
            raise RpcError(INVALID_PARAMS, "could not export a bundle to verify")
    bundle_path = Path(bundle).expanduser()
    if not bundle_path.is_absolute():
        bundle_path = workspace / bundle_path
    policy_path = _str(params, "policyPath", required=False, max_len=2048)
    policy_ref = _str(params, "policyRef", required=False, max_len=256)
    repo = _str(params, "repo", required=False, max_len=2048) or str(workspace)
    repo_path = Path(repo).expanduser()
    if not repo_path.is_absolute():
        repo_path = workspace / repo_path
    resolved_policy: str | None = None
    if policy_path:
        candidate = Path(policy_path).expanduser()
        resolved_policy = str(candidate if candidate.is_absolute() else repo_path / candidate)
    reexecute = _bool(params, "reexecute", default=False)
    from machina.receipts import service

    try:
        result = service.verify_receipt_path(
            bundle_path,
            policy_path=resolved_policy if not policy_ref else None,
            policy_ref=policy_ref or None,
            repo_policy_path=policy_path if policy_ref else None,
            repo=repo_path,
            reexecute=reexecute,
        )
    except Exception as error:
        raise RpcError(INVALID_PARAMS, str(error)[:400]) from None
    return {**result, "bundlePath": str(bundle_path)}


__all__ = ["receipt_export", "receipt_get", "receipt_verify"]
