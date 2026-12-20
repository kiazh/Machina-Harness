import MachinaVerification.Basic

/-!
# Work Receipt v0.1 verification predicates

Pure models of the deterministic kernels in `machina/receipts/rules.py` and
`machina/receipts/verify.py`:

- provenance honesty / wrapper labels / verifier-evaluated re-execution
- file hash + diff binding and coverage-gap detection
- approval digest → one-shot claim → action binding (replay, expiry, scope,
  self-approval, grant revocation) and artifact hash binding
- check-on-final-diff, tamper flags, and test-edit scope rules
- mandatory limit disclosures / false-complete rejection
- policy gate (provenance, required checks, unsandboxed cap, cost, models,
  component hashes, approvals, limits) and base-branch policy source

PostgreSQL rows, filesystem hashing, Ed25519/Sigstore cryptography, git,
subprocess re-execution, and network isolation are runtime/IO boundaries
covered by Python tests and conformance fixtures, not proved here.
-/

namespace MachinaVerification.WorkReceipts

-- ─── provenance ─────────────────────────────────────────────────────────────

inductive Provenance where
  | runtimeBound
  | observedHook
  | reexecuted
  | selfReported
  deriving DecidableEq, Repr

def provenanceHonest (level : Provenance) (producerName capture : String) : Bool :=
  match level with
  | .runtimeBound => producerName == "machina" && capture == "turn_lifecycle"
  | .observedHook =>
      capture == "process_wrap" || capture == "hook_events" ||
        capture == "git_observed" || capture == "observed_hook"
  | .reexecuted => false
  | .selfReported =>
      capture == "external_manifest" || capture == "agent_declared" ||
        capture == "self_reported"

theorem provenanceHonest_runtime_bound_capture (name capture : String)
    (h : provenanceHonest .runtimeBound name capture = true) :
    name = "machina" ∧ capture = "turn_lifecycle" := by
  unfold provenanceHonest at h
  simp_all

theorem provenanceHonest_observed_not_runtime (name capture : String)
    (h : provenanceHonest .observedHook name capture = true) :
    provenanceHonest .runtimeBound name capture = false := by
  unfold provenanceHonest at h ⊢
  cases h1 : (name == "machina") <;> cases h2 : (capture == "turn_lifecycle") <;> simp_all

theorem provenanceHonest_reexecuted_false (name capture : String) :
    provenanceHonest .reexecuted name capture = false := rfl

def wrapProvenance (observed selfReported : Bool) : Provenance :=
  if observed then .observedHook else if selfReported then .selfReported else .selfReported

theorem wrapProvenance_not_runtimeBound (observed selfReported : Bool) :
    wrapProvenance observed selfReported ≠ .runtimeBound := by
  unfold wrapProvenance
  cases observed <;> cases selfReported <;> decide

theorem wrapProvenance_observed (selfReported : Bool) :
    wrapProvenance true selfReported = .observedHook := by
  unfold wrapProvenance; rfl

theorem wrapProvenance_self (selfReported : Bool) :
    wrapProvenance false selfReported = .selfReported := by
  unfold wrapProvenance
  cases selfReported <;> rfl

def effectiveProvenance (base : Provenance) (reexecuted : Bool) : Provenance :=
  if reexecuted then .reexecuted else base

theorem effectiveProvenance_reexecuted (base : Provenance) :
    effectiveProvenance base true = .reexecuted := by
  unfold effectiveProvenance; rfl

theorem effectiveProvenance_not_reexecuted (base : Provenance) :
    effectiveProvenance base false = base := by
  unfold effectiveProvenance; rfl

def provenanceAllowed (level : Provenance) : List Provenance → Bool
  | [] => false
  | x :: xs => if x = level then true else provenanceAllowed level xs

theorem provenanceAllowed_iff (level : Provenance) (allowed : List Provenance) :
    provenanceAllowed level allowed = true ↔ level ∈ allowed := by
  induction allowed with
  | nil => simp [provenanceAllowed]
  | cons x xs ih =>
      unfold provenanceAllowed
      by_cases hx : x = level
      · simp [hx]
      · have hne : level ≠ x := fun h => hx h.symm
        simp [hx, ih, hne]

-- ─── file hash / diff binding and coverage gaps ─────────────────────────────

