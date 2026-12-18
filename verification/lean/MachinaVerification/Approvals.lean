import MachinaVerification.Basic

/-!
# Approval lifecycle and shared approval-service model

Pure model of `machina/permissions/store.py` (pending → resolved → approved →
claimed → completed/failed/cancelled; memory vs durable authority; expiry) and
`machina/core/approval_service.py` (ownership proof, verdict/grant validation).
PostgreSQL transactions, advisory locks, and wall-clock time are abstracted by
explicit booleans; their concrete behavior is covered by conformance fixtures
and the repository's database tests.
-/

namespace MachinaVerification.Approvals

inductive Status where
  | pending
  | approved
  | denied
  | cancelled
  | expired
  | claimed
  | completed
  | failed
  deriving DecidableEq, Repr, BEq

namespace Status
def isPending : Status → Bool
  | .pending => true
  | _ => false

def isApproved : Status → Bool
  | .approved => true
  | _ => false

def isClaimed : Status → Bool
  | .claimed => true
  | _ => false

def isTerminal : Status → Bool
  | .completed => true
  | .failed => true
  | .cancelled => true
  | .denied => true
  | .expired => true
  | _ => false
end Status

inductive Verdict where
  | approved
  | denied
  | cancelled
  | expired
  deriving DecidableEq, Repr, BEq

namespace Verdict
def toStatus : Verdict → Status
  | .approved => .approved
  | .denied => .denied
  | .cancelled => .cancelled
  | .expired => .expired

def isApproved : Verdict → Bool
  | .approved => true
  | _ => false
end Verdict

inductive GrantKind where
  | once
  | session
  deriving DecidableEq, Repr, BEq

inductive Outcome where
  | completed
  | failed
  | cancelled
  deriving DecidableEq, Repr, BEq

namespace Outcome
def toStatus : Outcome → Status
  | .completed => .completed
  | .failed => .failed
  | .cancelled => .cancelled
end Outcome

inductive ServiceError where
  | notFound
  | ownershipRequired
  | ownershipMismatch
  | invalidVerdict
  | invalidGrant
  | alreadyResolved
  deriving DecidableEq, Repr

/-- Approval record model. `expiresAt`:
- `some true`: approval has a future expiry (live);
- `some false`: approval expiry is past (expired);
- `none`: legacy row without `expires_at`, governed by `resolvedRecent`
  (resolved within one current TTL). -/
structure Record where
  status : Status := .pending
  consumed : Bool := false
  durable : Bool := false
  digest : String := ""
  sessionId : String := ""
  agentId : String := ""
  approvalId : String := ""
  expiresAt : Option Bool := none
  resolvedRecent : Bool := false
  deriving DecidableEq, Repr

/-- `_agent_principal`: agent principals can never resolve an approval. -/
def isAgentPrincipal (principal : String) : Bool :=
  principal.startsWith "agent:" || principal == "agent" || principal == "delegate-tool"

/-- `_approval_live`: fail closed on missing/past expiry; legacy rows require
a recent resolution within the TTL window. -/
def approvalLive (rec : Record) : Bool :=
  match rec.expiresAt with
  | some live => live
  | none => rec.resolvedRecent

/-- `store.resolve_decision` (human verdict on a pending, unconsumed record).
With durable origin and no database, local memory is never an authority. -/
def resolveDecision (db : Bool) (rec : Record) (verdict : Verdict)
    (principal : String) : Option Record :=
  if isAgentPrincipal principal then none
  else if !rec.status.isPending || rec.consumed then none
  else if principal == rec.agentId then none
  else if !db && rec.durable then none
  else
    some { rec with
      status := verdict.toStatus
      expiresAt := if verdict.isApproved then some true else none
      resolvedRecent := true }

/-- `store.claim_execution`: approved + live + exact digest/session/agent bound,
consumed exactly once. A durable-origin record cannot be claimed while the DB
is unavailable (fail closed). -/
def claimExecution (db : Bool) (rec : Record) (digest sessionId agentId : String) :
    Option Record :=
  if rec.status.isApproved && !rec.consumed && approvalLive rec &&
      rec.digest == digest && rec.sessionId == sessionId &&
      rec.agentId == agentId && agentId != "" && (db || !rec.durable) then
    some { rec with status := .claimed, consumed := true }
  else
    none

