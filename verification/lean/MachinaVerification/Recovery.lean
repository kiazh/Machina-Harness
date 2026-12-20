import MachinaVerification.Basic

/-!
# Restart and recovery deterministic kernels

Pure models of:
- `machina/core/recovery.py`: claim reconciliation decisions (live claims are
  never released; dead-instance/expired claims release; turn release appends
  one interruption marker, cancels pending approvals, and preserves queued
  steering; reconciliation is idempotent).
- Agent/RPC-requested restart loop guard: pending request, cooldown, and hourly
  request limit decisions.

PostgreSQL row locks, PID/start-marker liveness probes, transcript writes,
approval store updates, and the UI process restart are unmodeled runtime/IO
boundaries covered by repository tests.
-/

namespace MachinaVerification.Recovery

-- ─── Claim reconciliation ───────────────────────────────────────────────────

inductive ClaimKind where
  | none
  | mutation
  | turn
  deriving DecidableEq, Repr

structure Claim where
  owner : Option String := none
  kind : ClaimKind := .none
  expired : Bool := false
  holderDead : Bool := false
  holderIsSelf : Bool := false
  deriving DecidableEq, Repr

inductive RecoveryAction where
  | keep
  | releaseMutation
  | releaseTurn
  deriving DecidableEq, Repr

/-- Decide whether a session claim may be reclaimed. A live self claim or a
live non-expired claim owned by another process is never released. -/
def decideClaimModel (claim : Claim) : RecoveryAction :=
  match claim.owner with
  | none => .keep
  | some _ =>
      if claim.holderIsSelf then .keep
      else if claim.holderDead || claim.expired then
        match claim.kind with
        | .turn => .releaseTurn
        | .mutation => .releaseMutation
        | .none => .releaseMutation
      else .keep

theorem decideClaim_none_kept (kind : ClaimKind) (expired dead self : Bool) :
    decideClaimModel
      { owner := none, kind := kind, expired := expired, holderDead := dead,
        holderIsSelf := self } = .keep := rfl

theorem decideClaim_self_kept (claim : Claim) (hSelf : claim.holderIsSelf = true) :
    decideClaimModel claim = .keep := by
  unfold decideClaimModel
  cases claim.owner with
  | none => rfl
  | some _ => simp [hSelf]

theorem decideClaim_live_kept (claim : Claim) (o : String) (hOwner : claim.owner = some o)
    (hSelf : claim.holderIsSelf = false) (hDead : claim.holderDead = false)
    (hExpired : claim.expired = false) :
    decideClaimModel claim = .keep := by
  unfold decideClaimModel
  rw [hOwner]
  simp [hSelf, hDead, hExpired]

theorem decideClaim_dead_turn_releases (claim : Claim) (o : String)
    (hOwner : claim.owner = some o) (hSelf : claim.holderIsSelf = false)
    (hDead : claim.holderDead = true) (hKind : claim.kind = .turn) :
    decideClaimModel claim = .releaseTurn := by
  unfold decideClaimModel
  rw [hOwner]
  simp [hSelf, hDead, hKind]

theorem decideClaim_expired_turn_releases (claim : Claim) (o : String)
    (hOwner : claim.owner = some o) (hSelf : claim.holderIsSelf = false)
    (hDead : claim.holderDead = false) (hExpired : claim.expired = true)
    (hKind : claim.kind = .turn) :
    decideClaimModel claim = .releaseTurn := by
  unfold decideClaimModel
  rw [hOwner]
  simp [hSelf, hDead, hExpired, hKind]

theorem decideClaim_dead_mutation_releases (claim : Claim) (o : String)
    (hOwner : claim.owner = some o) (hSelf : claim.holderIsSelf = false)
    (hDead : claim.holderDead = true) (hKind : claim.kind = .mutation) :
    decideClaimModel claim = .releaseMutation := by
  unfold decideClaimModel
  rw [hOwner]
  simp [hSelf, hDead, hKind]

structure SessionRecoveryState where
  claim : Claim := {}
  interruptedMarker : Nat := 0
  pendingApprovals : Nat := 0
  queuedSteering : Nat := 0
  deriving DecidableEq, Repr

structure ReconcileResult where
  state : SessionRecoveryState
  action : RecoveryAction := .keep
  markerAdded : Bool := false
  approvalsCancelled : Nat := 0
  deriving DecidableEq, Repr

def clearedClaim (_claim : Claim) : Claim :=
  { owner := none, kind := .none, expired := false, holderDead := false,
    holderIsSelf := false }

theorem decideClaim_cleared (claim : Claim) :
    decideClaimModel (clearedClaim claim) = .keep := rfl

