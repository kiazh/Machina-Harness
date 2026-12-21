#!/usr/bin/env python3
"""Generate verification/FEATURE_COVERAGE.{json,md} from the live repository.

The hand-curated ROWS below record the verification status of every subsystem.
The script also scans the checkout for exact counts/inventories (Python files,
TypeScript features, Swift sources, gateway RPC operations, REST routes, CLI
commands, tests, and Lean theorem names) so the matrix cannot drift silently
from the code layout. Re-run after changing the feature surface:

    .venv/bin/python verification/generate_feature_matrix.py
"""

from __future__ import annotations

import ast
import glob
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "verification"

STATUS_DEFS = {
    "PROVEN_MODEL": "Machine-checked universal theorems over a pure Lean model of the deterministic kernel, plus executable Lean checks (#guard / MachinaTests).",
    "PROVEN_MODEL+CONFORMANCE": "PROVEN_MODEL and additionally cross-checked against outputs exported from the real Python implementation (fixtures via IO.Process).",
    "MODEL_CHECKED": "Executable Lean model examples / bounded invariants or partial model only; no complete universal theorem for the whole real subsystem.",
    "MODEL_CHECKED+CONFORMANCE": "MODEL_CHECKED subset plus conformance against real Python fixtures and/or repository tests.",
    "CONFORMANCE": "Validated by running real repository tests and/or exported real-function fixtures; no Lean proof of this subsystem's behavior.",
    "NOT_MODELED": "Not modeled in Lean; only existing repository tests/conformance evidence, with the unmodeled reason recorded.",
}


def rel_files(pattern: str) -> list[str]:
    if any(ch in pattern for ch in "*?["):
        matches = sorted(
            str(Path(p).relative_to(ROOT))
            for p in glob.glob(str(ROOT / pattern), recursive=True)
            if Path(p).is_file()
        )
        return matches
    p = ROOT / pattern
    if p.is_dir():
        return sorted(
            str(x.relative_to(ROOT))
            for x in p.rglob("*")
            if x.is_file() and "__pycache__" not in x.parts
        )
    if p.exists():
        return [pattern]
    return []


def expand(patterns: list[str], kind: str, row_id: str) -> list[str]:
    out: list[str] = []
    for pattern in patterns:
        files = rel_files(pattern)
        if not files:
            raise SystemExit(f"row {row_id}: no {kind} matched {pattern!r}")
        out.extend(files)
    return sorted(dict.fromkeys(out))