/-- `store.live_execution_claim` identity check: claimed + digest/session/agent
match; durable rows require the durable authority. (Resident-grant revocation
and worker-turn binding are additional DB-only conditions documented as
unmodeled.) -/
def liveClaim (db : Bool) (rec : Record) (digest sessionId agentId : String) : Bool :=
  rec.status.isClaimed && rec.digest == digest && rec.sessionId == sessionId &&
    rec.agentId == agentId && (db || !rec.durable)

/-- `store.complete_execution`: claimed → completed/failed/cancelled. -/
def completeExecution (db : Bool) (rec : Record) (outcome : Outcome) : Option Record :=
  if rec.status.isClaimed && (db || !rec.durable) then
    some { rec with status := outcome.toStatus }
  else
    none

-- ─── Shared ApprovalService validation ──────────────────────────────────────

def isBlankString (s : String) : Bool :=
  s.toList.all (fun c => c == ' ' || c == '\t' || c == '\n' || c == '\r')

/-- `ApprovalService.get_owned`: ownership proven against the stored session
binding; missing session fails closed. -/
def getOwned (rec : Option Record) (sessionId : Option String) :
    Except ServiceError Record :=
  match rec with
  | none => .error .notFound
  | some r =>
      match sessionId with
      | none => .error .ownershipRequired
      | some s =>
          if isBlankString s then .error .ownershipRequired
          else if s != r.sessionId then .error .ownershipMismatch
          else .ok r

def parseVerdict (raw : String) : Option Verdict :=
  if raw == "approved" then some .approved
  else if raw == "denied" then some .denied
  else if raw == "cancelled" then some .cancelled
  else if raw == "expired" then some .expired
  else none

/-- `ApprovalService.resolve` grant parsing: omitted/empty means `once`. -/
def parseGrant (raw : Option String) : Option GrantKind :=
  match raw with
  | none => some .once
  | some s =>
      if s == "" || s == "once" then some .once
      else if s == "session" then some .session
      else none

/-- Ordered validation done by the shared service before touching the store. -/
def validateResolve (rec : Option Record) (sessionId : Option String)
    (verdictRaw : String) (grantRaw : Option String) :
    Except ServiceError (Record × Verdict × GrantKind) :=
  match getOwned rec sessionId with
  | .error e => .error e
  | .ok r =>
      match parseVerdict verdictRaw with
      | none => .error .invalidVerdict
      | some v =>
          match parseGrant grantRaw with
          | none => .error .invalidGrant
          | some g => .ok (r, v, g)

-- ─── Universal lifecycle invariants ─────────────────────────────────────────

theorem resolve_agent_principal_none (db : Bool) (rec : Record) (v : Verdict)
    (p : String) (h : isAgentPrincipal p = true) :
    resolveDecision db rec v p = none := by
  simp [resolveDecision, h]

theorem resolve_only_pending_unconsumed (db : Bool) (rec : Record) (v : Verdict)
    (p : String) (hStatus : rec.status.isPending = false) :
    resolveDecision db rec v p = none := by
  simp [resolveDecision, hStatus]

theorem resolve_only_unconsumed (db : Bool) (rec : Record) (v : Verdict)
    (p : String) (hConsumed : rec.consumed = true) :
    resolveDecision db rec v p = none := by
  simp [resolveDecision, hConsumed]

theorem resolve_rejects_record_agent_id (db : Bool) (rec : Record) (v : Verdict) :
    resolveDecision db rec v rec.agentId = none := by
  unfold resolveDecision
  by_cases hp : isAgentPrincipal rec.agentId = true
  · simp [hp]
  · simp only [hp, Bool.false_eq_true, ite_false]
    by_cases hc : (!rec.status.isPending || rec.consumed) = true
    · simp [hc]
    · simp [hc]

theorem resolve_fail_closed_durable_without_db (rec : Record) (v : Verdict) (p : String)
    (hDurable : rec.durable = true) :
    resolveDecision false rec v p = none := by
  unfold resolveDecision
  by_cases hAgent : isAgentPrincipal p = true
  · simp [hAgent]
  · by_cases hState : (!rec.status.isPending || rec.consumed) = true
    · simp [hAgent, hState]
    · by_cases hSame : p = rec.agentId
      · simp [hAgent, hState, hSame]
      · simp [hAgent, hState, hSame, hDurable]