structure FileDigest where
  path : String
  beforeHash : Option String
  afterHash : Option String
  binary : Bool := false
  sizeAfter : Nat := 0
  deriving DecidableEq, Repr

/-- Every receipt file entry must match an actual changed file's path and
before/after hashes. -/
def hashesMatch (receipt actual : List FileDigest) : Bool :=
  receipt.all (fun r =>
    actual.any (fun a => a.path == r.path && a.beforeHash == r.beforeHash &&
      a.afterHash == r.afterHash))

theorem hashesMatch_sound {receipt actual : List FileDigest} {r : FileDigest}
    (h : hashesMatch receipt actual = true) (hr : r ∈ receipt) :
    ∃ a ∈ actual, a.path = r.path ∧ a.beforeHash = r.beforeHash ∧ a.afterHash = r.afterHash := by
  unfold hashesMatch at h
  have hall := List.all_eq_true.mp h r hr
  rw [List.any_eq_true] at hall
  obtain ⟨a, ha, hpred⟩ := hall
  refine ⟨a, ha, ?_⟩
  simp only [Bool.and_eq_true, beq_iff_eq] at hpred
  exact ⟨hpred.1.1, hpred.1.2, hpred.2⟩

theorem hashesMatch_empty_receipt (actual : List FileDigest) :
    hashesMatch [] actual = true := rfl

/-- Paths actually changed vs base that are not listed by the receipt. -/
def coverageGaps (receipt actual : List String) : List String :=
  actual.filter (fun p => !receipt.contains p)

