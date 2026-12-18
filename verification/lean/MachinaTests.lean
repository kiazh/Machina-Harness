import MachinaVerification

open MachinaVerification
open MachinaVerification.Conformance

structure Tally where
  passed : Nat := 0
  failed : Nat := 0

def check (st : IO.Ref Tally) (name : String) (cond : Bool) : IO Unit := do
  if cond then
    st.modify fun s => { s with passed := s.passed + 1 }
  else
    st.modify fun s => { s with failed := s.failed + 1 }
    IO.println s!"FAIL {name}"

def checkEq (st : IO.Ref Tally) (name actual expected : String) : IO Unit := do
  if actual == expected then
    st.modify fun s => { s with passed := s.passed + 1 }
  else
    st.modify fun s => { s with failed := s.failed + 1 }
    IO.println s!"FAIL {name}: expected {expected}, got {actual}"

def expectFixture (st : IO.Ref Tally) (fx : List (String × String))
    (key : String) (expected : String) : IO Unit := do
  let actual := (lookup fx key).getD "<missing>"
  checkEq st key actual expected

def expectFixtureTrue (st : IO.Ref Tally) (fx : List (String × String)) (key : String) : IO Unit :=
  expectFixture st fx key "true"

def expectFixtureBool (st : IO.Ref Tally) (fx : List (String × String))
    (key : String) (b : Bool) : IO Unit :=
  expectFixture st fx key (if b then "true" else "false")

def expectFixtureFalse (st : IO.Ref Tally) (fx : List (String × String))
    (key : String) : IO Unit :=
  expectFixture st fx key "false"

def findArg (args : List String) (flag : String) : Option String :=
  match args with
  | [] => none
  | a :: rest => if a == flag then rest.head? else findArg rest flag

def boolStr (b : Bool) : String := if b then "true" else "false"

