import MachinaVerification.Basic

/-!
# Control-plane governance deterministic kernels

Pure models of the governed control plane in `machina/control_plane/`:

- `worktrees.py`: active-worktree cap clamping, count/free-disk admission, and
  post-turn cleanup decisions (dirty/ahead work is retained, explicit discard
  removes it, removed/retained/merged records are no-ops).
- `ship.py`: execute gate requires explicit confirmation, exact stored/provided
  digest equality, matching current plan digest, planned status, and no blockers.
- `triggers.py`: signed ingress decision precedence (secret → signature →
  enabled → size → event → dedupe → rate limit → approval pause/auto-queue) and
  the delivery state-transition table.
- `team.py`: role/permission monotonicity, session-access lattice, conservative
  role assignment/removal/change/transfer guards, ACL grant bounds, invitation
  usability, and effective-access composition.
- `durable_turns.py`: idempotent claims, startup reconciliation, cancellation,
  terminal row-status mapping, and duplicate-submit rules.
- `push.py`: dedupe/disabled/expiry suppression precedence, response failure
  classification, and notification bounds.

PostgreSQL row locking/claims, SHA-256/HMAC/RFC 8291/ES256 cryptography,
subprocess supervision, filesystem/git operations, and FastAPI/RPC transport
are unmodeled runtime boundaries covered by conformance fixtures + tests.
-/

namespace MachinaVerification.ControlPlane

-- ─── Worktree admission and cleanup (`control_plane/worktrees.py`) ─────────

def MAX_ACTIVE_DEFAULT : Nat := 8
def MAX_ACTIVE_HARD : Nat := 64
def WORKTREE_BRANCH_PREFIX : String := "machina/wt/"

def clampMaxActiveModel : Option Nat → Nat
  | none => MAX_ACTIVE_DEFAULT
  | some n => if n < 1 then 1 else if n > MAX_ACTIVE_HARD then MAX_ACTIVE_HARD else n

theorem clampMaxActiveModel_bounds (n : Option Nat) :
    1 ≤ clampMaxActiveModel n ∧ clampMaxActiveModel n ≤ MAX_ACTIVE_HARD := by
  cases n with
  | none => decide
  | some n =>
      change 1 ≤ (if n < 1 then 1 else if n > MAX_ACTIVE_HARD then MAX_ACTIVE_HARD else n) ∧
        (if n < 1 then 1 else if n > MAX_ACTIVE_HARD then MAX_ACTIVE_HARD else n) ≤ MAX_ACTIVE_HARD
      by_cases h1 : n < 1
      · rw [ite_eq_left h1]
        exact ⟨Nat.le_refl 1, by unfold MAX_ACTIVE_HARD; decide⟩
      · rw [ite_eq_right h1]
        by_cases h2 : n > MAX_ACTIVE_HARD
        · rw [ite_eq_left h2]
          exact ⟨by unfold MAX_ACTIVE_HARD at h2 ⊢; omega, Nat.le_refl _⟩
        · rw [ite_eq_right h2]
          exact ⟨by omega, Nat.le_of_not_gt h2⟩

structure WorktreeBounds where
  activeCount : Nat
  maxActive : Option Nat
  freeBytes : Nat
  minFreeBytes : Nat
  deriving DecidableEq, Repr

/-- Admit a new worktree only within active-count and free-disk bounds. -/
def boundsDecisionModel (b : WorktreeBounds) : Bool :=
  b.activeCount < clampMaxActiveModel b.maxActive && b.freeBytes ≥ b.minFreeBytes

theorem boundsDecisionModel_allow_iff (b : WorktreeBounds) :
    boundsDecisionModel b = true ↔
      b.activeCount < clampMaxActiveModel b.maxActive ∧ b.freeBytes ≥ b.minFreeBytes := by
  simp [boundsDecisionModel]

theorem boundsDecisionModel_rejects_at_limit (b : WorktreeBounds)
    (h : b.activeCount ≥ clampMaxActiveModel b.maxActive) : boundsDecisionModel b = false := by
  unfold boundsDecisionModel
  have hlt : ¬ b.activeCount < clampMaxActiveModel b.maxActive := Nat.not_lt.mpr h
  simp [hlt]

theorem boundsDecisionModel_rejects_low_disk (b : WorktreeBounds)
    (h : b.freeBytes < b.minFreeBytes) : boundsDecisionModel b = false := by
  unfold boundsDecisionModel
  have hle : ¬ b.freeBytes ≥ b.minFreeBytes := Nat.not_le.mpr h
  simp [hle]