theorem mem_coverageGaps {receipt actual : List String} {p : String} :
    p ∈ coverageGaps receipt actual ↔ p ∈ actual ∧ p ∉ receipt := by
  unfold coverageGaps
  constructor
  · intro h
    have hf := List.mem_filter.mp h
    refine ⟨hf.1, ?_⟩
    intro hc
    have hc' : receipt.contains p = true := List.contains_iff_mem.mpr hc
    have h2 := hf.2
    rw [hc'] at h2
    simp at h2
  · intro h
    apply List.mem_filter.mpr
    refine ⟨h.1, ?_⟩
    have hc : receipt.contains p = false := by
      cases hb : receipt.contains p with
      | false => rfl
      | true => exact absurd (List.contains_iff_mem.mp hb) h.2
    simp
    exact h.2

theorem coverageGaps_sound {receipt actual : List String} {p : String}
    (h : p ∈ coverageGaps receipt actual) : p ∈ actual ∧ p ∉ receipt :=
  (mem_coverageGaps).mp h

theorem coverageGaps_nil_iff (receipt actual : List String) :
    coverageGaps receipt actual = [] ↔ ∀ p, p ∈ actual → p ∈ receipt := by
  constructor
  · intro h p hp
    by_cases hin : p ∈ receipt
    · exact hin
    · have hgap : p ∈ coverageGaps receipt actual := (mem_coverageGaps).mpr ⟨hp, hin⟩
      rw [h] at hgap
      simp at hgap
  · intro h
    cases hg : coverageGaps receipt actual with
    | nil => rfl
    | cons p rest =>
        have hpm : p ∈ coverageGaps receipt actual := by rw [hg]; simp
        exact absurd (h p (coverageGaps_sound hpm).1) (coverageGaps_sound hpm).2

/-- Binding predicate: stored hashes equal recomputed ones, actual diff hash
equals the receipt diff hash, and no unreceipted file exists. -/
def diffBindingOk (storedHash recomputedHash : String) (receipt actual : List FileDigest) : Bool :=
  (storedHash == recomputedHash) && hashesMatch receipt actual &&
    coverageGaps (receipt.map FileDigest.path) (actual.map FileDigest.path) == []

theorem diffBindingOk_implies_hash_equal {storedH recomputedH : String}
    {receipt actual : List FileDigest}
    (h : diffBindingOk storedH recomputedH receipt actual = true) :
    storedH = recomputedH := by
  unfold diffBindingOk at h
  simp_all

theorem diffBindingOk_implies_hashes_match {storedH recomputedH : String}
    {receipt actual : List FileDigest}
    (h : diffBindingOk storedH recomputedH receipt actual = true) :
    hashesMatch receipt actual = true := by
  unfold diffBindingOk at h
  simp_all

theorem diffBindingOk_implies_no_gap {storedH recomputedH : String}
    {receipt actual : List FileDigest}
    (h : diffBindingOk storedH recomputedH receipt actual = true) :
    ∀ p, p ∈ actual.map FileDigest.path → p ∈ receipt.map FileDigest.path := by
  unfold diffBindingOk at h
  have hnil : coverageGaps (receipt.map FileDigest.path) (actual.map FileDigest.path) = [] := by
    simp_all
  exact (coverageGaps_nil_iff _ _).mp hnil

theorem diffBindingOk_implies_after_hash_match {storedH recomputedH : String}
    {receipt actual : List FileDigest} {r : FileDigest}
    (h : diffBindingOk storedH recomputedH receipt actual = true) (hr : r ∈ receipt) :
    ∃ a ∈ actual, a.path = r.path ∧ a.afterHash = r.afterHash := by
  obtain ⟨a, ha, hp, _hb, hf⟩ :=
    hashesMatch_sound (diffBindingOk_implies_hashes_match h) hr
  exact ⟨a, ha, hp, hf⟩

-- ─── approvals, grants, artifacts ──────────────────────────────────────────

structure Approval where
  approvalId : String
  digest : String
  status : String
  consumed : Bool
  claimCount : Nat
  principal : String
  agentId : String
  resolvedAt : Nat
  expiresAt : Nat
  proposalArgv : List String
  deriving DecidableEq, Repr

structure Action where
  approvalId : String := ""
  approvalDigest : String := ""
  argv : List String := []
  executedAt : Nat := 0
  authority : String := "mode"
  grantId : String := ""
  grantRevoked : Bool := false
  grantCapability : String := ""
  grantOperation : String := ""
  deriving DecidableEq, Repr

def approvalStatusOk (status : String) : Bool :=
  status == "claimed" || status == "completed" || status == "failed"

def principalIsAgent (principal agentId : String) : Bool :=
  principal.startsWith "agent:" || principal == agentId

def approvalValidFor (action : Action) (ap : Approval) : Bool :=
  ap.approvalId == action.approvalId && ap.digest == action.approvalDigest &&
    approvalStatusOk ap.status && ap.consumed && ap.claimCount == 1 &&
    !principalIsAgent ap.principal ap.agentId &&
    ap.resolvedAt ≤ ap.expiresAt && action.executedAt ≥ ap.resolvedAt &&
    action.executedAt ≤ ap.expiresAt &&
    ap.proposalArgv == action.argv

theorem approvalValidFor_digest {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) : ap.digest = a.approvalDigest := by
  unfold approvalValidFor at h
  simp_all

theorem approvalValidFor_not_self_approved {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) :
    principalIsAgent ap.principal ap.agentId = false := by
  unfold approvalValidFor at h
  simp_all

theorem approvalValidFor_not_expired {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) : a.executedAt ≤ ap.expiresAt := by
  unfold approvalValidFor at h
  simp_all [decide_eq_true_eq]

theorem approvalValidFor_scope {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) : ap.proposalArgv = a.argv := by
  unfold approvalValidFor at h
  simp_all

theorem approvalValidFor_consumed {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) : ap.consumed = true := by
  unfold approvalValidFor at h
  simp_all

theorem approvalValidFor_claim_once {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) : ap.claimCount = 1 := by
  unfold approvalValidFor at h
  simp_all

theorem approvalValidFor_expiry_order {a : Action} {ap : Approval}
    (h : approvalValidFor a ap = true) : ap.resolvedAt ≤ ap.expiresAt := by
  unfold approvalValidFor at h
  simp_all [decide_eq_true_eq]

/-- Find the first approval with the action's id. -/
def findApproval (id : String) : List Approval → Option Approval
  | [] => none
  | ap :: rest => if ap.approvalId == id then some ap else findApproval id rest

theorem findApproval_mem {id : String} {approvals : List Approval} {ap : Approval}
    (h : findApproval id approvals = some ap) : ap ∈ approvals := by
  induction approvals with
  | nil => simp [findApproval] at h
  | cons x rest ih =>
      simp only [findApproval] at h
      split at h
      · simp only [Option.some.injEq] at h
        subst h
        exact List.mem_cons_self
      · exact List.mem_cons_of_mem x (ih h)

def approvalBindingOk (actions : List Action) (approvals : List Approval) : Bool :=
  actions.all (fun a =>
    a.approvalId == "" ||
      match findApproval a.approvalId approvals with
      | none => false
      | some ap => approvalValidFor a ap)

theorem approvalBindingOk_found {actions : List Action} {approvals : List Approval}
    {a : Action} (h : approvalBindingOk actions approvals = true) (ha : a ∈ actions)
    (hne : a.approvalId ≠ "") :
    ∃ ap ∈ approvals, approvalValidFor a ap = true := by
  unfold approvalBindingOk at h
  have hall := List.all_eq_true.mp h a ha
  have hfalse : (a.approvalId == "") = false := by
    cases heq : (a.approvalId == "") with
    | false => rfl
    | true => exact absurd (beq_iff_eq.mp heq) hne
  rw [hfalse] at hall
  simp only [Bool.false_or] at hall
  cases hfind : findApproval a.approvalId approvals with
  | none =>
      rw [hfind] at hall
      simp at hall
  | some ap =>
      rw [hfind] at hall
      exact ⟨ap, findApproval_mem hfind, hall⟩

/-- Two-action replay predicate: an empty id never replays; equal nonempty ids do. -/
def noReplayPair (a b : Action) : Bool :=
  a.approvalId == "" || b.approvalId == "" || a.approvalId != b.approvalId

theorem noReplayPair_rejects_replay (a b : Action) (hne : a.approvalId ≠ "")
    (heq : a.approvalId = b.approvalId) : noReplayPair a b = false := by
  unfold noReplayPair
  have hb : b.approvalId ≠ "" := by rw [← heq]; exact hne
  simp [hb, heq]

theorem noReplayPair_distinct (a b : Action) (hne : a.approvalId ≠ b.approvalId) :
    noReplayPair a b = true := by
  unfold noReplayPair
  simp [hne]

/-- Grant authority check: revoked or out-of-scope grants fail. -/
def grantOk (action : Action) : Bool :=
  action.authority != "grant" ||
    (action.grantId != "" && !action.grantRevoked &&
      (action.grantCapability == "*" || action.grantCapability == "full" ||
        action.grantCapability == action.grantOperation))

theorem grantOk_revoked_rejected (a : Action) (hg : a.authority = "grant")
    (hr : a.grantRevoked = true) : grantOk a = false := by
  unfold grantOk
  simp [hg, hr]

theorem grantOk_scope_rejected (a : Action) (hg : a.authority = "grant")
    (hid : a.grantId = "g1") (hcap : a.grantCapability = "file.read")
    (hop : a.grantOperation = "process.exec") : grantOk a = false := by
  unfold grantOk
  simp [hg, hid, hcap, hop]

structure ArtifactRef where
  artifactId : String
  contentHash : String
  deriving DecidableEq, Repr

structure ActionArtifact where
  actionIndex : Nat
  artifactId : String
  contentHash : String
  deriving DecidableEq, Repr

def artifactBindingOk (refs : List ArtifactRef) (used : List ActionArtifact) : Bool :=
  used.all (fun u => refs.any (fun r => r.artifactId == u.artifactId &&
    r.contentHash == u.contentHash))

theorem artifactBindingOk_sound {refs : List ArtifactRef} {used : List ActionArtifact}
    {u : ActionArtifact} (h : artifactBindingOk refs used = true) (hu : u ∈ used) :
    ∃ r ∈ refs, r.artifactId = u.artifactId ∧ r.contentHash = u.contentHash := by
  unfold artifactBindingOk at h
  have hall := List.all_eq_true.mp h u hu
  rw [List.any_eq_true] at hall
  obtain ⟨r, hr, hpred⟩ := hall
  refine ⟨r, hr, ?_⟩
  simpa [Bool.and_eq_true, beq_iff_eq] using hpred

-- ─── checks on final diff + test edits ──────────────────────────────────────

structure Check where
  declared : Bool
  exitCode : Int
  result : String
  onFinalDiff : Bool
  completedAt : Nat
  finalDiffAt : Nat
  testsModified : Bool := false
  outsideScope : Bool := false
  skipped : Bool := false
  deriving DecidableEq, Repr

def checkValid (c : Check) : Bool :=
  (c.exitCode == 0) && (c.result == "pass") && c.onFinalDiff &&
    (c.completedAt ≥ c.finalDiffAt) && !c.testsModified && !c.outsideScope && !c.skipped

theorem checkValid_implies_passed {c : Check} (h : checkValid c = true) :
    c.exitCode = 0 ∧ c.result = "pass" := by
  unfold checkValid at h
  simp_all

theorem checkValid_implies_on_final {c : Check} (h : checkValid c = true) :
    c.onFinalDiff = true ∧ c.completedAt ≥ c.finalDiffAt := by
  unfold checkValid at h
  simp_all [decide_eq_true_eq]

theorem checkValid_implies_no_tamper {c : Check} (h : checkValid c = true) :
    c.testsModified = false ∧ c.outsideScope = false ∧ c.skipped = false := by
  unfold checkValid at h
  simp_all

theorem checkStale_rejected {c : Check} (hall : checkValid c = true)
    (hstale : c.completedAt < c.finalDiffAt) : False := by
  have hge := (checkValid_implies_on_final hall).2
  omega

def isTestPath (path : String) : Bool :=
  path.startsWith "tests/" || path.startsWith "test/" ||
    (path.splitOn "/").any (fun part => part.startsWith "test_" || part.endsWith "_test.py")

def testEditFlagged (policy path : String) (approved : List String) : Bool :=
  if !isTestPath path then false
  else if policy == "forbid" then true
  else if policy == "require_approval" then !approved.contains path
  else if policy == "allow" then false
  else true

theorem testEdit_forbid_flagged (path : String) (approved : List String)
    (ht : isTestPath path = true) : testEditFlagged "forbid" path approved = true := by
  unfold testEditFlagged
  simp [ht]

theorem testEdit_approved_allowed (path : String) (approved : List String)
    (hmem : path ∈ approved) :
    testEditFlagged "require_approval" path approved = false := by
  unfold testEditFlagged
  by_cases ht : isTestPath path = true
  · simp [ht, hmem]
  · simp [ht]

theorem testEdit_non_test_never_flagged (policy path : String) (approved : List String)
    (h : isTestPath path = false) : testEditFlagged policy path approved = false := by
  unfold testEditFlagged
  simp [h]

theorem testEdit_unapproved_rejected (path : String) (approved : List String)
    (ht : isTestPath path = true) (hnot : path ∉ approved) :
    testEditFlagged "require_approval" path approved = true := by
  unfold testEditFlagged
  simp [ht, hnot]

-- ─── disclosures / completeness ─────────────────────────────────────────────

structure Disclosure where
  omissions : Nat
  unknownCost : Bool
  coverageGapCount : Nat
  partialUsage : Bool
  limitsCount : Nat
  claimsComplete : Bool
  deriving DecidableEq, Repr

def completeFlags (d : Disclosure) : Bool :=
  d.omissions == 0 && !d.unknownCost && d.coverageGapCount == 0 && !d.partialUsage

def disclosureConsistent (d : Disclosure) : Bool :=
  d.limitsCount ≥ 3 && !(d.claimsComplete && !completeFlags d)

theorem disclosureConsistent_limits_present {d : Disclosure}
    (h : disclosureConsistent d = true) : d.limitsCount ≥ 3 := by
  unfold disclosureConsistent at h
  cases hdec : decide (d.limitsCount ≥ 3) with
  | false =>
      simp [hdec] at h
  | true => exact of_decide_eq_true hdec

theorem false_complete_rejected {d : Disclosure} (h : disclosureConsistent d = true)
    (hc : d.claimsComplete = true) : completeFlags d = true := by
  unfold disclosureConsistent at h
  cases hcf : completeFlags d with
  | true => rfl
  | false =>
      simp [hc, hcf] at h

theorem complete_with_omission_rejected (d : Disclosure)
    (homs : d.omissions = 1) (hc : d.claimsComplete = true)
    (hcons : disclosureConsistent d = true) : False := by
  have hf := false_complete_rejected hcons hc
  unfold completeFlags at hf
  simp [homs] at hf

-- ─── policy gate / base-branch policy ───────────────────────────────────────

structure GateInput where
  provenance : Provenance
  allowedProvenance : List Provenance
  declaredRequired : List String
  passedCheckCommands : List String
  unsandboxedActions : Nat
  maxUnsandboxed : Option Nat
  requireKnownCost : Bool
  costKnown : Bool
  modelsAllowed : Bool
  componentsAllowed : Bool
  approvalsOk : Bool
  limitsDisclosed : Bool
  basePolicyFromBaseRef : Bool
  baseCommitAncestor : Bool
  deriving DecidableEq, Repr

def policyGatePass (g : GateInput) : Bool :=
  provenanceAllowed g.provenance g.allowedProvenance &&
    g.declaredRequired.all (fun c => g.passedCheckCommands.contains c) &&
    (match g.maxUnsandboxed with
      | none => true
      | some limit => g.unsandboxedActions ≤ limit) &&
    (!g.requireKnownCost || g.costKnown) &&
    g.modelsAllowed && g.componentsAllowed && g.approvalsOk && g.limitsDisclosed &&
    g.basePolicyFromBaseRef && g.baseCommitAncestor

theorem policyGatePass_provenance_allowed {g : GateInput}
    (h : policyGatePass g = true) : g.provenance ∈ g.allowedProvenance := by
  unfold policyGatePass at h
  cases hp : provenanceAllowed g.provenance g.allowedProvenance with
  | false =>
      rw [hp] at h
      simp at h
  | true => exact (provenanceAllowed_iff _ _).mp hp

theorem policyGatePass_required_checks {g : GateInput}
    (h : policyGatePass g = true) : ∀ c ∈ g.declaredRequired, c ∈ g.passedCheckCommands := by
  intro c hc
  unfold policyGatePass at h
  cases hc_all : (g.declaredRequired.all (fun c => g.passedCheckCommands.contains c)) with
  | false =>
      rw [hc_all] at h
      simp at h
  | true =>
      have hc1 := List.all_eq_true.mp hc_all c hc
      exact List.contains_iff_mem.mp hc1

theorem policyGatePass_unsandboxed_bounded {g : GateInput}
    (h : policyGatePass g = true) {limit : Nat}
    (hmax : g.maxUnsandboxed = some limit) : g.unsandboxedActions ≤ limit := by
  unfold policyGatePass at h
  rw [hmax] at h
  cases hdec : decide (g.unsandboxedActions ≤ limit) with
  | false =>
      simp [hdec] at h
  | true => exact of_decide_eq_true hdec

theorem policyGatePass_cost_known {g : GateInput}
    (h : policyGatePass g = true) (hreq : g.requireKnownCost = true) : g.costKnown = true := by
  unfold policyGatePass at h
  rw [hreq] at h
  cases hck : g.costKnown with
  | false =>
      simp [hck] at h
  | true => rfl

theorem policyGatePass_models_and_components {g : GateInput}
    (h : policyGatePass g = true) : g.modelsAllowed = true ∧ g.componentsAllowed = true := by
  unfold policyGatePass at h
  cases hm : g.modelsAllowed with
  | false =>
      simp [hm] at h
  | true =>
      cases hcomp : g.componentsAllowed with
      | false =>
          simp [hm, hcomp] at h
      | true => exact ⟨rfl, rfl⟩

theorem policyGatePass_approvals_limits {g : GateInput}
    (h : policyGatePass g = true) : g.approvalsOk = true ∧ g.limitsDisclosed = true := by
  unfold policyGatePass at h
  cases hap : g.approvalsOk with
  | false =>
      simp [hap] at h
  | true =>
      cases hlim : g.limitsDisclosed with
      | false =>
          simp [hap, hlim] at h
      | true => exact ⟨rfl, rfl⟩

theorem policyGatePass_base_branch {g : GateInput}
    (h : policyGatePass g = true) :
    g.basePolicyFromBaseRef = true ∧ g.baseCommitAncestor = true := by
  unfold policyGatePass at h
  cases href : g.basePolicyFromBaseRef with
  | false =>
      simp [href] at h
  | true =>
      cases hanc : g.baseCommitAncestor with
      | false =>
          simp [href, hanc] at h
      | true => exact ⟨rfl, rfl⟩

/-- Base-branch policy source: policy must be loaded from the base ref and the
receipt base commit must be an ancestor of that ref's commit. -/
def baseBranchPolicyOk (policyRef baseBranch : String) (ancestor : Bool) : Bool :=
  (policyRef == baseBranch || policyRef == "refs/heads/" ++ baseBranch) && ancestor

theorem baseBranchPolicyOk_implies_ref (policyRef baseBranch : String) (ancestor : Bool)
    (h : baseBranchPolicyOk policyRef baseBranch ancestor = true) :
    policyRef = baseBranch ∨ policyRef = "refs/heads/" ++ baseBranch := by
  unfold baseBranchPolicyOk at h
  have h1 : (policyRef == baseBranch || policyRef == "refs/heads/" ++ baseBranch) = true := by
    simp_all
  rw [Bool.or_eq_true, beq_iff_eq, beq_iff_eq] at h1
  exact h1

theorem baseBranchPolicyOk_not_ancestor_rejected (policyRef baseBranch : String) :
    baseBranchPolicyOk policyRef baseBranch false = false := by
  unfold baseBranchPolicyOk
  simp

theorem baseBranchPolicyOk_wrong_ref_rejected (policyRef baseBranch : String)
    (h : policyRef ≠ baseBranch) (h2 : policyRef ≠ "refs/heads/" ++ baseBranch) :
    baseBranchPolicyOk policyRef baseBranch true = false := by
  unfold baseBranchPolicyOk
  have hne1 : (policyRef == baseBranch) = false := by
    cases heq : (policyRef == baseBranch) with
    | false => rfl
    | true => exact absurd (beq_iff_eq.mp heq) h
  have hne2 : (policyRef == "refs/heads/" ++ baseBranch) = false := by
    cases heq : (policyRef == "refs/heads/" ++ baseBranch) with
    | false => rfl
    | true => exact absurd (beq_iff_eq.mp heq) h2
  simp [hne1, hne2]

-- ─── executable model checks ────────────────────────────────────────────────

#guard provenanceHonest .runtimeBound "machina" "turn_lifecycle" == true
#guard provenanceHonest .runtimeBound "machina" "process_wrap" == false
#guard provenanceHonest .observedHook "machina" "process_wrap" == true
#guard wrapProvenance true true == .observedHook
#guard wrapProvenance false true == .selfReported
#guard effectiveProvenance .runtimeBound true == .reexecuted
#guard coverageGaps ["a.py"] ["a.py", "b.py"] == ["b.py"]
#guard coverageGaps ["a.py", "b.py"] ["a.py", "b.py"] == []
#guard (approvalValidFor
  { approvalId := "req-1", approvalDigest := "d1", argv := ["pytest", "-q"], executedAt := 10 }
  { approvalId := "req-1", digest := "d1", status := "completed", consumed := true,
    claimCount := 1, principal := "tui", agentId := "harness", resolvedAt := 5,
    expiresAt := 100, proposalArgv := ["pytest", "-q"] }) == true