# ── Hand-curated subsystem coverage rows ────────────────────────────────────
# Status vocabulary is defined in STATUS_DEFS above. Every row links sources,
# tests, Lean modules (when applicable), and states what is unmodeled.
ROWS = [
    {
        "id": "permissions-policy",
        "area": "Permissions: decision policy kernel, sensitive classification, desktop/send rules",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/permissions/policy.py",
            "machina/permissions/commands.py",
            "machina/permissions/shell.py",
            "machina/permissions/tools.py",
        ],
        "tests": [
            "tests/test_permission_ask_room.py",
            "tests/test_permission_python_m.py",
            "tests/test_policy_rules_broker.py",
            "tests/test_desktop_permission_policy.py",
            "tests/test_life_workspace_policy.py",
            "tests/test_message_send_approval.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Policy.lean"],
        "evidence": "confirm_send_pending, mcp_external_pending, full_mode_no_grant_pending, desktop_unknown_review, desktop_auto_no_review_requires_full_grant, sensitive_uncovered_pending, sensitive_allowed_implies_covered, scoped_grant_mutating_requires_digest, scoped_grant_session_requires_full_identity, file_scope_exact/file_scope_backup_not_covered, dir_scope_*; #guard model examples.",
        "unmodeled": "OS path/symlink canonicalization, sensitive-path regex/traversal/copy-reach classifiers, routine command grammar, real clocks. Supplied to the model as derivedSensitive/routineCommand/expired and exercised by Python fixtures + repo tests.",
    },
    {
        "id": "approvals-store",
        "area": "Approvals: durable/memory lifecycle, expiry, one-shot claim, completion, agent self-approval ban, fail-closed memory mirror",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/permissions/store.py",
            "machina/permissions/broker.py",
            "machina/core/approval_resume.py",
        ],
        "tests": [
            "tests/test_approval_atomicity.py",
            "tests/test_approval_cross_process.py",
            "tests/test_approval_resume.py",
            "tests/test_approval_ttl.py",
            "tests/test_approval_turn_scope.py",
            "tests/test_approval_event_binding.py",
            "tests/test_gateway_local_only.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Approvals.lean"],
        "evidence": "resolve_agent_principal_none, resolve_only_pending_unconsumed, resolve_fail_closed_durable_without_db, claim_requires_approved_live_digest, claim_only_once, no_resolve_after_claim, claim_fail_closed_durable_without_db, claim_rejects_expired, live_claim_requires_identity, complete_requires_claimed, complete_only_once, complete_then_claim_none, legacy_expiry_requires_recent.",
        "unmodeled": "PostgreSQL transactions/advisory locks, row-level FOR UPDATE races, multi-process worker fencing, resident-grant revocation join inside live_execution_claim. Conformance fixtures check _approval_live/_agent_principal/grant_capability/_redact_public_text; repo tests exercise DB paths.",
    },
    {
        "id": "approvals-service",
        "area": "Approvals: shared ApprovalService ownership, verdict, and grant validation",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/core/approval_service.py",
            "machina/api/routes/approvals.py",
            "machina/api/routes/mobile.py",
        ],
        "tests": [
            "tests/test_approval_service_parity.py",
            "tests/test_device_pairing.py",
            "tests/test_remote_mobile.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Approvals.lean"],
        "evidence": "get_owned_missing_record, get_owned_requires_session, get_owned_blank_session, get_owned_mismatch, get_owned_ok_implies_match, validate_resolve_ok_requires_ownership, parse_verdict_valid_only, invalid_verdict_rejected, invalid_grant_rejected; model #guards.",
        "unmodeled": "Async transaction callback writing the session grant; transport error-code mapping (verified by tests/fixtures).",
    },
    {
        "id": "permissions-digest",
        "area": "Permissions: canonical action digest framing and request normalization",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/permissions/policy.py"],
        "tests": [
            "tests/test_approval_event_binding.py",
            "tests/test_edit_base_revision.py",
            "tests/test_tool_batch_adversarial.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Policy.lean"],
        "evidence": "lengthPrefixed_injective (length-prefixed field framing is injective on modeled fields), boundary_encoding_distinct (['echo','a|b'] vs ['echo','a','b']), Policy digest field ordering fixtures.",
        "unmodeled": "SHA-256 collision resistance and UTF-8 byte encoding; Python digest value/framing checked by conformance fixture (policy.digest.*).",
    },
    {
        "id": "permissions-grants-scope",
        "area": "Permissions: grants, session/agent binding, expiry, revocation, file/dir scope containment",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/permissions/store.py", "machina/permissions/policy.py"],
        "tests": [
            "tests/test_policy_rules_broker.py",
            "tests/test_resident_delegation_authority.py",
            "tests/test_desktop_full_grant_authorization.py",
            "tests/test_approval_ttl.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Policy.lean"],
        "evidence": "usable_revoked_false, usable_session_mismatch_false, usable_expired_false, full_grant_member, full_grant_identity, file_scope_exact, dir_scope_all_impl, inside_trans.",
        "unmodeled": "Filesystem normalization differences (symlinks/Windows case/UNC), live global config reads, Windows-specific _norm_path logic. Real scope helpers checked by fixtures policy.scope.*.",
    },
    {
        "id": "broker-batch-authority",
        "area": "Broker: tool-batch planning/validation, per-call authority overlay, denial guards, timeout resolution, typed result/completion guards",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/permissions/broker.py",
            "machina/core/tool_authority.py",
            "machina/core/tool_scope.py",
            "machina/core/tool_batch_guards.py",
            "machina/core/tool_batch.py",
        ],
        "tests": [
            "tests/test_tool_batch_adversarial.py",
            "tests/test_tool_batch_phases.py",
            "tests/test_workflow_live_approvals.py",
            "tests/test_policy_rules_broker.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Broker.lean",
            "verification/lean/MachinaVerification/Policy.lean",
            "verification/lean/MachinaVerification/Approvals.lean",
        ],
        "evidence": "Broker.lean: effectiveToolLimit delegation/worker-cap and fallback, addTerminalJob_preserves/only_adds_terminal_job/adds_terminal_job, publishAuthority denies ambient mode escalation, overlayTools_subset_limit/subset_parent, publishAuthority_tools_subset_limit/subset_parent, publishAuthority_terminal_job_when_unrestricted, publishAuthority_preserves_inherited, denial_both_unrestricted/agent_denied_precedence/surface_when_agent_allows/allowed_requires_membership, canRecoverOutput_none/implies/false_without_tools, setToolTimeout_mcp/terminal_background/bounded/compute_bounded/other, clampDelegateConcurrency_bounds, usesParentQuestionScope_iff, ensureTypedResult/ normalizeFailure/ saveToolResult classification theorems; plus Policy/Approvals kernels. Fixtures broker.* cross-checked.",
        "unmodeled": "Asyncio semaphore scheduling/cancellation/join quarantine, registry tcp execution, broker human approval pause/resume/DB mutations, audit/metrics/tracing side effects, parent-question ContextVar channel and cleanup exception reporting, streaming UI progress. Repo tests + fixtures cover these; no full-program proof.",
    },
    {
        "id": "agents-md-project-instructions",
        "area": "AGENTS.md project instructions: override/AGENTS hierarchy, target chain, globs, byte/file bounds, binary/invalid-UTF8 handling, untrusted framing",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/core/project_instructions.py"],
        "tests": [
            "tests/test_agents_md_standard.py",
            "tests/test_project_instructions.py",
        ],
        "lean": ["verification/lean/MachinaVerification/StandardsCompat.lean"],
        "evidence": "StandardsCompat.lean: instructionChoiceModel override-shadows/agents-fallback/none-iff theorems, instructionAllowanceModel bounds/zero, instructionTruncateModel length bound and short identity, instructionFileCapModel cap. Fixtures agents.* cross-checked: override shadowing, nested chain order, include/exclude globs, global scope order, truncation budgeting, binary/invalid UTF-8 handling, disabled/missing behavior.",
        "unmodeled": "Filesystem resolution/symlink containment, UTF-8 decoder details, secret-redaction engine, fnmatch glob semantics, config/env lookups, and prompt assembly. Repo tests + fixtures cover these; existing prompt bytes are unchanged when no instruction file exists.",
    },
    {
        "id": "agent-plugins-apm-hooks",
        "area": "Agent Plugins 1.0/1.1 + APM: manifest/schema validation, managed import/export, default skills-only capability allowlist, portable hooks dispatch, APM manifests/lockfiles/policies/bundles",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/platform/agent_plugins.py",
            "machina/platform/apm.py",
            "machina/platform/agent_plugin_hooks.py",
            "machina/core/agent_plugin_runtime.py",
            "machina/cli/plugin.py",
        ],
        "tests": [
            "tests/test_agent_plugins_apm.py",
            "tests/test_agent_plugin_hooks.py",
        ],
        "lean": ["verification/lean/MachinaVerification/StandardsCompat.lean"],
        "evidence": "StandardsCompat.lean: supported schema URI theorem/values, 1.1-only hooks component iff/unknown-rejection, default skills-only capability allowlist theorem and MCP/hooks-require-allowlist theorems, plugin-name length/nonempty/char properties + rejection guards, relative-path no-traversal/nonempty/dot properties, APM lockfile version theorem, warn/block policy theorems, allowlist narrowing preserves skills and only narrows MCP/hooks. Fixtures agent_plugin.* and apm.* cross-checked (schema versions, component gating, capability allowlist/index mode, name/path rules, symlink escape rejection, policy, narrowing, lockfile, bundle/project import).",
        "unmodeled": "Filesystem copy/symlink handling, JSON/YAML parsers, glob/policy pattern matching, redaction engine, managed index persistence, and hook subprocess execution/timeout/output validation (runtime is tested with real subprocess fixtures and a scrubbed-environment check).",
    },
    {
        "id": "mcp-stateless-protocol",
        "area": "Stateless MCP 2026-07-28: discover negotiation, per-request metadata/routing headers, MRTR, flat tasks extension, server + connector legacy/modern compatibility",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/connectors/stateless.py",
            "machina/mcp_server/stateless.py",
            "machina/connectors/mcp_client.py",
            "machina/mcp_server/__init__.py",
        ],
        "tests": [
            "tests/test_mcp_stateless_protocol.py",
            "tests/test_mcp_stateless_stdio.py",
            "tests/mcp_stateless_fixture_server.py",
            "tests/mcp_stateless_fixture_client.py",
            "tests/test_mcp_catalog_bounds.py",
        ],
        "lean": ["verification/lean/MachinaVerification/StandardsCompat.lean"],
        "evidence": "StandardsCompat.lean: version-negotiation membership/preference theorems, discover-probe action model, result-kind classification, MRTR retry decision theorems (requires input_required; uncovered/no-state refuse), header value safety/encoding predicates, routing header validation construct/values/outcomes, Tasks terminal immutability/validity/poll interval bound+clamp/poll decision values, protocol constants. Fixtures mcp.stateless.* cross-checked; repo tests cover HTTP/stdio stateless+legacy, header/version errors, MRTR echo, tasks poll/update/cancel, connector task polling, MRTR fail-closed refusal, legacy fallback + pinned version rejection.",
        "unmodeled": "SDK transport/framing/async lifecycles, HTTP status/header emission details, base64 byte codec, JSON-Schema x-mcp-header walking, task registry/process timing, timeout/cancellation scheduling, and in-memory session boundaries; covered by repo tests.",
    },
    {
        "id": "receipts-compaction",
        "area": "Context compaction: deterministic receipts, tool-call/result pairing, dedupe, working ledger folding, budgeted selection, recent-window split",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/core/receipts.py", "machina/core/compression.py"],
        "tests": [
            "tests/test_receipt_compaction.py",
            "tests/test_continuity_compaction_summary.py",
            "tests/test_compaction_task_brief.py",
            "tests/test_bench_compaction_chains.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Receipts.lean"],
        "evidence": "dedupeReceipts_length_le, mem_dedupeReceipts, boundReceipts_length_le, mergeToolPair_preserves_pointers, greedySelect_length_le, greedySelect_cost_le, greedySelect_mem, splitRecent_partition, boundLedger_*_le, upsertArtifact_mem_new/old, addUnique_mem_old/new, excerptChars_length_le.",
        "unmodeled": "SHA-256/UUIDv5 naming (checked deterministic in fixture receipts.summary_id_deterministic and payload equality), tiktoken token counts, whitespace/redaction text transforms, tool-pair closure fixed point algorithm beyond concrete fixture compression.pair_preserved.",
    },
    {
        "id": "checkpoint",
        "area": "Compaction checkpoint schema, task-brief bound, rendering and instruction precedence",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/core/checkpoint.py", "machina/core/compression.py"],
        "tests": ["tests/test_compaction_task_brief.py", "tests/test_receipt_compaction.py"],
        "lean": ["verification/lean/MachinaVerification/Receipts.lean"],
        "evidence": "boundTaskBrief_length_le, truncMarker_length, validate_nonblank_fields, validate_bounds_task_brief, validate_rejects_blank_objective/next_action/finding, latest_instruction_overrides, effective_instruction_falls_back.",
        "unmodeled": "JSON key/type rejection (adapter; conformance keys checkpoint.validate.* = ValueError) and redaction/Unicode length differences.",
    },
    {
        "id": "context-pipeline",
        "area": "Context preparation: continuity, prompt assembly, archives, chunking, evidence anchors",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core/context_prep.py",
            "machina/core/continuity.py",
            "machina/core/assembler.py",
            "machina/core/context_prompt.py",
            "machina/core/prompt_archive.py",
            "machina/core/chunking.py",
            "machina/core/context_evidence.py",
            "machina/core/transcript.py",
        ],
        "tests": [
            "tests/test_continuity_compaction_summary.py",
            "tests/test_context_retrieval_db.py",
            "tests/test_context_pg_safe_text.py",
            "tests/test_archive_ordering.py",
            "tests/test_chunking.py",
            "tests/test_golden_turns.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Context.lean"],
        "evidence": "Context.lean: clampChunkTarget/HardMax bounds, chunkLinesModel_flatten (whole-line ordered partition), chunkLinesModel_chunks_nonempty, ascii/weighted fallback token positivity, char quarter weights 1..4, archiveQueriesModel length/subset, selectBudgetModel length/subset, compactSummaryCapModel_le; mergeArchiveModel model. Fixtures context.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: Markdown ATX heading/fence regex parsing and exact chunk close boundaries, PromptAssembler section budget/truncation/cache ordering, continuity transcript replay and message ordering. Runtime/IO boundaries: PostgreSQL transcript/archive/pgvector storage, tiktoken encoding/model loading, durable continuity state writes, network/RAG/evidence DB retrieval. Repo tests + fixtures cover these.",
    },
    {
        "id": "context-budget-projection-gate",
        "area": "Context budget fitting: request gate, projection, protected pins/omissions, evidence selection, windows",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/core/request_gate.py",
            "machina/core/request_projection.py",
            "machina/core/projection.py",
            "machina/core/context_windows.py",
            "machina/core/token_budget.py",
        ],
        "tests": [
            "tests/test_request_projection_threading.py",
            "tests/test_transcript_projection.py",
            "tests/test_evidence_projection.py",
            "tests/test_context_window_catalog.py",
            "tests/test_token_budget.py",
            "tests/test_prompt_token_pressure.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Projection.lean",
            "verification/lean/MachinaVerification/Auth.lean",
            "verification/lean/MachinaVerification/Memory.lean",
            "verification/lean/MachinaVerification/Receipts.lean",
        ],
        "evidence": "Projection.lean: dedupeEvidence_accounting, dedupeEvidence_mem, dedupeEvidence_blanks_kept, selectEvidence_budget_zero/accounting/protected_kept/kept_nonempty, selectFold_used_le, selectFold_protected_mem, validProjectionInput_parts/min_groups/unique_ids/provider_required_exists/unit_rules, projectRequest_refusal_floor/floor_retained/pinned_retained/latest_group_retained/budget_bound/accounting, protectInstructionUnits_retains_roles, gate_no_failure_within_budget, gate_refusal_always_fails, resolveWindow_unknown_default/positive, turnTokenBudget_ignores_legacy_budget; plus greedySelect_cost_le, Memory.selectDigest_budget, usage repair pressure. Fixtures request_projection.*, evidence.*, context_windows.* cross-checked.",
        "unmodeled": "Injected count_tokens/tokenizer details, artifact view replacement/recoverable projections, full multi-pass fit loop beyond the modeled floor/optional split, real history round grouping derivation (supplied as historyGroup), omission disclosure rendering, prompt/context assembly and token_budget repair prose. Repo tests + fixtures cover these; no full-program proof is claimed.",
    },
    {
        "id": "usage-accounting",
        "area": "LLM usage accounting: request/token budgets, reservations, cost/token normalization, conservative estimates",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/core/usage.py", "machina/core/pricing.py"],
        "tests": [
            "tests/test_usage_settlement.py",
            "tests/test_usage_exact_cache.py",
            "tests/test_usage_report.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Auth.lean"],
        "evidence": "request_limit_accept_bound, request_limit_rejects_over_budget, token_limit_accept_bound, token_limit_rejects_over_budget, token_budget_step_preserves_bound, budget_accept_both_bounds, estimateTokens_reserves_at_least_completion, estimateTokens_positive, normalized_prompt_ge_uncached, cache_absent_is_upper_bound_for_cache_read.",
        "unmodeled": "PostgreSQL advisory-lock serialization, retries/settlement failure handling, provider-reported usage shapes, pricing table lookup and unknown-cost NULL semantics. Real _check_limit checked by usage.limit.* fixtures.",
    },
    {
        "id": "rate-limiting",
        "area": "HTTP rate limiting: per-device/peer sliding window, notch UI budget, trusted proxy parsing",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/api/rate_limit.py"],
        "tests": [
            "tests/test_remote_mobile.py",
            "tests/test_device_pairing.py",
            "tests/test_rpc_host_oidc.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Auth.lean"],
        "evidence": "rate_limit_zero_unlimited, rate_step_rejects_at_limit, rate_step_accepts_below_limit, rate_step_accepted_within_limit, notch_budget_is_local, operator_budget_is_default.",
        "unmodeled": "Starlette middleware dispatch, wall-clock monotonic integration, proxy-chain Request header parsing beyond _is_trusted fixtures, bucket pruning/LRU cap. Trusted-proxy parsing checked by ratelimit.trusted.* fixtures.",
    },
    {
        "id": "plan-state-machine",
        "area": "Plan graph: change/task state machine, dependency blocking, evidence-gated completion, cancel/retry, worker settlement, archive",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/plan/store.py",
            "machina/plan/service.py",
            "machina/plan/core.py",
            "machina/gateway/features/plan.py",
        ],
        "tests": [
            "tests/test_plan.py",
            "tests/test_plan_rpc.py",
            "tests/test_plan_publish.py",
            "tests/test_orchestration_plan.py",
            "tests/test_plan_publish.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Plan.lean"],
        "evidence": "approve_requires_draft_or_approved, archived_cannot_be_approved, reopen_only_runnable_to_draft, start_unapproved_none, archived_cannot_start_task, start_done_task_none, start_cancelled_task_none, start_paused_none, depsDone_false_of_unfinished_dep, start_blocked_dependency_none, start_success_sets_active, finish_blank_evidence_none, finish_requires_evidence, finish_only_open_task, finish_done_task_none, finish_cancelled_task_none, cancel_done_task_none, cancel_cancelled_task_idempotent, retry_done_task_none, worker_finished_non_running_none, worker_finished_success_result_status, archive_requires_confirm, archive_success_status, archived_all_archive_transitions_safe.",
        "unmodeled": "PostgreSQL transactions/FOR UPDATE, tasks.md checkmark file rewrite, goal creation/cancellation side effects, GitHub issue/PR publication via fixed gh argv, filesystem archive move; adapter normalizes titles/keys and supplies paused flag. Repo tests + fixtures plan.*.",
    },
    {
        "id": "openspec-parsing",
        "area": "OpenSpec parsing/validation: delta spec rules, slug/task-line checking, task normalization constraints",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/core/openspec.py",
            "machina/core/openspec_workflow.md",
            "machina/plan/core.py",
            "machina/plan/service.py",
            "machina/tools/openspec.py",
            "machina/tools/plan.py",
        ],
        "tests": ["tests/test_openspec.py", "tests/test_plan.py"],
        "lean": ["verification/lean/MachinaVerification/OpenSpec.lean"],
        "evidence": "validateSpecModel_distinct_names, validateSpecModel_requires_scenarios, validateSpecModel_non_delta_has_requirement, validateSpecModel_delta_has_section, validateSpecModel_delta_renames_not_noop, checkTask_preserves_length, checkTask_changed_implies_unchecked_match, checkTask_unchanged_no_match, checkTask_idempotent_of_nodup, normalizeTasksModel_length/titles_nodup/titles_nonblank/deps_valid.",
        "unmodeled": "Markdown fence/heading regex parsing, rename FROM/TO line pairing, dependency cycle DFS (fixture plan.normalize.cycle_rejected=ValueError), apply_delta line-span editing (fixture openspec.apply_delta.adds), casefold/whitespace hash of task keys (fixture plan.task_key.*).",
    },
    {
        "id": "routing",
        "area": "Deterministic routing: confidence/score arithmetic, context-fit/eligibility/free-session filters, auto worker count, version tie-break, operation scope (regex classifier and cost floats unmodeled)",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core/routing",
            "machina/core/orchestrator.py",
            "machina/core/agent_routing.py",
            "machina/core/capability_router.py",
            "machina/core/task_descriptor.py",
        ],
        "tests": [
            "tests/test_model_routing.py",
            "tests/test_agent_routing.py",
            "tests/test_gateway_routing.py",
            "tests/test_orchestrator_route_guard.py",
            "tests/test_delegate_auto_route.py",
            "tests/test_capability_router.py",
            "tests/test_capability_router_random_env.py",
            "tests/test_ollama_routing.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Routing.lean"],
        "evidence": "Routing.lean: baseConfidenceModel_le_98/playbook_mono/families_mono/unresolved_le, clarify branch precedence, triggerScoreModel_le_18/saturates/mono, scoreAgentModel total bounds/tiebreak, mergeConstraintsModel excludes released/subset/includes prior/stated, operationScope_* rules, contextFitCents_le_100/positive_of_ratio_within, eligibleRoutesModel subset/conditions, preferFreeHermesRoutesModel subset/freeFilter properties, autoWorkerCountModel explicit bounds/exact modes, versionKeyModel_length, tierBudget values/monotonicity, roleCandidate tool-required. Fixtures routing.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: regex prompt/task/parallel-intent classifiers, exact float `_score_route`/`_rank_routes` ranking, provider cost/role score arithmetic, model-profile row extraction/transport mapping. Runtime/IO boundaries: live model inventory/provider catalog files, HTTP transport, actual parallel scheduling. Repo tests + fixtures cover these.",
    },
    {
        "id": "playbooks",
        "area": "Playbooks and task classification: playbook-name mapping, subclass priority, task-class/constraint scope rules (regex intent logic unmodeled)",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core/playbooks.py",
            "machina/core/intent.py",
            "machina/core/task_descriptor.py",
        ],
        "tests": [
            "tests/test_playbooks.py",
            "tests/test_bench_playbooks.py",
            "tests/test_task_descriptor.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Routing.lean"],
        "evidence": "Routing.lean: playbookNameForModel_mem/debug/review/explore/implement/explain, subclassModel_mem and precedence (research>perf>web>explore>complex>refactor>feature>design), mergeConstraintsModel sticky/release properties, operationScope_constraint/implement/explain/ambiguous. Fixtures routing.playbook.*, routing.subclass.*, routing.scope.*, routing.constraints.*, routing.classify.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: regex trigger catalogs and classification precedence in intent.py/playbooks.py (`_subclass`/`task_playbook_name` full override table), task-state inheritance, package.json manifest reading. Runtime/IO boundaries: playbook prose/UI-stack guidance rendering, audit/log transport. Repo tests + fixtures cover these.",
    },
    {
        "id": "tool-projection-catalog",
        "area": "Tool projection/surface rules, schema/description compaction, capability catalog/self-model counts (registry inventory/execution unmodeled)",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/tools/base.py",
            "machina/tools/builtins.py",
            "machina/tools/tool_loader.py",
            "machina/tools/repo.py",
            "machina/core/tool_projection.py",
            "machina/core/tool_surface.py",
            "machina/core/tool_scope.py",
            "machina/core/tool_entries.py",
            "machina/core/capability_catalog.py",
            "machina/core/self_model.py",
            "machina/core/self_knowledge.py",
        ],
        "tests": [
            "tests/test_tool_projection.py",
            "tests/test_capability_catalog.py",
            "tests/test_self_model.py",
            "tests/test_self_knowledge.py",
            "tests/test_tool_batch_adversarial.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Tooling.lean"],
        "evidence": "Tooling.lean: core_tool_names_length, markLoaded_accepted_available/allowed/visible, markDeferred_visible_unchanged, markDeferred_accepted_available/allowed, visible_subset_available/allowed, activeToolNames_subset/nonempty, compactFields_preserves_field/no_description, compactDescriptionChars_length_le, compactToolDef_name/description_length, compactToolDefs_names/length, filterRoleSurface_subset, delegated_never_sees_delegation_tools, nonresident_no_reply_worker, nondelegated_no_peer_message, surface_subset_input, surface_respects_allowlist, catalog_agents_sum, catalog_pinned_counts, catalog_core_tool_groups_positive, catalog_unknown_section_rejected, catalog_invalid_top_section_rejected. Fixtures tool_projection.*, tool_surface.*, catalog.*, self_model.* cross-checked.",
        "unmodeled": "Live registry inventory/definition construction, tool_load/search/invoke execution and result handling, prefix stability across registry mutation, arbitrary JSON-schema nesting/extra provider fields, prose quality/rendering, RSI weights, self_knowledge narrative. Tool authorization decisions still flow through the modeled policy kernel; repo tests + fixtures pin these.",
    },
    {
        "id": "turn-engine-lifecycle",
        "area": "Turn engine/lifecycle: stop rails, repair/verification nudges, steering queue, budget bands/counters, task/exploration policy and phase order",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core/turn_engine.py",
            "machina/core/turn_lifecycle.py",
            "machina/core/turn_flow.py",
            "machina/core/turn_phases.py",
            "machina/core/turn_rails.py",
            "machina/core/turn_state.py",
            "machina/core/react_loop.py",
            "machina/core/react_phases.py",
            "machina/core/agent.py",
            "machina/core/scheduler.py",
            "machina/core/steering.py",
            "machina/core/worker_lifecycle.py",
            "machina/core/task_run.py",
            "machina/core/repair_gate.py",
        ],
        "tests": [
            "tests/test_repair_gate.py",
            "tests/test_repair_intent.py",
            "tests/test_steering.py",
            "tests/test_task_run.py",
            "tests/test_turn_state.py",
            "tests/test_provider_failure_detail.py",
            "tests/test_agent_loop_parity.py",
            "tests/test_empty_final_recovery.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Turn.lean"],
        "evidence": "Turn.lean: selectStop deadline/token/task/exploration precedence and none, repairDeadlineSecondsModel bounds/clamps, deadline-exceeded/nudge predicates, steering text/queue/durable/drain bounds, pressureBandModel high iff + staleCharsModel bounds, boundedEnvInt clamp, TurnCounters additive counters, finalAnswerModel grant/once/loop-guard, phaseModel precedence, exploration reset/stop conditions, recovery cap 2, collectPausesModel origin. Fixtures turn.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: regex repair-intent/verification-command/success/direct-check detectors, TaskRunPolicy repeat/action-fingerprint and prompt-nudge state transitions, steering remote/ContextVar drain details. Runtime/IO boundaries: durable turn claims/leases, provider streaming, asyncio cancellation/timeout scheduling, tool execution/DB writes, live wall-clock env reads. Repo tests + fixtures cover these.",
    },
    {
        "id": "restart-recovery",
        "area": "Restart/reboot recovery, in-terminal reload/restart, guarded model restart requests",
        "status": "PROVEN_MODEL",
        "sources": [
            "machina/core/recovery.py",
            "machina/core/instances.py",
            "machina/core/turns.py",
            "machina/gateway/features/runtime.py",
            "machina/tools/harness_config.py",
            "machina/core/runtime.py",
            "machina/core/config.py",
            "ui/src/gateway.ts",
            "ui/src/features/runtime.ts",
            "ui/src/app.ts",
        ],
        "tests": [
            "tests/test_restart_recovery.py",
            "tests/test_restart_gateway_e2e.py",
            "tests/test_gateway_local_only.py",
            "ui/test/gateway-restart.test.ts",
            "ui/test/restart-reload.test.ts",
        ],
        "lean": ["verification/lean/MachinaVerification/Recovery.lean"],
        "evidence": "Recovery.lean: decideClaimModel never releases live/self claims, dead/expired turn release properties (clears claim, appends one marker, cancels pending approvals, preserves steering), mutation release, idempotent reconciliation; restart loop guard pending/limit/cooldown/allowed theorems. Repo tests cover real DB reconciliation, prompt continue after dead claim, runtime.reload, tool approval gating/cooldown, GatewayClient single-child restart, and UI /reload//restart reconnect.",
        "unmodeled": "PostgreSQL row locks/transactions, OS PID/start-marker and remote heartbeat probes, transcript/approval/worker row writes, live skill/connector/plugin reload IO, process spawning/signals, and UI composition root timing. Covered by repository tests; formal model covers only the pure decision kernels.",
    },
    {
        "id": "delegation-team",
        "area": "Delegation/worker teams: narrow child authority composition, child sessions, concurrency caps, peer messages, agent roster/routing",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/core/agent_factory.py",
            "machina/core/agent_routing.py",
            "machina/core/agent_def.py",
            "machina/core/delegation_gate.py",
            "machina/core/team_mesh.py",
            "machina/core/parent_questions.py",
            "machina/tools/agents.py",
            "machina/tools/peer_message.py",
            "machina/bundled_agents",
        ],
        "tests": [
            "tests/test_delegation_gate.py",
            "tests/test_delegation_family_routing.py",
            "tests/test_delegation_prompt.py",
            "tests/test_unbacked_delegation_guard.py",
            "tests/test_delegate_status.py",
            "tests/test_durable_worker_replies.py",
            "tests/test_agent_decomposition.py",
            "tests/test_resident_delegation_authority.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Delegation.lean",
            "verification/lean/MachinaVerification/Policy.lean",
            "verification/lean/MachinaVerification/Approvals.lean",
        ],
        "evidence": "Delegation.lean: definition_tool_cap_empty/nonempty, cap_child_empty_def_gives_empty, cap_child_subset_parent_opt, cap_child_subset_definition, merge_tools_subset_base, merge_tools_subset_overlay, merge_tools_unrestricted_both, merge_mode_rank_le_base, merge_mode_rank_le_overlay, merge_no_widen_mode_cap, modeCapAllow_implies_le, modeCapAllow_full_cap, modeCapDeny_ask_workspace, merge_cap_allows_both, union_sources_preserves_base/overlay, merge_sandbox_pins_backend, merge_terminal_overlay_when_not_sandbox, merge_definition_cap_restricted_parent, merge_definition_cap_empty_definition; plus Policy/Approvals per-action authority kernels. Fixtures delegation.* cross-checked.",
        "unmodeled": "Child-session/goal creation and durable delegation rows, ancestry usage snapshots, concurrency caps, mailbox/team mesh, parent questions, recursive-delegation runtime prohibition, worker lifecycle, agent roster routing, bundled agent prompt content. Repo tests cover these; ordered operator policy rules remain unmodeled.",
    },
    {
        "id": "resident-authority-goals-batches",
        "area": "Resident (Maki): profile autonomy/grants/approvals, goals/heartbeat, batches, handoffs, desktop action/sequence validation and fencing (DB/daemon/RSI unmodeled)",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/resident/store.py",
            "machina/resident/runtime.py",
            "machina/resident/daemon.py",
            "machina/resident/batches.py",
            "machina/resident/life.py",
            "machina/resident/initiative.py",
            "machina/resident/presence.py",
            "machina/resident/desktop.py",
            "machina/resident/project_guidance.py",
            "machina/resident/project_handoffs.py",
            "machina/resident/reflection.py",
            "machina/resident/review.py",
            "machina/resident/rsi.py",
            "machina/resident/self_model.py",
            "machina/tools/resident.py",
            "machina/gateway/features/resident.py",
        ],
        "tests": [
            "tests/test_resident.py",
            "tests/test_resident_acceptance.py",
            "tests/test_resident_goal_clear.py",
            "tests/test_resident_commitment_approval.py",
            "tests/test_resident_commitment_progress.py",
            "tests/test_resident_delegation_authority.py",
            "tests/test_resident_initiative.py",
            "tests/test_resident_life.py",
            "tests/test_resident_presence.py",
            "tests/test_resident_replies.py",
            "tests/test_resident_self.py",
            "tests/test_resident_worker_stop.py",
            "tests/test_remote_mobile.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Resident.lean",
            "verification/lean/MachinaVerification/Plan.lean",
            "verification/lean/MachinaVerification/Approvals.lean",
        ],
        "evidence": "Resident.lean: grantAllows_revoked_false/expired_false/exhausted_false/no_scope_false/wildcard_scope, grantScopeAllows_requires_operation_match, consumeGrant_revoked_none/expired_none/at_limit_none/bounded/then_exhausted, cleanScope_empty_operations_none/worker_requires_contract/defaults_wildcards, mapAutonomy_never_sandbox/full_iff/auto_safe/ask/unknown_is_ask, invalid_autonomy_rejected, autonomy_downgrade_revokes_full, autonomy_full_mints_with_session, fullIdentity_implies_fields, coordinator_non_coordinator_none/non_full_no_grant/downgrade_never_returns_grant/full_returns_only_exact_live_grant, revokeFamilyGrants_no_live_full, grantFullAuthority_idempotent/mints_when_absent, auto_safe_dispatch_requires_conditions/rejects_other_modes/rejects_paused/rejects_session_mismatch, goal_status_invalid_rejected/parse_valid, goal_done_or_cancelled_clears, goal_heartbeat_claim_requires_live_profile, batchKeysNodup_append_single/insertBatchItem_nodup/dedupeBatchItems_nodup/length_le, createBatch_rejects_invalid/bounds, claimItems_length_le/rejects_cancelled/only_queued, batch_done_plus_failed_le_length, desktopKeys_length, validDesktopSequence_bounds, validDesktopStep_false_read, validDesktopSeq_read_only_last, desktop_invalid_click_rejected/scroll_zero_rejected/wait_bound_rejected, contact_email_none_false/too_long_false, bundle_invalid_blank_rejected/too_long_rejected, control_label_blank_rejected, handoff_dispatch_requires_live_grant/checks_bounded/exhausted_not_dispatchable/no_dispatch, takeback_revokes_authority, replaceHandoff_resets_checks, paused_handoff_unauthorized, dead_grant_handoff_unauthorized, handoff_rollback_after_turn_in_progress, claim_desktop_sets_token/twice_none, cancel_after_claim_none/unclaimed_sets_cancelled, finish_desktop_requires_token_outcome/twice_none, desktop_active_requires_claim, interrupt_outcome_is_terminal; Plan/Approvals goal linkage and approval primitives. Fixtures resident.*, batches.*, handoffs.*, desktop.* cross-checked.",
        "unmodeled": "PostgreSQL persistence/transactions/SQL predicates, wall-clock expiry and scheduling, daemon/goal heartbeat scheduler, life/initiative/presence/reflection/review/RSI proposal pipeline, project guidance rendering, real macOS desktop/TCC action execution, secret scanners/URL parsing beyond modeled predicates, batch idempotency hashing and DB id resolution, worker-session internals. Repo tests + fixtures cover these; no full-program proof is claimed.",
    },
    {
        "id": "private-resident-boundaries",
        "area": "Maki private resident boundaries: tamper-evident receipts (redaction, limits disclosure, signed/unsigned labels), hard daily budget envelopes/cooldowns/denials, encrypted local vault key-state gates/retention, channel pairing/scopes/human approvals, local voice/PWA surface",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/resident/budgets.py",
            "machina/resident/receipts.py",
            "machina/resident/vault.py",
            "machina/resident/voice.py",
            "machina/resident/push.py",
            "machina/resident/platform_support.py",
            "machina/resident/channels/*.py",
            "machina/gateway/features/resident_private.py",
            "machina/api/routes/channels.py",
            "machina/api/routes/pwa.py",
            "machina/api/pwa/*",
            "machina/cli/resident.py",
            "machina/db/private_resident_schema.sql",
            "notch/Sources/MachinaNotch/VoiceReplyPolicy.swift",
            "notch/Sources/MachinaNotch/ResidentSpeech.swift",
        ],
        "tests": [
            "tests/test_resident_private_policy.py",
            "tests/test_resident_private_vault.py",
            "tests/test_resident_private_e2e.py",
            "tests/test_resident_private_cli.py",
            "tests/test_resident_windows_portability.py",
            "notch/Tests/VoicePrivacyCheck.swift",
        ],
        "lean": ["verification/lean/MachinaVerification/PrivateResident.lean"],
        "evidence": "PrivateResident.lean: budgetDenial_paused/disabled/vault_unavailable/cooldown/token_exhausted/cost_exhausted/action_exhausted/storage_exhausted, budgetDenial_ok_implies_fits, budgetFits_implies_denial_ok, budget_charge_monotone, budget_charge_exhausts_tokens, budget_paused_never_admits; channel scope separation (channel_scope_separation_read, channel_prompt_scope_never_approves, channel_approve_scope_never_prompts), channel_never_grants/changes_budget/widens_scope/exports_vault/kills, pairing_single_use/revoked_denied/expired_denied/used_denied/inactive_channel_denied/wrong_sender_denied, replay_does_not_reexecute, fresh_message_executes_once, rate_limit_denies_over, oversized_body_denied/oversized_text_denied, irreversible_send_requires_human, resident_cannot_self_approve_send, model_policy_cannot_approve_send, wrong_digest_never_sends, human_send_requires_approval; validReceipt_requires_limits/requires_redaction/requires_link/provenance_honest/signed_requires_signature/unsigned_has_no_signature, forged_signed_without_signature_rejected, forged_label_receipt_invalid, appendReceipt_prev_link/without_limits_invalid/preserves_redaction, tampered_payload_requires_collision, verifyFrom_requires_links, verifyFrom_append_valid, verifyFrom_rejects_wrong_prev; locked/corrupt/permission_error/missing_key/uninitialized_vault_denies, delete_all_requires_access/clears_items_and_key, deleted_vault_inaccessible, retention_future_kept/expired_dropped/no_expiry_kept, purge_length_le, purge_never_keeps_expired, vault_limit_exceeded_denied; push_to_talk_not_held_blocks, blocked_never_opens_mic, denied_permission_never_opens_mic, missing_permission_requires_consent, privacy_indicator_only_when_mic_open/visible_implies_mic_open, reduced_motion_disables_waveform, voice_output_disabled_text_only; 100+ #guard examples. Fixtures private.* cross-checked in MachinaTests.",
        "unmodeled": "PostgreSQL transactions/advisory locks/races, asyncpg, filesystem 0700/0600 permissions, symlinks/O_NOFOLLOW, AES-256-GCM/SHA-256/Ed25519/HMAC primitives, keyring backend, Windows DPAPI/msvcrt/atomic-replace retries/PowerShell SAPI (exercised via fake Windows adapters in tests plus real DPAPI roundtrip on Windows hosts), HTTP/FastAPI transport/rate-limit middleware, local spool file writes, real model dispatch, Swift AVSpeech/Apple Speech/AppKit UI, browser Web Speech/Service Worker/PushManager, concrete hash-collision resistance. Repository tests (pure + disposable PostgreSQL + ASGI E2E + Swift native checks) cover these runtime layers; no full-program proof is claimed.",
    },
    {
        "id": "channel-production-transports",
        "area": "Channel production outbound transports: Slack Web API, Telegram Bot API, SMTP submission, signed HTTPS webhook; explicit per-channel transport config with vault-sealed credentials and redacted status; governed approval/single-claim/budget/unknown semantics plus mobile/PWA approved-outbox explicit send",
        "status": "CONFORMANCE",
        "sources": [
            "machina/resident/channels/policy.py",
            "machina/resident/channels/adapters.py",
            "machina/resident/channels/service.py",
            "machina/resident/channels/store.py",
            "machina/gateway/features/resident_private.py",
            "machina/cli/resident.py",
            "machina/api/routes/mobile.py",
            "machina/api/pwa/index.html",
            "machina/api/pwa/app.js",
        ],
        "tests": [
            "tests/test_resident_channel_transports.py",
            "tests/test_resident_private_e2e.py",
            "tests/test_resident_private_policy.py",
            "tests/test_resident_private_cli.py",
        ],
        "lean": [],
        "evidence": "Real-Python fixtures private.transport.mode_matrix/options_validation/url_denial/credentials_validation/public_config/webhook_signature/https_and_fail_closed pin transport selection, option/credential validation, URL denial, redaction, HMAC request signing, strict TLS context, and fail-closed missing-credential behavior. Pure unit tests exercise Slack/Telegram/SMTP/HTTPS transports with injected fake HTTP/SMTP senders and zero network calls (success, auth/rate-limit/channel/recipient/header-injection validation, malformed responses, timeout/ambiguous->unknown, TLS/HTTPS validation, secret redaction). Disposable-PostgreSQL E2E tests cover vault sealing/rotation/deletion and redaction, missing-vault fail-closed before approval claim, configured Slack/SMTP/Telegram/webhook governed sends, single-claim/replay/budget denial/expired approvals, and the mobile/PWA outbox approval-then-explicit-send flow.",
        "unmodeled": "No Lean theorem covers concrete transport behavior: real DNS/TLS/X.509 verification, SSRF DNS pinning with actual sockets, SMTP/HTTPS library internals, provider behavior, wall-clock timeouts, or external delivery/rendering. These runtime/network layers are exercised through injected fakes and local spool tests only; no live network calls are made in the test suite, and external delivery beyond a definite provider acceptance response is not attested.",
    },
    {
        "id": "resident-token-notch-scope",
        "area": "Notch local token (0600), /rpc notch credential scope, resident-session read/approval/question authorization",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/resident/token.py",
            "machina/api/auth.py",
            "machina/api/routes/rpc.py",
        ],
        "tests": [
            "tests/test_resident_token.py",
            "tests/test_notch_gateway_transport.py",
            "tests/test_rpc_host_oidc.py",
            "tests/test_rpc_initialize.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Auth.lean"],
        "evidence": "notch_absent_expected_false, notch_absent_presented_false, notch_empty_expected_false, notch_token_match_implies_equal, notch_only_resident_methods_allowed, notch_only_generic_method_rejected, notch_forbidden_methods_rejected, notch_only_approvals_require_owner, notch_only_approvals_owned_allowed, notch_only_session_read_requires_owner, notch_only_question_requires_owner, rpc_auth_notch_header_wins, rpc_auth_rejects_device, rpc_auth_result_not_device.",
        "unmodeled": "Token file O_NOFOLLOW/regular-file/uid/nlink/0600 permission checks, atomic replace/store lock, constant-time hmac primitive, resident DB ownership/is_owned_worker queries, local gateway allow_notch_local channel flag. Real is_notch_token/require_rpc_auth checked by fixtures notch.token.*/auth.rpc.*.",
    },
    {
        "id": "mobile-auth-device",
        "area": "Mobile auth & hosted web facade: device token shape/hash, mobile scopes (incl. opt-in sandbox), pairing/revocation/expiry, multi-session REST controls, SSE steering/cancel, sandbox/workspace enforcement, loopback web shell + machina web",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/api/device_tokens.py",
            "machina/api/auth.py",
            "machina/api/routes/devices.py",
            "machina/api/routes/mobile.py",
            "machina/api/routes/webapp.py",
            "machina/api/turn_control.py",
            "machina/core/sandbox_mode.py",
            "machina/core/hosted_workspace.py",
            "machina/cli/web.py",
            "machina/web/__init__.py",
        ],
        "tests": [
            "tests/test_device_pairing.py",
            "tests/test_remote_mobile.py",
            "tests/test_web_hosting.py",
            "tests/test_auth_oidc.py",
            "tests/test_rpc_host_oidc.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Auth.lean"],
        "evidence": "device_token_has_prefix, device_token_length_bounds, normalizeScopes_subset, normalizeScopes_rejects_empty/denied/unknown, denied_scopes_never_mobile, operator_rejects_device, scope_requires_mobile_name, scope_requires_membership, scope_missing_rejected, operator_has_all_mobile_scopes, normalized_device_scopes_subset_mobile.",
        "unmodeled": "SHA-256 token hashing/storage/revocation/expiry DB rows, constant-time compare, FastAPI dependencies, mobile turn/event streams, browser UI behavior (covered by web/ Vitest + Chrome checks, not Lean), Docker/wasmtime readiness probes. Token regex shape/scopes checked by fixtures auth.device.*.",
    },
    {
        "id": "rpc-http-guards",
        "area": "HTTP /rpc: generic bridge, turn-method refusal, remote control-plane refusal, OIDC host opt-in",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/api/routes/rpc.py",
            "machina/api/routes/shared.py",
            "machina/api/routes/models.py",
            "machina/gateway/features/__init__.py",
            "machina/gateway/features/_common.py",
        ],
        "tests": [
            "tests/test_rpc_host_oidc.py",
            "tests/test_rpc_initialize.py",
            "tests/test_gateway_local_only.py",
            "tests/test_gateway_call_seam.py",
            "tests/test_gateway_branch.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Auth.lean"],
        "evidence": "http_prompt_submit_rejected, http_prompt_cancel_rejected, http_prompt_alias_rejected, http_shutdown_rejected, http_initialize_rejected, local_gateway_never_remote_rejected, config_set_rejected_remote, secrets_set_rejected_even_with_host_optin, interop_run_rejected_remote, host_setup_rejected_without_optin, host_setup_rejected_for_apikey_even_with_optin, host_setup_allowed_for_oidc_optin, oidc_host_requires_explicit_optin, oidc_host_allowed_when_opted_in, api_key_host_not_oidc_rejected.",
        "unmodeled": "Operation alias table resolution beyond session.prompt↔prompt.submit fixture, FastAPI routing, JSON-RPC envelope/error mapping, redaction of results, notch dual-header edge cases beyond modeled predicate. Status codes checked by fixtures rpc.*.",
    },
    {
        "id": "oidc-auth",
        "area": "Operator OIDC authentication and allowlisted subjects",
        "status": "CONFORMANCE",
        "sources": ["machina/api/oidc.py", "machina/api/auth.py"],
        "tests": ["tests/test_auth_oidc.py", "tests/test_rpc_host_oidc.py"],
        "lean": ["verification/lean/MachinaVerification/Auth.lean"],
        "evidence": "Only the OIDC host-method guard/opt-in is modeled (Auth.lean); token verification/allowlist fail-closed is conformance-tested.",
        "unmodeled": "JWT signature/issuer/audience verification via optional PyJWT, JWKS network fetch/caching, subject allowlist configuration; not modeled in Lean.",
    },
    {
        "id": "gateway-registry",
        "area": "Gateway JSON-RPC feature registry (all 266 methods across namespaces)",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/gateway/features/__init__.py",
            "machina/gateway/features/*.py",
            "machina/gateway/server.py",
            "machina/gateway/operations.py",
            "machina/gateway/local_transport.py",
            "machina/gateway/serializers.py",
            "machina/gateway/errors.py",
        ],
        "tests": [
            "tests/test_gateway_operations.py",
            "tests/test_gateway_routing.py",
            "tests/test_gateway_local_only.py",
            "tests/test_gateway_call_seam.py",
            "tests/test_gateway_branch.py",
            "tests/test_gateway_writer_priority.py",
            "tests/test_refactor_gateway_batches.py",
            "tests/test_refactor_gateway_status.py",
            "tests/test_contract_operations.py",
            "tests/test_contracts.py",
        ],
        "lean": ["verification/lean/MachinaVerification/RuntimeSupport.lean"],
        "evidence": "RuntimeSupport.lean: JSON-RPC/application error-code constants, local-only transport admission model (`local_only || notch_local`) with allow/refuse equivalence, protocol legacy-event canonicalization/idempotence; plus Auth/RPC guard model covers the HTTP bridge gate. Fixtures runtime.gateway.* and runtime.protocol.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: JSON-RPC handler dispatch/serialization, shared param coercions (`_str/_int/_bool/_uuid`), and the 266-method handler behavior inventory. Runtime/IO boundaries: per-handler DB/provider/filesystem work, streaming/events, local transport token issuance. Full operation inventory is in FEATURE_COVERAGE.json and the Markdown appendix; repo gateway tests cover behavior.",
    },
    {
        "id": "rest-api",
        "area": "HTTP API: health/readiness/metrics, sessions, memory, jobs, documents, approvals, agents, devices, mobile, web shell, A2A, OpenAPI",
        "status": "CONFORMANCE",
        "sources": [
            "machina/api/app.py",
            "machina/api/routes/health.py",
            "machina/api/routes/sessions.py",
            "machina/api/routes/memory.py",
            "machina/api/routes/jobs.py",
            "machina/api/routes/documents.py",
            "machina/api/routes/approvals.py",
            "machina/api/routes/agents.py",
            "machina/api/routes/devices.py",
            "machina/api/routes/mobile.py",
            "machina/api/routes/webapp.py",
            "machina/api/routes/a2a.py",
            "machina/api/routes/models.py",
            "machina/api/routes/openapi.py",
            "machina/api/routes/streaming.py",
            "machina/api/routes/shared.py",
        ],
        "tests": [
            "tests/test_cli_api.py",
            "tests/test_openapi_contract.py",
            "tests/test_session_route_hooks.py",
            "tests/test_session_cancel_route.py",
            "tests/test_session_context_parity.py",
            "tests/test_resident_http_e2e.py",
            "tests/test_remote_mobile.py",
            "tests/test_a2a.py",
            "tests/test_a2a_cancel.py",
            "tests/test_a2a_idempotency.py",
            "tests/test_a2a_pending.py",
        ],
        "lean": [],
        "evidence": "Auth scope/RPC guard models cover shared dependencies; route handlers and SSE streams are conformance-tested only.",
        "unmodeled": "FastAPI/Starlette request handling, DB/transcript streaming, SSE backpressure, static asset serving, A2A protocol details. Route inventory is recorded in appendix/JSON.",
    },
    {
        "id": "cli",
        "area": "Typer CLI: 50 commands + 23 groups (including receipt, context-os, resident: receipts, vault, budgets, channels, voice; fleet; team; web), setup/install/update/uninstall, chat, sessions, memory, usage, routing, auth, MCP, skills, plans, providers, harnesses, host, web, maintenance",
        "status": "CONFORMANCE",
        "sources": [
            "machina/cli/*.py",
            "machina/cli/_app.py",
            "machina/entrypoint.py",
            "machina/__main__.py",
        ],
        "tests": [
            "tests/test_cli_command_set.py",
            "tests/test_cli_api.py",
            "tests/test_cli_completions.py",
            "tests/test_cli_doctor.py",
            "tests/test_cli_host.py",
            "tests/test_web_hosting.py",
            "tests/test_cli_lazy.py",
            "tests/test_cli_output_markers.py",
            "tests/test_cli_parity.py",
            "tests/test_service_cli.py",
            "tests/test_audit_cli.py",
        ],
        "lean": [],
        "evidence": "—",
        "unmodeled": "CLI command wiring, Typer option parsing, subprocess/DB/OS side effects. Command and group names are pinned by tests/test_cli_command_set.py and listed in appendix.",
    },
    {
        "id": "mcp-server-acp-a2a",
        "area": "MCP server (stdio/optional Streamable HTTP shim; legacy initialize + stateless 2026-07-28), ACP editor bridge, A2A JSON-RPC endpoint",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/mcp_server/__main__.py",
            "machina/mcp_server/__init__.py",
            "machina/acp_bridge.py",
            "machina/cli/acp.py",
            "machina/api/routes/a2a.py",
        ],
        "tests": [
            "tests/test_acp_bridge.py",
            "tests/test_a2a.py",
            "tests/test_a2a_cancel.py",
            "tests/test_a2a_idempotency.py",
            "tests/test_a2a_pending.py",
        ],
        "lean": ["verification/lean/MachinaVerification/McpAcpA2A.lean"],
        "evidence": "McpAcpA2A.lean: mode-rank ceiling admission/reflection/ask-full; bounded-text short/budget-marker length; chat-arg validation precedence/ok-iff; UUID shape length/head/position predicates; ACP mode fallback and exact/prefix tool-kind precedence; A2A task-state active>pending>stale-working precedence, history tail length/input bound, timeout clamp bounds, request-id acceptance, MCP/A2A constants. Fixtures mcp.*, acp.*, a2a.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: regex session/reply/pending/approval line parsing, ACP SDK session/update payload construction, A2A message/artifact hashing and history payload formatting beyond modeled task-state/tail rules. Runtime/IO boundaries: stdio/HTTP transport/framing, subprocess spawn/cancel/thread join, DB sessions/claims/approval queries, redaction engine, A2A gateway/HTTP dispatch/streaming. Stateless MCP server rules are modeled/conformance-checked in the mcp-stateless-protocol row. Repo tests + fixtures cover these.",
    },
    {
        "id": "mcp-client-connectors",
        "area": "MCP client and connectors: stdio/Streamable HTTP, legacy/2026-07-28 negotiation, catalog-first tools, OAuth PKCE, encrypted config, connectors",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/connectors/*.py",
            "machina/tools/mcp.py",
            "machina/gateway/features/connectors.py",
            "machina/gateway/features/connector_oauth.py",
            "machina/security/store_fence.py",
        ],
        "tests": [
            "tests/test_connector_catalog.py",
            "tests/test_connector_management.py",
            "tests/test_connector_autoconnect.py",
            "tests/test_connector_action_receipts.py",
            "tests/test_mcp_catalog_bounds.py",
            "tests/test_mcp_multi_fixture_lifecycle.py",
            "tests/test_mcp_session_parse.py",
            "tests/test_oauth_client_auth.py",
            "tests/test_oauth_resource_compatibility.py",
            "tests/test_refactor_tools_mcp.py",
            "tests/test_refactor_tools_mcp_catalog.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Connectors.lean"],
        "evidence": "Connectors.lean: connector id/env/tool/header-name grammar properties and rejection theorems; disallowed header set and host rejection; literal loopback case classification; callback path leading-slash/no-double-slash/char/length/segment traversal checks; OAuth client-mode/auth-method vocabularies and limits; config timeout/result-limit/concurrency/retry/display-name/argv bounds. Fixtures connectors.* cross-checked (derive/normalize/origin/URL policy conformance-only).",
        "unmodeled": "Remaining deterministic gaps: remote JSON-Schema argument validation/schema-budget screening and tool classification/approval binding, connector config generation/store serialization, OAuth URL/origin normalization helpers beyond modeled literal-policy guards. Runtime/IO boundaries: network/stdio MCP SDK transports, OAuth discovery/browser/callback/token exchange/refresh, DNS/SSRF resolution beyond literal IP policy, credential encryption/keychain. Repo tests + fixture MCP servers cover these.",
    },
    {
        "id": "interop-harnesses",
        "area": "External harness interop: OpenCode/Codex/Hermes/Claude Code detection, registration, CLI auth status, bounded delegation, meta-harness hints",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/interop.py",
            "machina/core/harness_inventory.py",
            "machina/core/harness_jobs.py",
            "machina/core/harness_team.py",
            "machina/core/harness_communications.py",
            "machina/core/meta_harness.py",
            "machina/gateway/features/interop.py",
            "machina/gateway/features/meta_harness.py",
            "machina/tools/harness.py",
            "machina/tools/meta_harness.py",
        ],
        "tests": [
            "tests/test_interop_fast.py",
            "tests/test_interop_run_retry.py",
            "tests/test_interop_state_lock.py",
            "tests/test_harness_jobs.py",
            "tests/test_harness_communications.py",
            "tests/test_harness_config.py",
            "tests/test_refactor_tools_interop.py",
            "tests/test_claude_code_interop.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Interop.lean"],
        "evidence": "Interop.lean: platform scope table/removal support (incl. Claude Code), effective-scope clamping/rejection, literal prompt mechanism vocabulary/unknown rejection (Claude Code prompt after --), Claude scope flag mapping, auth-required truth table, print-mode outcome classification theorems, bounded-text limit theorem, presence/absence truth tables, retry-model guard conjuncts, parse-line/line caps, team member cap 1..8 and timeout cap, middle-truncation length bound, safe depth/dict/list caps, interop/harness/communications constants. Fixtures interop.* incl. interop.claude cross-checked.",
        "unmodeled": "Remaining deterministic gaps: regex listing/ANSI/credit/model-suggestion parsing, Claude auth-status/listing/JSON-result parsing beyond modeled predicates, harness-inventory feature parsers, meta-harness tokenizer/vector embedding/keyword/cosine/route scoring arithmetic, question/transient-hint predicates beyond modeled bounds/constants. Runtime/IO boundaries: external CLI execution/auth status probes/config files (auth files never read), subprocess supervision/cancellation, live HTTP model discovery, SQLite communications persistence, meta-harness orchestration. Repo tests + fixtures cover these.",
    },
    {
        "id": "plugins",
        "area": "Plugins: out-of-process JSON-RPC host, manifests/capabilities, plugin_call (manifest validation pure; host/transport unmodeled)",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/plugins/*.py",
            "machina/plugin_sdk.py",
            "machina/platform/*.py",
            "machina/gateway/features/platform_feature.py",
        ],
        "tests": [
            "tests/test_plugin_runtime.py",
            "tests/test_platform_client.py",
            "tests/test_contract_operations.py",
            "tests/test_platform_contract.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/PlatformRules.lean",
            "verification/lean/MachinaVerification/PluginLifecycle.lean",
        ],
        "evidence": "PlatformRules.lean: effect ranks (allow<ask<deny), chooseLastModel nil/ignore-false, worstEffectModel nil/allow aggregation, allowsModel_iff, pluginIdOkCodes_props/upper rejection, entrypointSafeModel_props, manifestValidModel_props, plugin capability vocabulary, manifest size/limit constants; policy-rule selection/aggregation model. PluginLifecycle.lean: wildcard glob matching star/question/literal/ASCII case lowering, version grammar 2-4 numeric segments plus optional sign suffix bounds/rejections, SDK tool-name grammar and duplicate-registration rejection, plugin SDK request-handling decision precedence (initialize/shutdown/unknown method/unknown tool/invalid args/type error/handler error/result), registry unique registration/unregister filtering, hook vocabulary, timeout floor/default, three-failure breaker transition/reset, loader skip-loaded/no-entry/name-mismatch/register decision order. Fixtures platform.rules.*, platform.plugins.* cross-checked.",
        "unmodeled": "Runtime/IO boundaries: filesystem manifest discovery/symlink/duplicate scan and JSON payload decoding, importlib entry-point loading/name-mismatch catch, plugin subprocess JSON-RPC stdio transport, async hook execution/thread-pool/timeout worker leak, live logging/registry side effects. Python regex engine execution and Unicode case folding beyond the modeled ASCII-lowered glob semantics are conformance-tested.",
    },
    {
        "id": "providers-models",
        "area": "Providers and model catalog: alias canonicalization, reasoning-effort vocabularies, pricing lookups/cost units/provenance, context windows",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core/provider",
            "machina/core/routing/catalog.py",
            "machina/core/pricing.py",
            "machina/security",
        ],
        "tests": [
            "tests/test_provider_catalog_fast.py",
            "tests/test_provider_aliases.py",
            "tests/test_model_routing.py",
            "tests/test_secret_cache.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Providers.lean",
            "verification/lean/MachinaVerification/Context.lean",
        ],
        "evidence": "Providers.lean: canonicalProviderModel alias/id, reasoningEffort unset/valid/invalid/kiro rejection/vocab values, sumCosts/estimateCostUnits zero-total/missing-used-rate/zero-category-skip/sum computation, override provenance defaults/preserve, entryRatesPresent_none_both; Context.lean context window provider-name/lookup fixtures. Fixtures providers.* and context.windows.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: provider catalog model-slug/effort validation and context-window/profile extraction, pricing-table JSON override parsing and entry validation details, exact float cost division/rounding/billing, provider payload normalization beyond modeled effort/alias/cost units. Runtime/IO boundaries: network streaming, OAuth/keychain auth files, live catalog/context-window fetches, secret-store/network resolution. Repo tests + fixtures cover these.",
    },
    {
        "id": "memory-store-learning",
        "area": "Memory: PostgreSQL store, retrieval/MMR, consolidation, graph, user profile/persona, growth/learning/RSI layers, sharing, forgetting (pure validation/clamping/threshold kernels only)",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/memory/store.py",
            "machina/memory/retriever.py",
            "machina/memory/consolidator.py",
            "machina/memory/graph.py",
            "machina/memory/forgetting.py",
            "machina/memory/approval.py",
            "machina/memory/authority.py",
            "machina/memory/growth.py",
            "machina/memory/persona.py",
            "machina/memory/proposals.py",
            "machina/memory/rsi.py",
            "machina/memory/shared_bus.py",
            "machina/memory/user_profile.py",
            "machina/memory/experience.py",
            "machina/memory/identity.py",
            "machina/tools/memory.py",
        ],
        "tests": [
            "tests/test_memory_consolidation_trust.py",
            "tests/test_memory_forgetting.py",
            "tests/test_memory_graph.py",
            "tests/test_memory_digest.py",
            "tests/test_resident_memory_add.py",
            "tests/test_rsi_checkpoint_reward.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/MemoryStore.lean",
            "verification/lean/MachinaVerification/Memory.lean",
        ],
        "evidence": "MemoryStore.lean: validCategoryModel_mem/rejects_other, clampPermilleModel bounds/in-range, ageDaysModel future-zero, shouldForgetModel iff/threshold-zero, importanceDecayFactor bounds, proposal constants/validateProposalModel props/bad-kind/oversize, pendingCapAllows props/full, teach payload/kind/origin validation, takeNamesModel length/mem, briefMaxCharsModel bounds, authority tier cases; plus Memory.lean digest/redaction kernels. Fixtures memory.* and digest/redaction fixtures cross-checked.",
        "unmodeled": "Remaining deterministic gaps: embedding/retrieval/MMR floating scores and ranking, full redaction regex catalog, consolidation/extraction/entity-graph/RSI/growth workflow state transitions, sharing bus logic, learned-policy training. Runtime/IO boundaries: PostgreSQL/pgvector transactions, embedding model loading, LLM calls, network. Repo tests + fixtures cover these.",
    },
    {
        "id": "memory-digest",
        "area": "Memory digest: duplicate collapse, bounded MMR/top-k selection, omission disclosure, relevance arithmetic, temporal query trigger",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/memory/digest.py", "machina/memory/models.py"],
        "tests": ["tests/test_memory_digest.py"],
        "lean": ["verification/lean/MachinaVerification/Memory.lean"],
        "evidence": "mem_dedupeMemories, dedupeMemories_length_le, dedupeMemories_keysNodup, keysNodup_eq_of_key_eq, selectDigest_below_min_empty, selectDigest_zero_items_empty, selectDigest_length_le_items, selectDigest_mem, selectDigest_budget, selectDigest_length_le_unique, digest_selected_plus_omitted, omitted_accounts_for_all, relevance_bounded, relevance_monotone_score.",
        "unmodeled": "Tokenization/stopwords/category prefix matching, MMR redundancy penalty/session penalty/float ordering, date rendering, whitespace normalization and Unicode character counts. Real build_memory_digest/select_diverse checked by fixtures digest.*.",
    },
    {
        "id": "redaction",
        "area": "Secret redaction: provider/credential regex patterns, Luhn gate, configured-secret floor, marker idempotence, fail-closed public text",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/memory/redaction.py",
            "machina/permissions/store.py",
            "machina/core/tool_results.py",
        ],
        "tests": [
            "tests/test_tool_results_redaction.py",
            "tests/test_approval_service_parity.py",
            "tests/test_memory_digest.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Memory.lean",
            "verification/lean/MachinaVerification/Approvals.lean",
        ],
        "evidence": "redactSegments_no_secret_segments, redactSegments_idempotent, short_configured_secret_not_replaced, invalid_luhn_not_redacted, public_text_fails_closed.",
        "unmodeled": "Regex engine behavior, full pattern catalog, Unicode/encoded/transformed secret evasion, streaming redactor tail handling, configured value matching. Real redact_secrets fixtures redaction.* checked.",
    },
    {
        "id": "rag",
        "area": "RAG: loaders, chunking, embeddings, hybrid search/RRF, reranking, pgvector/turbovec backends, evaluation (deterministic kernels only)",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": ["machina/rag/*.py", "machina/tools/rag.py", "machina/api/routes/documents.py"],
        "tests": [
            "tests/test_chunking.py",
            "tests/test_rag_loader_contract.py",
            "tests/test_rag_vector_config.py",
            "tests/test_turbovec_rag_integration.py",
            "tests/test_storage_compact_db.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Rag.lean"],
        "evidence": "Rag.lean: fuseKeys_mem_iff/fuseKeys_empty (RRF result-id union/first-occurrence ordering), denseContributions_mem/positive, rrf_denom_lt/rank cross-product and weight monotonicity, reranker selection matrix (none/cohere/local/http/auto local-first) and configuredTimeoutModel_positive, identityRerankModel length/membership bounds, normalizeLanguageModel aliases and estimateTokensModel monotonicity. Fixtures rag.rrf.*, rag.chunker.*, rag.rerank.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: recursive character splitting/overlap/separator heuristics and markdown/code-fence parsing, exact float RRF summation/precision and ranking sort, document-loader parsing. Runtime/IO boundaries: PostgreSQL full-text/pgvector queries, turbovec 4-bit cache, dense/keyword embedding backends/model loading, reranker ONNX/HTTP/Cohere clients, network/DB. Repo tests + fixtures cover these.",
    },
    {
        "id": "artifacts-reducers",
        "area": "Artifacts (store-before-publish, paging/search/quota) and deterministic output reducers/line packing/text search",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/core/artifacts.py",
            "machina/core/reducers.py",
            "machina/core/line_pack.py",
            "machina/core/text_search.py",
            "machina/core/tool_results.py",
            "machina/core/tool_result_records.py",
            "machina/tools/artifacts.py",
            "machina/gateway/features/artifacts.py",
        ],
        "tests": [
            "tests/test_line_pack.py",
            "tests/test_artifact_chunks_db.py",
            "tests/test_tool_results_redaction.py",
            "tests/test_evidence_projection.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Artifacts.lean",
            "verification/lean/MachinaVerification/Receipts.lean",
        ],
        "evidence": "Artifacts.lean: joinLines_length, joinLen_append_single, packStep_bounds/accounting/emitted_origin/pointers_origin, packFold_bounds/accounting/emitted_origin/pointers_origin, packLinesModel text_length_le/accounting/origin/pointers_subset, truncateLinesSafeModel length_le/disclosure_never_cut, selectSearchTerms length_le/mem/not_stopword, sortCandidates length/mem_iff and packReducerLines bounds, appendOmittedPointer_length_le, cleanToken/cleanCount bounds, disclosureClaim precedence/exact iff, cursorVersionValid_iff, rankLimitModel bounds, readPageValid_bounds, readCursorCompatible_implies; plus receipt artifact-pointer/ledger bounds. Fixtures artifacts.* cross-checked.",
        "unmodeled": "PostgreSQL artifact storage/quota/retention, ranked tsquery/trigram/pgvector search and authorization ancestry queries, base64/JSON cursor encoding/decoding library details, regex/CSV/JSON/code/log format detectors and tokenizer/tiktoken accounting, tool_results/terminal_noise_view integration. Repo tests + fixtures cover these; no full-program proof.",
    },
    {
        "id": "workspace-editor-review",
        "area": "Workspace/editor state: files, LSP/code intelligence, tabs/quick open, review/scans, changes/diffs, git publication",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/workspace",
            "machina/core/tool_events.py",
            "machina/gateway/features/workspace.py",
            "machina/gateway/features/workspace_git.py",
            "machina/gateway/features/changes.py",
            "machina/gateway/features/desktop_workspace.py",
            "machina/tools/code_intelligence.py",
        ],
        "tests": [
            "tests/test_changes_hardening.py",
            "tests/test_changes_reviews.py",
            "tests/test_desktop_workspace.py",
            "tests/test_plan_publish.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Workspace.lean"],
        "evidence": "Workspace.lean: scanLineEndings CR/LF/CRLF ordering and detectLineEndingModel no-terminator/LF/CRLF/CR/mixed theorems; language extension mappings and LSP-profile case theorem; revision token 32-lower-hex + size-digit validation; quickopen subsequence model (empty/reflexive/append-left) and bounded ranked-take length/tier theorems; review severity normalization/membership/rank, compact findings length/total, countTrue reviewed-count bound, constants. Fixtures workspace.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: snapshot/diff parser and review rule-regex engine/model finding normalization/anchor/sorting, quickopen full comparator/scan ordering, LSP/code-intelligence validation. Runtime/IO boundaries: language-server processes, file watching, JSON persistence, git/gh execution, UI workspace state. Repo + UI tests and fixtures cover behavior.",
    },
    {
        "id": "desktop-native-apple",
        "area": "Desktop/native tools: computer-use, accessibility, Apple Mail/Calendar, browser automation, screen/voice surfaces",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/desktop",
            "machina/tools/computer.py",
            "machina/tools/apple.py",
            "machina/tools/browser.py",
            "machina/tools/web_browse.py",
            "machina/tools/web_form.py",
            "machina/tools/private_browser.py",
            "machina/tools/design_extract.py",
            "machina/core/web_backends.py",
        ],
        "tests": [
            "tests/test_desktop_bootstrap.py",
            "tests/test_desktop_runtime.py",
            "tests/test_notch_desktop_permissions.py",
            "tests/test_notch_screen_request.py",
            "tests/test_computer_tool.py",
            "tests/test_apple_tool.py",
            "tests/test_browser_setup.py",
            "tests/test_browser_verify.py",
            "tests/test_web_verify_snapshot.py",
            "tests/test_opencli.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Desktop.lean"],
        "evidence": "Desktop.lean: native-input timeout-warning predicate; snapshot/text caps; browser backend selection precedence/refusals; loopback verify-URL guard; check-action vocabulary; public-URL pre-DNS decision and blocked-request scheme model; form origin/submit/field/marker/byte bounds; private-browser/opencli session/site grammars; target/opencli-args/timeout/URL guards; settle clamp, rank top/minimum bound, Apple recipient validation, constants. Fixtures desktop.* cross-checked (plus pre-existing Resident desktop action/sequence fixtures).",
        "unmodeled": "Remaining deterministic gaps: HTML form parser (`Forms` state machine), HTML/text extraction and DOM snapshot shaping, computer snapshot/apps tree formatting, JXA argument construction. Runtime/IO boundaries: OS accessibility/TCC permissions, agent-desktop subprocess execution/JSON envelopes, AppleScript/JXA execution, Playwright/Chrome process control, DNS/HTTP/SSRF networking, waiting/ref/screenshot/voice surfaces. Policy model covers desktop review and irreversible-send confirmation; repo + notch tests cover execution.",
    },
    {
        "id": "jobs-cron-scripts",
        "area": "Jobs: interval/cron/heartbeat validation, cron field/date matching, administrator allowlisted script eligibility, shell jobs limits, background join bounds",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/core/cron.py",
            "machina/core/job_scripts.py",
            "machina/core/background_tasks.py",
            "machina/core/shell_jobs.py",
            "machina/core/windows_job.py",
            "machina/core/child_process.py",
            "machina/gateway/features/jobs.py",
            "machina/api/routes/jobs.py",
        ],
        "tests": [
            "tests/test_shell_jobs.py",
            "tests/test_background_tasks.py",
            "tests/test_plan.py",
            "tests/test_session_cancel_route.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Jobs.lean"],
        "evidence": "Jobs.lean: expandCronPartModel validation/bad rejection and value bounds, multi-part expansion conjunction/append bounds, cronDateMatches DOM/DOW AND-vs-OR truth table, search bound 2929, weekday modulo normalization, Gregorian leap-year/month-length/days-in-year bounds and weekday advance, script extension/path-part safety, dependency-path safety (absolute/dotdot/hidden), allowlist entry/dependency count/length bounds, script approval check conjunction, timeout/output/entry/deps constants, foreground timeout default/positive, outputCap minimum, admit cap <16, announce predicate, trimUpdates128 length/preserve, gateway job kind/script-path/interval/prompt/ownership guards. Fixtures jobs.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: environment/.env parsing semantics beyond helper predicates (python-dotenv quoted/export/multiline/interpolation parsing), URL normalization edge cases and provider config validation beyond modeled grammar/authority/IP predicates. Runtime/IO boundaries: real URL/DNS/socket/TLS/SSRF resolution, PostgreSQL schema/migrations/locks, keyring/KMS/Vault/AWS/file-crypto backends, filesystem mode/symlink/flock/TOCTOU behavior, subprocess OAuth login flows. Repo tests + fixtures cover these.",
    },
    {
        "id": "security-db",
        "area": "Security validation: provider names/URLs, env-key grammar/limits, Host authority/control chars/IP public policy, store fence constants (DB/crypto/fs unmodeled)",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/security/*.py",
            "machina/db",
            "machina/fsops.py",
            "machina/core/config.py",
        ],
        "tests": [
            "tests/test_secret_cache.py",
            "tests/test_provider_loopback.py",
            "tests/test_refactor_tools_fetch.py",
            "tests/test_db_env_validation.py",
            "tests/test_db_lifecycle.py",
            "tests/test_db_lifecycle_credentials.py",
            "tests/test_db_provision.py",
            "tests/test_db_schema_audit_fixes.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Security.lean"],
        "evidence": "Security.lean: providerNameOkCodes grammar/first-lower/rest bounds, reserved-name rejection, validateName model, loopback host set, baseUrlAllowed conditions/plaintext opt-in, envKeyCodesOk bounds/uppercase-first, env byte/line limits, hostAuthority IPv6/default-port elision, URL control-code rejection, IPv4/IP model policy, fetch/store fence constants; plus redaction fail-closed model in Memory.lean. Fixtures security.* cross-checked.",
        "unmodeled": "Real URL/DNS/socket/TLS/SSRF resolution, PostgreSQL schema/migrations/locks, keyring/KMS/Vault/AWS/file-crypto backends, filesystem mode/symlink/flock/TOCTOU behavior, subprocess OAuth login flows, environment/.env parsing semantics beyond helper predicates. Repo tests + fixtures cover these.",
    },
    {
        "id": "config-install-host",
        "area": "Configuration precedence, install/setup wizard, update/uninstall, doctor/status, remote host (tmux/ttyd/SSH) and machina web loopback hosting",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core/config.py",
            "machina/host_setup.py",
            "machina/host.py",
            "machina/update.py",
            "machina/cli/setup_wizard.py",
            "machina/cli/setup_providers.py",
            "machina/cli/setup_ui.py",
            "machina/cli/host.py",
            "machina/cli/maintenance.py",
            "machina/cli/web.py",
        ],
        "tests": [
            "tests/test_config_home.py",
            "tests/test_cli_doctor.py",
            "tests/test_cli_host.py",
            "tests/test_entrypoint.py",
            "tests/test_environment_invocation.py",
            "tests/test_installer_contract.py",
            "tests/test_install_ps1.py",
            "tests/test_host_setup.py",
            "tests/test_setup_wizard.py",
            "tests/test_web_hosting.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/RuntimeSupport.lean",
            "verification/lean/MachinaVerification/PlatformRules.lean",
        ],
        "evidence": "RuntimeSupport.lean: enum normalization membership/rejection, integer range bounds low/high, policy-rule action/resource/effect/count bounds, config byte caps and limits, boolean/float coercion fixtures; PlatformRules.lean policy-rule selection/effect aggregation. Fixtures runtime.config.* and platform.rules.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: config YAML/.env/env precedence and file loading, full enum/int/float bound tables and provider-specific coercion beyond modeled predicates, setup-wizard option derivation. Runtime/IO boundaries: credential backend resolution, installer/network/OS package probing, process supervision, update checksum/rollback, remote host tunnels, CLI wiring. Repo tests + fixtures cover these.",
    },
    {
        "id": "observability",
        "area": "Observability: metrics, diagnostics/failure records, debug logs, audit events, optimized cache/semantic cache/shadow policy",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/observability/*.py",
            "machina/core/metrics.py",
            "machina/core/optimization",
            "machina/bench",
        ],
        "tests": [
            "tests/test_debug_logs.py",
            "tests/test_audit_cli.py",
            "tests/test_cache_status.py",
            "tests/test_bench_ledger.py",
            "tests/test_usage_exact_cache.py",
        ],
        "lean": ["verification/lean/MachinaVerification/RuntimeSupport.lean"],
        "evidence": "RuntimeSupport.lean: trace span/ledger/reservation/turn retention constants, field/container/log/audit-spill bounds, bounded-retention length/subset/short theorems, field truncation-with-marker budget arithmetic (`length ≤ limit + marker`), protocol legacy names. Fixtures runtime.observability.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: instrumentation recursive container/dict/list sanitization and body-key digest details, trace span/reservation lifecycle/eviction details, audit spill rotation logic, diagnostics flood timestamp suppression, semantic-cache similarity/optimization policy thresholds, OTLP event projection, benchmark ledger. Runtime/IO boundaries: metrics/DB/log/audit persistence, ContextVars, filesystem/log sinks, OTLP network transport. Repo tests + fixtures cover these.",
    },
    {
        "id": "skills-research-misc",
        "area": "Skills catalog/staging/marketplace/curator, research/repomap, workspace learn_directory, soulspec/protocol utilities",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/skills",
            "machina/research",
            "machina/repomap",
            "machina/soulspec",
            "machina/protocol",
            "machina/core/openspec_workflow.md",
            "machina/tools/skills.py",
            "machina/tools/repo.py",
            "machina/tools/repomap.py",
            "machina/gateway/features/skills.py",
            "machina/gateway/features/marketplace.py",
        ],
        "tests": [
            "tests/test_bundled_agent_integrity.py",
            "tests/test_bundled_skill_checkout.py",
            "tests/test_skill_catalog.py",
            "tests/test_connector_catalog.py",
            "tests/test_family_export.py",
            "tests/test_cli_parity.py",
        ],
        "lean": ["verification/lean/MachinaVerification/RuntimeSupport.lean"],
        "evidence": "RuntimeSupport.lean: skill-name grammar properties/rejections, trigger count/length bounds, metadata schema/section/dependency/extension/diagnostic constants, closed stage vocabulary membership, slug character lowering/replacement + allowed-char theorem, stage source normalization, constraint dedupe/cap, revision clamp, diagnostic/omitted caps; protocol legacy-event aliases. Fixtures runtime.skills.* and runtime.planned.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: skill metadata JSON parsing/diagnostics, injection regex scanning, trigger/index/ranking heuristics, staged repo digest install/atomic activation, research/repomap heuristics, soulspec/protocol utilities. Runtime/IO boundaries: marketplace network, filesystem operations, bundled asset inventories, DB/config. Repo tests + fixtures cover these.",
    },
    {
        "id": "builtin-tools-files-terminal-web",
        "area": "Built-in tool implementations: files/repo, terminal/compute/sandbox, web/browser/opencli/form, file edits and repo staging",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/tools/file.py",
            "machina/tools/terminal.py",
            "machina/tools/compute.py",
            "machina/tools/sandbox.py",
            "machina/tools/browser.py",
            "machina/tools/web_browse.py",
            "machina/tools/web_crawl.py",
            "machina/tools/web_form.py",
            "machina/tools/web_research.py",
            "machina/tools/opencli.py",
            "machina/tools/private_browser.py",
            "machina/tools/design_extract.py",
            "machina/tools/design_rules.py",
        ],
        "tests": [
            "tests/test_edit_file.py",
            "tests/test_compute_tool.py",
            "tests/test_terminal_auto_shell.py",
            "tests/test_terminal_network_guard.py",
            "tests/test_terminal_snapshots.py",
            "tests/test_web_backends.py",
            "tests/test_web_browse.py",
            "tests/test_web_extract_validation.py",
            "tests/test_web_form.py",
            "tests/test_web_search_fallback.py",
            "tests/test_web_tool_limits.py",
            "tests/test_refactor_tools_web.py",
            "tests/test_opencli.py",
            "tests/test_private_browser.py",
            "tests/test_browser_verify.py",
            "tests/test_web_verify_snapshot.py",
            "tests/test_agency_browser_fallback.py",
        ],
        "lean": ["verification/lean/MachinaVerification/BuiltinTools.lean"],
        "evidence": "BuiltinTools.lean: private-part/private-file policy with env-prefix exception and append closure; read/edit/scan/page byte bounds; symlink/regular/hard-link write checks; command allowlist, blocked-arg policy, localhost URL allowance and external-network decision; compute language parsing/executable selection/shell payload, timeout bound, broker snapshot exact-match; sandbox class/isolation/runtime mapping; crawl bounded-int predicate and constants. Fixtures builtin.* cross-checked; Desktop.lean covers browser/opencli/form/design kernels.",
        "unmodeled": "Remaining deterministic gaps: edit/search matching heuristics and repr handling, HTML/text extraction/crawl link filtering and robots rules, shell/network command regex classifiers beyond modeled predicates, path resolution/glob scanning/result formatting. Runtime/IO boundaries: filesystem syscalls/fd-anchored reads/writes/symlink-hardlink TOCTOU, subprocess/process-group execution, container/WASM runtime, DNS/SSRF/network/browser automation, form submission network. Authorization is decided by the modeled policy kernel; repo tests cover execution.",
    },
    {
        "id": "platform-contract-config",
        "area": "Platform contract operation-name resolution plus config validation helpers: secret placeholder classification, reasoning-effort vocabulary, boolean string coercion",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/platform/contract.py",
            "machina/protocol/__init__.py",
            "machina/protocol/cloudevents.py",
            "machina/core/config.py",
        ],
        "tests": [
            "tests/test_platform_contract.py",
            "tests/test_contracts.py",
            "tests/test_config_home.py",
            "tests/test_keybindings_config.py",
        ],
        "lean": ["verification/lean/MachinaVerification/Protocol.lean"],
        "evidence": "Protocol.lean: coreOperationPairs_length and resolveOperationModel known/identity/unknown-passthrough, coreOperationPairs_targets_nonempty, isConfiguredSecretModel empty/placeholder/non-placeholder, normalizeReasoningEffort unset/valid/invalid, parseBoolString true/false/unknown. Fixtures protocol.contract.*, protocol.config.secret_*, protocol.config.effort.*, protocol.config.bool_* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: protocol event schema validation/field-type checks and full config enum/int/float validation tables/provider-specific coercion beyond modeled operations/questions/effort/boolean/policy predicates. Runtime/IO boundaries: YAML/dotenv/env file precedence and persistence, secret resolution/redaction engine, installer/update/host/remote-tunnel behavior, SSE transport. Repo tests + fixtures cover these.",
    },
    {
        "id": "questions-ask-user",
        "area": "Structured questions: ask_user option cleanup/question bounds, durable question broker, resident question answering authorization",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": ["machina/core/questions.py", "machina/tools/questions.py"],
        "tests": [
            "tests/test_questions.py",
            "tests/test_resident_replies.py",
        ],
        "lean": [
            "verification/lean/MachinaVerification/Protocol.lean",
            "verification/lean/MachinaVerification/QuestionBroker.lean",
            "verification/lean/MachinaVerification/Auth.lean",
        ],
        "evidence": "Protocol.lean: questionTextValid_bounds, cleanOptionLabelsModel_length_le, optionsAcceptedModel_bounds, pendingForOwnerModel_props, canAnswerModel_props, answerAcceptedModel_props/rejects_other_label; Auth.lean notch-only question ownership predicate; QuestionBroker.lean: bind/unbind lookup replacement/removal, session pending cancellation membership, unbind no-pending theorem, askAdmissionModel accepted-iff/precedence, answerAcceptedModel conditions/rejections/done/cancel-blank bypass, markAnswered rejects second answer, question/answer/label/description caps, skip-text substitution, constants. Fixtures protocol.questions.* + questions.broker.* cross-checked.",
        "unmodeled": "Async future waiting/timeout/cancellation mechanics, ContextVar wait hooks, gateway event emission/transport, resident DB ownership queries/turn interruption-resume, listener exceptions, tool wrapper integration. Unicode whitespace/casefold normalization and ellipsis formatting details are conformance-tested rather than separately modeled. Repo tests + fixtures cover these runtime/conformance pieces.",
    },
    {
        "id": "core-runtime-support",
        "area": "Core runtime support modules: session/storage/model-step/prompt/serialization/tool-view helpers, orchestration helpers, controller triage/wiring, package glue and auxiliary runtime modules",
        "status": "MODEL_CHECKED+CONFORMANCE",
        "sources": [
            "machina/core",
            "machina/controller",
            "machina/__init__.py",
            "machina/services.py",
            "machina/project_config.py",
            "machina/ui_launcher.py",
            "machina/browser_setup.py",
            "machina/api/__init__.py",
            "machina/api/__main__.py",
            "machina/api/routes/__init__.py",
            "machina/gateway/__init__.py",
            "machina/gateway/__main__.py",
            "machina/memory/__init__.py",
            "machina/memory/embeddings.py",
            "machina/memory/harness_guard.py",
            "machina/memory/policy.py",
            "machina/memory/rl.py",
            "machina/memory/rsi_economy.py",
            "machina/memory/scorer.py",
            "machina/permissions/__init__.py",
            "machina/plan/__init__.py",
            "machina/plan/publish.py",
            "machina/resident/__init__.py",
            "machina/resident/setup.py",
            "machina/resident/worker_updates.py",
            "machina/tools/__init__.py",
            "machina/tools/context_recall.py",
            "machina/tools/harness_config.py",
            "machina/tools/plugins.py",
            "machina/tools/routing.py",
            "machina/tools/rsi_propose.py",
            "machina/tools/session_recall.py",
        ],
        "tests": [
            "tests/test_core_helper_extractions.py",
            "tests/test_entrypoint.py",
            "tests/test_streaming_claim_cleanup.py",
            "tests/test_session_route_hooks.py",
            "tests/test_cli_api.py",
            "tests/test_deliverable_discipline.py",
            "tests/test_steering.py",
            "tests/test_task_run.py",
            "tests/test_plan_publish.py",
        ],
        "lean": ["verification/lean/MachinaVerification/CoreSupport.lean"],
        "evidence": "CoreSupport.lean: stagnation round/trailing-K decision; cache-hit/source coherence correction; context-token fallback accounting; session-create validation precedence/initial-state presence; deliverable cap/basename/satisfied-unmet equivalence/scratch vocabulary; retention gate/preserved types; prompt preview limits, exempt append cap, page-refusal bound, upstream-truncation table; stagnation tool/result-key vocabularies; triage resolution; complexity cap/level partition; normalized-query token filter bound; embedding-token parsing bound. Fixtures core.* cross-checked.",
        "unmodeled": "Remaining deterministic gaps: tiktoken counting/chunk-cache behavior, regex intent/complexity/preselect classifiers, prompt assembly/rendering/truncation order, float/msgpack serialization formatting, controller wiring trace state, memory scorer/embedding/rl/economy helpers, plan publication, resident setup/worker updates, package glue. Runtime/IO boundaries: DB/model/provider IO, streaming, filesystem/artifact storage, ContextVar trace hooks, process/env effects. Repo tests + fixtures cover these.",
    },
    {
        "id": "work-receipts",
        "area": "Work Receipts v0.1: durable per-turn capture, canonical JSON, ed25519 local signing, deterministic verifier, policy gate, standards exporters, external-harness wrapping, GitHub PR gate, CLI/gateway/MCP/TUI surfaces",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/receipts",
            "machina/db/work_receipts_schema.sql",
            "machina/cli/receipt.py",
            "machina/gateway/features/receipts.py",
            "machina/mcp_server/__init__.py",
            "machina/core/turn_lifecycle.py",
            "machina/permissions/broker.py",
            "machina/core/tool_results.py",
            "spec/work-receipt-v0.1",
            ".github/actions/machina-receipts-gate",
            "integrations/agent-plugin",
        ],
        "tests": [
            "tests/test_work_receipts_core.py",
            "tests/test_work_receipts_db.py",
            "tests/test_work_receipts_fraud.py",
            "ui/test/receipts.test.ts",
        ],
        "lean": ["verification/lean/MachinaVerification/WorkReceipts.lean"],
        "evidence": "WorkReceipts.lean: provenanceHonest_runtime_bound_capture, provenanceHonest_observed_not_runtime, provenanceHonest_reexecuted_false, wrapProvenance_not_runtimeBound/observed/self, effectiveProvenance_reexecuted/not_reexecuted, provenanceAllowed_iff; hashesMatch_sound/empty, mem_coverageGaps, coverageGaps_sound/nil_iff, diffBindingOk hash/hashes/no_gap/after_hash theorems; approvalValidFor digest/not_self_approved/not_expired/scope/consumed/claim_once/expiry_order, findApproval_mem, approvalBindingOk_found, noReplayPair_rejects_replay/distinct, grantOk_revoked/scope, artifactBindingOk_sound; checkValid passed/on_final/no_tamper, checkStale_rejected, testEdit forbid/approved/non_test/unapproved; disclosureConsistent limits, false_complete_rejected, complete_with_omission_rejected; policyGatePass provenance/required/unsandboxed/cost/models/components/approvals/base_branch, baseBranchPolicyOk ref/not-ancestor/wrong-ref. Fixtures workreceipt.* and MachinaTests cross-checks; 24-task seeded fraud corpus proves 0 false greens over stale diff, test edits, approval mismatches/replays, unreceipted files, artifact mismatches, forged signatures, malformed bundles.",
        "unmodeled": "PostgreSQL rows/migrations/advisory behavior, SHA-256/file hashing and symlink/path resolution syscalls, Ed25519/Sigstore cryptography, git and GitHub CLI subprocesses, clean-copy re-execution and OS network isolation, TUI rendering/controller wiring, MCP stdio transport, and exact JSON schema validation. These runtime/IO boundaries are covered by pytest/DB/CLI/UI tests and the fraud benchmark, not by Lean.",
    },
    {
        "id": "hosted-web-client",
        "area": "Hosted browser client (TypeScript/Vite): responsive desktop/mobile DOM app, SSE reconnect, multi-session cache, steering/cancel, inline approvals, inspector, settings, themes, PWA shell",
        "status": "CONFORMANCE",
        "sources": [
            "web/src",
            "web/index.html",
            "web/public",
            "web/package.json",
            "web/test",
            "machina/web/__init__.py",
        ],
        "tests": [
            "web/test/api.test.ts",
            "web/test/store.test.ts",
            "web/test/markdown.test.ts",
            "web/test/app.test.ts",
            "tests/test_web_hosting.py",
        ],
        "lean": [],
        "evidence": "Vitest suites cover SSE parser/reconnect/429, turn-event reduction/dedupe, safe markdown, DOM pairing/session switching/drafts/stream cap/steering/cancel/approvals/modes/settings/401 + compact drawer/inspector accessibility; production assets built by Vite into machina/web/static and exercised in headless Chrome (desktop + 390px mobile, light/dark).",
        "unmodeled": "Full visual/browser rendering semantics, real network latency, OS-specific keyboards/screen readers, Docker/wasm backends. Conformance only; not a Lean model.",
    },
    {
        "id": "ui-typescript",
        "area": "Terminal UI (TypeScript): 136 source files, 30 feature modules, design/themes, editor/LSP, approvals, gateway JSON-RPC client, 114 test files",
        "status": "CONFORMANCE",
        "sources": ["ui/src", "ui/package.json", "ui/test"],
        "tests": [
            "ui/test/plan-command.test.ts",
            "ui/test/features.test.ts",
            "ui/test/auth.test.ts",
            "ui/test/approval.test.ts",
            "ui/test/usage-page.test.ts",
            "ui/test/workspace-app-integration.test.ts",
            "ui/test/gateway-start.test.ts",
            "ui/test/protocol-parity.test.ts",
            "ui/test/theme-blocks.test.ts",
            "ui/test/keyboard-controller.test.ts",
        ],
        "lean": [],
        "evidence": "Feature surface inventory (30 files) and raw test list in JSON/appendix; targeted node --test subset run by verification/run_verification.sh.",
        "unmodeled": "All TypeScript UI runtime/rendering/terminal interaction semantics; conformance via node --test UI suite, not Lean.",
    },
    {
        "id": "notch-swift",
        "area": "macOS notch app (Swift): 34 source files, SwiftUI/AppKit panels, approval cards, voice/shortcuts, desktop outbox/screen requests, 8 native check tests",
        "status": "CONFORMANCE",
        "sources": [
            "notch/Sources/MachinaNotch",
            "notch/Tests",
            "notch/test-native.sh",
            "notch/Package.swift",
        ],
        "tests": [
            "notch/test-native.sh",
            "notch/Tests/ActivityNoticesCheck.swift",
            "notch/Tests/DesktopYieldCoverageCheck.swift",
            "notch/Tests/IslandCadenceCheck.swift",
            "notch/Tests/MakiOperatorFixCheck.swift",
            "notch/Tests/NotchPolishCheck.swift",
            "notch/Tests/ResidentOutboxCheck.swift",
            "notch/Tests/ScreenRequestCheck.swift",
            "notch/Tests/VoiceShortcutBindingCheck.swift",
            "tests/test_notch_gateway_transport.py",
            "tests/test_notch_bundle.py",
            "tests/test_notch_signing.py",
            "tests/test_notch_desktop_permissions.py",
            "tests/test_notch_activity_notices.py",
            "tests/test_notch_personal_artifact.py",
            "tests/test_notch_screen_request.py",
            "tests/test_notch_setup.py",
        ],
        "lean": [],
        "evidence": "Native check executable built/run by notch/test-native.sh in verification/run_verification.sh; Swift sources listed in appendix/JSON.",
        "unmodeled": "All Swift/AppKit/SwiftUI/OS TCC/audio/voice semantics; conformance only.",
    },
    {
        "id": "context-os",
        "area": "Context OS: portable standalone context engine (reversible receipts/ledger/checkpoint compression, adaptive mode + L1/L2 tiers, exact artifact recovery/search/read, context_search/read, provenance memory digest/remember/recall, scoped SQLite store, stateless MCP 2026-07-28 dual-era stdio + loopback Streamable HTTP, Agent Plugins 1.0/1.1 package, CLI, evals)",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/context_os/__init__.py",
            "machina/context_os/constants.py",
            "machina/context_os/redact.py",
            "machina/context_os/engine.py",
            "machina/context_os/config.py",
            "machina/context_os/validation.py",
            "machina/context_os/store.py",
            "machina/context_os/tools.py",
            "machina/context_os/protocol.py",
            "machina/context_os/http_server.py",
            "machina/context_os/server.py",
            "machina/context_os/plugin_package.py",
            "machina/context_os/eval.py",
            "machina/context_os/agent_plugins/v1_1_0",
            "machina/context_os/agent_plugins/v1_0_0",
            "machina/cli/context_os.py",
            "tools/eval_context_os.py",
        ],
        "tests": [
            "tests/test_context_os_engine.py",
            "tests/test_context_os_store.py",
            "tests/test_context_os_mcp.py",
            "tests/test_context_os_http.py",
            "tests/test_context_os_cli.py",
            "tests/test_context_os_plugin_e2e.py",
            "tests/test_context_os_eval.py",
        ],
        "lean": ["verification/lean/MachinaVerification/ContextOS.lean"],
        "evidence": "decompress_compress_exact, exact_recovery_independent_of_view, page_full_roundtrip, page_never_exceeds_limit, adaptive_invalid_falls_back, receipts_mode_never_falls_back, tool_names_count, budget_constants, valid_budget_bounds, packLines_length_le/cost_le/cost_eq_kept/subset/pointers_preserved/omission_accounting/zero_omission_iff/all_fit, omitted_zero_means_complete, digest_selected_le_unique/omission_accounting/budget_bound, checkpoint_valid_fields, latest_instruction_wins, decideToken_allow_project/session, authorize_cross_project_denied, authorize_pinned_session_denied, authorize_no_cross_project/no_cross_session, cursor_valid_fields, cursor_invalidated_after_write, cursor_wrong_scope_invalid/wrong_op_invalid, offset_valid_bounds, pageEnd_le_total/ge_offset/within_limit/progress, meta_missing_capabilities_rejected, meta_unsupported_version_rejected, meta_supported_version_ok, meta_ok_requires_capabilities, context_os_no_tasks_capability, recover_preserves_committed, recover_clears_pending, recover_idempotent, compatible_schema_stays_compatible, stage_crash_no_partial_rows, commit_then_crash_durable, recover_after_commit_preserves_batch, staged_rows_not_visible_until_commit, double_commit_idempotent; fixtures context_os.* cross-checked.",
        "unmodeled": "SQLite/WAL runtime transactions, filesystem permission checks, SHA-256/base64/canonical JSON encoding, regex redaction and Unicode/whitespace transforms, Python JSON Schema validation plumbing, HTTP/stdio transport I/O, Origin/bearer/rate-limit checks, timeout/cancellation thread scheduling, subprocess plugin client behavior, Agent Skills YAML parsing details; covered by repo tests, plugin fixture clients, evals, and fixture golden.",
        "id": "control-plane-governance",
        "area": "Governed control plane: worktree-isolated delegation + ship flow, live ACP client orchestration, event triggers + lifecycle hooks, durable detached mobile turns + Web Push + PWA, team identity/ACL, and the TUI Activity Fleet panel",
        "status": "PROVEN_MODEL+CONFORMANCE",
        "sources": [
            "machina/control_plane",
            "machina/acp_client.py",
            "machina/db/control_plane_schema.sql",
            "machina/api/routes/triggers.py",
            "machina/api/routes/push.py",
            "machina/api/routes/pwa.py",
            "machina/api/routes/team.py",
            "machina/api/team_guard.py",
            "machina/pwa.py",
            "machina/mobile_pwa",
            "machina/gateway/context.py",
            "machina/gateway/features/control_plane.py",
            "machina/cli/fleet.py",
            "machina/cli/team.py",
            "ui/src/fleet.ts",
            "ui/src/app/fleet.ts",
            "ui/src/features/fleet.ts",
        ],
        "tests": [
            "tests/test_worktrees_ship.py",
            "tests/test_event_triggers_hooks.py",
            "tests/test_acp_client.py",
            "tests/test_durable_mobile_push.py",
            "tests/test_team_identity.py",
            "tests/test_fleet_rpc.py",
            "tests/test_remote_mobile.py",
            "tests/test_device_pairing.py",
            "tests/test_restart_recovery.py",
            "tests/test_cli_command_set.py",
            "tests/test_platform_contract.py",
            "ui/test/fleet.test.ts",
        ],
        "lean": [
            "verification/lean/MachinaVerification/ControlPlane.lean",
            "verification/lean/MachinaVerification/Protocol.lean",
            "verification/lean/MachinaVerification/Auth.lean",
        ],
        "evidence": "ControlPlane.lean: clampMaxActiveModel_bounds (1..64 clamp), boundsDecisionModel_allow_iff/rejects_at_limit/rejects_low_disk, cleanupDecisionModel_removed_noop/creating_remove/dirty_retained/ahead_retained/clean_removed/force_remove/retained_noop; executeGateModel_true_requires_confirm/requires_confirm/rejects_stale; trigger_constants, decideIngestModel_secret_precedence/signature_precedence/duplicate_precedence/rate_precedence/approval_pause, canTransitionModel_reflexive/pending_not_running/pending_approved; roleAllowsModel_monotone (cumulative role permissions by rank), maxAccessModel_comm/rank/manage_left/manage_right, effectiveSessionAccessModel_owner/monotone_acl, canAssignRoleModel_admin_not_owner, canRemoveMemberModel_last_owner, canChangeRoleModel_self_false/promote_owner_false/last_owner_demote_false/admin_bounded, transferRolesModel_self_none/non_owner_none/result (actor=admin,target=owner), canGrantAccessModel_requires_manage/write_denied/none_denied, invitationUsableModel_accepted_false/usable; canClaimRowModel_queued/running_self_false/terminal_false, recoveryActionModel_queued/running_self_noop/running_stale_marks/running_live_noop/marks_implies_not_self/idempotent_after_mark/terminal_noop, canCancelStatusModel_terminal_false, rowStatusForTerminalReasonModel_completed/cancelled/restart/failed, duplicateSubmitModel_requires_key; notificationActionModel_duplicate_wins/deliver_conditions, failureActionModel_ok/gone_delete/permanent_4xx_disable/threshold_disable, push_constants. Protocol.lean coreOperationPairs grew to 37 (acp/fleet/ship/team/trigger/worktree operations); Auth.lean mobileScopes includes push. Fixtures control_plane.* (worktrees/ship/triggers/team/durable/push) are cross-checked against the models.",
        "unmodeled": "PostgreSQL schema/transactions/row locks/FOR UPDATE claims and advisory ownership, filesystem/git/gh subprocess execution and symlink/TOCTOU races, process-group kill/teardown timing, SHA-256/HMAC and RFC 8291 aes128gcm/VAPID ES256 cryptography (real functions checked by repo tests; pure decisions modeled), ACP SDK stdio JSON-RPC transport, stream queue concurrency/timeouts, FastAPI/Starlette/SSE/RPC routing and auth wiring, OIDC token exchange, Web Push network/TLS delivery, PWA service-worker/browser install behavior, TUI rendering/pi-tui input/mouse layout, CLI Typer presentation, and trigger secret environment rotation reads. Repo tests (worktrees/ship, triggers/hooks, ACP client fixture, durable mobile + push + PWA, team identity ACL/IDOR, fleet RPC with real fixture agent/worktree/ship, UI Fleet panel) cover these runtime paths.",
    },
]


def parse_gateway_methods() -> dict[str, list[str]]:
    src = (ROOT / "machina/gateway/features/__init__.py").read_text(encoding="utf-8")
    m = re.search(r"METHODS:\s*dict\[str,\s*Handler\]\s*=\s*\{(.*?)\n\}", src, re.S)
    if not m:
        raise SystemExit("could not parse gateway METHODS")
    ops = re.findall(r'"([^"]+)":', m.group(1))
    grouped: dict[str, list[str]] = defaultdict(list)
    for op in ops:
        grouped[op.split(".", 1)[0]].append(op)
    return {k: sorted(v) for k, v in sorted(grouped.items())}


def parse_rest_routes() -> dict[str, list[str]]:
    routes: dict[str, list[str]] = {}
    for path in sorted((ROOT / "machina/api/routes").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        found = re.findall(
            r'@(router|hosted_router)\.(get|post|put|delete|patch)\(\s*"([^"]+)"', text
        )
        if found:
            routes[str(path.relative_to(ROOT))] = [
                f"{method.upper()} {(('/api/v1/mobile' + route) if owner == 'hosted_router' else route)}"
                for owner, method, route in found
            ]
    app_text = (ROOT / "machina/api/app.py").read_text(encoding="utf-8")
    extra = re.findall(r'@app\.(get|post|put|delete|patch)\(\s*"([^"]+)"', app_text)
    if extra:
        routes["machina/api/app.py"] = [f"{method.upper()} {route}" for method, route in extra]
    return routes


def parse_cli_surface() -> dict[str, list[str]]:
    tree = ast.parse((ROOT / "tests/test_cli_command_set.py").read_text(encoding="utf-8"))
    out: dict[str, list[str]] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            name = node.targets[0].id
            if name in ("COMMANDS", "GROUPS"):
                out[name] = [elt.value for elt in node.value.elts]  # type: ignore[attr-defined]
    return out


def scan_lean() -> dict:
    base = ROOT / "verification/lean/MachinaVerification"
    modules: dict[str, dict] = {}
    for path in sorted(base.glob("*.lean")):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        theorems = []
        defs = []
        guard_count = 0
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("theorem "):
                theorems.append(stripped.split()[1].split(":")[0].split("(")[0].strip())
            elif stripped.startswith("private theorem "):
                theorems.append(stripped.split()[2].split(":")[0].split("(")[0].strip())
            elif stripped.startswith("def "):
                defs.append(stripped.split()[1].split(":")[0].split("(")[0].strip())
            elif stripped.startswith("private def "):
                defs.append(stripped.split()[2].split(":")[0].split("(")[0].strip())
            elif stripped.startswith("#guard"):
                guard_count += 1
        modules[str(path.relative_to(ROOT))] = {
            "theorems": theorems,
            "defs": defs,
            "guard_count": guard_count,
            "theorem_count": len(theorems),
            "line_count": len(text.splitlines()),
        }
    return modules


def main() -> None:
    python_files = sorted(
        str(p.relative_to(ROOT))
        for p in (ROOT / "machina").rglob("*.py")
        if "__pycache__" not in p.parts
    )
    ts_src = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "ui/src").rglob("*.ts"))
    ts_tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "ui/test").rglob("*.test.ts"))
    swift_src = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "notch/Sources").rglob("*.swift"))
    swift_tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "notch/Tests").rglob("*.swift"))
    py_tests = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "tests").glob("test_*.py"))
    gateway = parse_gateway_methods()
    rest_routes = parse_rest_routes()
    cli_surface = parse_cli_surface()
    lean_scan = scan_lean()

    packagedirs: dict[str, int] = {}
    base_m = ROOT / "machina"
    for d in sorted(
        [p for p in base_m.iterdir() if p.is_dir() and p.name != "__pycache__"],
        key=lambda p: p.name,
    ):
        count = len([x for x in d.rglob("*.py") if "__pycache__" not in x.parts])
        packagedirs[f"machina/{d.name}"] = count
    packagedirs["machina (top-level modules)"] = len([x for x in base_m.glob("*.py")])

    ui_features: dict[str, int] = {}
    for d in sorted([p for p in (ROOT / "ui/src").iterdir() if p.is_dir()], key=lambda p: p.name):
        ui_features[f"ui/src/{d.name}"] = len([x for x in d.rglob("*.ts")])
    ui_features_files = sorted(
        str(p.relative_to(ROOT)) for p in (ROOT / "ui/src/features").glob("*.ts")
    )

    rows_out = []
    theorem_total = 0
    for row in ROWS:
        sources_expanded = expand(row["sources"], "source", row["id"])
        tests_expanded = expand(row["tests"], "test", row["id"])
        for lpath in row.get("lean", []):
            if not (ROOT / lpath).exists():
                raise SystemExit(f"row {row['id']}: missing lean path {lpath}")
        if row["status"] not in STATUS_DEFS:
            raise SystemExit(f"row {row['id']}: unknown status {row['status']}")
        rows_out.append(
            {**row, "sources_expanded": sources_expanded, "tests_expanded": tests_expanded}
        )

    cited_sources = set()
    for r in rows_out:
        cited_sources.update(r["sources_expanded"])
    uncited_python = [p for p in python_files if p not in cited_sources]
    total_python = len(python_files)
    covered_python = total_python - len(uncited_python)

    theorem_total = sum(v["theorem_count"] for v in lean_scan.values())
    guard_total = sum(v["guard_count"] for v in lean_scan.values())

    summary = {
        "python_source_files": len(python_files),
        "python_source_files_cited_by_matrix_rows": covered_python,
        "python_test_files": len(py_tests),
        "typescript_source_files": len(ts_src),
        "typescript_test_files": len(ts_tests),
        "typescript_feature_files": len(ui_features_files),
        "swift_source_files": len(swift_src),
        "swift_test_checks": len(swift_tests),
        "gateway_methods": sum(len(v) for v in gateway.values()),
        "gateway_namespaces": len(gateway),
        "rest_routes": sum(len(v) for v in rest_routes.values()),
        "rest_route_modules": len(rest_routes),
        "cli_commands": len(cli_surface.get("COMMANDS", [])),
        "cli_groups": len(cli_surface.get("GROUPS", [])),
        "lean_modules": len(lean_scan),
        "lean_theorems": theorem_total,
        "lean_guards": guard_total,
        "matrix_rows": len(rows_out),
        "status_counts": dict(Counter(r["status"] for r in rows_out)),
    }

    data = {
        "generated_by": "verification/generate_feature_matrix.py",
        "status_definitions": STATUS_DEFS,
        "summary": summary,
        "rows": rows_out,
        "inventory": {
            "python_files": python_files,
            "python_files_uncited_by_rows": uncited_python,
            "python_package_dir_counts": packagedirs,
            "python_test_files": py_tests,
            "typescript_source_files": ts_src,
            "typescript_test_files": ts_tests,
            "typescript_features": ui_features_files,
            "typescript_src_dir_counts": ui_features,
            "swift_source_files": swift_src,
            "swift_test_files": swift_tests,
            "gateway_methods_by_namespace": gateway,
            "rest_routes_by_file": rest_routes,
            "cli_surface": cli_surface,
            "lean_modules": lean_scan,
        },
    }
    (OUT_DIR / "FEATURE_COVERAGE.json").write_text(
        json.dumps(data, indent=2) + "\n", encoding="utf-8"
    )

    md: list[str] = []
    md.append("# Machina verification coverage matrix\n")
    md.append(
        "This file and `FEATURE_COVERAGE.json` are generated by `verification/generate_feature_matrix.py` "
        "from the hand-curated subsystem rows plus live repository scans. Do not edit by hand; update the "
        "generator and re-run it.\n"
    )
    md.append("## Honesty boundary\n")
    md.append(
        "A literal formal proof of the complete system (Python/TypeScript/Swift/PostgreSQL/OS/network/LLM providers) "
        "is not claimed. This matrix separates three different kinds of evidence:\n\n"
        "1. **Formal universal theorems over pure Lean models** (`PROVEN_MODEL` / `PROVEN_MODEL+CONFORMANCE`): "
        "machine-checked by Lean's kernel for the deterministic kernels listed below. The models abstract OS/DB/time inputs "
        "explicitly; theorems say nothing about unmodeled runtime semantics.\n"
        "2. **Executable model checks** (`MODEL_CHECKED`): concrete `#guard` and `MachinaTests` examples against the models, "
        "plus conformance cross-checks against real exported Python behavior.\n"
        "3. **Conformance-tested only** (`CONFORMANCE` / `NOT_MODELED`): exercised by the repository's Python/UI/Swift test suites "
        "and `verification/conformance/export_fixtures.py`, which runs the real Python implementation in an isolated temp HOME "
        "from Lean via `IO.Process`. These are tests, not proofs.\n"
    )
    md.append("## Canonical counts (live scan)\n")
    md.append("| Entity | Count | Source |\n| --- | ---: | --- |\n")
    md.append(f"| Python source files | {summary['python_source_files']} | `machina/**/*.py` |\n")
    md.append(
        f"| Python files cited by matrix rows | {summary['python_source_files_cited_by_matrix_rows']} / {summary['python_source_files']} | JSON `inventory.python_files_uncited_by_rows` lists remainder |\n"
    )
    md.append(f"| Python test files | {summary['python_test_files']} | `tests/test_*.py` |\n")
    md.append(
        f"| TypeScript source files | {summary['typescript_source_files']} | `ui/src/**/*.ts` |\n"
    )
    md.append(
        f"| UI feature modules | {summary['typescript_feature_files']} | `ui/src/features/*.ts` |\n"
    )
    md.append(
        f"| TypeScript test files | {summary['typescript_test_files']} | `ui/test/*.test.ts` |\n"
    )
    md.append(
        f"| Swift source files | {summary['swift_source_files']} | `notch/Sources/MachinaNotch/*.swift` |\n"
    )
    md.append(f"| Swift check tests | {summary['swift_test_checks']} | `notch/Tests/*.swift` |\n")
    md.append(
        f"| Gateway RPC methods | {summary['gateway_methods']} | `machina/gateway/features/__init__.py` METHODS |\n"
    )
    md.append(f"| Gateway namespaces | {summary['gateway_namespaces']} | same |\n")
    md.append(
        f"| REST routes | {summary['rest_routes']} | `machina/api/routes/*.py`, `machina/api/app.py` |\n"
    )
    md.append(
        f"| CLI commands / groups | {summary['cli_commands']} / {summary['cli_groups']} | `tests/test_cli_command_set.py` |\n"
    )
    md.append(
        f"| Lean modules / theorems / #guards | {summary['lean_modules']} / {summary['lean_theorems']} / {summary['lean_guards']} | `verification/lean/` |\n"
    )
    md.append(f"| Matrix subsystem rows | {summary['matrix_rows']} | this file / JSON |\n\n")
    md.append(
        "Status counts: "
        + ", ".join(f"`{k}`={v}" for k, v in sorted(summary["status_counts"].items()))
        + ".\n"
    )

    md.append("## Coverage matrix\n")
    md.append("Status vocabulary:\n\n")
    for k, v in STATUS_DEFS.items():
        md.append(f"- **{k}** — {v}\n")
    md.append(
        "\n| ID | Subsystem / feature | Status | Sources | Repo tests | Lean evidence | What is proven / conformance-checked / unmodeled |\n"
    )
    md.append("| --- | --- | --- | --- | --- | --- | --- |\n")
    for r in rows_out:
        src_links = ", ".join(f"`{s}`" for s in r["sources_expanded"][:8])
        if len(r["sources_expanded"]) > 8:
            src_links += f" (+{len(r['sources_expanded']) - 8} more in JSON)"
        test_links = ", ".join(f"`{t}`" for t in r["tests_expanded"][:8])
        if len(r["tests_expanded"]) > 8:
            test_links += f" (+{len(r['tests_expanded']) - 8} more in JSON)"
        lean_links = ", ".join(f"`{p}`" for p in r.get("lean", [])) or "—"
        evidence = r["evidence"].replace("|", "\\|")
        unmodeled = r["unmodeled"].replace("|", "\\|")
        md.append(
            f"| `{r['id']}` | {r['area']} | **{r['status']}** | {src_links} | {test_links} | {lean_links} | "
            f"**Evidence:** {evidence} **Unmodeled/limits:** {unmodeled} |\n"
        )

    md.append("\n## Lean theorem inventory\n")
    md.append(
        "| Module | Defs | Theorems | #guards | Lines |\n| --- | ---: | ---: | ---: | ---: |\n"
    )
    for path, info in lean_scan.items():
        md.append(
            f"| `{path}` | {len(info['defs'])} | {info['theorem_count']} | {info['guard_count']} | {info['line_count']} |\n"
        )
    md.append(
        "\nFull theorem names per module are in `FEATURE_COVERAGE.json` under `inventory.lean_modules`.\n"
    )

    md.append("\n## Appendix A — Python package layout\n")
    md.append("| Package | .py files |\n| --- | ---: |\n")
    for pkg, n in packagedirs.items():
        md.append(f"| `{pkg}` | {n} |\n")
    md.append(
        "\nAll Python test filenames are recorded in `FEATURE_COVERAGE.json` (`inventory.python_test_files`).\n"
    )

    md.append("\n## Appendix B — Gateway RPC methods by namespace\n")
    md.append("| Namespace | Count | Methods |\n| --- | ---: | --- |\n")
    for ns, ops in gateway.items():
        md.append(f"| `{ns}` | {len(ops)} | {', '.join(f'`{o}`' for o in ops)} |\n")

    md.append("\n## Appendix C — REST routes by file\n")
    md.append("| Route module | Count | Routes |\n| --- | ---: | --- |\n")
    for path, routes in rest_routes.items():
        md.append(f"| `{path}` | {len(routes)} | {', '.join(f'`{r}`' for r in routes)} |\n")

    md.append("\n## Appendix D — CLI surface\n")
    md.append("Pinned by `tests/test_cli_command_set.py`.\n\n")
    md.append("Commands: " + ", ".join(f"`{c}`" for c in cli_surface.get("COMMANDS", [])) + ".\n\n")
    md.append("Groups: " + ", ".join(f"`{g}`" for g in cli_surface.get("GROUPS", [])) + ".\n")

    md.append("\n## Appendix E — TypeScript UI feature modules\n")
    md.append(", ".join(f"`{p}`" for p in ui_features_files) + ".\n\n")
    md.append(
        "UI src directory counts: "
        + ", ".join(f"`{k}`={v}" for k, v in ui_features.items())
        + ".\n"
    )
    md.append(f"All {len(ts_tests)} UI test filenames are recorded in `FEATURE_COVERAGE.json`.\n")

    md.append("\n## Appendix F — Swift notch sources and checks\n")
    md.append("Sources:\n\n" + ", ".join(f"`{p.split('/')[-1]}`" for p in swift_src) + ".\n\n")
    md.append(
        "Native checks:\n\n" + ", ".join(f"`{p.split('/')[-1]}`" for p in swift_tests) + ".\n"
    )

    md.append("\n## How to run\n")
    md.append(
        '```bash\n# Lean build + model tests + Python conformance exporter via IO.Process\nverification/run_verification.sh\n# or manually:\nexport PATH="$HOME/.elan/bin:$PATH"\n(cd verification/lean && lake build && lake exe MachinaTests --root ../..)\n# regenerate this matrix:\n.venv/bin/python verification/generate_feature_matrix.py\n```\n'
    )
    md.append(
        "Lean toolchain: `verification/lean/lean-toolchain` pins `leanprover/lean4:v4.37.1`; "
        "`verification/lean/lake-manifest.json` is checked in. No Mathlib dependency is required.\n"
    )
    (OUT_DIR / "FEATURE_COVERAGE.md").write_text("".join(md), encoding="utf-8")

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