inductive CleanupStatus where
  | creating
  | active
  | retained
  | merged
  | removed
  | failed
  deriving DecidableEq, Repr

/-- Post-turn cleanup decision. Uncommitted changes (`dirty`) and commits ahead
of the base (`ahead > 0`) are never silently discarded unless the caller passes
an explicit `forceDiscard`. -/
def cleanupDecisionModel (status : CleanupStatus) (dirty : Bool) (ahead : Nat)
    (forceDiscard : Bool) : String :=
  match status with
  | .removed => "noop"
  | .creating => "remove"
  | .failed => "remove"
  | _ =>
      if forceDiscard then "remove"
      else if status == .retained || status == .merged then "noop"
      else if dirty || ahead > 0 then "retain"
      else "remove"

theorem cleanupDecisionModel_removed_noop (dirty : Bool) (ahead : Nat)
    (forceDiscard : Bool) :
    cleanupDecisionModel .removed dirty ahead forceDiscard = "noop" := rfl

theorem cleanupDecisionModel_creating_remove (dirty : Bool) (ahead : Nat)
    (forceDiscard : Bool) :
    cleanupDecisionModel .creating dirty ahead forceDiscard = "remove" := rfl

theorem cleanupDecisionModel_dirty_retained (ahead : Nat) :
    cleanupDecisionModel .active true ahead false = "retain" ∧
      cleanupDecisionModel .retained true ahead false = "noop" := by
  constructor <;> simp [cleanupDecisionModel]

theorem cleanupDecisionModel_ahead_retained (dirty : Bool) (ahead : Nat)
    (h : ahead > 0) :
    cleanupDecisionModel .active dirty ahead false = "retain" := by
  unfold cleanupDecisionModel
  simp [h]

theorem cleanupDecisionModel_clean_removed :
    cleanupDecisionModel .active false 0 false = "remove" := by
  simp [cleanupDecisionModel]

theorem cleanupDecisionModel_force_remove (status : CleanupStatus) (dirty : Bool)
    (ahead : Nat) (h : status ≠ .removed ∧ status ≠ .creating ∧ status ≠ .failed) :
    cleanupDecisionModel status dirty ahead true = "remove" := by
  cases status <;> simp_all [cleanupDecisionModel]

theorem cleanupDecisionModel_retained_noop (dirty : Bool) (ahead : Nat)
    (forceDiscard : Bool) :
    cleanupDecisionModel .retained dirty ahead forceDiscard =
      if forceDiscard then "remove" else "noop" := by
  cases forceDiscard <;> simp [cleanupDecisionModel]

-- ─── Ship execute gate (`control_plane/ship.py`) ────────────────────────────

/-- Execute only after explicit confirmation, planned status, exact digest
equality for stored/provided/current, and no blockers. -/
def executeGateModel (confirm : Bool) (status : String) (storedDigest : String)
    (providedDigest : String) (currentDigest : String) (hasBlockers : Bool) : Bool :=
  confirm && status == "planned" && !providedDigest.isEmpty &&
    providedDigest == storedDigest && currentDigest == storedDigest && !hasBlockers

theorem executeGateModel_true_requires_confirm (confirm : Bool) (status : String)
    (storedDigest providedDigest currentDigest : String) (hasBlockers : Bool)
    (h : executeGateModel confirm status storedDigest providedDigest currentDigest hasBlockers = true) :
    confirm = true := by
  cases confirm <;> simp [executeGateModel] at h ⊢

theorem executeGateModel_requires_confirm (storedDigest providedDigest currentDigest : String)
    (status : String) (hasBlockers : Bool) :
    executeGateModel false status storedDigest providedDigest currentDigest hasBlockers = false := rfl

theorem executeGateModel_rejects_stale (confirm : Bool) (status : String)
    (storedDigest currentDigest : String) (hasBlockers : Bool)
    (h : currentDigest ≠ storedDigest) :
    executeGateModel confirm status storedDigest storedDigest currentDigest hasBlockers = false := by
  unfold executeGateModel
  have hbeq : (currentDigest == storedDigest) = false := by
    simp [h]
  simp [hbeq]

-- ─── Event trigger ingress + state machine (`control_plane/triggers.py`) ────

def TRIGGER_SIGNATURE_TOLERANCE_SECONDS : Nat := 300
def TRIGGER_MIN_PAYLOAD_BYTES : Nat := 1024
def TRIGGER_MAX_PAYLOAD_CEILING : Nat := 1048576
def TRIGGER_MAX_RATE_LIMIT : Nat := 600
def TRIGGER_DEFAULT_RATE_LIMIT : Nat := 30

