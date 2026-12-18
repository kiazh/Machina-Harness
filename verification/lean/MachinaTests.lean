import MachinaVerification

set_option maxRecDepth 4096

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

  -- ── Milestone 2 formal-model executable checks ─────────────────────────
  -- Delegation authority composition
  let authBase : Delegation.Authority :=
    { tools := some ["a", "b"], maxMode := some .full, fullGrantSources := ["x"], terminalBackend := some "host" }
  let authOverlay : Delegation.Authority :=
    { tools := some ["b", "c"], maxMode := some .ask, fullGrantSources := ["x", "y"], terminalBackend := some "sandbox" }
  let authMerged := Delegation.mergeAuthority authBase authOverlay
  check st "model.delegation.cap_intersection"
    (Delegation.capChildAuthority (some ["a", "b"]) (some ["b", "c"]) == some ["b"])
  check st "model.delegation.cap_unrestricted_sides"
    (Delegation.capChildAuthority none (some ["read_file"]) == some ["read_file"] &&
      Delegation.capChildAuthority (some ["a"]) none == some ["a"])
  check st "model.delegation.cap_empty_restricts"
    (Delegation.capChildAuthority (some []) none == some [] &&
      Delegation.capChildAuthority (some ["a"]) (some []) == some [])
  check st "model.delegation.definition_cap"
    (Delegation.definitionToolCap [] == none &&
      Delegation.definitionToolCap ["a", "b"] == some ["a", "b"])
  check st "model.delegation.merge_tools_intersect" (authMerged.tools == some ["b"])
  check st "model.delegation.merge_mode_min" (authMerged.maxMode == some .ask)
  check st "model.delegation.merge_sources_union" (authMerged.fullGrantSources == ["x", "y"])
  check st "model.delegation.merge_backend_overlay" (authMerged.terminalBackend == some "sandbox")
  let authEmptyBase : Delegation.Authority :=
    { tools := some [], maxMode := some .workspace, terminalBackend := some "sandbox" }
  check st "model.delegation.merge_empty_overlay"
    (Delegation.mergeAuthority authEmptyBase {} == authEmptyBase)
  check st "model.delegation.merge_sandbox_pin"
    ((Delegation.mergeAuthority { terminalBackend := some "sandbox" }
      { terminalBackend := some "host" }).terminalBackend == some "sandbox")
  check st "model.delegation.mode_no_parent"
    (Delegation.modeCapAllows none .full == true)
  check st "model.delegation.mode_escalation_denied"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .full == false)
  check st "model.delegation.mode_at_cap_allowed"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .workspace == true)
  check st "model.delegation.mode_unknown_cap_ask"
    (Delegation.modeCapAllows
      (some { maxMode := some (Delegation.ModeCap.ofString "bogus") }) .workspace == false)
  check st "model.delegation.mode_unknown_request_ask"
    (Delegation.modeCapAllows (some { maxMode := some .ask })
      (Delegation.ModeCap.ofString "bogus") == true)

  -- Resident grants, scope, autonomy, coordinator, goals, batches, handoffs, desktop
  let exactScope : Resident.GrantScope :=
    { operations := [.exact "file.read"], sessions := [.exact "s1"], targets := [.exact "a.py"] }
  let exactGrant : Resident.Grant := { maxActions := some 2, scope := some exactScope }
  check st "model.resident.grant_allow" (Resident.grantAllows exactGrant "file.read" "s1" "a.py" == true)
  check st "model.resident.grant_revoked"
    (Resident.grantAllows { exactGrant with revoked := true } "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_expired"
    (Resident.grantAllows { exactGrant with expired := true } "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_max_exhausted"
    (Resident.grantAllows { exactGrant with actionsUsed := 2 } "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_max_remaining"
    (Resident.grantAllows { exactGrant with actionsUsed := 1 } "file.read" "s1" "a.py" == true)
  check st "model.resident.grant_mismatches"
    (Resident.grantAllows exactGrant "file.write" "s1" "a.py" == false &&
      Resident.grantAllows exactGrant "file.read" "s2" "a.py" == false &&
      Resident.grantAllows exactGrant "file.read" "s1" "b.py" == false)
  check st "model.resident.grant_empty_operations"
    (Resident.grantAllows
      { scope := some { operations := [], sessions := [.any], targets := [.any] } }
      "anything" "s9" "t" == false)
  check st "model.resident.grant_no_scope"
    (Resident.grantAllows {} "file.read" "s1" "a.py" == false)
  check st "model.resident.grant_wildcard"
    (Resident.grantAllows
      { scope := some { operations := [.any], sessions := [], targets := [] } }
      "anything" "s9" "t" == true)
  check st "model.resident.grant_consume"
    (Resident.consumeGrant exactGrant == some { exactGrant with actionsUsed := 1 } &&
      Resident.consumeGrant { exactGrant with actionsUsed := 2 } == none)
  check st "model.resident.scope_defaults"
    (Resident.cleanScopeModel ["file.read"] [] [] false ==
      some { operations := ["file.read"], sessions := ["*"], targets := ["*"], includeWorkers := false })
  check st "model.resident.scope_empty_none"
    (Resident.cleanScopeModel [] ["s"] ["t"] false == none)
  check st "model.resident.scope_worker_contract_rejects_wildcard"
    (Resident.cleanScopeModel ["tool.mcp_call"] ["*"]
      ["mcp:github.search@abcdef0123456789abcdef01"] true == none)
  check st "model.resident.scope_worker_contract_accepts"
    (Resident.cleanScopeModel ["tool.mcp_call"]
      ["11111111-1111-4111-8111-111111111111"]
      ["mcp:github.search@abcdef0123456789abcdef01"] true != none)
  check st "model.resident.mode_mapping"
    (Resident.mapAutonomyMode "auto-safe" == "workspace" &&
      Resident.mapAutonomyMode "full" == "full" &&
      Resident.mapAutonomyMode "ask" == "ask" &&
      Resident.mapAutonomyMode "bogus" == "ask" &&
      Resident.mapAutonomyProfile none == "workspace")
  let fullAuthority : Resident.ResidentAuthorityState :=
    { profile := { autonomyMode := "full", sessionId := some "s1" }, sessionMode := "full", fullGrantLive := true }
  check st "model.resident.autonomy_downgrade"
    (match Resident.setAutonomy fullAuthority "auto-safe" with
     | some out => out.fullGrantLive == false && out.sessionMode == "workspace" &&
         out.profile.autonomyMode == "auto-safe"
     | none => false)
  check st "model.resident.autonomy_invalid"
    (Resident.setAutonomy fullAuthority "bogus" == none)
  check st "model.resident.autonomy_full_mints"
    (match Resident.setAutonomy
      { profile := { autonomyMode := "auto-safe", sessionId := some "s1" }, sessionMode := "workspace", fullGrantLive := false } "full" with
     | some out => out.fullGrantLive == true && out.sessionMode == "full"
     | none => false)
  let liveFullGrant : Resident.AuthGrant :=
    { agentId := "harness", sessionId := "s1", mode := "full", capability := "session", digest := "full-mode-session" }
  check st "model.resident.coordinator_non_coordinator_none"
    (Resident.coordinatorAuthorityModel false (some "full") "full" "harness"
      [liveFullGrant] == none)
  check st "model.resident.coordinator_downgrade_revokes"
    (match Resident.coordinatorAuthorityModel true (some "auto-safe") "full" "harness"
        [liveFullGrant] with
     | some out => out.grant == none && out.revokedFull == true && out.mode == "workspace"
     | none => false)
  check st "model.resident.coordinator_full_returns_grant"
    (match Resident.coordinatorAuthorityModel true (some "full") "full" "harness"
        [liveFullGrant] with
     | some out => out.grant == some liveFullGrant && out.revokedFull == false
     | none => false)
  let revokedFamily := Resident.revokeFamilyGrants ["s1"] [liveFullGrant]
  check st "model.resident.family_revocation"
    (match revokedFamily with
     | [g] => g.revoked == true
     | _ => false)
  check st "model.resident.grant_full_idempotent"
    ((Resident.grantFullAuthorityModel [liveFullGrant]).1 == false &&
      Resident.existingFullGrant [liveFullGrant] == true)
  check st "model.resident.auto_safe_dispatch"
    (Resident.allowsAutoSafeDispatchModel "workspace" (some "s1") (some "t1") "s1" "t1"
      (some "s1") "auto-safe" false == true &&
      Resident.allowsAutoSafeDispatchModel "full" (some "s1") (some "t1") "s1" "t1"
      (some "s1") "full" false == false)
  check st "model.resident.goal_pause"
    (match Resident.setGoalStatusModel
        { status := .active, heartbeatRequested := true, workerPresent := true, resumeWorkerPresent := true } .paused with
     | some out => out.heartbeatRequested == false
     | none => false)
  check st "model.resident.goal_done"
    (match Resident.setGoalStatusModel
        { status := .active, heartbeatRequested := true, workerPresent := true, resumeWorkerPresent := true } .done with
     | some out => out.heartbeatRequested == false && out.workerPresent == false &&
         out.resumeWorkerPresent == false
     | none => false)
  check st "model.resident.goal_invalid_status"
    (Resident.parseGoalStatus "bogus" == none && Resident.parseGoalStatus "active" == some .active)
  let batchItems : List Resident.BatchItem :=
    [{ key := "a", bytes := 10 }, { key := "a", bytes := 10 }, { key := "b", bytes := 5 }]
  check st "model.resident.batch_constants"
    (Resident.MAX_BATCH_ITEMS == 500 && Resident.MAX_BATCH_ITEM_BYTES == 65536)
  check st "model.resident.batch_dedupe"
    ((Resident.dedupeBatchItems batchItems).length == 2)
  check st "model.resident.batch_create"
    (match Resident.createBatchModel "g" batchItems with
     | some b => b.total == 2 && b.items.length == 2
     | none => false)
  check st "model.resident.batch_rejects"
    (Resident.createBatchModel "  " batchItems == none &&
      Resident.createBatchModel "g" [] == none &&
      Resident.createBatchModel "g" (List.replicate 501 { key := "x", bytes := 0 }) == none &&
      Resident.createBatchModel "g" [{ key := "big", bytes := 65537 }] == none)
  let queuedBatch : Resident.Batch :=
    { goal := "g", status := .queued, items := [{ key := "a" }, { key := "b" }, { key := "c" }], total := 3 }
  let claimed := Resident.claimItemsModel 2 queuedBatch
  check st "model.resident.batch_claim_limit"
    (claimed.2.length == 2 && claimed.1.status == .running &&
      claimed.2.all (fun i => i.status == .running && i.attempts == 1))
  check st "model.resident.handoff_constants"
    (Resident.HANDOFF_MAX_CHECKS == 12 && Resident.HANDOFF_INTERVAL_SECONDS == 300 &&
      Resident.HANDOFF_OPERATIONS ==
        ["harness.project.inspect", "harness.project.steer", "harness.project.submit"])
  check st "model.resident.handoff_dispatch"
    (match Resident.dispatchHandoffModel {} with
     | some h => h.checks == 1 && h.due == false
     | none => false)
  check st "model.resident.handoff_exhausted"
    (Resident.dispatchHandoffModel { checks := 12 } == none &&
      Resident.handoffDispatchable { checks := 12 } == false)
  check st "model.resident.handoff_unauthorized"
    (Resident.handoffAuthorized (Resident.takeBackHandoff {}) == false &&
      Resident.handoffAuthorized { profilePaused := true } == false &&
      Resident.dispatchHandoffModel (Resident.takeBackHandoff {}) == none)
  check st "model.resident.desktop_keys"
    (Resident.desktopKeys.length == 15 && Resident.desktopKeys.contains "return")
  check st "model.resident.desktop_valid_sequences"
    (Resident.validDesktopSequence [.openAction, .read 100] == true &&
      Resident.validDesktopSequence [.key "return"] == true &&
      Resident.validDesktopSequence [.click 10 (-10)] == true &&
      Resident.validDesktopSequence [.scroll (-12)] == true &&
      Resident.validDesktopSequence [.navigate "https://example.test/path"] == true &&
      Resident.validDesktopSequence [.typeText "hello"] == true)
  check st "model.resident.desktop_invalid_sequences"
    (Resident.validDesktopSequence [] == false &&
      Resident.validDesktopSequence (List.replicate 9 Resident.DesktopStep.openAction) == false &&
      Resident.validDesktopSequence [.read 100, .openAction] == false &&
      Resident.validDesktopSequence [.key "cmd+s"] == false &&
      Resident.validDesktopSequence [.click 32769 0] == false &&
      Resident.validDesktopSequence [.scroll 0] == false &&
      Resident.validDesktopSequence [.read 2501] == false &&
      Resident.validDesktopSequence [.navigate "file:///etc/passwd"] == false &&
      Resident.validDesktopSequence
        [.typeText (String.ofList (List.replicate 241 'a'))] == false)
  check st "model.resident.desktop_action_fields"
    (Resident.validBundleId "com.example.App" == true &&
      Resident.validControlLabel "Save" == true &&
      Resident.validBundleId "nodot" == false &&
      Resident.validControlLabel "   " == false &&
      Resident.validBundleId ("com." ++ String.ofList (List.replicate 160 'a')) == false)
  check st "model.resident.desktop_claim_cancel"
    (Resident.claimDesktopAction 7 {} == some { claimToken := some 7 } &&
      Resident.claimDesktopAction 7 { claimToken := some 1 } == none &&
      Resident.cancelDesktopAction { claimToken := some 1 } == none &&
      Resident.cancelDesktopAction {} == some { outcome := some .cancelled, observation := none })
  check st "model.resident.desktop_finish_fencing"
    (Resident.finishDesktopAction 7 .pressed none none { claimToken := some 7 } ==
        some { claimToken := some 7, outcome := some .pressed } &&
      Resident.finishDesktopAction 8 .pressed none none { claimToken := some 7 } == none &&
      Resident.finishDesktopAction 7 .cancelled none none { claimToken := some 7 } == none &&
      Resident.finishDesktopAction 7 .pressed (some 3) none
        { claimToken := some 7, stepsTotal := some 2 } == none)
  check st "model.resident.email_contact"
    (Resident.validContactEmailModel (some "ops@example.test") == true &&
      Resident.validContactEmailModel (some "bad email@example.test") == false &&
      Resident.validContactEmailModel none == false &&
      Resident.validContactEmailModel
        (some (String.ofList (List.replicate 250 'a') ++ "@b.co")) == false)

  -- Projection/evidence/request-gate/context-window models
  let evA : Projection.Evidence := { key := "a", tokens := 10 }
  let evB : Projection.Evidence := { key := "b", tokens := 3 }
  let evBlank : Projection.Evidence := { key := "", tokens := 1 }
  check st "model.projection.dedupe"
    (Projection.dedupeEvidence [evA, evA, evB, evBlank] == ([evA, evB, evBlank], 1))
  let evProt : Projection.Evidence := { key := "summary", tokens := 100, isProtected := true }
  let evSmall : Projection.Evidence := { key := "small", tokens := 5 }
  let evBig : Projection.Evidence := { key := "big", tokens := 50 }
  check st "model.projection.select_protected"
    (Projection.selectEvidence [evProt, evSmall, evBig] 20 == ([evProt], 2))
  check st "model.projection.select_fallback"
    (Projection.selectEvidence [{ key := "big", tokens := 100 }] 10 ==
      ([{ key := "big", tokens := 100 }], 0))
  check st "model.projection.select_packs_later_smaller"
    (Projection.selectEvidence
      [{ key := "a", tokens := 6 }, { key := "b", tokens := 6 }, { key := "c", tokens := 4 }] 10 ==
      ([{ key := "a", tokens := 6 }, { key := "c", tokens := 4 }], 1))
  check st "model.projection.select_zero_budget"
    (Projection.selectEvidence [evA, evB] 0 == ([evA, evB], 0))
  let pU1 : Projection.RUnit :=
    { id := "u1", role := .user, kind := .history, tokens := 20 }
  check st "model.projection.validate_rules"
    (Projection.validProjectionInput [pU1] [] 1 == true &&
      Projection.validProjectionInput [pU1] [] 0 == false &&
      Projection.validProjectionInput [pU1, pU1] [] 1 == false &&
      Projection.validProjectionInput [pU1] ["missing"] 1 == false &&
      Projection.validProjectionInput
        [{ id := "req", kind := .required, toolCalls := 1 }] [] 1 == false &&
      Projection.validProjectionInput
        [{ id := "toolr", role := .tool, kind := .required, hasToolCallId := true }] [] 1 == false)
  let pReq : Projection.RUnit :=
    { id := "req", role := .user, kind := .required, tokens := 100 }
  let refusedModel := Projection.projectRequestModel 5 1 [pReq]
  check st "model.project.request_refusal_floor"
    (refusedModel.refused == true && refusedModel.retained == [] && refusedModel.omittedCount == 1)
  let pSys : Projection.RUnit :=
    { id := "sys", role := .system, kind := .history, tokens := 20, historyGroup := some 2 }
  let pA1 : Projection.RUnit :=
    { id := "a1", role := .assistant, kind := .history, tokens := 20, historyGroup := some 0 }
  let pU2 : Projection.RUnit :=
    { id := "u2", role := .user, kind := .history, tokens := 20, historyGroup := some 0 }
  let pOldU1 : Projection.RUnit :=
    { id := "u1", role := .user, kind := .history, tokens := 20, historyGroup := some 1 }
  let pRet : Projection.RUnit :=
    { id := "ret1", role := .user, kind := .retrieved, priority := 0, tokens := 20 }
  let requestMessages := [pSys, pOldU1, pA1, pU2, pRet]
  let requestResult := Projection.projectRequestModel 60 1 requestMessages
  check st "model.project.optional_latest_retained"
    (requestResult.refused == false &&
      requestResult.retained.any (fun u => u.id == "u2") == true)
  check st "model.project.optional_accounting"
    (requestResult.retained.length + requestResult.omittedCount == requestMessages.length &&
      requestResult.omittedCount > 0)
  check st "model.project.fit_retains_all"
    ((Projection.projectRequestModel 1000 1 [pU1]).retained == [pU1])
  let pProt : Projection.RUnit :=
    { id := "prot", role := .user, kind := .history, isProtected := true, tokens := 20, historyGroup := some 3 }
  let protectedMessages := [pSys, pProt, pOldU1, pU2]
  let protectedResult := Projection.projectRequestModel 40 1 protectedMessages
  check st "model.project.protected_retained"
    (protectedResult.refused == false &&
      protectedResult.retained.any (fun u => u.id == "prot") == true &&
      protectedResult.retained.any (fun u => u.id == "u2") == true &&
      protectedResult.retained.length + protectedResult.omittedCount ==
        protectedMessages.length)
  let wsMessages : List Projection.RUnit :=
    [{ id := "old_user", role := .user, tokens := 10 },
     { id := "old_assistant", role := .assistant, tokens := 10 },
     { id := "new_user", role := .user, tokens := 10 }]
  let wsResult := Projection.projectWithWorkingSetModel 1000 100 1 wsMessages
  check st "model.project.working_set_instructions"
    (wsResult.refused == false &&
      wsResult.retained.any (fun u => u.id == "old_user") == true &&
      wsResult.retained.any (fun u => u.id == "new_user") == true)
  let gateFail := Projection.gateDecisionModel (Projection.projectRequestModel 5 1 [pReq]) 5
  check st "model.project.gate_refusal_fails"
    (gateFail.failure == true && gateFail.refused == true)
  let cat : Projection.WindowCatalog := { defaultWindow := 32000, table := [("m", 128000)] }
  check st "model.project.window_resolution"
    (Projection.resolveWindow cat "unknown" == 32000 &&
      Projection.resolveWindow cat "m" == 128000 &&
      Projection.turnTokenBudgetModel cat "unknown" 1 ==
        Projection.turnTokenBudgetModel cat "unknown" 999)

  -- Tool projection/surface/schema/catalog models
  let toolBase : Tooling.ToolState :=
    { available := ["read_file", "terminal", "custom_tool", "tool_load", "computer"], allowed := none }
  let toolRestricted : Tooling.ToolState := { toolBase with allowed := some ["read_file"] }
  let loadedResult := Tooling.markToolsLoadedModel toolBase ["custom_tool", "missing"]
  check st "model.tooling.load_marks"
    (loadedResult.accepted == ["custom_tool"] && loadedResult.rejected == ["missing"] &&
      Tooling.visibleNames loadedResult.state == ["read_file", "terminal", "tool_load", "computer", "custom_tool"])
  let deferredResult := Tooling.markToolsDeferredModel toolBase ["custom_tool", "missing"]
  check st "model.tooling.defer_not_visible"
    (deferredResult.accepted == ["custom_tool"] && deferredResult.rejected == ["missing"] &&
      Tooling.visibleNames deferredResult.state == Tooling.visibleNames toolBase &&
      (Tooling.visibleNames deferredResult.state).contains "custom_tool" == false)
  check st "model.tooling.allowlist_enforced"
    ((Tooling.markToolsLoadedModel toolRestricted ["custom_tool", "read_file"]).accepted ==
        ["read_file"] &&
      Tooling.visibleNames toolRestricted == ["read_file"])
  check st "model.tooling.active_definitions"
    (Tooling.activeToolNames toolBase ["read_file", "custom_tool", "tool_load"] ==
        ["read_file", "tool_load"] &&
      Tooling.activeToolNames toolBase ["custom_tool"] == ["custom_tool"])
  let schemaFs : List (String × Tooling.Schema) :=
    [("type", .scalar "object"), ("description", .scalar "prose"),
     ("required", .arr [.scalar "path"])]
  check st "model.tooling.schema_compaction"
    ((match Tooling.schemaLookup "description" (Tooling.compactFields schemaFs) with
       | none => true | some _ => false) == true &&
     (match Tooling.schemaLookup "type" (Tooling.compactFields schemaFs) with
       | some (.scalar "object") => true | _ => false) == true &&
     (Tooling.compactDescriptionChars (List.replicate 400 'a') 80).length ≤ 80 &&
     (Tooling.compactToolDefs
        [{ name := "read_file", description := List.replicate 400 'a'
           parameters := .obj schemaFs }]).map (fun d => d.name) == ["read_file"])
  check st "model.tooling.surface_role_rules"
    (Tooling.surfaceAgentNames true false false
        (some ["read_file", "delegate", "resident_reply_worker", "learn_personality"])
        ["read_file", "delegate", "resident_reply_worker", "learn_personality"] ==
        ["read_file"] &&
      Tooling.surfaceAgentNames false true true none
        ["peer_message", "resident_reply_worker", "read_file"] ==
        ["resident_reply_worker", "read_file"] &&
      Tooling.surfaceAgentNames false false true none
        ["resident_reply_worker", "read_file"] == ["read_file"])
  check st "model.tooling.catalog_counts"
    (Tooling.canonicalCountsModel.agents ==
        Tooling.canonicalCountsModel.coreAgents + Tooling.canonicalCountsModel.specialistAgents &&
      Tooling.catalogTopSections.length == 17 &&
      Tooling.catalogSectionValid Tooling.catalogTopSections "bogus-section" == false &&
      Tooling.catalogSectionValid Tooling.catalogTopSections "deep" == true)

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

  -- ── Milestone 2 model ↔ real Python fixture cross-checks ───────────────
  expectFixtureBool st fx "delegation.cap.unrestricted_parent"
    (Delegation.capChildAuthority none (some ["read_file"]) == some ["read_file"])
  expectFixtureBool st fx "delegation.cap.parent_none_tools"
    (Delegation.capChildAuthority none (some ["read_file"]) == some ["read_file"])
  expectFixtureBool st fx "delegation.cap.child_unrestricted"
    (Delegation.capChildAuthority (some ["a"]) none == some ["a"])
  expectFixtureBool st fx "delegation.cap.intersection"
    (Delegation.capChildAuthority (some ["a", "b"]) (some ["b", "c"]) == some ["b"])
  expectFixtureBool st fx "delegation.cap.empty_parent"
    (Delegation.capChildAuthority (some []) none == some [])
  expectFixtureBool st fx "delegation.cap.empty_definition"
    (Delegation.capChildAuthority (some ["a"]) (some []) == some [])
  expectFixtureBool st fx "delegation.defcap.empty_none"
    (Delegation.definitionToolCap [] == none)
  expectFixtureBool st fx "delegation.defcap.missing_none"
    (Delegation.definitionToolCap [] == none)
  expectFixtureBool st fx "delegation.defcap.list"
    (Delegation.definitionToolCap ["a", "b"] == some ["a", "b"])
  expectFixtureBool st fx "delegation.merge.tools" (authMerged.tools == some ["b"])
  expectFixtureBool st fx "delegation.merge.max_mode" (authMerged.maxMode == some .ask)
  expectFixtureBool st fx "delegation.merge.sources" (authMerged.fullGrantSources == ["x", "y"])
  expectFixtureBool st fx "delegation.merge.terminal_backend"
    (authMerged.terminalBackend == some "sandbox")
  expectFixtureBool st fx "delegation.merge.empty_overlay_preserves_base"
    (Delegation.mergeAuthority authEmptyBase {} == authEmptyBase)
  expectFixtureBool st fx "delegation.merge.sandbox_base_pins"
    ((Delegation.mergeAuthority { terminalBackend := some "sandbox" }
      { terminalBackend := some "host" }).terminalBackend == some "sandbox")
  expectFixtureTrue st fx "delegation.merge.other_key_override"
  expectFixtureBool st fx "delegation.mode.no_parent"
    (Delegation.modeCapAllows none .full == true)
  expectFixtureBool st fx "delegation.mode.escalation_denied"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .full == false)
  expectFixtureBool st fx "delegation.mode.at_cap_ok"
    (Delegation.modeCapAllows (some { maxMode := some .workspace }) .workspace == true)
  expectFixtureBool st fx "delegation.mode.unknown_cap_denies"
    (Delegation.modeCapAllows
      (some { maxMode := some (Delegation.ModeCap.ofString "bogus") }) .workspace == false)
  expectFixtureBool st fx "delegation.mode.unknown_request_rank_zero"
    (Delegation.modeCapAllows (some { maxMode := some .ask })
      (Delegation.ModeCap.ofString "bogus") == true)

  expectFixtureBool st fx "resident.grant.allowed"
    (Resident.grantAllows { scope := some exactScope } "file.read" "s1" "a.py" == true)
  expectFixtureBool st fx "resident.grant.revoked"
    (Resident.grantAllows { scope := some exactScope, revoked := true }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.expired"
    (Resident.grantAllows { scope := some exactScope, expired := true }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.max_exhausted"
    (Resident.grantAllows { maxActions := some 2, actionsUsed := 2, scope := some exactScope }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.max_remaining"
    (Resident.grantAllows { maxActions := some 2, actionsUsed := 1, scope := some exactScope }
      "file.read" "s1" "a.py" == true)
  expectFixtureBool st fx "resident.grant.op_mismatch"
    (Resident.grantAllows { scope := some exactScope } "file.write" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.session_mismatch"
    (Resident.grantAllows { scope := some exactScope } "file.read" "s2" "a.py" == false)
  expectFixtureBool st fx "resident.grant.target_mismatch"
    (Resident.grantAllows { scope := some exactScope } "file.read" "s1" "b.py" == false)
  expectFixtureBool st fx "resident.grant.wildcard"
    (Resident.grantAllows
      { scope := some { operations := [.any], sessions := [], targets := [] } }
      "anything" "s9" "t" == true)
  expectFixtureBool st fx "resident.grant.empty_operations"
    (Resident.grantAllows
      { scope := some { operations := [], sessions := [.any], targets := [.any] } }
      "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.grant.malformed_scope"
    (Resident.grantAllows {} "file.read" "s1" "a.py" == false)
  expectFixtureBool st fx "resident.email.valid"
    (Resident.validContactEmailModel (some "ops@example.test") == true)
  expectFixtureBool st fx "resident.email.invalid_space"
    (Resident.validContactEmailModel (some "bad email@example.test") == false)
  expectFixtureBool st fx "resident.email.invalid_none"
    (Resident.validContactEmailModel none == false)
  expectFixtureBool st fx "resident.email.invalid_long"
    (Resident.validContactEmailModel
      (some (String.ofList (List.replicate 250 'a') ++ "@b.co")) == false)
  expectFixtureBool st fx "resident.mode.auto_safe"
    (Resident.mapAutonomyProfile (some "auto-safe") == "workspace")
  expectFixtureBool st fx "resident.mode.full"
    (Resident.mapAutonomyProfile (some "full") == "full")
  expectFixtureBool st fx "resident.mode.ask"
    (Resident.mapAutonomyProfile (some "ask") == "ask")
  expectFixtureBool st fx "resident.mode.unknown"
    (Resident.mapAutonomyProfile (some "bogus") == "ask")
  expectFixtureBool st fx "resident.mode.missing_default"
    (Resident.mapAutonomyProfile none == "workspace")
  expectFixtureTrue st fx "resident.project_tools_subset_coordinator"
  expectFixture st fx "resident.coordinator_tool_count" "13"
  expectFixture st fx "batches.max_items" (toString Resident.MAX_BATCH_ITEMS)
  expectFixture st fx "batches.max_item_bytes" (toString Resident.MAX_BATCH_ITEM_BYTES)
  expectFixtureTrue st fx "batches.idempotency.stable"
  expectFixtureTrue st fx "batches.idempotency.prefix"
  expectFixtureTrue st fx "batches.idempotency.different"
  expectFixtureBool st fx "batches.create.blank_goal"
    (Resident.createBatchModel "  " [{ key := "a", bytes := 1 }] == none)
  expectFixtureBool st fx "batches.create.no_items"
    (Resident.createBatchModel "g" [] == none)
  expectFixtureBool st fx "batches.create.too_many"
    (Resident.createBatchModel "g"
      (List.replicate 501 { key := "x", bytes := 0 }) == none)
  expectFixtureBool st fx "batches.create.oversize_item"
    (Resident.createBatchModel "g" [{ key := "big", bytes := 65537 }] == none)
  expectFixtureTrue st fx "batches.create.non_object_item"
  expectFixtureTrue st fx "batches.finish.invalid_status"
  expectFixtureTrue st fx "batches.finish.invalid_uuid"
  expectFixtureTrue st fx "batches.resolve.invalid_prefix"
  expectFixture st fx "handoffs.max_checks" (toString Resident.HANDOFF_MAX_CHECKS)
  expectFixture st fx "handoffs.interval_seconds" (toString Resident.HANDOFF_INTERVAL_SECONDS)
  check st "model.resident.handoff_operations_fixture"
    (Resident.HANDOFF_OPERATIONS ==
      ["harness.project.inspect", "harness.project.steer", "harness.project.submit"])
  expectFixture st fx "handoffs.operations"
    "harness.project.inspect,harness.project.steer,harness.project.submit"
  expectFixture st fx "desktop.keys.count" (toString Resident.desktopKeys.length)
  expectFixtureBool st fx "desktop.keys.has_return"
    (Resident.desktopKeys.contains "return" == true)
  expectFixtureBool st fx "desktop.action.valid"
    (Resident.validBundleId "com.example.App" && Resident.validControlLabel "Save")
  expectFixtureBool st fx "desktop.action.bad_bundle"
    (Resident.validBundleId "nodot" == false)
  expectFixtureBool st fx "desktop.action.blank_label"
    (Resident.validControlLabel "   " == false)
  expectFixtureTrue st fx "desktop.action.secret_label"
  expectFixtureBool st fx "desktop.action.too_long_bundle"
    (Resident.validBundleId ("com." ++ String.ofList (List.replicate 160 'a')) == false)
  expectFixtureBool st fx "desktop.seq.valid_open_read"
    (Resident.validDesktopSequence [.openAction, .read 100] == true)
  expectFixtureBool st fx "desktop.seq.valid_key"
    (Resident.validDesktopSequence [.key "return"] == true)
  expectFixtureBool st fx "desktop.seq.valid_click"
    (Resident.validDesktopSequence [.click 10 (-10)] == true)
  expectFixtureBool st fx "desktop.seq.valid_scroll"
    (Resident.validDesktopSequence [.scroll (-12)] == true)
  expectFixtureBool st fx "desktop.seq.valid_navigate"
    (Resident.validDesktopSequence [.navigate "https://example.test/path"] == true)
  expectFixtureBool st fx "desktop.seq.valid_type"
    (Resident.validDesktopSequence [.typeText "hello"] == true)
  expectFixtureBool st fx "desktop.seq.reject_empty"
    (Resident.validDesktopSequence [] == false)
  expectFixtureBool st fx "desktop.seq.reject_nine"
    (Resident.validDesktopSequence (List.replicate 9 Resident.DesktopStep.openAction) == false)
  expectFixtureBool st fx "desktop.seq.reject_read_not_last"
    (Resident.validDesktopSequence [.read 100, .openAction] == false)
  expectFixtureBool st fx "desktop.seq.reject_unknown_key"
    (Resident.validDesktopSequence [.key "cmd+s"] == false)
  expectFixtureBool st fx "desktop.seq.reject_click_bounds"
    (Resident.validDesktopSequence [.click 32769 0] == false)
  expectFixtureBool st fx "desktop.seq.reject_scroll_zero"
    (Resident.validDesktopSequence [.scroll 0] == false)
  expectFixtureBool st fx "desktop.seq.reject_wait_ms"
    (Resident.validDesktopSequence [.read 2501] == false)
  expectFixtureBool st fx "desktop.seq.reject_bad_url"
    (Resident.validDesktopSequence [.navigate "file:///etc/passwd"] == false)
  expectFixtureBool st fx "desktop.seq.reject_long_type"
    (Resident.validDesktopSequence
      [.typeText (String.ofList (List.replicate 241 'a'))] == false)
  expectFixtureTrue st fx "desktop.seq.reject_extra_step_key"

  expectFixture st fx "evidence.dedupe.kept_count"
    (toString (Projection.dedupeEvidence [evA, evA, evB, evBlank]).1.length)
  expectFixture st fx "evidence.dedupe.removed"
    (toString (Projection.dedupeEvidence [evA, evA, evB, evBlank]).2)
  let dedupedEvidence := Projection.dedupeEvidence [evA, evA, evB]
  expectFixtureBool st fx "evidence.select.zero_budget_keeps_all"
    (Projection.selectEvidence [evA, evB] 0 == ([evA, evB], 0))
  expectFixtureBool st fx "evidence.select.protected_over_budget"
    (Projection.selectEvidence [evProt, evSmall, evBig] 20 == ([evProt], 2))
  expectFixtureBool st fx "evidence.select.fallback_first"
    (Projection.selectEvidence [{ key := "big", tokens := 100 }] 10 ==
      ([{ key := "big", tokens := 100 }], 0))
  expectFixtureBool st fx "evidence.select.packs_later_smaller"
    (Projection.selectEvidence
      [{ key := "a", tokens := 6 }, { key := "b", tokens := 6 }, { key := "c", tokens := 4 }] 10 ==
      ([{ key := "a", tokens := 6 }, { key := "c", tokens := 4 }], 1))
  expectFixtureBool st fx "evidence.project.dedupe_zero_budget"
    (dedupedEvidence.2 == 1 &&
      Projection.selectEvidence dedupedEvidence.1 0 == (dedupedEvidence.1, 0))
  check st "conformance.evidence_near_dup_removed"
    ((lookup fx "evidence.near_dup.removed_count").getD "" == "1")
  expectFixtureTrue st fx "evidence.near_dup.protected_kept"

  expectFixtureBool st fx "request_projection.validate.ok"
    (Projection.validProjectionInput [pU1] [] 1 == true)
  expectFixtureTrue st fx "request_projection.validate.negative_budget"
  expectFixtureBool st fx "request_projection.validate.min_groups_zero"
    (Projection.validProjectionInput [pU1] [] 0 == false)
  expectFixtureBool st fx "request_projection.validate.duplicate_id"
    (Projection.validProjectionInput [pU1, pU1] [] 1 == false)
  expectFixtureTrue st fx "request_projection.validate.invalid_role"
  expectFixtureBool st fx "request_projection.validate.required_tool_calls"
    (Projection.validProjectionInput
      [{ id := "req", kind := .required, toolCalls := 1 }] [] 1 == false)
  expectFixtureBool st fx "request_projection.validate.tool_kind_required"
    (Projection.validProjectionInput
      [{ id := "toolr", role := .tool, kind := .required, hasToolCallId := true }] [] 1 == false)
  expectFixtureBool st fx "request_projection.validate.provider_required_unknown"
    (Projection.validProjectionInput [pU1] ["missing"] 1 == false)
  expectFixtureBool st fx "request_projection.fit.ok"
    ((Projection.projectRequestModel 1000 1 [pU1]).refused == false &&
      (Projection.projectRequestModel 1000 1 [pU1]).retained == [pU1])
  expectFixtureBool st fx "request_projection.refusal.floor_over_budget"
    ((Projection.projectRequestModel 5 1 [pReq]).refused == true &&
      (Projection.projectRequestModel 5 1 [pReq]).omittedCount == 1)
  expectFixtureBool st fx "request_projection.optional.latest_retained"
    (requestResult.refused == false &&
      requestResult.retained.any (fun u => u.id == "u2") == true)
  expectFixtureBool st fx "request_projection.optional.omission_reasons"
    (requestResult.refused == false && requestResult.omittedCount > 0 &&
      requestResult.retained.length + requestResult.omittedCount == requestMessages.length)
  expectFixtureBool st fx "request_projection.protected.retained"
    (protectedResult.refused == false &&
      protectedResult.retained.any (fun u => u.id == "prot") == true &&
      protectedResult.retained.any (fun u => u.id == "u2") == true)
  expectFixtureBool st fx "request_projection.working_set.instructions_retained"
    (wsResult.refused == false &&
      wsResult.retained.any (fun u => u.id == "old_user") == true &&
      wsResult.retained.any (fun u => u.id == "new_user") == true)
  expectFixture st fx "context_windows.default"
    (toString (Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown"))
  expectFixtureBool st fx "context_windows.unknown_default"
    (Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown-model-xyz" == 32000)
  expectFixtureBool st fx "context_windows.turn_budget_matches"
    (Projection.turnTokenBudgetModel ({} : Projection.WindowCatalog) "unknown-model-xyz" 1 ==
      Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown-model-xyz")
  expectFixtureTrue st fx "context_windows.provider_name"
  expectFixtureBool st fx "context_windows.default_positive"
    (0 < Projection.resolveWindow ({} : Projection.WindowCatalog) "unknown")

  expectFixtureBool st fx "tool_projection.load.accepted_rejected"
    ((Tooling.markToolsLoadedModel toolBase ["custom_tool", "missing"]).accepted ==
        ["custom_tool"] &&
      (Tooling.markToolsLoadedModel toolBase ["custom_tool", "missing"]).rejected ==
        ["missing"])
  expectFixtureBool st fx "tool_projection.load.becomes_visible"
    ((Tooling.visibleNames (Tooling.markToolsLoadedModel toolBase ["custom_tool"]).state).contains
      "custom_tool" == true)
  expectFixtureBool st fx "tool_projection.defer.accepted"
    ((Tooling.markToolsDeferredModel toolBase ["custom_tool", "missing"]).accepted ==
        ["custom_tool"] &&
      Tooling.visibleNames (Tooling.markToolsDeferredModel toolBase ["custom_tool"]).state ==
        Tooling.visibleNames toolBase)
  expectFixtureBool st fx "tool_projection.defer.not_visible"
    ((Tooling.visibleNames toolBase).contains "custom_tool" == false)
  expectFixtureBool st fx "tool_projection.allowlist.enforced"
    ((Tooling.markToolsLoadedModel toolRestricted ["custom_tool", "read_file"]).accepted ==
        ["read_file"] &&
      Tooling.visibleNames toolRestricted == ["read_file"])
  expectFixtureBool st fx "tool_projection.active.core_only"
    (Tooling.activeToolNames toolBase ["read_file", "custom_tool", "tool_load"] ==
      ["read_file", "tool_load"])
  expectFixtureBool st fx "tool_projection.active.fail_open_custom"
    (Tooling.activeToolNames toolBase ["custom_tool"] == ["custom_tool"])
  check st "conformance.tool_projection_compact_names"
    ((lookup fx "tool_projection.compact.names").getD "" == "true" &&
      (Tooling.compactToolDefs
        [{ name := "read_file", parameters := .obj schemaFs }, { name := "custom_tool" }]).map
        (fun d => d.name) == ["read_file", "custom_tool"])
  expectFixtureBool st fx "tool_projection.compact.desc_bounded"
    ((Tooling.compactDescriptionChars (List.replicate 400 'a') 80).length ≤ 80)
  expectFixtureBool st fx "tool_projection.compact.schema_constraints"
    ((match Tooling.schemaLookup "description" (Tooling.compactFields schemaFs) with
       | none => true
       | some _ => false) &&
     (match Tooling.schemaLookup "type" (Tooling.compactFields schemaFs) with
       | some (.scalar "object") => true
       | _ => false))
  expectFixtureTrue st fx "tool_projection.compact.original_immutable"
  expectFixtureBool st fx "tool_projection.compact_description.bound"
    ((Tooling.compactDescriptionChars (List.replicate 400 'a') 40).length ≤ 40)
  expectFixtureBool st fx "tool_surface.delegated_hidden_rules"
    (Tooling.surfaceAgentNames true false false
        (some ["read_file", "delegate", "resident_reply_worker", "learn_personality"])
        ["read_file", "delegate", "resident_reply_worker", "learn_personality"] ==
      ["read_file"])
  expectFixture st fx "self_model.counts.tools" (toString Tooling.canonicalCountsModel.tools)
  expectFixture st fx "self_model.counts.tool_groups"
    (toString Tooling.canonicalCountsModel.toolGroups)
  expectFixture st fx "self_model.counts.providers"
    (toString Tooling.canonicalCountsModel.providers)
  expectFixture st fx "self_model.counts.surfaces"
    (toString Tooling.canonicalCountsModel.surfaces)
  expectFixture st fx "self_model.counts.mechanisms"
    (toString Tooling.canonicalCountsModel.mechanisms)
  expectFixture st fx "self_model.counts.playbooks"
    (toString Tooling.canonicalCountsModel.playbooks)
  expectFixture st fx "self_model.counts.modes" (toString Tooling.canonicalCountsModel.modes)
  expectFixture st fx "self_model.counts.workflows"
    (toString Tooling.canonicalCountsModel.workflows)
  expectFixture st fx "self_model.counts.route_roles"
    (toString Tooling.canonicalCountsModel.routeRoles)
  expectFixture st fx "self_model.counts.agents" (toString Tooling.canonicalCountsModel.agents)
  expectFixture st fx "self_model.counts.specialist_agents"
    (toString Tooling.canonicalCountsModel.specialistAgents)
  expectFixture st fx "self_model.counts.core_agents"
    (toString Tooling.canonicalCountsModel.coreAgents)
  expectFixture st fx "self_model.counts.ui_skins"
    (toString Tooling.canonicalCountsModel.uiSkins)
  expectFixture st fx "self_model.counts.slash_commands"
    (toString Tooling.canonicalCountsModel.slashCommands)
  expectFixture st fx "self_model.counts.cli_commands"
    (toString Tooling.canonicalCountsModel.cliCommands)
  expectFixture st fx "self_model.counts.cli_groups"
    (toString Tooling.canonicalCountsModel.cliGroups)
  expectFixtureBool st fx "self_model.counts.agents_sum"
    (Tooling.canonicalCountsModel.agents ==
      Tooling.canonicalCountsModel.coreAgents + Tooling.canonicalCountsModel.specialistAgents)
  expectFixtureTrue st fx "catalog.summary.valid"
  expectFixtureBool st fx "catalog.unknown_rejected"
    (Tooling.catalogSectionValid Tooling.catalogTopSections "bogus-section" == false)
  let deepSectionsPresent : Bool :=
    Tooling.catalogSectionValid Tooling.catalogTopSections "all" &&
      Tooling.catalogSectionValid Tooling.catalogTopSections "deep"
  expectFixtureBool st fx "catalog.sections.deep_present" deepSectionsPresent
  expectFixtureTrue st fx "catalog.index.offered"
  expectFixtureTrue st fx "catalog.index.none"
  expectFixtureBool st fx "self_model.tool_entries.count"
    (Tooling.canonicalCountsModel.tools == 88)

  let t ← ST.Ref.get st
  IO.println s!"SUMMARY passed={t.passed} failed={t.failed}"
  pure (if t.failed == 0 then 0 else 1)
