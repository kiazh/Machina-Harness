"""Runtime capture hooks for Work Receipts (zero model calls).

Best-effort and non-blocking with respect to agent semantics: every entry
point swallows storage failures after optionally recording a diagnostic, and
no hook creates an extra model request. Durable rows:

- ``turn_receipts`` open at turn start, finalized at turn settle;
- ``turn_receipt_events`` journal for authorized actions, tool results,
  context-projection summaries, components, and notes.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from machina.receipts import assembler, store
from machina.receipts.canonical import (
    normalize_hash,
    redact_text,
    sha256_text,
)
from machina.receipts.signing import unsigned_receipt_hash

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(value)


def _current_turn_id() -> str:
    try:
        from machina.permissions.broker import get_current_turn

        return str(get_current_turn() or "")
    except Exception:
        return ""


async def _resolve_workspace(session_id: str) -> tuple[Path, dict[str, Any]]:
    try:
        from machina.core.execution_context import resolve_execution_context

        context = await resolve_execution_context(str(session_id), "terminal")
        return Path(context.workspace), {"mode": context.mode}
    except Exception:
        pass
    try:
        from machina.core.execution_context import configured_workspace

        return configured_workspace(), {}
    except Exception:
        return Path.cwd(), {}


async def begin_turn_capture(
    session_id: str | uuid.UUID,
    turn_id: str,
    *,
    text: str = "",
    boundary: str = "",
    surface: str | None = None,
    workspace: str | Path | None = None,
) -> dict[str, Any] | None:
    """Open a durable capture row for one turn before the model loop runs."""
    try:
        if not store.db_available() or not str(turn_id or "").strip():
            return None
        sid = str(session_id)
        if not sid:
            return None
        if workspace is not None:
            root = Path(workspace).expanduser()
        else:
            root, _ctx = await _resolve_workspace(sid)
        try:
            root = root.resolve()
        except OSError:
            pass
        base_state = await asyncio.to_thread(assembler.base_workspace_state, root)
        agent_id = ""
        try:
            row = await store.db.fetchrow(
                "SELECT agent_id FROM sessions WHERE id = $1", uuid.UUID(sid)
            )
            if row is not None:
                agent_id = str(row["agent_id"] or "")
        except Exception:
            agent_id = ""
        resolved_surface = surface or assembler._surface_from_boundary(boundary)
        prompt = str(text or "")
        capture = await store.begin_capture_row(
            session_id=sid,
            turn_id=str(turn_id),
            agent_id=agent_id,
            surface=resolved_surface,
            workspace_root=str(root),
            prompt_sha256=sha256_text(prompt),
            prompt_excerpt=redact_text(prompt, limit=160),
            base_commit=str(base_state.get("base_commit") or ""),
            base_ref=str(base_state.get("base_ref") or ""),
            workspace_hash=str(base_state.get("workspace_hash") or ""),
        )
        if capture is not None:
            await store.upsert_event(
                sid,
                str(turn_id),
                "workspace:base",
                "note",
                {
                    "vcs": base_state.get("vcs"),
                    "repo": base_state.get("repo"),
                    "workspace_name": base_state.get("workspace_name"),
                    "workspace_hash": base_state.get("workspace_hash"),
                    "base_commit": base_state.get("base_commit"),
                    "base_ref": base_state.get("base_ref"),
                    "dirty_before": bool(base_state.get("dirty_before")),
                },
            )
        return capture
    except Exception as error:
        logger.debug("begin_turn_capture failed (%s)", type(error).__name__)
        return None


async def finalize_turn_capture(
    session_id: str | uuid.UUID,
    turn_id: str,
    *,
    final: Any | None = None,
    cancelled: bool = False,
    timed_out: bool = False,
    boundary: str = "",
    surface: str | None = None,
    finalized_at: datetime | None = None,
    reconstructed: bool | None = None,
    outcome: str | None = None,
    timeout_s: float = 15.0,
) -> dict[str, Any] | None:
    """Assemble + persist the final receipt exactly once under an advisory lock."""
    try:
        if not store.db_available() or not str(turn_id or "").strip():
            return None
        return await asyncio.wait_for(
            _finalize_locked(
                session_id,
                str(turn_id),
                final=final,
                cancelled=cancelled,
                timed_out=timed_out,
                boundary=boundary,
                surface=surface,
                finalized_at=finalized_at,
                reconstructed=reconstructed,
                outcome=outcome,
            ),
            timeout=timeout_s,
        )
    except Exception as error:
        logger.debug("finalize_turn_capture failed (%s)", type(error).__name__)
        return None


async def _finalize_locked(
    session_id: str | uuid.UUID,
    turn_id: str,
    *,
    final: Any | None,
    cancelled: bool,
    timed_out: bool,
    boundary: str,
    surface: str | None,
    finalized_at: datetime | None,
    reconstructed: bool | None = None,
    outcome: str | None = None,
) -> dict[str, Any] | None:
    sid = str(session_id)
    existing = await store.get_capture(sid, turn_id)
    if existing is not None and existing.get("status") == "final" and existing.get("receipt"):
        return existing
    now = finalized_at or _now()
    missing_row = existing is None
    is_reconstructed = missing_row if reconstructed is None else bool(reconstructed or missing_row)
    if missing_row:
        root, _ctx = await _resolve_workspace(sid)
        try:
            root = root.resolve()
        except OSError:
            pass
        state = await asyncio.to_thread(assembler.base_workspace_state, root)
        existing = await store.begin_capture_row(
            session_id=sid,
            turn_id=turn_id,
            surface=surface or assembler._surface_from_boundary(boundary),
            workspace_root=str(root),
            prompt_sha256=sha256_text(""),
            prompt_excerpt="",
            base_commit=str(state.get("base_commit") or ""),
            base_ref=str(state.get("base_ref") or ""),
            workspace_hash=str(state.get("workspace_hash") or ""),
        )
        if existing is None:
            return None
        await store.upsert_event(
            sid,
            turn_id,
            "workspace:base",
            "note",
            {
                "vcs": state.get("vcs"),
                "repo": state.get("repo"),
                "workspace_name": state.get("workspace_name"),
                "workspace_hash": state.get("workspace_hash"),
                "base_commit": state.get("base_commit"),
                "base_ref": state.get("base_ref"),
                "dirty_before": bool(state.get("dirty_before")),
            },
        )
        await store.append_event(
            sid,
            turn_id,
            "capture:reconstructed",
            "note",
            {"reconstructed": True, "reason": "capture row missing at finalize"},
        )
    resolved_outcome = str(outcome or "")
    if final is not None:
        resolved_outcome = str(getattr(final, "outcome", "") or "") or resolved_outcome
    if cancelled and not resolved_outcome:
        resolved_outcome = "cancelled"
    if timed_out and not resolved_outcome:
        resolved_outcome = "cancelled"
    if is_reconstructed and not resolved_outcome:
        resolved_outcome = "unknown"
    final_info = {
        "outcome": resolved_outcome,
        "cancelled": bool(cancelled),
        "timed_out": bool(timed_out),
        "boundary": boundary,
        "surface": surface,
        "reconstructed": is_reconstructed,
    }
    receipt = await assembler.assemble_turn_receipt(
        session_id=sid,
        turn_id=turn_id,
        capture_row=existing,
        final_info=final_info,
        finalized_at=now,
        reconstructed=is_reconstructed,
    )
    receipt_hash = unsigned_receipt_hash(receipt)
    stored = await store.finalize_capture_row(
        session_id=sid,
        turn_id=turn_id,
        receipt=receipt,
        receipt_hash=receipt_hash,
        limits_disclosed=list(receipt.get("limits_disclosed") or []),
        coverage_gaps=list((receipt.get("workspace") or {}).get("coverage_gaps") or []),
        outcome=str((receipt.get("task") or {}).get("outcome") or resolved_outcome),
        finalized_at=now,
    )
    if stored is not None:
        return stored
    # Lost an idempotent finalize race: return the winner's stored receipt.
    return await store.get_capture(sid, turn_id)


def _matching_grant(req: Any, grants: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    if not grants:
        return None
    try:
        from machina.permissions.policy import _grant_usable, _scope_allows

        for grant in grants:
            if not isinstance(grant, dict):
                continue
            try:
                if _grant_usable(grant, req) and _scope_allows(grant, req):
                    return grant
            except Exception:
                continue
    except Exception:
        return None
    return None


async def capture_broker_action(
    req: Any,
    *,
    reason: str = "",
    grants: list[dict[str, Any]] | None = None,
) -> None:
    """Journal one broker-authorized action before execution (best effort)."""
    try:
        if not store.db_available():
            return
        session_id = str(getattr(req, "session_id", "") or "")
        turn_id = str(getattr(req, "turn_id", "") or _current_turn_id())
        if not session_id or not turn_id:
            return
        workspace_root = str(getattr(req, "workspace_root", "") or "") or str(Path.cwd())
        request_id = str(getattr(req, "request_id", "") or uuid.uuid4().hex)
        approval_id = str(getattr(req, "approval_id", "") or "")
        grant = None if approval_id else _matching_grant(req, grants)
        grant_id = str(grant.get("id")) if grant else ""
        argv = [redact_text(item, limit=4096) for item in (getattr(req, "argv", None) or [])][:200]
        capabilities = sorted(
            {str(cap) for cap in (getattr(req, "capabilities", None) or []) if str(cap).strip()}
        )[:100]
        try:
            from machina.permissions.store import _reviewed_capabilities

            capabilities = sorted({*capabilities, *_reviewed_capabilities(req)})[:100]
        except Exception:
            pass
        payload = {
            "phase": "authorized",
            "request_id": request_id,
            "ts": _iso(_now()),
            "tool": redact_text(
                getattr(req, "tool", "") or getattr(req, "operation", ""), limit=128
            ),
            "operation": redact_text(getattr(req, "operation", "") or "", limit=128),
            "mode": str(getattr(req, "mode", "") or ""),
            "backend": str(getattr(req, "backend", "") or "host"),
            "argv": argv,
            "shell_payload_sha256": sha256_text(getattr(req, "shell_payload", "") or "")
            if getattr(req, "shell_payload", "")
            else None,
            "cwd": assembler.normalize_cwd(getattr(req, "cwd", ".") or ".", workspace_root),
            "targets": assembler.normalize_targets(
                getattr(req, "targets", None) or [], workspace_root
            ),
            "capabilities": capabilities,
            "network": [
                redact_text(item, limit=512) for item in (getattr(req, "network", None) or [])
            ][:50],
            "timeout": getattr(req, "timeout", 60),
            "digest": str(getattr(req, "digest", "") or ""),
            "content_digest": str(getattr(req, "content_digest", "") or ""),
            "approval_id": approval_id,
            "grant_id": grant_id,
            "grant_revoked": bool(grant.get("revoked")) if grant else None,
            "authority": "approval" if approval_id else ("grant" if grant_id else "mode"),
            "reason": redact_text(reason or "", limit=160),
        }
        await store.append_event(
            session_id, turn_id, f"action:{request_id}:authorized", "action", payload
        )
    except Exception as error:
        logger.debug("capture_broker_action failed (%s)", type(error).__name__)


async def capture_tool_result(item: dict[str, Any], session_id: Any) -> None:
    """Journal one tool completion (result hash, exit code, artifact handle)."""
    try:
        if not store.db_available():
            return
        turn_id = _current_turn_id()
        if not turn_id:
            return
        result = item.get("result")
        result_text = result if isinstance(result, str) else str(result)
        exit_code = item.get("_exit_code")
        if exit_code is None:
            exit_code = item.get("returncode")
        if exit_code is None:
            exit_code = getattr(result, "returncode", None)
        needs_approval = item.get("_needs_approval")
        if item.get("_denied") or result_text.startswith("Permission denied:"):
            status = "denied"
        elif needs_approval or result_text.startswith("Needs approval ("):
            status = "paused"
        elif item.get("_cancelled") or item.get("_cancelled_result"):
            status = "cancelled"
        elif item.get("_failed") or (isinstance(exit_code, int) and exit_code != 0):
            status = "failed"
        elif result_text.startswith("Error:") and not isinstance(exit_code, int):
            status = "failed"
        else:
            status = "completed"
        elapsed = item.get("elapsed_ms")
        try:
            elapsed_ms = int(round(float(elapsed))) if elapsed is not None else None
        except (TypeError, ValueError):
            elapsed_ms = None
        args = item.get("args") if isinstance(item.get("args"), dict) else {}
        tool = str(item.get("name") or "")
        command = str(args.get("command") or "") if tool == "terminal" else ""
        artifact = None
        handle = item.get("_artifact_handle")
        if handle:
            artifact = {"artifact_id": str(handle)}
        if needs_approval and isinstance(needs_approval, dict) and needs_approval.get("request_id"):
            # The approval request id is already carried by the broker event;
            # no secret or request token is stored here.
            pass
        request_id = str(item.get("_request_id") or "")
        event_key = (
            f"action:{request_id}:result"
            if request_id
            else f"action:tool:{tool}:{sha256_text(str(item.get('call_id', '')) + result_text)[:24]}:result"
        )
        payload = {
            "phase": "result",
            "request_id": request_id,
            "ts": _iso(_now()),
            "tool": redact_text(tool, limit=128),
            "status": status,
            "exit_code": exit_code if isinstance(exit_code, int) else None,
            "elapsed_ms": elapsed_ms,
            "command": redact_text(command, limit=4096),
            "argv": [redact_text(str(a), limit=1024) for a in (args.get("argv") or [])][:200]
            if isinstance(args.get("argv"), list)
            else [],
            "workdir": redact_text(str(args.get("workdir") or "."), limit=256),
            "background": bool(args.get("background")) if tool == "terminal" else False,
            "result_excerpt": redact_text(result_text, limit=400),
            "output_sha256": sha256_text(result_text),
            "output_bytes": len(result_text.encode("utf-8", "replace")),
            "artifact": artifact,
            "outcome_unknown": bool(item.get("_outcome_unknown")),
            "truncated_view": bool(item.get("_artifact_handle")),
            "approval_id": str(item.get("_approval_id") or ""),
        }
        await store.append_event(session_id, turn_id, event_key, "action", payload)
    except Exception as error:
        logger.debug("capture_tool_result failed (%s)", type(error).__name__)


async def record_context_projection(session_id: Any, summary: dict[str, Any]) -> None:
    """Persist the latest context-projection summary for the active turn."""
    try:
        if not store.db_available():
            return
        turn_id = _current_turn_id()
        if not turn_id or not session_id:
            return
        omitted_units = summary.get("omitted_units") or []
        omissions: list[dict[str, str]] = []
        if isinstance(omitted_units, list):
            for unit in omitted_units[:100]:
                if isinstance(unit, dict):
                    omissions.append(
                        {
                            "unit_id": redact_text(unit.get("unit_id") or "", limit=64),
                            "reason": redact_text(unit.get("reason") or "", limit=64),
                        }
                    )
        omitted = int(summary.get("omitted") or len(omissions) or 0)
        payload = {
            "mode": str(summary.get("mode") or "unknown"),
            "projected": bool(summary.get("projected")),
            "degraded": bool(summary.get("degraded")),
            "would_fit": summary.get("would_fit"),
            "refusal": redact_text(summary.get("refusal") or "", limit=64) or None,
            "budget": summary.get("budget"),
            "request_tokens": summary.get("request_tokens"),
            "protected": int(summary.get("protected") or 0),
            "omitted": omitted,
            "omission_disclosed": omitted > 0,
            "omissions": omissions,
            "retrieval_hashes": [
                sha256_text(str(item))[:16] for item in (summary.get("retrieval_ids") or [])[:100]
            ],
        }
        await store.upsert_event(str(session_id), turn_id, "context:projection", "context", payload)
    except Exception as error:
        logger.debug("record_context_projection failed (%s)", type(error).__name__)


async def record_component(
    session_id: str | uuid.UUID,
    *,
    group: str,
    name: str,
    content_sha256: str,
    version: str = "",
    source: str = "",
) -> None:
    """Record a used skill/plugin/MCP/agent component with its content hash."""
    try:
        digest = normalize_hash(content_sha256)
        if not store.db_available() or group not in ("skills", "plugins", "mcp_servers", "agents"):
            return
        if digest is None or not name:
            return
        turn_id = _current_turn_id()
        if not turn_id:
            return
        await store.upsert_event(
            str(session_id),
            turn_id,
            f"component:{group}:{name}",
            "context",
            {
                "group": group,
                "name": redact_text(name, limit=200),
                "content_sha256": digest,
                "version": redact_text(version, limit=64),
                "source": redact_text(source, limit=128),
            },
        )
    except Exception as error:
        logger.debug("record_component failed (%s)", type(error).__name__)


__all__ = [
    "begin_turn_capture",
    "capture_broker_action",
    "capture_tool_result",
    "finalize_turn_capture",
    "record_component",
    "record_context_projection",
]