theorem resolve_result_status (db : Bool) (rec : Record) (v : Verdict) (p : String)
    (r : Record) (h : resolveDecision db rec v p = some r) :
    r.status = v.toStatus ∧ r.consumed = false := by
  unfold resolveDecision at h
  by_cases ha : isAgentPrincipal p = true
  · simp [ha] at h
  · by_cases hs : (!rec.status.isPending || rec.consumed) = true
    · simp [ha, hs] at h
    · by_cases hm : (p == rec.agentId) = true
      · simp [ha, hs, hm] at h
      · by_cases hd : (!db && rec.durable) = true
        · simp [ha, hs, hm, hd] at h
        · have haF : isAgentPrincipal p = false := by simpa using ha
          have hsF : (!rec.status.isPending || rec.consumed) = false := by simpa using hs
          have hmF : (p == rec.agentId) = false := by simpa using hm
          have hdF : (!db && rec.durable) = false := by simpa using hd
          have hcons : rec.consumed = false := by
            cases hc : rec.consumed <;> simp [hc] at hsF ⊢
          simp only [haF, hsF, hmF, hdF, Bool.false_eq_true, ite_false] at h
          injection h with hr
          subst hr
          exact ⟨rfl, hcons⟩

/-- A successful claim implies every guard held and marks the record consumed. -/
theorem claim_requires_approved_live_digest (db : Bool) (rec : Record)
    (digest sessionId agentId : String) (r : Record)
    (h : claimExecution db rec digest sessionId agentId = some r) :
    rec.status.isApproved = true ∧ rec.consumed = false ∧ approvalLive rec = true ∧
      rec.digest = digest ∧ rec.sessionId = sessionId ∧ rec.agentId = agentId ∧
      r.status = .claimed ∧ r.consumed = true := by
  unfold claimExecution at h
  split at h
  next hcond =>
    injection h with hr
    subst hr
    have hcond' : rec.status.isApproved = true ∧ rec.consumed = false ∧
        approvalLive rec = true ∧ (rec.digest == digest) = true ∧
        (rec.sessionId == sessionId) = true ∧ (rec.agentId == agentId) = true ∧
        (agentId != "") = true ∧ (db || !rec.durable) = true := by
      simpa [Bool.and_eq_true_iff, and_assoc] using hcond
    rcases hcond' with ⟨hs, hc, hl, hd, hsess, hag, _, _⟩
    exact ⟨hs, hc, hl, beq_iff_eq.mp hd, beq_iff_eq.mp hsess, beq_iff_eq.mp hag, rfl, rfl⟩
  · simp at h

/-- Claiming consumes the approval exactly once: a second claim can never win. -/
theorem claim_only_once (db : Bool) (rec : Record) (digest sessionId agentId : String)
    (claimed : Record)
    (h : claimExecution db rec digest sessionId agentId = some claimed) :
    claimExecution db claimed digest sessionId agentId = none := by
  have hp := claim_requires_approved_live_digest db rec digest sessionId agentId claimed h
  have hstatus : claimed.status = .claimed := hp.2.2.2.2.2.2.1
  unfold claimExecution
  rw [hstatus]
  rfl

/-- A claimed approval cannot be resolved or claimed again. -/
theorem no_resolve_after_claim (db : Bool) (rec : Record) (digest sessionId agentId : String)
    (claimed : Record) (v : Verdict) (p : String)
    (h : claimExecution db rec digest sessionId agentId = some claimed) :
    resolveDecision db claimed v p = none := by
  have hp := claim_requires_approved_live_digest db rec digest sessionId agentId claimed h
  have hCons : claimed.consumed = true := hp.2.2.2.2.2.2.2
  exact resolve_only_unconsumed db claimed v p hCons

/-- Claiming fails closed for durable-origin approvals when the database is
unavailable. -/
theorem claim_fail_closed_durable_without_db (rec : Record)
    (digest sessionId agentId : String) (hDurable : rec.durable = true) :
    claimExecution false rec digest sessionId agentId = none := by
  unfold claimExecution
  simp [hDurable]