theorem trigger_constants :
    TRIGGER_SIGNATURE_TOLERANCE_SECONDS = 300 ∧ TRIGGER_MIN_PAYLOAD_BYTES = 1024 ∧
      TRIGGER_MAX_PAYLOAD_CEILING = 1048576 ∧ TRIGGER_MAX_RATE_LIMIT = 600 ∧
      TRIGGER_DEFAULT_RATE_LIMIT = 30 := by decide

/-- Ingress decision precedence. Size and rate limits are supplied as derived
booleans (`sizeOk`, `rateOk`); the decision layer itself is fully modeled. -/
def decideIngestModel (secretPresent sigOk enabled sizeOk eventAllowed duplicate
    rateOk requireApproval : Bool) : String :=
  if !secretPresent then "reject_secret_missing"
  else if !sigOk then "reject_signature"
  else if !enabled then "reject_disabled"
  else if !sizeOk then "reject_payload_too_large"
  else if !eventAllowed then "reject_unknown_event"
  else if duplicate then "duplicate"
  else if !rateOk then "reject_rate_limited"
  else if requireApproval then "pending_approval"
  else "queued"

theorem decideIngestModel_secret_precedence (sigOk enabled sizeOk eventAllowed
    duplicate rateOk requireApproval : Bool) :
    decideIngestModel false sigOk enabled sizeOk eventAllowed duplicate rateOk
      requireApproval = "reject_secret_missing" := rfl

theorem decideIngestModel_signature_precedence (enabled sizeOk eventAllowed
    duplicate rateOk requireApproval : Bool) :
    decideIngestModel true false enabled sizeOk eventAllowed duplicate rateOk
      requireApproval = "reject_signature" := rfl

theorem decideIngestModel_duplicate_precedence (requireApproval : Bool) :
    decideIngestModel true true true true true true true requireApproval = "duplicate" := rfl

theorem decideIngestModel_rate_precedence (requireApproval : Bool) :
    decideIngestModel true true true true true false false requireApproval =
      "reject_rate_limited" := rfl

theorem decideIngestModel_approval_pause :
    decideIngestModel true true true true true false true true = "pending_approval" ∧
      decideIngestModel true true true true true false true false = "queued" := by
  constructor <;> rfl

def deliveryTransitions : List (String × List String) :=
  [ ("received", ["pending_approval", "approved", "queued", "rejected", "ignored", "expired"])
  , ("pending_approval", ["approved", "queued", "rejected", "expired", "cancelled", "failed"])
  , ("approved", ["queued", "rejected", "failed"])
  , ("queued", ["running", "completed", "failed", "cancelled", "interrupted"])
  , ("running", ["completed", "failed", "cancelled", "interrupted"]) ]

def canTransitionModel (current next : String) : Bool :=
  current == next ||
    match deliveryTransitions.find? (fun p => p.1 == current) with
    | none => false
    | some p => p.2.contains next

theorem canTransitionModel_reflexive (s : String) : canTransitionModel s s = true := by
  simp [canTransitionModel]

theorem canTransitionModel_pending_not_running :
    canTransitionModel "pending_approval" "running" = false := by decide

theorem canTransitionModel_pending_approved :
    canTransitionModel "pending_approval" "approved" = true := by decide

-- ─── Team roles, access lattice, and ACL guards (`control_plane/team.py`) ──

inductive Role where
  | owner
  | admin
  | member
  | viewer
  deriving DecidableEq, Repr

def roleRank : Role → Nat
  | .owner => 3
  | .admin => 2
  | .member => 1
  | .viewer => 0

inductive Permission where
  | teamRead
  | sessionRead
  | sessionCreate
  | sessionWrite
  | approvalResolve
  | deviceManage
  | triggerManage
  | pushManage
  | sessionShare
  | sessionManage
  | memberInvite
  | memberRemove
  | memberRole
  | inviteRevoke
  | auditRead
  | teamManage
  | teamTransfer
  | teamDelete
  deriving DecidableEq, Repr

def permMinRank : Permission → Nat
  | .teamRead | .sessionRead => 0
  | .sessionCreate | .sessionWrite | .approvalResolve | .deviceManage
  | .triggerManage | .pushManage => 1
  | .sessionShare | .sessionManage | .memberInvite | .memberRemove
  | .memberRole | .inviteRevoke | .auditRead => 2
  | .teamManage | .teamTransfer | .teamDelete => 3

def roleAllowsModel (role : Role) (perm : Permission) : Bool :=
  decide (permMinRank perm ≤ roleRank role)

