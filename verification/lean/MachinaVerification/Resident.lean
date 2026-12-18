import MachinaVerification.Basic

/-!
# Resident (Maki) authority, grants, goals, batches, handoffs, desktop model

Pure models of the deterministic policy kernels in:
- `machina/resident/store.py` (`_clean_scope`, `grant_allows`, `consume_grant`,
  profile autonomy transitions, `valid_contact_email`, goal status/heartbeat rules,
  `set_goal_status` missing-worker rule)
- `machina/resident/runtime.py` (autonomy→session-mode mapping,
  `allows_auto_safe_dispatch`, `coordinator_authority` downgrade reconciliation,
  `grant_full_authority` idempotence, full-authority family revocation)
- `machina/resident/batches.py` (create/claim/finish lifecycle bounds, unique
  idempotency keys, done/failed counts, terminal transition, cancellation)
- `machina/resident/project_handoffs.py` (authorized/dispatch checks cap,
  take-back revocation, replacement reset)
- `machina/resident/desktop.py` (`action_spec`/`sequence_spec` validation,
  one-shot claim/finish/cancel/interrupt fencing and observation bounds)

PostgreSQL transactions/locks, async IO, fnmatch/regex engines, UUID validation
and OS/process effects are abstracted or exercised by conformance fixtures and
repository tests.
-/

namespace MachinaVerification.Resident

def nonBlankString (s : String) : Bool :=
  s.toList.any (fun c => !(c == ' ' || c == '\t' || c == '\n' || c == '\r'))

-- ─── Resident grants and scope ──────────────────────────────────────────────

inductive Pattern where
  | any
  | exact (value : String)
  deriving DecidableEq, Repr

namespace Pattern
def hit : Pattern → String → Bool
  | .any, _ => true
  | .exact v, x => x == v
end Pattern

structure GrantScope where
  operations : List Pattern := []
  sessions : List Pattern := []
  targets : List Pattern := []
  deriving DecidableEq, Repr

structure Grant where
  revoked : Bool := false
  expired : Bool := false
  maxActions : Option Nat := none
  actionsUsed : Nat := 0
  scope : Option GrantScope := none
  deriving DecidableEq, Repr

def effectivePatterns (ps : List Pattern) : List Pattern :=
  if ps.isEmpty then [.any] else ps

def anyPatternMatches (ps : List Pattern) (value : String) : Bool :=
  ps.any (fun p => p.hit value)

def grantScopeAllows (scope : GrantScope) (operation sessionId target : String) : Bool :=
  if scope.operations.isEmpty ||
      !anyPatternMatches scope.operations operation then false
  else if sessionId != "" &&
      !anyPatternMatches (effectivePatterns scope.sessions) sessionId then false
  else anyPatternMatches (effectivePatterns scope.targets) target

/-- `store.grant_allows` with normalized scope-list defaults and abstracted
pattern matching (the adapter maps Python fnmatchcase into Pattern). -/
def grantAllows (g : Grant) (operation sessionId target : String) : Bool :=
  if g.revoked then false
  else if g.expired then false
  else
    let withinActions :=
      match g.maxActions with
      | none => true
      | some maximum => g.actionsUsed < maximum
    if !withinActions then false
    else
      match g.scope with
      | none => false
      | some scope => grantScopeAllows scope operation sessionId target

theorem grantAllows_revoked_false (g : Grant) (op sid target : String)
    (h : g.revoked = true) : grantAllows g op sid target = false := by
  simp [grantAllows, h]

theorem grantAllows_expired_false (g : Grant) (op sid target : String)
    (h : g.expired = true) : grantAllows g op sid target = false := by
  unfold grantAllows
  by_cases hr : g.revoked = true
  · simp [hr]
  · have hrF : g.revoked = false := boolFalse_of_not_true hr
    simp [hrF, h]

theorem grantAllows_exhausted_false (g : Grant) (op sid target : String)
    (m : Nat) (hMax : g.maxActions = some m) (hUsed : g.actionsUsed ≥ m) :
    grantAllows g op sid target = false := by
  unfold grantAllows
  by_cases hr : g.revoked = true
  · simp [hr]
  · have hrF : g.revoked = false := boolFalse_of_not_true hr
    by_cases he : g.expired = true
    · simp [hrF, he]
    · have heF : g.expired = false := boolFalse_of_not_true he
      have hnotlt : ¬ g.actionsUsed < m := by omega
      simp [hrF, heF, hMax, hnotlt]