/-- Claiming fails closed on any digest/session/agent mismatch or expiry. -/
theorem claim_rejects_expired (db : Bool) (rec : Record)
    (digest sessionId agentId : String) (hLive : approvalLive rec = false) :
    claimExecution db rec digest sessionId agentId = none := by
  unfold claimExecution
  simp [hLive]

/-- `live_execution_claim` requires the same identity binding as the claim. -/
theorem live_claim_requires_identity (db : Bool) (rec : Record)
    (digest sessionId agentId : String)
    (h : liveClaim db rec digest sessionId agentId = true) :
    rec.status = .claimed ∧ rec.digest = digest ∧ rec.sessionId = sessionId ∧
      rec.agentId = agentId := by
  unfold liveClaim at h
  simp only [Bool.and_eq_true] at h
  obtain ⟨⟨⟨⟨hs, hd⟩, hsess⟩, hag⟩, _⟩ := h
  refine ⟨?_, by simpa using hd, by simpa using hsess, by simpa using hag⟩
  unfold Status.isClaimed at hs
  split at hs <;> simp_all

/-- Completion requires the claimed state and never replays. -/
theorem complete_requires_claimed (db : Bool) (rec : Record) (out : Outcome) (r : Record)
    (h : completeExecution db rec out = some r) :
    rec.status.isClaimed = true ∧ r.status = out.toStatus := by
  unfold completeExecution at h
  split at h
  next hcond =>
    injection h with hr
    subst hr
    exact ⟨(Bool.and_eq_true_iff.mp hcond).1, rfl⟩
  · simp at h

theorem complete_fail_closed_durable_without_db (rec : Record) (out : Outcome)
    (hDurable : rec.durable = true) :
    completeExecution false rec out = none := by
  unfold completeExecution
  simp [hDurable]

theorem complete_only_from_claimed (db : Bool) (rec : Record) (out : Outcome)
    (hClaimed : rec.status.isClaimed = false) :
    completeExecution db rec out = none := by
  unfold completeExecution
  simp [hClaimed]

theorem complete_only_once (db : Bool) (rec : Record) (out : Outcome) (done : Record)
    (h : completeExecution db rec out = some done) :
    completeExecution db done out = none := by
  have hp := complete_requires_claimed db rec out done h
  unfold completeExecution
  have : done.status.isClaimed = false := by rw [hp.2]; cases out <;> rfl
  simp [this]

theorem complete_then_claim_none (db : Bool) (rec : Record) (out : Outcome)
    (digest sessionId agentId : String) (done : Record)
    (h : completeExecution db rec out = some done) :
    claimExecution db done digest sessionId agentId = none := by
  have hp := complete_requires_claimed db rec out done h
  unfold claimExecution
  have : done.status.isApproved = false := by rw [hp.2]; cases out <;> rfl
  simp [this]

/-- Legacy rows without `expires_at` fail closed unless resolved recently. -/
theorem legacy_expiry_requires_recent (rec : Record)
    (hExp : rec.expiresAt = none) (hOld : rec.resolvedRecent = false) :
    approvalLive rec = false := by
  simp [approvalLive, hExp, hOld]

theorem expired_record_not_live (rec : Record) (hExp : rec.expiresAt = some false) :
    approvalLive rec = false := by
  simp [approvalLive, hExp]

-- ─── Shared approval-service ownership and validation ───────────────────────

theorem get_owned_missing_record (sessionId : Option String) :
    getOwned none sessionId = .error .notFound := rfl

theorem get_owned_requires_session (rec : Record) :
    getOwned (some rec) none = .error .ownershipRequired := rfl

theorem get_owned_blank_session (rec : Record) (s : String) (hBlank : isBlankString s = true) :
    getOwned (some rec) (some s) = .error .ownershipRequired := by
  simp [getOwned, hBlank]

theorem get_owned_mismatch (rec : Record) (s : String)
    (hNe : s ≠ rec.sessionId) (hBlank : isBlankString s = false) :
    getOwned (some rec) (some s) = .error .ownershipMismatch := by
  simp [getOwned, hBlank, hNe]