#guard (approvalValidFor
  { approvalId := "req-1", approvalDigest := "d1", argv := ["pytest", "-q"], executedAt := 200 }
  { approvalId := "req-1", digest := "d1", status := "completed", consumed := true,
    claimCount := 1, principal := "tui", agentId := "harness", resolvedAt := 5,
    expiresAt := 100, proposalArgv := ["pytest", "-q"] }) == false
#guard noReplayPair { approvalId := "req-1" } { approvalId := "req-1" } == false
#guard checkValid
  { declared := true, exitCode := 0, result := "pass", onFinalDiff := true,
    completedAt := 10, finalDiffAt := 5 } == true
#guard checkValid
  { declared := true, exitCode := 0, result := "pass", onFinalDiff := true,
    completedAt := 4, finalDiffAt := 5 } == false
#guard testEditFlagged "forbid" "tests/test_app.py" [] == true
#guard testEditFlagged "require_approval" "tests/test_app.py" ["tests/test_app.py"] == false
#guard disclosureConsistent
  { omissions := 0, unknownCost := false, coverageGapCount := 0, partialUsage := false,
    limitsCount := 3, claimsComplete := true } == true
#guard disclosureConsistent
  { omissions := 1, unknownCost := false, coverageGapCount := 0, partialUsage := false,
    limitsCount := 3, claimsComplete := true } == false

end MachinaVerification.WorkReceipts