def main (args : List String) : IO UInt32 := do
  let root := (findArg args "--root").getD "."
  let pythonOverride := findArg args "--python"
  let st ← IO.mkRef ({} : Tally)

  -- ── Pure formal-model executable checks ────────────────────────────────
  let preq : Policy.Request :=
    { operation := "file.read", tool := "read_file", workspaceRoot := ["ws"], targets := [["ws", "a.py"]], sessionId := "s1", agentId := "harness", digest := "d-read" }
  let pfull : Policy.Grant :=
    { mode := .full, capabilities := ["session"], grantDigest := "full-mode-session", sessionId := some "s1" }
  let preqFull : Policy.Request := { preq with mode := .full }
  let preqConfirm : Policy.Request :=
    { preqFull with operation := "tool.apple_mail_send", tool := "apple_mail_send" }
  let preqInsideWrite : Policy.Request :=
    { preq with operation := "file.write", targets := [["ws", "src", "a.py"]] }
  let preqOutsideWrite : Policy.Request :=
    { preq with operation := "file.write", targets := [["outside.txt"]] }
  let preqSensitive : Policy.Request :=
    { preq with targets := [["ws", ".env"]], derivedSensitive := ["credential_access"], digest := "d-env" }
  let pgrantSensitive : Policy.Grant :=
    { mode := .ask, capabilities := ["file.read", "credential_access"], grantDigest := "d-env", sessionId := some "s1" }

  check st "model.policy.full_grant_allowed" ((Policy.decide preqFull [pfull]).verdict == .allowed)
  check st "model.policy.full_no_grant_pending" ((Policy.decide preqFull []).verdict == .pending)
  check st "model.policy.confirm_always_pending" ((Policy.decide preqConfirm [pfull]).verdict == .pending)
  check st "model.policy.inside_write_allowed" ((Policy.decide preqInsideWrite []).verdict == .allowed)
  check st "model.policy.outside_write_pending" ((Policy.decide preqOutsideWrite []).verdict == .pending)
  check st "model.policy.sensitive_pending" ((Policy.decide preqSensitive []).verdict == .pending)
  check st "model.policy.sensitive_covered_allowed" ((Policy.decide preqSensitive [pgrantSensitive]).verdict == .allowed)
  check st "model.policy.grant_revoked_unusable" (Policy.usable { pfull with revoked := true } preqFull == false)
  check st "model.policy.grant_expired_unusable" (Policy.usable { pfull with expired := true } preqFull == false)
  check st "model.policy.grant_session_mismatch_unusable" (Policy.usable { pfull with sessionId := some "other" } preqFull == false)
  check st "model.policy.file_scope_backup_denied" (Policy.fileScopeAllows ["ws", "report.txt"] [["ws", "report.txt", "backup"]] == false)
  check st "model.policy.dir_scope_sibling_denied" (Policy.dirScopeAllows ["ws", "proj"] [["ws", "proj-other", "a"]] == false)
  check st "model.policy.desktop_unknown_review" (Policy.desktopReviewRequired .unknown preq [] == true)
  check st "model.policy.desktop_auto_requires_full_grant" (Policy.desktopReviewRequired .auto preqFull [pfull] == false)

  let apPending : Approvals.Record :=
    { status := .pending, durable := false, digest := "dig", sessionId := "s1", agentId := "harness" }
  let apApproved : Approvals.Record := { apPending with status := .approved, expiresAt := some true }
  let apClaimed : Approvals.Record := { apApproved with status := .claimed, consumed := true }
  let ownerRequired :=
    match Approvals.getOwned (some apPending) none with
    | .error .ownershipRequired => true
    | _ => false
  let ownerMismatch :=
    match Approvals.getOwned (some apPending) (some "other") with
    | .error .ownershipMismatch => true
    | _ => false

  check st "model.approvals.agent_cannot_resolve" (Approvals.resolveDecision true apPending .approved "agent:x" == none)
  check st "model.approvals.resolve_approved_pending_consumed_false"
    (Approvals.resolveDecision true apPending .approved "http" ==
      some { apPending with status := .approved, expiresAt := some true, resolvedRecent := true })
  check st "model.approvals.claim_marks_claimed_consumed"
    (Approvals.claimExecution false apApproved "dig" "s1" "harness" ==
      some { apApproved with status := .claimed, consumed := true })
  check st "model.approvals.claim_replay_rejected" (Approvals.claimExecution false apClaimed "dig" "s1" "harness" == none)
  check st "model.approvals.claim_digest_mismatch_rejected" (Approvals.claimExecution false apApproved "other" "s1" "harness" == none)
  check st "model.approvals.claim_durable_no_db_fail_closed"
    (Approvals.claimExecution false { apApproved with durable := true } "dig" "s1" "harness" == none)
  check st "model.approvals.complete_from_claimed"
    (Approvals.completeExecution false apClaimed .completed == some { apClaimed with status := .completed })
  check st "model.approvals.complete_twice_rejected"
    (Approvals.completeExecution false { apClaimed with status := .completed } .completed == none)
  check st "model.approvals.resolve_after_claim_rejected" (Approvals.resolveDecision false apClaimed .denied "http" == none)
  check st "model.approvals.legacy_expiry_needs_recent"
    (Approvals.approvalLive { apApproved with expiresAt := none, resolvedRecent := false } == false)
  check st "model.approvals.ownership_required" ownerRequired
  check st "model.approvals.ownership_mismatch" ownerMismatch

  let rcpt : Receipts.Receipt := { kind := .tool, chunkId := "c1", tokens := 10 }
  let dupRcpt : Receipts.Receipt := { rcpt with text := "dup" }
  check st "model.receipts.dedupe" ((Receipts.dedupeReceipts [rcpt, dupRcpt]).length == 1)
  check st "model.receipts.bound_64" ((Receipts.boundReceipts (List.replicate 100 rcpt)).length == 64)
  check st "model.receipts.greedy_cost_bound"
    (Receipts.sumCost (Receipts.greedySelect 100 20 64 [rcpt]) + 20 ≤ 100)
  check st "model.receipts.greedy_item_cap" ((Receipts.greedySelect 100 20 1 [rcpt, dupRcpt]).length == 1)
  check st "model.checkpoint.brief_1600" ((Receipts.boundTaskBrief (List.replicate 5000 'x') 1600).length == 1600)
  check st "model.checkpoint.brief_0" ((Receipts.boundTaskBrief (List.replicate 5000 'x') 0).length == 0)
  check st "model.checkpoint.brief_20" ((Receipts.boundTaskBrief (List.replicate 5000 'x') 20).length == 20)
  check st "model.checkpoint.validate_valid"
    ((Receipts.validateCheckpoint { objective := "o", expectedArtifact := "a", constraints := ["c"], findings := [{ finding := "f", count := 2 }], nextAction := "n" }).isSome)
  check st "model.checkpoint.validate_blank_rejected"
    (Receipts.validateCheckpoint { objective := "  ", expectedArtifact := "a", nextAction := "n" } == none)
  check st "model.checkpoint.latest_instruction_wins"
    (Receipts.effectiveInstruction (some { nextAction := "next" }) (some "latest") == some "latest")
  check st "model.checkpoint.fallback_next_action"
    (Receipts.effectiveInstruction (some { nextAction := "next" }) (some "   ") == some "next")
  check st "model.receipts.excerpt_bound" ((Receipts.excerptChars (List.replicate 1000 'a') 220).length ≤ 220)

  let taskA : Plan.Task := { key := "a" }
  let taskB : Plan.Task := { key := "b", dependsOn := ["a"] }
  let draftPlan : Plan.Change := { status := .draft, tasks := [taskA, taskB] }
  let approvedPlan : Plan.Change := { status := .approved, tasks := [taskA, taskB] }
  let donePlan : Plan.Change :=
    { status := .done, tasks := [{ taskA with status := .done }, { taskB with status := .done }] }
  check st "model.plan.start_requires_approval" (Plan.startTask false "a" draftPlan == none)
  check st "model.plan.start_blocked_by_dep" (Plan.startTask false "b" approvedPlan == none)
  check st "model.plan.start_ready_some" ((Plan.startTask false "a" approvedPlan).isSome)
  check st "model.plan.start_paused_none" (Plan.startTask true "a" approvedPlan == none)
  check st "model.plan.finish_blank_evidence_none" (Plan.finishTask "  " "a" approvedPlan == none)
  check st "model.plan.finish_done_none" (Plan.finishTask "ok" "a" { approvedPlan with tasks := [{ taskA with status := .done }] } == none)
  check st "model.plan.archive_needs_confirm" (Plan.archiveChange false donePlan == none)
  check st "model.plan.archive_requires_all_done" (Plan.archiveChange true approvedPlan == none)
  check st "model.plan.archive_done_ok" (Plan.archiveChange true donePlan == some { donePlan with status := .archived })
  check st "model.plan.archived_cannot_start" (Plan.startTask false "a" { approvedPlan with status := .archived } == none)
  check st "model.plan.archived_cannot_approve" (Plan.approveChange { draftPlan with status := .archived } == none)

  check st "model.openspec.valid_baseline"
    (OpenSpec.validateSpecModel { delta := false, requirements := [{ name := "R", scenarios := ["S"] }] } == true)
  check st "model.openspec.missing_scenario_rejected"
    (OpenSpec.validateSpecModel { delta := false, requirements := [{ name := "R", scenarios := [] }] } == false)
  check st "model.openspec.duplicate_name_rejected"
    (OpenSpec.validateSpecModel { delta := false, requirements :=
      [{ name := "R", scenarios := ["S"] }, { name := "R", scenarios := ["T"] }] } == false)
  check st "model.openspec.delta_requires_section"
    (OpenSpec.validateSpecModel { delta := true, hasDeltaSection := false, requirements := [{ name := "R", scenarios := ["S"], op := some .added }] } == false)
  let linesOS : List OpenSpec.TaskLine := [{ title := "Add A" }, { title := "Add B" }]
  check st "model.openspec.check_task_first_match" ((OpenSpec.checkTask "Add A" linesOS).2 == true)
  check st "model.openspec.check_task_idempotent"
    ((OpenSpec.checkTask "Add A" (OpenSpec.checkTask "Add A" linesOS).1).2 == false)
  check st "model.openspec.check_task_untouched_missing" ((OpenSpec.checkTask "Missing" linesOS).2 == false)
  check st "model.openspec.normalize_duplicate_none"
    (OpenSpec.normalizeTasksModel [{ title := "Same" }, { title := "Same" }] == none)
  check st "model.openspec.normalize_self_dep_none"
    (OpenSpec.normalizeTasksModel [{ title := "A", dependsOn := ["A"] }] == none)
  check st "model.openspec.normalize_ok"
    ((OpenSpec.normalizeTasksModel [{ title := "A" }, { title := "B", dependsOn := ["A"] }]).isSome)

  let validTokChars :=
    ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "_" ++ String.ofList (List.replicate 32 'A')).toList
  let shortTokChars :=
    ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "_" ++ String.ofList (List.replicate 31 'A')).toList
  let badHexChars :=
    ("mdc_" ++ String.ofList (List.replicate 16 'A') ++ "_" ++ String.ofList (List.replicate 32 'A')).toList
  check st "model.auth.device_token_valid" (Auth.isDeviceTokenChars validTokChars == true)
  check st "model.auth.device_token_short_rejected" (Auth.isDeviceTokenChars shortTokChars == false)
  check st "model.auth.device_token_upper_hex_rejected" (Auth.isDeviceTokenChars badHexChars == false)
  check st "model.auth.device_mobile_scopes_exact"
    (Auth.mobileScopes == ["chat", "approve", "resident:read", "resident:write", "events"])
  check st "model.auth.normalize_denied_none" (Auth.normalizeScopes ["host"] == none)
  check st "model.auth.normalize_unknown_none" (Auth.normalizeScopes ["chat", "superuser"] == none)
  check st "model.auth.normalize_empty_none" (Auth.normalizeScopes [] == none)
  check st "model.auth.notch_token_match" (Auth.isNotchToken (some "notch-test-token") (some "notch-test-token") == true)
  check st "model.auth.notch_token_mismatch" (Auth.isNotchToken (some "a") (some "b") == false)
  check st "model.auth.rpc_rejects_device"
    (Auth.resolveRpcAuth false (some { principal := "phone", method := .device }) == none)
  check st "model.auth.rpc_notch_header_wins" (Auth.resolveRpcAuth true none == some Auth.notchAuth)
  check st "model.auth.http_prompt_alias_rejected" (Auth.httpTurnRejected "session.prompt" == true)
  check st "model.auth.config_set_remote_rejected"
    (Auth.remoteControlRejected false false false "config.set" == true)
  check st "model.auth.secrets_rejected_with_optin"
    (Auth.remoteControlRejected false true true "secrets.set" == true)
  check st "model.auth.host_oidc_optin_allowed"
    (Auth.remoteControlRejected false true true "host.setup" == false)
  check st "model.auth.notch_forbidden_rejected"
    (Auth.notchForbiddenMethods.all (fun m => !Auth.notchOnlyAllowed m true true true) == true)
  check st "model.auth.rate_zero_unlimited"
    (Auth.rateStep 0 100 { times := [1, 2] } == ({ times := [1, 2] }, true))
  check st "model.auth.rate_reject_at_limit"
    ((Auth.rateStep 2 100 { times := [50, 60] }).2 == false)
  check st "model.auth.rate_accept_below_limit"
    ((Auth.rateStep 2 100 { times := [10, 20] }).2 == true)
  check st "model.auth.request_limit_within" (Auth.checkRequestLimit 4 5 == true)
  check st "model.auth.request_limit_over_rejected" (Auth.checkRequestLimit 5 5 == false)
  check st "model.auth.request_limit_zero_unlimited" (Auth.checkRequestLimit 999 0 == true)
  check st "model.auth.token_limit_over_rejected" (Auth.checkTokenLimit 101 50 150 == false)
  check st "model.auth.token_limit_zero_unlimited" (Auth.checkTokenLimit 999 50 0 == true)
  check st "model.auth.budget_both_ok" (Auth.checkBudget 4 100 50 5 150 == true)
  check st "model.auth.estimate_reserves_completion" (Auth.estimateTokens 0 0 10 == 26)
  check st "model.auth.pressure_bounded" (Auth.pressureMilli 150 100 true == 1000)
  check st "model.auth.pressure_disabled_zero" (Auth.pressureMilli 50 100 false == 0)
  check st "model.auth.repair_exceeded_true" (Auth.repairBudgetExceeded 100 100 true == true)
  check st "model.auth.repair_exceeded_false_below" (Auth.repairBudgetExceeded 99 100 true == false)

  let mems : List Memory.Memory :=
    [ { content := "User likes a high-protein breakfast.", score := 95, importance := 50, chars := 100 }
    , { content := "User likes a high-protein breakfast.", score := 94, importance := 50, chars := 100 }
    , { content := "User has a family history of type 2 diabetes.", score := 82, importance := 50, chars := 100 }
    , { content := "User prefers Greek yogurt with chia seeds.", score := 78, importance := 50, chars := 100 }
    , { content := "The weather is warm today.", score := 30, importance := 50, chars := 100 } ]
  check st "model.memory.dedupe_len" ((Memory.dedupeMemories mems).length == 4)
  check st "model.memory.select_count" ((Memory.selectDigest 3 700 mems).length == 3)
  check st "model.memory.omitted_count"
    (Memory.omittedCount (Memory.dedupeMemories mems).length (Memory.selectDigest 3 700 mems).length == 1)
  check st "model.memory.budget_bound"
    (Memory.sumMemoryCost (Memory.selectDigest 3 700 mems) + Memory.DIGEST_HEADER_RESERVE ≤ 700)
  check st "model.memory.select_below_min_empty" (Memory.selectDigest 6 40 mems == [])
  check st "model.memory.relevance_bound" (Memory.relevanceMilli 1000 1000 == 1000)
  check st "model.memory.redaction_idempotent"
    (Memory.redactSegments (Memory.redactSegments [.secret "k" "[REDACTED]"]) ==
      Memory.redactSegments [.secret "k" "[REDACTED]"])
  check st "model.memory.redaction_removes_secret"
    ((Memory.redactSegments [.secret "k" "[REDACTED]"]).all (fun seg =>
      match seg with | .secret _ _ => false | .plain _ => true) == true)
  check st "model.memory.configured_secret_floor"
    (Memory.shouldReplaceConfiguredSecret 7 == false && Memory.shouldReplaceConfiguredSecret 8 == true)
  check st "model.memory.luhn_valid" (Memory.luhnValid [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,2] == true)
  check st "model.memory.luhn_invalid" (Memory.luhnValid [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,1] == false)

  -- ── Real Python fixture export via IO.Process ──────────────────────────
  let goldenPath := root ++ "/verification/conformance/expected_fixtures.txt"
  let goldenText ←
    try IO.FS.readFile goldenPath
    catch e =>
      IO.eprintln s!"could not read golden fixture {goldenPath}: {e}"
      pure ""
  let goldenFx := parseFixtures goldenText
  check st "conformance.golden_nontrivial" (goldenFx.length >= 100)

  let run ← runExporter root pythonOverride
  check st "conformance.python_exporter_exit_zero" run.exitOk
  if !run.exitOk then
    IO.eprintln s!"python exporter failed: {run.stderr}"
  let liveFx := parseFixtures run.stdout
  check st "conformance.live_output_matches_golden" (liveFx == goldenFx)
  if liveFx != goldenFx then
    IO.eprintln "live fixture output differs from verification/conformance/expected_fixtures.txt"
    IO.eprintln "regenerate with: .venv/bin/python verification/conformance/export_fixtures.py > verification/conformance/expected_fixtures.txt"

  let fx := if run.exitOk then liveFx else goldenFx

  -- Key model ↔ real fixture cross-checks
  expectFixtureBool st fx "policy.decide.full_grant_allowed"
    ((Policy.decide preqFull [pfull]).verdict == .allowed)
  expectFixtureBool st fx "policy.decide.full_no_grant_pending"
    ((Policy.decide preqFull []).verdict == .pending)
  expectFixtureBool st fx "policy.decide.full_grant_confirm_pending"
    ((Policy.decide preqConfirm [pfull]).verdict == .pending)
  expectFixtureBool st fx "policy.decide.inside_write_allowed"
    ((Policy.decide preqInsideWrite []).verdict == .allowed)
  expectFixtureBool st fx "policy.decide.outside_write_pending"
    ((Policy.decide preqOutsideWrite []).verdict == .pending)
  expectFixtureBool st fx "policy.decide.sensitive_pending"
    ((Policy.decide preqSensitive []).verdict == .pending)
  expectFixtureBool st fx "policy.decide.sensitive_covered_allowed"
    ((Policy.decide preqSensitive [pgrantSensitive]).verdict == .allowed)

  checkEq st "checkpoint.brief.len_1600"
    ((lookup fx "checkpoint.brief.len_1600").getD "<missing>")
    (toString (Receipts.boundTaskBrief (List.replicate 5000 'x') 1600).length)
  checkEq st "checkpoint.brief.len_0"
    ((lookup fx "checkpoint.brief.len_0").getD "<missing>")
    (toString (Receipts.boundTaskBrief (List.replicate 5000 'x') 0).length)
  checkEq st "checkpoint.brief.len_20"
    ((lookup fx "checkpoint.brief.len_20").getD "<missing>")
    (toString (Receipts.boundTaskBrief (List.replicate 5000 'x') 20).length)
  expectFixture st fx "receipts.version" "1"
  expectFixture st fx "receipts.summary_kind" "compression_summary"
  expectFixtureTrue st fx "receipts.summary_id_deterministic"
  expectFixtureTrue st fx "receipts.summary_payload_deterministic"
  expectFixtureTrue st fx "ledger.bounds"
  expectFixtureTrue st fx "ledger.targets_deduped"
  expectFixtureTrue st fx "ledger.fold_stable_targets"
  expectFixture st fx "compression.method" "receipts"
  expectFixture st fx "compression.original_count" "4"
  expectFixture st fx "compression.compressed_count" "3"
  expectFixtureTrue st fx "compression.keeps_newest_recent"
  expectFixtureTrue st fx "compression.pair_preserved"

  expectFixtureTrue st fx "plan.task_key.stable_whitespace"
  checkEq st "plan.task_key.length"
    (toString ((lookup fx "plan.task_key.value").getD "").length) "16"
  expectFixture st fx "plan.normalize.count" "2"
  expectFixtureTrue st fx "plan.normalize.dep_resolved"
  expectFixture st fx "plan.normalize.duplicate_rejected" "ValueError"
  expectFixture st fx "plan.normalize.unknown_dep_rejected" "ValueError"
  expectFixture st fx "plan.normalize.self_dep_rejected" "ValueError"
  expectFixture st fx "plan.normalize.cycle_rejected" "ValueError"
  expectFixtureTrue st fx "plan.check_task.changed"
  expectFixtureTrue st fx "plan.check_task.idempotent"
  expectFixtureTrue st fx "plan.check_task.single_mark"
  expectFixtureTrue st fx "openspec.apply_delta.adds"
  expectFixtureTrue st fx "openspec.validate.missing_scenario_rejected"
  expectFixtureTrue st fx "openspec.validate.duplicate_req_rejected"
  expectFixture st fx "openspec.slug.cases" "true,true,false"

  checkEq st "digest.selected_count"
    ((lookup fx "digest.selected_count").getD "<missing>")
    (toString (Memory.selectDigest 3 700 mems).length)
  checkEq st "digest.omitted"
    ((lookup fx "digest.omitted").getD "<missing>")
    (toString (Memory.omittedCount (Memory.dedupeMemories mems).length (Memory.selectDigest 3 700 mems).length))
  expectFixtureTrue st fx "digest.char_count_le_budget"
  expectFixtureTrue st fx "digest.dedupes_duplicate"
  expectFixtureTrue st fx "digest.deterministic"
  expectFixture st fx "digest.unknown_selection_rejected" "ValueError"
  expectFixtureTrue st fx "digest.query_dates.when"
  expectFixtureFalse st fx "digest.query_dates.plain"
  expectFixtureTrue st fx "redaction.openai_marker"
  expectFixtureTrue st fx "redaction.password_marker"
  expectFixtureTrue st fx "redaction.idempotent"
  expectFixtureTrue st fx "redaction.identifier_survives"
  expectFixtureTrue st fx "redaction.valid_card_redacted"
  expectFixtureTrue st fx "redaction.invalid_luhn_survives"

  expectFixtureBool st fx "auth.device.valid_token" (Auth.isDeviceTokenChars validTokChars)
  expectFixtureBool st fx "auth.device.invalid_short" (Auth.isDeviceTokenChars shortTokChars)
  expectFixtureBool st fx "auth.device.invalid_hex" (Auth.isDeviceTokenChars badHexChars)
  expectFixture st fx "auth.device.default_scopes" "chat,approve,resident:read,resident:write,events"
  expectFixture st fx "auth.device.normalized_scopes" "approve,chat"
  expectFixture st fx "auth.device.denied_scope_rejected" "ValueError"
  expectFixture st fx "auth.device.unknown_scope_rejected" "ValueError"
  expectFixture st fx "auth.device.empty_scope_rejected" "ValueError"
  expectFixture st fx "auth.device.default_ttl_days" "30"
  expectFixture st fx "auth.guard.reject_device_status" "403"
  expectFixture st fx "auth.guard.reject_operator_status" "0"
  expectFixture st fx "auth.extract.x_api_key" "key123"
  expectFixture st fx "auth.extract.bearer" "key456"
  expectFixtureBool st fx "notch.token.match" (Auth.isNotchToken (some "notch-test-token") (some "notch-test-token"))
  expectFixtureBool st fx "notch.token.mismatch" (Auth.isNotchToken (some "notch-test-token") (some "wrong"))
  expectFixtureBool st fx "notch.token.missing" (Auth.isNotchToken (some "notch-test-token") (some ""))
  expectFixture st fx "auth.rpc.notch_principal" "notch"
  expectFixture st fx "auth.rpc.notch_method" "notch"
  expectFixture st fx "rpc.turn.prompt_rejected_status" "400"
  expectFixture st fx "rpc.turn.alias_rejected_status" "400"
  expectFixture st fx "rpc.turn.history_ok_status" "0"
  expectFixture st fx "rpc.control.config_remote_rejected" "403"
  expectFixture st fx "rpc.control.host_remote_rejected" "403"
  expectFixture st fx "rpc.control.host_oidc_optin_ok" "0"
  expectFixture st fx "rpc.control.secrets_oidc_optin_rejected" "403"
  expectFixture st fx "rpc.control.local_ok" "0"
  expectFixture st fx "rpc.oidc_host.rejected" "403"
  expectFixture st fx "rpc.oidc_host.allowed" "0"
  expectFixture st fx "ratelimit.trusted.network_count" "2"
  expectFixtureTrue st fx "ratelimit.trusted.inside"
  expectFixtureFalse st fx "ratelimit.trusted.outside"
  expectFixtureFalse st fx "ratelimit.trusted.invalid_addr"
  expectFixtureTrue st fx "ratelimit.trusted.unset_none"

  expectFixtureBool st fx "usage.limit.within" (Auth.checkBudget 4 100 50 5 150)
  checkEq st "usage.limit.request_exceeded"
    ((lookup fx "usage.limit.request_exceeded").getD "<missing>")
    (if Auth.checkRequestLimit 5 5 then "ok" else "UsageBudgetExceededError")
  checkEq st "usage.limit.token_exceeded"
    ((lookup fx "usage.limit.token_exceeded").getD "<missing>")
    (if Auth.checkTokenLimit 101 50 150 then "ok" else "UsageBudgetExceededError")
  expectFixtureBool st fx "usage.limit.unlimited"
    (Auth.checkBudget 1000000000 1000000000 1000000000 0 0)
  expectFixture st fx "budget.repair.bounded" "50"
  expectFixture st fx "budget.repair.clamped_zero" "0"
  expectFixture st fx "budget.repair.clamped_max" "100000000"
  expectFixture st fx "budget.bounded_env.invalid_default" "42"

  let t ← ST.Ref.get st
  IO.println s!"SUMMARY passed={t.passed} failed={t.failed}"
  pure (if t.failed == 0 then 0 else 1)