def reconcileModel (st : SessionRecoveryState) : ReconcileResult :=
  match decideClaimModel st.claim with
  | .keep => { state := st, action := .keep }
  | .releaseMutation =>
      { state := { st with claim := clearedClaim st.claim, pendingApprovals := 0 },
        action := .releaseMutation,
        markerAdded := false,
        approvalsCancelled := st.pendingApprovals }
  | .releaseTurn =>
      { state := { st with claim := clearedClaim st.claim,
                              interruptedMarker := st.interruptedMarker + 1,
                              pendingApprovals := 0 },
        action := .releaseTurn,
        markerAdded := true,
        approvalsCancelled := st.pendingApprovals }

private theorem reconcileModel_keep (st : SessionRecoveryState)
    (h : decideClaimModel st.claim = .keep) :
    reconcileModel st = { state := st, action := .keep } := by
  unfold reconcileModel
  rw [h]

private theorem reconcileModel_mutation (st : SessionRecoveryState)
    (h : decideClaimModel st.claim = .releaseMutation) :
    reconcileModel st =
      { state := { st with claim := clearedClaim st.claim, pendingApprovals := 0 },
        action := .releaseMutation, markerAdded := false,
        approvalsCancelled := st.pendingApprovals } := by
  unfold reconcileModel
  rw [h]

private theorem reconcileModel_turn (st : SessionRecoveryState)
    (h : decideClaimModel st.claim = .releaseTurn) :
    reconcileModel st =
      { state := { st with claim := clearedClaim st.claim,
                              interruptedMarker := st.interruptedMarker + 1,
                              pendingApprovals := 0 },
        action := .releaseTurn, markerAdded := true,
        approvalsCancelled := st.pendingApprovals } := by
  unfold reconcileModel
  rw [h]

theorem reconcile_self_unchanged (st : SessionRecoveryState)
    (hSelf : st.claim.holderIsSelf = true) :
    reconcileModel st = { state := st, action := .keep } := by
  exact reconcileModel_keep st (decideClaim_self_kept st.claim hSelf)

theorem reconcile_live_unchanged (st : SessionRecoveryState) (o : String)
    (hOwner : st.claim.owner = some o) (hSelf : st.claim.holderIsSelf = false)
    (hDead : st.claim.holderDead = false) (hExpired : st.claim.expired = false) :
    reconcileModel st = { state := st, action := .keep } := by
  exact reconcileModel_keep st
    (decideClaim_live_kept st.claim o hOwner hSelf hDead hExpired)

theorem reconcile_dead_turn_properties (st : SessionRecoveryState) (o : String)
    (hOwner : st.claim.owner = some o) (hSelf : st.claim.holderIsSelf = false)
    (hDead : st.claim.holderDead = true) (hKind : st.claim.kind = .turn) :
    (reconcileModel st).action = .releaseTurn ∧
      (reconcileModel st).state.claim.owner = none ∧
      (reconcileModel st).state.interruptedMarker = st.interruptedMarker + 1 ∧
      (reconcileModel st).markerAdded = true ∧
      (reconcileModel st).state.pendingApprovals = 0 ∧
      (reconcileModel st).approvalsCancelled = st.pendingApprovals ∧
      (reconcileModel st).state.queuedSteering = st.queuedSteering := by
  have hAction := decideClaim_dead_turn_releases st.claim o hOwner hSelf hDead hKind
  rw [reconcileModel_turn st hAction]
  refine ⟨rfl, ?_, ?_, ?_, ?_, ?_, ?_⟩ <;> simp [clearedClaim]

theorem reconcile_preserves_steering (st : SessionRecoveryState) :
    (reconcileModel st).state.queuedSteering = st.queuedSteering := by
  unfold reconcileModel
  cases decideClaimModel st.claim <;> simp

theorem reconcile_release_clears_claim (st : SessionRecoveryState)
    (hRelease : decideClaimModel st.claim ≠ .keep) :
    (reconcileModel st).state.claim.owner = none := by
  unfold reconcileModel
  cases h : decideClaimModel st.claim with
  | keep => exact absurd h hRelease
  | releaseMutation => simp [clearedClaim]
  | releaseTurn => simp [clearedClaim]

theorem reconcile_idempotent (st : SessionRecoveryState) :
    reconcileModel (reconcileModel st).state =
      { state := (reconcileModel st).state, action := .keep } := by
  cases h : decideClaimModel st.claim with
  | keep =>
      rw [reconcileModel_keep st h]
      rw [reconcileModel_keep st h]
  | releaseMutation =>
      rw [reconcileModel_mutation st h]
      exact reconcileModel_keep _ (decideClaim_cleared st.claim)
  | releaseTurn =>
      rw [reconcileModel_turn st h]
      exact reconcileModel_keep _ (decideClaim_cleared st.claim)