theorem get_owned_ok_implies_match (rec r : Record) (sid : Option String)
    (h : getOwned (some rec) sid = .ok r) :
    r = rec ∧ ∃ s, sid = some s ∧ s = rec.sessionId := by
  unfold getOwned at h
  cases sid with
  | none => simp at h
  | some s =>
      have hbF : isBlankString s = false := by
        cases hb : isBlankString s <;> simp_all
      simp only [hbF, Bool.false_eq_true, ite_false] at h
      by_cases hm : s = rec.sessionId
      · have hne : (s != rec.sessionId) = false := by simp [hm]
        simp only [hne, ite_false] at h
        injection h with hr
        exact ⟨hr.symm, s, rfl, hm⟩
      · have hne : (s != rec.sessionId) = true := by simp [hm]
        simp only [hne, ite_true] at h
        simp at h

theorem validate_resolve_ok_requires_ownership (rec r : Record) (v : Verdict)
    (g : GrantKind) (sid : Option String) (verdictRaw : String)
    (grantRaw : Option String)
    (h : validateResolve (some rec) sid verdictRaw grantRaw = .ok (r, v, g)) :
    r = rec ∧ ∃ s, sid = some s ∧ s = rec.sessionId := by
  unfold validateResolve at h
  cases hg : getOwned (some rec) sid with
  | error e =>
      rw [hg] at h
      simp at h
  | ok r0 =>
      rw [hg] at h
      cases hv : parseVerdict verdictRaw with
      | none =>
          rw [hv] at h
          simp at h
      | some v0 =>
          rw [hv] at h
          cases hgr : parseGrant grantRaw with
          | none =>
              rw [hgr] at h
              simp at h
          | some g0 =>
              rw [hgr] at h
              injection h with hpair
              have hr0 : r0 = r := congrArg Prod.fst hpair
              have hown := get_owned_ok_implies_match rec r0 sid hg
              rw [← hr0]
              exact hown

theorem parse_verdict_valid_only (raw : String) (v : Verdict)
    (h : parseVerdict raw = some v) :
    raw = "approved" ∨ raw = "denied" ∨ raw = "cancelled" ∨ raw = "expired" := by
  unfold parseVerdict at h
  by_cases h1 : (raw == "approved") = true
  · simp only [h1, ite_true] at h
    injection h with hv
    exact Or.inl (beq_iff_eq.mp h1)
  · simp only [h1, Bool.false_eq_true, ite_false] at h
    by_cases h2 : (raw == "denied") = true
    · simp only [h2, ite_true] at h
      injection h with hv
      exact Or.inr (Or.inl (beq_iff_eq.mp h2))
    · simp only [h2, Bool.false_eq_true, ite_false] at h
      by_cases h3 : (raw == "cancelled") = true
      · simp only [h3, ite_true] at h
        injection h with hv
        exact Or.inr (Or.inr (Or.inl (beq_iff_eq.mp h3)))
      · simp only [h3, Bool.false_eq_true, ite_false] at h
        by_cases h4 : (raw == "expired") = true
        · simp only [h4, ite_true] at h
          injection h with hv
          exact Or.inr (Or.inr (Or.inr (beq_iff_eq.mp h4)))
        · simp only [h4, Bool.false_eq_true, ite_false] at h
          simp at h

theorem invalid_verdict_rejected (rec : Record) (sid : Option String) (raw : String)
    (g : Option String) (h : parseVerdict raw = none) :
    validateResolve (some rec) sid raw g =
      match getOwned (some rec) sid with
      | .error e => .error e
      | .ok _ => .error .invalidVerdict := by
  unfold validateResolve
  cases getOwned (some rec) sid <;> simp [h]

theorem invalid_grant_rejected (rec : Record) (sid : Option String) (raw : String)
    (g : Option String) (hv : parseVerdict raw = some .approved)
    (hg : parseGrant g = none) :
    validateResolve (some rec) sid raw g =
      match getOwned (some rec) sid with
      | .error e => .error e
      | .ok _ => .error .invalidGrant := by
  unfold validateResolve
  cases getOwned (some rec) sid <;> simp [hv, hg]

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def baseApproved : Record :=
  { status := .approved, consumed := false, durable := false, digest := "dig", sessionId := "s1", agentId := "harness", expiresAt := some true, resolvedRecent := true }