/-- Cumulative role permissions: every permission of a lower role is held by
every higher role. -/
theorem roleAllowsModel_monotone (lower higher : Role) (perm : Permission)
    (hrank : roleRank lower ≤ roleRank higher)
    (h : roleAllowsModel lower perm = true) :
    roleAllowsModel higher perm = true := by
  unfold roleAllowsModel at h ⊢
  rw [decide_eq_true_eq] at h ⊢
  exact Nat.le_trans h hrank

inductive Access where
  | none
  | read
  | write
  | manage
  deriving DecidableEq, Repr

def accessRank : Access → Nat
  | .none => 0
  | .read => 1
  | .write => 2
  | .manage => 3

def maxAccessModel (a b : Access) : Access :=
  if accessRank a ≤ accessRank b then b else a

theorem maxAccessModel_comm (a b : Access) :
    maxAccessModel a b = maxAccessModel b a := by
  cases a <;> cases b <;> rfl

theorem maxAccessModel_rank (a b : Access) :
    accessRank (maxAccessModel a b) = max (accessRank a) (accessRank b) := by
  cases a <;> cases b <;> rfl

@[simp] theorem maxAccessModel_manage_left (a : Access) :
    maxAccessModel .manage a = .manage := by
  cases a <;> rfl

@[simp] theorem maxAccessModel_manage_right (a : Access) :
    maxAccessModel a .manage = .manage := by
  cases a <;> rfl

def optionAccess : Option Access → Access
  | none => .none
  | some a => a

def teamRoleSessionAccessModel : Option Role → Access
  | none => .none
  | some .owner => .manage
  | some .admin => .manage
  | some .member => .write
  | some .viewer => .read

/-- Effective session access is the maximum of owner baseline, team-role
baseline, and explicit user/team ACLs. -/
def effectiveSessionAccessModel (isOwner : Bool) (teamRole : Option Role)
    (userAcl teamAcl : Option Access) : Access :=
  maxAccessModel
    (maxAccessModel (if isOwner then .manage else .none)
      (teamRoleSessionAccessModel teamRole))
    (maxAccessModel (optionAccess userAcl) (optionAccess teamAcl))

theorem effectiveSessionAccessModel_owner (teamRole : Option Role)
    (userAcl teamAcl : Option Access) :
    effectiveSessionAccessModel true teamRole userAcl teamAcl = .manage := by
  unfold effectiveSessionAccessModel
  simp

theorem effectiveSessionAccessModel_monotone_acl (isOwner : Bool)
    (teamRole : Option Role) (userAcl teamAcl : Option Access) (acl : Option Access)
    (h : userAcl = acl ∨ teamAcl = acl) :
    accessRank (optionAccess acl) ≤
      accessRank (effectiveSessionAccessModel isOwner teamRole userAcl teamAcl) := by
  unfold effectiveSessionAccessModel
  simp only [maxAccessModel_rank]
  rcases h with h | h
  · rw [h]
    exact Nat.le_trans (Nat.le_max_left _ _) (Nat.le_max_right _ _)
  · rw [h]
    exact Nat.le_trans (Nat.le_max_right _ _) (Nat.le_max_right _ _)

def canAssignRoleModel (actor requested : Role) : Bool :=
  match actor with
  | .owner => true
  | .admin => requested == .member || requested == .viewer
  | _ => false

theorem canAssignRoleModel_admin_not_owner (requested : Role)
    (h : requested = .owner ∨ requested = .admin) :
    canAssignRoleModel .admin requested = false := by
  rcases h with rfl | rfl <;> rfl

def canManageMemberModel (actor target : Role) : Bool :=
  match actor with
  | .owner => true
  | .admin => target == .member || target == .viewer
  | _ => false

def canRemoveMemberModel (actor target : Role) (isSelf : Bool)
    (ownerCount : Nat) : Bool :=
  if target == .owner && ownerCount ≤ 1 then false
  else if isSelf then actor == target || actor == .owner
  else
    match actor with
    | .owner => true
    | .admin => target == .member || target == .viewer
    | _ => false

theorem canRemoveMemberModel_last_owner (actor : Role) (isSelf : Bool) :
    canRemoveMemberModel actor .owner isSelf 1 = false := by
  cases actor <;> cases isSelf <;> rfl

def canChangeRoleModel (actor target newRole : Role) (isSelf : Bool)
    (ownerCount : Nat) : Bool :=
  if isSelf then false
  else if newRole == target then false
  else if newRole == .owner then false
  else
    match actor with
    | .owner =>
        if target == .owner && ownerCount ≤ 1 then false else true
    | .admin =>
        (target == .member || target == .viewer) &&
          (newRole == .member || newRole == .viewer)
    | _ => false

