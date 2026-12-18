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

    print("\n".join(LINES))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(SCRATCH, ignore_errors=True)
    raise SystemExit(code)
