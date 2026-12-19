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

    WS = str(Path("/tmp/machina-verify-ws").resolve())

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

    print("\n".join(LINES))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
    raise SystemExit(code)