theorem canChangeRoleModel_self_false (actor target newRole : Role)
    (ownerCount : Nat) :
    canChangeRoleModel actor target newRole true ownerCount = false := rfl

theorem canChangeRoleModel_promote_owner_false (actor target : Role)
    (isSelf : Bool) (ownerCount : Nat) :
    canChangeRoleModel actor target .owner isSelf ownerCount = false := by
  cases actor <;> cases target <;> cases isSelf <;> rfl

theorem canChangeRoleModel_last_owner_demote_false (_actor newRole : Role)
    (hnew : newRole ≠ .owner) :
    canChangeRoleModel .owner .owner newRole false 1 = false := by
  unfold canChangeRoleModel
  cases newRole <;> simp_all

theorem canChangeRoleModel_admin_bounded (target newRole : Role)
    (h : ¬ (target = .member ∨ target = .viewer) ∨
      ¬ (newRole = .member ∨ newRole = .viewer)) :
    (canChangeRoleModel .admin target newRole false 1 = false) := by
  unfold canChangeRoleModel
  cases target <;> cases newRole <;> simp_all

/-- Ownership transfer (successful) always yields actor=admin and target=owner,
requires an owner actor, a distinct target, and at least one existing owner. -/
def transferRolesModel (actor _target : Role) (actorIsTarget : Bool)
    (ownerCount : Nat) : Option (Role × Role) :=
  if actorIsTarget || actor ≠ .owner || ownerCount < 1 then none
  else some (.admin, .owner)

theorem transferRolesModel_self_none (actor : Role) (_ownerCount : Nat) :
    transferRolesModel actor actor true ownerCount = none := by
  cases actor <;> rfl

theorem transferRolesModel_non_owner_none (target : Role) (isTarget : Bool)
    (ownerCount : Nat) (actor : Role) (h : actor ≠ .owner) :
    transferRolesModel actor target isTarget ownerCount = none := by
  cases actor <;> simp_all [transferRolesModel]

theorem transferRolesModel_result (actor target : Role) (isTarget : Bool)
    (ownerCount : Nat) (h : transferRolesModel actor target isTarget ownerCount ≠ none) :
    transferRolesModel actor target isTarget ownerCount = some (.admin, .owner) := by
  unfold transferRolesModel at h ⊢
  split at h
  · simp at h
  · rename_i hc
    rw [ite_eq_right hc]

def canGrantAccessModel (grantor requested : Access) : Bool :=
  grantor == .manage && requested != .none &&
    accessRank requested ≤ accessRank grantor

theorem canGrantAccessModel_requires_manage (grantor requested : Access)
    (h : canGrantAccessModel grantor requested = true) :
    grantor = .manage ∧ requested ≠ .none ∧
      accessRank requested ≤ accessRank grantor := by
  unfold canGrantAccessModel at h
  simp only [Bool.and_eq_true, beq_iff_eq, bne_iff_ne, decide_eq_true_eq] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

theorem canGrantAccessModel_write_denied (requested : Access) :
    canGrantAccessModel .write requested = false := rfl

theorem canGrantAccessModel_none_denied (grantor : Access) :
    canGrantAccessModel grantor .none = false := by
  cases grantor <;> rfl

def invitationUsableModel (accepted revoked expired : Bool) : Bool :=
  !accepted && !revoked && !expired

theorem invitationUsableModel_accepted_false (revoked expired : Bool) :
    invitationUsableModel true revoked expired = false := rfl

theorem invitationUsableModel_usable (accepted revoked expired : Bool)
    (h : invitationUsableModel accepted revoked expired = true) :
    accepted = false ∧ revoked = false ∧ expired = false := by
  unfold invitationUsableModel at h
  simp only [Bool.and_eq_true] at h
  exact ⟨by simpa using h.1.1, by simpa using h.1.2, by simpa using h.2⟩

-- ─── Durable detached turns (`control_plane/durable_turns.py`) ──────────────

inductive TurnStatus where
  | queued
  | running
  | completed
  | failed
  | cancelled
  | interrupted
  deriving DecidableEq, Repr

def isTerminalModel : TurnStatus → Bool
  | .queued | .running => false
  | .completed | .failed | .cancelled | .interrupted => true

def canClaimRowModel (status : TurnStatus) (claimExpired holderDead
    holderIsSelf : Bool) : Bool :=
  match status with
  | .queued => true
  | .running => if holderIsSelf then false else claimExpired || holderDead
  | _ => false

