#!/usr/bin/env bash
# Deterministic verification gate for the Lean models, conformance bridge, and
# targeted Python/TypeScript/Swift conformance suites.
#
# Usage:
#   verification/run_verification.sh              # full gate
#   verification/run_verification.sh --lean-only  # Lean build + model tests + Python fixture bridge
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODE="${1:-all}"
cd "$ROOT"

if ! command -v lake >/dev/null 2>&1; then
  if [[ -x "$HOME/.elan/bin/lake" ]]; then
    export PATH="$HOME/.elan/bin:$PATH"
  else
    echo "error: lean/lake not found. Install elan (leanprover/lean4:v4.37.1) and retry." >&2
    exit 2
  fi
fi

PY="$ROOT/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python3)"
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/machina-verify.XXXXXX")"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

echo "==> Lean build (verification/lean)"
(cd "$ROOT/verification/lean" && lake build)

echo "==> Lean model tests + Python conformance exporter via IO.Process"
(cd "$ROOT/verification/lean" && lake exe MachinaTests --root "$ROOT")

if [[ "$MODE" == "--lean-only" ]]; then
  echo "Lean-only gate passed."
  exit 0
fi

echo "==> Python conformance / pure unit test subset (isolated HOME)"
HOME="$TMP/home" MACHINA_HOME="$TMP/home/.machina" "$PY" -m pytest -q \
  "$ROOT/tests/test_receipt_compaction.py" \
  "$ROOT/tests/test_compaction_task_brief.py" \
  "$ROOT/tests/test_memory_digest.py" \
  "$ROOT/tests/test_openspec.py" \
  "$ROOT/tests/test_plan.py" \
  "$ROOT/tests/test_token_budget.py" \
  "$ROOT/tests/test_playbooks.py" \
  "$ROOT/tests/test_self_model.py" \
  "$ROOT/tests/test_restart_recovery.py" \
  "$ROOT/tests/test_tool_projection.py" \
  "$ROOT/tests/test_capability_catalog.py" \
  "$ROOT/tests/test_evidence_projection.py" \
  "$ROOT/tests/test_request_projection_threading.py" \
  "$ROOT/tests/test_context_window_catalog.py" \
  "$ROOT/tests/test_resident_delegation_authority.py" \
  "$ROOT/tests/test_resident_private_policy.py" \
  "$ROOT/tests/test_resident_private_vault.py" \
  "$ROOT/tests/test_resident_private_cli.py" \
  "$ROOT/tests/test_resident_channel_transports.py" \
  "$ROOT/tests/test_resident_windows_portability.py" \
  "$ROOT/tests/test_line_pack.py" \
  "$ROOT/tests/test_platform_contract.py" \
  "$ROOT/tests/test_questions.py" \
  "$ROOT/tests/test_model_routing.py" \
  "$ROOT/tests/test_agent_routing.py" \
  "$ROOT/tests/test_playbooks.py" \
  "$ROOT/tests/test_task_descriptor.py" \
  "$ROOT/tests/test_tool_batch_adversarial.py" \
  "$ROOT/tests/test_tool_batch_phases.py" \
  "$ROOT/tests/test_chunking.py" \
  "$ROOT/tests/test_repair_gate.py" \
  "$ROOT/tests/test_repair_intent.py" \
  "$ROOT/tests/test_steering.py" \
  "$ROOT/tests/test_turn_state.py" \
  "$ROOT/tests/test_provider_failure_detail.py" \
  "$ROOT/tests/test_provider_loopback.py" \
  "$ROOT/tests/test_shell_jobs.py" \
  "$ROOT/tests/test_gateway_local_only.py" \
  "$ROOT/tests/test_connector_catalog.py" \
  "$ROOT/tests/test_connector_management.py" \
  "$ROOT/tests/test_connector_action_receipts.py" \
  "$ROOT/tests/test_oauth_resource_compatibility.py" \
  "$ROOT/tests/test_oauth_client_auth.py" \
  "$ROOT/tests/test_planned_operations.py" \
  "$ROOT/tests/test_skill_catalog.py" \
  "$ROOT/tests/test_skill_search_stopwords.py" \
  "$ROOT/tests/test_skill_metadata_reconcile.py" \
  "$ROOT/tests/test_changes_reviews.py" \
  "$ROOT/tests/test_workspace_git_review.py" \
  "$ROOT/tests/test_config_home.py" \
  "$ROOT/tests/test_interop_fast.py" \
  "$ROOT/tests/test_harness_jobs.py" \
  "$ROOT/tests/test_harness_communications.py" \
  "$ROOT/tests/test_harness_config.py" \
  "$ROOT/tests/test_harness_inventory.py" \
  "$ROOT/tests/test_harness_team.py" \
  "$ROOT/tests/test_core_helper_extractions.py" \
  "$ROOT/tests/test_deliverable_discipline.py" \
  "$ROOT/tests/test_web_form.py" \
  "$ROOT/tests/test_web_tool_limits.py" \
  "$ROOT/tests/test_terminal_network_guard.py" \
  "$ROOT/tests/test_compute_tool.py" \
  "$ROOT/tests/test_sandbox_backends.py" \
  "$ROOT/tests/test_mcp_session_parse.py" \
  "$ROOT/tests/test_a2a.py" \
  "$ROOT/tests/test_acp_bridge.py" \
  "$ROOT/tests/test_questions.py" \
  "$ROOT/tests/test_session_service.py" \
  "$ROOT/tests/test_opencli.py" \
  "$ROOT/tests/test_edit_file.py" \
  "$ROOT/tests/test_plugin_runtime.py" \
  "$ROOT/tests/test_platform_client.py" \
  "$ROOT/tests/test_contract_operations.py" \
  "$ROOT/tests/test_background_tasks.py" \
  "$ROOT/tests/test_cli_command_set.py" \
  "$ROOT/tests/test_approval_service_parity.py" \
  "$ROOT/tests/test_work_receipts_core.py" \
  "$ROOT/tests/test_work_receipts_fraud.py" \
  "$ROOT/tests/test_agents_md_standard.py" \
  "$ROOT/tests/test_project_instructions.py" \
  "$ROOT/tests/test_agent_plugins_apm.py" \
  "$ROOT/tests/test_agent_plugin_hooks.py" \
  "$ROOT/tests/test_mcp_stateless_protocol.py" \
  "$ROOT/tests/test_mcp_stateless_stdio.py" \
  "$ROOT/tests/test_claude_code_interop.py" \
  "$ROOT/tests/test_context_os_engine.py" \
  "$ROOT/tests/test_context_os_store.py" \
  "$ROOT/tests/test_context_os_mcp.py" \
  "$ROOT/tests/test_context_os_http.py" \
  "$ROOT/tests/test_context_os_cli.py" \
  "$ROOT/tests/test_context_os_plugin_e2e.py" \
  "$ROOT/tests/test_context_os_eval.py"

echo "==> Context OS deterministic evals"
"$PY" "$ROOT/tools/eval_context_os.py"

echo "==> TypeScript UI targeted tests"
if (cd "$ROOT/ui" && node --test --test-reporter=spec \
  test/plan-command.test.ts \
  test/features.test.ts \
  test/auth.test.ts \
  test/gateway-restart.test.ts \
  test/restart-reload.test.ts \
  test/protocol-parity.test.ts \
  test/receipts.test.ts \
  test/fleet.test.ts) >"$TMP/ui.log" 2>&1; then
  grep -E "^ℹ (tests|pass|fail)" "$TMP/ui.log" || true
else
  cat "$TMP/ui.log"
  exit 1
fi

echo "==> Swift notch native checks"
if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "skipping Swift native notch checks on non-macOS host (native-notch CI job covers Swift)"
elif "$ROOT/notch/test-native.sh" >"$TMP/swift.log" 2>&1; then
  echo "swift native checks passed"
else
  cat "$TMP/swift.log"
  exit 1
fi

echo "All verification gates passed."