#guard decideClaimModel
  { owner := some "turn:x:y", kind := .turn, expired := false, holderDead := false,
    holderIsSelf := false } = .keep
#guard decideClaimModel
  { owner := some "turn:x:y", kind := .turn, expired := false, holderDead := true,
    holderIsSelf := false } = .releaseTurn
#guard decideClaimModel
  { owner := some "turn:x:y", kind := .turn, expired := true, holderDead := false,
    holderIsSelf := true } = .keep
#guard decideClaimModel
  { owner := some "mutation:a", kind := .mutation, expired := true, holderDead := false,
    holderIsSelf := false } = .releaseMutation
#guard (reconcileModel
  { claim := { owner := some "turn:x:y", kind := .turn, holderDead := true },
    interruptedMarker := 0, pendingApprovals := 2, queuedSteering := 1 }).state.interruptedMarker == 1
#guard (reconcileModel
  { claim := { owner := some "turn:x:y", kind := .turn, holderDead := true },
    interruptedMarker := 0, pendingApprovals := 2, queuedSteering := 1 }).state.queuedSteering == 1

-- ─── Agent/RPC restart request loop guard ───────────────────────────────────

def RESTART_COOLDOWN_SECONDS : Nat := 120
def MAX_RESTART_REQUESTS_PER_HOUR : Nat := 3

structure RestartGuard where
  pending : Bool := false
  lastRequestAgo : Option Nat := none
  requestsLastHour : Nat := 0
  deriving DecidableEq, Repr

inductive RestartDecision where
  | allow
  | denyPending
  | denyLimit
  | denyCooldown
  deriving DecidableEq, Repr

def decideRestartModel (g : RestartGuard) : RestartDecision :=
  if g.pending then .denyPending
  else if g.requestsLastHour >= MAX_RESTART_REQUESTS_PER_HOUR then .denyLimit
  else
    match g.lastRequestAgo with
    | some ago => if ago < RESTART_COOLDOWN_SECONDS then .denyCooldown else .allow
    | none => .allow

theorem restart_pending_denied (g : RestartGuard) (h : g.pending = true) :
    decideRestartModel g = .denyPending := by
  unfold decideRestartModel; simp [h]

theorem restart_limit_denied (g : RestartGuard) (hPending : g.pending = false)
    (hLimit : g.requestsLastHour >= MAX_RESTART_REQUESTS_PER_HOUR) :
    decideRestartModel g = .denyLimit := by
  unfold decideRestartModel; simp [hPending, hLimit]

theorem restart_cooldown_denied (g : RestartGuard) (ago : Nat)
    (hPending : g.pending = false)
    (hLimit : ¬ g.requestsLastHour >= MAX_RESTART_REQUESTS_PER_HOUR)
    (hLast : g.lastRequestAgo = some ago) (hAgo : ago < RESTART_COOLDOWN_SECONDS) :
    decideRestartModel g = .denyCooldown := by
  unfold decideRestartModel
  simp [hPending, hLimit, hLast, hAgo]

theorem restart_allowed_after_cooldown (g : RestartGuard) (ago : Nat)
    (hPending : g.pending = false)
    (hLimit : ¬ g.requestsLastHour >= MAX_RESTART_REQUESTS_PER_HOUR)
    (hLast : g.lastRequestAgo = some ago)
    (hAgo : ¬ ago < RESTART_COOLDOWN_SECONDS) :
    decideRestartModel g = .allow := by
  unfold decideRestartModel
  simp [hPending, hLimit, hLast, hAgo]

theorem restart_first_allowed (g : RestartGuard) (hPending : g.pending = false)
    (hLimit : ¬ g.requestsLastHour >= MAX_RESTART_REQUESTS_PER_HOUR)
    (hNone : g.lastRequestAgo = none) :
    decideRestartModel g = .allow := by
  unfold decideRestartModel; simp [hPending, hLimit, hNone]

#guard decideRestartModel { pending := true, requestsLastHour := 0 } = .denyPending
#guard decideRestartModel
  { pending := false, lastRequestAgo := some 30, requestsLastHour := 1 } = .denyCooldown
#guard decideRestartModel
  { pending := false, lastRequestAgo := some 120, requestsLastHour := 1 } = .allow
#guard decideRestartModel
  { pending := false, lastRequestAgo := some 500, requestsLastHour := 3 } = .denyLimit
#guard decideRestartModel
  { pending := false, lastRequestAgo := none, requestsLastHour := 0 } = .allow

end MachinaVerification.Recovery