theorem canClaimRowModel_queued (expired dead self : Bool) :
    canClaimRowModel .queued expired dead self = true := rfl

theorem canClaimRowModel_running_self_false (expired dead : Bool) :
    canClaimRowModel .running expired dead true = false := rfl

theorem canClaimRowModel_terminal_false (status : TurnStatus) (expired dead self : Bool)
    (h : isTerminalModel status = true) : canClaimRowModel status expired dead self = false := by
  cases status <;> simp_all [isTerminalModel, canClaimRowModel]

/-- Startup reconciliation action for one non-terminal row. -/
def recoveryActionModel (status : TurnStatus) (claimExpired holderDead
    holderIsSelf : Bool) : String :=
  match status with
  | .queued => "keep_queued"
  | .running =>
      if holderIsSelf then "noop"
      else if claimExpired || holderDead then "mark_interrupted"
      else "noop"
  | _ => "noop"

theorem recoveryActionModel_queued (expired dead self : Bool) :
    recoveryActionModel .queued expired dead self = "keep_queued" := rfl

theorem recoveryActionModel_running_self_noop (expired dead : Bool) :
    recoveryActionModel .running expired dead true = "noop" := rfl

theorem recoveryActionModel_running_stale_marks (expired dead : Bool)
    (h : expired = true ∨ dead = true) :
    recoveryActionModel .running expired dead false = "mark_interrupted" := by
  unfold recoveryActionModel
  rcases h with rfl | rfl <;> simp

theorem recoveryActionModel_running_live_noop (expired dead : Bool)
    (he : expired = false) (hd : dead = false) :
    recoveryActionModel .running expired dead false = "noop" := by
  unfold recoveryActionModel
  simp [he, hd]

theorem recoveryActionModel_marks_implies_not_self (expired dead : Bool)
    (self : Bool)
    (h : recoveryActionModel .running expired dead self = "mark_interrupted") :
    self = false := by
  cases self with
  | false => rfl
  | true => simp [recoveryActionModel] at h

/-- Once reconciliation marks a row interrupted it is terminal: a replay is a
no-op (reconciliation is idempotent on the row). -/
theorem recoveryActionModel_idempotent_after_mark (expired dead self : Bool) :
    recoveryActionModel .interrupted expired dead self = "noop" := rfl

theorem recoveryActionModel_terminal_noop (status : TurnStatus) (expired dead self : Bool)
    (h : isTerminalModel status = true) :
    recoveryActionModel status expired dead self = "noop" := by
  cases status <;> simp_all [isTerminalModel, recoveryActionModel]

def canCancelStatusModel : TurnStatus → Bool
  | .queued | .running => true
  | _ => false

theorem canCancelStatusModel_terminal_false (status : TurnStatus)
    (h : isTerminalModel status = true) : canCancelStatusModel status = false := by
  cases status <;> simp_all [isTerminalModel, canCancelStatusModel]

def rowStatusForTerminalReasonModel (doneStatus : String) (hasRestart : Bool) : String :=
  if doneStatus == "completed" then "completed"
  else if doneStatus == "cancelled" then "cancelled"
  else if hasRestart then "interrupted"
  else "failed"

theorem rowStatusForTerminalReasonModel_completed (hasRestart : Bool) :
    rowStatusForTerminalReasonModel "completed" hasRestart = "completed" := rfl

theorem rowStatusForTerminalReasonModel_cancelled (hasRestart : Bool) :
    rowStatusForTerminalReasonModel "cancelled" hasRestart = "cancelled" := rfl

theorem rowStatusForTerminalReasonModel_restart :
    rowStatusForTerminalReasonModel "aborted" true = "interrupted" := rfl

theorem rowStatusForTerminalReasonModel_failed :
    rowStatusForTerminalReasonModel "aborted" false = "failed" := rfl

def duplicateSubmitModel (existing : Bool) (idempotencyKey : Bool) : Bool :=
  idempotencyKey && existing

theorem duplicateSubmitModel_requires_key (existing : Bool)
    (h : duplicateSubmitModel existing false = true) : False := by
  simp [duplicateSubmitModel] at h

def MAX_QUEUED_TURNS : Nat := 200
def MAX_TEXT_CHARS : Nat := 20000
def MAX_IDEMPOTENCY_CHARS : Nat := 128
def CLAIM_TTL_SECONDS : Nat := 360

-- ─── Web Push dedupe, failure classification, and bounds (`control_plane/push.py`)

