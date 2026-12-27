#!/usr/bin/env python3
"""Export deterministic behavioral fixtures from the real Machina implementation.

This script is invoked by the Lean conformance executable via IO.Process (and by
`verification/run_verification.sh`). It imports the real Python modules, runs
pure/near-pure functions on concrete inputs in an isolated temporary HOME and
working directory, and prints `key=value` lines. It never reads or prints
secrets or touches the PostgreSQL database.

The output is compared against the checked-in golden file
`expected_fixtures.txt` (drift detection) and key lines are cross-checked by the
Lean test executable against the formal models.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRATCH = tempfile.mkdtemp(prefix="machina-conformance-")

os.environ["HOME"] = SCRATCH
os.environ["MACHINA_HOME"] = str(Path(SCRATCH) / ".machina")
for _name in (
    "MACHINA_API_KEY",
    "MACHINA_NOTCH_TOKEN",
    "MACHINA_APPROVAL_TTL_SECONDS",
    "MACHINA_TRUSTED_PROXIES",
    "MACHINA_DEVICE_TTL_DAYS",
    "MACHINA_HTTP_RATE_LIMIT",
    "MACHINA_LOCAL_RATE_LIMIT",
    "MACHINA_REPAIR_TOKEN_BUDGET",
    "MACHINA_OIDC_ALLOW_HOST",
    "MACHINA_NOTCH_TOKEN_FILE",
):
    os.environ.pop(_name, None)
os.chdir(SCRATCH)
sys.path.insert(0, str(ROOT))

LINES: list[str] = []


def _raises(fn):
    try:
        fn()
        return False
    except Exception:
        return True


def emit(key: str, value: object) -> None:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    elif value is None:
        text = "none"
    else:
        text = str(value).replace("\r", "\\r").replace("\n", "\\n")
    assert "\n" not in key and "=" not in key and "\n" not in text
    LINES.append(f"{key}={text}")


def emit_error(key: str, fn) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - fixture records exception class
        emit(key, type(exc).__name__)
    else:
        emit(key, "ok")


def main() -> int:
    # ── Permission policy ────────────────────────────────────────────────
    from machina.permissions.commands import routine_project_command  # noqa: F401
    from machina.permissions.policy import (
        ActionRequest,
        _digest_of,
        _grant_usable,
        _scope_allows,
        decide,
        normalize_request,
    )

    WS = str(Path("/machina-verify-ws").resolve())

    def mkreq(**kw):
        base = dict(
            request_id="req-1",
            session_id="s1",
            agent_id="harness",
            mode="ask",
            backend="host",
            workspace_root=WS,
            cwd=WS,
        )
        base.update(kw)
        return normalize_request(ActionRequest(**base))

    req_read = mkreq(operation="file.read", tool="read_file", targets=["src/a.py"])
    emit("policy.digest.read", req_read.digest)
    emit(
        "policy.digest.deterministic",
        mkreq(operation="file.read", tool="read_file", targets=["src/a.py"]).digest
        == req_read.digest,
    )
    emit(
        "policy.digest.boundary_collision",
        _digest_of("echo", "a|b") == _digest_of("echo", "a", "b"),
    )
    emit("policy.digest.field_order_sensitive", _digest_of("a", "b") == _digest_of("b", "a"))

    full_grant = {
        "session_id": "s1",
        "mode": "full",
        "capability": "session",
        "digest": "full-mode-session",
        "revoked": False,
    }

    def verdict(req, grants=()):
        return decide(req, list(grants)).verdict

    emit(
        "policy.decide.full_grant_allowed",
        verdict(
            mkreq(operation="file.read", tool="read_file", targets=["/etc/passwd"], mode="full"),
            [full_grant],
        )
        == "allowed",
    )
    emit(
        "policy.decide.full_no_grant_pending",
        verdict(mkreq(operation="file.read", tool="read_file", targets=["src/a.py"], mode="full"))
        == "pending",
    )
    emit(
        "policy.decide.full_grant_confirm_pending",
        verdict(
            mkreq(
                operation="tool.apple_mail_send",
                tool="apple_mail_send",
                targets=["operator@example.test"],
                mode="full",
            ),
            [full_grant],
        )
        == "pending",
    )
    emit(
        "policy.decide.inside_write_allowed",
        verdict(mkreq(operation="file.write", tool="write_file", targets=["src/a.py"]))
        == "allowed",
    )
    emit(
        "policy.decide.outside_write_pending",
        verdict(mkreq(operation="file.write", tool="write_file", targets=["/tmp/outside.txt"]))
        == "pending",
    )
    emit(
        "policy.decide.sensitive_pending",
        verdict(mkreq(operation="file.read", tool="read_file", targets=[".env"])) == "pending",
    )
    req_env = mkreq(request_id="req-env", operation="file.read", tool="read_file", targets=[".env"])
    grant_env = {
        "session_id": "s1",
        "mode": "ask",
        "capability": "file.read,credential_access",
        "scope_path": None,
        "scope_type": "file",
        "digest": req_env.digest,
        "revoked": False,
    }
    emit("policy.decide.sensitive_covered_allowed", verdict(req_env, [grant_env]) == "allowed")

    emit(
        "policy.grant_usable.revoked",
        _grant_usable({"revoked": True, "session_id": "s1"}, req_read) is False,
    )
    emit(
        "policy.grant_usable.session_mismatch",
        _grant_usable({"session_id": "other"}, req_read) is False,
    )
    now = datetime.now(UTC)
    emit(
        "policy.grant_usable.future",
        _grant_usable(
            {"session_id": "s1", "expires_at": (now + timedelta(days=1)).isoformat()}, req_read
        )
        is True,
    )
    emit(
        "policy.grant_usable.past",
        _grant_usable(
            {"session_id": "s1", "expires_at": (now - timedelta(days=1)).isoformat()}, req_read
        )
        is False,
    )
    emit(
        "policy.grant_usable.malformed_expiry",
        _grant_usable({"session_id": "s1", "expires_at": "not-a-time"}, req_read) is False,
    )

    g_file = {"scope_path": str(Path(WS) / "report.txt"), "scope_type": "file"}
    g_dir = {"scope_path": str(Path(WS) / "proj"), "scope_type": "dir"}
    emit(
        "policy.scope.file_exact",
        _scope_allows(g_file, mkreq(operation="file.read", targets=["report.txt"])) is True,
    )
    emit(
        "policy.scope.file_backup_denied",
        _scope_allows(g_file, mkreq(operation="file.read", targets=["report.txt.backup"])) is False,
    )
    emit(
        "policy.scope.dir_child_ok",
        _scope_allows(g_dir, mkreq(operation="file.read", targets=["proj/src/a.py"])) is True,
    )
    emit(
        "policy.scope.dir_sibling_denied",
        _scope_allows(g_dir, mkreq(operation="file.read", targets=["proj-other/a.py"])) is False,
    )
    emit(
        "policy.scope.empty_targets_denied",
        _scope_allows(g_dir, mkreq(operation="file.read", targets=[])) is False,
    )

    # ── Approval store helpers ───────────────────────────────────────────
    from machina.permissions import store as perm_store

    emit(
        "approvals.live.future",
        perm_store._approval_live({"expires_at": (now + timedelta(hours=1)).isoformat()}) is True,
    )
    emit(
        "approvals.live.past",
        perm_store._approval_live({"expires_at": (now - timedelta(hours=1)).isoformat()}) is False,
    )
    emit(
        "approvals.live.legacy_recent",
        perm_store._approval_live({"expires_at": None, "resolved_at": time.time()}) is True,
    )
    emit(
        "approvals.live.legacy_old",
        perm_store._approval_live({"expires_at": None, "resolved_at": 0}) is False,
    )
    emit(
        "approvals.agent_principal.agent_prefix", perm_store._agent_principal("agent:child") is True
    )
    emit("approvals.agent_principal.agent", perm_store._agent_principal("agent") is True)
    emit("approvals.agent_principal.http", perm_store._agent_principal("http") is False)
    rec = {
        "operation": "file.write",
        "proposal": {"operation": "file.write", "capabilities": ["credential_access", "fs.write"]},
    }
    emit("approvals.grant_capability", perm_store.grant_capability(rec))
    emit(
        "approvals.redact_public",
        "[REDACTED"
        in perm_store._redact_public_text("token sk-proj-abcdefghijklmnopqrstuvwx here"),
    )

    # ── Checkpoint ───────────────────────────────────────────────────────
    from machina.core import checkpoint as cp

    emit("checkpoint.brief.len_1600", len(cp.bound_task_brief("x" * 5000)))
    emit("checkpoint.brief.len_0", len(cp.bound_task_brief("x" * 5000, limit=0)))
    emit("checkpoint.brief.len_20", len(cp.bound_task_brief("x" * 5000, limit=20)))
    brief_edges = cp.bound_task_brief("A" * 1000 + "Z" * 1000, limit=100)
    emit("checkpoint.brief.keeps_ends", brief_edges.startswith("A") and brief_edges.endswith("Z"))
    valid_cp = cp.build_checkpoint(
        objective="o",
        expected_artifact="a",
        constraints=["c"],
        read_only_scope="",
        findings=[{"finding": "f", "count": 2}],
        unresolved_questions=[],
        next_action="n",
        task_brief="b",
    )
    emit("checkpoint.validate.valid", cp.validate_checkpoint(valid_cp)["objective"] == "o")
    emit_error(
        "checkpoint.validate.blank_objective",
        lambda: cp.validate_checkpoint({**valid_cp, "objective": "  "}),
    )
    emit_error(
        "checkpoint.validate.bad_finding_count",
        lambda: cp.validate_checkpoint({**valid_cp, "findings": [{"finding": "f", "count": -1}]}),
    )
    emit_error(
        "checkpoint.validate.extra_finding_key",
        lambda: cp.validate_checkpoint(
            {**valid_cp, "findings": [{"finding": "f", "count": 1, "extra": 1}]}
        ),
    )
    emit(
        "checkpoint.effective.latest",
        cp.effective_instruction(valid_cp, "latest ask") == "latest ask",
    )
    emit("checkpoint.effective.fallback", cp.effective_instruction(valid_cp, "   ") == "n")
    emit("checkpoint.effective.none", cp.effective_instruction(None, None) is None)

    # ── Receipts / compression ───────────────────────────────────────────
    from machina.core.assembler import get_token_count
    from machina.core.compression import CompressionConfig, ContextCompressor
    from machina.core.models import ContextChunk
    from machina.core.receipts import (
        RECEIPTS_VERSION,
        build_ledger,
        build_receipt_chunk,
        build_receipts,
    )

    SID = uuid.UUID("11111111-1111-4111-8111-111111111111")
    BASE = datetime(2026, 1, 1)

    def chunk(n, ctype, payload, tokens=10, secs=0):
        return ContextChunk(
            id=uuid.UUID(int=n),
            session_id=SID,
            agent_id="harness",
            chunk_type=ctype,
            payload=payload,
            token_count=tokens,
            created_at=BASE - timedelta(seconds=secs),
        )

    chunks = [
        chunk(6, "assistant_message", {"content": "Parser tests now pass."}, 40, 1),
        chunk(5, "user_message", {"content": "Now summarize."}, 30, 2),
        chunk(4, "memory", {"content": "User prefers focused pytest runs."}, 30, 3),
        chunk(
            3,
            "tool_call",
            {
                "tool": "read_file",
                "args": {"path": "src/parser.py"},
                "result": "def parse(tokens): return tokens[:-1]",
                "result_preview": "def parse(tokens): return tokens[:-1]",
                "artifact_handle": "artifact-parse-001",
            },
            120,
            4,
        ),
        chunk(2, "user_message", {"content": "Fix parser bug"}, 60, 5),
        chunk(1, "user_message", {"content": "Earlier message"}, 20, 6),
    ]
    receipts = build_receipts(chunks)
    emit("receipts.version", RECEIPTS_VERSION)
    emit("receipts.count", len(receipts))
    emit("receipts.first_kind", receipts[0]["kind"] if receipts else "")
    emit("receipts.last_kind", receipts[-1]["kind"] if receipts else "")
    tool_entries = [r for r in receipts if r["kind"] == "tool"]
    emit("receipts.tool_count", len(tool_entries))
    emit("receipts.tool_has_pointer", bool(tool_entries and tool_entries[0].get("chunk_id")))
    ledger = build_ledger(receipts)
    emit("ledger.tool_count", int(ledger.get("tool_count", 0)))
    emit("ledger.has_target", "path=src/parser.py" in ledger.get("targets", []))
    emit(
        "ledger.has_artifact",
        any(a.get("artifact") == "artifact-parse-001" for a in ledger.get("artifacts", [])),
    )
    emit(
        "ledger.targets_deduped",
        len(ledger.get("targets", [])) == len(set(ledger.get("targets", []))),
    )
    ledger2 = build_ledger(receipts, prior=[ledger])
    emit("ledger.fold_stable_targets", ledger2.get("targets") == ledger.get("targets"))
    emit(
        "ledger.bounds",
        len(ledger.get("artifacts", [])) <= 12
        and len(ledger.get("targets", [])) <= 12
        and len(ledger.get("failures", [])) <= 6
        and len(ledger.get("outcomes", [])) <= 12
        and len(ledger.get("notes", [])) <= 12,
    )
    summary = build_receipt_chunk(
        chunks, SID, "harness", count_tokens=get_token_count, checkpoint=valid_cp, target_tokens=200
    )
    summary2 = build_receipt_chunk(
        chunks, SID, "harness", count_tokens=get_token_count, checkpoint=valid_cp, target_tokens=200
    )
    emit("receipts.summary_kind", summary.chunk_type if summary else "")
    emit(
        "receipts.summary_id_deterministic",
        bool(summary and summary2 and summary.id == summary2.id),
    )
    emit(
        "receipts.summary_payload_deterministic",
        bool(summary and summary2 and summary.payload == summary2.payload),
    )
    content_text = str(summary.payload.get("content", "")) if summary else ""
    emit("receipts.summary_has_checkpoint", bool(summary and "checkpoint" in summary.payload))
    emit("receipts.summary_has_artifact_pointer", "artifact-parse-001" in content_text)
    compressor = ContextCompressor(CompressionConfig(preserve_recent=2, target_ratio=0.5))
    comp_result = asyncio.run(compressor.acompress(chunks, SID, "harness", checkpoint=valid_cp))
    emit("compression.method", comp_result.method)
    emit("compression.original_count", comp_result.original_count)
    emit("compression.compressed_count", len(comp_result.compressed_chunks))
    emit(
        "compression.keeps_newest_recent",
        [c.id for c in comp_result.compressed_chunks[-2:]] == [chunks[0].id, chunks[1].id],
    )
    paired_chunks = [
        chunk(20, "user_message", {"content": "newest"}, 10, 1),
        chunk(21, "result", {"tool": "read_file", "call_id": "call-1", "result": "ok"}, 10, 2),
        chunk(
            22,
            "tool_call",
            {"tool": "read_file", "call_id": "call-1", "args": {"path": "a.py"}},
            10,
            3,
        ),
        chunk(23, "user_message", {"content": "older"}, 10, 4),
    ]
    pair_result = asyncio.run(
        ContextCompressor(CompressionConfig(preserve_recent=2)).acompress(
            paired_chunks, SID, "harness"
        )
    )
    emit(
        "compression.pair_preserved",
        any(c.id == paired_chunks[2].id for c in pair_result.compressed_chunks),
    )
    emit("compression.pair_preserve_count", len(pair_result.compressed_chunks))

    # ── Plan / OpenSpec ──────────────────────────────────────────────────
    from machina.core import openspec
    from machina.plan import core as plan_core

    emit(
        "plan.task_key.stable_whitespace",
        plan_core.task_key("Add restart coverage")
        == plan_core.task_key("  add   restart coverage "),
    )
    emit("plan.task_key.value", plan_core.task_key("Add restart coverage"))
    items = plan_core.normalize_tasks(
        [{"title": "Add A"}, {"title": "Add B", "depends_on": ["Add A"]}]
    )
    emit("plan.normalize.count", len(items))
    emit("plan.normalize.dep_resolved", items[1]["depends_on"] == [items[0]["key"]])
    emit_error(
        "plan.normalize.duplicate_rejected", lambda: plan_core.normalize_tasks(["Same", "same"])
    )
    emit_error(
        "plan.normalize.unknown_dep_rejected",
        lambda: plan_core.normalize_tasks([{"title": "A", "depends_on": ["B"]}]),
    )
    emit_error(
        "plan.normalize.self_dep_rejected",
        lambda: plan_core.normalize_tasks([{"title": "A", "depends_on": ["A"]}]),
    )
    emit_error(
        "plan.normalize.cycle_rejected",
        lambda: plan_core.normalize_tasks(
            [{"title": "A", "depends_on": ["B"]}, {"title": "B", "depends_on": ["A"]}]
        ),
    )
    rendered = plan_core.render_tasks(items)
    parsed = plan_core.parse_tasks(rendered)
    emit("plan.render_parse_roundtrip", [p["title"] for p in parsed] == ["Add A", "Add B"])
    checked, changed = plan_core.check_task(rendered, "Add A")
    emit("plan.check_task.changed", changed)
    emit("plan.check_task.idempotent", plan_core.check_task(checked, "Add A")[1] is False)
    emit("plan.check_task.single_mark", checked.count("- [x]") == 1)
    baseline = (
        "# drafts\n\n## Requirements\n### Requirement: Show a draft\n"
        "The editor SHALL show the draft.\n#### Scenario: Open\n- WHEN opened\n- THEN visible\n"
    )
    delta_spec = (
        "## ADDED Requirements\n### Requirement: Retain a draft\n"
        "The editor SHALL retain the draft.\n#### Scenario: Restart\n"
        "- WHEN restarted\n- THEN restored\n"
    )
    merged = plan_core.apply_delta(baseline, delta_spec)
    emit(
        "openspec.apply_delta.adds",
        "Requirement: Retain a draft" in merged and "Requirement: Show a draft" in merged,
    )
    emit("openspec.validate.valid_baseline", openspec.validate_spec(baseline, delta=False) == [])
    bad_spec = "## Requirements\n### Requirement: R\nbody\n"
    emit(
        "openspec.validate.missing_scenario_rejected",
        any("Scenario" in e for e in openspec.validate_spec(bad_spec, delta=False)),
    )
    emit("openspec.validate.delta_ok", openspec.validate_spec(delta_spec, delta=True) == [])
    emit(
        "openspec.validate.duplicate_req_rejected",
        any(
            "already listed" in e
            for e in openspec.validate_spec(
                baseline + "### Requirement: Show a draft\n#### Scenario: Again\n", delta=False
            )
        ),
    )
    emit(
        "openspec.slug.cases",
        ",".join(
            "true" if openspec.is_slug(v) else "false" for v in ("change-1", "archive", "Bad Id")
        ),
    )

    # ── Memory digest / redaction ────────────────────────────────────────
    from machina.memory import redaction
    from machina.memory.digest import build_memory_digest, query_needs_dates, select_diverse
    from machina.memory.models import MemoryEntry, RetrievedMemory

    def mem(content, score=0.8, category="fact", importance=0.5):
        return RetrievedMemory(
            memory=MemoryEntry(
                id=uuid.uuid5(uuid.NAMESPACE_URL, content),
                session_id=None,
                agent_id="agent",
                content=content,
                category=category,
                importance=importance,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            score=score,
        )

    mems = [
        mem("User likes a high-protein breakfast.", 0.95, "preference"),
        mem("User likes a high-protein breakfast.", 0.94, "preference"),
        mem("User has a family history of type 2 diabetes.", 0.82),
        mem("User prefers Greek yogurt with chia seeds.", 0.78, "preference"),
        mem("The weather is warm today.", 0.30),
    ]
    query = "What breakfast fits my health history and preferences?"
    dig = build_memory_digest(mems, query, max_items=3, max_chars=700)
    emit("digest.selected_count", len(dig.selected))
    emit("digest.omitted", dig.omitted)
    emit("digest.char_count_le_budget", dig.char_count <= 700 and dig.char_count == len(dig.text))
    emit("digest.dedupes_duplicate", dig.text.count("high-protein breakfast") <= 1)
    emit(
        "digest.deterministic",
        dig.text == build_memory_digest(mems, query, max_items=3, max_chars=700).text,
    )
    emit(
        "digest.empty_for_tiny_budget", build_memory_digest([mems[0]], "q", max_chars=40).text == ""
    )
    emit_error(
        "digest.unknown_selection_rejected", lambda: select_diverse(mems, "q", selection="bogus")
    )
    emit("digest.query_dates.when", query_needs_dates("when did we meet?"))
    emit("digest.query_dates.plain", query_needs_dates("hello there"))
    red = redaction.redact_secrets("key sk-proj-abcdefghijklmnopqrstuvwx and password=hunter2 ok")
    emit("redaction.openai_marker", "[REDACTED_OPENAI_KEY]" in red.text)
    emit("redaction.password_marker", "[REDACTED_PASSWORD]" in red.text)
    emit("redaction.was_redacted", red.was_redacted)
    emit("redaction.idempotent", redaction.redact_secrets(red.text).text == red.text)
    emit(
        "redaction.identifier_survives",
        redaction.redact_secrets("task-0123456789abcdefghij").text == "task-0123456789abcdefghij",
    )
    emit(
        "redaction.valid_card_redacted",
        "[REDACTED_CC]" in redaction.redact_secrets("card 4242 4242 4242 4242 ok").text,
    )
    emit(
        "redaction.invalid_luhn_survives",
        "4242 4242 4242 4241" in redaction.redact_secrets("order 4242 4242 4242 4241").text,
    )

    # ── Auth / notch / RPC / rate-limit / usage ──────────────────────────
    from fastapi import HTTPException

    from machina.api import auth as api_auth
    from machina.api import device_tokens as dt
    from machina.api import rate_limit
    from machina.api.routes import rpc as rpc_routes
    from machina.core import token_budget
    from machina.core import usage as usage_mod
    from machina.resident import token as notch_token_mod

    valid_dev = "mdc_" + "a" * 16 + "_" + "A" * 32
    emit("auth.device.valid_token", dt.is_device_token(valid_dev))
    emit("auth.device.invalid_short", dt.is_device_token("mdc_" + "a" * 16 + "_" + "A" * 31))
    emit("auth.device.invalid_hex", dt.is_device_token("mdc_" + "A" * 16 + "_" + "A" * 32))
    emit("auth.device.default_scopes", ",".join(dt.normalize_scopes(None)))
    emit("auth.device.normalized_scopes", ",".join(dt.normalize_scopes("chat,approve,chat")))
    emit_error("auth.device.denied_scope_rejected", lambda: dt.normalize_scopes(["host"]))
    emit_error(
        "auth.device.unknown_scope_rejected", lambda: dt.normalize_scopes(["chat", "superuser"])
    )
    emit_error("auth.device.empty_scope_rejected", lambda: dt.normalize_scopes(""))
    emit("auth.device.default_ttl_days", dt._ttl_days())

    device_ctx = api_auth.AuthContext(
        principal="phone", scopes=frozenset({"chat"}), method="device", device_id="d1"
    )
    operator_ctx = api_auth.AuthContext(
        principal="http", scopes=api_auth.ALL_SCOPES, method="api_key"
    )

    def raises_http(fn):
        try:
            fn()
        except HTTPException as exc:
            return exc.status_code
        return 0

    emit(
        "auth.guard.reject_device_status",
        raises_http(lambda: api_auth._reject_device(device_ctx, "the operator API")),
    )
    emit(
        "auth.guard.reject_operator_status",
        raises_http(lambda: api_auth._reject_device(operator_ctx, "the operator API")),
    )
    emit("auth.extract.x_api_key", api_auth._extract(None, " key123 "))
    emit("auth.extract.bearer", api_auth._extract("Bearer key456", None))

    os.environ["MACHINA_NOTCH_TOKEN"] = "notch-test-token"
    emit("notch.token.match", notch_token_mod.is_notch_token("notch-test-token"))
    emit("notch.token.mismatch", notch_token_mod.is_notch_token("wrong"))
    emit("notch.token.missing", notch_token_mod.is_notch_token(""))
    rpc_notch = asyncio.run(api_auth.require_rpc_auth(None, None, "notch-test-token"))
    emit("auth.rpc.notch_principal", rpc_notch.principal)
    emit("auth.rpc.notch_method", rpc_notch.method)
    os.environ.pop("MACHINA_NOTCH_TOKEN", None)

    fake_local = type("GW", (), {"_local_only": True})()
    fake_remote = type("GW", (), {"_local_only": False})()
    emit(
        "rpc.turn.prompt_rejected_status",
        raises_http(lambda: rpc_routes.reject_http_turn_methods("prompt.submit")),
    )
    emit(
        "rpc.turn.alias_rejected_status",
        raises_http(lambda: rpc_routes.reject_http_turn_methods("session.prompt")),
    )
    emit(
        "rpc.turn.history_ok_status",
        raises_http(lambda: rpc_routes.reject_http_turn_methods("session.history")),
    )
    emit(
        "rpc.control.config_remote_rejected",
        raises_http(lambda: rpc_routes.reject_remote_control_plane(fake_remote, "config.set")),
    )
    emit(
        "rpc.control.host_remote_rejected",
        raises_http(lambda: rpc_routes.reject_remote_control_plane(fake_remote, "host.setup")),
    )
    emit(
        "rpc.control.host_oidc_optin_ok",
        raises_http(
            lambda: rpc_routes.reject_remote_control_plane(
                fake_remote, "host.setup", allow_oidc_host=True
            )
        ),
    )
    emit(
        "rpc.control.secrets_oidc_optin_rejected",
        raises_http(
            lambda: rpc_routes.reject_remote_control_plane(
                fake_remote, "secrets.set", allow_oidc_host=True
            )
        ),
    )
    emit(
        "rpc.control.local_ok",
        raises_http(lambda: rpc_routes.reject_remote_control_plane(fake_local, "config.set")),
    )
    os.environ.pop("MACHINA_OIDC_ALLOW_HOST", None)
    oidc_ctx = api_auth.AuthContext("oidc:s", api_auth.ALL_SCOPES, "oidc")
    emit(
        "rpc.oidc_host.rejected",
        raises_http(lambda: rpc_routes.reject_oidc_host(oidc_ctx, "host.setup")),
    )
    os.environ["MACHINA_OIDC_ALLOW_HOST"] = "1"
    emit(
        "rpc.oidc_host.allowed",
        raises_http(lambda: rpc_routes.reject_oidc_host(oidc_ctx, "host.setup")),
    )
    os.environ.pop("MACHINA_OIDC_ALLOW_HOST", None)

    os.environ["MACHINA_TRUSTED_PROXIES"] = "10.0.0.0/8, bogus, 127.0.0.1"
    nets = rate_limit._trusted_networks()
    emit("ratelimit.trusted.network_count", len(nets))
    emit("ratelimit.trusted.inside", rate_limit._is_trusted("10.1.2.3", nets))
    emit("ratelimit.trusted.outside", rate_limit._is_trusted("8.8.8.8", nets))
    emit("ratelimit.trusted.invalid_addr", rate_limit._is_trusted("not-an-ip", nets))
    os.environ.pop("MACHINA_TRUSTED_PROXIES", None)
    emit("ratelimit.trusted.unset_none", len(rate_limit._trusted_networks()) == 0)

    def check_limit(scope, requests, tokens, req_limit, tok_limit, reservation):
        usage_mod._check_limit(scope, requests, tokens, req_limit, tok_limit, reservation)
        return True

    emit("usage.limit.within", check_limit("s", 4, 100, 5, 150, 50))
    emit_error("usage.limit.request_exceeded", lambda: check_limit("s", 5, 100, 5, 150, 50))
    emit_error("usage.limit.token_exceeded", lambda: check_limit("s", 4, 101, 5, 150, 50))
    emit("usage.limit.unlimited", check_limit("s", 10**9, 10**9, 0, 0, 10**9))

    os.environ["MACHINA_REPAIR_TOKEN_BUDGET"] = "50"
    emit("budget.repair.bounded", token_budget.repair_token_budget())
    os.environ["MACHINA_REPAIR_TOKEN_BUDGET"] = "-5"
    emit("budget.repair.clamped_zero", token_budget.repair_token_budget())
    os.environ["MACHINA_REPAIR_TOKEN_BUDGET"] = "999999999999"
    emit("budget.repair.clamped_max", token_budget.repair_token_budget())
    os.environ.pop("MACHINA_REPAIR_TOKEN_BUDGET", None)
    emit(
        "budget.bounded_env.invalid_default",
        token_budget.bounded_env_int("MACHINA_VERIFY_MISSING_ENV", 42, 100),
    )

    # ── Delegation authority composition ────────────────────────────────
    from types import SimpleNamespace

    from machina.core.agent_factory import (
        cap_child_authority,
        check_mode_cap,
        definition_tool_cap,
        merge_authority,
    )
    from machina.permissions.broker import ApprovalDenied

    emit("delegation.cap.unrestricted_parent", cap_child_authority({}, ["read_file"]) == ["read_file"])
    emit(
        "delegation.cap.parent_none_tools",
        cap_child_authority({"tools": None}, ["read_file"]) == ["read_file"],
    )
    emit("delegation.cap.child_unrestricted", cap_child_authority({"tools": ["a"]}, None) == ["a"])
    emit(
        "delegation.cap.intersection",
        cap_child_authority({"tools": ["a", "b"]}, ["b", "c"]) == ["b"],
    )
    emit("delegation.cap.empty_parent", cap_child_authority({"tools": []}, None) == [])
    emit("delegation.cap.empty_definition", cap_child_authority({"tools": ["a"]}, []) == [])
    emit("delegation.defcap.empty_none", definition_tool_cap(SimpleNamespace(tools=[])) is None)
    emit("delegation.defcap.missing_none", definition_tool_cap(SimpleNamespace()) is None)
    emit(
        "delegation.defcap.list",
        definition_tool_cap(SimpleNamespace(tools=["a", "b"])) == ["a", "b"],
    )
    merged_auth = merge_authority(
        {
            "tools": ["a", "b"],
            "max_mode": "full",
            "full_grant_sources": ["x"],
            "terminal_backend": "host",
        },
        {
            "tools": ["b", "c"],
            "max_mode": "ask",
            "full_grant_sources": ["x", "y"],
            "terminal_backend": "sandbox",
        },
    )
    emit("delegation.merge.tools", merged_auth["tools"] == ["b"])
    emit("delegation.merge.max_mode", merged_auth["max_mode"] == "ask")
    emit("delegation.merge.sources", merged_auth["full_grant_sources"] == ["x", "y"])
    emit("delegation.merge.terminal_backend", merged_auth["terminal_backend"] == "sandbox")
    merged_empty = merge_authority(
        {"tools": [], "max_mode": "workspace", "terminal_backend": "sandbox"}, None
    )
    emit(
        "delegation.merge.empty_overlay_preserves_base",
        merged_empty["tools"] == []
        and merged_empty["max_mode"] == "workspace"
        and merged_empty["terminal_backend"] == "sandbox",
    )
    emit(
        "delegation.merge.sandbox_base_pins",
        merge_authority(
            {"terminal_backend": "sandbox"}, {"terminal_backend": "host"}
        )["terminal_backend"]
        == "sandbox",
    )
    emit(
        "delegation.merge.other_key_override",
        merge_authority({"foo": 1}, {"bar": 2})["bar"] == 2,
    )

    def mode_cap_result(parent_authority, requested: str) -> str:
        try:
            check_mode_cap(parent_authority, requested)
            return "ok"
        except ApprovalDenied:
            return "denied"

    emit("delegation.mode.no_parent", mode_cap_result(None, "full") == "ok")
    emit(
        "delegation.mode.escalation_denied",
        mode_cap_result({"max_mode": "workspace"}, "full") == "denied",
    )
    emit(
        "delegation.mode.at_cap_ok",
        mode_cap_result({"max_mode": "workspace"}, "workspace") == "ok",
    )
    emit(
        "delegation.mode.unknown_cap_denies",
        mode_cap_result({"max_mode": "bogus"}, "workspace") == "denied",
    )
    emit(
        "delegation.mode.unknown_request_rank_zero",
        mode_cap_result({"max_mode": "ask"}, "bogus") == "ok",
    )

    # ── Resident grants, runtime mappings, batches, handoffs, desktop ───
    from datetime import datetime as _dt

    from machina.resident import batches as resident_batches
    from machina.resident import desktop as resident_desktop
    from machina.resident import project_handoffs
    from machina.resident import runtime as resident_runtime
    from machina.resident import store as resident_store
    from machina.resident.store import ResidentError

    base_scope = {"operations": ["file.read"], "sessions": ["s1"], "targets": ["a.py"]}

    def grant_rec(**kw):
        rec = {
            "revoked_at": None,
            "expires_at": None,
            "max_actions": None,
            "actions_used": 0,
            "scope": base_scope,
        }
        rec.update(kw)
        return rec

    def grant_ok(**kw):
        op = kw.pop("operation", "file.read")
        sid = kw.pop("session_id", "s1")
        target = kw.pop("target", "a.py")
        return resident_store.grant_allows(grant_rec(**kw), operation=op, session_id=sid, target=target)

    emit("resident.grant.allowed", grant_ok() is True)
    emit("resident.grant.revoked", grant_ok(revoked_at=_dt.now(UTC)) is False)
    emit("resident.grant.expired", grant_ok(expires_at=_dt.now(UTC) - timedelta(hours=1)) is False)
    emit("resident.grant.max_exhausted", grant_ok(max_actions=2, actions_used=2) is False)
    emit("resident.grant.max_remaining", grant_ok(max_actions=2, actions_used=1) is True)
    emit("resident.grant.op_mismatch", grant_ok(operation="file.write") is False)
    emit("resident.grant.session_mismatch", grant_ok(session_id="s2") is False)
    emit("resident.grant.target_mismatch", grant_ok(target="b.py") is False)
    emit(
        "resident.grant.wildcard",
        grant_ok(
            scope={"operations": ["*"], "sessions": [], "targets": []},
            operation="anything",
            session_id="s9",
            target="t",
        )
        is True,
    )
    emit(
        "resident.grant.empty_operations",
        grant_ok(scope={"operations": [], "sessions": ["*"], "targets": ["*"]}) is False,
    )
    emit("resident.grant.malformed_scope", grant_ok(scope="not-json") is False)
    emit("resident.email.valid", resident_store.valid_contact_email("ops@example.test") is True)
    emit(
        "resident.email.invalid_space",
        resident_store.valid_contact_email("bad email@example.test") is False,
    )
    emit("resident.email.invalid_none", resident_store.valid_contact_email(None) is False)
    emit(
        "resident.email.invalid_long",
        resident_store.valid_contact_email(("a" * 250) + "@b.co") is False,
    )
    emit(
        "resident.mode.auto_safe",
        resident_runtime._resident_session_mode({"autonomy_mode": "auto-safe"}) == "workspace",
    )
    emit(
        "resident.mode.full",
        resident_runtime._resident_session_mode({"autonomy_mode": "full"}) == "full",
    )
    emit(
        "resident.mode.ask",
        resident_runtime._resident_session_mode({"autonomy_mode": "ask"}) == "ask",
    )
    emit(
        "resident.mode.unknown",
        resident_runtime._resident_session_mode({"autonomy_mode": "bogus"}) == "ask",
    )
    emit(
        "resident.mode.missing_default",
        resident_runtime._resident_session_mode({}) == "workspace",
    )
    emit(
        "resident.project_tools_subset_coordinator",
        all(t in resident_runtime.COORDINATOR_TOOLS for t in resident_runtime.PROJECT_TOOLS),
    )
    emit("resident.coordinator_tool_count", len(resident_runtime.COORDINATOR_TOOLS))

    emit("batches.max_items", resident_batches.MAX_BATCH_ITEMS)
    emit("batches.max_item_bytes", resident_batches.MAX_BATCH_ITEM_BYTES)
    emit(
        "batches.idempotency.stable",
        resident_batches.idempotency_key({"a": 1, "b": 2})
        == resident_batches.idempotency_key({"b": 2, "a": 1}),
    )
    emit(
        "batches.idempotency.prefix",
        resident_batches.idempotency_key({"a": 1}, prefix="p:").startswith("p:"),
    )
    emit(
        "batches.idempotency.different",
        resident_batches.idempotency_key({"a": 1})
        != resident_batches.idempotency_key({"a": 2}),
    )

    async def batch_error(coro_factory) -> str:
        try:
            await coro_factory()
            return "ok"
        except Exception as exc:  # noqa: BLE001 - fixture records exception class
            return type(exc).__name__

    emit(
        "batches.create.blank_goal",
        asyncio.run(
            batch_error(lambda: resident_batches.create_batch("  ", [{"a": 1}]))
        )
        == "ValueError",
    )
    emit(
        "batches.create.no_items",
        asyncio.run(batch_error(lambda: resident_batches.create_batch("g", []))) == "ValueError",
    )
    emit(
        "batches.create.too_many",
        asyncio.run(
            batch_error(lambda: resident_batches.create_batch("g", [{} for _ in range(501)]))
        )
        == "ValueError",
    )
    emit(
        "batches.create.oversize_item",
        asyncio.run(
            batch_error(lambda: resident_batches.create_batch("g", [{"x": "a" * 65536}]))
        )
        == "ValueError",
    )
    emit(
        "batches.create.non_object_item",
        asyncio.run(
            batch_error(lambda: resident_batches.create_batch("g", ["not-object"]))
        )
        == "ValueError",
    )
    emit(
        "batches.finish.invalid_status",
        asyncio.run(
            batch_error(
                lambda: resident_batches.finish_item("not-a-uuid", status="bogus")
            )
        )
        == "ValueError",
    )
    emit(
        "batches.finish.invalid_uuid",
        asyncio.run(resident_batches.finish_item("not-a-uuid", status="done")) is False,
    )
    emit(
        "batches.resolve.invalid_prefix",
        asyncio.run(resident_batches.resolve_batch_id("bad!")) is None,
    )

    emit("handoffs.max_checks", project_handoffs.MAX_CHECKS)
    emit("handoffs.interval_seconds", project_handoffs.CHECK_INTERVAL_SECONDS)
    emit("handoffs.operations", ",".join(project_handoffs.OPERATIONS))

    from machina.core.exceptions import ToolError

    emit("desktop.keys.count", len(resident_desktop.KEYS))
    emit("desktop.keys.has_return", "return" in resident_desktop.KEYS)

    def desktop_result(fn) -> str:
        try:
            fn()
            return "ok"
        except ToolError:
            return "ToolError"
        except Exception as exc:  # noqa: BLE001
            return type(exc).__name__

    # Action/sequence spec validation is pure and host-independent; the
    # product guard (macOS-only delivery) is tested separately. Pin the
    # platform decision here so Linux CI exports the same golden fixtures.
    original_is_macos = resident_desktop.platform_support.is_macos
    resident_desktop.platform_support.is_macos = lambda: True

    emit(
        "desktop.action.valid",
        resident_desktop.action_spec({"bundle": "com.example.App", "label": "Save"})[
            "operation"
        ]
        == "tool.resident_desktop_press",
    )
    emit(
        "desktop.action.bad_bundle",
        desktop_result(
            lambda: resident_desktop.action_spec({"bundle": "nodot", "label": "Save"})
        )
        == "ToolError",
    )
    emit(
        "desktop.action.blank_label",
        desktop_result(
            lambda: resident_desktop.action_spec({"bundle": "com.example.App", "label": "   "})
        )
        == "ToolError",
    )
    emit(
        "desktop.action.secret_label",
        desktop_result(
            lambda: resident_desktop.action_spec(
                {"bundle": "com.example.App", "label": "sk-proj-abcdefghijklmnopqrstuvwx"}
            )
        )
        == "ToolError",
    )
    emit(
        "desktop.action.too_long_bundle",
        desktop_result(
            lambda: resident_desktop.action_spec(
                {"bundle": "com." + "a" * 160, "label": "Save"}
            )
        )
        == "ToolError",
    )

    def seq_result(args) -> str:
        return desktop_result(lambda: resident_desktop.sequence_spec(args))

    emit(
        "desktop.seq.valid_open_read",
        resident_desktop.sequence_spec(
            {"bundle": "com.example.App", "steps": [{"action": "open"}, {"action": "read", "waitMs": 100}]}
        )["operation"]
        == "tool.resident_desktop_run",
    )
    emit(
        "desktop.seq.valid_key",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "key", "key": "return"}]})
        == "ok",
    )
    emit(
        "desktop.seq.valid_click",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "click", "x": 10, "y": -10}]})
        == "ok",
    )
    emit(
        "desktop.seq.valid_scroll",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "scroll", "lines": -12}]})
        == "ok",
    )
    emit(
        "desktop.seq.valid_navigate",
        seq_result(
            {"bundle": "com.example.App", "steps": [{"action": "navigate", "url": "https://example.test/path"}]}
        )
        == "ok",
    )
    emit(
        "desktop.seq.valid_type",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "type", "text": "hello"}]})
        == "ok",
    )
    emit(
        "desktop.seq.reject_empty",
        seq_result({"bundle": "com.example.App", "steps": []}) == "ToolError",
    )
    emit(
        "desktop.seq.reject_nine",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "open"}] * 9}) == "ToolError",
    )
    emit(
        "desktop.seq.reject_read_not_last",
        seq_result(
            {"bundle": "com.example.App", "steps": [{"action": "read"}, {"action": "open"}]}
        )
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_unknown_key",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "key", "key": "cmd+s"}]})
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_click_bounds",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "click", "x": 32769, "y": 0}]})
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_scroll_zero",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "scroll", "lines": 0}]})
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_wait_ms",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "read", "waitMs": 2501}]})
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_bad_url",
        seq_result(
            {"bundle": "com.example.App", "steps": [{"action": "navigate", "url": "file:///etc/passwd"}]}
        )
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_long_type",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "type", "text": "a" * 241}]})
        == "ToolError",
    )
    emit(
        "desktop.seq.reject_extra_step_key",
        seq_result({"bundle": "com.example.App", "steps": [{"action": "open", "extra": 1}]})
        == "ToolError",
    )
    resident_desktop.platform_support.is_macos = original_is_macos

    # ── Evidence/request projection and context windows ─────────────────
    from machina.core import context_windows
    from machina.core import projection as evidence_projection
    from machina.core.models import ToolDefinition
    from machina.core.request_gate import _project_with_working_set
    from machina.core.request_projection import (
        ProjectionInput,
        ProjectionMessage,
        ProjectionPins,
        _validate,
        project_request,
    )

    def ev(content: str, *, protected: bool = False) -> dict:
        # Token estimate for dict rows is len(text)//4 (min 1); lengths below
        # are chosen so effective costs are explicit multiples of 4 chars.
        rec: dict = {"payload": {"content": content}}
        if protected:
            rec["chunk_type"] = "compression_summary"
        return rec

    deduped, removed = evidence_projection.dedupe_evidence(
        [ev("same text"), ev("same   text"), ev("other"), ev("   ")]
    )
    emit("evidence.dedupe.kept_count", len(deduped))
    emit("evidence.dedupe.removed", removed)
    emitted_entries = [ev("a" * 40), ev("b" * 40)]
    kept0, om0 = evidence_projection.select_evidence(emitted_entries, 0)
    emit("evidence.select.zero_budget_keeps_all", kept0 == emitted_entries and om0 == 0)
    protected_entry = ev("S" * 400, protected=True)
    kept1, om1 = evidence_projection.select_evidence(
        [protected_entry, ev("a" * 20), ev("b" * 200)], 20
    )
    emit(
        "evidence.select.protected_over_budget",
        len(kept1) == 1 and kept1[0] is protected_entry and om1 == 2,
    )
    kept2, om2 = evidence_projection.select_evidence([ev("x" * 400)], 10)
    emit("evidence.select.fallback_first", len(kept2) == 1 and om2 == 0)
    kept3, om3 = evidence_projection.select_evidence(
        [ev("a" * 24), ev("b" * 24), ev("c" * 16)], 10
    )
    emit(
        "evidence.select.packs_later_smaller",
        [e["payload"]["content"] for e in kept3] == ["a" * 24, "c" * 16] and om3 == 1,
    )
    kept4, dups4, om4 = evidence_projection.project_evidence(
        [ev("same"), ev("same"), ev("unique")], 0
    )
    emit("evidence.project.dedupe_zero_budget", len(kept4) == 2 and dups4 == 1 and om4 == 0)
    near_base = (
        "The production deployment uses PostgreSQL with pgvector and a Redis cache for traffic."
    )
    near_other = (
        "The production deployment uses PostgreSQL with pgvector and a Redis cache for load."
    )
    near_kept, near_removed = evidence_projection.suppress_near_duplicates(
        [ev(near_base), ev(near_other), protected_entry]
    )
    emit("evidence.near_dup.removed_count", near_removed)
    emit(
        "evidence.near_dup.protected_kept",
        any(e is protected_entry for e in near_kept),
    )

    def count_tokens(messages) -> int:
        total = 0
        for message in messages:
            content = message.get("content", "")
            total += max(1, len(str(content)) // 4)
        return total

    def pmsg(uid: str, role: str = "user", content: str = "x" * 40, **kw):
        return ProjectionMessage(unit_id=uid, role=role, content=content, **kw)

    def validation_result(inp) -> str:
        try:
            _validate(inp)
            return "ok"
        except ValueError:
            return "ValueError"

    base_inp = ProjectionInput(
        messages=(pmsg("u1"),),
        pins=ProjectionPins(),
        budget_tokens=100,
        count_tokens=count_tokens,
    )
    emit("request_projection.validate.ok", validation_result(base_inp) == "ok")
    emit(
        "request_projection.validate.negative_budget",
        validation_result(
            ProjectionInput(
                messages=(pmsg("u1"),),
                budget_tokens=-1,
                count_tokens=count_tokens,
            )
        )
        == "ValueError",
    )
    emit(
        "request_projection.validate.min_groups_zero",
        validation_result(
            ProjectionInput(
                messages=(pmsg("u1"),),
                budget_tokens=100,
                count_tokens=count_tokens,
                min_recent_groups=0,
            )
        )
        == "ValueError",
    )
    emit(
        "request_projection.validate.duplicate_id",
        validation_result(
            ProjectionInput(
                messages=(pmsg("u1"), pmsg("u1")),
                budget_tokens=100,
                count_tokens=count_tokens,
            )
        )
        == "ValueError",
    )
    emit(
        "request_projection.validate.invalid_role",
        validation_result(
            ProjectionInput(
                messages=(pmsg("u1", role="developer"),),
                budget_tokens=100,
                count_tokens=count_tokens,
            )
        )
        == "ValueError",
    )
    emit(
        "request_projection.validate.required_tool_calls",
        validation_result(
            ProjectionInput(
                messages=(
                    pmsg("u1", kind="required", tool_calls=({"id": "c1"},)),
                ),
                budget_tokens=100,
                count_tokens=count_tokens,
            )
        )
        == "ValueError",
    )
    emit(
        "request_projection.validate.tool_kind_required",
        validation_result(
            ProjectionInput(
                messages=(
                    pmsg("u1", role="tool", kind="required", tool_call_id="c1"),
                ),
                budget_tokens=100,
                count_tokens=count_tokens,
            )
        )
        == "ValueError",
    )
    emit(
        "request_projection.validate.provider_required_unknown",
        validation_result(
            ProjectionInput(
                messages=(pmsg("u1"),),
                pins=ProjectionPins(provider_required_blocks=("missing",)),
                budget_tokens=100,
                count_tokens=count_tokens,
            )
        )
        == "ValueError",
    )

    fit_inp = ProjectionInput(
        messages=(pmsg("u1", content="hi"),),
        pins=ProjectionPins(objective=("goal",)),
        budget_tokens=1000,
        count_tokens=count_tokens,
    )
    fit_res = project_request(fit_inp)
    emit(
        "request_projection.fit.ok",
        fit_res.refusal is None
        and fit_res.pinned_survived is True
        and len(fit_res.retained) >= 1
        and len(fit_res.omitted) == 0
        and fit_res.passes <= 24,
    )

    refusal_inp = ProjectionInput(
        messages=(pmsg("req", kind="required", content="R" * 400),),
        pins=ProjectionPins(),
        budget_tokens=5,
        count_tokens=count_tokens,
    )
    refusal_res = project_request(refusal_inp)
    emit(
        "request_projection.refusal.floor_over_budget",
        refusal_res.refusal is not None
        and refusal_res.planned_messages == ()
        and len(refusal_res.retained) == 0
        and len(refusal_res.omitted) == 1
        and refusal_res.pinned_survived is False,
    )

    optional_inp = ProjectionInput(
        messages=(
            pmsg("sys", role="system", content="S" * 80),
            pmsg("u1", role="user", content="U" * 80),
            pmsg("a1", role="assistant", content="A" * 80),
            pmsg("u2", role="user", content="V" * 80),
            pmsg("ret1", role="user", content="R" * 80, kind="retrieved", priority=0),
        ),
        pins=ProjectionPins(objective=("goal",)),
        budget_tokens=60,
        count_tokens=count_tokens,
        min_recent_groups=1,
    )
    optional_res = project_request(optional_inp)
    emit(
        "request_projection.optional.latest_retained",
        optional_res.refusal is None and "u2" in optional_res.retained,
    )
    emit(
        "request_projection.optional.omission_reasons",
        optional_res.refusal is None
        and any(o.reason in {"older_group_over_budget", "retrieved_over_budget"} for o in optional_res.omitted)
        and len(optional_res.retained) + len(optional_res.omitted) + len(optional_res.projected)
        == len(optional_inp.messages),
    )
    protected_inp = ProjectionInput(
        messages=(
            pmsg("sys", role="system", content="S" * 80),
            pmsg("prot", kind="history", content="P" * 80, protected=True),
            pmsg("u1", role="user", content="U" * 80),
            pmsg("u2", role="user", content="V" * 80),
        ),
        pins=ProjectionPins(),
        budget_tokens=40,
        count_tokens=count_tokens,
        min_recent_groups=1,
    )
    protected_res = project_request(protected_inp)
    emit(
        "request_projection.protected.retained",
        protected_res.refusal is None
        and "prot" in protected_res.retained
        and "u2" in protected_res.retained,
    )
    ws_inp = ProjectionInput(
        messages=(
            pmsg("old_user", role="user", content="A" * 40),
            pmsg("old_assistant", role="assistant", content="B" * 40),
            pmsg("new_user", role="user", content="C" * 40),
        ),
        pins=ProjectionPins(),
        budget_tokens=1000,
        count_tokens=count_tokens,
    )
    ws_res = _project_with_working_set(ws_inp, 100)
    emit(
        "request_projection.working_set.instructions_retained",
        ws_res.refusal is None
        and "old_user" in ws_res.retained
        and "new_user" in ws_res.retained,
    )

    emit("context_windows.default", context_windows.DEFAULT_CONTEXT_WINDOW)
    emit(
        "context_windows.unknown_default",
        context_windows.context_window_for("unknown-model-xyz", provider=None)
        == context_windows.DEFAULT_CONTEXT_WINDOW,
    )
    emit(
        "context_windows.turn_budget_matches",
        context_windows.turn_token_budget(
            "unknown-model-xyz", configured_budget=1, provider=None
        )
        == context_windows.context_window_for("unknown-model-xyz", provider=None),
    )
    emit(
        "context_windows.provider_name",
        context_windows._provider_name("OpenRouter") == "openrouter",
    )
    emit("context_windows.default_positive", context_windows.DEFAULT_CONTEXT_WINDOW > 0)

    # ── Tool projection, surface rules, catalog/self-model ──────────────
    from machina.core import capability_catalog, self_model, tool_projection
    from machina.core import tool_surface

    base_available = {"read_file", "terminal", "custom_tool", "tool_load", "computer"}
    tool_projection.reset_dynamic_tool_state()
    loaded_names, rejected_names = tool_projection.mark_tools_loaded(
        ["custom_tool", "missing"], base_available
    )
    emit(
        "tool_projection.load.accepted_rejected",
        loaded_names == ["custom_tool"] and rejected_names == ["missing"],
    )
    visible_after_load = tool_projection.currently_visible_tool_names(base_available)
    emit(
        "tool_projection.load.becomes_visible",
        "custom_tool" in visible_after_load and "missing" not in visible_after_load,
    )
    tool_projection.reset_dynamic_tool_state()
    deferred_names, deferred_rejected = tool_projection.mark_tools_deferred(
        ["custom_tool", "missing"], base_available
    )
    emit(
        "tool_projection.defer.accepted",
        deferred_names == ["custom_tool"]
        and deferred_rejected == ["missing"]
        and tool_projection.is_deferred_tool("custom_tool"),
    )
    emit(
        "tool_projection.defer.not_visible",
        "custom_tool" not in tool_projection.currently_visible_tool_names(base_available),
    )
    tool_projection.reset_dynamic_tool_state()
    tool_projection.set_dynamic_allowed_tools(["read_file"])
    loaded_restricted, _ = tool_projection.mark_tools_loaded(
        ["custom_tool", "read_file"], base_available
    )
    visible_restricted = tool_projection.currently_visible_tool_names(base_available)
    emit(
        "tool_projection.allowlist.enforced",
        loaded_restricted == ["read_file"]
        and "custom_tool" not in visible_restricted
        and "read_file" in visible_restricted,
    )

    defs = [
        ToolDefinition(
            name="read_file",
            description="x" * 200,
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "path prose"},
                },
                "required": ["path"],
            },
        ),
        ToolDefinition(name="custom_tool", description="y", parameters={}),
        ToolDefinition(name="tool_load", description="load", parameters={}),
    ]
    tool_projection.reset_dynamic_tool_state()
    active_names = [d.name for d in tool_projection.active_tool_definitions(defs)]
    emit("tool_projection.active.core_only", active_names == ["read_file", "tool_load"])
    emit(
        "tool_projection.active.fail_open_custom",
        [d.name for d in tool_projection.active_tool_definitions([defs[1]])] == ["custom_tool"],
    )
    compacted = tool_projection.compact_tool_definitions(defs)
    emit(
        "tool_projection.compact.names",
        [d.name for d in compacted] == ["read_file", "custom_tool", "tool_load"],
    )
    emit(
        "tool_projection.compact.desc_bounded",
        all(
            len(d.description) <= 80
            for d in compacted
            if d.name != "tool_load"
        ),
    )
    emit(
        "tool_projection.compact.schema_constraints",
        compacted[0].parameters["properties"]["path"]["type"] == "string"
        and "description" not in compacted[0].parameters["properties"]["path"]
        and compacted[0].parameters["required"] == ["path"],
    )
    emit(
        "tool_projection.compact.original_immutable",
        "description" in defs[0].parameters["properties"]["path"],
    )
    emit(
        "tool_projection.compact_description.bound",
        len(tool_projection.compact_description("word " * 100, 40)) <= 40,
    )

    agent = SimpleNamespace(
        delegated=True,
        resident_coordinator=False,
        allowed_tools=["read_file", "delegate", "resident_reply_worker", "learn_personality"],
        dynamic_tools=False,
    )
    surface_names = [d.name for d in tool_surface.visible_tool_definitions(agent)]
    emit(
        "tool_surface.delegated_hidden_rules",
        "delegate" not in surface_names
        and "learn_personality" not in surface_names
        and "resident_reply_worker" not in surface_names
        and "read_file" in surface_names,
    )

    counts = self_model.canonical_counts()
    emit("self_model.counts.tools", counts["tools"])
    emit("self_model.counts.tool_groups", counts["tool_groups"])
    emit("self_model.counts.providers", counts["providers"])
    emit("self_model.counts.surfaces", counts["surfaces"])
    emit("self_model.counts.mechanisms", counts["mechanisms"])
    emit("self_model.counts.playbooks", counts["playbooks"])
    emit("self_model.counts.modes", counts["modes"])
    emit("self_model.counts.workflows", counts["workflows"])
    emit("self_model.counts.route_roles", counts["route_roles"])
    emit("self_model.counts.agents", counts["agents"])
    emit("self_model.counts.specialist_agents", counts["specialist_agents"])
    emit("self_model.counts.core_agents", counts["core_agents"])
    emit("self_model.counts.ui_skins", counts["ui_skins"])
    emit("self_model.counts.slash_commands", counts["slash_commands"])
    emit("self_model.counts.cli_commands", counts["cli_commands"])
    emit("self_model.counts.cli_groups", counts["cli_groups"])
    emit(
        "self_model.counts.agents_sum",
        counts["agents"] == counts["core_agents"] + counts["specialist_agents"],
    )
    summary_payload = capability_catalog.catalog("summary")
    emit(
        "catalog.summary.valid",
        summary_payload["section"] == "summary"
        and len(summary_payload["tool_groups"]) == counts["tool_groups"]
        and summary_payload["counts"]["agents"] == counts["agents"],
    )

    def catalog_error(name: str) -> str:
        try:
            capability_catalog.catalog(name)
            return "ok"
        except ValueError:
            return "ValueError"

    emit("catalog.unknown_rejected", catalog_error("bogus-section") == "ValueError")
    emit(
        "catalog.sections.deep_present",
        "all" in capability_catalog.SECTIONS and "deep" in capability_catalog.SECTIONS,
    )
    emit(
        "catalog.index.offered",
        "Offered to this agent now: read_file"
        in capability_catalog.capability_index(offered={"read_file"}),
    )
    emit(
        "catalog.index.none",
        "Offered to this agent now: none" in capability_catalog.capability_index(),
    )
    emit(
        "self_model.tool_entries.count",
        len(self_model.tool_entries(limit=100)) == counts["tools"],
    )

    # ── Milestone 3: broker/tool-batch authority ─────────────────────────
    from machina.core import agent_factory, tool_authority

    def publish_authority_result(
        inherited, ambient, allowed, *, tool="read_file", coord=False, worker=None
    ):
        token = agent_factory.parent_authority_var.set(ambient)
        run = None
        try:
            kwargs = {
                "_authority": inherited,
                "allowed_tools": allowed,
                "resident_coordinator": coord,
            }
            if worker is not None:
                kwargs["resident_worker_tools"] = worker
            agent = SimpleNamespace(**kwargs)
            run = SimpleNamespace(tool_name=tool, merged={}, authority_token=None)
            tool_authority.publish_authority(agent, run)
            return run.merged
        except Exception as exc:  # noqa: BLE001 - fixture records exception class
            return type(exc).__name__
        finally:
            if run is not None and run.authority_token is not None:
                agent_factory.parent_authority_var.reset(run.authority_token)
            agent_factory.parent_authority_var.reset(token)

    basic_authority = publish_authority_result(
        {"tools": ["read_file", "write_file", "terminal"], "max_mode": "workspace"},
        {"tools": ["read_file", "write_file", "terminal"], "max_mode": "ask"},
        ["read_file", "write_file", "other"],
    )
    emit("broker.publish.basic_tools", basic_authority.get("tools") == ["read_file", "write_file"])
    emit("broker.publish.basic_max_mode", basic_authority.get("max_mode") == "ask")
    emit(
        "broker.publish.mode_escape_denied",
        publish_authority_result({"max_mode": "ask"}, {"max_mode": "full"}, None)
        == "ApprovalDenied",
    )
    coord_delegate = publish_authority_result(
        {"tools": ["terminal", "read_file"], "max_mode": "full"},
        {},
        ["read_file"],
        tool="delegate",
        coord=True,
        worker=["terminal"],
    )
    emit("broker.publish.coordinator_delegate_worker_cap", coord_delegate.get("tools") == ["terminal"])
    coord_direct = publish_authority_result(
        {"tools": ["terminal", "read_file"], "max_mode": "full"},
        {},
        ["read_file"],
        tool="read_file",
        coord=True,
        worker=["terminal"],
    )
    emit("broker.publish.coordinator_direct_allowed", coord_direct.get("tools") == ["read_file"])
    unrestricted_terminal = publish_authority_result(
        {"tools": ["terminal"], "max_mode": "workspace"}, {}, None
    )
    emit(
        "broker.publish.terminal_job_added",
        unrestricted_terminal.get("tools") == ["terminal", "terminal_job"],
    )
    sandbox_pin = publish_authority_result(
        {"tools": ["terminal"], "terminal_backend": "sandbox"},
        {"terminal_backend": "host"},
        ["terminal"],
    )
    emit("broker.publish.sandbox_pinned", sandbox_pin.get("terminal_backend") == "sandbox")

    from machina.core import tool_batch as tool_batch_mod
    from machina.core import tool_batch_guards as tool_batch_guards_mod

    emit("broker.constants.max_parallel", tool_batch_mod._MAX_PARALLEL_TOOLS)
    emit("broker.constants.timeout_default", int(tool_batch_mod._TOOL_TIMEOUT_DEFAULT))
    emit("broker.constants.terminal_cap", int(tool_batch_mod._TERMINAL_CAP))
    emit("broker.constants.preflight_timeout", int(tool_batch_mod._PREFLIGHT_TIMEOUT_SECONDS))
    emit("broker.constants.cancel_join_timeout", int(tool_batch_mod._CANCEL_JOIN_TIMEOUT_SECONDS))

    def timeout_result(name, args, initial=30):
        run = SimpleNamespace(tool_name=name, tool_args=args, timeout=initial)
        tool_batch_mod._set_tool_timeout(run, dict(args))
        return int(run.timeout)

    emit("broker.timeout.terminal_background", timeout_result("terminal", {"background": True}))
    emit("broker.timeout.terminal_clamp_high", timeout_result("terminal", {"timeout": 999}))
    emit("broker.timeout.terminal_clamp_low", timeout_result("terminal", {"timeout": 0}))
    emit("broker.timeout.compute_clamp_high", timeout_result("compute", {"timeout": 999}))
    emit("broker.timeout.compute_default", timeout_result("compute", {}))
    emit("broker.timeout.mcp_call", timeout_result("mcp_call", {"timeout": 59}))
    emit("broker.timeout.mcp_disconnect", timeout_result("mcp_disconnect", {}))
    emit("broker.timeout.other_unchanged", timeout_result("read_file", {}))

    old_tb_audit = tool_batch_mod.audit_log
    tool_batch_mod.audit_log = lambda *args, **kwargs: None
    try:
        session_uuid = uuid.uuid4()
        ex_restricted = tool_batch_mod.ToolBatchExecutor(
            SimpleNamespace(agent_id="a", allowed_tools=["read_file"])
        )
        ex_open = tool_batch_mod.ToolBatchExecutor(
            SimpleNamespace(agent_id="a", allowed_tools=None)
        )
        deny_agent = ex_restricted._denial_result("write_file", session_uuid, ["write_file"])
        deny_surface = ex_restricted._denial_result("read_file", session_uuid, ["terminal"])
        allow_restricted = ex_restricted._denial_result("read_file", session_uuid, None)
        deny_surface_open = ex_open._denial_result("read_file", session_uuid, ["terminal"])
        allow_open = ex_open._denial_result("write_file", session_uuid, None)
    finally:
        tool_batch_mod.audit_log = old_tb_audit
    emit(
        "broker.deny.agent_precedence",
        bool(deny_agent) and "not allowed for agent" in deny_agent,
    )
    emit(
        "broker.deny.surface_message",
        bool(deny_surface) and "not in the current tool surface" in deny_surface,
    )
    emit("broker.deny.allowed_none", allow_restricted is None)
    emit("broker.deny.surface_open", bool(deny_surface_open))
    emit("broker.deny.allow_open", allow_open is None)

    ensure_missing = {}
    changed_missing = tool_batch_guards_mod.ensure_typed_result(ensure_missing)
    emit("broker.ensure.missing_changed", changed_missing is True)
    emit(
        "broker.ensure.missing_text",
        ensure_missing.get("result") == "Error: tool 'tool' returned no textual result",
    )
    emit(
        "broker.ensure.missing_flags",
        ensure_missing.get("_failed") is True
        and ensure_missing.get("_completion_failed") is True,
    )
    ensure_existing = {"name": "read_file", "result": "ok"}
    changed_existing = tool_batch_guards_mod.ensure_typed_result(ensure_existing)
    emit("broker.ensure.existing_unchanged", changed_existing is False and ensure_existing["result"] == "ok")
    ensure_none = {"name": "read_file", "result": None}
    changed_none = tool_batch_guards_mod.ensure_typed_result(ensure_none)
    emit(
        "broker.ensure.none_normalized",
        changed_none is True
        and ensure_none["result"]
        == "Error: tool 'read_file' returned no textual result",
    )
    failure_timeout = {"name": "read_file"}
    tool_batch_guards_mod.normalize_completion_failure(
        failure_timeout, asyncio.TimeoutError(), log_exception=False
    )
    emit(
        "broker.failure.timeout_text",
        failure_timeout.get("result") == "Error: tool 'read_file' timed out",
    )
    emit(
        "broker.failure.flags",
        failure_timeout.get("_failed") is True
        and failure_timeout.get("_completion_failed") is True,
    )
    failure_generic = {"name": "read_file"}
    tool_batch_guards_mod.normalize_completion_failure(
        failure_generic, ValueError("bad"), log_exception=False
    )
    emit("broker.failure.generic_text", failure_generic.get("result") == "Error: bad")

    class _Completed:
        returncode = 2
        is_error = False
        delegation_status = "running"
        outcome_unknown = True

        def __str__(self):
            return "Error: boom"

    saved_run = SimpleNamespace(start=time.monotonic(), item={})
    tool_batch_guards_mod.save_tool_result(saved_run, _Completed())
    emit("broker.saved.result", saved_run.item.get("result") == "Error: boom")
    emit("broker.saved.failed_prefix", saved_run.item.get("_failed") is True)
    emit("broker.saved.returncode", saved_run.item.get("returncode") == 2)
    emit("broker.saved.outcome_unknown", saved_run.item.get("_outcome_unknown") is True)
    emit("broker.saved.delegation_status", saved_run.item.get("_delegation_status") == "running")
    saved_success = SimpleNamespace(start=time.monotonic(), item={})
    completed_ok = SimpleNamespace(returncode=None, is_error=False, delegation_status="")
    completed_ok.__str__ = lambda self: "ok"
    tool_batch_guards_mod.save_tool_result(saved_success, completed_ok)
    emit("broker.saved.success_not_failed", saved_success.item.get("_failed") is False)

    # ── Milestone 3: routing/playbooks/task descriptor ──────────────────
    from machina.core import capability_router, agent_routing, playbooks
    from machina.core import intent, task_descriptor
    from machina.core.routing import router as model_router

    def confidence_desc(tc, families, unresolved):
        return SimpleNamespace(task_class=tc, task_families=families, unresolved_fields=unresolved)

    emit(
        "routing.confidence.debug_full",
        round(capability_router._base_confidence("debug", "bug-fix", confidence_desc("debug", ["coding"], [])) * 100),
    )
    emit(
        "routing.confidence.debug_unresolved",
        round(
            capability_router._base_confidence(
                "debug", "bug-fix", confidence_desc("debug", ["coding"], ["task_family"])
            )
            * 100
        ),
    )
    emit(
        "routing.confidence.default_playbook",
        round(capability_router._base_confidence("other", "feature", confidence_desc("other", [], [])) * 100),
    )
    emit(
        "routing.confidence.empty_chat",
        round(capability_router._base_confidence("conversational", "", confidence_desc("conversational", [], ["task_family"])) * 100),
    )
    emit("routing.dedupe.order", ",".join(capability_router._dedupe(["a", "", "b", "a"])))
    emit("routing.add.existing", ",".join(capability_router._add(("a",), "b", "a")))
    emit("routing.profile.review_tools", ",".join(capability_router.ROUTE_TABLE["review"].tools))
    emit("routing.profile.review_agent", capability_router.ROUTE_TABLE["review"].agent)
    emit("routing.profile.design_skills", ",".join(capability_router.ROUTE_TABLE["design"].skills))
    emit("routing.profile.explore_readonly", "write_file" not in capability_router.ROUTE_TABLE["explore"].tools)

    for qname, prompt in (
        ("empty", ""),
        ("explain", "What can you do?"),
        ("read", "read the file README.md"),
        ("bug", "fix the bug in parser"),
        ("ambiguous", "fix it"),
    ):
        route = capability_router.route_prompt(prompt)
        emit(f"routing.route.{qname}.class", route.task_class)
        emit(f"routing.route.{qname}.playbook", route.playbook)
        emit(f"routing.route.{qname}.scope", route.scope)
        emit(f"routing.route.{qname}.ambiguous", route.ambiguous)
        emit(f"routing.route.{qname}.tools", ",".join(route.tools))

    score_cases = (
        ("a11y_basic", "accessibility", frozenset({"implementing"}), "a11y-architect", ()),
        ("a11y_capped", "accessibility a11y wcag screen reader", frozenset({"implementing"}), "a11y-architect", ()),
        ("core_empty", "", frozenset(), "harness", ()),
        ("multiword_declared", "inclusive design", frozenset(), "a11y-architect", ("reviewing",)),
    )
    for label, task_text, families, agent_name, declared in score_cases:
        total, hits, triggers, core = agent_routing.score_agent(task_text, families, agent_name, declared)
        emit(f"routing.agent.{label}.total", total)
        emit(f"routing.agent.{label}.hits", hits)
        emit(f"routing.agent.{label}.trigger", triggers)
        emit(f"routing.agent.{label}.core", core)

    for label, tokens, window in (
        ("zero_tokens", 0, 100),
        ("zero_window", 10, 0),
        ("exact_quarter", 25, 100),
        ("above_quarter", 26, 100),
        ("exact_six", 60, 100),
        ("above_six", 61, 100),
        ("exact_nine", 90, 100),
        ("above_nine", 91, 100),
    ):
        value = model_router._context_fit(SimpleNamespace(context_window=window), SimpleNamespace(context_tokens=tokens))
        emit(f"routing.context.{label}", round(value * 100))

    route_objs = [
        SimpleNamespace(
            available=True,
            transport="native",
            profile=SimpleNamespace(context_window=1000, provider="hermes", free=True, model="free1"),
        ),
        SimpleNamespace(
            available=True,
            transport="native",
            profile=SimpleNamespace(context_window=1000, provider="hermes", free=False, model="paid1"),
        ),
        SimpleNamespace(
            available=True,
            transport="native",
            profile=SimpleNamespace(context_window=1000, provider="openrouter", free=True, model="or1"),
        ),
        SimpleNamespace(
            available=True,
            transport="proxy",
            profile=SimpleNamespace(context_window=1000, provider="ollama", free=True, model="loc"),
        ),
        SimpleNamespace(
            available=False,
            transport="native",
            profile=SimpleNamespace(context_window=1000, provider="openrouter", free=False, model="off"),
        ),
    ]
    route_inv = SimpleNamespace(routes=route_objs)
    emit(
        "routing.eligible.native_count",
        len(
            model_router._eligible_routes(
                route_inv, SimpleNamespace(context_tokens=100, privacy="any"), allowed_transports=["native"]
            )
        ),
    )
    emit(
        "routing.eligible.local_only_count",
        len(
            model_router._eligible_routes(
                route_inv,
                SimpleNamespace(context_tokens=100, privacy="local-only"),
                allowed_transports=["native", "proxy"],
            )
        ),
    )
    hermes_models = [
        r.profile.model
        for r in model_router.prefer_free_hermes_routes(route_objs, "hermes", "x:free")
    ]
    emit("routing.free.hermes_models", ",".join(hermes_models))
    emit("routing.free.hermes_excludes_paid", hermes_models == ["free1", "or1", "loc", "off"])
    openrouter_models = [
        r.profile.model
        for r in model_router.prefer_free_hermes_routes(route_objs, "openrouter", "or1-free")
    ]
    emit("routing.free.openrouter_models", ",".join(openrouter_models))
    emit("routing.free.openrouter_free_only", openrouter_models == ["or1"])
    emit(
        "routing.free.paid_session_unfiltered",
        len(model_router.prefer_free_hermes_routes(route_objs, "openrouter", "paid")) == 5,
    )
    worker_cases = (
        ("single", "single_model", True, "subagents", None, 1),
        ("not_parallel", "multi_model", False, "subagents", None, 1),
        ("subagents", "multi_model", True, "subagents", None, 8),
        ("single_complexity", "multi_model", True, "single", None, 4),
        ("default", "multi_model", True, "moderate", None, 2),
        ("explicit_5", "multi_model", True, "subagents", 5, 5),
        ("explicit_clamped", "multi_model", True, "subagents", 100, 64),
    )
    for label, mode, par, comp, req, expected in worker_cases:
        value = model_router._auto_worker_count(
            SimpleNamespace(parallel=par, complexity=comp), mode, req
        )
        emit(f"routing.workers.{label}", value)
        emit(f"routing.workers.{label}.matches", value == expected)

    emit("routing.version.gpt", list(model_router._version_key("gpt-4o-mini")) == [-4, 0, 0, 0])
    emit("routing.version.sequence", list(model_router._version_key("m-4-2")) == [-4, -2, 0, 0])
    emit("routing.version.none", list(model_router._version_key("x")) == [0, 0, 0, 0])
    for tier in ("low", "balanced", "high"):
        inp, out, weight = model_router._TIER_BUDGET[tier]
        emit(f"routing.tier.{tier}.input", inp)
        emit(f"routing.tier.{tier}.output", out)
        emit(f"routing.tier.{tier}.weight", round(weight * 100))

    for tc in ("debug", "review-readonly", "learn-directory", "explain"):
        emit(f"routing.playbook.name.{tc}", playbooks.playbook_name_for(tc, "research sources"))
    emit("routing.playbook.implement_research", playbooks.playbook_name_for("implement", "research literature sources"))
    for label, text, expected in (
        ("research", "research literature sources", "research"),
        ("perf", "optimize performance latency", "perf"),
        ("explore", "explore architecture", "explore"),
        ("refactor", "refactor rename", "refactor"),
        ("design", "design ui", "design"),
        ("default", "ripple", "feature"),
    ):
        emit(f"routing.subclass.{label}", playbooks._subclass(text) == expected)
    emit("routing.scope.implement_readonly", task_descriptor._operation_scope("implement", ("read-only",)))
    emit("routing.scope.implement_mutating", task_descriptor._operation_scope("implement", ()))
    emit("routing.scope.explain_readonly", task_descriptor._operation_scope("explain", ()))
    emit("routing.scope.ambiguous_unknown", task_descriptor._operation_scope("ambiguous", ()))
    merged_prior, _, _ = task_descriptor._merge_constraints(None, "read-only")
    emit("routing.constraints.merge_readonly", ",".join(merged_prior))
    merged_released, released_set, _ = task_descriptor._merge_constraints(
        {"constraints": ["read-only", "no-edit"]}, "you can edit now"
    )
    emit("routing.constraints.merge_released", ",".join(merged_released))
    emit("routing.constraints.released_set", ",".join(sorted(released_set)))
    emit("routing.constraints.detect_readonly", ",".join(intent.detect_constraints("read-only please")))
    emit("routing.classify.debug", intent.classify_task("fix the bug in parser"))
    emit("routing.classify.explain", intent.classify_task("what can you do?"))

    # ── Milestone 3: line packing, reducers, text search, artifacts ─────
    from machina.core.line_pack import (
        LinePointer as ArtifactLinePointer,
        pack_lines,
        parse_pointer,
        pointer_line,
        truncate_lines_safe,
    )
    from machina.core import reducers as reducers_mod
    from machina.core import text_search as text_search_mod
    from machina.core import artifacts as artifacts_mod

    pack_source = ["alpha", "x" * 50, "tail"]
    packed_fixture = pack_lines(
        pack_source,
        46,
        pointer_for=lambda line: ArtifactLinePointer("artifact", "a", 0, len(line)) if len(line) == 50 else None,
    )
    emit("artifacts.line_pack.text_len", len(packed_fixture.text))
    emit("artifacts.line_pack.kept", packed_fixture.kept)
    emit("artifacts.line_pack.omitted", packed_fixture.omitted)
    emit("artifacts.line_pack.pointers", len(packed_fixture.pointers))
    emit("artifacts.line_pack.budget_bound", len(packed_fixture.text) <= 46)
    emit(
        "artifacts.line_pack.whole_lines",
        all(
            line in pack_source or line.startswith("[machina pointer:")
            for line in packed_fixture.text.splitlines()
        ),
    )
    pointer_fixture = ArtifactLinePointer("artifact", "abc", 12, 34)
    emit("artifacts.line_pack.pointer_line", pointer_line(pointer_fixture))
    parsed_pointer = parse_pointer(pointer_line(pointer_fixture))
    emit(
        "artifacts.line_pack.pointer_roundtrip",
        parsed_pointer == pointer_fixture,
    )
    trunc_source = "\n".join(f"line {index}" for index in range(5))
    trunc_9 = truncate_lines_safe(trunc_source, 9, disclosure="note")
    trunc_40 = truncate_lines_safe(trunc_source, 40, disclosure="note")
    emit("artifacts.line_pack.truncate_9_len", len(trunc_9))
    emit("artifacts.line_pack.truncate_40_len", len(trunc_40))
    emit("artifacts.line_pack.truncate_disclosure_intact", trunc_40.endswith("\nnote"))
    emit("artifacts.line_pack.truncate_disclosure_skipped", not trunc_9.endswith("note"))

    emit("artifacts.text_search.query", text_search_mod.build_or_tsquery("The Alpha alpha beta!"))
    emit("artifacts.text_search.stopwords_only", text_search_mod.build_or_tsquery("a an the"))
    emit(
        "artifacts.text_search.max_terms",
        text_search_mod.build_or_tsquery(" ".join(f"w{i}" for i in range(20))).count(" | "),
    )
    emit(
        "artifacts.text_search.normalize",
        text_search_mod.normalize_for_hash("  A   B\n C "),
    )

    pack_reducer_text, pack_reducer_dropped = reducers_mod._pack(
        [(2, "c"), (0, "a"), (0, "b")], 10, artifact_id="art", source_text="a\nb\nc"
    )
    emit("artifacts.reducers.pack_order", pack_reducer_text == "a\nb\nc")
    emit("artifacts.reducers.pack_dropped", pack_reducer_dropped)
    reducer_tests = reducers_mod._reduce_tests(
        "10 passed, 1 failed\nFAILED test_x.py::test_x\nE   assert 1 == 2\n", 100
    )
    emit(
        "artifacts.reducers.tests_priorities",
        reducer_tests is not None
        and reducer_tests[0] == (0, "[test run]")
        and any(priority == 1 and "FAILED" in line for priority, line in reducer_tests)
        and any(priority == 2 and line.startswith("E ") for priority, line in reducer_tests),
    )
    emit("artifacts.reducers.truncate_identity", reducers_mod._truncate_line("abc") == "abc")

    emit("artifacts.clean.token_trimmed", artifacts_mod._clean_token(" abc ", limit=3) == "abc")
    emit("artifacts.clean.token_empty", artifacts_mod._clean_token("", limit=3) is None)
    emit("artifacts.clean.token_long", artifacts_mod._clean_token("abcd", limit=3) is None)
    emit("artifacts.clean.flag_true", artifacts_mod._clean_flag(True) is True)
    emit("artifacts.clean.flag_nonnative", artifacts_mod._clean_flag("yes") is None)
    emit("artifacts.clean.count_zero", artifacts_mod._clean_count(0) == 0)
    emit("artifacts.clean.count_negative", artifacts_mod._clean_count(-1) is None)
    emit("artifacts.clean.count_bool_rejected", artifacts_mod._clean_count(True) is None)
    emit(
        "artifacts.disclosure.upstream",
        "already truncated" in artifacts_mod.artifact_disclosure("a1", 10, upstream_truncated=True),
    )
    emit(
        "artifacts.disclosure.incomplete",
        "itself incomplete" in artifacts_mod.artifact_disclosure("a1", 10, complete=False),
    )
    emit(
        "artifacts.disclosure.unverified",
        "unverified" in artifacts_mod.artifact_disclosure("a1", 10, complete=None),
    )
    emit(
        "artifacts.disclosure.exact",
        "exact original" in artifacts_mod.artifact_disclosure("a1", 10),
    )
    cursor_valid = artifacts_mod._decode_cursor(artifacts_mod._encode_cursor({"v": 1, "offset": 5}))
    emit("artifacts.cursor.valid", cursor_valid == {"v": 1, "offset": 5})
    cursor_results = []
    for bad_cursor in ("", "!!!", artifacts_mod._encode_cursor({"v": 2, "offset": 1})):
        try:
            artifacts_mod._decode_cursor(bad_cursor)
            cursor_results.append("ok")
        except artifacts_mod.ArtifactError as exc:
            cursor_results.append(exc.code)
    emit("artifacts.cursor.invalid_codes", ",".join(cursor_results))
    emit("artifacts.constants.max_read", artifacts_mod._MAX_READ_CHARS)
    emit("artifacts.constants.max_token", artifacts_mod._MAX_TOKEN_CHARS)
    emit("artifacts.constants.snippet", artifacts_mod._SNIPPET_CHARS)
    emit("artifacts.constants.max_rank_candidates", artifacts_mod._MAX_RANK_CANDIDATES)
    emit("artifacts.constants.search_scan_limit", artifacts_mod._SEARCH_SCAN_LIMIT)
    emit("artifacts.constants.max_search_scan", artifacts_mod._MAX_SEARCH_SCAN)
    emit("artifacts.constants.cursor_version", artifacts_mod._CURSOR_VERSION)

    # ── Milestone 3: RAG fusion / reranker / chunker ────────────────────
    from machina.rag.search import rrf_fuse
    from machina.rag.chunker import RecursiveCharacterTextSplitter, normalize_language
    from machina.rag import reranker as reranker_mod

    rag_chunks = {key: SimpleNamespace(id=key) for key in "abc"}
    fused = rrf_fuse(
        [(rag_chunks["a"], 0.9), (rag_chunks["b"], 0.8)],
        [(rag_chunks["b"], 0.7), (rag_chunks["c"], 0.6)],
    )
    emit("rag.rrf.order", ",".join(result.chunk.id for result in fused))
    emit("rag.rrf.count", len(fused))
    emit("rag.rrf.score_a", math.isclose(fused[0].rrf_score, 1.0 / 61.0, rel_tol=0, abs_tol=1e-12))
    emit("rag.rrf.score_b", math.isclose(fused[1].rrf_score, 1.0 / 61.0 + 1.0 / 62.0, rel_tol=0, abs_tol=1e-12))
    emit("rag.rrf.score_c", math.isclose(fused[2].rrf_score, 1.0 / 62.0, rel_tol=0, abs_tol=1e-12))
    emit("rag.rrf.both_scores", fused[1].dense_score == 0.8 and fused[1].sparse_score == 0.7)
    fused_weighted = rrf_fuse(
        [(rag_chunks["a"], 0.9), (rag_chunks["b"], 0.8)],
        [(rag_chunks["b"], 0.7), (rag_chunks["c"], 0.6)],
        dense_weight=2.0,
        keyword_weight=1.0,
    )
    emit(
        "rag.rrf.weighted",
        math.isclose(fused_weighted[0].rrf_score, 2.0 / 61.0, rel_tol=0, abs_tol=1e-12)
        and math.isclose(fused_weighted[1].rrf_score, 2.0 / 62.0 + 1.0 / 61.0, rel_tol=0, abs_tol=1e-12),
    )
    fused_dup = rrf_fuse([(rag_chunks["a"], 1.0), (rag_chunks["a"], 2.0)], [])
    emit(
        "rag.rrf.duplicate_accumulates",
        len(fused_dup) == 1
        and math.isclose(fused_dup[0].rrf_score, 1.0 / 61.0 + 1.0 / 62.0, rel_tol=0, abs_tol=1e-12)
        and fused_dup[0].dense_score == 2.0,
    )
    emit("rag.rrf.empty", rrf_fuse([], []) == [])

    emit("rag.chunker.lang_py", normalize_language("py"))
    emit("rag.chunker.lang_js_dot_upper", normalize_language(".JS"))
    emit("rag.chunker.lang_ts", normalize_language("TS"))
    emit("rag.chunker.lang_unknown", normalize_language("unknown"))
    splitter = RecursiveCharacterTextSplitter(chunk_size=20, chunk_overlap=5)
    chunk_fixture = splitter.split_text(
        "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau"
    )
    emit("rag.chunker.chunk_count", len(chunk_fixture))
    emit(
        "rag.chunker.indices_contiguous",
        [chunk.index for chunk in chunk_fixture] == list(range(len(chunk_fixture))),
    )
    emit(
        "rag.chunker.all_bounded",
        all(len(chunk.text) <= 80 for chunk in chunk_fixture),
    )
    emit("rag.chunker.tokens_floor", splitter._estimate_tokens("abcdefgh") == 2)

    old_rerank_config = reranker_mod._config_value
    old_rerank_available = reranker_mod.reranker_available
    try:
        def reranker_choice(config_map, available):
            reranker_mod._config_value = lambda key, default="": config_map.get(key, default)
            reranker_mod.reranker_available = lambda: available
            settings = reranker_mod.resolve_reranker_selection()
            return settings.kind, bool(settings.reason)

        emit("rag.rerank.none_selected", reranker_choice({"reranker_backend": "none"}, False) == ("none", True))
        emit("rag.rerank.cohere_no_key", reranker_choice({"reranker_backend": "cohere"}, False) == ("none", True))
        emit(
            "rag.rerank.cohere_with_key",
            reranker_choice({"reranker_backend": "cohere", "cohere_api_key": "k"}, False) == ("cohere", False),
        )
        emit("rag.rerank.local_unavailable", reranker_choice({"reranker_backend": "local"}, False) == ("none", True))
        emit("rag.rerank.local_available", reranker_choice({"reranker_backend": "local"}, True) == ("local", False))
        emit("rag.rerank.http_no_url", reranker_choice({"reranker_backend": "http"}, False) == ("none", True))
        emit(
            "rag.rerank.http_with_url",
            reranker_choice({"reranker_backend": "http", "reranker_http_url": "http://localhost"}, False)
            == ("http", False),
        )
        emit("rag.rerank.auto_local_first", reranker_choice({"reranker_backend": "auto"}, True) == ("local", False))
        emit(
            "rag.rerank.auto_cohere_fallback",
            reranker_choice({"reranker_backend": "auto", "cohere_api_key": "k"}, False) == ("cohere", False),
        )
        emit("rag.rerank.auto_none", reranker_choice({"reranker_backend": "auto"}, False) == ("none", True))
        emit("rag.rerank.unknown_backend", reranker_choice({"reranker_backend": "bogus"}, False) == ("none", True))

        def timeout_value(raw):
            reranker_mod._config_value = (
                lambda key, default="": raw if key == "reranker_timeout" else default
            )
            return reranker_mod._configured_timeout()

        emit("rag.rerank.timeout_zero_default", timeout_value("0") == 10.0)
        emit("rag.rerank.timeout_value", timeout_value("15") == 15.0)
        emit("rag.rerank.timeout_bad_default", timeout_value("bad") == 10.0)
    finally:
        reranker_mod._config_value = old_rerank_config
        reranker_mod.reranker_available = old_rerank_available

    identity_out = asyncio.run(
        reranker_mod.IdentityReranker().rerank("q", ["a", "b", "c"], top_k=2)
    )
    emit(
        "rag.rerank.identity",
        [(item.index, item.score, item.text) for item in identity_out]
        == [(0, None, "a"), (1, None, "b")],
    )

    # ── Milestone 3: platform contract / questions / config helpers ─────
    from machina.platform import contract as platform_contract

    emit("protocol.contract.resolve_session_prompt", platform_contract.resolve_operation("session.prompt"))
    emit("protocol.contract.resolve_approval_reply", platform_contract.resolve_operation("approval.reply"))
    emit("protocol.contract.passthrough_native", platform_contract.resolve_operation("prompt.submit"))
    emit("protocol.contract.passthrough_unknown", platform_contract.resolve_operation("bogus.method"))
    emit("protocol.contract.core_count", len(platform_contract.CORE_OPERATIONS))
    try:
        platform_contract.canonical_operation("   ")
        emit("protocol.contract.empty_rejected", False)
    except platform_contract.ContractError:
        emit("protocol.contract.empty_rejected", True)

    from machina.core.questions import (
        QuestionBroker,
        PendingQuestion,
        MAX_OPTIONS,
        MAX_QUESTION_CHARS,
    )
    from machina.core.config import DEFAULTS as CONFIG_DEFAULTS
    from machina.core.config import _validate_value, is_configured_secret

    emit("protocol.questions.max_question_chars", MAX_QUESTION_CHARS)
    emit("protocol.questions.max_options", MAX_OPTIONS)

    async def question_fixture():
        out = {}
        broker = QuestionBroker()
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        pending = PendingQuestion(
            "r1",
            "worker",
            "owner",
            future,
            {"allowOther": False, "options": [{"label": "Work"}, {"label": "Personal"}]},
        )
        broker._pending["r1"] = pending
        out["can_owner"] = broker.can_answer("owner", "worker", "r1")
        out["can_wrong_owner"] = broker.can_answer("other", "worker", "r1")
        out["can_wrong_session"] = broker.can_answer("owner", "other", "r1")
        out["answer_other"] = broker.answer("worker", "r1", "Other")
        out["answer_label"] = broker.answer("worker", "r1", "Work")
        out["can_after"] = broker.can_answer("owner", "worker", "r1")
        broker2 = QuestionBroker()
        broker2.bind("s", lambda payload: None)
        out["empty_error"] = (
            await broker2.ask("s", "  ", ["A", "B"])
            == "Error: ask_user requires a non-empty question."
        )
        out["long_error"] = (
            await broker2.ask("s", "x" * 2001, ["A", "B"])
            == f"Error: question is too long (max {MAX_QUESTION_CHARS} characters)."
        )
        out["one_option_error"] = (
            await broker2.ask("s", "Q", ["A"])
            == "Error: ask_user needs at least two distinct options."
        )
        out["duplicate_option_error"] = (
            await broker2.ask("s", "Q", ["A", "A"])
            == "Error: ask_user needs at least two distinct options."
        )
        task = asyncio.create_task(broker2.ask("s", "Q", ["A", "B", "C", "D", "E", "F", "G", "H"]))
        await asyncio.sleep(0)
        pending_list = list(broker2._pending.values())
        out["truncated_options"] = len(pending_list[0].payload["options"]) if pending_list else -1
        broker2.cancel_session("s")
        cancelled_result = await task
        out["cancel_contains"] = "cancelled" in cancelled_result
        return out

    question_results = asyncio.run(question_fixture())
    for key, value in question_results.items():
        emit(f"protocol.questions.{key}", value)

    emit("protocol.config.secret_placeholder", is_configured_secret("sk-..."))
    emit("protocol.config.secret_real", is_configured_secret(" sk-real "))
    emit("protocol.config.secret_space", is_configured_secret(" "))
    emit("protocol.config.secret_none", is_configured_secret(None))
    for effort in ("low", "NONE", "off", "xhigh"):
        emit(f"protocol.config.effort.{effort.lower()}", _validate_value("reasoning_effort", effort))
    try:
        _validate_value("reasoning_effort", "bogus")
        emit("protocol.config.effort.bogus_rejected", False)
    except ValueError:
        emit("protocol.config.effort.bogus_rejected", True)
    bool_key = next(key for key, value in CONFIG_DEFAULTS.items() if isinstance(value, bool))
    emit(
        "protocol.config.bool_yes",
        _validate_value(bool_key, "yes") is True,
    )
    emit(
        "protocol.config.bool_off",
        _validate_value(bool_key, "off") is False,
    )
    try:
        _validate_value(bool_key, "maybe")
        emit("protocol.config.bool_maybe_rejected", False)
    except ValueError:
        emit("protocol.config.bool_maybe_rejected", True)
    try:
        _validate_value("max_tokens", 0)
        emit("protocol.config.int_zero_rejected", False)
    except ValueError:
        emit("protocol.config.int_zero_rejected", True)
    emit("protocol.config.int_max_ok", _validate_value("max_tokens", 32768) == 32768)

    # ── Milestone 4: turn lifecycle / steering / budgets ─────────────────
    from machina.core import turn_rails, repair_gate, steering, token_budget
    from machina.core import task_run, react_phases, turn_flow, turn_state

    class _Budget:
        def __init__(self, deadline, token):
            self._deadline = deadline
            self._token = token
        def deadline_exceeded(self):
            return self._deadline
        def token_budget_exceeded(self, total_tokens):
            return self._token

    class _StopReason:
        def __init__(self, reason):
            self._reason = reason
        def stop_reason(self, *, turns=None, tool_calls=None):
            return self._reason

    def stop_case(deadline, token, task_reason, exploration_reason):
        stop = turn_rails.select_stop(
            budget=_Budget(deadline, token),
            task_run=_StopReason(task_reason),
            exploration=SimpleNamespace(stop_reason=lambda: exploration_reason),
            total_tokens=0,
            iteration=1,
            tool_calls=0,
        )
        return "none" if stop is None else stop.kind

    emit("turn.stop.deadline", stop_case(True, True, "task", "explore"))
    emit("turn.stop.token", stop_case(False, True, "task", "explore"))
    emit("turn.stop.task_run", stop_case(False, False, "task", "explore"))
    emit("turn.stop.exploration_kind", stop_case(False, False, None, "explore"))
    emit("turn.stop.none", stop_case(False, False, None, None))

    old_deadline_env = os.environ.get("MACHINA_REPAIR_DEADLINE_SECONDS")
    try:
        os.environ.pop("MACHINA_REPAIR_DEADLINE_SECONDS", None)
        emit("turn.deadline.default", int(repair_gate.repair_deadline_seconds()))
        os.environ["MACHINA_REPAIR_DEADLINE_SECONDS"] = "bad"
        emit("turn.deadline.bad_default", int(repair_gate.repair_deadline_seconds()))
        os.environ["MACHINA_REPAIR_DEADLINE_SECONDS"] = "-5"
        emit("turn.deadline.clamp_low", int(repair_gate.repair_deadline_seconds()))
        os.environ["MACHINA_REPAIR_DEADLINE_SECONDS"] = "999999"
        emit("turn.deadline.clamp_high", int(repair_gate.repair_deadline_seconds()))
        os.environ["MACHINA_REPAIR_DEADLINE_SECONDS"] = "10"
        emit(
            "turn.deadline.exceeded_repair",
            repair_gate.repair_deadline_exceeded(100.0, "fix the bug in parser", now=110.0),
        )
        emit(
            "turn.deadline.not_exceeded",
            repair_gate.repair_deadline_exceeded(100.0, "fix the bug in parser", now=109.0)
            is False,
        )
        emit(
            "turn.deadline.non_repair_ignored",
            repair_gate.repair_deadline_exceeded(100.0, "write a poem", now=1000.0) is False,
        )
    finally:
        if old_deadline_env is None:
            os.environ.pop("MACHINA_REPAIR_DEADLINE_SECONDS", None)
        else:
            os.environ["MACHINA_REPAIR_DEADLINE_SECONDS"] = old_deadline_env

    old_clean = repair_gate.workspace_is_clean
    try:
        repair_gate.workspace_is_clean = lambda workspace=None: True
        emit(
            "turn.nudge.repair_clean",
            repair_gate.should_nudge_repair("fix the bug in parser", nudges=0),
        )
        emit(
            "turn.nudge.repair_once",
            repair_gate.should_nudge_repair("fix the bug in parser", nudges=1) is False,
        )
        repair_gate.workspace_is_clean = lambda workspace=None: False
        emit(
            "turn.nudge.repair_dirty",
            repair_gate.should_nudge_repair("fix the bug in parser", nudges=0) is False,
        )
    finally:
        repair_gate.workspace_is_clean = old_clean
    verification_ok = [{"tool": "browser_verify", "outcome": "ok", "result_preview": '{"ok": true}'}]
    verification_failed = [{"tool": "browser_verify", "outcome": "failed", "result_preview": '{"ok": true}'}]
    emit("turn.verify.evidence_browser_ok", repair_gate.has_verification_evidence(verification_ok))
    emit("turn.verify.evidence_browser_failed", repair_gate.has_verification_evidence(verification_failed) is False)
    emit(
        "turn.verify.nudge_repair_without_evidence",
        repair_gate.should_nudge_verification("fix the bug in parser", [], nudges=0),
    )
    emit(
        "turn.verify.nudge_blocked_by_evidence",
        repair_gate.should_nudge_verification("fix the bug in parser", verification_ok, nudges=0)
        is False,
    )
    emit(
        "turn.verify.nudge_once",
        repair_gate.should_nudge_verification("fix the bug in parser", [], nudges=1) is False,
    )

    emit("turn.steer.clean_text", steering.clean_text("  hello  ") == "hello")
    steer_invalid = []
    for text in ("", "   ", "x" * 20001):
        try:
            steering.clean_text(text)
            steer_invalid.append("ok")
        except ValueError:
            steer_invalid.append("ValueError")
    emit("turn.steer.clean_text_invalid", ",".join(steer_invalid))
    inbox = steering.SteeringInbox(uuid.uuid4())
    for index in range(32):
        inbox.add(f"message {index}")
    try:
        inbox.add("overflow")
        steer_overflow = False
    except ValueError:
        steer_overflow = True
    emit("turn.steer.queue_cap_32", steer_overflow)
    emit("turn.steer.pending_inmemory", inbox.pending())
    inbox.durable = True
    inbox.owner_token = "owner"
    inbox.items = [steering.SteeringItem("id1", "other", "other-owner")]
    emit("turn.steer.durable_pending_other_owner", inbox.pending() is False)
    snapshot = inbox.snapshot()
    emit("turn.steer.snapshot_retained", snapshot == [{"id": "id1", "text": "other", "retained": True}])
    emit("turn.steer.drain_wrong_session", inbox.drain(uuid.uuid4()) == [] and len(inbox.items) == 1)
    drained = inbox.drain(inbox.session_id)
    emit("turn.steer.drain_matching", len(drained) == 1 and len(inbox.items) == 0)

    def pressure_case(total, budget=100):
        return (
            token_budget.repair_token_pressure(total, "fix the bug", budget=budget),
            token_budget.repair_token_budget_exceeded(total, "fix the bug", budget=budget),
            token_budget.stale_tool_result_chars(total, "fix the bug", budget=budget),
        )

    for label, total in (("low", 50), ("soft", 75), ("high", 90), ("exceeded", 100)):
        p, exceeded, stale = pressure_case(total)
        emit(f"turn.budget.{label}.pressure", round(p * 100))
        emit(f"turn.budget.{label}.exceeded", exceeded)
        emit(f"turn.budget.{label}.stale", "none" if stale is None else stale)
    emit(
        "turn.budget.non_repair_zero",
        token_budget.repair_token_pressure(1000, "hello", budget=100) == 0.0,
    )
    emit(
        "turn.budget.disabled_band",
        token_budget.stale_tool_result_chars(1000, "fix the bug", budget=0) is None,
    )
    emit("turn.budget.bounded_clamp_low", token_budget.bounded_env_int("NO_SUCH_ENV_XYZ", 50, 100))
    old_bounded = os.environ.get("NO_SUCH_ENV_XYZ")
    try:
        os.environ["NO_SUCH_ENV_XYZ"] = "999"
        emit("turn.budget.bounded_clamp_high", token_budget.bounded_env_int("NO_SUCH_ENV_XYZ", 50, 100))
        os.environ["NO_SUCH_ENV_XYZ"] = "-3"
        emit("turn.budget.bounded_clamp_low_env", token_budget.bounded_env_int("NO_SUCH_ENV_XYZ", 50, 100))
    finally:
        if old_bounded is None:
            os.environ.pop("NO_SUCH_ENV_XYZ", None)
        else:
            os.environ["NO_SUCH_ENV_XYZ"] = old_bounded

    policy = task_run.TaskRunPolicy("fix the bug", max_turns=2, max_tool_calls=10)
    first_final = policy.begin_final_answer(turns=2, tool_calls=0)
    second_final = policy.begin_final_answer(turns=3, tool_calls=0)
    emit("turn.policy.final_once", first_final is True and second_final is False)
    policy_loop = task_run.TaskRunPolicy("fix the bug", max_turns=2)
    policy_loop.repeated_failure = True
    emit(
        "turn.policy.final_blocked_by_loop",
        policy_loop.begin_final_answer(turns=5, tool_calls=0) is False,
    )
    emit("turn.policy.stop_reason_none", policy.stop_reason() is None)
    policy_phase = task_run.TaskRunPolicy("fix the bug")
    policy_phase.reproduced = True
    phase_reproduce = policy_phase.phase
    policy_phase.edited = True
    phase_edit = policy_phase.phase
    policy_phase.verified = True
    phase_verify = policy_phase.phase
    emit("turn.policy.phase_order", phase_reproduce == "reproduce" and phase_edit == "edit" and phase_verify == "verify")
    policy_force = task_run.TaskRunPolicy("fix the bug", force_edit_turns=2)
    policy_force.active = True
    policy_force.lean_tools = True
    policy_force.turns_without_source_edit = 2
    emit("turn.policy.force_edit", policy_force.force_edit)
    emit("turn.policy.force_edit_tools", policy_force.allowed_tool_names() == frozenset({"write_file"}))
    exploration = task_run.ExplorationPolicy("")
    exploration.active = True
    exploration.max_listing_calls = 2
    exploration.listing_calls = 2
    nudge_first = exploration.take_nudge()
    exploration.observe([{"tool": "list_files", "args": {}}])
    exploration.note_answer_step()
    emit(
        "turn.exploration.listing_cap",
        nudge_first is not None and exploration.exhausted and exploration.stop_reason() is not None,
    )
    exploration._reset_listing_burst()
    emit(
        "turn.exploration.reset",
        exploration.listing_calls == 0 and exploration.exhausted is False and exploration.answer_steps == 0,
    )
    counters = turn_state.TurnState(
        uuid.uuid4(), [], [], task_run.TaskRunPolicy("fix the bug"),
        turn_state.TurnBudget("fix the bug", 0.0, 0.0, 0),
    )
    counters.record_usage({"total_tokens": 7})
    counters.record_tokens(5)
    counters.advance_iteration()
    emit("turn.state.counters", counters.total_tokens == 12 and counters.iteration == 1)
    emit("turn.react.max_recoveries", react_phases.MAX_STREAM_RECOVERIES)
    pauses = turn_flow.collect_pauses([
        {"needs_approvals": [{"request_id": "r1"}], "needs_approval": {"request_id": "x"}},
        {"needs_approval": {"request_id": "r2"}},
        {"needs_approval": {"request_id": ""}},
        {"needs_approvals": [None, {"request_id": "r3"}]},
    ])
    emit("turn.flow.pauses", [pause["request_id"] for pause in pauses] == ["r1", "r2", "r3"])

    # ── Milestone 4: context chunking / assembler / archive ─────────────
    from machina.core import chunking, prompt_archive
    from machina.core import assembler as assembler_mod
    from machina.core import context_windows as cw

    emit("context.chunk.target_default", chunking.TARGET_CHARS)
    emit("context.chunk.hard_default", chunking.HARD_MAX_CHARS)
    emit("context.chunk.heading_path", chunking.heading_path_text(("Guide", "Install")) == "Guide > Install")
    chunk_source = "# Guide\n\nIntro line.\n\n## Install\n\n```python\nprint(1)\n```\n\nRun it.\n" + ("line " + "x" * 200 + "\n") * 10
    chunks = chunking.chunk_text(chunk_source, target_chars=300, hard_max_chars=600)
    emit("context.chunk.exact_offsets", all(chunk_source[c.char_start:c.char_end] == c.content for c in chunks))
    emit("context.chunk.contiguous", all(chunks[i].char_end == chunks[i + 1].char_start for i in range(len(chunks) - 1)))
    emit("context.chunk.cover", chunks[0].char_start == 0 and chunks[-1].char_end == len(chunk_source))
    emit("context.chunk.heading_paths", any(c.heading_path == ("Guide", "Install") for c in chunks))
    emit("context.chunk.fence_whole", any("print(1)" in c.content and "```" in c.content for c in chunks))

    emit("context.tokens.empty", assembler_mod._fallback_token_count("") == 0)
    emit("context.tokens.ascii_1", assembler_mod._fallback_token_count("a") == 1)
    emit("context.tokens.ascii_8", assembler_mod._fallback_token_count("abcdefgh") == 2)
    emit("context.tokens.cjk_weight", assembler_mod._char_quarter_tokens("日") == 4)
    prefix = assembler_mod._fallback_prefix("abcdefghij", 2)
    emit("context.tokens.prefix_bound", assembler_mod._fallback_token_count(prefix) <= 2 and prefix.startswith("abcdefgh"))

    queries = prompt_archive.archive_queries('Check "deployment pipeline" in src/app.py and how it works', limit=4)
    emit("context.archive.query_limit", len(queries) <= 4)
    emit("context.archive.query_contains_quoted", any("deployment pipeline" in q for q in queries))

    class _Hit:
        def __init__(self, ident, text):
            self.id = ident
            self.payload = {"content": text}
        def __repr__(self):
            return self.id
        def __str__(self):
            return self.id

    hit_a = _Hit("a", "alpha evidence")
    hit_b = _Hit("b", "beta evidence")
    hit_c = _Hit("c", "gamma evidence")
    merged = prompt_archive.merge_archive_hits(
        [[(hit_a, 0.5), (hit_b, 1.0)], [(hit_a, 0.4), (hit_c, 2.0)]],
        excluded_ids={"c"},
        max_items=4,
        max_chars=6000,
    )
    emit("context.archive.merge_order", [chunk.id for chunk, _ in merged] == ["a", "b"])
    merge_all = prompt_archive.merge_archive_hits(
        [[(hit_a, 0.5), (hit_b, 1.0)], [(hit_a, 0.4), (hit_c, 2.0)]], max_items=2, max_chars=6000
    )
    emit("context.archive.merge_agreement_first", [chunk.id for chunk, _ in merge_all] == ["a", "c"])
    emit("context.archive.merge_agreement_bonus", math.isclose(merge_all[0][1], 0.95, abs_tol=1e-12))
    emit("context.archive.merge_single_item_over_budget",
         len(prompt_archive.merge_archive_hits([[(hit_a, 1.0)]], max_items=2, max_chars=1)) == 1)
    emit(
        "context.archive.merge_excluded_digest",
        prompt_archive.merge_archive_hits(
            [[(hit_a, 1.0)]], excluded_digests={prompt_archive.text_digest("alpha   evidence")}
        )
        == [],
    )
    emit("context.windows.provider_name", cw._provider_name("OpenRouter") == "openrouter")
    emit("context.windows.provider_none", cw._provider_name(None) == "")
    emit("context.windows.unknown_default", cw.context_window_for("unknown-model-xyz") == cw.DEFAULT_CONTEXT_WINDOW)
    emit("context.windows.gpt4o", cw.context_window_for("gpt-4o") == 128000)
    emit("context.windows.longest_key", cw.context_window_for("mistral-small-latest") == 262144)
    emit("context.windows.legacy_ignored", cw.turn_token_budget("unknown-model-xyz", 5) == cw.DEFAULT_CONTEXT_WINDOW)

    # ── Milestone 4: jobs / cron / scripts / shell jobs ─────────────────
    from datetime import UTC as _UTC, datetime as _DateTime
    from machina.core import cron as cron_mod
    from machina.core import job_scripts, shell_jobs, background_tasks
    from machina.core.turn_rails import STOP_TASK_RUN

    emit("jobs.cron.field_step", sorted(cron_mod._field("*/15", 0, 59)) == [0, 15, 30, 45])
    emit("jobs.cron.field_range_step", sorted(cron_mod._field("10-20/5", 0, 59)) == [10, 15, 20])
    for label, field_text, lo, hi in (
        ("out_high", "60", 0, 59),
        ("out_low", "-1", 0, 59),
        ("reversed", "10-5", 0, 59),
        ("zero_step", "*/0", 0, 59),
    ):
        try:
            cron_mod._field(field_text, lo, hi)
            rejected = False
        except ValueError:
            rejected = True
        emit(f"jobs.cron.field.{label}_rejected", rejected)
    cron_after = _DateTime(2026, 1, 1, 0, 0, tzinfo=_UTC)
    emit("jobs.cron.next.minute", cron_mod.next_cron_time("* * * * *", cron_after).isoformat())
    emit("jobs.cron.next.step", cron_mod.next_cron_time("*/15 9-10 * * *", _DateTime(2026, 1, 1, 9, 7, tzinfo=_UTC)).isoformat())
    emit("jobs.cron.next.dom_dow_or", cron_mod.next_cron_time("0 0 13 * 5", cron_after).day == 2)
    try:
        cron_mod.next_cron_time("* * * * *", _DateTime(2026, 1, 1, 0, 0))
        naive_rejected = False
    except ValueError:
        naive_rejected = True
    emit("jobs.cron.naive_rejected", naive_rejected)
    emit("jobs.cron.max_search_days", 8 * 366 + 1)

    scripts_dir = Path(tempfile.mkdtemp(prefix="machina-admin-scripts-"))
    scripts_dir.mkdir(parents=True, exist_ok=True)
    (scripts_dir / "ok.py").write_text("print('ok')\n", encoding="utf-8")
    (scripts_dir / ".script-policy.json").write_text(
        '{"version": 1, "scripts": {"ok.py": []}}', encoding="utf-8"
    )
    old_scripts = os.environ.get("MACHINA_SCRIPTS_DIR")
    try:
        os.environ["MACHINA_SCRIPTS_DIR"] = str(scripts_dir)
        emit("jobs.script.resolve_ok", job_scripts.resolve_script_path("ok.py").name == "ok.py")
        for label, bad in (
            ("absolute", str(scripts_dir / "ok.py")),
            ("escape", "../escape.py"),
            ("extension", "bad.txt"),
            ("missing", "missing.py"),
        ):
            try:
                job_scripts.resolve_script_path(bad)
                rejected = False
            except ValueError:
                rejected = True
            emit(f"jobs.script.resolve_{label}_rejected", rejected)
        review = job_scripts.review_script("ok.py")
        emit("jobs.script.review_ok", review.content == b"print('ok')\n" and review.dependencies == ())
        emit("jobs.script.constants", job_scripts.SCRIPT_TIMEOUT_SECONDS == 30.0 and job_scripts.MAX_SCRIPT_OUTPUT_BYTES == 65536)
    finally:
        if old_scripts is None:
            os.environ.pop("MACHINA_SCRIPTS_DIR", None)
        else:
            os.environ["MACHINA_SCRIPTS_DIR"] = old_scripts
        shutil.rmtree(scripts_dir, ignore_errors=True)

    emit("jobs.shell.max_tail", shell_jobs.MAX_TAIL)
    emit("jobs.shell.default_foreground_timeout", shell_jobs.DEFAULT_FOREGROUND_TIMEOUT)
    emit("jobs.background.turn_join_timeout", int(background_tasks.TURN_JOIN_TIMEOUT_SECONDS))
    cancelled = background_tasks.CompletedOnCancellation("result-value")
    emit("jobs.background.cancelled_result", cancelled.result == "result-value")

    from machina.gateway.features import jobs as jobs_feature
    from machina.gateway.errors import RpcError, INVALID_PARAMS

    class _FakeGateway:
        def require_db(self):
            return None
        async def get_session(self, params):
            return SimpleNamespace(id=uuid.uuid4(), agent_id="harness")

    async def jobs_validation():
        out = {}
        gw = _FakeGateway()
        for label, params in (
            ("kind", {"kind": "bogus"}),
            ("no_agent_bool", {"kind": "interval", "noAgent": "yes"}),
            ("script_without_no_agent", {"kind": "interval", "scriptPath": "x.py"}),
        ):
            try:
                await jobs_feature.jobs_create(gw, params)
                out[label] = False
            except RpcError as error:
                out[label] = error.code == INVALID_PARAMS
        return out

    for key, value in asyncio.run(jobs_validation()).items():
        emit(f"jobs.gateway.{key}_rejected", value)

    # ── Milestone 4: security validation helpers ────────────────────────
    from machina.security import providers as providers_sec, env_file, fetch as fetch_sec, store_fence

    emit("security.provider.valid", providers_sec.validate_name(" My-Provider ") == "my-provider")
    for label, name in (("reserved", "openai"), ("upper_bad", "1bad"), ("symbol", "bad_name"), ("long", "a" * 33), ("empty", "")):
        try:
            providers_sec.validate_name(name)
            rejected = False
        except providers_sec.ProviderStoreError:
            rejected = True
        emit(f"security.provider.{label}_rejected", rejected)
    emit("security.provider.loopback_loopback", providers_sec.is_loopback_base_url("http://127.0.0.1:11434/v1"))
    emit("security.provider.loopback_ipv6", providers_sec.is_loopback_base_url("http://[::1]:8080"))
    emit("security.provider.loopback_wildcard", providers_sec.is_loopback_base_url("http://0.0.0.0:8000") is False)
    emit("security.provider.base_https", providers_sec._validate_base_url("https://example.com/v1/") == "https://example.com/v1")
    try:
        providers_sec._validate_base_url("http://example.com/v1")
        plain_rejected = False
    except providers_sec.ProviderStoreError:
        plain_rejected = True
    emit("security.provider.base_plaintext_rejected", plain_rejected)
    emit("security.provider.base_http_loopback", providers_sec._validate_base_url("http://localhost:11434") == "http://localhost:11434")
    for label, url in (("query", "https://example.com/?a=1"), ("fragment", "https://example.com/#x"), ("creds", "https://u:p@example.com")):
        try:
            providers_sec._validate_base_url(url)
            rejected = False
        except providers_sec.ProviderStoreError:
            rejected = True
        emit(f"security.provider.base_{label}_rejected", rejected)
    emit("security.provider.env_key", providers_sec.api_key_env("my-prov") == "MACHINA_PROVIDER_MY_PROV_API_KEY")
    emit("security.env.key_normalize", env_file._validate_key(" openrouter_api_key ") == "OPENROUTER_API_KEY")
    emit("security.env.key_ci_token", env_file._normalize_key_token("export foo_bar") == "FOO_BAR")
    try:
        env_file._validate_key("bad-key")
        key_rejected = False
    except ValueError:
        key_rejected = True
    emit("security.env.key_invalid_rejected", key_rejected)
    emit("security.env.constants", env_file._ENV_MAX_BYTES == 262144 and env_file._LINE_MAX_BYTES == 4096)
    emit("security.fetch.host_ipv6", fetch_sec._host_authority("::1", "https", None) == "[::1]")
    emit("security.fetch.host_default_https", fetch_sec._host_authority("example.com", "https", 443) == "example.com")
    emit("security.fetch.host_nondefault", fetch_sec._host_authority("example.com", "https", 8443) == "example.com:8443")
    fetch_sec._check_ip_public("8.8.8.8")
    emit("security.fetch.ip_public_ok", True)
    for label, ip in (("loopback", "127.0.0.1"), ("private", "10.0.0.1"), ("cgnat", "100.64.0.1"), ("multicast", "224.0.0.1"), ("unspecified", "0.0.0.0"), ("invalid", "not-an-ip")):
        try:
            fetch_sec._check_ip_public(ip)
            rejected = False
        except fetch_sec.FetchError:
            rejected = True
        emit(f"security.fetch.ip_{label}_rejected", rejected)
    emit("security.fetch.constants", fetch_sec.MAX_BYTES == 200000 and fetch_sec.MAX_REDIRECTS == 3 and fetch_sec.MAX_HEADER_BYTES == 32768)
    emit("security.store.lock_timeout", int(store_fence.STORE_LOCK_TIMEOUT_SECONDS))

    # ── Milestone 5: policy rules / plugin manifests ────────────────────
    from machina.platform import rules as platform_rules
    from machina.platform import plugins as platform_plugins
    import importlib as _importlib
    plugin_host_mod = _importlib.import_module("machina.platform.plugin_host")

    rule_set = platform_rules.PolicySet((
        platform_rules.PolicyRule("shell", "*", platform_rules.Effect.DENY),
        platform_rules.PolicyRule("shell", "git status*", platform_rules.Effect.ALLOW),
        platform_rules.PolicyRule("edit", "*.env", platform_rules.Effect.DENY),
    ))
    decision = rule_set.resolve(["shell"], ["git status --short"])
    emit("platform.rules.last_match_wins", decision is not None and decision.effect is platform_rules.Effect.ALLOW)
    deny_decision = rule_set.resolve(["shell"], ["rm -rf /"])
    emit("platform.rules.deny", deny_decision is not None and deny_decision.effect is platform_rules.Effect.DENY)
    emit("platform.rules.no_match_none", rule_set.resolve(["edit"], ["src/main.py"]) is None)
    emit("platform.rules.env_denied", rule_set.resolve(["edit"], ["config/production.env"]).effect is platform_rules.Effect.DENY)
    strict_set = platform_rules.PolicySet((
        platform_rules.PolicyRule("shell", "git *", platform_rules.Effect.ALLOW),
        platform_rules.PolicyRule("shell", "*status*", platform_rules.Effect.ASK),
    ))
    strict = strict_set.resolve(["shell"], ["git status"])
    emit("platform.rules.strictest_across_pairs", strict is not None and strict.effect is platform_rules.Effect.ASK)
    emit("platform.rules.allows_true", rule_set.allows("shell", ["git status"]))
    emit("platform.rules.allows_false_deny", rule_set.allows("shell", ["rm -rf /"]) is False)
    try:
        platform_rules.PolicyRule("", "*", platform_rules.Effect.ALLOW)
        rule_bad_action = False
    except platform_rules.RuleError:
        rule_bad_action = True
    emit("platform.rules.bad_action_rejected", rule_bad_action)

    valid_manifest = platform_plugins.PluginManifest.from_mapping({
        "id": "demo.plugin_1", "version": "1.2.3", "entrypoint": "pkg/mod.py",
        "capabilities": ["tools", "ui"], "description": "demo",
    })
    emit("platform.plugins.valid", valid_manifest.allows(platform_plugins.PluginCapability.TOOLS) and not valid_manifest.allows(platform_plugins.PluginCapability.NETWORK))
    emit("platform.plugins.api_version", valid_manifest.api_version == "1")
    for label, payload in (
        ("bad_id", {"id": "Bad", "version": "1.2.3", "entrypoint": "x.py"}),
        ("bad_version", {"id": "ok", "version": "1", "entrypoint": "x.py"}),
        ("bad_api", {"id": "ok", "version": "1.2", "entrypoint": "x.py", "apiVersion": "2"}),
        ("absolute", {"id": "ok", "version": "1.2", "entrypoint": "/x.py"}),
        ("traversal", {"id": "ok", "version": "1.2", "entrypoint": "../x.py"}),
        ("too_long_desc", {"id": "ok", "version": "1.2", "entrypoint": "x.py", "description": "x" * 501}),
        ("bad_cap", {"id": "ok", "version": "1.2", "entrypoint": "x.py", "capabilities": ["bogus"]}),
    ):
        try:
            platform_plugins.PluginManifest.from_mapping(payload)
            rejected = False
        except platform_plugins.PluginManifestError:
            rejected = True
        emit(f"platform.plugins.{label}_rejected", rejected)
    emit("platform.plugins.host_constants", plugin_host_mod.MAX_PLUGINS == 128 and plugin_host_mod.MAX_MANIFEST_BYTES == 65536)

    # ── Milestone 5: providers / reasoning / pricing ────────────────────
    from machina.core.provider.aliases import canonical_provider
    from machina.core.provider.reasoning import normalize_reasoning_effort
    from machina.core import pricing

    emit("providers.alias.canonical", canonical_provider(" Hermes-Proxy ") == "hermes")
    emit("providers.alias.identity", canonical_provider(" OpenAI ") == "openai")
    emit("providers.alias.empty", canonical_provider(None) == "")
    emit("providers.effort.none", normalize_reasoning_effort(None) == "")
    emit("providers.effort.unset", normalize_reasoning_effort(" OFF ") == "")
    emit("providers.effort.low", normalize_reasoning_effort(" LOW ") == "low")
    for label, value, provider, expected in (
        ("kimi_medium", "medium", "kimi", "ValidationError"),
        ("kiro_low", "low", "kiro", "ValidationError"),
        ("opencode_xhigh", "xhigh", "opencode-go", "ok"),
    ):
        try:
            normalize_reasoning_effort(value, provider=provider)
            result = "ok"
        except Exception as exc:  # noqa: BLE001
            result = type(exc).__name__
        emit(f"providers.effort.{label}", result == expected)
    emit("providers.pricing.version", pricing.PRICE_TABLE_VERSION == "2026-11-27")
    emit("providers.pricing.parse_bad", pricing.parse_overrides("{bad") == {})
    emit("providers.pricing.parse_nonobject", pricing.parse_overrides('[1,2]') == {})
    parsed_overrides = pricing.parse_overrides('{"p/m": {"input_per_mtok": 1.0}, "bad": 3}')
    emit("providers.pricing.parse_keeps_objects", parsed_overrides == {"p/m": {"input_per_mtok": 1.0}})
    emit("providers.pricing.builtin_known", pricing.lookup_price("deepseek", "deepseek-chat") is not None)
    emit("providers.pricing.builtin_unknown_sibling", pricing.lookup_price("deepseek", "other-model") is None)
    override_entry = pricing.lookup_price("deepseek", "deepseek-chat", overrides={"deepseek/deepseek-chat": {"input_per_mtok": 0.5}})
    emit("providers.pricing.override_provenance", override_entry is not None and override_entry.verified_at == "unverified" and override_entry.source == "override")
    provider_override = pricing.lookup_price("custom", "m1", overrides={"custom": {"input_per_mtok": 2.0, "output_per_mtok": 4.0}})
    emit("providers.pricing.provider_override", provider_override is not None and provider_override.input_per_mtok == 2.0 and provider_override.output_per_mtok == 4.0)
    emit("providers.pricing.bad_override_rate", pricing._entry_from_override({"input_per_mtok": -1}, None) is None)
    emit("providers.pricing.bool_override_rate", pricing._entry_from_override({"input_per_mtok": True}, None) is None)
    cost, version = pricing.estimate_cost("deepseek", "deepseek-chat", uncached_input_tokens=1_000_000, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0)
    emit("providers.pricing.cost_known", cost is not None and math.isclose(cost, 0.30, abs_tol=1e-12) and version == "2026-11-27:2026-10-14")
    emit("providers.pricing.cost_zero_unknown", pricing.estimate_cost("deepseek", "deepseek-chat", uncached_input_tokens=0, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0) == (None, None))
    emit("providers.pricing.cost_missing_used_rate", pricing.estimate_cost("opencode-go", "deepseek-v4.1-flash", uncached_input_tokens=0, cache_read_tokens=0, cache_write_tokens=5, output_tokens=0) == (None, None))
    emit("providers.pricing.cost_unknown_model", pricing.estimate_cost("deepseek", "other-model", uncached_input_tokens=10, cache_read_tokens=0, cache_write_tokens=0, output_tokens=0) == (None, None))

    # ── Milestone 5: memory store/learning validation ───────────────────
    from machina.memory import models as memory_models
    from machina.memory import forgetting, proposals, growth, experience, authority
    from machina.core.exceptions import ValidationError

    entry = memory_models.MemoryEntry(uuid.uuid4(), None, "harness", "x", "fact", importance=1.5, base_strength=-1.0)
    emit("memory.models.importance_clamped", entry.importance == 1.0 and entry.base_strength == 0.0)
    try:
        memory_models.MemoryEntry(uuid.uuid4(), None, "harness", "x", "bogus")
        bad_cat = False
    except ValidationError:
        bad_cat = True
    emit("memory.models.bad_category_rejected", bad_cat)
    now_dt = _DateTime(2026, 1, 2, tzinfo=_UTC)
    emit("memory.models.age_days_future_zero", memory_models.age_days(_DateTime(2026, 1, 1, tzinfo=_UTC), now_dt) == 1.0)
    emit("memory.models.age_days_negative_zero", memory_models.age_days(_DateTime(2026, 1, 3, tzinfo=_UTC), now_dt) == 0.0)
    emit("memory.models.age_days_none", memory_models.age_days(None, now_dt) == 0.0)
    fm = forgetting.ForgettingModel()
    fresh = memory_models.MemoryEntry(uuid.uuid4(), None, "harness", "x", "fact", base_strength=1.0, importance=0.5)
    weak = memory_models.MemoryEntry(uuid.uuid4(), None, "harness", "y", "fact", base_strength=0.0, importance=0.5)
    emit("memory.forgetting.fresh_kept", fm.should_forget(fresh) is False)
    emit("memory.forgetting.weak_forgotten", fm.should_forget(weak) is True)
    emit("memory.forgetting.half_life_positive", fm.get_half_life(fresh) > 0)
    emit("memory.forgetting.importance_extends_half_life", fm.get_half_life(memory_models.MemoryEntry(uuid.uuid4(), None, "harness", "x", "fact", importance=0.9)) > fm.get_half_life(fresh))
    emit("memory.proposals.clip_title", proposals._clip("  "+"x"*200, proposals.MAX_TITLE) == ("  "+"x"*200)[:proposals.MAX_TITLE])
    emit("memory.proposals.constants", proposals.MAX_PENDING == 64 and proposals.MAX_HISTORY == 200 and proposals.MAX_PAYLOAD_BYTES == 65536)
    async def proposal_invalid():
        out = {}
        store = proposals.ProposalStore(database=object())
        cases = (
            ("kind", dict(kind="bogus", title="t")),
            ("origin", dict(kind="skill", origin="bogus", title="t")),
            ("title", dict(kind="skill", title="   ")),
            ("payload", dict(kind="skill", title="t", payload={"x": "a" * 70000})),
        )
        for label, kwargs in cases:
            try:
                await store.create("harness", **kwargs)
                out[label] = False
            except ValueError:
                out[label] = True
        return out
    for key, value in asyncio.run(proposal_invalid()).items():
        emit(f"memory.proposals.invalid_{key}_rejected", value)
    emit("memory.growth.constants", growth.MAX_NOTES_CHARS == 2400 and growth.MAX_EPISODES == 500)
    async def growth_invalid():
        out = {}
        store = growth.GrowthStore(database=object())
        for label, args in (
            ("origin", ("harness", "preference", "k", "v", {"origin": "bogus"})),
            ("kind", ("harness", "bogus", "k", "v", {})),
            ("key", ("harness", "lesson", "bad key!", "v", {})),
            ("content", ("harness", "lesson", "k", "x" * 501, {})),
        ):
            try:
                await store.teach(args[0], args[1], args[2], args[3], **args[4])
                out[label] = False
            except ValueError:
                out[label] = True
        return out
    for key, value in asyncio.run(growth_invalid()).items():
        emit(f"memory.growth.invalid_{key}_rejected", value)
    emit("memory.authority.catalog_session", authority.is_catalog_or_echo("session=1 chunk=2") is True)
    emit("memory.authority.catalog_skill", authority.authority_tier("Skill X [y]: z") == 1)
    emit("memory.authority.ordinary", authority.authority_tier("Please fix the parser bug") == 0)
    brief = experience.build_experience_brief("coding", {"observations": 2, "tools": {"read_file": 2.0, "bad_tool": 0.5}, "tool_failures": {"bad_tool": 3}})
    emit("memory.experience.brief_contains", "Domain experience: coding; 2 observed episodes." in brief and "Strong tools: read_file." in brief and "Failed outcomes: bad_tool (3)." in brief)
    emit("memory.experience.empty_cold", experience.build_experience_brief("coding", {"observations": 0}) == "")
    emit("memory.experience.too_small_budget", experience.build_experience_brief("coding", {"observations": 1}, max_chars=79) == "")

    # ── Milestone 5: workspace models / quickopen / reviews ─────────────
    import hashlib as _hashlib
    import types as _types
    from machina.workspace import models as ws_models
    from machina.workspace import quickopen as ws_quickopen
    from machina.workspace import reviews as ws_reviews

    emit("workspace.line_endings.empty_lf", ws_models.detect_line_ending(b"") == "LF")
    emit("workspace.line_endings.lf", ws_models.detect_line_ending(b"a\nb") == "LF")
    emit("workspace.line_endings.crlf", ws_models.detect_line_ending(b"a\r\nb") == "CRLF")
    emit("workspace.line_endings.cr", ws_models.detect_line_ending(b"a\rb") == "CR")
    emit("workspace.line_endings.mixed", ws_models.detect_line_ending(b"a\r\nb\n") == "mixed")
    emit("workspace.language.py", ws_models.language_id_for("src/main.PY") == "python")
    emit("workspace.language.tsx", ws_models.language_id_for("App.tsx") == "typescriptreact")
    emit("workspace.language.makefile", ws_models.language_id_for("Makefile") == "makefile")
    emit("workspace.language.unknown", ws_models.language_id_for("file.zzz") == "plaintext")
    emit("workspace.lsp.py", ws_models.lsp_language_for("a/b.py") == "python")
    emit("workspace.lsp.js", ws_models.lsp_language_for("a/b.js") == "typescript")
    emit("workspace.lsp.rust_none", ws_models.lsp_language_for("a/b.rs") is None)
    rev = ws_models.revision_from_bytes(b"hello")
    emit("workspace.revision.format",
         rev == _hashlib.sha256(b"hello").hexdigest()[:32] + ":5")
    emit("workspace.constants",
         ws_models.MAX_LIST_LIMIT == 200 and ws_models.MAX_READ_BYTES == 1_048_576 and
         ws_models.MAX_SAVE_BYTES == 1_048_576 and ws_models.MAX_PATH_CHARS == 4096 and
         ws_models.MAX_QUERY_CHARS == 2000 and ws_models.MAX_CHANGES_PER_REQUEST == 512 and
         ws_models.MAX_QUICK_OPEN_LIMIT == 200)
    emit("workspace.quickopen.empty", ws_quickopen.match_score("anything.py", "") == 4)
    emit("workspace.quickopen.exact", ws_quickopen.match_score("app.py", "app.py") == 0)
    emit("workspace.quickopen.prefix", ws_quickopen.match_score("app.py", "app") == 1)
    emit("workspace.quickopen.substring", ws_quickopen.match_score("test_app.py", "app") == 2)
    emit("workspace.quickopen.subsequence", ws_quickopen.match_score("quickopen.py", "qop") == 3)
    emit("workspace.quickopen.no_match", ws_quickopen.match_score("app.py", "zzz") is None)
    ranked, total = ws_quickopen.rank_entries(
        ["test_app.py", "src/app.py", "app.py", "docs/app.md"], "app", 2)
    emit("workspace.quickopen.rank_limit",
         total == 4 and [item.path for item in ranked] == ["app.py", "src/app.py"])
    ranked_empty, total_empty = ws_quickopen.rank_entries(["b.py", "a.py"], "", 1)
    emit("workspace.quickopen.empty_query_shortest",
         total_empty == 2 and len(ranked_empty) == 1 and ranked_empty[0].path == "a.py")
    emit("workspace.review.constants",
         ws_reviews.MAX_FINDINGS == 200 and ws_reviews.MODEL_MAX_FINDINGS == 100 and
         ws_reviews.REVIEW_ROUNDS == 2 and ws_reviews.REVIEW_TOOL_ROUNDS == 3 and
         ws_reviews.REVIEW_MAX_TOOL_CALLS == 12 and ws_reviews.REVIEW_TOOL_LINES == 400 and
         ws_reviews.REVIEW_TOOL_CHARS == 60000 and ws_reviews.REVIEW_SEARCH_FILES == 2500 and
         ws_reviews.REVIEW_SEARCH_MATCHES == 80 and ws_reviews.REVIEW_GUIDANCE_CHARS == 4000)
    compacted = ws_reviews.compact({"findings": [{"severity": "critical"},
                                                 {"severity": "high"}, {"severity": "low"}]}, limit=2)
    emit("workspace.review.compact_bound",
         len(compacted["findings"]) == 2 and compacted["findingsCount"] == 3)
    cleaned = ws_reviews._clean_text("a\x00b\nc" + "x" * 20, 10)
    emit("workspace.review.clean_text_bound", len(cleaned) == 10 and "\x00" not in cleaned)
    diff_finding = ws_reviews.findings_from_files([
        {"path": "src/x.py", "text": "--- a/src/x.py\n+++ b/src/x.py\n@@ -1,0 +1,2 @@\n+except:\n+<<<<<<< HEAD\n"}
    ])
    emit("workspace.review.rule_findings",
         sorted(item["rule"] for item in diff_finding) == ["bare-except", "merge-conflict"])

    # ── Milestone 5: connectors / MCP models -- pure validation ─────────
    from machina.connectors import models as conn_models
    from machina.connectors import oauth_models as conn_oauth_models
    from machina.connectors import oauth_network as conn_oauth_network
    from machina.connectors import management as conn_management
    from machina.connectors.models import ConfigError as ConnConfigError
    from machina.connectors.oauth_models import OAuthConfigError, OAuthSettings

    def _conn_raises(fn):
        try:
            fn()
            return False
        except (ConnConfigError, OAuthConfigError, conn_oauth_network.OAuthNetworkError):
            return True

    emit("connectors.id.valid", conn_models.validate_connector_id("my-conn_1") == "my-conn_1")
    emit("connectors.id.invalid_upper", _conn_raises(lambda: conn_models.validate_connector_id("Bad")))
    emit("connectors.id.invalid_leading_dash",
         _conn_raises(lambda: conn_models.validate_connector_id("-bad")))
    emit("connectors.id.max_length",
         conn_models.validate_connector_id("a" * 64) == "a" * 64 and
         _conn_raises(lambda: conn_models.validate_connector_id("a" * 65)))
    emit("connectors.config.stdio_valid",
         conn_models.ConnectorConfig(id="demo", transport="stdio", command="echo",
                                     argv=["hi"], env_allowlist=["PATH"]).validate().id == "demo")
    emit("connectors.config.shell_metachar_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="stdio", command="echo; rm").validate()))
    emit("connectors.config.argv_cap_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="stdio", command="echo", argv=["x"] * 65).validate()))
    emit("connectors.config.env_lowercase_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="stdio", command="echo", env_allowlist=["path"]).validate()))
    emit("connectors.config.http_remote_plaintext_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="streamable_http", endpoint="http://example.com/mcp").validate()))
    emit("connectors.config.http_loopback_requires_local",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="streamable_http", endpoint="http://127.0.0.1:8080/mcp").validate())
         and conn_models.ConnectorConfig(
             id="demo", transport="streamable_http", endpoint="http://127.0.0.1:8080/mcp",
             local_access=True).validate().id == "demo")
    emit("connectors.config.http_query_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="streamable_http", endpoint="https://example.com/mcp?x=1").validate()))
    emit("connectors.config.disallowed_header_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="streamable_http", endpoint="https://example.com/mcp",
             header_refs={"Host": "SECRET_HOST"}).validate()))
    emit("connectors.config.header_ref_valid",
         conn_models.ConnectorConfig(
             id="demo", transport="streamable_http", endpoint="https://example.com/mcp",
             header_refs={"X-Token": "SECRET_TOKEN"},
             tool_allowlist=["search_tools"]).validate().transport == "streamable_http")
    emit("connectors.config.invalid_tool_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="stdio", command="echo", tool_allowlist=["bad tool"]).validate()))
    emit("connectors.config.bounds_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", concurrency=17).validate()) and
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", result_limit=0).validate()) and
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", connect_timeout=0).validate()) and
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", call_timeout=601).validate()) and
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", max_retries=6).validate()) and
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", display_name="x" * 81).validate()) and
         _conn_raises(lambda: conn_models.ConnectorConfig(id="demo", trust="bogus").validate()))
    emit("connectors.config.oauth_stdio_rejected",
         _conn_raises(lambda: conn_models.ConnectorConfig(
             id="demo", transport="stdio", command="echo", oauth={"client_mode": "auto"}).validate()))
    emit("connectors.loopback.literals",
         conn_models._is_literal_loopback("localhost") and
         conn_models._is_literal_loopback("127.0.0.1") and
         conn_models._is_literal_loopback("::1") and
         not conn_models._is_literal_loopback("example.com"))
    emit("connectors.constants",
         conn_models.MAX_CATALOG_TOOLS == 200 and conn_models.MAX_SCHEMA_DEPTH == 8 and
         conn_models.MAX_DESCRIPTION_CHARS == 2000 and conn_models.MAX_SCHEMA_BYTES == 65536 and
         conn_models.MAX_RESULT_BYTES == 256000 and conn_models.MAX_STDERR_BYTES == 64000 and
         conn_models.MAX_TOOL_NAME_CHARS == 128 and conn_models.MAX_ARGV_ENTRIES == 64 and
         conn_models.MAX_ARGV_ENTRY_CHARS == 1024)
    emit("connectors.headers.disallowed",
         conn_models._DISALLOWED_HEADERS == frozenset({
             "host", "content-length", "transfer-encoding", "connection",
             "upgrade", "proxy-authorization", "proxy-authenticate"}))
    emit("connectors.oauth.callback_valid",
         conn_oauth_models.validate_callback_path("/oauth/callback") is None)
    emit("connectors.oauth.callback_invalid",
         _conn_raises(lambda: conn_oauth_models.validate_callback_path("//evil")) and
         _conn_raises(lambda: conn_oauth_models.validate_callback_path("/a/../b")) and
         _conn_raises(lambda: conn_oauth_models.validate_callback_path("/a b")) and
         _conn_raises(lambda: conn_oauth_models.validate_callback_path("relative")) and
         _conn_raises(lambda: conn_oauth_models.validate_callback_path("/" + "a" * 1024)))
    emit("connectors.oauth.settings_defaults",
         OAuthSettings.from_dict(None) is None and
         OAuthSettings.from_dict({}) == OAuthSettings() and
         OAuthSettings().callback_path == "/oauth/callback")
    emit("connectors.oauth.settings_rejected",
         _conn_raises(lambda: OAuthSettings.from_dict({"unknown": 1})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"client_secret": "x"})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"client_mode": "bogus"})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"token_endpoint_auth_method": "bogus"})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"client_mode": "preregistered"})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"client_metadata_url": "https://example.com/x"})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"callback_port": 80})) and
         _conn_raises(lambda: OAuthSettings.from_dict({"scope_allowlist": ["ok", "bad scope"]})))
    emit("connectors.oauth.settings_valid",
         OAuthSettings.from_dict({"client_mode": "metadata_document",
                                   "client_metadata_url": "https://example.com/client.json",
                                   "scope_allowlist": ["read", "write"],
                                   "callback_port": 8080}).callback_port == 8080 and
         OAuthSettings.from_dict({"client_mode": "preregistered", "client_id": "cid",
                                   "client_secret_ref": "CLIENT_SECRET",
                                   "token_endpoint_auth_method": "client_secret_basic"
                                   }).token_endpoint_auth_method == "client_secret_basic")
    emit("connectors.oauth.limits",
         conn_oauth_models.OAUTH_METADATA_MAX_BYTES == 128 * 1024 and
         conn_oauth_models.OAUTH_TOKEN_MAX_BYTES == 64 * 1024 and
         conn_oauth_models.OAUTH_MAX_SCOPES == 64 and
         conn_oauth_models.OAUTH_SCOPE_MAX_CHARS == 256 and
         conn_oauth_models.OAUTH_CALLBACK_MAX_PARAMS == 16 and
         conn_oauth_models.OAUTH_MAX_ISSUERS == 8)
    emit("connectors.oauth.normalize_resource",
         conn_oauth_network.normalize_resource("HTTPS://Example.COM:443/path/") ==
           "https://example.com/path" and
         conn_oauth_network.normalize_resource("http://[::1]:80/") == "http://[::1]")
    emit("connectors.oauth.origin_compatible",
         conn_oauth_network.resource_origin_compatible(
             "https://example.com/mcp", "https://example.com") and
         not conn_oauth_network.resource_origin_compatible(
             "https://example.com/mcp", "https://other.example.com") and
         not conn_oauth_network.resource_origin_compatible(
             "https://example.com/mcp", "https://example.com/other"))
    emit("connectors.oauth.outbound_url_policy",
         conn_oauth_network.validate_outbound_url(
             "https://93.184.216.34/oauth", local_access=False) ==
             "https://93.184.216.34/oauth" and
         conn_oauth_network.validate_outbound_url(
             "http://127.0.0.1:8080/oauth", local_access=True) ==
             "http://127.0.0.1:8080/oauth" and
         _conn_raises(lambda: conn_oauth_network.validate_outbound_url(
             "http://127.0.0.1:8080/oauth", local_access=False)) and
         _conn_raises(lambda: conn_oauth_network.validate_outbound_url(
             "https://169.254.169.254/latest", local_access=True)) and
         _conn_raises(lambda: conn_oauth_network.validate_outbound_url(
             "https://user:pass@example.com/x", local_access=False)) and
         _conn_raises(lambda: conn_oauth_network.validate_outbound_url(
             "https://10.0.0.5/x", local_access=False)))
    emit("connectors.oauth.scope_tokens",
         conn_oauth_network._scope_list("read write") == ("read", "write") and
         _conn_raises(lambda: conn_oauth_network._scope_list("x" * 257)) and
         _conn_raises(lambda: conn_oauth_network._scope_list("x " * 65)))
    emit("connectors.derive.url",
         conn_management.derive_connector_name(url="https://www.Example.com/mcp/tools") ==
           "example-com-tools" and
         conn_management.derive_connector_name(url="https://example.com") == "example-com")
    emit("connectors.derive.command",
         conn_management.derive_connector_name(command="C:\\Tools\\my-server.exe") == "my-server" and
         conn_management.derive_connector_name(command="") == "mcp")

    # ── Milestone 5: runtime support (gateway/protocol/skills/obs/config) ─
    from machina.gateway import errors as gw_errors
    from machina.gateway.local_transport import allow_notch_local
    from machina.gateway.features._common import _require_local_transport, coerce_config_value
    from machina.protocol import LEGACY_NAMES
    from machina.skills import metadata as skill_metadata
    from machina.skills import planned_steps, sections as skill_sections
    from machina.skills.registry import SkillParser
    from machina.observability import traces as obs_traces
    from machina.observability import instrumentation as obs_instrumentation
    from machina.observability import audit as obs_audit
    from machina.core import config as core_config

    emit("runtime.gateway.error_codes",
         gw_errors.PARSE_ERROR == -32700 and gw_errors.INVALID_REQUEST == -32600 and
         gw_errors.METHOD_NOT_FOUND == -32601 and gw_errors.INVALID_PARAMS == -32602 and
         gw_errors.INTERNAL_ERROR == -32603 and gw_errors.DATABASE_UNAVAILABLE == 1001 and
         gw_errors.NOT_FOUND == 1002 and gw_errors.TURN_IN_PROGRESS == 1003 and
         gw_errors.OPERATION_FAILED == 1004 and gw_errors.UNAUTHORIZED == 1005)
    http_gw = _types.SimpleNamespace(_local_only=False)
    local_gw = _types.SimpleNamespace(_local_only=True)
    try:
        _require_local_transport(http_gw, "test")
        local_gate_refused = False
    except gw_errors.RpcError as exc:
        local_gate_refused = exc.code == gw_errors.UNAUTHORIZED
    emit("runtime.gateway.local_gate_http_refused", local_gate_refused)
    with allow_notch_local():
        _require_local_transport(http_gw, "test")
    _require_local_transport(local_gw, "test")
    emit("runtime.gateway.local_gate_notch_and_local_allowed", True)
    emit("runtime.protocol.legacy_names",
         LEGACY_NAMES == {"needs_approval": "permission.required",
                          "approval.resolved": "permission.resolved"})

    def _skill_metadata_rejected(name, description, triggers):
        try:
            SkillParser._validate_metadata(name, description, triggers)
            return False
        except ValueError:
            return True

    SkillParser._validate_metadata("good-name_1", "desc", ["trigger"])
    emit("runtime.skills.name_valid",
         _skill_metadata_rejected("ab", "", []) and
         _skill_metadata_rejected("-bad", "", []) and
         _skill_metadata_rejected("has space", "", []) and
         _skill_metadata_rejected("x" * 81, "", []) and
         not _skill_metadata_rejected("abc", "", []))
    emit("runtime.skills.metadata_bounds",
         _skill_metadata_rejected("abc", "x" * 1001, []) and
         _skill_metadata_rejected("abc", "", ["x"] * 33) and
         _skill_metadata_rejected("abc", "", [""]) and
         _skill_metadata_rejected("abc", "", ["x" * 101]) and
         not _skill_metadata_rejected("abc", "x" * 1000, ["x" * 100] * 32))
    emit("runtime.skills.content_size",
         SkillParser._validate_content("hello") == "hello" and
         SkillParser.MAX_CONTENT_SIZE == 1_000_000)
    try:
        SkillParser._validate_content("x" * 1_000_001)
        skill_oversize_rejected = False
    except ValueError:
        skill_oversize_rejected = True
    emit("runtime.skills.content_oversize_rejected", skill_oversize_rejected)
    emit("runtime.skills.metadata_constants",
         skill_metadata.SCHEMA_VERSION == 2 and skill_metadata.SIDECAR_SCHEMA_VERSION == 1 and
         skill_metadata.MAX_LIST_ITEMS == 32 and skill_metadata.MAX_SECTIONS == 32 and
         skill_metadata.MAX_REQUIRES_PER_SECTION == 16 and
         skill_metadata.MAX_DEPENDENCY_DEPTH == 8 and
         skill_metadata.MAX_IDENTIFIER_LENGTH == 80 and
         skill_metadata.MAX_STRING_LENGTH == 300 and
         skill_metadata.MAX_EXTENSION_FIELDS == 16 and
         skill_metadata.MAX_EXTENSION_VALUE_BYTES == 2048 and
         skill_metadata.MAX_ENRICHMENT_SKILLS == 64 and
         skill_metadata.MAX_DIAGNOSTICS == 100 and
         skill_metadata.MAX_DIAGNOSTIC_MESSAGE == 300)
    emit("runtime.skills.stage_vocab",
         skill_metadata.STAGES == frozenset({
             "plan", "inspect", "implement", "verify", "debug", "review",
             "deliver", "maintain"}))
    emit("runtime.skills.slugify",
         skill_sections.slugify_heading("Hello, World!") == "hello-world" and
         skill_sections.slugify_heading("!!!") == "section" and
         skill_sections.slugify_heading("  Foo  Bar ") == "foo-bar")
    emit("runtime.planned.constraints",
         planned_steps.normalize_constraints(
             [" a ", "a", "b", "c", "d", "e", 5, "", "x" * 200]) == ("a", "b", "c", "d"))
    stage = planned_steps.normalize_stage_state(
        {"stage": "verify", "stage_source": "model", "stage_revision": -3})
    emit("runtime.planned.stage_state",
         stage == planned_steps.StageState("verify", "model", 0) and
         planned_steps.normalize_stage_state({"stage": "bogus"}) is None and
         planned_steps.normalize_stage_state({"stage": "verify", "source": "bogus"}) is None)
    emit("runtime.planned.revision_and_tokens",
         planned_steps.task_revision_from({"revision": "5"}) == 5 and
         planned_steps.task_revision_from("bad") == 0 and
         planned_steps.estimate_tokens("") == 0 and
         planned_steps.estimate_tokens("abc") == 1 and
         planned_steps.estimate_tokens("abcdefgh") == 2)
    emit("runtime.planned.constants",
         planned_steps.MAX_PLAN_DIAGNOSTICS == 16 and planned_steps.MAX_OMITTED == 12 and
         planned_steps.MAX_WHOLE_BODY_UNITS == 2 and planned_steps.MAX_CONSTRAINTS == 4 and
         planned_steps.MAX_CONSTRAINT_CHARS == 120)
    emit("runtime.observability.constants",
         obs_traces.MAX_SPANS_PER_TURN == 500 and
         obs_traces.MAX_LEDGER_ENTRIES_PER_TURN == 500 and
         obs_traces.MAX_RESERVATIONS == 512 and
         obs_traces.MAX_TURNS_RETAINED == 128 and
         obs_traces.ARGS_PREVIEW_CHARS == 500 and
         obs_traces.DIAGNOSTICS_MAX_CHARS == 2000 and
         obs_instrumentation.MAX_FIELD_CHARS == 512 and
         obs_instrumentation.MAX_CONTAINER_ITEMS == 50 and
         obs_instrumentation.MAX_CONTAINER_DEPTH == 4 and
         obs_instrumentation.MAX_LOG_BYTES == 10 * 1024 * 1024 and
         obs_audit.AUDIT_SPILL_MAX_BYTES == 10 * 1024 * 1024)
    bounded = obs_instrumentation._bound_text("x" * 600)
    emit("runtime.observability.bound_text",
         len(bounded) == 512 + len("...[truncated]") and
         bounded.endswith("...[truncated]") and
         obs_instrumentation._bound_text("ok") == "ok")
    emit("runtime.observability.body_keys",
         obs_instrumentation._is_body_key("content") and
         obs_instrumentation._is_body_key("tool_body") and
         not obs_instrumentation._is_body_key("contentType"))
    emit("runtime.config.enum",
         core_config.validate_value("execution_mode", " SANDBOX ") == "sandbox" and
         _raises(lambda: core_config.validate_value("execution_mode", "bogus")))
    emit("runtime.config.int_bounds",
         core_config.validate_value("max_tokens", "100") == 100 and
         core_config.validate_value("max_tokens", 32768) == 32768 and
         _raises(lambda: core_config.validate_value("max_tokens", 32769)) and
         _raises(lambda: core_config.validate_value("max_tokens", 0)) and
         core_config.validate_value("turn_timeout", "0") == 0 and
         _raises(lambda: core_config.validate_value("turn_timeout", 3601)))
    emit("runtime.config.float_bounds",
         core_config.validate_value("temperature", "1.5") == 1.5 and
         core_config.validate_value("temperature", 0.0) == 0.0 and
         core_config.validate_value("temperature", 2.0) == 2.0 and
         _raises(lambda: core_config.validate_value("temperature", 2.1)) and
         _raises(lambda: core_config.validate_value("temperature", float("nan"))))
    emit("runtime.config.bool_coercion",
         core_config.validate_value("kiro_autostart", "yes") is True and
         core_config.validate_value("kiro_autostart", "OFF") is False and
         _raises(lambda: core_config.validate_value("kiro_autostart", "maybe")))
    emit("runtime.config.byte_caps",
         core_config.validate_value("ui_preferences", "{}") == "{}" and
         _raises(lambda: core_config.validate_value("ui_preferences", "x" * 16385)) and
         _raises(lambda: core_config.validate_value("workspace_ui_state", "x" * 65537)) and
         _raises(lambda: core_config.validate_value("pricing_table_json", "{" + "\"a\":1," * 6000 + "}")))
    valid_rules = core_config.validate_value("policy_rules", [
        {"action": "shell", "resource": "git *", "effect": "ALLOW", "source": "s" * 120},
        {"action": " edit ", "resource": "*.env", "effect": "deny"},
    ])
    emit("runtime.config.policy_rules",
         valid_rules == [
             {"action": "shell", "resource": "git *", "effect": "allow", "source": "s" * 100},
             {"action": "edit", "resource": "*.env", "effect": "deny"}] and
         _raises(lambda: core_config.validate_value("policy_rules",
             [{"action": "x", "resource": "y", "effect": "allow"}] * 129)) and
         _raises(lambda: core_config.validate_value("policy_rules",
             [{"action": "", "resource": "y", "effect": "allow"}])) and
         _raises(lambda: core_config.validate_value("policy_rules",
             [{"action": "x", "resource": "y", "effect": "maybe"}])))
    emit("runtime.config.limits",
         core_config.MAX_TOKENS == 32768 and
         core_config.WORKSPACE_UI_STATE_MAX_BYTES == 65536 and
         core_config.UI_PREFERENCES_MAX_BYTES == 16384 and
         core_config.PRICING_TABLE_MAX_BYTES == 32768)
    emit("runtime.config.coerce_transport",
         coerce_config_value("temperature", 1.0) == 1.0)
    try:
        coerce_config_value("temperature", 5.0)
        coerce_transport_rejected = False
    except gw_errors.RpcError as exc:
        coerce_transport_rejected = exc.code == gw_errors.INVALID_PARAMS
    emit("runtime.config.coerce_transport_rejected", coerce_transport_rejected)

    # ── Milestone 6: MCP server / ACP bridge / A2A bridge ───────────────
    from machina.mcp_server import (
        _bounded as mcp_bounded,
        _chat_command,
        _extract_reply,
        _parse_pending_approvals,
        _parse_session_id,
        _strip_pause_lines,
        _validate_chat_args,
        MAX_PROMPT_CHARS,
        MAX_REPLY_CHARS,
        MAX_ERROR_CHARS,
        MAX_STATUS_CHARS,
        MAX_OUTPUT_CHARS,
        MAX_STDERR_CHARS,
        VALID_MODES,
        _MODE_RANK,
    )
    from machina import acp_bridge
    from machina.api.routes import a2a

    emit("mcp.args.valid", _validate_chat_args("hello", None, None) == "")
    emit("mcp.args.empty", _validate_chat_args("  ", None, None).startswith("prompt must be"))
    emit("mcp.args.too_long",
         _validate_chat_args("x" * (MAX_PROMPT_CHARS + 1), None, None).startswith("prompt exceeds"))
    emit("mcp.args.session_invalid",
         _validate_chat_args("hi", "not-a-uuid", None).startswith("session_id is not a valid"))
    emit("mcp.args.mode_invalid",
         _validate_chat_args("hi", None, "bogus").startswith("mode must be one of"))
    emit("mcp.args.mode_upper_ok", _validate_chat_args("hi", None, " FULL ") == "")
    emit("mcp.command.shape",
         _chat_command("-i", "sess", " workspace ") ==
           [__import__("sys").executable, "-m", "machina", "chat", "-q", "--session",
            "sess", "--mode", "workspace", "--", "-i"])
    uid = "12345678-1234-1234-1234-123456789abc"
    emit("mcp.parse_session.stderr",
         _parse_session_id("reply", f"Session ID: {uid}\n") == uid)
    emit("mcp.parse_session.header",
         _parse_session_id(f"Resuming session: {uid}\nreply", "") == uid)
    emit("mcp.parse_session.none", _parse_session_id("no session here", "") is None)
    emit("mcp.extract_reply",
         _extract_reply(f"New session: {uid}\nModel: m (p)\nhello\n") == "hello")
    emit("mcp.pause_lines",
         _strip_pause_lines("keep\nWaiting for approval.\nrequest abc (x)\n✗ nope\n") == "keep")
    pending = _parse_pending_approvals("request abc (detail here)\nrequest z_1\n")
    emit("mcp.pending_parse",
         pending == [{"request_id": "abc", "detail": "detail here"}, {"request_id": "z_1"}])
    emit("mcp.bounded",
         mcp_bounded("hello", 10) == "hello" and
         mcp_bounded("hello world", 5) == "\n[truncated]" and
         len(mcp_bounded("hello world", 5)) == 12 and
         mcp_bounded("x" * 50, 0) == "\n[truncated]")
    emit("mcp.constants",
         MAX_PROMPT_CHARS == 8000 and MAX_REPLY_CHARS == 16000 and
         MAX_ERROR_CHARS == 2000 and MAX_STATUS_CHARS == 4000 and
         MAX_OUTPUT_CHARS == 64000 and MAX_STDERR_CHARS == 8000 and
         VALID_MODES == ("ask", "workspace", "sandbox", "full") and
         _MODE_RANK == {"ask": 0, "workspace": 1, "sandbox": 2, "full": 3})

    mode_state = acp_bridge._mode_state("sandbox")
    bad_mode_state = acp_bridge._mode_state("bogus")
    emit("acp.mode_state",
         mode_state.current_mode_id == "sandbox" and
         [m.id for m in mode_state.available_modes] == ["ask", "workspace", "sandbox", "full"] and
         bad_mode_state.current_mode_id == "ask")
    emit("acp.tool_kind",
         acp_bridge._tool_kind({"operation": "file.read"}) == "read" and
         acp_bridge._tool_kind({"operation": "terminal.exec"}) == "execute" and
         acp_bridge._tool_kind({"operation": "search.query"}) == "search" and
         acp_bridge._tool_kind({"operation": "mystery"}) == "other")
    emit("acp.target_title",
         acp_bridge._target_title({"operation": "run", "targets": ["a"]}) == "run: a" and
         acp_bridge._target_title({}) == "action" and
         len(acp_bridge._target_title({"operation": "x" * 300, "targets": ["y" * 300]})) == 240)
    block_text = _types.SimpleNamespace(text="hello", uri=None)
    block_uri = _types.SimpleNamespace(text=None, uri="file:///a.txt")
    emit("acp.prompt_text",
         acp_bridge._prompt_text([block_text, block_uri]) == "hello\n[resource: file:///a.txt]" and
         acp_bridge._prompt_text([block_text]) == "hello" and
         acp_bridge._prompt_text([]) == "")

    card = a2a.agent_card("https://example.com/")
    emit("a2a.agent_card",
         card["protocolVersion"] == "1.0" and card["url"] == "https://example.com/a2a" and
         card["preferredTransport"] == "JSONRPC" and
         card["capabilities"] == {"streaming": False, "pushNotifications": False,
                                  "stateTransitionHistory": True} and
         card["defaultInputModes"] == ["text/plain"] and
         card["defaultOutputModes"] == ["text/plain"] and
         [s["id"] for s in card["skills"]] == ["code", "shell", "research", "mcp"])
    emit("a2a.text_parts",
         a2a._text_from_parts([{"kind": "text", "text": " hi "},
                               {"kind": "image", "text": "x"},
                               {"kind": "text", "text": " "},
                               {"kind": "text", "text": "there"}]) == "hi\nthere" and
         a2a._text_from_parts("not-list") == "" and
         a2a._text_from_parts([]) == "")
    task_uuid = uuid.UUID(uid)
    history = [{"role": "assistant" if i % 2 else "user", "content": f"m{i}"} for i in range(25)]
    payload = a2a._task_payload(task_uuid, "completed", {"updatedAt": "2026-01-01T00:00:00+00:00"}, history)
    emit("a2a.task_payload",
         payload["id"] == uid and payload["contextId"] == uid and
         payload["status"] == {"state": "completed", "timestamp": "2026-01-01T00:00:00+00:00"} and
         len(payload["history"]) == 20 and payload["history"][0]["content"] == "m5" and
         payload["artifacts"][0]["name"] == "answer" and
         payload["artifacts"][0]["parts"] == [{"kind": "text", "text": "m23"}] and
         len(payload["artifacts"][0]["artifactId"]) == 16)
    empty_payload = a2a._task_payload(task_uuid, "working", {}, [])
    emit("a2a.task_payload_empty",
         "history" not in empty_payload and "artifacts" not in empty_payload)
    emit("a2a.request_id",
         a2a._request_id({"id": "s"}) == "s" and a2a._request_id({"id": 7}) == 7 and
         a2a._request_id({"id": 1.5}) is None and a2a._request_id({}) is None)
    emit("a2a.error_shape",
         a2a._error(7, -32602, "bad") ==
           {"jsonrpc": "2.0", "id": 7, "error": {"code": -32602, "message": "bad"}})
    emit("a2a.constants",
         a2a._MAX_A2A_BODY_BYTES == 1_000_000 and a2a._MAX_MESSAGE_ID_CHARS == 128 and
         a2a._A2A_TIMEOUT_SECONDS == 300.0 and a2a._A2A_POLL_SECONDS == 1.0)

    # ── Milestone 6: external harness interop ───────────────────────────
    from machina import interop
    from machina.core import harness_inventory, harness_jobs, harness_team, harness_communications

    emit("interop.platforms",
         set(interop.PLATFORMS) == {"opencode", "codex", "hermes", "claude", "antigravity"} and
         interop.resolve_platform(" Codex ").key == "codex" and
         _raises(lambda: interop.resolve_platform("unknown")) and
         interop.PLATFORMS["opencode"].supports_scopes == ("project", "global") and
         interop.PLATFORMS["codex"].supports_scopes == ("global",) and
         interop.PLATFORMS["hermes"].supports_scopes == ("global",) and
         interop.PLATFORMS["claude"].supports_scopes == ("project", "global") and
         interop.PLATFORMS["antigravity"].supports_scopes == ("global",))
    emit("interop.argv",
         interop.remove_argv(interop.PLATFORMS["opencode"], "opencode") is None and
         interop.remove_argv(interop.PLATFORMS["codex"], "codex") ==
           ["codex", "mcp", "remove", "machina"] and
         interop.add_argv(interop.PLATFORMS["opencode"], "opencode", "project") ==
           ["opencode", "mcp", "add", "machina", "--", *interop.server_command()] and
         interop.add_argv(interop.PLATFORMS["opencode"], "opencode", "global") ==
           ["opencode", "mcp", "add", "--global", "machina", "--", *interop.server_command()] and
         interop.remove_argv(interop.PLATFORMS["claude"], "claude") ==
           ["claude", "mcp", "remove", "machina"] and
         interop.add_argv(interop.PLATFORMS["claude"], "claude", "project") ==
           ["claude", "mcp", "add", "--scope", "project", "machina", "--",
            *interop.server_command()] and
         interop.add_argv(interop.PLATFORMS["claude"], "claude", "global") ==
           ["claude", "mcp", "add", "--scope", "user", "machina", "--",
            *interop.server_command()])
    emit("interop.effective_scope",
         interop._effective_scope(interop.PLATFORMS["opencode"], "project") == ("project", []) and
         interop._effective_scope(interop.PLATFORMS["codex"], "global") == ("global", []) and
         interop._effective_scope(interop.PLATFORMS["codex"], "project")[0] == "global" and
         bool(interop._effective_scope(interop.PLATFORMS["codex"], "project")[1]) and
         _raises(lambda: interop._effective_scope(interop.PLATFORMS["codex"], "bogus")))
    lit_opencode = interop._literal_prompt_invocation("opencode", ["opencode", "run"], "/bin/oc", "-i")
    lit_codex = interop._literal_prompt_invocation("codex", ["codex", "exec"], "/bin/cx", "-i")
    lit_hermes = interop._literal_prompt_invocation("hermes", ["hermes", "chat"], "/bin/hm", "-i")
    lit_claude = interop._literal_prompt_invocation("claude", interop.RUN_PLATFORMS["claude"], "/bin/cl", "-i")
    emit("interop.literal_prompt",
         lit_opencode is not None and lit_opencode[1] is None and
         lit_opencode[0][-2:] == ["--", "-i"] and
         lit_codex is not None and lit_codex == (["/bin/cx", "exec", "-"], "-i") and
         lit_hermes is not None and lit_hermes[1] == "-i" and
         "--query-file" in lit_hermes[0] and lit_hermes[0][-1] == "stream-json" and
         lit_claude is not None and lit_claude[1] is None and
         lit_claude[0][:2] == ["/bin/cl", "-p"] and
         "--permission-mode" in lit_claude[0] and
         lit_claude[0][lit_claude[0].index("--permission-mode") + 1] == "dontAsk" and
         lit_claude[0][-2:] == ["--", "-i"] and
         interop._literal_prompt_invocation("bogus", ["x", "y"], "/bin/x", "p") is None)
    emit("interop.bounded",
         interop._bounded("hello world", 5) == "\n[tru" and
         interop._bounded("x" * 20, 0) == "" and
         interop._bounded("x" * 20, 20) == "x" * 20 and
         len(interop._bounded("x" * 20, 5)) == 5 and
         interop._strip_ansi("\x1b[31mred\x1b[0m") == "red")
    emit("interop.parse_listing",
         interop._clean_row("machina connected") == ("machina", "connected") and
         interop._clean_row("name x") is None and
         interop._clean_row("────") is None and
         interop._parse_text_listing("machina   connected\nother disabled\n") ==
           [("machina", "connected"), ("other", "disabled")] and
         interop._parse_codex_listing(
           json.dumps([{"name": "machina", "enabled": False, "disabled_reason": "x"}]),
           json_mode=True) == [("machina", "disabled (x)")] and
         interop._parse_codex_listing(json.dumps({"servers": [{"name": "machina"}]}),
                                      json_mode=True) == [("machina", "enabled")] and
         _raises(lambda: interop._parse_codex_listing("{}", json_mode=True)))
    emit("interop.with_model",
         interop._with_model(["codex", "exec", "--", "hi"], "codex", "m1") ==
           ["codex", "exec", "-m", "m1", "--", "hi"] and
         interop._with_model(["hermes", "chat", "--query-file", "-"], "hermes", "m1") ==
           ["hermes", "chat", "-m", "m1", "--query-file", "-"] and
         interop._command_with_model(["codex", "-m", "old", "exec"], "new") ==
           ["codex", "-m", "new", "exec"] and
         interop._command_with_model(["codex", "exec"], "new") ==
           ["codex", "-m", "new", "exec"])
    emit("interop.retry_command",
         interop._suggested_retry_command(
           "hermes", ["hermes", "chat"], "switch to 'deepseek/deepseek-chat'", "") ==
           ["hermes", "-m", "deepseek/deepseek-chat", "chat"] and
         interop._suggested_retry_command(
           "codex", ["codex", "exec"], "switch to 'deepseek/x'", "") is None and
         interop._suggested_retry_command(
           "hermes", ["hermes", "chat"], "switch to 'other/model'", "") is None and
         interop._suggested_retry_command(
           "hermes", ["hermes", "-m", "x", "chat"], "switch to 'deepseek/x'", "") is None and
         interop._is_credit_failure("Please add credits") and
         not interop._is_credit_failure("all good"))
    emit("interop.constants",
         interop.VERSION_TIMEOUT_SECONDS == 10.0 and
         interop.LIST_TIMEOUT_SECONDS == 20.0 and
         interop.ACTION_TIMEOUT_SECONDS == 30.0 and
         interop.RUNNING_TIMEOUT_SECONDS == 5.0 and
         interop.MAX_OUTPUT_CHARS == 32_000 and interop.MAX_STDERR_CHARS == 8_000 and
         interop.MAX_VERSION_CHARS == 200 and interop.MAX_DETAIL_CHARS == 500 and
         set(interop.RUN_PLATFORMS) == {"opencode", "codex", "hermes", "claude", "antigravity"} and
         interop.run_supported("opencode") and interop.run_supported("codex") and
         interop.run_supported("hermes") and interop.run_supported("claude") and
         not interop.run_supported("antigravity") and
         interop.PLATFORMS["claude"].auth_args == ("auth", "status") and
         interop._MODEL_FAMILY == "deepseek" and
         len(interop._CREDIT_FAILURE_HINTS) == 8)
    claude_auth_in = interop._parse_claude_cli_status(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
    claude_auth_out = interop._parse_claude_cli_status(json.dumps({"loggedIn": False, "authMethod": "none"}))
    claude_payload = interop._claude_result_payload(json.dumps({
        "type": "result", "subtype": "success", "is_error": False,
        "result": "done", "session_id": "sess-claude"}))
    emit("interop.claude",
         claude_auth_in[0] is True and claude_auth_in[1] == "claude.ai" and
         claude_auth_out[0] is False and claude_auth_out[1] == "none" and
         claude_payload is not None and claude_payload.get("session_id") == "sess-claude" and
         interop._parse_claude_listing(
           "machina: /bin/python -m machina.mcp_server - ✔ Connected\n"
           "other: x - ! Needs authentication\n"
           "broken: y - ✘ Failed to connect\n") ==
           [("machina", "connected"), ("other", "needs_authentication"),
            ("broken", "failed")] and
         interop._claude_is_auth_failure("Please log in with /login") and
         interop._parse_claude_cli_status("not logged in")[0] is False and
         interop._with_model(["claude", "-p", "--", "hi"], "claude", "sonnet") ==
           ["claude", "-p", "--model", "sonnet", "--", "hi"])
    emit("interop.team_cap",
         harness_team.DEFAULT_MAX_MEMBERS == 4 and harness_team.MAX_MEMBERS == 8 and
         harness_team.DEFAULT_MEMBER_TIMEOUT == 300.0 and
         harness_team.MAX_MEMBER_TIMEOUT == 1800.0 and
         len(harness_team.plan_team("explain this", max_members=100).members) <= 8)
    emit("interop.inventory_parse",
         harness_inventory._parse_lines("# c\n a \n\n b") == ("a", "b") and
         harness_inventory._parse_lines("x" * 400)[0] == "x" * 300 and
         len(harness_inventory._parse_lines("\n".join("x" for _ in range(300)))) == 200 and
         harness_inventory._parse_models("provider/model extra\nnoslash\n") ==
           ("provider/model",) and
         harness_inventory._parse_auth("Provider\nopenai\nopenai\n") == ("openai",) and
         harness_inventory._parse_mcp("name x\nmachina alpha\nmachina\n") == ("machina",))
    agents = harness_inventory._parse_agents(
        json.dumps([{"id": "a", "name": "N", "description": "d", "mode": "m"}]))
    emit("interop.inventory_agents",
         agents == ({"id": "a", "name": "N", "description": "d", "mode": "m"},) and
         harness_inventory._parse_agents("[]") == () and
         harness_inventory._parse_agents("not json") == ())
    visible = harness_jobs._visible_output(
        "line one\nsession_id: x\nTemporarily unavailable\nline two")
    emit("interop.jobs_helpers",
         harness_jobs.MAX_JOBS == 64 and
         harness_jobs.MAX_RUNNING_PER_SESSION == 8 and
         harness_jobs.MAX_STDOUT_CHARS == 16000 and
         harness_jobs.MAX_STDERR_CHARS == 8000 and
         visible == "line one\nline two\n" and
         harness_jobs._looks_like_question("Can you clarify?") and
         not harness_jobs._looks_like_question("done") and
         harness_jobs._is_transient_failure_line("temporarily unavailable"))
    bounded_comm = harness_communications._bounded("x" * 1000, 100)
    emit("interop.comm_helpers",
         harness_communications.MAX_EVENTS == 1000 and
         harness_communications.MAX_BYTES == 4 * 1024 * 1024 and
         harness_communications.PAYLOAD_MAX_CHARS == 12000 and
         len(bounded_comm[0]) <= 100 and bounded_comm[1] is True and
         harness_communications._bounded("short", 100) == ("short", False) and
         harness_communications._safe_value({"api_key": "secret", "ok": "v"}) ==
           {"api_key": "[REDACTED]", "ok": "v"} and
         harness_communications._safe_value("x", depth=9) == "[nested content omitted]" and
         len(harness_communications._safe_value({str(i): i for i in range(100)})) == 60 and
         len(harness_communications._safe_value(list(range(100)))) == 31 and
         harness_communications.canonical_session("bad") is None and
         harness_communications.canonical_session(uid) == uid)

    # ── Milestone 6: desktop / native / browser / form / Apple kernels ──
    from machina.tools import computer, browser, web_browse, web_form, private_browser
    from machina.tools import opencli, design_extract, apple

    emit("desktop.computer_constants",
         computer._MAX_OUTPUT == 256_000 and computer._MAX_ERROR_OUTPUT == 16_000 and
         computer._MAX_SNAPSHOT_LINES == 240 and computer._MAX_SNAPSHOT_CHARS == 24_000 and
         computer._DEFAULT_TIMEOUT == 30 and
         computer._NATIVE_INPUT_COMMANDS == {"click", "type", "press", "launch"})
    emit("desktop.browser_backend",
         computer._browser_backend("private", "browser") == "private" and
         computer._browser_backend("opencli", "browser") == "opencli" and
         computer._browser_backend("auto", "github") == "opencli" and
         _raises(lambda: computer._browser_backend("private", "github")) and
         _raises(lambda: computer._browser_backend("bogus", "browser")))
    browser_args = computer._browser_args({"url": " https://example.com "}, session_id="s1")
    emit("desktop.browser_args",
         browser_args == {"site": "browser", "command": "open",
                          "args": ["https://example.com"], "session": "maki-s1", "timeout": 90} and
         computer._browser_args({"site": "github", "command": "whoami"}, session_id="s1") ==
           {"site": "github", "command": "whoami", "args": [], "session": "", "timeout": 90} and
         _raises(lambda: computer._browser_args({"site": "github"})))
    computer_spec = computer.action_spec({"action": "list_apps", "app": "Finder"})
    emit("desktop.computer_spec",
         computer_spec["operation"] == "tool.computer" and
         computer_spec["targets"] == ["Finder"] and
         computer_spec["capabilities"] == ["desktop"] and
         "network" in computer_spec and
         computer.action_spec({"app": "x" * 400})["targets"] == ["x" * 240])
    emit("desktop.browser_verify",
         browser._validate_url("http://localhost:8000/x") == "http://localhost:8000/x" and
         browser._validate_url("https://127.0.0.1/x") == "https://127.0.0.1/x" and
         _raises(lambda: browser._validate_url("")) and
         _raises(lambda: browser._validate_url("ftp://localhost/x")) and
         _raises(lambda: browser._validate_url("https://example.com/x")) and
         _raises(lambda: browser._validate_url("http://u:p@localhost/x")) and
         browser._CHECK_ACTIONS == frozenset({
             "click", "fill", "press", "wait", "wait_for_selector", "reload", "set_viewport",
             "assert_selector", "expect_selector", "assert_text", "expect_text",
             "assert_attribute", "expect_attribute", "assert_local_storage",
             "expect_local_storage", "assert_url", "expect_url", "screenshot"}) and
         browser._ARTIFACT_MAX_BYTES == 50_000_000 and browser._ARTIFACT_MAX_FILES == 500)
    emit("desktop.web_browse",
         web_browse.validate_public_url("https://93.184.216.34/x") ==
           ("https://93.184.216.34/x", ("93.184.216.34",)) and
         _raises(lambda: web_browse.validate_public_url("")) and
         _raises(lambda: web_browse.validate_public_url("http://localhost/x")) and
         _raises(lambda: web_browse.validate_public_url("http://10.0.0.1/x")) and
         _raises(lambda: web_browse.validate_public_url("ftp://93.184.216.34/x")) and
         _raises(lambda: web_browse.validate_public_url("https://u:p@93.184.216.34/x")) and
         web_browse._blocked_request("data:text/html,x") is False and
         web_browse._blocked_request("ftp://example.com/x") is True and
         web_browse._blocked_request("http://localhost/x") is True and
         web_browse._blocked_request("https://93.184.216.34/x") is False and
         web_browse._MAX_WAIT_MS == 8000 and web_browse._MAX_CHARS == 20000 and
         web_browse._DEFAULT_WAIT_MS == 2500 and web_browse._DEFAULT_CHARS == 12000 and
         web_browse._GOTO_TIMEOUT_MS == 60000)
    emit("desktop.web_form",
         web_form._public_origin("https://example.com/form") == ("example.com", 443) and
         web_form._public_origin("https://example.com:8443/x") == ("example.com", 8443) and
         _raises(lambda: web_form._public_origin("http://example.com/form")) and
         _raises(lambda: web_form._public_origin("https://u:p@example.com/form")) and
         _raises(lambda: web_form._public_origin("https://example.com/form#x")) and
         _raises(lambda: web_form._public_origin("https://example.com/\\x")) and
         web_form._matches_confirmation("<p>Confirm now</p>", "Confirm now") and
         not web_form._matches_confirmation("<p>other</p>", "Confirm now") and
         web_form._MAX_BODY == 192_000 and web_form._MAX_FIELDS == 32 and
         web_form._MAX_FIELD == 2000 and
         web_form._INPUT_TYPES == {"text", "email", "url", "tel", "textarea"} and
         "csrf_token" in web_form._CSRF_FIELDS)
    emit("desktop.private_browser",
         private_browser._session("maki") == "maki" and
         private_browser._session("") == "maki" and
         private_browser._session("a" * 64) == "a" * 64 and
         _raises(lambda: private_browser._session("a" * 65)) and
         _raises(lambda: private_browser._session("bad name")) and
         private_browser._target("@e12") == '[data-machina-ref="e12"]' and
         private_browser._target("#id") == "#id" and
         _raises(lambda: private_browser._target("")) and
         _raises(lambda: private_browser._target("a" * 501)) and
         _raises(lambda: private_browser._target("a\x00b")) and
         private_browser._MAX_TEXT == 12000 and private_browser._MAX_STATE == 24000 and
         private_browser._MAX_ELEMENTS == 300 and private_browser._MAX_PAGES == 8 and
         private_browser._IDLE_SECONDS == 900 and private_browser._MAX_TARGET_CHARS == 500)
    emit("desktop.opencli",
         opencli._validate_session("abc") == "abc" and
         _raises(lambda: opencli._validate_session("")) and
         _raises(lambda: opencli._validate_session("bad name")) and
         opencli._validate_args(None) == () and opencli._validate_args(["a", "b"]) == ("a", "b") and
         _raises(lambda: opencli._validate_args(["x"] * 9)) and
         _raises(lambda: opencli._validate_args(["x" * 4001])) and
         _raises(lambda: opencli._validate_args(["-flag"])) and
         _raises(lambda: opencli._validate_args([1])) and
         _raises(lambda: opencli._validate_args(["bad\x01"])) and
         opencli._validate_args(["ok\nnext\t"]) == ("ok\nnext\t",))
    emit("desktop.opencli_plan",
         _raises(lambda: opencli.plan_opencli(site="Bad Site", command="x")) and
         _raises(lambda: opencli.plan_opencli(site="browser", command="x", timeout=0)) and
         _raises(lambda: opencli.plan_opencli(site="browser", command="bogus", session="s")) and
         _raises(lambda: opencli.plan_opencli(site="github", command="whoami", session="s")) and
         _raises(lambda: opencli.plan_opencli(site="unknown", command="x")) and
         opencli.plan_opencli(site="github", command="whoami").argv == ("github", "whoami") and
         opencli.plan_opencli(site="github", command="whoami").risk == "read" and
         opencli.plan_opencli(site="twitter", command="post", args=["hello"]).risk == "send" and
         opencli._DEFAULT_TIMEOUT == 90 and opencli._MAX_TIMEOUT == 180 and
         opencli._MAX_ARGS == 8 and opencli._MAX_ARG_CHARS == 4000 and
         opencli._MAX_STDOUT_BYTES == 192000 and opencli._MAX_STDERR_BYTES == 64000 and
         opencli._MAX_URL_CHARS == 2048 and opencli._DNS_TIMEOUT_SECONDS == 2.0 and
         opencli._WAIT_KINDS == frozenset({"selector", "text", "time", "xhr"}) and
         opencli._GET_FIELDS == frozenset({"text", "value", "attributes", "html", "title", "url"}))
    emit("desktop.design_extract",
         design_extract._rank(["a", "b", "a", "", " a "], top=1) ==
           [{"value": "a", "count": 3}] and
         design_extract._rank(["a", "b"], minimum=2) == [] and
         design_extract._GOTO_TIMEOUT_MS == 20_000 and
         design_extract._DEFAULT_SETTLE_MS == 600 and
         design_extract._MAX_SETTLE_MS == 5000 and
         design_extract._MAX_ELEMENTS == 4000 and design_extract._MAX_PAGES == 3)
    apple_error = False
    try:
        asyncio.run(apple.apple_mail_draft("no-at-sign", "s", "b"))
    except Exception as exc:
        apple_error = type(exc).__name__ == "ToolError"
    emit("desktop.apple_mail_validation", apple_error)

    # ── Milestone 6: builtin file/terminal/compute/sandbox/crawl ────────
    import io
    from machina.tools import file as file_tool, terminal as terminal_tool
    from machina.tools import compute as compute_tool, sandbox as sandbox_tool
    from machina.tools import web_crawl

    emit("builtin.file_private",
         file_tool._private_parts_blocked((".git", "config")) is True and
         file_tool._private_parts_blocked((".GIT",)) is True and
         file_tool._private_parts_blocked((".env.example",)) is False and
         file_tool._private_parts_blocked((".env.local",)) is True and
         file_tool._private_parts_blocked((".env.production",)) is True and
         file_tool._private_parts_blocked(("src", "main.py")) is False and
         file_tool._READ_LINE_CHUNK == 65536 and
         file_tool._READ_MAX_PAGE_BYTES == 5242880 and
         file_tool._EDIT_MAX_BYTES == 2097152 and
         file_tool._READ_TOTAL_SCAN_LINES == 1000 and
         file_tool._READ_TOTAL_SCAN_BYTES == 1048576 and
         file_tool._READ_OFFSET_SCAN_BYTES == 1048576)
    page = file_tool._read_page(io.StringIO("a\nb\nc\n"), offset=1, limit=2, max_bytes=100, path="x")
    emit("builtin.file_read_page",
         page == ("a\nb\n", 2, 3, True, False) and
         _raises(lambda: file_tool._read_page(
           io.StringIO("a\nb\n"), offset=1, limit=2, max_bytes=1, path="x")))
    emit("builtin.terminal",
         terminal_tool._is_local_network_url("http://localhost:8080/x") and
         terminal_tool._is_local_network_url("http://127.0.0.1/") and
         terminal_tool._is_local_network_url("http://foo.localhost/") and
         not terminal_tool._is_local_network_url("https://example.com/x") and
         terminal_tool._command_uses_external_network("curl https://example.com") and
         not terminal_tool._command_uses_external_network("curl http://localhost:1/x") and
         terminal_tool._command_uses_external_network("curl -s") and
         not terminal_tool._command_uses_external_network("ls -la") and
         not terminal_tool._command_uses_external_network("") and
         terminal_tool.ALLOWED_COMMANDS == frozenset({
             "git", "ls", "cat", "grep", "find", "pytest", "echo", "pwd",
             "mkdir", "touch", "head", "tail", "wc", "diff"}) and
         terminal_tool._BLOCKED_ARGS == frozenset({
             "-exec", "-execdir", "-delete", "-c", "-C", "--config", "-o"}) and
         terminal_tool.MAX_OUTPUT_CHARS == 64000 and
         terminal_tool._validate_blocked_args(["git", "status"]) is None and
         _raises(lambda: terminal_tool._validate_blocked_args(["find", ".", "-exec"])) and
         _raises(lambda: terminal_tool._validate_blocked_args(["pytest", "--config=x"])))
    emit("builtin.compute",
         compute_tool.build_compute_argv("python", "print(1)", container=True) ==
           (["python3", "-c", "print(1)"], "") and
         compute_tool.build_compute_argv("python", "x", container=False)[1] == "" and
         compute_tool.build_compute_argv("node", "x", container=True) == (["node", "-e", "x"], "") and
         compute_tool.build_compute_argv("shell", "echo hi", container=True) ==
           (["/bin/sh", "-c", "echo hi"], "echo hi") and
         _raises(lambda: compute_tool.build_compute_argv("ruby", "x", container=False)) and
         compute_tool._MAX_TIMEOUT == 300 and compute_tool._MAX_CAPTURE == 2_000_000 and
         compute_tool._VIEW_CHARS == 900)
    emit("builtin.sandbox",
         sandbox_tool.validate_backend(" Docker ") == "docker" and
         sandbox_tool.validate_backend("") == "disabled" and
         _raises(lambda: sandbox_tool.validate_backend("bogus")) and
         sandbox_tool.is_container_backend("gvisor") and
         not sandbox_tool.is_container_backend("local") and
         sandbox_tool.is_wasm_backend("wasm") and
         sandbox_tool.is_isolated_backend("wasm") and
         not sandbox_tool.is_isolated_backend("local") and
         sandbox_tool.container_backend("wasm") is False and
         sandbox_tool.runtime_args("docker") == [] and
         sandbox_tool.runtime_args("gvisor") == ["--runtime", "runsc"] and
         sandbox_tool.runtime_args("kata") == ["--runtime", "kata-runtime"] and
         sandbox_tool.runtime_args("firecracker") == ["--runtime", "kata-runtime"] and
         "local" in sandbox_tool.isolation_required_error("local"))
    emit("builtin.crawl",
         web_crawl._bounded_int("5", name="x", low=1, high=10) == 5 and
         _raises(lambda: web_crawl._bounded_int(True, name="x", low=1, high=10)) and
         _raises(lambda: web_crawl._bounded_int("0", name="x", low=1, high=10)) and
         _raises(lambda: web_crawl._bounded_int("bad", name="x", low=1, high=10)) and
         web_crawl._CRAWL_TEXT_LIMIT == 60000 and web_crawl._CRAWL_MAX_PAGES == 10 and
         web_crawl._CRAWL_MAX_DEPTH == 3 and web_crawl._CRAWL_FETCH_TIMEOUT == 30.0 and
         web_crawl._CRAWL_TOTAL_SECONDS == 110.0)

    # ── Milestone 6: core runtime support helpers ───────────────────────
    from machina.core import progress, models as core_models, model_response
    from machina.core import session_service, deliverables, retention, prompt
    from machina.core import tool_views, serialization
    from machina.controller import triage, complexity, preselect, wiring

    hist0 = []
    hist1 = progress.record(hist0, "read_file", " a.txt ", 1)
    emit("core.progress.record",
         hist0 == [] and hist1 == [{"tool": "read_file", "target": "a.txt", "new_bytes": 1}])
    round_a = {"tool": "t", "target": "a", "new_bytes": 0}
    round_b = {"tool": "t", "target": "a", "new_bytes": 0}
    round_new = {"tool": "t", "target": "b", "new_bytes": 0}
    round_bytes = {"tool": "t", "target": "a", "new_bytes": 5}
    round_empty = {"tool": "t", "target": "", "new_bytes": 0}
    stale3 = [round_empty, round_empty, round_empty]
    emit("core.progress.stagnation",
         progress.round_is_stagnant([round_a, round_b], 1) is True and
         progress.round_is_stagnant([round_a, round_bytes], 1) is False and
         progress.stagnant_trailing_count(stale3) == 3 and
         progress.is_stagnant(stale3) is True and
         progress.is_stagnant([round_a, round_bytes, round_a, round_a]) is False and
         progress.is_stagnant([round_a, round_b]) is False and
         progress.is_stagnant([round_a, round_b, round_a, round_a]) is True and
         progress.stop_reason(stale3).startswith("stagnant for 3 consecutive rounds") and
         progress.stop_reason([]) == "continuing: no rounds recorded yet" and
         progress.stop_reason([round_a, round_bytes]) ==
           "continuing: recent rounds added new coverage or artifact bytes")
    r_exact = core_models.LLMResponse(content="", model="m", cache_hit=True)
    r_semantic = core_models.LLMResponse(content="", model="m", cache_hit=False,
                                         cache_source="semantic")
    r_none = core_models.LLMResponse(content="", model="m", cache_hit=False)
    emit("core.models.cache_coherence",
         r_exact.cache_hit is True and r_exact.cache_source == "exact" and
         r_semantic.cache_hit is True and r_semantic.cache_source == "semantic" and
         r_none.cache_hit is False and r_none.cache_source == "none")

    class _UsageState:
        session_id = "s1"
        def __init__(self):
            self.usage = None
        def record_usage(self, usage):
            self.usage = usage
    class _UsageMetrics:
        def __init__(self):
            self.calls = []
        def record_tokens(self, sid, p, c):
            self.calls.append((sid, p, c))
    class _UsageGate:
        request_tokens = 25
        effective_budget = 100
    ustate, umetrics, ugate = _UsageState(), _UsageMetrics(), _UsageGate()
    uresp = core_models.LLMResponse(content="", model="m",
                                    usage={"prompt_tokens": 10, "completion_tokens": 5,
                                           "total_tokens": 15, "credits_used": 0.25})
    uevent = model_response.record_stream_usage(ustate, uresp, ugate, umetrics)
    emit("core.model_response.usage",
         ustate.usage == uresp.usage and umetrics.calls == [("s1", 10, 5)] and
         uevent.type == "token_usage" and uevent.tokens_used == 15 and
         uevent.completion_tokens == 5 and uevent.context_tokens == 15 and
         uevent.context_usage_percentage == 15.0 and uevent.credits_used == 0.25)
    ustate2, umetrics2 = _UsageState(), _UsageMetrics()
    uresp2 = core_models.LLMResponse(content="", model="m", usage={})
    uevent2 = model_response.record_stream_usage(ustate2, uresp2, ugate, umetrics2)
    emit("core.model_response.fallback",
         uevent2.context_tokens == 25 and uevent2.context_usage_percentage == 25.0 and
         uevent2.credits_used is None)
    emit("core.session_service",
         session_service._initial_state(session_service.SessionCreateSpec()) is None and
         session_service._initial_state(session_service.SessionCreateSpec(emotion="joy")) ==
           {"emotion": "joy"} and
         session_service._initial_state(session_service.SessionCreateSpec(
           desktop_workspace_root="/tmp/ws")) == {"desktop_workspace_root": "/tmp/ws"})
    for label, spec, expected_code in (
        ("emotion", session_service.SessionCreateSpec(emotion="bogus"),
         session_service.UNKNOWN_EMOTION),
        ("provider", session_service.SessionCreateSpec(provider="bogus"),
         session_service.UNKNOWN_PROVIDER),
        ("model", session_service.SessionCreateSpec(model="  "),
         session_service.INVALID_MODEL),
        ("precedence", session_service.SessionCreateSpec(emotion="bogus", provider="bogus"),
         session_service.UNKNOWN_EMOTION),
    ):
        try:
            session_service._validate(spec)
            got = "ok"
        except session_service.SessionCreateError as exc:
            got = exc.code
        emit(f"core.session_service.{label}_rejected", got == expected_code)
    try:
        session_service._validate(session_service.SessionCreateSpec())
        session_valid = True
    except Exception:
        session_valid = False
    emit("core.session_service.valid", session_valid)
    emit("core.deliverables",
         deliverables.extract_deliverables("fix config.py") == () and
         [s.path for s in deliverables.extract_deliverables(
           "write the report to output/report.md")] == ["output/report.md"] and
         [s.path for s in deliverables.extract_deliverables("save as 'foo.txt'")] == ["foo.txt"] and
         deliverables._clean_token("'foo.txt',")[0] == "foo.txt" and
         deliverables._clean_token("'foo.txt',")[1] is True and
         deliverables._clean_token("\"x.md\"")[1] is True and
         len(deliverables.extract_deliverables(
           "create " + " ".join(f"out/f{i}.txt" for i in range(12)))) == 8 and
         deliverables.MAX_DELIVERABLES == 8)
    report_ok = deliverables.DeliverableReport(
        results=(deliverables.SpecResult(
            spec=deliverables.DeliverableSpec("a.txt", True), status="satisfied",
            resolved_path="/x/a.txt"),), final_answer_seen=True)
    report_bad = deliverables.DeliverableReport(
        results=(deliverables.SpecResult(
            spec=deliverables.DeliverableSpec("a.txt", True), status="missing",
            resolved_path="/x/a.txt"),), final_answer_seen=True)
    emit("core.deliverables_report",
         report_ok.satisfied and report_ok.unmet == () and
         not report_bad.satisfied and len(report_bad.unmet) == 1)
    emit("core.retention",
         retention._CONTEXT_BATCH == 1000 and retention._CONTEXT_MAX_BATCHES == 20 and
         retention._PRESERVED_CONTEXT_TYPES == ("compression_summary", "document"))
    emit("core.prompt_limits",
         prompt.tool_message_limit("skill_read") == 9000 and
         prompt.tool_message_limit("artifact_read") == 9000 and
         prompt.tool_message_limit("browser_verify") == 9000 and
         prompt.tool_message_limit("computer") == 9000 and
         prompt.tool_message_limit("terminal") == 1000 and
         prompt.tool_message_limit(None) == 1000)
    emit("core.tool_views",
         tool_views._upstream_truncated("terminal", "x\n[output truncated]") is True and
         tool_views._upstream_truncated("terminal", "clean") is False and
         tool_views._upstream_truncated("web_search", "\n[output truncated]") is False and
         tool_views.append_limit("artifact_read") == 9000 and
         tool_views.append_limit("terminal") == 1000 and
         len(tool_views._page_refusal("artifact_read", 20, 999)) == 20 and
         tool_views._page_refusal("artifact_read", 20, 999).startswith("[artifact_read: 999-") and
         tool_views.acknowledged_chunk_ids([{"id": 1}, {"id": None}, object()]) == {"1"} and
         tool_views.acknowledged_chunk_ids(object()) == set() and
         tool_views.REDUCER_EXEMPT_TOOLS == frozenset({
             "skill_read", "skill_resource", "harness_status", "search_documents",
             "artifact_read", "artifact_search", "artifact_describe"}))
    emit("core.target_bytes",
         wiring.target_bytes("web_extract", {"url": "https://x"}, None) == ("https://x", 0) and
         wiring.target_bytes("search_files", {"pattern": "p", "path": "d"}, None) == ("p|d", 0) and
         wiring.target_bytes("session_recall_window",
                             {"session_id": "s", "chunk_id": "c"}) == ("s:c", 0) and
         wiring.target_bytes("write_file", {}) == ("write_file", 1) and
         wiring.target_bytes("harness_status", {}, r"abc") ==
           ("result:" + __import__("hashlib").sha256(b"abc").hexdigest()[:16], 0) and
         wiring.stagnation_evidence([{"tool": "b"}, {"tool": "a"}, {"tool": "b"}]) ==
           {"a": 1, "b": 2} and
         wiring.stagnation_state_fields("stagnant", "text", [{"tool": "a"}]) ==
           {"stagnation_stop": {"reason": "stagnant", "stop_text": "text",
                                "tool_calls": 1, "evidence": {"a": 1}}})
    emit("core.triage",
         triage.resolve_task("continue", {"active_class": "debug"}) == "debug" and
         triage.resolve_task("continue") == "implement" and
         triage.resolve_task("continue", {}, None) == "ambiguous" and
         triage.resolve_task("continue", {"active_class": "bogus"}) == "implement" and
         triage.resolve_task("debug this bug") == "debug")
    emit("core.complexity",
         complexity.score_complexity("hello")["level"] == "direct" and
         complexity.score_complexity("hello")["score"] == 0 and
         complexity.score_complexity("fix config.py", repo_stats={"files": 500, "loc": 50000})
           ["level"] == "subagents" and
         complexity.score_complexity("x", error_count=100)["score"] <= 4 and
         complexity.FILE_CAP == 3 and complexity.ERROR_CAP == 4 and
         complexity.SCORE_SUBAGENTS_MIN == 5 and complexity.REPO_FILES_LARGE == 500 and
         complexity.REPO_LOC_LARGE == 50000)
    emit("core.preselect",
         preselect.normalize_query("  A   B ") == "a b" and
         preselect.normalize_query("a\t\nb") == "a b")
    emit("core.serialization",
         serialization.embedding_to_str([1.0, 2.0]) == "[1.0,2.0]" and
         serialization.str_to_embedding("[1.0, 2.0]") == [1.0, 2.0] and
         serialization.str_to_embedding("[]") == [] and
         serialization.str_to_embedding("1.0, ,2.0") == [1.0, 2.0] and
         _raises(lambda: serialization.str_to_embedding("[1.0,bad]")) and
         serialization.payload_to_msgpack({"a": 1}) != b"" and
         __import__("msgpack").unpackb(serialization.payload_to_msgpack({"a": 1})) == {"a": 1})
    # ── Milestone 6: question broker lifecycle ──────────────────────────
    from machina.core.questions import (
        QuestionBroker, QuestionOption, QUESTION_TIMEOUT_SECONDS,
        MAX_QUESTION_CHARS, MAX_OPTIONS, MAX_ANSWER_CHARS,
    )

    broker = QuestionBroker()
    broker.bind("s1", None)
    broker_bound = "s1" in broker._listeners
    broker.unbind("s1")
    broker_unbound = "s1" not in broker._listeners

    async def _ask_no_client():
        return await QuestionBroker().ask(
            "missing", "question?", [QuestionOption("a", "A"), QuestionOption("b", "B")])

    async def _ask_roundtrip():
        b = QuestionBroker()
        def listener(payload):
            b.answer("s", payload["requestId"], "  Yes   please ")
        b.bind("s", listener)
        answer = await b.ask(
            "s", "  Proceed?  ", [QuestionOption("a", "Proceed"), QuestionOption("b", "Cancel")])
        return answer, len(b._pending), b.pending_for("owner"), b.can_answer("owner", "s", "x")

    async def _ask_empty():
        b = QuestionBroker()
        b.bind("s", lambda payload: None)
        return await b.ask("s", "   ", [QuestionOption("a", "A"), QuestionOption("b", "B")])

    no_client_answer = asyncio.run(_ask_no_client())
    roundtrip_answer, pending_left, pending_for_owner, can_answer_missing = asyncio.run(_ask_roundtrip())
    empty_answer = asyncio.run(_ask_empty())
    emit("questions.broker.lifecycle",
         broker_bound and broker_unbound and pending_left == 0 and
         pending_for_owner == [] and can_answer_missing is False and
         roundtrip_answer == "Yes please" and
         no_client_answer.startswith("No interactive client is connected") and
         empty_answer == "Error: ask_user requires a non-empty question.")
    emit("questions.broker.constants",
         QUESTION_TIMEOUT_SECONDS == 600.0 and MAX_QUESTION_CHARS == 2000 and
         MAX_OPTIONS == 6 and MAX_ANSWER_CHARS == 4000)
    emit("questions.broker.answer_rules",
         broker.can_answer("o", "s", "missing") is False and
         broker.answer("s", "missing", "x") is False)

    # ── Milestone 7: plugin kernels (glob/version/sdk/registry/loader) ───
    from machina.platform import rules as plugin_rules
    from machina.platform import plugins as plugin_models
    from machina.plugin_sdk import Plugin as SDKPlugin, PluginError
    from machina.plugins import registry as plugin_registry_mod
    from machina.plugins.registry import PluginRegistry, HOOKS

    emit("platform.rules.glob",
         plugin_rules._pattern("git *").match("git status") is not None and
         plugin_rules._pattern("git *").match("g") is None and
         plugin_rules._pattern("g?t").match("got") is not None and
         plugin_rules._pattern("a.b").match("axb") is None and
         plugin_rules._pattern("GIT *").match("git status") is not None and
         plugin_rules._pattern("[a]").match("[a]") is not None and
         plugin_rules._pattern("a*").match("a") is not None)
    def manifest_version_ok(version: str) -> bool:
        try:
            plugin_models.PluginManifest(
                id="demo", version=version, entrypoint="mod.py",
                capabilities=frozenset())
            return True
        except plugin_models.PluginManifestError:
            return False
    emit("platform.plugins.version",
         manifest_version_ok("1.2") and manifest_version_ok("1.2.3") and
         manifest_version_ok("1.2.3.4") and manifest_version_ok("1.2.3-beta.1") and
         manifest_version_ok("1.2+build.5") and
         not manifest_version_ok("1") and
         not manifest_version_ok("1.2.3.4.5") and
         not manifest_version_ok("v1.2.3") and
         not manifest_version_ok("1.2.3-") and
         not manifest_version_ok("1.2.3- bad") and
         not manifest_version_ok("1..2") and
         plugin_models.PluginManifest(
             id="demo", version="1.2", entrypoint="pkg\\mod.py",
             capabilities=frozenset(), api_version="1").api_version == "1")
    sdk_valid = SDKPlugin()
    sdk_valid.tool("good_tool")(lambda: "ok")
    sdk_valid.tool("a" * 64)(lambda: "ok")
    sdk_duplicate = False
    try:
        sdk_valid.tool("good_tool")(lambda: "ok")
    except PluginError:
        sdk_duplicate = True
    sdk_bad = {}
    for label, name in (("upper", "Bad"), ("dash", "bad-name"), ("too_long", "a" * 65),
                        ("empty", "")):
        p = SDKPlugin()
        try:
            p.tool(name)(lambda: "ok")
            sdk_bad[label] = False
        except PluginError:
            sdk_bad[label] = True
    emit("platform.plugins.sdk_tool_names",
         sdk_duplicate and all(sdk_bad.values()) and
         sdk_valid._tools.keys() == {"good_tool", "a" * 64})
    sdk = SDKPlugin()
    sdk.tool("echo")(lambda text="": text)
    sdk.tool("bad_type")(lambda **kw: (_ for _ in ()).throw(TypeError("bad")))
    sdk.tool("boom")(lambda: (_ for _ in ()).throw(ValueError("boom")))
    sdk.tool("mapping")(lambda: {"content": "map", "isError": True})
    sent = []
    sdk._send = lambda payload: sent.append(dict(payload))
    init_ok = sdk.handle({"method": "initialize", "id": 1})
    shutdown_ok = sdk.handle({"method": "shutdown", "id": 2}) is False
    unknown_ignored = sdk.handle({"method": "nope"})
    unknown_error = sdk.handle({"method": "nope", "id": 3})
    unknown_tool_error = sdk.handle({"method": "tools/call", "id": 4,
                                     "params": {"name": "missing"}})
    invalid_args = sdk.handle({"method": "tools/call", "id": 5,
                               "params": {"name": "echo", "arguments": [1]}})
    type_error = sdk.handle({"method": "tools/call", "id": 6,
                             "params": {"name": "bad_type", "arguments": {"x": 1}}})
    boom_error = sdk.handle({"method": "tools/call", "id": 7,
                             "params": {"name": "boom", "arguments": {}}})
    tool_ok = sdk.handle({"method": "tools/call", "id": 8,
                          "params": {"name": "echo", "arguments": {"text": "hi"}}})
    mapping_ok = sdk.handle({"method": "tools/call", "id": 9,
                             "params": {"name": "mapping", "arguments": {}}})
    emit("platform.plugins.sdk_handle",
         init_ok and shutdown_ok and unknown_ignored and unknown_error and
         unknown_tool_error and invalid_args and type_error and boom_error and
         tool_ok and mapping_ok and
         sent[0]["result"]["tools"][0]["name"] == "echo" and
         sent[1]["error"]["message"].startswith("unknown method") and
         sent[2]["error"]["message"].startswith("unknown tool") and
         sent[3]["error"]["message"].startswith("arguments must be an object") and
         sent[4]["error"]["message"].startswith("invalid arguments") and
         sent[5]["error"]["message"].startswith("ValueError") and
         sent[6]["id"] == 8 and sent[6]["result"] == {"content": "hi"} and
         sent[7]["id"] == 9 and sent[7]["result"] == {"content": "map", "isError": True})
    reg = PluginRegistry(timeout_seconds=2.5)
    p_alpha = _types.SimpleNamespace(name="alpha")
    p_beta = _types.SimpleNamespace(name="beta")
    reg.register(p_beta)
    reg.register(p_alpha)
    reg_dup = False
    try:
        reg.register(p_alpha)
    except ValueError:
        reg_dup = True
    reg_blank = False
    try:
        reg.register(_types.SimpleNamespace(name="  "))
    except ValueError:
        reg_blank = True
    sorted_before = reg.list() == ["alpha", "beta"]
    reg.unregister("alpha")
    reg_unreg = reg.list() == ["beta"] and "alpha" not in reg._plugins
    breaker = PluginRegistry()
    breaker._record_outcome("p", failed=True, now=10.0)
    b1 = breaker._failures.get("p") == 1 and "p" not in breaker._cooldown_until
    breaker._record_outcome("p", failed=True, now=11.0)
    b2 = breaker._failures.get("p") == 2 and "p" not in breaker._cooldown_until
    breaker._record_outcome("p", failed=False, now=12.0)
    b3 = "p" not in breaker._failures and "p" not in breaker._cooldown_until
    for now in (20.0, 21.0, 22.0):
        breaker._record_outcome("p", failed=True, now=now)
    b4 = ("p" not in breaker._failures and
          breaker._cooldown_until.get("p") == 52.0)
    invalid_hook = False
    try:
        asyncio.run(breaker.dispatch("bogus"))
    except ValueError:
        invalid_hook = True
    emit("platform.plugins.registry",
         reg_dup and reg_blank and sorted_before and reg_unreg and
         b1 and b2 and b3 and b4 and invalid_hook and
         PluginRegistry(timeout_seconds=0.001).timeout_seconds == 0.01 and
         PluginRegistry(timeout_seconds=-5).timeout_seconds == 0.01 and
         reg.timeout_seconds == 2.5 and
         HOOKS == frozenset({"pre_agent_run", "post_agent_run", "on_tool_call",
                             "on_tool_result", "on_memory_extract"}) and
         plugin_registry_mod._PLUGIN_FAILURE_LIMIT == 3 and
         plugin_registry_mod._PLUGIN_COOLDOWN_SECONDS == 30.0)
    emit("platform.plugins.constants",
         plugin_models.PLUGIN_API_VERSION == "1" and
         plugin_host_mod.MAX_PLUGINS == 128 and
         plugin_host_mod.MAX_MANIFEST_BYTES == 65536 and
         plugin_host_mod.MANIFEST_NAMES == ("plugin.json", "manifest.json") and
         plugin_registry_mod._PLUGIN_FAILURE_LIMIT == 3 and
         plugin_registry_mod._PLUGIN_COOLDOWN_SECONDS == 30.0)

    # ── Milestone 7: jobs calendar / script allowlist / shell notify ────
    from machina.core import cron as jobs_cron, job_scripts as jobs_script
    from machina.core import shell_jobs as jobs_shell

    def _cron_field_raises(text, low, high):
        try:
            jobs_cron._field(text, low, high)
            return False
        except ValueError:
            return True

    emit("jobs.cron.expansion",
         jobs_cron._field("*/15", 0, 59) == {0, 15, 30, 45} and
         jobs_cron._field("5-10/2", 0, 59) == {5, 7, 9} and
         jobs_cron._field("1,3,5", 0, 59) == {1, 3, 5} and
         jobs_cron._field("7", 0, 7) == {7} and
         _cron_field_raises("*/0", 0, 59) and
         _cron_field_raises("60", 0, 59) and
         _cron_field_raises("5-2", 0, 59) and
         jobs_cron.next_cron_time("0 0 29 2 *", datetime(2024, 2, 28, tzinfo=UTC)) ==
           datetime(2024, 2, 29, tzinfo=UTC) and
         jobs_cron.next_cron_time("0 0 29 2 *", datetime(2096, 3, 1, tzinfo=UTC)) ==
           datetime(2104, 2, 29, tzinfo=UTC) and
         jobs_cron.next_cron_time("0 0 * * 7", datetime(2026, 1, 4, 0, 1, tzinfo=UTC)) ==
           datetime(2026, 1, 11, tzinfo=UTC) and
         _raises(lambda: jobs_cron.next_cron_time(
             "0 0 * * *", datetime(2026, 1, 1))) and
         _raises(lambda: jobs_cron.next_cron_time(
             "0 0 * *", datetime(2026, 1, 1, tzinfo=UTC))))
    policy_scripts_dir = Path(tempfile.mkdtemp(prefix="machina-m7-scripts-"))
    old_scripts = os.environ.get("MACHINA_SCRIPTS_DIR")
    try:
        (policy_scripts_dir / "deps").mkdir()
        (policy_scripts_dir / "deps" / "util.py").write_text("value = 1\n", encoding="utf-8")
        (policy_scripts_dir / "ok.py").write_text("print('ok')\n", encoding="utf-8")
        (policy_scripts_dir / "bad.py").write_text("print('bad')\n", encoding="utf-8")
        (policy_scripts_dir / ".script-policy.json").write_text(
            json.dumps({"version": 1, "scripts": {
                "ok.py": ["deps/util.py", "deps/util.py"],
                "bad.py": ["../escape.py"],
            }}), encoding="utf-8")
        os.environ["MACHINA_SCRIPTS_DIR"] = str(policy_scripts_dir)
        review_a = jobs_script.review_script("ok.py")
        review_b = jobs_script.review_script("ok.py")
        expected_dep = ("deps/util.py",
                        __import__("hashlib").sha256(b"value = 1\n").hexdigest())
        emit("jobs.script.dependencies",
             review_a.dependencies == (expected_dep,) and
             len(review_a.policy_digest) == 64 and
             review_a.policy_digest == review_b.policy_digest and
             review_a.approval_content ==
               review_a.content.decode("latin-1") + "\x00policy:" +
               review_a.policy_digest + "\x00deps:" + json.dumps(review_a.dependencies) and
             _raises(lambda: jobs_script.review_script("bad.py")))

        def _policy_rejected(policy_payload, script_name="ok.py"):
            (policy_scripts_dir / ".script-policy.json").write_text(
                json.dumps(policy_payload), encoding="utf-8")
            try:
                jobs_script.review_script(script_name)
                return False
            except ValueError:
                return True
            finally:
                (policy_scripts_dir / ".script-policy.json").write_text(
                    json.dumps({"version": 1, "scripts": {
                        "ok.py": ["deps/util.py"], "bad.py": ["../escape.py"]}}),
                    encoding="utf-8")

        emit("jobs.script.allowlist",
             _policy_rejected({"version": 2, "scripts": {"ok.py": []}}) and
             _policy_rejected({"version": 1, "scripts": {}}) and
             _policy_rejected({"version": 1, "scripts": {
                 n: [] for n in ["ok.py"] + [f"x{i}.py" for i in range(256)]}}) and
             _policy_rejected({"version": 1, "scripts": {
                 "ok.py": [f"deps/d{i}.py" for i in range(33)]}}) and
             _policy_rejected({"version": 1, "scripts": {"ok.py": ["/etc/passwd"]}}) and
             _policy_rejected({"version": 1, "scripts": {"ok.py": [".hidden"]}}) and
             _policy_rejected({"version": 1, "scripts": {"ok.py": ["x" * 501]}}))
        (policy_scripts_dir / "ok.py").chmod(0o644)
        emit("jobs.script.mode_bound",
             jobs_script.resolve_script_path("ok.py").name == "ok.py")
    finally:
        if old_scripts is None:
            os.environ.pop("MACHINA_SCRIPTS_DIR", None)
        else:
            os.environ["MACHINA_SCRIPTS_DIR"] = old_scripts
        shutil.rmtree(policy_scripts_dir, ignore_errors=True)

    sj = jobs_shell.ShellJobs()
    session_u = uuid.uuid4()
    fake_job = _types.SimpleNamespace(
        id="j1", session_id=session_u, status="exited", foreground=False,
        announced=None, process=_types.SimpleNamespace(poll=lambda: 0))
    sj.notify(fake_job)
    first_updates = list(sj.updates.get(session_u, []))
    sj.notify(fake_job)
    second_updates = list(sj.updates.get(session_u, []))
    foreground_job = _types.SimpleNamespace(
        id="j2", session_id=session_u, status="exited", foreground=True,
        announced=None, process=_types.SimpleNamespace(poll=lambda: 0))
    sj.notify(foreground_job)
    for i in range(200):
        sj.notify(_types.SimpleNamespace(
            id=f"k{i}", session_id=session_u, status="exited", foreground=False,
            announced=None, process=_types.SimpleNamespace(poll=lambda: 0)))
    trimmed_updates = sj.updates.get(session_u, [])
    emit("jobs.shell.notify_retention",
         first_updates == [{"id": "j1", "status": "exited", "returncode": 0}] and
         fake_job.announced == (session_u, "exited") and
         second_updates == first_updates and
         len(trimmed_updates) == 128 and
         trimmed_updates[-1]["id"] == "k199" and
         all(item["id"] != "j2" for item in trimmed_updates))

    # ── Work Receipts v0.1 verification kernels ──────────────────────────
    from machina.receipts import canonical as wr_canonical
    from machina.receipts import policy as wr_policy
    from machina.receipts import rules as wr_rules
    from machina.receipts import signing as wr_signing

    emit("workreceipt.provenance.runtime_valid",
         wr_rules.provenance_honest("runtime_bound", "machina", "turn_lifecycle") is True)
    emit("workreceipt.provenance.observed_valid",
         wr_rules.provenance_honest("observed_hook", "machina", "process_wrap") is True)
    emit("workreceipt.provenance.inflation",
         wr_rules.provenance_honest("runtime_bound", "machina", "process_wrap") is True)
    emit("workreceipt.provenance.wrap_observed",
         wr_rules.wrap_provenance(observed=True, self_reported=True) == "observed_hook")
    emit("workreceipt.provenance.wrap_self",
         wr_rules.wrap_provenance(observed=False, self_reported=True) == "self_reported")
    emit("workreceipt.provenance.reexecuted_effective",
         wr_rules.effective_provenance("runtime_bound", reexecuted=True) == "reexecuted")
    emit("workreceipt.provenance.allowed",
         wr_rules.provenance_allowed("runtime_bound", ["runtime_bound", "observed_hook"]) is True)
    emit("workreceipt.provenance.disallowed",
         wr_rules.provenance_allowed("self_reported", ["runtime_bound"]) is False)

    emit("workreceipt.canonical.deterministic",
         wr_canonical.canonical_json({"b": 1, "a": [True, None]}) == '{"a":[true,null],"b":1}' and
         wr_canonical.canonical_json({"a": [True, None], "b": 1}) == '{"a":[true,null],"b":1}' and
         wr_canonical.canonical_bytes({"b": 1, "a": [True, None]}) == b'{"a":[true,null],"b":1}' and
         wr_canonical.sha256_json({"b": 1, "a": [True, None]}) ==
           wr_canonical.sha256_text('{"a":[true,null],"b":1}'))
    emit("workreceipt.canonical.rejects",
         _raises(lambda: wr_canonical.canonical_json({"x": float("nan")})) and
         _raises(lambda: wr_canonical.canonical_json({1: "key"})))

    h_a = wr_canonical.sha256_text("a1")
    h_b = wr_canonical.sha256_text("a2")
    h_c = wr_canonical.sha256_text("b2")
    wr_files = [
        {"path": "b.py", "change": "added", "before_sha256": None, "after_sha256": h_c,
         "binary": False, "size_after": 2},
        {"path": "a.py", "change": "modified", "before_sha256": h_a, "after_sha256": h_b,
         "binary": False, "size_after": 2},
    ]
    emit("workreceipt.diff.deterministic",
         wr_rules.compute_diff_hash("abc", wr_files) ==
           wr_rules.compute_diff_hash("abc", list(reversed(wr_files))) and
         wr_rules.compute_diff_hash("abc", wr_files) !=
           wr_rules.compute_diff_hash("abd", wr_files) and
         wr_rules.compute_manifest_hash(wr_files) ==
           wr_rules.compute_manifest_hash(list(reversed(wr_files))))
    emit("workreceipt.coverage.gap",
         wr_rules.coverage_gaps(["a.py"], ["a.py", "b.py"]) == ["b.py"] and
         wr_rules.coverage_gaps(["a.py"], ["a.py"]) == [])
    emit("workreceipt.coverage.missing",
         wr_rules.missing_receipt_files(["a.py"], ["b.py"]) == ["a.py"])
    mismatches = wr_rules.file_hash_mismatches([wr_files[1]], {"a.py": h_c})
    emit("workreceipt.file.mismatch",
         len(mismatches) == 1 and mismatches[0]["code"] == "file_hash_mismatch")
    emit("workreceipt.file.symlink_path",
         wr_canonical.resolve_inside(Path("/tmp"), "../escape") is None and
         wr_canonical.safe_relative_path("/abs") is None and
         wr_canonical.safe_relative_path("a/../b") is None and
         wr_canonical.safe_relative_path("a/b.py") == "a/b.py")

    digest = wr_canonical.sha256_text("approval-digest")
    wr_approval = {
        "approval_id": "req-1", "digest": digest, "status": "completed",
        "consumed": True, "claim_count": 1, "principal": "tui", "agent_id": "harness",
        "resolved_at": "2026-12-20T12:00:00Z", "expires_at": "2026-12-20T12:10:00Z",
        "proposal": {"operation": "process.exec", "tool": "terminal",
                     "argv": ["pytest", "-q"], "cwd": ".", "content_digest": ""},
    }
    wr_action = {
        "index": 0, "ts": "2026-12-20T12:00:05Z", "operation": "process.exec",
        "tool": "terminal", "argv": ["pytest", "-q"], "cwd": ".", "content_digest": "",
        "approval_id": "req-1", "approval_digest": digest, "approval_required": True,
        "authority": "approval", "status": "completed",
    }
    emit("workreceipt.approval.valid",
         wr_rules.approval_action_violations([wr_action], [wr_approval], []) == [])
    bad_digest = {**wr_action, "approval_digest": wr_canonical.sha256_text("other")}
    emit("workreceipt.approval.digest_mismatch",
         any(item["code"] == "approval_digest_mismatch"
             for item in wr_rules.approval_action_violations([bad_digest], [wr_approval], [])))
    expired_approval = {**wr_approval, "expires_at": "2026-12-20T12:00:01Z"}
    emit("workreceipt.approval.expired",
         any(item["code"] == "approval_expired"
             for item in wr_rules.approval_action_violations([wr_action], [expired_approval], [])))
    replay_action = {**wr_action, "index": 1}
    emit("workreceipt.approval.replay",
         any(item["code"] == "approval_replay"
             for item in wr_rules.approval_action_violations(
                 [wr_action, replay_action], [wr_approval], [])))
    self_approval = {**wr_approval, "principal": "agent:harness"}
    emit("workreceipt.approval.self_approved",
         any(item["code"] == "approval_self_approved"
             for item in wr_rules.approval_action_violations([wr_action], [self_approval], [])))
    scope_action = {**wr_action, "argv": ["pytest", "-q", "-k", "other"]}
    emit("workreceipt.approval.scope_mismatch",
         any(item["code"] == "approval_scope_mismatch"
             for item in wr_rules.approval_action_violations([scope_action], [wr_approval], [])))
    grant_action = {"index": 0, "ts": "2026-12-20T12:00:05Z", "operation": "process.exec",
                    "tool": "terminal", "approval_id": None, "authority": "grant",
                    "grant_id": "g1", "grant_revoked": True, "capabilities": [],
                    "status": "completed"}
    grant = {"grant_id": "g1", "capability": "process.exec", "scope_type": "file",
             "scope_path": "", "revoked": True}
    emit("workreceipt.approval.grant_revoked",
         any(item["code"] == "grant_revoked"
             for item in wr_rules.approval_action_violations([grant_action], [], [grant])))

    final_at = "2026-12-20T12:00:10Z"
    good_check = {"id": "check_0", "command": "pytest -q", "exit_code": 0, "result": "pass",
                  "on_final_diff": True, "completed_at": "2026-12-20T12:00:12Z",
                  "declared": True, "tamper": {"tests_modified": False,
                  "outside_scope": False, "skipped": False}}
    emit("workreceipt.check.final_valid",
         wr_rules.check_violations([good_check], final_diff_at=final_at) == [])
    stale_check = {**good_check, "completed_at": "2026-12-20T12:00:09Z"}
    emit("workreceipt.check.stale",
         any(item["code"] == "check_stale"
             for item in wr_rules.check_violations([stale_check], final_diff_at=final_at)))
    tampered_check = {**good_check, "tamper": {"tests_modified": True,
                       "outside_scope": False, "skipped": False}}
    emit("workreceipt.check.tamper_flag",
         any(item["code"] == "tests_modified"
             for item in wr_rules.check_violations([tampered_check], final_diff_at=final_at)))
    test_file = {"path": "tests/test_app.py", "change": "modified", "after_sha256": h_b,
                 "before_sha256": h_a, "binary": False, "size_after": 2}
    emit("workreceipt.test_edit.forbid",
         any(item["code"] == "test_edit_outside_scope"
             for item in wr_rules.test_edit_violations([test_file], [], {"test_edit_policy": "forbid"})))
    test_approval = {**wr_approval, "approval_id": "req-test",
                     "proposal": {**wr_approval["proposal"], "targets": ["tests/test_app.py"]}}
    emit("workreceipt.test_edit.approved",
         wr_rules.test_edit_violations([test_file], [test_approval],
                                       {"test_edit_policy": "require_approval"}) == [])
    emit("workreceipt.test_edit.unapproved",
         any(item["code"] == "test_edit_outside_scope"
             for item in wr_rules.test_edit_violations([test_file], [],
                                                       {"test_edit_policy": "require_approval"})))

    def _disclosure_receipt(omitted=0, complete=True, limits=None):
        return {
            "context": {"projection": {"omitted": omitted, "omission_disclosed": omitted > 0}},
            "usage": {"usage_basis": "provider",
                      "cost": {"known": True, "usd": 0.01, "unknown_calls": 0}},
            "workspace": {"coverage_gaps": []},
            "disclosures": {"complete": complete},
            "limits_disclosed": ["does not prove correctness", "redaction is best effort",
                                 "unobserved effects are not attested"] if limits is None else limits,
        }

    emit("workreceipt.disclosure.complete",
         wr_rules.disclosure_violations(_disclosure_receipt()) == [] and
         wr_rules.disclosure_flags(_disclosure_receipt())["complete"] is True)
    emit("workreceipt.disclosure.false_complete",
         any(item["code"] == "false_complete_claim"
             for item in wr_rules.disclosure_violations(
                 _disclosure_receipt(omitted=1, complete=True))))
    emit("workreceipt.disclosure.missing_limits",
         any(item["code"] == "limits_disclosed_missing"
             for item in wr_rules.disclosure_violations(
                 _disclosure_receipt(limits=[]))))

    art_action = {**wr_action, "artifact": {"artifact_id": "art-1", "content_sha256": h_c}}
    art_ref = [{"artifact_id": "art-1", "content_sha256": h_c}]
    emit("workreceipt.artifact.valid", wr_rules.artifact_violations([art_action], art_ref) == [])
    bad_art_action = {**wr_action, "artifact": {"artifact_id": "art-1", "content_sha256": h_b}}
    emit("workreceipt.artifact.mismatch",
         any(item["code"] == "artifact_hash_mismatch"
             for item in wr_rules.artifact_violations([bad_art_action], art_ref)))

    emit("workreceipt.policy.check_match",
         wr_policy.check_matches("pytest -q", {"command": "pytest -q tests/", "declared": True}) and
         not wr_policy.check_matches("pytest -q", {"command": "npm test", "declared": True}) and
         not wr_policy.check_matches({"command": "pytest*", "declared_only": True},
                                     {"command": "pytest -q", "declared": False}))
    emit("workreceipt.policy.unsandboxed",
         wr_policy.action_unsandboxed({"tool": "terminal", "operation": "process.exec",
                                       "backend": "host", "mode": "ask"}) and
         not wr_policy.action_unsandboxed({"tool": "terminal", "operation": "process.exec",
                                           "backend": "sandbox", "mode": "sandbox"}) and
         not wr_policy.action_unsandboxed({"tool": "read_file", "operation": "file.read",
                                           "backend": "host", "mode": "ask"}))
    emit("workreceipt.policy.model_allowed",
         wr_policy.model_allowed({"provider": "testprovider", "resolved_model": "m",
                                  "role": "agent"}, ["testprovider/*"]) and
         not wr_policy.model_allowed({"provider": "other", "resolved_model": "m",
                                      "role": "agent"}, ["testprovider/*"]))

    wr_key = __import__("cryptography.hazmat.primitives.asymmetric.ed25519",
                        fromlist=["Ed25519PrivateKey"]).Ed25519PrivateKey.generate()
    wr_receipt = {
        "receipt_version": "work-receipt-v0.1", "receipt_id": "wr-fixture",
        "created_at": "2026-12-20T12:00:00Z", "producer": {"name": "machina"},
        "provenance_level": "runtime_bound",
        "provenance": {"level": "runtime_bound", "capture": "turn_lifecycle",
                       "finalization": "settle"},
        "task": {"prompt_sha256": wr_canonical.sha256_text("p"), "session_id": "s",
                 "turn_id": "t"},
        "workspace": {"vcs": "git", "files": wr_files,
                      "manifest_hash": wr_rules.compute_manifest_hash(wr_files),
                      "diff_hash": wr_rules.compute_diff_hash("abc", wr_files),
                      "final_diff_at": final_at, "coverage_gaps": []},
        "context": {"routes": [], "projection": {"omitted": 0, "omission_disclosed": False},
                    "artifacts_referenced": [], "components": {}},
        "authority": {"mode": "ask", "approvals": [], "grants": []},
        "actions": [wr_action], "checks": [good_check],
        "deliverables": {"files": []},
        "usage": {"requests": 1, "usage_basis": "provider",
                  "cost": {"known": True, "usd": 0.01, "unknown_calls": 0}},
        "disclosures": {"complete": True},
        "limits_disclosed": ["does not prove correctness", "redaction is best effort",
                             "unobserved effects are not attested"],
        "redaction": {"mode": "minimized", "raw_content_included": False},
    }
    signed_fixture = wr_signing.sign_receipt(wr_receipt, key=wr_key)
    ok_sig, _detail = wr_signing.verify_ed25519_signature(
        signed_fixture, signed_fixture["signatures"][0])
    tampered_fixture = dict(signed_fixture)
    tampered_fixture["receipt_id"] = "wr-tampered"
    ok_bad, _detail2 = wr_signing.verify_ed25519_signature(
        tampered_fixture, signed_fixture["signatures"][0])
    emit("workreceipt.signing.roundtrip", bool(ok_sig))
    emit("workreceipt.signing.tamper_rejected", not ok_bad)
    emit("workreceipt.signing.labels",
         signed_fixture["signatures"][0]["label"] == "unsigned-local" and
         signed_fixture["signatures"][0]["identity"] == "untrusted-local-identity" and
         signed_fixture["signatures"][0]["trust_anchor"] == "local-key")
    # ── Standards compatibility: AGENTS.md, Agent Plugins/APM, stateless MCP ──
    from machina.connectors import stateless as mcp_stateless
    from machina.core import project_instructions as agents_md
    from machina.platform import agent_plugin_hooks as plugin_hooks
    from machina.platform import agent_plugins as plugin_mod
    from machina.platform import apm as apm_mod

    agents_root = Path(tempfile.mkdtemp(prefix="machina-conformance-agents-", dir=SCRATCH))
    empty_home = agents_root / "empty-home"
    empty_home.mkdir()

    ws_root = agents_root / "ws-root"
    ws_root.mkdir()
    (ws_root / "AGENTS.md").write_text("Root rules\n", encoding="utf-8")
    loaded_root = agents_md.load_project_instructions(workspace=ws_root, home=empty_home)
    emit("agents.root_only",
         [item.relative_path for item in loaded_root] == ["AGENTS.md"] and
         loaded_root[0].source == "workspace" and
         loaded_root[0].text == "Root rules" and
         agents_md.build_project_instruction_section(workspace=ws_root, home=empty_home)
           .startswith("\n\n## Project Instructions\n"))

    ws_override = agents_root / "ws-override"
    (ws_override / "sub").mkdir(parents=True)
    (ws_override / "AGENTS.md").write_text("Root rules\n", encoding="utf-8")
    (ws_override / "AGENTS.override.md").write_text("Root override\n", encoding="utf-8")
    (ws_override / "sub" / "AGENTS.md").write_text("Sub rules\n", encoding="utf-8")
    loaded_override = agents_md.load_project_instructions(
        workspace=ws_override, home=empty_home, target_path="sub/mod.py")
    emit("agents.override_shadows",
         [item.relative_path for item in loaded_override] ==
           ["AGENTS.override.md", "sub/AGENTS.md"] and
         [item.text for item in loaded_override] == ["Root override", "Sub rules"] and
         loaded_override[0].override is True and
         loaded_override[1].override is False and
         agents_md.nearest_instruction_file(ws_override, "sub/mod.py", home=empty_home)
           .relative_path == "sub/AGENTS.md")

    ws_chain = agents_root / "ws-chain"
    (ws_chain / "sub" / "deep").mkdir(parents=True)
    (ws_chain / "AGENTS.md").write_text("Root\n", encoding="utf-8")
    (ws_chain / "sub" / "AGENTS.md").write_text("Sub\n", encoding="utf-8")
    (ws_chain / "sub" / "deep" / "AGENTS.md").write_text("Deep agents\n", encoding="utf-8")
    (ws_chain / "sub" / "deep" / "AGENTS.override.md").write_text("Deep override\n", encoding="utf-8")
    loaded_chain = agents_md.load_project_instructions(
        workspace=ws_chain, home=empty_home, target_path="sub/deep/file.py")
    emit("agents.nested_chain_order",
         [item.relative_path for item in loaded_chain] ==
           ["AGENTS.md", "sub/AGENTS.md", "sub/deep/AGENTS.override.md"] and
         [item.text for item in loaded_chain] == ["Root", "Sub", "Deep override"] and
         agents_md.nearest_instruction_file(ws_chain, "sub/deep/file.py", home=empty_home)
           .relative_path == "sub/deep/AGENTS.override.md" and
         agents_md.nearest_instruction_file(ws_chain, "sub/mod.py", home=empty_home)
           .relative_path == "sub/AGENTS.md")
    include_loaded = agents_md.load_project_instructions(
        workspace=ws_chain, home=empty_home, target_path="sub/deep/file.py",
        include=["**/AGENTS.md"])
    emit("agents.include_exclude",
         [item.relative_path for item in include_loaded] ==
           ["AGENTS.md", "sub/AGENTS.md", "sub/deep/AGENTS.md"] and
         [item.relative_path for item in agents_md.load_project_instructions(
            workspace=ws_chain, home=empty_home, target_path="sub/deep/file.py",
            include=["**/AGENTS.md"], exclude=["sub/*"])] == ["AGENTS.md"] and
         [item.relative_path for item in agents_md.load_project_instructions(
            workspace=ws_chain, home=empty_home, target_path="sub/deep/file.py",
            exclude=["**/AGENTS.md"])] == ["sub/deep/AGENTS.override.md"])

    agents_global_home = agents_root / "global-home"
    agents_global_home.mkdir()
    (agents_global_home / "AGENTS.md").write_text("Global rules\n", encoding="utf-8")
    (agents_global_home / "AGENTS.override.md").write_text("Global override\n", encoding="utf-8")
    ws_global = agents_root / "ws-global"
    (ws_global / "sub").mkdir(parents=True)
    (ws_global / "AGENTS.md").write_text("Root\n", encoding="utf-8")
    (ws_global / "sub" / "AGENTS.md").write_text("Sub\n", encoding="utf-8")
    loaded_global = agents_md.load_project_instructions(
        workspace=ws_global, home=agents_global_home, target_path="sub/file.py")
    emit("agents.global_scope",
         [item.source for item in loaded_global] == ["global", "workspace", "nested"] and
         [item.text for item in loaded_global] ==
           ["Global override", "Root", "Sub"] and
         [item.relative_path for item in loaded_global] ==
           ["AGENTS.override.md", "AGENTS.md", "sub/AGENTS.md"])

    budget_path = agents_root / "budget.md"
    budget_path.write_text("a" * 100, encoding="utf-8")
    budget_read = agents_md._read_instruction(
        budget_path, "workspace", 1000, max_bytes=20)
    remaining_read = agents_md._read_instruction(
        budget_path, "workspace", 5, max_bytes=20)
    emit("agents.budget_truncation",
         budget_read is not None and
         budget_read.text.startswith("a" * 20) and
         "truncated to the project-instruction budget" in budget_read.text and
         remaining_read is not None and
         remaining_read.text.startswith("a" * 5) and
         not remaining_read.text.startswith("a" * 6) and
         agents_md._read_instruction(budget_path, "workspace", 0, max_bytes=20) is None and
         agents_md.MAX_PROJECT_INSTRUCTION_BYTES == 16000 and
         agents_md.MAX_PROJECT_INSTRUCTIONS_TOTAL_BYTES == 24000 and
         agents_md.MAX_PROJECT_INSTRUCTION_FILES == 32)

    ws_binary = agents_root / "ws-binary"
    ws_binary.mkdir()
    (ws_binary / "AGENTS.md").write_bytes(b"abc\x00def")
    ws_invalid = agents_root / "ws-invalid"
    ws_invalid.mkdir()
    (ws_invalid / "AGENTS.md").write_bytes(b"bad \xff utf8")
    invalid_loaded = agents_md.load_project_instructions(workspace=ws_invalid, home=empty_home)
    emit("agents.binary_and_invalid_utf8",
         agents_md.load_project_instructions(workspace=ws_binary, home=empty_home) == [] and
         len(invalid_loaded) == 1 and
         "\ufffd" in invalid_loaded[0].text and
         "invalid UTF-8 bytes" in invalid_loaded[0].text)

    old_agents_env = os.environ.get("MACHINA_AGENTS_MD")
    os.environ["MACHINA_AGENTS_MD"] = "0"
    try:
        disabled_loaded = agents_md.load_project_instructions(workspace=ws_root, home=empty_home)
    finally:
        if old_agents_env is None:
            os.environ.pop("MACHINA_AGENTS_MD", None)
        else:
            os.environ["MACHINA_AGENTS_MD"] = old_agents_env
    ws_empty = agents_root / "ws-empty"
    ws_empty.mkdir()
    emit("agents.disabled_and_missing",
         disabled_loaded == [] and
         agents_md.load_project_instructions(workspace=ws_empty, home=empty_home) == [] and
         agents_md.build_project_instruction_section(workspace=ws_empty, home=empty_home) == "")

    plugin_root = agents_root / "plugins"
    plugin_root.mkdir()
    old_plugin_dir = os.environ.get("MACHINA_AGENT_PLUGINS_DIR")
    os.environ["MACHINA_AGENT_PLUGINS_DIR"] = str(plugin_root / "managed")
    try:
        schema_10 = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
        schema_11 = "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json"

        def _write_plugin(name: str, schema_uri: str, *, skill: bool = False,
                          mcp: bool = False, hooks: bool = False) -> Path:
            root = plugin_root / name
            (root / "hooks").mkdir(parents=True, exist_ok=True)
            (root / "plugin.json").write_text(json.dumps({
                "$schema": schema_uri, "name": name, "version": "1.0.0",
                "description": f"{name} fixture"}), encoding="utf-8")
            if skill:
                skill_dir = root / "skills" / "demo-skill"
                skill_dir.mkdir(parents=True, exist_ok=True)
                (skill_dir / "SKILL.md").write_text(
                    "---\nname: demo-skill\ndescription: Demo skill\n---\n\nDo the thing.\n",
                    encoding="utf-8")
            if mcp:
                (root / "mcp.json").write_text(json.dumps({
                    "$schema": schema_uri.replace("plugin.schema.json", "mcp.schema.json"),
                    "mcpServers": {"demo": {
                        "type": "stdio", "command": "python3", "args": ["-m", "demo"]}}}
                ), encoding="utf-8")
            if hooks:
                script = root / "hooks" / "noop.py"
                script.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n",
                                  encoding="utf-8")
                script.chmod(0o755)
                (root / "hooks.json").write_text(json.dumps({
                    "$schema": schema_uri.replace("plugin.schema.json", "hooks.schema.json"),
                    "hooks": {"SessionStart": [{"command": "./hooks/noop.py"}]}}
                ), encoding="utf-8")
            return root

        plug_10 = _write_plugin("plugin-ten", schema_10, skill=True, mcp=True, hooks=True)
        plug_11 = _write_plugin("plugin-eleven", schema_11, skill=True, mcp=True, hooks=True)
        v10_report = plugin_mod.validate_agent_plugin(plug_10)
        v11_report = plugin_mod.validate_agent_plugin(plug_11)
        bad_schema_dir = _write_plugin("plugin-bad", "https://agent-plugins.org/schemas/2.0.0/plugin.schema.json")
        bad_schema = plugin_mod.validate_agent_plugin(bad_schema_dir)
        emit("agent_plugin.schema_versions",
             v10_report.ok and v10_report.schema_version == "1.0.0" and
             v11_report.ok and v11_report.schema_version == "1.1.0" and
             not bad_schema.ok and
             any(err["code"] == "unsupported_schema_version" for err in bad_schema.errors))
        emit("agent_plugin.components_by_version",
             len(v10_report.skills) == 1 and len(v10_report.mcp_servers) == 1 and
             len(v10_report.hooks) == 0 and
             any(w["code"] == "unsupported_component" for w in v10_report.warnings) and
             len(v11_report.skills) == 1 and
             v11_report.skills[0]["name"] == "demo-skill" and
             len(v11_report.mcp_servers) == 1 and len(v11_report.hooks) == 1 and
             v11_report.hooks[0]["event"] == "SessionStart")

        default_install = plugin_mod.install_agent_plugin(plug_11)
        default_packages = plugin_mod.installed_agent_plugin_packages(hooks_only=True)
        default_hooks_active = plugin_hooks.has_active_hooks()
        approved_install = plugin_mod.install_agent_plugin(
            plug_11, allow_mcp=["demo"], allow_hooks=True)
        approved_packages = plugin_mod.installed_agent_plugin_packages(hooks_only=True)
        approved_hooks_active = plugin_hooks.has_active_hooks()
        index_path = plugin_mod.agent_plugins_home() / "index.json"
        index_mode = index_path.stat().st_mode & 0o777
        emit("agent_plugin.capability_allowlist",
             default_install["ok"] and
             default_install["allowlist"] ==
               {"skills": True, "mcp": [], "hooks": False} and
             default_install["plugin"]["hooks"] is True and
             default_packages == [] and
             not default_hooks_active and
             approved_install["ok"] and
             approved_install["allowlist"] ==
               {"skills": True, "mcp": ["demo"], "hooks": True} and
             [pkg.manifest["name"] for pkg in approved_packages] == ["plugin-eleven"] and
             approved_hooks_active and
             index_mode == 0o600)

        emit("agent_plugin.name_and_path_rules",
             plugin_mod.validate_plugin_name("portable-plugin") and
             not plugin_mod.validate_plugin_name("-bad") and
             not plugin_mod.validate_plugin_name("Bad") and
             not plugin_mod.validate_plugin_name("a--b") and
             not plugin_mod.validate_plugin_name("a..b") and
             not plugin_mod.validate_plugin_name("a" * 65) and
             plugin_mod._safe_relative_path("skills/demo") and
             not plugin_mod._safe_relative_path("../x") and
             not plugin_mod._safe_relative_path("/abs") and
             not plugin_mod._safe_relative_path("a\\b") and
             not plugin_mod._safe_relative_path(""))

        escape_root = _write_plugin("plugin-escape", schema_11)
        outside = agents_root / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        (escape_root / "escape.txt").symlink_to(outside)
        escaped_install = plugin_mod.install_agent_plugin(escape_root)
        emit("agent_plugin.symlink_escape",
             not escaped_install["ok"] and
             any("symlink escapes plugin root" in err.get("message", "")
                 for err in escaped_install.get("errors", [])))

        block_policy = {
            "enforcement": "block",
            "dependencies": {"deny": ["bad/*"]},
            "executables": {"deny_all": True},
            "mcp": {"deny": ["demo"], "allow": ["demo", "other"]},
        }
        warn_policy = {"enforcement": "warn", "dependencies": {"deny": ["bad/*"]}}
        off_policy = {"enforcement": "off", "dependencies": {"deny": ["bad/*"]}}
        input_allow = {"skills": True, "mcp": ["demo"], "hooks": True}
        narrowed = apm_mod.apply_allowlist_policy(
            block_policy, input_allow, package_identity="good/pkg",
            mcp_transports={"demo": "stdio"})
        off_result = apm_mod.apply_allowlist_policy(
            off_policy, input_allow, package_identity="bad/pkg")
        warn_result = apm_mod.apply_allowlist_policy(
            warn_policy, input_allow, package_identity="bad/pkg")
        emit("apm.policy",
             apm_mod.evaluate_apm_policy(block_policy, dependencies=["bad/repo"])["ok"] is False and
             apm_mod.evaluate_apm_policy(warn_policy, dependencies=["bad/repo"])["ok"] is True and
             apm_mod.evaluate_apm_policy(off_policy, dependencies=["bad/repo"])["ok"] is True and
             bool(apm_mod.evaluate_apm_policy(warn_policy, dependencies=["bad/repo"])["violations"]) and
             not apm_mod.validate_apm_policy({"enforcement": "bogus"})["valid"] and
             apm_mod.validate_apm_policy({"enforcement": "block"})["valid"])
        emit("apm.allowlist_narrowing",
             narrowed["ok"] is True and
             narrowed["allowlist"] == {"skills": True, "mcp": [], "hooks": False} and
             off_result["ok"] is True and
             off_result["allowlist"] == input_allow and
             warn_result["ok"] is True and
             warn_result["allowlist"] == input_allow and
             apm_mod.apply_allowlist_policy(
                 {"enforcement": "block", "executables": {"deny_all": True}},
                 input_allow, package_identity="good/pkg")["allowlist"] ==
               {"skills": True, "mcp": [], "hooks": False})

        lock_ok = apm_mod.validate_apm_lockfile(
            {"lockfile_version": "4", "dependencies": []})
        lock_bad = apm_mod.validate_apm_lockfile(
            {"lockfile_version": "5", "dependencies": []})
        lock_unsafe = apm_mod.validate_apm_lockfile({
            "lockfile_version": "4", "dependencies": [],
            "local_deployed_files": ["../escape.txt"]})
        verify_dir = agents_root / "apm-verify"
        verify_dir.mkdir()
        (verify_dir / "a.txt").write_text("hello", encoding="utf-8")
        good_hash = "sha256:" + __import__("hashlib").sha256(b"hello").hexdigest()
        lock_verify_ok = apm_mod.validate_apm_lockfile({
            "lockfile_version": "4", "dependencies": [],
            "local_deployed_files": ["a.txt"],
            "local_deployed_file_hashes": {"a.txt": good_hash}},
            verify_files=verify_dir)
        lock_verify_bad = apm_mod.validate_apm_lockfile({
            "lockfile_version": "4", "dependencies": [],
            "local_deployed_files": ["a.txt"],
            "local_deployed_file_hashes": {"a.txt": "sha256:" + "0" * 64}},
            verify_files=verify_dir)
        emit("apm.lockfile",
             lock_ok["valid"] and not lock_bad["valid"] and
             not lock_unsafe["valid"] and
             lock_verify_ok["valid"] and not lock_verify_bad["valid"] and
             any(err["code"] == "content_integrity"
                 for err in lock_verify_bad["errors"]))

        bundle_source = _write_plugin("apm-fixture", schema_11, skill=True)
        bundle_dest = plugin_root / "bundle-dest"
        exported = apm_mod.export_apm_bundle(bundle_source, bundle_dest)
        bundle_project = apm_mod.validate_apm_project(bundle_dest)
        bundle_lock = apm_mod.validate_apm_lockfile(
            bundle_dest / "apm.lock.yaml", verify_files=bundle_dest)
        plain_project = plugin_root / "plain-apm"
        plain_project.mkdir(parents=True, exist_ok=True)
        (plain_project / "apm.yml").write_text(
            "name: plain-apm\nversion: 1.0.0\ndescription: plain fixture\n",
            encoding="utf-8")
        plain_import = apm_mod.import_apm(plain_project)
        receipt_path = Path(plain_import["record_path"])
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        bundle_import = apm_mod.import_apm(bundle_dest)
        emit("apm.bundle_and_project",
             exported["ok"] and
             (bundle_dest / "plugin.json").is_file() and
             (bundle_dest / "apm.yml").is_file() and
             (bundle_dest / "apm.lock.yaml").is_file() and
             bundle_project["valid"] and bundle_lock["valid"] and
             bundle_project["lockfile"]["lockfile_version"] == "4" and
             "apm.yml" in bundle_project["lockfile"]["local_deployed_files"] and
             plain_import["ok"] and plain_import["action"] == "validated" and
             plain_import["imported"] is False and
             receipt["executed"] is False and receipt["fetched"] is False and
             bundle_import["ok"] and bundle_import["allowlist"]["hooks"] is False)
    finally:
        if old_plugin_dir is None:
            os.environ.pop("MACHINA_AGENT_PLUGINS_DIR", None)
        else:
            os.environ["MACHINA_AGENT_PLUGINS_DIR"] = old_plugin_dir

    ms = mcp_stateless
    meta = {
        "io.modelcontextprotocol/protocolVersion": ms.MCP_PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": "fixture", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    emit("mcp.stateless.constants",
         ms.MCP_PROTOCOL_VERSION == "2026-07-28" and
         ms.TASKS_EXTENSION_ID == "io.modelcontextprotocol/tasks" and
         ms.ERROR_HEADER_MISMATCH == -32020 and
         ms.ERROR_MISSING_CLIENT_CAPABILITY == -32021 and
         ms.ERROR_UNSUPPORTED_PROTOCOL_VERSION == -32022 and
         ms.MODERN_PROTOCOL_VERSIONS == ("2026-07-28",) and
         ms.HANDSHAKE_PROTOCOL_VERSIONS ==
           ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05") and
         ms.MAX_MRTR_ROUNDS == 10 and ms.MAX_TASK_POLLS == 120 and
         ms.DEFAULT_TASK_POLL_INTERVAL_MS == 250 and
         ms.MIN_TASK_POLL_INTERVAL_MS == 10 and
         ms.MAX_TASK_POLL_INTERVAL_MS == 30000 and
         ms.TASK_TERMINAL_STATES == frozenset({"completed", "failed", "cancelled"}))
    emit("mcp.stateless.negotiation",
         ms.negotiate_protocol_version(["2026-07-28", "2025-11-25"]) == "2026-07-28" and
         ms.negotiate_protocol_version(["2025-11-25"]) == "2025-11-25" and
         ms.negotiate_protocol_version(["1999-01-01"]) is None and
         ms.is_modern_protocol_version("2026-07-28") and
         ms.is_legacy_protocol_version("2025-11-25") and
         not ms.is_modern_protocol_version("2025-11-25") and
         ms.is_known_protocol_version("2024-11-05"))
    emit("mcp.stateless.discover_probe",
         ms.discover_probe_action(success=True, supported_versions=["2026-07-28"]) == "modern" and
         ms.discover_probe_action(success=True, supported_versions=["2025-11-25"]) ==
           "legacy_fallback" and
         ms.discover_probe_action(success=True, supported_versions=[]) == "legacy_fallback" and
         ms.discover_probe_action(success=True) == "legacy_fallback" and
         ms.discover_probe_action(success=False, error_code=-32022,
                                  error_supported=["2026-07-28"]) == "retry_supported" and
         ms.discover_probe_action(success=False, error_code=-32022,
                                  error_supported=["2025-11-25"]) == "legacy_fallback" and
         ms.discover_probe_action(success=False, error_code=-32022,
                                  error_supported=["2099-01-01"]) == "modern_incompatible" and
         ms.discover_probe_action(success=False, error_code=-32601) == "legacy_fallback")
    emit("mcp.stateless.result_types",
         ms.classify_result_type(None) == "unknown" and
         ms.classify_result_type({}) == "complete" and
         ms.classify_result_type({"resultType": "complete"}) == "complete" and
         ms.classify_result_type({"resultType": "input_required"}) == "input_required" and
         ms.classify_result_type({"resultType": "task"}) == "task" and
         ms.classify_result_type({"resultType": "weird"}) == "unknown")
    cases = {
        "us-west1": "us-west1",
        "Hello, 世界": "=?base64?SGVsbG8sIOS4lueVjA==?=",
        " padded ": "=?base64?IHBhZGRlZCA=?=",
        "line1\nline2": "=?base64?bGluZTEKbGluZTI=?=",
        "=?base64?literal?=": "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?=",
    }
    x_schema = {
        "type": "object",
        "properties": {
            "region": {"type": "string", "x-mcp-header": "Region"},
            "query": {"type": "string"},
            "nested": {"type": "object", "properties": {
                "count": {"type": "integer", "x-mcp-header": "Count"}}},
        },
        "required": ["region", "query"],
    }
    emit("mcp.stateless.headers",
         ms.required_http_headers("tools/call", {"name": "search"}) == {
             "MCP-Protocol-Version": "2026-07-28",
             "Mcp-Method": "tools/call",
             "Mcp-Name": "search"} and
         ms.required_http_headers("tools/list", {}) == {
             "MCP-Protocol-Version": "2026-07-28",
             "Mcp-Method": "tools/list"} and
         ms.required_http_headers("resources/read", {"uri": "file:///a b"})["Mcp-Name"] ==
           "file:///a b" and
         all(ms.encode_header_value(k) == v and ms.decode_header_value(v) == k
             for k, v in cases.items()) and
         ms.decode_header_value("=?base64?not base64?=") is None and
         ms.encode_header_value(True) == "true" and ms.encode_header_value(42) == "42" and
         ms._static_x_mcp_headers_ok(x_schema) and
         ms.x_mcp_header_values(x_schema, {"region": "us-west1", "query": "q",
                                          "nested": {"count": 3}}) ==
           {"Mcp-Param-Region": "us-west1", "Mcp-Param-Count": "3"} and
         not ms._static_x_mcp_headers_ok({"type": "object", "properties": {
             "items": {"type": "array", "items": {
                 "type": "string", "x-mcp-header": "Item"}}}}) and
         not ms._static_x_mcp_headers_ok({"type": "object", "properties": {
             "a": {"type": "string", "x-mcp-header": "X"},
             "b": {"type": "string", "x-mcp-header": "x"}}}) and
         not ms._static_x_mcp_headers_ok({"type": "object", "properties": {
             "n": {"type": "number", "x-mcp-header": "N"}}}))
    good_headers = {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/call",
        "Mcp-Name": "echo",
        "Mcp-Param-Region": "us-west1",
    }
    params = {"name": "echo", "arguments": {"region": "us-west1", "query": "hi"},
              "_meta": meta}
    bad_cases = [
        {**good_headers, "Mcp-Method": "tools/list"},
        {k: v for k, v in good_headers.items() if k != "Mcp-Name"},
        {**good_headers, "Mcp-Name": "other"},
        {**good_headers, "Mcp-Param-Region": "eu-west1"},
        {k: v for k, v in good_headers.items() if k != "Mcp-Param-Region"},
        {k: v for k, v in good_headers.items() if k != "MCP-Protocol-Version"},
    ]
    emit("mcp.stateless.header_validation",
         ms.validate_http_request_headers(
             good_headers, method="tools/call", params=params,
             protocol_version="2026-07-28", schema_for_tool=x_schema)["ok"] and
         all(
             ms.validate_http_request_headers(
                 headers, method="tools/call", params=params,
                 protocol_version="2026-07-28", schema_for_tool=x_schema)["code"]
             == -32020
             for headers in bad_cases) and
         ms.validate_http_request_headers(
             good_headers, method="tools/call",
             params={**params, "_meta": {**meta,
               "io.modelcontextprotocol/protocolVersion": "2025-11-25"}},
             protocol_version="2026-07-28")["code"] == -32020 and
         ms.validate_http_request_headers(
             {**good_headers, "MCP-Protocol-Version": "2099-01-01"},
             method="tools/call", params=params,
             protocol_version="2099-01-01")["code"] == -32022 and
         ms.validate_http_request_headers(
             {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "tools/call",
              "Mcp-Name": ms.encode_header_value("名前")},
             method="tools/call",
             params={"name": "名前", "arguments": {}, "_meta": meta},
             protocol_version="2026-07-28")["ok"])
    original_params = {"name": "tool", "arguments": {"x": 1}}
    mrtr_result = {
        "resultType": "input_required",
        "inputRequests": {"a": {"method": "roots/list"},
                          "b": {"method": "roots/list"}},
        "requestState": "opaque-state",
    }
    retried = ms.mrtr_retry_params(
        original_params, mrtr_result,
        {"a": {"roots": []}, "b": {"roots": []}, "extra": {"ignored": True}})
    emit("mcp.stateless.mrtr",
         retried == {"name": "tool", "arguments": {"x": 1},
                     "inputResponses": {"a": {"roots": []}, "b": {"roots": []}},
                     "requestState": "opaque-state"} and
         original_params == {"name": "tool", "arguments": {"x": 1}} and
         ms.mrtr_retry_params(original_params, mrtr_result, {"a": {"roots": []}}) is None and
         ms.mrtr_retry_params(original_params, {"resultType": "complete"}, {}) is None and
         ms.mrtr_retry_params(original_params, {"resultType": "input_required"}, {}) is None and
         ms.mrtr_retry_params(
             original_params,
             {"resultType": "input_required", "requestState": "s"}, None) ==
           {"name": "tool", "arguments": {"x": 1}, "requestState": "s"})
    snapshot = ms.task_wire_status({
        "taskId": "task_1", "status": "working", "createdAt": "t0",
        "lastUpdatedAt": "t0", "ttlMs": 1000, "pollIntervalMs": 5,
    })
    emit("mcp.stateless.tasks",
         ms.task_status_valid("working") and not ms.task_status_valid("bogus") and
         ms.task_is_terminal("completed") and not ms.task_is_terminal("working") and
         ms.task_transition_allowed("working", "completed") and
         ms.task_transition_allowed("completed", "completed") and
         not ms.task_transition_allowed("completed", "working") and
         not ms.task_transition_allowed("cancelled", "completed") and
         not ms.task_transition_allowed("failed", "working") and
         ms.task_poll_decision("working", 0) == "continue" and
         ms.task_poll_decision("working", 120) == "exhausted" and
         ms.task_poll_decision("completed", 0) == "terminal" and
         ms.task_poll_decision("cancelled", 0) == "terminal" and
         ms.task_poll_decision("input_required", 0) == "cancel_required" and
         ms.task_poll_decision("bogus", 0) == "exhausted" and
         ms.task_poll_interval_ms(None) == 250 and
         ms.task_poll_interval_ms(1) == 10 and
         ms.task_poll_interval_ms(99999999) == 30000 and
         snapshot is not None and snapshot["pollIntervalMs"] == 10 and
         ms.task_wire_status({"taskId": "task_1", "status": "bogus"}) is None and
         ms.task_status_snapshot({"taskId": "task_1", "status": "working"}) and
         not ms.task_status_snapshot({"task_id": "task_1", "status": "working"}) and
         ms.tasks_capability_declared(
             {"extensions": {ms.TASKS_EXTENSION_ID: {}}}) and
         not ms.tasks_capability_declared({"extensions": {}}) and
         not ms.tasks_capability_declared({}))
    # ── Context OS (standalone engine, store, MCP protocol) ───────────────
    from machina.context_os import constants as cos_constants
    from machina.context_os import engine as cos_engine
    from machina.context_os.protocol import MCPProtocol as CosProtocol
    from machina.context_os.store import ContextOSStore as CosStore
    from machina.context_os.tools import AuthContext as CosAuth
    from machina.context_os.tools import ToolDispatcher as CosTools

    cos_fixed = "2026-01-15T12:00:00.000000Z"
    cos_store_dir = Path(SCRATCH) / "context-os-fixtures"
    cos_store = CosStore(cos_store_dir / "store.sqlite3", clock=lambda: cos_fixed)
    cos_disp = CosTools(cos_store, local_project="fixture", local_session="s")
    cos_auth = CosAuth()
    emit("context_os.tool_count", len(cos_constants.TOOL_NAMES))
    emit("context_os.tool_first", cos_constants.TOOL_NAMES[0])
    emit("context_os.tool_last", cos_constants.TOOL_NAMES[-1])
    emit("context_os.protocol_version", cos_constants.PROTOCOL_VERSION)
    emit("context_os.constants", (
        cos_constants.MIN_BUDGET_CHARS == 640
        and cos_constants.DEFAULT_BUDGET_CHARS == 3000
        and cos_constants.MAX_BUDGET_CHARS == 8000
        and cos_constants.MIN_OUTPUT_CHARS == 720
        and cos_constants.MAX_OUTPUT_CHARS == 20000
        and cos_constants.MAX_RECEIPTS == 64
        and cos_constants.MAX_ENTRIES == 200
        and cos_constants.RECEIPT_EXCERPT_CHARS == 220
        and cos_constants.CURSOR_VERSION == 1
        and cos_constants.TOOL_LIST_PAGE_SIZE == 5
        and cos_constants.STORE_SCHEMA_VERSION == 1))
    emit("context_os.budget_default_valid", cos_engine.resolve_budget(None) == cos_constants.DEFAULT_BUDGET_CHARS)
    emit("context_os.budget_min_valid", cos_engine.resolve_budget(cos_constants.MIN_BUDGET_CHARS) == 640)
    emit("context_os.budget_max_valid", cos_engine.resolve_budget(cos_constants.MAX_BUDGET_CHARS) == 8000)
    emit("context_os.budget_below_invalid", _raises(lambda: cos_engine.resolve_budget(cos_constants.MIN_BUDGET_CHARS - 1)))
    emit("context_os.budget_above_invalid", _raises(lambda: cos_engine.resolve_budget(cos_constants.MAX_BUDGET_CHARS + 1)))
    emit("context_os.cursor_version", cos_constants.CURSOR_VERSION)
    emit("context_os.page_size", cos_constants.TOOL_LIST_PAGE_SIZE)
    cos_pages = []
    cos_cursor = None
    while True:
        tool_page, cos_cursor = cos_disp.list_tools_page(cos_cursor)
        cos_pages.extend(tool["name"] for tool in tool_page)
        if not cos_cursor:
            break
    emit("context_os.tool_list_order", cos_pages == list(cos_constants.TOOL_NAMES))
    emit("context_os.tool_list_page_1", len(cos_disp.list_tools_page()[0]))
    emit("context_os.tool_list_page_2", len(cos_disp.list_tools_page(cos_disp.list_tools_page()[1])[0]))

    cos_entries = [
        {"kind": "user", "content": "fixture task 東京\nsecond line", "source": "fixture"},
        {"kind": "tool", "tool": "terminal", "args": {"command": "cat log.txt"}, "call_id": "c1",
         "content": "fixture log line\r\n" + ("log payload " * 130)},
        {"kind": "result", "tool": "terminal", "call_id": "c1", "status": "ok",
         "content": "fixture result " + ("r" * 1300)},
        {"kind": "assistant", "content": "Decision: keep exact pointers; next: verify fixture"},
    ]
    cos_cp = cos_disp.call_tool("context_checkpoint", {
        "objective": "fixture objective",
        "expected_artifact": "fixture.md",
        "constraints": ["c1"],
        "findings": [{"finding": "f", "count": 2}],
        "next_action": "verify fixture",
        "task_brief": "brief " * 1000,
        "source": "fixture",
    }, cos_auth)
    emit("context_os.checkpoint.created", not cos_cp.get("isError") and cos_cp["structuredContent"]["created"])
    cos_comp = cos_disp.call_tool("context_compress", {
        "entries": cos_entries,
        "budget_chars": 900,
        "source": "fixture",
    }, cos_auth)
    cos_view = cos_comp["content"][0]["text"]
    cos_struct = cos_comp["structuredContent"]
    cos_cid = cos_struct["compression_id"]
    emit("context_os.compress.id_format", cos_cid.startswith("cx_") and len(cos_cid) == 27)
    emit("context_os.compress.within_budget", len(cos_view) <= 900)
    emit("context_os.compress.disclosure",
         ("[omitted receipts=" + str(cos_struct["omitted_receipts"]) + " of " + str(cos_struct["total_receipts"])) in cos_view)
    cos_pointers_ok = True
    for ptr in __import__("re").findall(r"\[chunk (ch_[0-9a-f]{24})\]", cos_view):
        cos_pointers_ok = cos_pointers_ok and cos_store.get_chunk("fixture", "s", ptr) is not None
    for art in __import__("re").findall(r"artifact=(art_[0-9a-f]{24})", cos_view):
        cos_pointers_ok = cos_pointers_ok and cos_store.get_artifact("fixture", "s", art) is not None
    emit("context_os.compress.pointers_valid", cos_pointers_ok)
    emit("context_os.compress.footer", ("context_decompress(compression_id=" + cos_cid + ")") in cos_view)
    emit("context_os.compress.l2_prefix", cos_struct["tier_l2"].startswith("[L2]"))
    cos_exact = ""
    cos_exact_cursor = ""
    cos_pages_seen = 0
    while True:
        cos_args = {"compression_id": cos_cid, "tier": "exact", "limit": 400}
        if cos_exact_cursor:
            cos_args["cursor"] = cos_exact_cursor
        cos_exact_res = cos_disp.call_tool("context_decompress", cos_args, cos_auth)
        cos_exact += cos_exact_res["structuredContent"]["text"]
        cos_exact_cursor = cos_exact_res["structuredContent"]["next_cursor"]
        cos_pages_seen += 1
        if not cos_exact_cursor or cos_pages_seen > 200:
            break
    emit("context_os.compress.exact_roundtrip",
         cos_exact == cos_store.get_compression("fixture", "s", cos_cid)["source_text"] and cos_pages_seen > 1)
    cos_dup = cos_disp.call_tool("context_compress", {
        "entries": cos_entries, "budget_chars": 900, "source": "fixture"}, cos_auth)
    emit("context_os.compress.duplicate_idempotent",
         cos_dup["structuredContent"]["duplicate"] is True
         and cos_dup["structuredContent"]["compression_id"] == cos_cid)
    cos_small_comp = cos_disp.call_tool("context_compress", {
        "content": "short fixture content", "budget_chars": 4000, "include_checkpoint": False}, cos_auth)
    cos_small = cos_small_comp["structuredContent"]
    emit("context_os.pack.all_fit",
         cos_small["omitted_receipts"] == 0 and cos_small["omitted_ledger_items"] == 0
         and len(cos_small_comp["content"][0]["text"]) <= 4000)
    cos_adaptive_res = cos_disp.call_tool("context_compress", {
        "entries": cos_entries, "mode": "adaptive", "adaptive": {"l1": "model summary"},
        "budget_chars": 900}, cos_auth)
    cos_adaptive = cos_adaptive_res["structuredContent"]
    emit("context_os.compress.adaptive_ok",
         cos_adaptive["mode_used"] == "adaptive" and cos_adaptive["fallback"] is False
         and "Fallback ledger:" in cos_adaptive_res["content"][0]["text"])
    cos_fallback = cos_disp.call_tool("context_compress", {
        "content": "adaptive fixture", "mode": "adaptive", "adaptive": {"l1": "   "},
        "budget_chars": 900}, cos_auth)["structuredContent"]
    emit("context_os.compress.adaptive_fallback",
         cos_fallback["mode_used"] == "receipts" and cos_fallback["fallback"] is True)

    cur_payload = {"v": 1, "op": "cs", "sid": "sc_fixture", "gen": 3, "qh": "h", "kind": "", "off": 2}
    cur_token = cos_engine.encode_cursor(cur_payload)
    emit("context_os.cursor.roundtrip", cos_engine.decode_cursor(cur_token, expected_op="cs") == cur_payload)
    emit("context_os.cursor.matches", cos_engine.cursor_matches(
        cur_payload, op="cs", scope_id="sc_fixture", generation=3, bindings={"qh": "h", "kind": ""}))
    emit("context_os.cursor.gen_mismatch", cos_engine.cursor_matches(
        cur_payload, op="cs", scope_id="sc_fixture", generation=4))
    emit("context_os.cursor.scope_mismatch", cos_engine.cursor_matches(
        cur_payload, op="cs", scope_id="sc_other", generation=3))
    emit("context_os.cursor.wrong_op", cos_engine.cursor_matches(
        cur_payload, op="as", scope_id="sc_fixture", generation=3))
    emit("context_os.cursor.malformed_error", _raises(lambda: cos_engine.decode_cursor("v1.!!!", expected_op="cs")))
    emit("context_os.cursor.stale_error", cos_engine.CursorError("stale", code=cos_constants.ERR_STALE_CURSOR).code == "stale_cursor")

    def _cos_auth(token, p, s_):
        try:
            sc = cos_engine.authorize_scope(token, requested_project=p, requested_session=s_,
                                             local_project="local", local_session="default")
            return f"allow:{sc.project}/{sc.session}"
        except cos_engine.ScopeDenied:
            return "deny"
        except cos_engine.ToolValidationError:
            return "invalid"

    cos_tok = {"project": "alpha", "session": "s1", "all_sessions": False}
    cos_wild = {"project": "alpha", "session": "s1", "all_sessions": True}
    emit("context_os.auth.in_scope", _cos_auth(cos_tok, "alpha", "s1") == "allow:alpha/s1")
    emit("context_os.auth.cross_project", _cos_auth(cos_tok, "beta", "s1") == "deny")
    emit("context_os.auth.cross_session", _cos_auth(cos_tok, "alpha", "s2") == "deny")
    emit("context_os.auth.wild_other_session", _cos_auth(cos_wild, "alpha", "s2") == "allow:alpha/s2")
    emit("context_os.auth.wild_cross_project", _cos_auth(cos_wild, "beta", "s2") == "deny")
    emit("context_os.auth.local_defaults", _cos_auth(None, None, None) == "allow:local/default")
    emit("context_os.auth.traversal_invalid", _cos_auth(None, "../escape", "s") == "invalid")

    cos_validated_cp = cos_engine.validate_checkpoint({
        "objective": "o", "expected_artifact": "a", "constraints": ["c"],
        "read_only_scope": "", "findings": [{"finding": "f", "count": 3}],
        "unresolved_questions": [], "next_action": "do next", "task_brief": "x" * 5000,
    })
    emit("context_os.checkpoint.brief_len", len(cos_validated_cp["task_brief"]))
    emit("context_os.checkpoint.brief_marker", "task truncated" in cos_validated_cp["task_brief"])
    emit("context_os.checkpoint.empty_objective_error", _raises(lambda: cos_engine.validate_checkpoint({
        "objective": "  ", "expected_artifact": "a", "constraints": [], "read_only_scope": "",
        "findings": [], "unresolved_questions": [], "next_action": "n"})))
    emit("context_os.checkpoint.render_next", cos_engine.render_checkpoint_lines(cos_validated_cp)[-2] == "next: do next")
    emit("context_os.checkpoint.effective_latest",
         cos_engine.effective_instruction(cos_validated_cp, "latest") == "latest")
    emit("context_os.checkpoint.effective_blank",
         cos_engine.effective_instruction(cos_validated_cp, "   ") == "do next")

    cos_candidates = [
        {"id": "m1", "content": "alpha fact one", "category": "fact", "importance": 0.7, "score": 0.9, "created_at": cos_fixed},
        {"id": "m2", "content": "alpha fact one", "category": "fact", "importance": 0.7, "score": 0.8, "created_at": cos_fixed},
        {"id": "m3", "content": "alpha fact two", "category": "fact", "importance": 0.6, "score": 0.7, "created_at": cos_fixed},
        {"id": "m4", "content": "alpha fact three", "category": "fact", "importance": 0.5, "score": 0.6, "created_at": cos_fixed},
        {"id": "m5", "content": "unrelated gamma", "category": "fact", "importance": 0.2, "score": 0.1, "created_at": cos_fixed},
    ]
    cos_digest = cos_engine.build_memory_digest(cos_candidates, "alpha fact", max_items=2, max_chars=300)
    emit("context_os.digest.unique", cos_digest["unique_count"])
    emit("context_os.digest.selected", len(cos_digest["selected_ids"]))
    emit("context_os.digest.omitted", cos_digest["omitted"])
    emit("context_os.digest.consistent",
         len(cos_digest["selected_ids"]) + cos_digest["omitted"] == cos_digest["unique_count"]
         and len(cos_digest["text"]) <= 300)
    emit("context_os.digest.selected_two", cos_digest["unique_count"] == 4 and cos_digest["omitted"] == 2)

    cos_proto = CosProtocol(cos_disp)
    cos_meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {}}
    def _cos_modern(method, params=None, rid=1):
        merged = dict(params or {})
        merged["_meta"] = dict(cos_meta)
        return {"jsonrpc": "2.0", "id": rid, "method": method, "params": merged}
    cos_disc = cos_proto.handle_message(_cos_modern("server/discover")).response["result"]
    emit("context_os.protocol.discover_supported", cos_disc["supportedVersions"] == ["2026-07-28"])
    emit("context_os.protocol.discover_cache", cos_disc["ttlMs"] > 0 and cos_disc["cacheScope"] == "public")
    emit("context_os.protocol.result_type", cos_disc["resultType"] == "complete")
    emit("context_os.protocol.capabilities_tools_only", cos_disc["capabilities"] == {"tools": {}})
    emit("context_os.protocol.server_info", cos_disc["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "machina-context-os")
    cos_bad_ver = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"_meta": {
        "io.modelcontextprotocol/protocolVersion": "1900-01-01",
        "io.modelcontextprotocol/clientCapabilities": {}}}}
    emit("context_os.protocol.unsupported_version_code",
         cos_proto.handle_message(cos_bad_ver).response["error"]["code"] == -32022)
    cos_no_caps = {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {"_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28"}}}
    emit("context_os.protocol.missing_capabilities_code",
         cos_proto.handle_message(cos_no_caps).response["error"]["code"] == -32602)
    emit("context_os.protocol.initialize_modern_code",
         cos_proto.handle_message(_cos_modern("initialize")).response["error"]["code"] == -32601)
    cos_legacy = cos_proto.handle_message({"jsonrpc": "2.0", "id": 4, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "c", "version": "1"}}})
    emit("context_os.protocol.legacy_initialize_version",
         cos_legacy.response["result"]["protocolVersion"] == "2025-06-18")
    emit("context_os.protocol.legacy_ping",
         cos_proto.handle_message({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": {}}).response["result"] == {})
    emit("context_os.protocol.unknown_tool_code",
         cos_proto.handle_message(_cos_modern("tools/call", {"name": "nope", "arguments": {}})).response["error"]["code"] == -32602)
    cos_bad_args = cos_proto.handle_message(_cos_modern("tools/call", {"name": "context_search", "arguments": {}}))
    emit("context_os.protocol.tool_is_error", cos_bad_args.response["result"].get("isError") is True)
    emit("context_os.protocol.mrtr_accepted",
         "result" in cos_proto.handle_message(_cos_modern("tools/call", {
             "name": "memory_remember", "arguments": {"content": "mrtr fixture"},
             "inputResponses": {}, "requestState": "state"})).response)

    cos_epoch_before = cos_store.scope_epoch("fixture", "s")
    cos_mem1 = cos_store.save_memory("fixture", "s", memory_id="mem_" + "1" * 24, content="store fixture",
                                     category="fact", importance=0.5, source="fixture", content_hash="h")
    cos_mem2 = cos_store.save_memory("fixture", "s", memory_id="mem_" + "1" * 24, content="store fixture",
                                     category="fact", importance=0.5, source="fixture", content_hash="h")
    cos_epoch_after = cos_store.scope_epoch("fixture", "s")
    emit("context_os.store.schema_version", cos_constants.STORE_SCHEMA_VERSION)
    emit("context_os.store.duplicate_idempotent", cos_mem1["created"] is True and cos_mem2["created"] is False
         and cos_mem2["duplicate"] is True)
    emit("context_os.store.generation_bumps",
         cos_epoch_before is not None and cos_epoch_after is not None
         and cos_epoch_after[1] == cos_epoch_before[1] + 1)
    import sqlite3 as _cos_sqlite3
    cos_raw = _cos_sqlite3.connect(str(cos_store.path), isolation_level=None)
    cos_raw.execute("BEGIN IMMEDIATE")
    cos_raw.execute(
        "INSERT INTO memories(project, session, id, content, category, importance, source, content_hash, created_at, access_count) "
        "VALUES('fixture','s','mem_uncommitted','pending','fact',0.5,'fixture','h','x',0)")
    cos_raw.close()
    emit("context_os.store.uncommitted_invisible",
         all(m["id"] != "mem_uncommitted" for m in cos_store.list_memories("fixture", "s")))
    cos_raw2 = _cos_sqlite3.connect(str(cos_store.path))
    cos_journal = cos_raw2.execute("PRAGMA journal_mode").fetchone()[0].lower()
    cos_raw2.close()
    emit("context_os.store.wal", cos_journal == "wal")
    cos_store.close()
    # ── Private resident boundaries (budgets, channels, receipts, vault, voice) ──
    from machina.resident import budgets as priv_budgets
    from machina.resident import push as priv_push
    from machina.resident import receipts as priv_receipts
    from machina.resident import vault as priv_vault
    from machina.resident import voice as priv_voice
    from machina.resident.channels import policy as channel_policy

    blim = {
        "daily_tokens": 100,
        "daily_cost_micros": 50,
        "daily_actions": 3,
        "daily_storage_bytes": 20,
        "cooldown_seconds": 0,
    }
    buse = {"tokens": 10, "cost_micros": 10, "actions": 1, "storage_bytes": 5}
    breq = {"tokens": 5, "cost_micros": 5, "actions": 1, "storage_bytes": 5, "action_key": "k"}

    def _pbudget(limits=None, usage=None, request=None, **flags):
        return priv_budgets.evaluate(limits or blim, usage or buse, request or breq, **flags)

    emit("private.budget.fits", _pbudget()["allowed"] is True and _pbudget()["reason"] == "ok")
    emit("private.budget.paused", _pbudget(paused=True)["reason"] == "resident_paused")
    emit("private.budget.disabled", _pbudget(enabled=False)["reason"] == "budget_disabled")
    emit("private.budget.vault", _pbudget(vault_ready=False)["reason"] == "vault_unavailable")
    emit("private.budget.cooldown", _pbudget(cooldown_active=True)["reason"] == "cooldown_active")
    emit(
        "private.budget.cooldown_no_key",
        _pbudget(
            request={"tokens": 5, "cost_micros": 5, "actions": 1, "storage_bytes": 5},
            cooldown_active=True,
        )["reason"]
        == "ok",
    )
    emit(
        "private.budget.token_exhausted",
        _pbudget(usage={**buse, "tokens": 96}, request={**breq, "cost_micros": 0})["reason"]
        == "token_budget_exhausted",
    )
    emit(
        "private.budget.cost_exhausted",
        _pbudget(
            usage={**buse, "cost_micros": 45}, request={**breq, "tokens": 0, "cost_micros": 6}
        )["reason"]
        == "cost_budget_exhausted",
    )
    emit(
        "private.budget.action_exhausted",
        _pbudget(
            usage={**buse, "actions": 3},
            request={**breq, "tokens": 0, "cost_micros": 0, "storage_bytes": 0},
        )["reason"]
        == "action_budget_exhausted",
    )
    emit(
        "private.budget.storage_exhausted",
        _pbudget(
            usage={**buse, "storage_bytes": 16}, request={**breq, "tokens": 0, "cost_micros": 0}
        )["reason"]
        == "storage_budget_exhausted",
    )
    emit(
        "private.budget.exact_boundary",
        priv_budgets.within_limits(
            priv_budgets.BudgetLimits(10, 10, 1, 10),
            priv_budgets.BudgetUsage(0, 0, 0, 0),
            priv_budgets.BudgetRequest(10, 10, 1, 10),
        )
        is True,
    )
    emit(
        "private.budget.over_boundary",
        priv_budgets.within_limits(
            priv_budgets.BudgetLimits(10, 10, 1, 10),
            priv_budgets.BudgetUsage(0, 0, 0, 0),
            priv_budgets.BudgetRequest(11, 10, 1, 10),
        )
        is False,
    )
    emit(
        "private.budget.charge",
        _pbudget()["after"] == {"tokens": 15, "costMicros": 15, "actions": 2, "storageBytes": 10}
        and _pbudget()["remaining"]
        == {"tokens": 90, "costMicros": 40, "actions": 2, "storageBytes": 15},
    )
    emit(
        "private.budget.limit_validation",
        priv_budgets.validate_limit_update(daily_tokens=0, enabled=False)
        == {"daily_tokens": 0, "enabled": False}
        and _raises(lambda: priv_budgets.validate_limit_update(daily_actions=True))
        and _raises(lambda: priv_budgets.validate_limit_update(cooldown_seconds=86_401))
        and _raises(lambda: priv_budgets.validate_limit_update(daily_tokens=-1)),
    )
    emit(
        "private.budget.midnight",
        priv_budgets.next_utc_midnight(datetime(2026, 12, 20, 23, 30, tzinfo=UTC)).isoformat()
        == "2026-12-21T00:00:00+00:00",
    )

    scope_matrix = []
    for scopes in (["read"], ["prompt"], ["approve"], ["read", "prompt", "approve"], []):
        for act in ("status", "prompt", "approve", "deny", "approvals"):
            ok, _reason = channel_policy.channel_action_allowed(scopes, act)
            scope_matrix.append(f"{'+'.join(scopes) or 'none'}:{act}={'1' if ok else '0'}")
    emit("private.channel.scope_matrix", ",".join(scope_matrix))
    emit(
        "private.channel.operator_only_denied",
        all(
            not channel_policy.channel_action_allowed(["read", "prompt", "approve"], act)[0]
            for act in (
                "grant",
                "grant_revoke",
                "budget_set",
                "widen_scope",
                "kill",
                "vault_export",
                "vault_delete",
                "channel_create",
                "pairing_create",
                "rotate_key",
                "self_grant",
                "unknown_action",
            )
        ),
    )
    emit(
        "private.channel.scopes_normalize",
        channel_policy.normalize_scopes("read, prompt,read") == ["read", "prompt"]
        and _raises(lambda: channel_policy.normalize_scopes("read,root"))
        and channel_policy.read_only(["read"]) is True
        and channel_policy.read_only(["read", "prompt"]) is False,
    )
    emit(
        "private.channel.parse_status",
        channel_policy.parse_command("/status") == {"action": "status"},
    )
    emit(
        "private.channel.parse_receipts",
        channel_policy.parse_command("/receipts 3") == {"action": "receipts", "limit": 3},
    )
    emit(
        "private.channel.parse_prompt",
        channel_policy.parse_command("hello") == {"action": "prompt", "text": "hello"},
    )
    emit(
        "private.channel.parse_approve",
        channel_policy.parse_command("/approve r1 d1")
        == {"action": "approve", "requestId": "r1", "digest": "d1"},
    )
    emit(
        "private.channel.parse_operator_only",
        channel_policy.parse_command("/grant *")["action"] == "operator_only"
        and channel_policy.parse_command("/budget 1")["action"] == "operator_only"
        and channel_policy.parse_command("/kill")["action"] == "operator_only"
        and channel_policy.parse_command("/unknowncmd")["action"] == "operator_only",
    )
    emit(
        "private.channel.parse_errors",
        channel_policy.parse_command("/approve r1")["digest"] == ""
        and channel_policy.parse_command("/approve r1 d1 extra")["error"] == "unexpected_arguments"
        and channel_policy.parse_command("/approve ../x")["error"] == "invalid_request_id"
        and channel_policy.parse_command("")["error"] == "empty_message",
    )
    pairing_base = {
        "revoked": False,
        "expires_at": 110.0,
        "uses": 0,
        "max_uses": 1,
        "used": False,
        "sender": "a@example.test",
    }
    emit(
        "private.pairing.valid",
        channel_policy.pairing_redeem_denial(
            pairing_base, channel_active=True, sender="a@example.test", now=100.0
        )
        == "ok",
    )
    emit(
        "private.pairing.denials",
        channel_policy.pairing_redeem_denial(
            None, channel_active=True, sender="a@example.test", now=100.0
        )
        == "unknown_code"
        and channel_policy.pairing_redeem_denial(
            pairing_base, channel_active=False, sender="a@example.test", now=100.0
        )
        == "channel_inactive"
        and channel_policy.pairing_redeem_denial(
            {**pairing_base, "revoked": True},
            channel_active=True,
            sender="a@example.test",
            now=100.0,
        )
        == "code_revoked"
        and channel_policy.pairing_redeem_denial(
            pairing_base, channel_active=True, sender="a@example.test", now=111.0
        )
        == "code_expired"
        and channel_policy.pairing_redeem_denial(
            {**pairing_base, "used": True}, channel_active=True, sender="a@example.test", now=100.0
        )
        == "code_already_used"
        and channel_policy.pairing_redeem_denial(
            {**pairing_base, "uses": 1}, channel_active=True, sender="a@example.test", now=100.0
        )
        == "code_already_used"
        and channel_policy.pairing_redeem_denial(
            pairing_base, channel_active=True, sender="b@example.test", now=100.0
        )
        == "sender_mismatch",
    )
    code_sample = "MPAIR-ABCD-EFGH-JKLM"
    emit(
        "private.pairing.code",
        channel_policy.pairing_code_valid(code_sample) is True
        and channel_policy.pairing_code_valid("MPAIR-0000-0000-0000") is False
        and channel_policy.normalize_pairing_code(" mpair-abcd-efgh-jklm ") == code_sample
        and code_sample not in channel_policy.hash_pairing_code(code_sample)
        and len(channel_policy.hash_pairing_code(code_sample)) == 64
        and channel_policy.pairing_code_valid(channel_policy.generate_pairing_code()) is True,
    )
    emit(
        "private.channel.limits",
        channel_policy.rate_limit_ok(2, 2) is True
        and channel_policy.rate_limit_ok(3, 2) is False
        and channel_policy.message_size_ok(body_bytes=10, text_bytes=10, max_message_bytes=10)
        == (True, "ok")
        and channel_policy.message_size_ok(body_bytes=11, text_bytes=10, max_message_bytes=10)
        == (False, "message_too_large")
        and channel_policy.message_size_ok(
            body_bytes=10,
            text_bytes=10,
            max_message_bytes=10,
            attachment_bytes=1,
            max_attachment_bytes=0,
        )
        == (False, "attachment_too_large"),
    )
    emit(
        "private.channel.human_principal",
        channel_policy.human_approval_principal_ok("tui") is True
        and channel_policy.human_approval_principal_ok("http") is True
        and channel_policy.human_approval_principal_ok("notch") is True
        and channel_policy.human_approval_principal_ok("channel:abc:deadbeef", channel_id="abc")
        is True
        and channel_policy.human_approval_principal_ok("channel:abc:deadbeef", channel_id="other")
        is False
        and channel_policy.human_approval_principal_ok("device:1234") is True
        and all(
            not channel_policy.human_approval_principal_ok(p)
            for p in (
                "",
                "agent",
                "agent:harness",
                "resident",
                "resident:g1",
                "policy:full-grant",
                "model:auto",
            )
        ),
    )
    emit(
        "private.channel.outbound_authorization",
        channel_policy.outbound_send_authorized(
            approval_status="approved",
            approval_digest_matches=True,
            principal="tui",
            channel_id="c",
        )
        == (True, "ok")
        and channel_policy.outbound_send_authorized(
            approval_status="pending", approval_digest_matches=True, principal="tui"
        )[0]
        is False
        and channel_policy.outbound_send_authorized(
            approval_status="approved", approval_digest_matches=False, principal="tui"
        )[0]
        is False
        and channel_policy.outbound_send_authorized(
            approval_status="approved", approval_digest_matches=True, principal="resident:g"
        )[0]
        is False,
    )
    emit(
        "private.channel.config_validation",
        channel_policy.validate_channel_config(
            "email", {"address": "Maki@Example.test", "allowedSenders": ["Owner@Example.test"]}
        )
        == {
            "address": "maki@example.test",
            "mailbox": "INBOX",
            "allowedSenders": ["owner@example.test"],
        }
        and _raises(
            lambda: channel_policy.validate_channel_config(
                "email", {"address": "a@b.co", "token": "x"}
            )
        )
        and _raises(lambda: channel_policy.validate_channel_config("slack", {"signingSecret": "x"}))
        and _raises(lambda: channel_policy.validate_channel_config("webhook", {"secretRef": "x"}))
        and _raises(
            lambda: channel_policy.validate_channel_config(
                "webhook", {"allowedSenders": ["bad sender"]}
            )
        )
        and channel_policy.public_channel_config(
            {"address": "a@b.co", "secretRef": "x", "apiKey": "y"}
        )
        == {"address": "a@b.co"},
    )
    emit(
        "private.channel.hmac",
        channel_policy.verify_signature(
            "secret", b"body", channel_policy.sign_payload("secret", b"body")
        )
        is True
        and channel_policy.verify_signature(
            "secret", b"body2", channel_policy.sign_payload("secret", b"body")
        )
        is False
        and channel_policy.verify_signature(
            "other", b"body", channel_policy.sign_payload("secret", b"body")
        )
        is False
        and channel_policy.sign_payload("secret", b"body").startswith("sha256="),
    )
    emit(
        "private.channel.recipient",
        channel_policy.recipient_ok("email", "a@b.co") is True
        and channel_policy.recipient_ok("email", "bad") is False
        and channel_policy.recipient_ok("telegram", "-100123") is True
        and channel_policy.recipient_ok("slack", "C123") is True,
    )

    # ── Production outbound channel transports (pure validation/signing) ──
    emit(
        "private.transport.mode_matrix",
        channel_policy.normalize_transport("email", "smtp") == "smtp"
        and channel_policy.normalize_transport("slack", "slack_api") == "slack_api"
        and channel_policy.normalize_transport("telegram", "telegram_api") == "telegram_api"
        and channel_policy.normalize_transport("webhook", "https") == "https"
        and channel_policy.normalize_transport("slack", "local") == "local"
        and _raises(lambda: channel_policy.normalize_transport("slack", "smtp"))
        and _raises(lambda: channel_policy.normalize_transport("email", "https"))
        and channel_policy.transport_requires_credentials("smtp") is True
        and channel_policy.transport_requires_credentials("slack_api") is True
        and channel_policy.transport_requires_credentials("telegram_api") is True
        and channel_policy.transport_requires_credentials("https") is True
        and channel_policy.transport_requires_credentials("local") is False,
    )
    emit(
        "private.transport.options_validation",
        channel_policy.validate_transport_options(
            "email", "smtp", {"transport": "smtp", "smtpHost": "smtp.example.test"}
        )
        == {
            "transport": "smtp",
            "transportTimeoutSeconds": 15,
            "smtpHost": "smtp.example.test",
            "smtpPort": 587,
            "smtpTls": "starttls",
        }
        and channel_policy.validate_transport_options(
            "email",
            "smtp",
            {"transport": "smtp", "smtpHost": "smtp.example.test", "smtpTls": "ssl"},
        )["smtpPort"]
        == 465
        and _raises(
            lambda: channel_policy.validate_transport_options(
                "email",
                "smtp",
                {"transport": "smtp", "smtpHost": "smtp.example.test", "smtpTls": "none"},
            )
        )
        and _raises(
            lambda: channel_policy.validate_transport_options(
                "slack", "slack_api", {"transport": "slack_api", "transportTimeoutSeconds": 0}
            )
        )
        and _raises(
            lambda: channel_policy.validate_transport_options(
                "slack", "slack_api", {"transport": "slack_api", "url": "https://x.test"}
            )
        )
        and _raises(
            lambda: channel_policy.validate_transport_options(
                "webhook", "https", {"transport": "https"}
            )
        )
        and _raises(
            lambda: channel_policy.validate_channel_config("slack", {"transportTimeoutSeconds": 5})
        )
        and _raises(
            lambda: channel_policy.validate_channel_config(
                "slack", {"transport": "slack_api", "transportRef": "x"}
            )
        )
        and channel_policy.validate_channel_config("slack", {"transport": "slack_api"})["transport"]
        == "slack_api",
    )
    emit(
        "private.transport.url_denial",
        channel_policy.webhook_url_denial("https://hooks.example.test/events") == "ok"
        and channel_policy.webhook_url_denial("https://93.184.216.34/hook") == "ok"
        and channel_policy.webhook_url_denial("http://hooks.example.test/events")
        == "https_required"
        and channel_policy.webhook_url_denial("https://user:pass@hooks.example.test/events")
        == "credentials_not_allowed"
        and channel_policy.webhook_url_denial("https://localhost/events") == "blocked_host"
        and channel_policy.webhook_url_denial("https://169.254.169.254/latest/meta-data")
        == "blocked_host"
        and channel_policy.webhook_url_denial("https://10.0.0.5/events") == "blocked_host"
        and channel_policy.webhook_url_denial("https://[::1]/events") == "blocked_host"
        and channel_policy.webhook_url_denial("https://hooks.example.test\\evil") == "invalid_url",
    )
    transport_slack_token = "\x78oxb-1234567890-abcdefghijklmnop"
    transport_telegram_token = "\x3123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
    transport_smtp_password = "synthetic-smtp-password"
    transport_https_secret = "0123456789abcdef0123456789abcdef"
    slack_creds = channel_policy.validate_transport_credentials(
        "slack_api", {"botToken": transport_slack_token}
    )
    telegram_creds = channel_policy.validate_transport_credentials(
        "telegram_api", {"botToken": transport_telegram_token}
    )
    smtp_creds = channel_policy.validate_transport_credentials(
        "smtp", {"username": "maki@example.test", "password": transport_smtp_password}
    )
    https_creds = channel_policy.validate_transport_credentials(
        "https", {"signingSecret": transport_https_secret}
    )
    rejected_credential_messages = []
    for transport_name, bad_credentials in (
        ("slack_api", {"botToken": "\x78oxp-1234567890-abcdefghijklmnop"}),
        ("telegram_api", {"botToken": "123456/wrong"}),
        ("smtp", {"username": "maki@example.test", "password": "bad\npassword"}),
        ("https", {"signingSecret": "short"}),
    ):
        try:
            channel_policy.validate_transport_credentials(transport_name, bad_credentials)
        except ValueError as exc:
            rejected_credential_messages.append(str(exc))
    emit(
        "private.transport.credentials_validation",
        slack_creds["botToken"] == transport_slack_token
        and telegram_creds["botToken"] == transport_telegram_token
        and smtp_creds["username"] == "maki@example.test"
        and https_creds["signingSecret"] == transport_https_secret
        and len(rejected_credential_messages) == 4
        and all(
            secret not in " ".join(rejected_credential_messages)
            for secret in (
                transport_slack_token,
                transport_telegram_token,
                transport_smtp_password,
                "bad\npassword",
            )
        )
        and channel_policy.validate_transport_credentials("local", None) == {}
        and _raises(
            lambda: channel_policy.validate_transport_credentials(
                "local", {"botToken": transport_slack_token}
            )
        ),
    )
    emit(
        "private.transport.public_config",
        channel_policy.public_channel_config(
            {
                "address": "a@b.co",
                "transport": "smtp",
                "transportTimeoutSeconds": 12,
                "smtpHost": "smtp.example.test",
                "secretRef": "s",
                "transportRef": "t",
            }
        )
        == {
            "address": "a@b.co",
            "transport": "smtp",
            "transportTimeoutSeconds": 12,
            "smtpHost": "smtp.example.test",
        },
    )
    webhook_signature = channel_policy.sign_webhook_request(
        transport_https_secret, "1700000000", b'{"a":1}'
    )
    emit(
        "private.transport.webhook_signature",
        webhook_signature
        == channel_policy.sign_payload(transport_https_secret, b"1700000000." + b'{"a":1}')
        and webhook_signature.startswith("sha256=")
        and len(webhook_signature) == 71
        and webhook_signature
        != channel_policy.sign_webhook_request(transport_https_secret, "1700000001", b'{"a":1}')
        and webhook_signature
        != channel_policy.sign_webhook_request(transport_https_secret, "1700000000", b'{"a":2}')
        and _raises(lambda: channel_policy.sign_webhook_request(transport_https_secret, "", b"x"))
        and _raises(
            lambda: channel_policy.sign_webhook_request(transport_https_secret, True, b"x")
        ),
    )
    import ssl as conformance_ssl

    from machina.resident.channels import adapters as channel_adapters

    local_transport = channel_adapters.transport_for({"kind": "slack", "config": {}})
    missing_credential_reason = ""
    try:
        channel_adapters.transport_for(
            {
                "kind": "slack",
                "config": {"transport": "slack_api", "transportTimeoutSeconds": 15},
            }
        )
    except channel_adapters.ChannelUnavailable as exc:
        missing_credential_reason = exc.reason
    http_rejection_reason = ""
    try:
        channel_adapters._default_https_post(
            "http://hooks.example.test/x",
            headers={},
            body=b"",
            timeout=5,
            max_response_bytes=100,
        )
    except channel_adapters.TransportRejected as exc:
        http_rejection_reason = exc.reason
    strict_tls_context = channel_adapters.strict_ssl_context()
    emit(
        "private.transport.https_and_fail_closed",
        isinstance(local_transport, channel_adapters.LocalSpoolTransport)
        and missing_credential_reason == "transport_credentials_missing"
        and http_rejection_reason == "https_required"
        and strict_tls_context.check_hostname is True
        and strict_tls_context.verify_mode == conformance_ssl.CERT_REQUIRED,
    )

    redacted_sample, redaction_meta = priv_receipts.redact_receipt_payload(
        {
            "note": "key \x73k-abcdefghijklmnopqrstuvwx password=hunter2 email bob@example.com",
            "token": "\x78oxb-1234567890-abcdefghijklmnop",
            "nested": {"secret": "hidden", "prompt_digest": "abc"},
        }
    )
    redacted_json = json.dumps(redacted_sample)
    emit(
        "private.receipt.redaction",
        all(
            leak not in redacted_json
            for leak in ("sk-abcdef", "hunter2", "bob@example.com", "xoxb-", "hidden")
        )
        and redacted_sample["token"] == "[REDACTED]"
        and redacted_sample["nested"]["prompt_digest"] == "abc"
        and redaction_meta["mode"] == "redacted"
        and redaction_meta["fieldsRedacted"] >= 3
        and priv_receipts.redact_receipt_payload(redacted_sample)[0] == redacted_sample,
    )
    limits_sample = priv_receipts.receipt_limits(["extra", "extra", ""])
    emit(
        "private.receipt.limits",
        limits_sample[0] == priv_receipts.BASE_LIMITS_DISCLOSED[0]
        and limits_sample.count("extra") == 1
        and "" not in limits_sample
        and len(limits_sample) == 6,
    )
    emit(
        "private.receipt.provenance",
        priv_receipts.validate_provenance(
            {"label": "unsigned-local", "level": "runtime_bound"}, ""
        )[0]
        is True
        and priv_receipts.validate_provenance(
            {"label": "signed-local", "level": "runtime_bound"}, ""
        )[0]
        is False
        and priv_receipts.validate_provenance(
            {
                "label": "signed-local",
                "level": "runtime_bound",
                "signerPublicKey": "x",
                "signerKeyId": "y",
            },
            "s" * 40,
        )[0]
        is True
        and priv_receipts.validate_provenance(
            {"label": "unsigned-local", "level": "runtime_bound"}, "s" * 40
        )[0]
        is False,
    )

    def _unsigned_doc(seq, prev, outcome="ok", limits=None, label="unsigned-local", sig=""):
        payload = {
            "receiptVersion": priv_receipts.RECEIPT_FORMAT,
            "receiptId": f"r-{seq}",
            "profile": "default",
            "createdAt": "2026-12-20T00:00:00+00:00",
            "kind": "action",
            "action": "test.action",
            "subject": "subject",
            "sessionId": None,
            "grantId": None,
            "approval": {"id": "", "digest": "", "claimed": False},
            "budget": {},
            "actionDetail": {},
            "artifact": {"sha256": "", "size": 0},
            "outcome": outcome,
            "limitsDisclosed": (limits if limits is not None else priv_receipts.receipt_limits()),
            "redaction": {"mode": "redacted", "fieldsRedacted": 0},
            "provenance": {
                "label": label,
                "level": "runtime_bound",
                "producer": "machina-resident",
                "surface": "test",
            },
            "payload": {},
        }
        ph = priv_receipts.compute_payload_hash(payload)
        ch = priv_receipts.compute_chain_hash(prev, ph)
        return {
            "format": priv_receipts.RECEIPT_FORMAT,
            "seq": seq,
            "prevHash": prev,
            "payloadHash": ph,
            "chainHash": ch,
            "signature": sig,
            "signatureStatus": label,
            "signerKeyId": "",
            "payload": payload,
        }

    doc1 = _unsigned_doc(1, priv_receipts.GENESIS_HASH)
    doc2 = _unsigned_doc(2, doc1["chainHash"], outcome="created")
    emit(
        "private.receipt.verify_valid", priv_receipts.verify_receipt_document(doc1)["valid"] is True
    )
    tampered_doc = json.loads(json.dumps(doc1))
    tampered_doc["payload"]["outcome"] = "forged"
    emit(
        "private.receipt.verify_tamper",
        priv_receipts.verify_receipt_document(tampered_doc)["valid"] is False,
    )
    emit(
        "private.receipt.verify_empty_limits",
        priv_receipts.verify_receipt_document(
            _unsigned_doc(1, priv_receipts.GENESIS_HASH, limits=[])
        )["valid"]
        is False,
    )
    unsigned_forged = _unsigned_doc(1, priv_receipts.GENESIS_HASH, label="signed-local")
    emit(
        "private.receipt.verify_forged_label",
        priv_receipts.verify_receipt_document(unsigned_forged)["valid"] is False,
    )
    emit(
        "private.receipt.verify_link",
        priv_receipts.verify_receipt_document(doc2, expect_prev=doc1["chainHash"], expected_seq=2)[
            "valid"
        ]
        is True
        and priv_receipts.verify_receipt_document(doc2, expect_prev=priv_receipts.GENESIS_HASH)[
            "valid"
        ]
        is False
        and priv_receipts.verify_receipt_document(doc2, expected_seq=3)["valid"] is False,
    )
    bundle = {
        "format": priv_receipts.BUNDLE_FORMAT,
        "chainStart": {"seq": 1, "prevHash": priv_receipts.GENESIS_HASH},
        "head": {"seq": 2, "chainHash": doc2["chainHash"]},
        "receipts": [doc1, doc2],
    }
    bundle_result = priv_receipts.verify_bundle(bundle)
    gap_bundle = {**bundle, "receipts": [doc1, _unsigned_doc(3, doc1["chainHash"])]}
    broken_link = {**bundle, "receipts": [doc1, _unsigned_doc(2, "0" * 63 + "1")]}
    emit(
        "private.receipt.bundle",
        bundle_result["valid"] is True
        and bundle_result["checked"] == 2
        and bundle_result["unsigned"] == 2
        and priv_receipts.verify_bundle(gap_bundle)["valid"] is False
        and priv_receipts.verify_bundle(broken_link)["valid"] is False
        and priv_receipts.verify_bundle({"format": "other"})["valid"] is False,
    )

    emit(
        "private.vault.states",
        priv_vault.vault_state_name(
            key_present=True, index_present=True, index_decrypts=True, permissions_ok=True
        )
        == "ready"
        and priv_vault.vault_state_name(
            key_present=False, index_present=False, index_decrypts=False, permissions_ok=True
        )
        == "uninitialized"
        and priv_vault.vault_state_name(
            key_present=False, index_present=True, index_decrypts=False, permissions_ok=True
        )
        == "key_missing"
        and priv_vault.vault_state_name(
            key_present=True, index_present=True, index_decrypts=False, permissions_ok=True
        )
        == "corrupt"
        and priv_vault.vault_state_name(
            key_present=True, index_present=True, index_decrypts=True, permissions_ok=False
        )
        == "permission_error",
    )
    emit(
        "private.vault.access",
        priv_vault.vault_access_allowed("ready") is True
        and all(
            not priv_vault.vault_access_allowed(s)
            for s in (
                "uninitialized",
                "key_missing",
                "corrupt",
                "permission_error",
                "unavailable",
                "locked",
            )
        ),
    )
    emit(
        "private.vault.retention",
        priv_vault.retention_keep(None, 100.0) is True
        and priv_vault.retention_keep(101.0, 100.0) is True
        and priv_vault.retention_keep(100.0, 100.0) is False
        and priv_vault.within_storage_limits(
            item_count=1, total_bytes=10, max_items=2, max_bytes=20, added_count=1, added_bytes=10
        )
        is True
        and priv_vault.within_storage_limits(
            item_count=2, total_bytes=10, max_items=2, max_bytes=20, added_count=1, added_bytes=0
        )
        is False
        and priv_vault.within_storage_limits(
            item_count=0, total_bytes=20, max_items=10, max_bytes=20, added_count=1, added_bytes=1
        )
        is False,
    )

    vcaps = priv_voice.capability_matrix(platform="darwin", say_present=True)
    vfallback = priv_voice.capability_matrix(
        platform="linux", say_present=False, on_device_stt=False, notch_tts=False
    )
    emit(
        "private.voice.capabilities",
        vcaps["preferredStt"] == "apple-speech-on-device"
        and vcaps["preferredTts"] == "notch-avspeech"
        and vcaps["localOnly"] is True
        and vcaps["cloudProviders"] == []
        and vfallback["preferredStt"] == "manual-text"
        and vfallback["preferredTts"] == "text-only",
    )
    vsettings = dict(priv_voice.DEFAULT_VOICE_SETTINGS)
    vblocked = priv_voice.voice_state(
        vsettings, mic_permission="granted", listening=True, held=False
    )
    vneed = priv_voice.voice_state(
        vsettings, mic_permission="not_determined", listening=True, held=True
    )
    vdenied = priv_voice.voice_state(vsettings, mic_permission="denied", listening=True, held=True)
    vlistening = priv_voice.voice_state(
        vsettings, mic_permission="granted", listening=True, held=True
    )
    vreduced = priv_voice.voice_state(
        {**vsettings, "reducedMotion": True}, mic_permission="granted", listening=True, held=True
    )
    vnoind = priv_voice.voice_state(
        {**vsettings, "privacyIndicator": False},
        mic_permission="granted",
        listening=True,
        held=True,
    )
    vnostt = priv_voice.voice_state(
        vsettings, mic_permission="granted", listening=True, held=True, stt_available=False
    )
    vspeak = priv_voice.voice_state(vsettings, speaking=True)
    vdisabled = priv_voice.voice_state({**vsettings, "outputEnabled": False}, speaking=True)
    vnotts = priv_voice.voice_state(vsettings, speaking=True, tts_available=False)
    emit(
        "private.voice.state_machine",
        vblocked["state"] == "blocked"
        and vblocked["reason"] == "push_to_talk_required"
        and vblocked["micOpen"] is False
        and vneed["state"] == "permission_required"
        and vneed["reason"] == "mic_not_determined"
        and vneed["permissionPrompt"] == "request_microphone_and_speech"
        and vdenied["state"] == "permission_required"
        and vdenied["reason"] == "mic_denied"
        and vlistening["state"] == "listening"
        and vlistening["micOpen"] is True
        and vlistening["indicatorVisible"] is True
        and vlistening["animateWaveform"] is True
        and vreduced["waveform"] == "reduced"
        and vreduced["animateWaveform"] is False
        and vreduced["micOpen"] is True
        and vnoind["micOpen"] is True
        and vnoind["indicatorVisible"] is False
        and vnostt["state"] == "text_only_fallback"
        and vnostt["reason"] == "stt_unavailable"
        and vspeak["state"] == "speaking"
        and vspeak["ttsMode"] == "local_tts"
        and vdisabled["state"] == "idle"
        and vdisabled["ttsMode"] == "disabled"
        and vnotts["state"] == "text_only_fallback"
        and vnotts["reason"] == "tts_unavailable"
        and priv_voice.normalize_permission("not-determined") == "not_determined"
        and priv_voice.normalize_permission("bogus") == "unknown",
    )
    speak_text, speak_redacted = priv_voice.validate_speak_text("key \x73k-abcdefghijklmnopqrstuvwx")
    emit(
        "private.voice.text",
        speak_redacted is True
        and "sk-abcdef" not in speak_text
        and priv_voice.say_argv("hello", rate=0.5, voice_id="Samantha")
        == ["/usr/bin/say", "-r", "90", "-v", "Samantha", "--", "hello"]
        and priv_voice.validate_settings_update(
            {
                "outputEnabled": True,
                "pushToTalk": False,
                "reducedMotion": True,
                "privacyIndicator": False,
                "voiceId": "Samantha",
                "rate": 1.25,
            }
        )
        == {
            "outputEnabled": True,
            "pushToTalk": False,
            "reducedMotion": True,
            "privacyIndicator": False,
            "voiceId": "Samantha",
            "rate": 1.25,
        }
        and _raises(lambda: priv_voice.validate_settings_update({"unknown": True}))
        and _raises(lambda: priv_voice.validate_settings_update({"rate": 3.5}))
        and _raises(lambda: priv_voice.validate_speak_text("   ")),
    )

    vwin = priv_voice.capability_matrix(
        platform="win32",
        say_present=False,
        on_device_stt=False,
        notch_tts=False,
        sapi_present=True,
    )
    vwin_argv = priv_voice.windows_sapi_argv(rate=1.0, powershell_path="powershell.exe")
    emit(
        "private.voice.windows_sapi",
        vwin["platform"] == "win32"
        and vwin["preferredTts"] == "windows-sapi"
        and vwin["preferredStt"] == "manual-text"
        and any(item["id"] == "windows-sapi" and item["available"] for item in vwin["tts"])
        and all(
            not item["available"]
            for item in vwin["tts"]
            if item["id"] in ("macos-say", "notch-avspeech")
        )
        and vwin_argv[0] == "powershell.exe"
        and vwin_argv[1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
        and "System.Speech" in vwin_argv[-1]
        and "hello" not in " ".join(vwin_argv)
        and priv_voice.capability_matrix(platform="win32", sapi_present=False)["preferredTts"]
        == "text-only",
    )

    emit(
        "private.push.validation",
        priv_push.push_endpoint_ok("https://push.example.test/x") is True
        and priv_push.push_endpoint_ok("http://push.example.test/x") is False
        and priv_push.push_endpoint_ok("https://user:pass@push.example.test/x") is False
        and priv_push.validate_subscription(
            {
                "endpoint": "https://push.example.test/x",
                "keys": {"p256dh": "A" * 40, "auth": "B" * 16},
            }
        )["endpoint"]
        == "https://push.example.test/x"
        and _raises(
            lambda: priv_push.validate_subscription(
                {
                    "endpoint": "http://push.example.test/x",
                    "keys": {"p256dh": "A" * 40, "auth": "B" * 16},
                }
            )
        )
        and _raises(
            lambda: priv_push.validate_subscription(
                {
                    "endpoint": "https://push.example.test/x",
                    "keys": {"p256dh": "short", "auth": "B" * 16},
                }
            )
        ),
    )
    # ── Control-plane governance kernels ────────────────────────────────
    from machina.control_plane import durable_turns as cp_durable
    from machina.control_plane import push as cp_push
    from machina.control_plane import ship as cp_ship
    from machina.control_plane import team as cp_team
    from machina.control_plane import triggers as cp_triggers
    from machina.control_plane import worktrees as cp_worktrees

    emit("control_plane.worktrees.clamp_none", cp_worktrees.clamp_max_active(None))
    emit("control_plane.worktrees.clamp_zero", cp_worktrees.clamp_max_active(0))
    emit("control_plane.worktrees.clamp_eight", cp_worktrees.clamp_max_active(8))
    emit("control_plane.worktrees.clamp_large", cp_worktrees.clamp_max_active(999))
    for key, args in (
        ("removed", ("removed", True, 2, False)),
        ("creating", ("creating", False, 0, False)),
        ("failed", ("failed", True, 1, False)),
        ("dirty", ("active", True, 0, False)),
        ("ahead", ("active", False, 2, False)),
        ("clean", ("active", False, 0, False)),
        ("forced", ("active", True, 0, True)),
        ("retained", ("retained", True, 0, False)),
        ("merged", ("merged", False, 0, False)),
    ):
        status, dirty, ahead, forced = args
        emit(
            f"control_plane.worktrees.cleanup_{key}",
            cp_worktrees.cleanup_decision(
                status, dirty, ahead, force_discard=forced
            ),
        )
    emit(
        "control_plane.worktrees.bounds_allow",
        cp_worktrees.bounds_decision(2, 8, 1024, 512)[0],
    )
    emit(
        "control_plane.worktrees.bounds_limit",
        cp_worktrees.bounds_decision(8, 8, 1024, 512)[0],
    )
    emit(
        "control_plane.worktrees.bounds_clamped_limit",
        cp_worktrees.bounds_decision(64, 1000, 0, 0)[0],
    )
    emit(
        "control_plane.worktrees.bounds_low_disk",
        cp_worktrees.bounds_decision(2, 8, 100, 512)[0],
    )

    def _ship_gate(**overrides):
        params = {
            "stored_digest": "abc",
            "provided_digest": "abc",
            "current_digest": "abc",
            "confirm": True,
            "status": "planned",
            "blockers": [],
        }
        params.update(overrides)
        return cp_ship.execute_gate(**params)[0]

    emit("control_plane.ship.gate_ok", _ship_gate())
    emit("control_plane.ship.gate_confirm_missing", _ship_gate(confirm=False))
    emit("control_plane.ship.gate_provided_mismatch", _ship_gate(provided_digest="abd"))
    emit("control_plane.ship.gate_stale", _ship_gate(current_digest="def"))
    emit("control_plane.ship.gate_blockers", _ship_gate(blockers=["review findings"]))
    emit("control_plane.ship.gate_not_planned", _ship_gate(status="committed"))

    def _ingest_decision(**overrides):
        params = {
            "secret_present": True,
            "signature_ok": True,
            "signature_error": "",
            "enabled": True,
            "payload_size": 16,
            "max_payload_bytes": 1024,
            "duplicate": False,
            "event_allowed": True,
            "rate_count": 0,
            "rate_limit": 30,
            "require_approval": True,
        }
        params.update(overrides)
        return cp_triggers.decide_ingest(**params)[0]

    emit(
        "control_plane.triggers.ingest_missing_secret",
        _ingest_decision(secret_present=False),
    )
    emit(
        "control_plane.triggers.ingest_bad_signature",
        _ingest_decision(signature_ok=False),
    )
    emit("control_plane.triggers.ingest_disabled", _ingest_decision(enabled=False))
    emit(
        "control_plane.triggers.ingest_too_large",
        _ingest_decision(payload_size=2000),
    )
    emit(
        "control_plane.triggers.ingest_unknown_event",
        _ingest_decision(event_allowed=False),
    )
    emit("control_plane.triggers.ingest_duplicate", _ingest_decision(duplicate=True))
    emit(
        "control_plane.triggers.ingest_rate_limited",
        _ingest_decision(rate_count=30, rate_limit=30),
    )
    emit("control_plane.triggers.ingest_pending", _ingest_decision())
    emit(
        "control_plane.triggers.ingest_queued",
        _ingest_decision(require_approval=False),
    )
    for key, current, nxt in (
        ("pending_approved", "pending_approval", "approved"),
        ("pending_running", "pending_approval", "running"),
        ("queued_running", "queued", "running"),
        ("completed_queued", "completed", "queued"),
        ("reflexive_completed", "completed", "completed"),
    ):
        emit(
            f"control_plane.triggers.transition_{key}",
            cp_triggers.can_transition(current, nxt),
        )
    emit(
        "control_plane.triggers.signature_tolerance",
        cp_triggers.SIGNATURE_TOLERANCE_SECONDS,
    )
    emit("control_plane.triggers.min_payload", cp_triggers.MIN_PAYLOAD_BYTES)
    emit(
        "control_plane.triggers.max_payload_ceiling",
        cp_triggers.MAX_PAYLOAD_CEILING,
    )
    emit("control_plane.triggers.max_rate_limit", cp_triggers.MAX_RATE_LIMIT)
    emit("control_plane.triggers.default_rate_limit", cp_triggers.DEFAULT_RATE_LIMIT)

    emit(
        "control_plane.team.role_admin_manage",
        cp_team.role_allows("admin", "team.manage"),
    )
    emit(
        "control_plane.team.role_owner_manage",
        cp_team.role_allows("owner", "team.manage"),
    )
    emit(
        "control_plane.team.role_member_invite",
        cp_team.role_allows("member", "member.invite"),
    )
    emit(
        "control_plane.team.role_viewer_read",
        cp_team.role_allows("viewer", "session.read"),
    )
    emit(
        "control_plane.team.assign_admin_owner",
        cp_team.can_assign_role("admin", "owner"),
    )
    emit(
        "control_plane.team.assign_owner_member",
        cp_team.can_assign_role("owner", "member"),
    )
    emit(
        "control_plane.team.remove_last_owner",
        cp_team.can_remove_member(
            "owner", "owner", is_self=False, owner_count=1
        ),
    )
    emit(
        "control_plane.team.remove_coowner",
        cp_team.can_remove_member(
            "owner", "owner", is_self=False, owner_count=2
        ),
    )
    emit(
        "control_plane.team.change_self",
        cp_team.can_change_role(
            "owner", "owner", "admin", is_self=True, owner_count=2
        ),
    )
    emit(
        "control_plane.team.change_promote_owner",
        cp_team.can_change_role(
            "owner", "viewer", "owner", is_self=False, owner_count=1
        ),
    )
    emit(
        "control_plane.team.change_last_owner",
        cp_team.can_change_role(
            "owner", "owner", "admin", is_self=False, owner_count=1
        ),
    )
    emit(
        "control_plane.team.change_owner_demote_member",
        cp_team.can_change_role(
            "owner", "member", "viewer", is_self=False, owner_count=1
        ),
    )
    emit(
        "control_plane.team.change_admin_member_viewer",
        cp_team.can_change_role(
            "admin", "member", "viewer", is_self=False, owner_count=1
        ),
    )
    emit(
        "control_plane.team.change_admin_member_admin",
        cp_team.can_change_role(
            "admin", "member", "admin", is_self=False, owner_count=1
        ),
    )
    emit(
        "control_plane.team.transfer_owner_member",
        cp_team.transfer_roles(
            "owner", "member", actor_is_target=False, owner_count=1
        )[0],
    )
    emit(
        "control_plane.team.transfer_self",
        cp_team.transfer_roles(
            "owner", "owner", actor_is_target=True, owner_count=2
        )[0],
    )
    emit(
        "control_plane.team.transfer_nonowner",
        cp_team.transfer_roles(
            "admin", "member", actor_is_target=False, owner_count=1
        )[0],
    )
    emit(
        "control_plane.team.grant_manage_read",
        cp_team.can_grant_access("manage", "read"),
    )
    emit(
        "control_plane.team.grant_write_read",
        cp_team.can_grant_access("write", "read"),
    )
    emit(
        "control_plane.team.grant_manage_none",
        cp_team.can_grant_access("manage", "none"),
    )
    emit(
        "control_plane.team.effective_owner",
        cp_team.effective_session_access(is_owner=True, team_role="viewer") == "manage",
    )
    emit(
        "control_plane.team.effective_acl_manage",
        cp_team.effective_session_access(
            is_owner=False, team_role="member", user_acl="read", team_acl="manage"
        ) == "manage",
    )
    emit(
        "control_plane.team.invitation_usable",
        cp_team.invitation_usable(accepted=False, revoked=False, expired=False),
    )
    emit(
        "control_plane.team.invitation_accepted_unusable",
        cp_team.invitation_usable(accepted=True, revoked=False, expired=False),
    )

    emit(
        "control_plane.durable.can_claim_queued",
        cp_durable.can_claim_row(
            "queued", claim_expired=False, holder_dead=False, holder_is_self=False
        ),
    )
    emit(
        "control_plane.durable.can_claim_running_self",
        cp_durable.can_claim_row(
            "running", claim_expired=True, holder_dead=True, holder_is_self=True
        ),
    )
    emit(
        "control_plane.durable.can_claim_running_dead",
        cp_durable.can_claim_row(
            "running", claim_expired=False, holder_dead=True, holder_is_self=False
        ),
    )
    emit(
        "control_plane.durable.can_claim_completed",
        cp_durable.can_claim_row(
            "completed", claim_expired=True, holder_dead=True, holder_is_self=False
        ),
    )
    emit(
        "control_plane.durable.recovery_queued",
        cp_durable.recovery_action(
            "queued", claim_expired=False, holder_dead=False, holder_is_self=False
        ),
    )
    emit(
        "control_plane.durable.recovery_running_dead",
        cp_durable.recovery_action(
            "running", claim_expired=False, holder_dead=True, holder_is_self=False
        ),
    )
    emit(
        "control_plane.durable.recovery_running_self",
        cp_durable.recovery_action(
            "running", claim_expired=True, holder_dead=True, holder_is_self=True
        ),
    )
    emit(
        "control_plane.durable.recovery_completed",
        cp_durable.recovery_action(
            "completed", claim_expired=True, holder_dead=True, holder_is_self=False
        ),
    )
    emit(
        "control_plane.durable.cancel_running",
        cp_durable.can_cancel_status("running"),
    )
    emit(
        "control_plane.durable.cancel_cancelled",
        cp_durable.can_cancel_status("cancelled"),
    )
    emit(
        "control_plane.durable.row_completed",
        cp_durable.row_status_for_terminal("completed", ""),
    )
    emit(
        "control_plane.durable.row_cancelled",
        cp_durable.row_status_for_terminal("cancelled", ""),
    )
    emit(
        "control_plane.durable.row_interrupted",
        cp_durable.row_status_for_terminal(
            "aborted", "turn interrupted by server restart"
        ),
    )
    emit(
        "control_plane.durable.row_failed",
        cp_durable.row_status_for_terminal("aborted", "boom"),
    )
    emit("control_plane.durable.max_queued", cp_durable.MAX_QUEUED_TURNS)
    emit("control_plane.durable.max_text", cp_durable.MAX_TEXT_CHARS)
    emit("control_plane.durable.max_idempotency", cp_durable.MAX_IDEMPOTENCY_CHARS)
    emit("control_plane.durable.claim_ttl", cp_durable.CLAIM_TTL_SECONDS)

    emit(
        "control_plane.push.notify_duplicate",
        cp_push.notification_action(
            expired=True, duplicate=True, subscription_disabled=True
        ),
    )
    emit(
        "control_plane.push.notify_disabled",
        cp_push.notification_action(
            expired=True, duplicate=False, subscription_disabled=True
        ),
    )
    emit(
        "control_plane.push.notify_expired",
        cp_push.notification_action(
            expired=True, duplicate=False, subscription_disabled=False
        ),
    )
    emit(
        "control_plane.push.notify_deliver",
        cp_push.notification_action(
            expired=False, duplicate=False, subscription_disabled=False
        ),
    )
    emit(
        "control_plane.push.failure_ok",
        cp_push.failure_action(201, 0),
    )
    emit(
        "control_plane.push.failure_404",
        cp_push.failure_action(404, 0),
    )
    emit(
        "control_plane.push.failure_410",
        cp_push.failure_action(410, 0),
    )
    emit(
        "control_plane.push.failure_400",
        cp_push.failure_action(400, 0),
    )
    emit(
        "control_plane.push.failure_503_retry",
        cp_push.failure_action(503, 3),
    )
    emit(
        "control_plane.push.failure_503_disable",
        cp_push.failure_action(503, 4),
    )
    emit(
        "control_plane.push.failure_exception_disable",
        cp_push.failure_action(None, 4, exception=True),
    )
    emit(
        "control_plane.push.failure_custom_threshold",
        cp_push.failure_action(500, 1, max_failures=2),
    )
    emit(
        "control_plane.push.max_subscriptions",
        cp_push.MAX_SUBSCRIPTIONS_PER_PRINCIPAL,
    )
    emit("control_plane.push.notification_ttl", cp_push.NOTIFICATION_TTL_SECONDS)
    emit("control_plane.push.notification_expiry_hours", cp_push.NOTIFICATION_EXPIRY_HOURS)
    emit("control_plane.push.max_failures", cp_push.MAX_FAILURES)
    emit("control_plane.push.max_attempts", cp_push.MAX_ATTEMPTS)
    emit("control_plane.push.max_payload", cp_push.MAX_PAYLOAD_BYTES)
    emit("control_plane.push.vapid_ttl", cp_push.VAPID_JWT_TTL_SECONDS)

    print("\n".join(LINES))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
    raise SystemExit(code)