private def basePending : Record :=
  { status := .pending, consumed := false, durable := false, digest := "dig", sessionId := "s1", agentId := "harness" }

#guard resolveDecision true basePending .approved "http" == some { basePending with status := .approved, expiresAt := some true, resolvedRecent := true }
#guard resolveDecision true basePending .denied "http" == some { basePending with status := .denied, expiresAt := none, resolvedRecent := true }
#guard resolveDecision true basePending .approved "agent:child" == none
#guard resolveDecision true { basePending with status := .approved } .denied "http" == none
#guard resolveDecision true { basePending with consumed := true } .approved "http" == none
#guard resolveDecision false { basePending with durable := true } .approved "http" == none
#guard resolveDecision true { basePending with agentId := "http" } .approved "http" == none
#guard (claimExecution false baseApproved "dig" "s1" "harness") == some { baseApproved with status := .claimed, consumed := true }
#guard claimExecution false baseApproved "other" "s1" "harness" == none
#guard claimExecution false baseApproved "dig" "s2" "harness" == none
#guard claimExecution false baseApproved "dig" "s1" "other" == none
#guard claimExecution false { baseApproved with consumed := true } "dig" "s1" "harness" == none
#guard claimExecution false { baseApproved with expiresAt := some false } "dig" "s1" "harness" == none
#guard claimExecution true { baseApproved with durable := true } "dig" "s1" "harness" == some { baseApproved with durable := true, status := .claimed, consumed := true }
#guard claimExecution false { baseApproved with durable := true } "dig" "s1" "harness" == none
#guard claimExecution false { baseApproved with expiresAt := none, resolvedRecent := false } "dig" "s1" "harness" == none
#guard claimExecution false { baseApproved with expiresAt := none, resolvedRecent := true } "dig" "s1" "harness" == some { baseApproved with expiresAt := none, resolvedRecent := true, status := .claimed, consumed := true }
#guard completeExecution false { baseApproved with status := .claimed, consumed := true } .completed == some { baseApproved with status := .completed, consumed := true }
#guard completeExecution false baseApproved .completed == none
#guard completeExecution false { baseApproved with status := .claimed, consumed := true, durable := true } .failed == none
#guard liveClaim false { baseApproved with status := .claimed, consumed := true } "dig" "s1" "harness" == true
#guard liveClaim false { baseApproved with status := .claimed, consumed := true, durable := true } "dig" "s1" "harness" == false
private def isErrReq (e : Except ServiceError Record) : Bool :=
  match e with | .error .ownershipRequired => true | _ => false

private def isErrMismatch (e : Except ServiceError Record) : Bool :=
  match e with | .error .ownershipMismatch => true | _ => false

private def isOkRec (r : Record) (e : Except ServiceError Record) : Bool :=
  match e with | .ok x => x == r | _ => false

private def isErrInvalidVerdict (e : Except ServiceError (Record × Verdict × GrantKind)) : Bool :=
  match e with | .error .invalidVerdict => true | _ => false

private def isErrInvalidGrant (e : Except ServiceError (Record × Verdict × GrantKind)) : Bool :=
  match e with | .error .invalidGrant => true | _ => false

private def isOkResolve (e : Except ServiceError (Record × Verdict × GrantKind)) : Bool :=
  match e with | .ok (r, v, g) => r == basePending && v == .approved && g == .session | _ => false

#guard isErrReq (getOwned (some basePending) none)
#guard isErrReq (getOwned (some basePending) (some "  "))
#guard isErrMismatch (getOwned (some basePending) (some "other"))
#guard isOkRec basePending (getOwned (some basePending) (some "s1"))
#guard parseVerdict "approved" == some .approved
#guard parseVerdict "Approved" == none
#guard parseVerdict "maybe" == none
#guard parseGrant none == some .once
#guard parseGrant (some "session") == some .session
#guard parseGrant (some "always") == none
#guard isOkResolve (validateResolve (some basePending) (some "s1") "approved" (some "session"))
#guard isErrInvalidVerdict (validateResolve (some basePending) (some "s1") "bogus" none)
#guard isErrInvalidGrant (validateResolve (some basePending) (some "s1") "approved" (some "bogus"))

end MachinaVerification.Approvals