def notificationActionModel (expired duplicate subscriptionDisabled : Bool) : String :=
  if duplicate then "suppress_duplicate"
  else if subscriptionDisabled then "suppress_disabled"
  else if expired then "suppress_expired"
  else "deliver"

theorem notificationActionModel_duplicate_wins (expired disabled : Bool) :
    notificationActionModel expired true disabled = "suppress_duplicate" := rfl

theorem notificationActionModel_deliver_conditions (expired duplicate disabled : Bool)
    (h : notificationActionModel expired duplicate disabled = "deliver") :
    duplicate = false ∧ disabled = false ∧ expired = false := by
  unfold notificationActionModel at h
  split at h <;> try contradiction
  rename_i h1
  split at h <;> try contradiction
  rename_i h2
  split at h <;> try contradiction
  rename_i h3
  simp only [Bool.not_eq_true] at h1 h2 h3
  exact ⟨h1, h2, h3⟩

def failureActionModel (statusCode : Option Nat) (failureCount : Nat)
    (maxFailures : Nat) : String :=
  match statusCode with
  | none =>
      if failureCount + 1 ≥ max 1 maxFailures then "disable" else "retry"
  | some code =>
      if 200 ≤ code && code < 300 then "ok"
      else if code = 404 || code = 410 then "delete"
      else if code = 429 || (500 ≤ code && code < 600) then
        if failureCount + 1 ≥ max 1 maxFailures then "disable" else "retry"
      else "disable"

theorem failureActionModel_ok (failureCount maxFailures : Nat) :
    failureActionModel (some 201) failureCount maxFailures = "ok" := by
  simp [failureActionModel]

theorem failureActionModel_gone_delete (code : Nat) (h : code = 404 ∨ code = 410)
    (failureCount maxFailures : Nat) :
    failureActionModel (some code) failureCount maxFailures = "delete" := by
  rcases h with rfl | rfl <;> simp [failureActionModel]

theorem failureActionModel_permanent_4xx_disable (code : Nat) (failureCount maxFailures : Nat)
    (h1 : code < 200 ∨ 300 ≤ code) (hne404 : code ≠ 404) (hne410 : code ≠ 410)
    (hne429 : code ≠ 429) (h5 : code < 500 ∨ 600 ≤ code) :
    failureActionModel (some code) failureCount maxFailures = "disable" := by
  unfold failureActionModel
  have hok : ¬ (200 ≤ code ∧ code < 300) := by omega
  have hgone : ¬ (code = 404 ∨ code = 410) := by omega
  have hretry : ¬ (code = 429 ∨ (500 ≤ code ∧ code < 600)) := by omega
  simp [hok, hgone, hretry]

theorem failureActionModel_threshold_disable (failureCount maxFailures : Nat)
    (h : maxFailures ≥ 1) (hge : failureCount + 1 ≥ maxFailures) :
    failureActionModel none failureCount maxFailures = "disable" ∧
      failureActionModel (some 503) failureCount maxFailures = "disable" := by
  have hmax : max 1 maxFailures = maxFailures := Nat.max_eq_right h
  unfold failureActionModel
  simp [hmax, hge]

def MAX_SUBSCRIPTIONS_PER_PRINCIPAL : Nat := 10
def NOTIFICATION_TTL_SECONDS : Nat := 24 * 3600
def NOTIFICATION_EXPIRY_HOURS : Nat := 24
def MAX_FAILURES : Nat := 5
def MAX_ATTEMPTS : Nat := 3
def MAX_PAYLOAD_BYTES : Nat := 2048
def VAPID_JWT_TTL_SECONDS : Nat := 12 * 3600