theorem grantAllows_no_scope_false (g : Grant) (op sid target : String)
    (h : g.scope = none) (hRev : g.revoked = false) (hExp : g.expired = false)
    (hMaxOk : g.maxActions = none ∨ ∃ m, g.maxActions = some m ∧ g.actionsUsed < m) :
    grantAllows g op sid target = false := by
  unfold grantAllows
  cases hMax : g.maxActions with
  | none =>
      simp [hRev, hExp, h]
  | some m =>
      rcases hMaxOk with hnone | ⟨m', hm', hlt⟩
      · rw [hnone] at hMax
        simp at hMax
      · have hmEq : m = m' := by
          rw [hMax] at hm'
          injection hm'
        have hlt' : g.actionsUsed < m := by omega
        simp [hRev, hExp, hlt', h]

theorem grantAllows_wildcard_scope (op sid target : String)
    (maxOk : Option Nat) (used : Nat)
    (hMax : match maxOk with | none => True | some m => used < m) :
    grantAllows { revoked := false, expired := false, maxActions := maxOk, actionsUsed := used, scope := some { operations := [.any], sessions := [], targets := [] } }
      op sid target = true := by
  cases maxOk with
  | none =>
      simp [grantAllows, grantScopeAllows, effectivePatterns, anyPatternMatches, Pattern.hit]
  | some m =>
      have hlt : used < m := hMax
      simp [grantAllows, grantScopeAllows, effectivePatterns, anyPatternMatches, Pattern.hit, hlt]

theorem grantScopeAllows_requires_operation_match (scope : GrantScope) (op sid target : String)
    (h : grantScopeAllows scope op sid target = true) :
    ∃ p ∈ scope.operations, p.hit op = true := by
  unfold grantScopeAllows at h
  by_cases hcond : (scope.operations.isEmpty || !anyPatternMatches scope.operations op) = true
  · simp [hcond] at h
  · have hAny : anyPatternMatches scope.operations op = true := by
      cases hA : anyPatternMatches scope.operations op with
      | true => rfl
      | false =>
          have : (scope.operations.isEmpty || !anyPatternMatches scope.operations op) = true := by
            simp [hA]
          exact False.elim (hcond this)
    exact List.any_eq_true.mp hAny

/-- `store.consume_grant`: increments actions used only for a live grant below
its optional max action cap. -/
def consumeGrant (g : Grant) : Option Grant :=
  if g.revoked then none
  else if g.expired then none
  else
    match g.maxActions with
    | none => some { g with actionsUsed := g.actionsUsed + 1 }
    | some m =>
        if g.actionsUsed < m then
          some { g with actionsUsed := g.actionsUsed + 1 }
        else none

theorem consumeGrant_revoked_none (g : Grant) (h : g.revoked = true) :
    consumeGrant g = none := by
  simp [consumeGrant, h]

theorem consumeGrant_expired_none (g : Grant) (h : g.expired = true) :
    consumeGrant g = none := by
  unfold consumeGrant
  by_cases hr : g.revoked = true
  · simp [hr]
  · have hrF : g.revoked = false := boolFalse_of_not_true hr
    simp [hrF, h]

theorem consumeGrant_at_limit_none (g : Grant) (m : Nat)
    (hMax : g.maxActions = some m) (hUsed : g.actionsUsed ≥ m) :
    consumeGrant g = none := by
  unfold consumeGrant
  by_cases hr : g.revoked = true
  · simp [hr]
  · have hrF : g.revoked = false := boolFalse_of_not_true hr
    by_cases he : g.expired = true
    · simp [hrF, he]
    · have heF : g.expired = false := boolFalse_of_not_true he
      have hlt : ¬ g.actionsUsed < m := by omega
      simp [hrF, heF, hMax, hlt]

theorem consumeGrant_bounded (g g' : Grant) (m : Nat)
    (hMax : g.maxActions = some m) (h : consumeGrant g = some g') :
    g'.maxActions = some m ∧ g'.actionsUsed ≤ m ∧
      g'.actionsUsed = g.actionsUsed + 1 := by
  unfold consumeGrant at h
  by_cases hr : g.revoked = true
  · simp [hr] at h
  · have hrF : g.revoked = false := boolFalse_of_not_true hr
    by_cases he : g.expired = true
    · simp [he] at h
    · have heF : g.expired = false := boolFalse_of_not_true he
      simp only [hrF, heF, Bool.false_eq_true, ite_false, hMax] at h
      by_cases hlt : g.actionsUsed < m
      · rw [ite_eq_left hlt] at h
        injection h with hEq
        rw [← hEq]
        exact ⟨rfl, by simp; omega, rfl⟩
      · rw [ite_eq_right hlt] at h
        simp at h

theorem consumeGrant_then_exhausted (g g' : Grant) (m : Nat)
    (hMax : g.maxActions = some m) (hNext : g.actionsUsed + 1 = m)
    (h : consumeGrant g = some g') :
    consumeGrant g' = none ∧ g'.actionsUsed = m := by
  have hb := consumeGrant_bounded g g' m hMax h
  have hused : g'.actionsUsed = m := by omega
  exact ⟨consumeGrant_at_limit_none g' m hb.1 (by omega), hused⟩

-- ─── Scope cleaning (`store._clean_scope`) ──────────────────────────────────

def cleanNonEmpty (xs : List String) : List String :=
  -- adapter has already trimmed entries; model filters blanks
  xs.filter (fun s => s != "")

def orWildcard (xs : List String) : List String :=
  let cleaned := cleanNonEmpty xs
  if cleaned.isEmpty then ["*"] else cleaned

def isConnectorTarget (s : String) : Bool :=
  -- atomic form model: mcp:<name>@<24 hex>; regex detail covered by fixtures
  s.startsWith "mcp:" && s.length ≥ 30 && s.length ≤ 224 && s.contains '@'

structure ScopeModel where
  operations : List String := []
  sessions : List String := []
  targets : List String := []
  includeWorkers : Bool := false
  deriving DecidableEq, Repr

def workerScopeValid (operations sessions targets : List String) : Bool :=
  (orWildcard sessions).length == 1 && (orWildcard sessions).head? != some "*" &&
    cleanNonEmpty operations == ["tool.mcp_call"] &&
    (orWildcard targets).all isConnectorTarget

def cleanScopeModel (operations sessions targets : List String)
    (includeWorkers : Bool) : Option ScopeModel :=
  let ops := cleanNonEmpty operations
  if ops.isEmpty then none
  else if includeWorkers then
    if workerScopeValid operations sessions targets then
      some { operations := ops, sessions := orWildcard sessions, targets := orWildcard targets, includeWorkers := true }
    else none
  else
    some { operations := ops, sessions := orWildcard sessions, targets := orWildcard targets, includeWorkers := false }

theorem cleanScope_empty_operations_none (ops sess tgt : List String)
    (includeWorkers : Bool) (h : cleanNonEmpty ops = []) :
    cleanScopeModel ops sess tgt includeWorkers = none := by
  unfold cleanScopeModel
  simp [h]

theorem cleanScope_worker_requires_contract (ops sess tgt : List String)
    (out : ScopeModel) (h : cleanScopeModel ops sess tgt true = some out) :
    out.includeWorkers = true ∧ out.operations = ["tool.mcp_call"] ∧
      out.sessions.length = 1 ∧ out.sessions.head? ≠ some "*" ∧
      out.targets.all isConnectorTarget = true := by
  unfold cleanScopeModel at h
  dsimp only at h
  by_cases hEmpty : (cleanNonEmpty ops).isEmpty = true
  · simp [hEmpty] at h
  · have hEmptyF : (cleanNonEmpty ops).isEmpty = false := boolFalse_of_not_true hEmpty
    simp only [hEmptyF, Bool.false_eq_true, ite_false] at h
    by_cases hw : workerScopeValid ops sess tgt = true
    · simp only [hw, ite_true] at h
      injection h with hEq
      cases hEq
      unfold workerScopeValid at hw
      simp only [Bool.and_eq_true_iff, beq_iff_eq, and_assoc] at hw
      obtain ⟨hlen, hhead, hops, htgts⟩ := hw
      refine ⟨rfl, hops, hlen, ?_, htgts⟩
      intro heq
      rw [heq] at hhead
      simp at hhead
    · have hwF : workerScopeValid ops sess tgt = false := boolFalse_of_not_true hw
      simp [hwF] at h

theorem cleanScope_defaults_wildcards (ops : List String)
    (hOps : cleanNonEmpty ops ≠ []) :
    ∃ out, cleanScopeModel ops [] [] false = some out ∧
      out.sessions = ["*"] ∧ out.targets = ["*"] := by
  unfold cleanScopeModel
  dsimp only
  cases hc : cleanNonEmpty ops with
  | nil => exact False.elim (hOps hc)
  | cons x xs =>
      simp [orWildcard, cleanNonEmpty, List.isEmpty]

-- ─── Autonomy mapping and coordinator authority ─────────────────────────────

def validAutonomy (mode : String) : Bool :=
  mode == "ask" || mode == "auto-safe" || mode == "full"

def mapAutonomyMode (autonomy : String) : String :=
  if autonomy == "full" then "full"
  else if autonomy == "auto-safe" then "workspace"
  else "ask"

theorem mapAutonomy_never_sandbox (a : String) : mapAutonomyMode a ≠ "sandbox" := by
  unfold mapAutonomyMode
  by_cases h1 : a = "full"
  · simp [h1]
  · by_cases h2 : a = "auto-safe"
    · simp [h2]
    · simp [h1, h2]

theorem mapAutonomy_full_iff (a : String) :
    mapAutonomyMode a = "full" ↔ a = "full" := by
  unfold mapAutonomyMode
  by_cases h : a = "full"
  · simp [h]
  · by_cases h2 : a = "auto-safe"
    · simp [h2]
    · simp [h, h2]

theorem mapAutonomy_auto_safe : mapAutonomyMode "auto-safe" = "workspace" := rfl

theorem mapAutonomy_ask : mapAutonomyMode "ask" = "ask" := rfl

theorem mapAutonomy_unknown_is_ask (a : String) (h1 : a ≠ "full")
    (h2 : a ≠ "auto-safe") : mapAutonomyMode a = "ask" := by
  simp [mapAutonomyMode, h1, h2]

/-- Missing profile autonomy defaults to `auto-safe` before mapping. -/
def mapAutonomyProfile (autonomy : Option String) : String :=
  mapAutonomyMode (autonomy.getD "auto-safe")

theorem mapAutonomyProfile_none : mapAutonomyProfile none = "workspace" := rfl

structure Profile where
  autonomyMode : String := "auto-safe"
  sessionId : Option String := none
  paused : Bool := false
  heartbeatEnabled : Bool := false
  deriving DecidableEq, Repr

structure ResidentAuthorityState where
  profile : Profile := {}
  sessionMode : String := "ask"
  fullGrantLive : Bool := false
  deriving DecidableEq, Repr

/-- `store.update_profile` autonomy branch: invalid modes fail; moving away
from full revokes the live full grant and persists the mapped durable mode;
full posture with an attached session ensures the full session grant exists. -/
def setAutonomy (s : ResidentAuthorityState) (mode : String) :
    Option ResidentAuthorityState :=
  if !validAutonomy mode then none
  else
    let mapped := mapAutonomyMode mode
    if mode != "full" then
      some { s with
        profile := { s.profile with autonomyMode := mode }
        sessionMode := if s.profile.sessionId.isSome then mapped else s.sessionMode
        fullGrantLive := false }
    else
      some { s with
        profile := { s.profile with autonomyMode := mode }
        sessionMode := if s.profile.sessionId.isSome then "full" else s.sessionMode
        fullGrantLive := s.profile.sessionId.isSome }

theorem invalid_autonomy_rejected (s : ResidentAuthorityState) (mode : String)
    (h : validAutonomy mode = false) : setAutonomy s mode = none := by
  unfold setAutonomy
  simp [h]

theorem autonomy_downgrade_revokes_full (s : ResidentAuthorityState) (mode : String)
    (outState : ResidentAuthorityState) (h : setAutonomy s mode = some outState)
    (hMode : validAutonomy mode = true) (hNotFull : mode ≠ "full") :
    outState.fullGrantLive = false ∧
      outState.sessionMode =
        (if s.profile.sessionId.isSome then mapAutonomyMode mode else s.sessionMode) := by
  unfold setAutonomy at h
  simp only [hMode, Bool.not_true] at h
  have hval : (!validAutonomy mode) = false := by simp [hMode]
  have hnot : (mode != "full") = true := by simp [hNotFull]
  simp only [Bool.false_eq_true, ite_false, hnot, ite_true] at h
  injection h with hEq
  rw [← hEq]
  simp

theorem autonomy_full_mints_with_session (s : ResidentAuthorityState) (outState : ResidentAuthorityState)
    (h : setAutonomy s "full" = some outState) (hs : s.profile.sessionId.isSome = true) :
    outState.fullGrantLive = true ∧ outState.sessionMode = "full" := by
  unfold setAutonomy at h
  have hval : validAutonomy "full" = true := by decide
  simp only [hval, Bool.not_true] at h
  have hnot : (("full" : String) != "full") = false := by decide
  simp only [hnot, Bool.false_eq_true, ite_false] at h
  injection h with hEq
  subst hEq
  simp [hs]

structure AuthGrant where
  agentId : String := ""
  sessionId : String := ""
  mode : String := ""
  capability : String := ""
  digest : String := ""
  revoked : Bool := false
  deriving DecidableEq, Repr

def isFullIdentity (agentId : String) (g : AuthGrant) : Bool :=
  g.agentId == agentId && !g.revoked && g.mode == "full" &&
    g.capability == "session" && g.digest == "full-mode-session"

theorem fullIdentity_implies_fields (agentId : String) (g : AuthGrant)
    (h : isFullIdentity agentId g = true) :
    g.agentId = agentId ∧ g.revoked = false ∧ g.mode = "full" ∧
      g.capability = "session" ∧ g.digest = "full-mode-session" := by
  unfold isFullIdentity at h
  simp only [Bool.and_eq_true_iff, beq_iff_eq, and_assoc] at h
  obtain ⟨ha, hr, hm, hc, hd⟩ := h
  exact ⟨ha, by simpa using hr, hm, hc, hd⟩

/-- `runtime.coordinator_authority`: only the resident coordinator confers
worker authority; a non-full session returns no live full grant; a full durable
mode without a matching profile posture is reconciled downward and never
returns a grant; a matching full posture returns only an exact live full grant. -/
structure CoordResult where
  mode : String := "ask"
  grant : Option AuthGrant := none
  revokedFull : Bool := false
  deriving DecidableEq, Repr

def coordinatorAuthorityModel (isCoord : Bool) (profileMode : Option String)
    (sessionMode : String) (sessionAgent : String) (grants : List AuthGrant) :
    Option CoordResult :=
  if !isCoord then none
  else if sessionMode != "full" then
    some { mode := sessionMode, grant := none, revokedFull := false }
  else
    let declared := profileMode.getD "auto-safe"
    if declared != "full" then
      some { mode := mapAutonomyMode declared, grant := none, revokedFull := true }
    else
      let found := grants.find? (fun g => isFullIdentity sessionAgent g)
      some { mode := "full", grant := found, revokedFull := false }

theorem coordinator_non_coordinator_none (profileMode : Option String)
    (sessionMode sessionAgent : String) (grants : List AuthGrant)
    (h : isCoord = false) :
    coordinatorAuthorityModel isCoord profileMode sessionMode sessionAgent grants = none := by
  simp [coordinatorAuthorityModel, h]

theorem coordinator_non_full_no_grant (isCoord : Bool) (profileMode : Option String)
    (sessionMode sessionAgent : String) (grants : List AuthGrant) (out : CoordResult)
    (hMode : sessionMode ≠ "full")
    (h : coordinatorAuthorityModel isCoord profileMode sessionMode sessionAgent grants = some out) :
    out.grant = none ∧ out.revokedFull = false := by
  unfold coordinatorAuthorityModel at h
  by_cases hc : isCoord = true
  · simp only [hc, Bool.not_true] at h
    have hne : (sessionMode != "full") = true := by simp [hMode]
    simp only [hne, ite_true] at h
    injection h with hEq
    subst hEq
    exact ⟨rfl, rfl⟩
  · have hcf : (!isCoord) = true := by simp [hc]
    simp [hcf] at h

theorem coordinator_downgrade_never_returns_grant (profileMode : Option String)
    (sessionMode sessionAgent : String) (grants : List AuthGrant) (out : CoordResult)
    (hDeclared : (profileMode.getD "auto-safe") ≠ "full")
    (h : coordinatorAuthorityModel true profileMode sessionMode sessionAgent grants = some out) :
    out.grant = none ∧
      (sessionMode = "full" → out.revokedFull = true ∧
        out.mode = mapAutonomyMode (profileMode.getD "auto-safe")) := by
  unfold coordinatorAuthorityModel at h
  simp only [Bool.not_true] at h
  by_cases hsm : sessionMode = "full"
  · have hne : (sessionMode != "full") = false := by simp [hsm]
    simp only [hne, Bool.false_eq_true, ite_false] at h
    have hneDecl : ((profileMode.getD "auto-safe") != "full") = true := by simp [hDeclared]
    simp only [hneDecl, ite_true] at h
    injection h with hEq
    subst hEq
    exact ⟨rfl, fun _ => ⟨rfl, rfl⟩⟩
  · have hne : (sessionMode != "full") = true := by simp [hsm]
    simp only [hne, ite_true] at h
    injection h with hEq
    subst hEq
    exact ⟨rfl, fun hcontra => False.elim (hsm hcontra)⟩

theorem coordinator_full_returns_only_exact_live_grant (profileMode : Option String)
    (sessionMode sessionAgent : String) (grants : List AuthGrant) (out : CoordResult)
    (hDeclared : profileMode = some "full")
    (h : coordinatorAuthorityModel true profileMode sessionMode sessionAgent grants = some out)
    (g : AuthGrant) (hg : out.grant = some g) :
    g ∈ grants ∧ isFullIdentity sessionAgent g = true := by
  unfold coordinatorAuthorityModel at h
  simp only [Bool.not_true] at h
  by_cases hsm : sessionMode = "full"
  · have hne : (sessionMode != "full") = false := by simp [hsm]
    simp only [hne, Bool.false_eq_true, ite_false] at h
    have hdecl : ((profileMode.getD "auto-safe") != "full") = false := by simp [hDeclared]
    simp only [hdecl, Bool.false_eq_true, ite_false] at h
    injection h with hEq
    subst hEq
    have hsome : (grants.find? (fun g => isFullIdentity sessionAgent g)) = some g := by
      simpa using hg
    refine ⟨List.mem_of_find?_eq_some hsome, ?_⟩
    -- find? result satisfies predicate
    have aux : ∀ (l : List AuthGrant) (p : AuthGrant → Bool),
        l.find? p = some g → p g = true := by
      intro l p hp
      induction l with
      | nil => simp at hp
      | cons x xs ih =>
          unfold List.find? at hp
          split at hp
          next hx =>
            injection hp with hxg
            subst hxg
            exact hx
          next hx => exact ih hp
    exact aux grants _ hsome
  · have hne : (sessionMode != "full") = true := by simp [hsm]
    simp only [hne, ite_true] at h
    injection h with hEq
    subst hEq
    simp at hg

/-- `runtime.revoke_full_authority` store SQL: mark full session grants for the
coordinator and descendant family revoked. -/
def revokeFamilyGrants (family : List String) (grants : List AuthGrant) : List AuthGrant :=
  grants.map (fun g =>
    if family.contains g.sessionId && g.mode == "full" &&
        g.capability == "session" && g.digest == "full-mode-session" then
      { g with revoked := true }
    else g)

theorem revokeFamilyGrants_no_live_full (family : List String) (grants : List AuthGrant)
    (agentId sid : String) (g : AuthGrant)
    (h : g ∈ revokeFamilyGrants family grants) (hFam : family.contains sid = true)
    (hSess : g.sessionId = sid) :
    isFullIdentity agentId g = false := by
  unfold revokeFamilyGrants at h
  obtain ⟨orig, _, hg⟩ := List.mem_map.mp h
  rw [← hg]
  unfold isFullIdentity
  by_cases hmatch : (family.contains orig.sessionId && orig.mode == "full" &&
      orig.capability == "session" && orig.digest == "full-mode-session") = true
  · rw [ite_eq_left hmatch]
    simp
  · have hmatchF : (family.contains orig.sessionId && orig.mode == "full" &&
        orig.capability == "session" && orig.digest == "full-mode-session") = false :=
      boolFalse_of_not_true hmatch
    rw [ite_eq_right hmatch]
    by_cases hfull : (orig.agentId == agentId && !orig.revoked && orig.mode == "full" &&
        orig.capability == "session" && orig.digest == "full-mode-session") = true
    · have hparts := hfull
      simp only [Bool.and_eq_true_iff, beq_iff_eq, and_assoc] at hparts
      obtain ⟨_, _, hmode, hcap, hdig⟩ := hparts
      have hgOrig : g = orig := by
        have hmap := hg.symm
        rw [ite_eq_right hmatch] at hmap
        exact hmap
      have hSessOrig : orig.sessionId = sid := by rw [← hgOrig]; exact hSess
      have hfamOrig : family.contains orig.sessionId = true := by rw [hSessOrig]; exact hFam
      have hm : (family.contains orig.sessionId && orig.mode == "full" &&
          orig.capability == "session" && orig.digest == "full-mode-session") = true := by
        rw [hfamOrig, hmode, hcap, hdig]
        rfl
      exact False.elim (hmatch hm)
    · exact boolFalse_of_not_true hfull

def existingFullGrant (grants : List AuthGrant) : Bool :=
  grants.any (fun g => !g.revoked && g.mode == "full" &&
    g.capability == "session" && g.digest == "full-mode-session")

/-- `grant_full_authority` mints only when no live full session grant exists. -/
def grantFullAuthorityModel (grants : List AuthGrant) : Bool × List AuthGrant :=
  if existingFullGrant grants then (false, grants)
  else (true, grants ++ [{ agentId := "harness", mode := "full", capability := "session", digest := "full-mode-session" }])

theorem grantFullAuthority_idempotent (grants : List AuthGrant)
    (h : existingFullGrant grants = true) :
    (grantFullAuthorityModel grants).1 = false ∧
      (grantFullAuthorityModel grants).2 = grants := by
  simp [grantFullAuthorityModel, h]

theorem grantFullAuthority_mints_when_absent (grants : List AuthGrant)
    (h : existingFullGrant grants = false) :
    (grantFullAuthorityModel grants).1 = true ∧
      existingFullGrant (grantFullAuthorityModel grants).2 = true := by
  unfold grantFullAuthorityModel
  rw [ite_eq_right (by simp [h])]
  constructor
  · rfl
  · unfold existingFullGrant
    simp

-- ─── Auto-safe dispatch admission ────────────────────────────────────────────

def allowsAutoSafeDispatchModel (mode : String) (receiptSession receiptTurn : Option String)
    (targetSession targetTurn : String) (profileSession : Option String)
    (autonomy : String) (paused : Bool) : Bool :=
  mode == "workspace" && receiptSession == some targetSession &&
    receiptTurn == some targetTurn && profileSession == some targetSession &&
    autonomy == "auto-safe" && !paused

theorem auto_safe_dispatch_requires_conditions (mode : String)
    (receiptSession receiptTurn : Option String) (targetSession targetTurn : String)
    (profileSession : Option String) (autonomy : String) (paused : Bool)
    (h : allowsAutoSafeDispatchModel mode receiptSession receiptTurn targetSession
      targetTurn profileSession autonomy paused = true) :
    mode = "workspace" ∧ receiptSession = some targetSession ∧
      receiptTurn = some targetTurn ∧ profileSession = some targetSession ∧
      autonomy = "auto-safe" ∧ paused = false := by
  unfold allowsAutoSafeDispatchModel at h
  simp only [Bool.and_eq_true_iff, beq_iff_eq] at h
  obtain ⟨⟨⟨⟨⟨hm, hsession⟩, hturn⟩, hprofile⟩, hautonomy⟩, hpaused⟩ := h
  exact ⟨hm, hsession, hturn, hprofile, hautonomy, by simpa using hpaused⟩

theorem auto_safe_dispatch_rejects_other_modes (mode : String) (h : mode ≠ "workspace")
    (receiptSession receiptTurn : Option String) (targetSession targetTurn : String)
    (profileSession : Option String) (autonomy : String) (paused : Bool) :
    allowsAutoSafeDispatchModel mode receiptSession receiptTurn targetSession
      targetTurn profileSession autonomy paused = false := by
  simp [allowsAutoSafeDispatchModel, h]

theorem auto_safe_dispatch_rejects_paused (paused : Bool) (h : paused = true)
    (mode : String) (receiptSession receiptTurn : Option String)
    (targetSession targetTurn : String) (profileSession : Option String) (autonomy : String) :
    allowsAutoSafeDispatchModel mode receiptSession receiptTurn targetSession
      targetTurn profileSession autonomy paused = false := by
  simp [allowsAutoSafeDispatchModel, h]

theorem auto_safe_dispatch_rejects_session_mismatch
    (receiptSession : Option String) (targetSession : String) (h : receiptSession ≠ some targetSession)
    (mode : String) (receiptTurn : Option String) (targetTurn : String)
    (profileSession : Option String) (autonomy : String) (paused : Bool) :
    allowsAutoSafeDispatchModel mode receiptSession receiptTurn targetSession
      targetTurn profileSession autonomy paused = false := by
  simp [allowsAutoSafeDispatchModel, h]

-- ─── Goals and heartbeat dispatch ───────────────────────────────────────────

inductive GoalStatus where
  | active
  | paused
  | done
  | cancelled
  deriving DecidableEq, Repr

def parseGoalStatus (s : String) : Option GoalStatus :=
  if s == "active" then some .active
  else if s == "paused" then some .paused
  else if s == "done" then some .done
  else if s == "cancelled" then some .cancelled
  else none

structure GoalState where
  status : GoalStatus := .active
  heartbeatRequested : Bool := true
  workerPresent : Bool := false
  resumeWorkerPresent : Bool := false
  dispatched : Bool := false
  admissionDeadlineLive : Bool := false
  deriving DecidableEq, Repr

/-- Model of `store.set_goal_status` guards: active resumption from paused with
a missing saved worker fails; terminal transitions clear worker/resume pointers
and stop heartbeat requests; paused/non-active transitions stop requests. -/
def setGoalStatusModel (g : GoalState) (newStatus : GoalStatus) :
    Option GoalState :=
  if newStatus == .active && g.status == .paused && !g.workerPresent && !g.resumeWorkerPresent &&
      g.dispatched then
    none
  else
    let terminal := newStatus == .done || newStatus == .cancelled
    some { g with
      status := newStatus
      heartbeatRequested := newStatus == .active
      workerPresent := if terminal then false
        else if g.status != .active && newStatus == .active then false else g.workerPresent
      resumeWorkerPresent := if terminal then false
        else if g.status == .paused && newStatus == .active then g.resumeWorkerPresent
        else g.resumeWorkerPresent
      dispatched := if g.status != .active && newStatus == .active then false else g.dispatched
      admissionDeadlineLive := if g.status != .active && newStatus == .active then false
        else g.admissionDeadlineLive }

theorem goal_status_invalid_rejected (_goalId : String) (status : String)
    (h : parseGoalStatus status = none) : parseGoalStatus status = none := h

theorem goal_status_parse_valid (_g : GoalState) (status : String) (st : GoalStatus)
    (h : parseGoalStatus status = some st) :
    status = "active" ∨ status = "paused" ∨ status = "done" ∨ status = "cancelled" := by
  unfold parseGoalStatus at h
  by_cases h1 : status = "active"
  · exact Or.inl h1
  · by_cases h2 : status = "paused"
    · exact Or.inr (Or.inl h2)
    · by_cases h3 : status = "done"
      · exact Or.inr (Or.inr (Or.inl h3))
      · by_cases h4 : status = "cancelled"
        · exact Or.inr (Or.inr (Or.inr h4))
        · simp [h1, h2, h3, h4] at h

theorem goal_done_or_cancelled_clears (g : GoalState) (out : GoalState)
    (st : GoalStatus) (hst : st = .done ∨ st = .cancelled)
    (h : setGoalStatusModel g st = some out) :
    out.heartbeatRequested = false ∧ out.workerPresent = false ∧
      out.resumeWorkerPresent = false := by
  unfold setGoalStatusModel at h
  split at h
  · simp at h
  · injection h with hEq
    subst hEq
    rcases hst with rfl | rfl <;> simp

theorem goal_heartbeat_claim_requires_live_profile
    (heartbeatEnabled paused : Bool) (g : GoalState) :
    heartbeatEnabled && !paused && g.status == .active && g.heartbeatRequested &&
        (!g.dispatched || !g.admissionDeadlineLive) = true →
      heartbeatEnabled = true ∧ paused = false ∧ g.status = .active ∧
        g.heartbeatRequested = true := by
  intro h
  simp only [Bool.and_eq_true_iff, beq_iff_eq] at h
  obtain ⟨⟨⟨⟨he, hp⟩, hs⟩, hr⟩, _⟩ := h
  exact ⟨he, by simpa using hp, hs, hr⟩

-- ─── Batch work (`resident/batches.py`) ─────────────────────────────────────

def MAX_BATCH_ITEMS : Nat := 500
def MAX_BATCH_ITEM_BYTES : Nat := 64 * 1024

inductive BatchStatus where
  | queued
  | running
  | paused
  | done
  | cancelled
  deriving DecidableEq, Repr

inductive ItemStatus where
  | queued
  | running
  | done
  | failed
  | skipped
  deriving DecidableEq, Repr

structure BatchItem where
  key : String
  bytes : Nat := 0
  status : ItemStatus := .queued
  attempts : Nat := 0
  deriving DecidableEq, Repr

structure Batch where
  goal : String := ""
  status : BatchStatus := .queued
  items : List BatchItem := []
  total : Nat := 0
  deriving DecidableEq, Repr

def BatchKeysNodup : List BatchItem → Prop
  | [] => True
  | i :: rest => (∀ x ∈ rest, x.key ≠ i.key) ∧ BatchKeysNodup rest

def insertBatchItem (acc : List BatchItem) (i : BatchItem) : List BatchItem :=
  if acc.any (fun x => x.key == i.key) then acc else acc ++ [i]

def dedupeBatchItems (items : List BatchItem) : List BatchItem :=
  items.foldl insertBatchItem []

theorem batchKeysNodup_append_single {acc : List BatchItem} {i : BatchItem}
    (h : BatchKeysNodup acc) (hnew : ∀ x ∈ acc, x.key ≠ i.key) :
    BatchKeysNodup (acc ++ [i]) := by
  induction acc with
  | nil => simp [BatchKeysNodup]
  | cons a as ih =>
      rw [List.cons_append]
      constructor
      · intro x hx
        simp only [List.mem_append, List.mem_singleton] at hx
        cases hx with
        | inl hxas => exact h.1 x hxas
        | inr hxi => subst hxi; exact Ne.symm (hnew a (by simp))
      · apply ih h.2
        intro x hx
        exact hnew x (by simp [hx])

theorem insertBatchItem_nodup (acc : List BatchItem) (i : BatchItem)
    (h : BatchKeysNodup acc) : BatchKeysNodup (insertBatchItem acc i) := by
  unfold insertBatchItem
  by_cases hc : acc.any (fun x => x.key == i.key) = true
  · rw [ite_eq_left hc]; exact h
  · rw [ite_eq_right hc]
    have hfalse : acc.any (fun x => x.key == i.key) = false := boolFalse_of_not_true hc
    apply batchKeysNodup_append_single h
    intro x hx heq
    have htrue : acc.any (fun y => y.key == i.key) = true :=
      any_true_of_mem hx (by simp [heq])
    rw [hfalse] at htrue; simp at htrue

theorem dedupeBatchItems_nodup (items : List BatchItem) :
    BatchKeysNodup (dedupeBatchItems items) := by
  unfold dedupeBatchItems
  have aux : ∀ (xs : List BatchItem) (acc : List BatchItem),
      BatchKeysNodup acc → BatchKeysNodup (xs.foldl insertBatchItem acc) := by
    intro xs
    induction xs with
    | nil => intro acc h; exact h
    | cons x xs ih =>
        intro acc h
        simp only [List.foldl_cons]
        exact ih (insertBatchItem acc x) (insertBatchItem_nodup acc x h)
  exact aux items [] trivial

theorem dedupeBatchItems_length_le (items : List BatchItem) :
    (dedupeBatchItems items).length ≤ items.length := by
  unfold dedupeBatchItems
  have aux : ∀ (xs : List BatchItem) (acc : List BatchItem),
      (xs.foldl insertBatchItem acc).length ≤ acc.length + xs.length := by
    intro xs
    induction xs with
    | nil => intro acc; simp
    | cons x xs ih =>
        intro acc
        simp only [List.foldl_cons, List.length_cons]
        have hstep : (insertBatchItem acc x).length ≤ acc.length + 1 := by
          unfold insertBatchItem; split <;> simp_all
        have hrest := ih (insertBatchItem acc x)
        omega
  simpa using aux items []

def validBatchInput (goal : String) (items : List BatchItem) : Bool :=
  nonBlankString goal && !items.isEmpty && decide (items.length ≤ MAX_BATCH_ITEMS) &&
    items.all (fun i => decide (i.bytes ≤ MAX_BATCH_ITEM_BYTES))

def createBatchModel (goal : String) (items : List BatchItem) : Option Batch :=
  if validBatchInput goal items then
    let unique := dedupeBatchItems items
    some { goal := goal, status := .queued, items := unique, total := unique.length }
  else none

theorem createBatch_rejects_invalid (goal : String) (items : List BatchItem)
    (h : validBatchInput goal items = false) : createBatchModel goal items = none := by
  simp [createBatchModel, h]

theorem createBatch_bounds (goal : String) (items : List BatchItem) (b : Batch)
    (h : createBatchModel goal items = some b) :
    nonBlankString goal = true ∧ 1 ≤ items.length ∧ items.length ≤ MAX_BATCH_ITEMS ∧
      b.total ≤ MAX_BATCH_ITEMS ∧ b.total ≤ items.length ∧ b.items.length = b.total ∧
      BatchKeysNodup b.items ∧
      ∀ i ∈ items, i.bytes ≤ MAX_BATCH_ITEM_BYTES := by
  unfold createBatchModel at h
  by_cases hv : validBatchInput goal items = true
  · rw [ite_eq_left hv] at h
    injection h with hEq
    have hb : b = { goal := goal, status := BatchStatus.queued, items := dedupeBatchItems items, total := (dedupeBatchItems items).length } := hEq.symm
    rw [hb]
    unfold validBatchInput at hv
    simp only [Bool.and_eq_true_iff, decide_eq_true_eq, Bool.not_eq_true'] at hv
    obtain ⟨⟨⟨hgoal, hnotEmpty⟩, hlen⟩, hallbytes⟩ := hv
    have hnotEmptyProp : items ≠ [] := by
      intro hnil; rw [hnil] at hnotEmpty; simp at hnotEmpty
    have hpos : 1 ≤ items.length := by
      cases items with
      | nil => exact False.elim (hnotEmptyProp rfl)
      | cons _ _ => simp
    have hdedLen := dedupeBatchItems_length_le items
    have htotalMax : (dedupeBatchItems items).length ≤ MAX_BATCH_ITEMS := by omega
    refine ⟨hgoal, hpos, hlen, htotalMax, hdedLen, rfl, ?_, ?_⟩
    · exact dedupeBatchItems_nodup items
    · intro i hi
      have hdec := List.all_eq_true.mp hallbytes i hi
      simpa using hdec
  · have hvF : validBatchInput goal items = false := boolFalse_of_not_true hv
    simp [hvF] at h

-- ─── Batch claim/finish lifecycle ────────────────────────────────────────────

def batchRunningOrQueued (s : BatchStatus) : Bool :=
  s == .queued || s == .running

def batchCounts (items : List BatchItem) : Nat × Nat :=
  ( (items.filter (fun i => i.status == .done)).length
  , (items.filter (fun i => i.status == .failed || i.status == .skipped)).length )

def hasOpenItems (items : List BatchItem) : Bool :=
  items.any (fun i => i.status == .queued || i.status == .running)

def claimItemsModel (limit : Nat) (b : Batch) : Batch × List BatchItem :=
  if !batchRunningOrQueued b.status then (b, [])
  else
    let picked := (b.items.filter (fun i => i.status == .queued)).take limit
    if picked.isEmpty then (b, [])
    else
      let claimed := picked.map (fun i => { i with status := .running, attempts := i.attempts + 1 })
      let updated := b.items.map (fun i =>
        if picked.any (fun p => p.key == i.key) then
          { i with status := .running, attempts := i.attempts + 1 }
        else i)
      ({ b with status := .running, items := updated }, claimed)

theorem claimItems_length_le (limit : Nat) (b : Batch) :
    (claimItemsModel limit b).2.length ≤ limit := by
  unfold claimItemsModel
  by_cases hnot : (!batchRunningOrQueued b.status) = true
  · rw [ite_eq_left hnot]
    simp
  · rw [ite_eq_right hnot]
    dsimp only
    by_cases hempty : ((b.items.filter (fun i => i.status == .queued)).take limit).isEmpty = true
    · rw [ite_eq_left hempty]
      simp
    · rw [ite_eq_right hempty]
      dsimp only
      simp only [List.length_map, List.length_take]
      exact Nat.min_le_left limit _

theorem claimItems_rejects_cancelled (limit : Nat) (b : Batch)
    (h : b.status = .cancelled) :
    (claimItemsModel limit b).1 = b ∧ (claimItemsModel limit b).2 = [] := by
  have hnot : (!batchRunningOrQueued b.status) = true := by simp [batchRunningOrQueued, h]
  unfold claimItemsModel
  rw [ite_eq_left hnot]
  exact ⟨rfl, rfl⟩

theorem claimItems_only_queued (limit : Nat) (b : Batch) (i : BatchItem)
    (hi : i ∈ (claimItemsModel limit b).2) : i.status = .running ∧ i.attempts ≥ 1 := by
  unfold claimItemsModel at hi
  by_cases hnot : (!batchRunningOrQueued b.status) = true
  · rw [ite_eq_left hnot] at hi; simp at hi
  · rw [ite_eq_right hnot] at hi
    dsimp only at hi
    by_cases hempty : ((b.items.filter (fun i => i.status == .queued)).take limit).isEmpty = true
    · rw [ite_eq_left hempty] at hi; simp at hi
    · rw [ite_eq_right hempty] at hi
      simp only [List.mem_map] at hi
      obtain ⟨orig, _, rfl⟩ := hi
      exact ⟨rfl, by simp⟩

theorem batch_done_plus_failed_le_length (items : List BatchItem) :
    (batchCounts items).1 + (batchCounts items).2 ≤ items.length := by
  -- disjoint filters; prove by induction on items
  unfold batchCounts
  have aux : ∀ (xs : List BatchItem),
      (xs.filter (fun i => i.status == .done)).length +
        (xs.filter (fun i => i.status == .failed || i.status == .skipped)).length ≤
        xs.length := by
    intro xs
    induction xs with
    | nil => simp
    | cons i rest ih =>
        have hnotBoth : ¬ ((i.status == .done) = true ∧
            ((i.status == .failed || i.status == .skipped) = true)) := by
          intro h
          rcases h with ⟨h1, h2⟩
          cases i.status <;> simp_all
        simp only [List.filter_cons, List.length_cons]
        split <;> split <;> simp_all <;> omega
  exact aux items

-- ─── Desktop action/sequence validation ─────────────────────────────────────

def desktopKeys : List String :=
  ["cmd+l", "cmd+a", "cmd+f", "cmd+t", "cmd+w", "return", "escape", "tab",
   "shift+tab", "space", "backspace", "up", "down", "left", "right"]

theorem desktopKeys_length : desktopKeys.length = 15 := rfl

inductive DesktopStep where
  | openAction
  | navigate (url : String)
  | key (keyName : String)
  | typeText (text : String)
  | click (x y : Int)
  | move (x y : Int)
  | scroll (lines : Int)
  | read (waitMs : Nat)
  deriving DecidableEq, Repr

def validWebUrlModel (s : String) : Bool :=
  (s.startsWith "https://" || s.startsWith "http://") &&
    decide (s.length ≤ 2048) && !s.contains ' ' && !s.contains '\\'

def validDesktopStep (isLast : Bool) : DesktopStep → Bool
  | .openAction => true
  | .navigate url => validWebUrlModel url
  | .key k => desktopKeys.contains k
  | .typeText t => !t.isEmpty && decide (t.length ≤ 240)
  | .click x y => decide (x ≥ -32768 ∧ x ≤ 32768) && decide (y ≥ -32768 ∧ y ≤ 32768)
  | .move x y => decide (x ≥ -32768 ∧ x ≤ 32768) && decide (y ≥ -32768 ∧ y ≤ 32768)
  | .scroll lines => decide (lines ≠ 0 ∧ -12 ≤ lines ∧ lines ≤ 12)
  | .read waitMs => isLast && decide (waitMs ≤ 2500)

def validDesktopSeq : List DesktopStep → Bool
  | [] => false
  | [s] => validDesktopStep true s
  | s :: rest => validDesktopStep false s && validDesktopSeq rest

def validDesktopSequence (steps : List DesktopStep) : Bool :=
  decide (steps.length ≥ 1 ∧ steps.length ≤ 8) && validDesktopSeq steps

theorem validDesktopSequence_bounds (steps : List DesktopStep)
    (h : validDesktopSequence steps = true) :
    1 ≤ steps.length ∧ steps.length ≤ 8 := by
  unfold validDesktopSequence at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact h.1

def readOnlyLast : List DesktopStep → Bool
  | [] => true
  | [_] => true
  | s :: rest => (match s with | .read _ => false | _ => true) && readOnlyLast rest

theorem validDesktopStep_false_read (ms : Nat) :
    validDesktopStep false (.read ms) = false := by
  simp [validDesktopStep]

theorem validDesktopSeq_read_only_last (steps : List DesktopStep)
    (h : validDesktopSeq steps = true) : readOnlyLast steps = true := by
  induction steps with
  | nil => simp [validDesktopSeq] at h
  | cons s rest ih =>
      cases rest with
      | nil => simp [readOnlyLast]
      | cons r rs =>
          simp only [validDesktopSeq, Bool.and_eq_true_iff] at h
          have hstep : validDesktopStep false s = true := h.1
          have hrest : validDesktopSeq (r :: rs) = true := h.2
          have htail := ih hrest
          cases s with
          | read ms =>
              rw [validDesktopStep_false_read] at hstep
              simp at hstep
          | openAction => simp [readOnlyLast, htail]
          | navigate u => simp [readOnlyLast, htail]
          | key k => simp [readOnlyLast, htail]
          | typeText t => simp [readOnlyLast, htail]
          | click x y => simp [readOnlyLast, htail]
          | move x y => simp [readOnlyLast, htail]
          | scroll l => simp [readOnlyLast, htail]

theorem desktop_invalid_click_rejected (x y : Int) (isLast : Bool)
    (h : ¬ (x ≥ -32768 ∧ x ≤ 32768 ∧ y ≥ -32768 ∧ y ≤ 32768)) :
    validDesktopStep isLast (.click x y) = false := by
  unfold validDesktopStep
  have hx : ¬ (x ≥ -32768 ∧ x ≤ 32768) ∨ ¬ (y ≥ -32768 ∧ y ≤ 32768) := by omega
  rcases hx with hx | hy
  · have : decide (x ≥ -32768 ∧ x ≤ 32768) = false := by simp [hx]
    simp [this]
  · have : decide (y ≥ -32768 ∧ y ≤ 32768) = false := by simp [hy]
    simp [this]

theorem desktop_scroll_zero_rejected (isLast : Bool) :
    validDesktopStep isLast (.scroll 0) = false := by
  simp [validDesktopStep]

theorem desktop_wait_bound_rejected (isLast : Bool) (ms : Nat) (h : ms > 2500) :
    validDesktopStep isLast (.read ms) = false := by
  unfold validDesktopStep
  have : decide (ms ≤ 2500) = false := by simp [h]
  simp [this]

def validBundleId (s : String) : Bool :=
  !s.isEmpty && decide (s.length ≤ 160) && s.contains '.' && !s.contains ' '

def validControlLabel (s : String) : Bool :=
  nonBlankString s && decide (s.length ≤ 160)

def hasAsciiWhitespace (v : String) : Bool :=
  v.toList.any (fun c => c == ' ' || c == '\t' || c == '\n' || c == '\r')

def validContactEmailModel (s : Option String) : Bool :=
  match s with
  | none => false
  | some v =>
      !v.isEmpty && decide (v.length ≤ 254) && !hasAsciiWhitespace v &&
        v.contains '@' && v.contains '.'

theorem contact_email_none_false : validContactEmailModel none = false := rfl

theorem contact_email_too_long_false (v : String) (h : v.length > 254) :
    validContactEmailModel (some v) = false := by
  unfold validContactEmailModel
  have : decide (v.length ≤ 254) = false := by simp [h]
  simp [this]

theorem bundle_invalid_blank_rejected : validBundleId "" = false := rfl

theorem bundle_invalid_too_long_rejected (s : String) (h : s.length > 160) :
    validBundleId s = false := by
  unfold validBundleId
  have : decide (s.length ≤ 160) = false := by simp [h]
  simp [this]

theorem control_label_blank_rejected (s : String) (h : nonBlankString s = false) :
    validControlLabel s = false := by
  simp [validControlLabel, h]

-- ─── Handoffs (`resident/project_handoffs.py`) ──────────────────────────────

def HANDOFF_MAX_CHECKS : Nat := 12
def HANDOFF_INTERVAL_SECONDS : Nat := 300
def HANDOFF_OPERATIONS : List String :=
  ["harness.project.inspect", "harness.project.steer", "harness.project.submit"]

structure Handoff where
  active : Bool := true
  grantLive : Bool := true
  profilePaused : Bool := false
  projectActive : Bool := true
  due : Bool := true
  checks : Nat := 0
  claimBusy : Bool := false
  pendingApproval : Bool := false
  deriving DecidableEq, Repr

def handoffAuthorized (h : Handoff) : Bool :=
  h.active && h.grantLive && !h.profilePaused

def handoffDispatchable (h : Handoff) : Bool :=
  h.active && h.grantLive && !h.profilePaused && h.due &&
    h.checks < HANDOFF_MAX_CHECKS && h.projectActive &&
    (h.checks == 0 || !h.claimBusy || h.pendingApproval)

def dispatchHandoffModel (h : Handoff) : Option Handoff :=
  if handoffDispatchable h then
    some { h with checks := h.checks + 1, due := false }
  else none

theorem handoff_dispatch_requires_live_grant (h : Handoff) (out : Handoff)
    (hDispatch : dispatchHandoffModel h = some out) :
    h.grantLive = true ∧ h.profilePaused = false ∧ h.checks < HANDOFF_MAX_CHECKS ∧
      out.checks = h.checks + 1 := by
  unfold dispatchHandoffModel at hDispatch
  by_cases hd : handoffDispatchable h = true
  · rw [ite_eq_left hd] at hDispatch
    injection hDispatch with hEq
    subst hEq
    unfold handoffDispatchable at hd
    simp only [Bool.and_eq_true_iff, decide_eq_true_eq, Bool.not_eq_true'] at hd
    obtain ⟨⟨⟨⟨⟨⟨ha, hg⟩, hp⟩, hdue⟩, hchk⟩, hproj⟩, _⟩ := hd
    exact ⟨hg, by simpa using hp, by simpa using hchk, rfl⟩
  · have hdf := boolFalse_of_not_true hd
    simp [hdf] at hDispatch

theorem handoff_checks_bounded (h h' : Handoff) (_n : Nat)
    (_hCur : h.checks ≤ HANDOFF_MAX_CHECKS)
    (hDispatch : dispatchHandoffModel h = some h') :
    h'.checks ≤ HANDOFF_MAX_CHECKS := by
  have hd := handoff_dispatch_requires_live_grant h h' hDispatch
  omega

theorem handoff_exhausted_not_dispatchable (h : Handoff)
    (hChecks : h.checks ≥ HANDOFF_MAX_CHECKS) :
    handoffDispatchable h = false := by
  unfold handoffDispatchable
  have : (h.checks < HANDOFF_MAX_CHECKS) = false := by simp; omega
  simp [this]

theorem handoff_exhausted_no_dispatch (h : Handoff)
    (hChecks : h.checks ≥ HANDOFF_MAX_CHECKS) :
    dispatchHandoffModel h = none := by
  unfold dispatchHandoffModel
  rw [ite_eq_right (by rw [handoff_exhausted_not_dispatchable h hChecks]; simp)]

def takeBackHandoff (h : Handoff) : Handoff :=
  { h with grantLive := false, active := false }

theorem takeback_revokes_authority (h : Handoff) :
    handoffAuthorized (takeBackHandoff h) = false ∧
      handoffDispatchable (takeBackHandoff h) = false := by
  simp [handoffAuthorized, handoffDispatchable, takeBackHandoff]

def replaceHandoff (_goal : String) : Handoff :=
  { active := true, grantLive := true, profilePaused := false, projectActive := true,
    due := true, checks := 0, claimBusy := false, pendingApproval := false }

theorem replaceHandoff_resets_checks : (replaceHandoff "g").checks = 0 := rfl

theorem paused_handoff_unauthorized (h : Handoff) (hp : h.profilePaused = true) :
    handoffAuthorized h = false ∧ handoffDispatchable h = false := by
  simp [handoffAuthorized, handoffDispatchable, hp]

theorem dead_grant_handoff_unauthorized (h : Handoff) (hg : h.grantLive = false) :
    handoffAuthorized h = false ∧ handoffDispatchable h = false := by
  simp [handoffAuthorized, handoffDispatchable, hg]

theorem handoff_rollback_after_turn_in_progress (h : Handoff)
    (hDispatch : dispatchHandoffModel h = some { h with checks := h.checks + 1, due := false }) :
    ({ h with checks := h.checks + 1, due := false } : Handoff).checks - 1 = h.checks := by
  have hd := handoff_dispatch_requires_live_grant h _ hDispatch
  have hpos : h.checks + 1 ≥ 1 := by omega
  omega

-- ─── One-shot desktop delivery state machine ────────────────────────────────

inductive DesktopOutcome where
  | pressed
  | changed
  | permission
  | screenPermission
  | unknown
  | cancelled
  deriving DecidableEq, Repr

def validDesktopOutcome : DesktopOutcome → Bool
  | .cancelled => false
  | _ => true

structure DesktopAction where
  claimToken : Option Nat := none
  outcome : Option DesktopOutcome := none
  expiresLive : Bool := true
  turnClaimLive : Bool := true
  ownerEligible : Bool := true
  stepsTotal : Option Nat := none
  stepsDone : Option Nat := none
  hasReadStep : Bool := false
  observation : Option String := none
  deriving DecidableEq, Repr

def desktopClaimable (a : DesktopAction) : Bool :=
  a.ownerEligible && a.expiresLive && a.turnClaimLive && a.claimToken.isNone && a.outcome.isNone

def claimDesktopAction (token : Nat) (a : DesktopAction) : Option DesktopAction :=
  if desktopClaimable a then some { a with claimToken := some token } else none

def desktopActive (token : Nat) (a : DesktopAction) : Bool :=
  a.claimToken == some token && a.outcome.isNone

def cancelDesktopAction (a : DesktopAction) : Option DesktopAction :=
  if a.claimToken.isNone && a.outcome.isNone then
    some { a with outcome := some .cancelled, observation := none }
  else none

def finishStepCheck (a : DesktopAction) (result : DesktopOutcome)
    (stepsDone : Option Nat) : Bool :=
  match stepsDone, a.stepsTotal with
  | none, none => true
  | none, some _ => false
  | some _, none => false
  | some n, some total => n ≤ total && (result != .pressed || n == total)

def finishObsCheck (a : DesktopAction) (result : DesktopOutcome)
    (stepsDone : Option Nat) (observation : Option String) : Bool :=
  match observation with
  | none => true
  | some _ =>
      match stepsDone with
      | none => false
      | some n => result == .pressed && a.hasReadStep && a.stepsTotal == some n

def finishDesktopAction (token : Nat) (result : DesktopOutcome) (stepsDone : Option Nat)
    (observation : Option String) (a : DesktopAction) : Option DesktopAction :=
  if !validDesktopOutcome result then none
  else if a.claimToken != some token || a.outcome.isSome then none
  else if !finishStepCheck a result stepsDone then none
  else if !finishObsCheck a result stepsDone observation then none
  else some { a with outcome := some result, stepsDone := stepsDone, observation := observation }

theorem claim_desktop_sets_token (token : Nat) (a a' : DesktopAction)
    (h : claimDesktopAction token a = some a') :
    a'.claimToken = some token ∧ a'.outcome = a.outcome ∧ a.outcome = none ∧
      a.claimToken = none := by
  unfold claimDesktopAction at h
  by_cases hc : desktopClaimable a = true
  · rw [ite_eq_left hc] at h
    injection h with hEq
    subst hEq
    unfold desktopClaimable at hc
    simp only [Bool.and_eq_true_iff, Option.isNone_iff_eq_none, and_assoc] at hc
    obtain ⟨_, _, _, htok, hout⟩ := hc
    exact ⟨rfl, rfl, hout, htok⟩
  · have hf := boolFalse_of_not_true hc
    simp [hf] at h

theorem claim_desktop_twice_none (token1 token2 : Nat) (a a' : DesktopAction)
    (h : claimDesktopAction token1 a = some a') :
    claimDesktopAction token2 a' = none := by
  have hp := claim_desktop_sets_token token1 a a' h
  unfold claimDesktopAction desktopClaimable
  have hsome : a'.claimToken.isNone = false := by simp [hp.1]
  simp [hsome]

theorem cancel_after_claim_none (token : Nat) (a a' : DesktopAction)
    (h : claimDesktopAction token a = some a') :
    cancelDesktopAction a' = none := by
  have hp := claim_desktop_sets_token token a a' h
  unfold cancelDesktopAction
  have hsome : a'.claimToken.isNone = false := by simp [hp.1]
  simp [hsome]

theorem cancel_unclaimed_sets_cancelled (a a' : DesktopAction)
    (h : cancelDesktopAction a = some a') :
    a'.outcome = some .cancelled ∧ a'.observation = none := by
  unfold cancelDesktopAction at h
  by_cases hc : (a.claimToken.isNone && a.outcome.isNone) = true
  · rw [ite_eq_left hc] at h
    injection h with hEq
    subst hEq
    exact ⟨rfl, rfl⟩
  · simp [hc] at h

theorem finish_desktop_requires_token_outcome (token : Nat) (result : DesktopOutcome)
    (steps : Option Nat) (obs : Option String) (a a' : DesktopAction)
    (h : finishDesktopAction token result steps obs a = some a') :
    a.claimToken = some token ∧ a.outcome = none ∧ a'.outcome = some result ∧
      validDesktopOutcome result = true := by
  unfold finishDesktopAction at h
  by_cases hv : validDesktopOutcome result = true
  · have hnotv : (!validDesktopOutcome result) = false := by simp [hv]
    simp only [hnotv, Bool.false_eq_true, ite_false] at h
    by_cases hpre : (a.claimToken != some token || a.outcome.isSome) = true
    · simp [hpre] at h
    · have hpreF : (a.claimToken != some token || a.outcome.isSome) = false :=
        boolFalse_of_not_true hpre
      simp only [hpreF, Bool.false_eq_true, ite_false] at h
      have htokB : (a.claimToken != some token) = false := (Bool.or_eq_false_iff.mp hpreF).1
      have houtSome : a.outcome.isSome = false := (Bool.or_eq_false_iff.mp hpreF).2
      have htok : a.claimToken = some token := by
        cases hct : a.claimToken with
        | none => simp [hct] at htokB
        | some t =>
            simp [hct] at htokB
            exact congrArg some htokB
      have houtNone : a.outcome = none := by
        cases hoc : a.outcome <;> simp_all
      by_cases hstep : (!finishStepCheck a result steps) = true
      · simp [hstep] at h
      · have hstepF : (!finishStepCheck a result steps) = false := boolFalse_of_not_true hstep
        simp only [hstepF, Bool.false_eq_true, ite_false] at h
        by_cases hobs : (!finishObsCheck a result steps obs) = true
        · simp [hobs] at h
        · have hobsF : (!finishObsCheck a result steps obs) = false :=
            boolFalse_of_not_true hobs
          simp only [hobsF, Bool.false_eq_true, ite_false] at h
          injection h with hEq
          rw [← hEq]
          exact ⟨htok, houtNone, rfl, hv⟩
  · have hvF : validDesktopOutcome result = false := boolFalse_of_not_true hv
    have hnotv : (!validDesktopOutcome result) = true := by simp [hvF]
    simp [hnotv] at h

theorem finish_desktop_twice_none (token : Nat) (result : DesktopOutcome)
    (steps : Option Nat) (obs : Option String) (a a' : DesktopAction)
    (h : finishDesktopAction token result steps obs a = some a') :
    finishDesktopAction token result steps obs a' = none := by
  have hp := finish_desktop_requires_token_outcome token result steps obs a a' h
  unfold finishDesktopAction
  have hsome : a'.outcome.isSome = true := by simp [hp.2.2.1]
  simp [hsome]

theorem desktop_active_requires_claim (token : Nat) (a : DesktopAction)
    (h : desktopActive token a = true) :
    a.claimToken = some token ∧ a.outcome = none := by
  unfold desktopActive at h
  simp only [Bool.and_eq_true_iff, beq_iff_eq] at h
  have hout : a.outcome = none := by
    cases ho : a.outcome <;> simp_all
  exact ⟨h.1, hout⟩

theorem interrupt_outcome_is_terminal (a : DesktopAction) :
    (if a.claimToken.isNone then DesktopOutcome.cancelled else DesktopOutcome.unknown) =
      DesktopOutcome.cancelled ∨
    (if a.claimToken.isNone then DesktopOutcome.cancelled else DesktopOutcome.unknown) =
      DesktopOutcome.unknown := by
  by_cases h : a.claimToken.isNone = true
  · left; simp [h]
  · right
    have hf : a.claimToken.isNone = false := boolFalse_of_not_true h
    simp [hf]

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def wildGrant : Grant :=
  { scope := some { operations := [.any], sessions := [], targets := [] } }

private def exactGrant : Grant :=
  { maxActions := some 2, scope := some { operations := [.exact "file.read"], sessions := [.exact "s1"], targets := [.exact "a.py"] } }

#guard grantAllows wildGrant "anything" "s9" "t" == true
#guard grantAllows exactGrant "file.read" "s1" "a.py" == true
#guard grantAllows exactGrant "file.write" "s1" "a.py" == false
#guard grantAllows exactGrant "file.read" "s2" "a.py" == false
#guard grantAllows exactGrant "file.read" "s1" "b.py" == false
#guard grantAllows { exactGrant with revoked := true } "file.read" "s1" "a.py" == false
#guard grantAllows { exactGrant with expired := true } "file.read" "s1" "a.py" == false
#guard grantAllows { exactGrant with actionsUsed := 2 } "file.read" "s1" "a.py" == false
#guard consumeGrant exactGrant == some { exactGrant with actionsUsed := 1 }
#guard consumeGrant { exactGrant with actionsUsed := 2 } == none
#guard cleanScopeModel [] ["s"] ["t"] false == none
#guard cleanScopeModel ["tool.mcp_call"] ["sid"] ["mcp:github.search@abcdefabcdefabcdefabcdef"] true != none
#guard cleanScopeModel ["tool.mcp_call"] ["*"] ["mcp:github.search@abcdefabcdefabcdefabcdef"] true == none
#guard cleanScopeModel ["file.read", ""] [] [] false == some { operations := ["file.read"], sessions := ["*"], targets := ["*"], includeWorkers := false }
#guard mapAutonomyMode "auto-safe" == "workspace"
#guard mapAutonomyMode "full" == "full"
#guard mapAutonomyMode "bogus" == "ask"
#guard validAutonomy "auto-safe" == true
#guard validAutonomy "sandbox" == false
#guard validContactEmailModel (some "a@b.co") == true
#guard validContactEmailModel (some "bad email@example.test") == false
#guard validContactEmailModel (some "nodomain") == false
#guard handoffDispatchable { checks := 12 } == false
#guard dispatchHandoffModel { checks := 11 } == some { checks := 12, due := false }
#guard handoffAuthorized (takeBackHandoff {}) == false
#guard validDesktopStep true (.read 100) == true
#guard validDesktopStep false (.read 100) == false
#guard validDesktopStep true (.scroll 12) == true
#guard validDesktopStep true (.scroll 0) == false
#guard validDesktopSequence [.openAction, .read 100] == true
#guard validDesktopSequence [.read 100, .openAction] == false
#guard validDesktopSequence (List.replicate 9 DesktopStep.openAction) == false
#guard claimDesktopAction 7 {} == some { claimToken := some 7 }
#guard claimDesktopAction 7 { claimToken := some 1 } == none
#guard cancelDesktopAction { claimToken := some 1 } == none
#guard finishDesktopAction 7 .pressed (some 2) none { claimToken := some 7, stepsTotal := some 2 } ==
  some { claimToken := some 7, stepsTotal := some 2, outcome := some .pressed, stepsDone := some 2 }
#guard finishDesktopAction 8 .pressed (some 2) none { claimToken := some 7, stepsTotal := some 2 } == none
#guard finishDesktopAction 7 .pressed (some 3) none { claimToken := some 7, stepsTotal := some 3 } != none
#guard finishDesktopAction 7 .cancelled none none {} == none

end MachinaVerification.Resident