theorem push_constants :
    MAX_SUBSCRIPTIONS_PER_PRINCIPAL = 10 ∧ NOTIFICATION_TTL_SECONDS = 86400 ∧
      NOTIFICATION_EXPIRY_HOURS = 24 ∧ MAX_FAILURES = 5 ∧ MAX_ATTEMPTS = 3 ∧
      MAX_PAYLOAD_BYTES = 2048 ∧ VAPID_JWT_TTL_SECONDS = 43200 := by decide

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard boundsDecisionModel { activeCount := 1, maxActive := some 8, freeBytes := 1024, minFreeBytes := 512 } == true
#guard boundsDecisionModel { activeCount := 8, maxActive := some 8, freeBytes := 1024, minFreeBytes := 512 } == false
#guard boundsDecisionModel { activeCount := 1, maxActive := some 8, freeBytes := 100, minFreeBytes := 512 } == false
#guard clampMaxActiveModel none == 8
#guard clampMaxActiveModel (some 0) == 1
#guard clampMaxActiveModel (some 999) == 64
#guard cleanupDecisionModel .active true 0 false == "retain"
#guard cleanupDecisionModel .active false 2 false == "retain"
#guard cleanupDecisionModel .active false 0 false == "remove"
#guard cleanupDecisionModel .active true 0 true == "remove"
#guard cleanupDecisionModel .retained true 0 false == "noop"
#guard cleanupDecisionModel .merged false 0 false == "noop"
#guard cleanupDecisionModel .creating false 0 false == "remove"
#guard cleanupDecisionModel .removed true 0 false == "noop"
#guard executeGateModel true "planned" "abc" "abc" "abc" false == true
#guard executeGateModel false "planned" "abc" "abc" "abc" false == false
#guard executeGateModel true "planned" "abc" "abd" "abc" false == false
#guard executeGateModel true "planned" "abc" "abc" "def" false == false
#guard executeGateModel true "planned" "abc" "abc" "abc" true == false
#guard executeGateModel true "committed" "abc" "abc" "abc" false == false
#guard decideIngestModel true true true true true false true true == "pending_approval"
#guard decideIngestModel true true true true true false true false == "queued"
#guard decideIngestModel false true true true true false true true == "reject_secret_missing"
#guard decideIngestModel true false true true true false true true == "reject_signature"
#guard decideIngestModel true true true true true true true true == "duplicate"
#guard decideIngestModel true true true true true false false true == "reject_rate_limited"
#guard canTransitionModel "pending_approval" "approved" == true
#guard canTransitionModel "pending_approval" "running" == false
#guard roleAllowsModel .admin .memberInvite == true
#guard roleAllowsModel .member .memberInvite == false
#guard roleAllowsModel .owner .teamManage == true
#guard roleRank .owner > roleRank .admin && roleRank .admin > roleRank .member && roleRank .member > roleRank .viewer
#guard maxAccessModel .read .write == .write
#guard effectiveSessionAccessModel false (some .member) (some .read) (some .manage) == .manage
#guard canGrantAccessModel .manage .read == true
#guard canGrantAccessModel .write .read == false
#guard canGrantAccessModel .manage .none == false
#guard canAssignRoleModel .admin .owner == false
#guard canRemoveMemberModel .owner .owner false 1 == false
#guard canChangeRoleModel .owner .owner .admin false 1 == false
#guard canChangeRoleModel .owner .viewer .admin false 1 == true
#guard transferRolesModel .owner .member false 1 == some (.admin, .owner)
#guard transferRolesModel .admin .member false 1 == none
#guard invitationUsableModel false false false == true
#guard invitationUsableModel true false false == false
#guard canClaimRowModel .running true true false == true
#guard canClaimRowModel .running true true true == false
#guard canClaimRowModel .queued false false false == true
#guard canClaimRowModel .completed true true false == false
#guard recoveryActionModel .queued false false false == "keep_queued"
#guard recoveryActionModel .running true false false == "mark_interrupted"
#guard recoveryActionModel .running false false true == "noop"
#guard recoveryActionModel .completed true true false == "noop"
#guard canCancelStatusModel .running == true
#guard canCancelStatusModel .cancelled == false
#guard rowStatusForTerminalReasonModel "completed" false == "completed"
#guard rowStatusForTerminalReasonModel "cancelled" false == "cancelled"
#guard rowStatusForTerminalReasonModel "aborted" true == "interrupted"
#guard rowStatusForTerminalReasonModel "aborted" false == "failed"
#guard notificationActionModel true true true == "suppress_duplicate"
#guard notificationActionModel true false true == "suppress_disabled"
#guard notificationActionModel true false false == "suppress_expired"
#guard notificationActionModel false false false == "deliver"
#guard failureActionModel (some 201) 0 5 == "ok"
#guard failureActionModel (some 410) 0 5 == "delete"
#guard failureActionModel (some 400) 0 5 == "disable"
#guard failureActionModel (some 503) 3 5 == "retry"
#guard failureActionModel (some 503) 4 5 == "disable"
#guard failureActionModel none 4 5 == "disable"
#guard MAX_SUBSCRIPTIONS_PER_PRINCIPAL == 10 && NOTIFICATION_TTL_SECONDS == 86400
#guard MAX_FAILURES == 5 && MAX_ATTEMPTS == 3 && MAX_PAYLOAD_BYTES == 2048
#guard VAPID_JWT_TTL_SECONDS == 43200

end MachinaVerification.ControlPlane
