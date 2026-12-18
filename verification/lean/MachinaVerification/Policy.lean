import MachinaVerification.Basic

/-!
# Permission policy model

This module is a pure, clock-free model of the deterministic decision kernel in
`machina/permissions/policy.py`. OS/filesystem classification (sensitive path
detection, routine command grammar, real clocks, symlink resolution) is supplied
as explicit inputs (`derivedSensitive`, `expired`, normalized path components,
etc.) so that the Lean model stays decidable while the conformance fixtures feed
it values computed by the real Python implementation.

Theorems below are universal statements about this model; `#guard` checks are
concrete unit tests. See `verification/FEATURE_COVERAGE.md` for the exact scope
and the unmodeled runtime/OS edges.
-/

namespace MachinaVerification.Policy

inductive Mode where
  | ask
  | workspace
  | sandbox
  | full
  deriving DecidableEq, Repr, BEq

namespace Mode
def isFull : Mode → Bool
  | .full => true
  | _ => false

def isWorkspace : Mode → Bool
  | .workspace => true
  | _ => false

def allowsRoutine : Mode → Bool
  | .full => false
  | _ => true
end Mode

inductive Verdict where
  | allowed
  | pending
  | denied
  deriving DecidableEq, Repr, BEq

inductive DesktopSetting where
  | auto
  | always
  | never
  | unknown
  deriving DecidableEq, Repr, BEq

/-- A normalized grant record. `capabilities` is the split form of the durable
comma-joined `capability` column (`grant_capability` in store.py). `expired`
abstracts `_grant_usable`'s wall-clock comparison with a boolean supplied by the
adapter. -/
structure Grant where
  mode : Mode := .ask
  capabilities : List String := []
  grantDigest : String := ""
  revoked : Bool := false
  sessionId : Option String := none
  agentId : Option String := none
  expired : Bool := false
  scopePath : Option (List String) := none
  scopeType : String := "file"
  deriving DecidableEq, Repr

/-- Request model. Paths are normalized component lists; the adapter resolves
and canonicalizes them exactly as `normalize_request` does. -/
structure Request where
  mode : Mode := .ask
  backend : String := "host"
  operation : String := ""
  tool : String := ""
  capabilities : List String := []
  derivedSensitive : List String := []
  targets : List (List String) := []
  workspaceRoot : List String := []
  residentLifeRoot : List String := [".machina", "resident-life"]
  sessionId : String := ""
  agentId : String := ""
  digest : String := ""
  desktopSetting : DesktopSetting := .auto
  routineCommand : Bool := false
  deriving DecidableEq, Repr

structure Decision where
  verdict : Verdict
  reason : String
  sensitive : List String := []
  deriving DecidableEq, Repr

def confirmOperations : List String :=
  ["tool.apple_mail_send", "tool.web_form_submit", "tool.opencli.send"]

def desktopOperations : List String :=
  ["tool.computer", "tool.resident_desktop_run", "tool.resident_desktop_press"]

def confirmCapabilities : List String :=
  ["opencli-send", "private-browser-send"]

def reviewCapabilities : List String :=
  [ "credential_access"
  , "privilege_escalation"
  , "security_settings"
  , "destructive_system"
  , "opaque_execution_review"
  , "mcp_external_review"
  , "web_form_submission"
  , "opencli-send"
  , "private-browser-send"
  ]

def webReadTools : List String :=
  [ "web_search"
  , "web_extract"
  , "web_browse"
  , "web_research"
  , "web_crawl"
  , "web_form_inspect"
  ]

/-- `_grant_usable`: revoked, session/agent mismatch, or expiry fails closed. -/
def usable (g : Grant) (r : Request) : Bool :=
  !g.revoked &&
    (match g.sessionId with
     | none => true
     | some s => s == r.sessionId) &&
    (match g.agentId with
     | none => true
     | some a => a == r.agentId) &&
    !g.expired

def isFullGrant (g : Grant) (r : Request) : Bool :=
  usable g r && g.mode.isFull && g.capabilities.contains "session" &&
    g.grantDigest == "full-mode-session"

/-- `_has_full_grant`: a live full-mode session grant bound to this request. -/
def hasFullGrant (r : Request) (grants : List Grant) : Bool :=
  grants.any (fun g => isFullGrant g r)

/-- Request-bound containment (`_inside_workspace`). -/
def inside (root target : List String) : Bool := listPrefix root target

/-- `_scope_allows`: exact file identity vs component-wise directory containment. -/
def scopeAllows (g : Grant) (r : Request) : Bool :=
  match g.scopePath with
  | none => true
  | some scope =>
      if r.targets.isEmpty then false
      else if g.scopeType == "dir" then
        r.targets.all (fun t => inside scope t)
      else
        r.targets.all (fun t => t == scope)

def fileScopeAllows (scope : List String) (targets : List (List String)) : Bool :=
  targets.all (fun t => t == scope)

def dirScopeAllows (scope : List String) (targets : List (List String)) : Bool :=
  targets.all (fun t => inside scope t)

def sensitiveCaps (r : Request) : List String :=
  uniqueStrings
    ((r.capabilities ++ r.derivedSensitive).filter (fun c => reviewCapabilities.contains c))

/-- Every required sensitive capability must be covered by a usable, exact
digest-bound grant whose exact capability set contains that capability. -/
def coveredByGrants (r : Request) (grants : List Grant) (needed : List String) : Bool :=
  needed.all (fun cap =>
    grants.any (fun g =>
      usable g r && g.grantDigest == r.digest && g.capabilities.contains cap))

/-- `_desktop_review_required` with the config setting abstracted. Unknown
settings fail closed to review. -/
def desktopReviewRequired (setting : DesktopSetting) (r : Request) (grants : List Grant) : Bool :=
  match setting with
  | .never => false
  | .always => true
  | .auto => !(r.mode.isFull && hasFullGrant r grants)
  | .unknown => true

def confirmCondition (r : Request) : Bool :=
  confirmOperations.contains r.operation ||
    r.capabilities.any (fun c => confirmCapabilities.contains c)

def mcpExternalReview (r : Request) : Bool :=
  r.operation == "tool.mcp_call" && r.capabilities.contains "mcp_external_review"

def makiLifePrivateWrite (r : Request) : Bool :=
  r.agentId == "maki-life" && r.operation == "file.write" && !r.targets.isEmpty &&
    r.targets.all (fun t => inside r.residentLifeRoot t)

def residentLifeArtifact (r : Request) : Bool :=
  r.capabilities.contains "resident-life-artifact" && r.operation == "file.write" &&
    !r.targets.isEmpty && r.targets.all (fun t => inside r.workspaceRoot t)

def privateBrowserRead (r : Request) : Bool :=
  r.capabilities.contains "private-browser-read"

def opencliRead (r : Request) : Bool :=
  r.capabilities.contains "opencli-read"

/-- Priority-preserving early branches of `policy.decide` (everything before the
sensitive/in-process/ordinary/scoped-grant tail). -/
def decideEarly (r : Request) (grants : List Grant) : Option Decision :=
  if confirmCondition r then
    some ⟨.pending, "confirm the exact external send", []⟩
  else if mcpExternalReview r then
    some ⟨.pending, "confirm the exact external send", []⟩
  else if desktopOperations.contains r.operation &&
      desktopReviewRequired r.desktopSetting r grants then
    some ⟨.pending, "review this exact desktop action", []⟩
  else if makiLifePrivateWrite r then
    some ⟨.allowed, "resident personal workspace write", []⟩
  else if r.mode.isFull && hasFullGrant r grants then
    some ⟨.allowed, "full-mode session grant", []⟩
  else if r.mode.isFull then
    some ⟨.pending, "full mode requires explicit session activation (/mode full)", []⟩
  else if residentLifeArtifact r then
    some ⟨.allowed, "resident personal artifact inside its workspace", []⟩
  else if privateBrowserRead r then
    some ⟨.allowed, "built-in private browser read (backend validates URLs)", []⟩
  else if opencliRead r then
    if r.mode.isWorkspace then
      some ⟨.allowed, "workspace read through the user's browser", []⟩
    else
      some ⟨.pending, "logged-in browser reads require approval outside workspace mode", []⟩
  else
    none

def inProcess (r : Request) : Bool :=
  !r.capabilities.contains "mutating-tool" &&
    (r.operation.startsWith "tool." ||
      r.operation == "context.read" || r.operation == "skill.read" ||
      r.operation == "memory" || r.operation == "delegate")

def mutatingOp (r : Request) : Bool :=
  r.operation == "file.write" || r.operation == "process.exec" ||
    r.operation == "network.fetch" || r.capabilities.contains "mutating-tool"

/-- The scoped-grant branch of `policy.decide`: live + scope + (exact digest for
mutating operations; exact operation/"workspace" capability otherwise, with
`session` accepted only as the exact live full-grant identity). -/
def scopedGrantAllows (r : Request) (g : Grant) : Bool :=
  usable g r && scopeAllows g r &&
    if mutatingOp r then
      g.grantDigest == r.digest
    else if g.capabilities.contains "session" then
      g.mode.isFull && g.grantDigest == "full-mode-session"
    else
      g.capabilities.contains r.operation || g.capabilities.contains "workspace"

theorem scopedGrantAllows_expand (r : Request) (g : Grant) :
    scopedGrantAllows r g =
      (usable g r && scopeAllows g r &&
        (if mutatingOp r then
          (g.grantDigest == r.digest)
        else if g.capabilities.contains "session" then
          (g.mode.isFull && g.grantDigest == "full-mode-session")
        else
          g.capabilities.contains r.operation || g.capabilities.contains "workspace")) := rfl

def routineFileOp (r : Request) : Bool :=
  (r.mode == .ask || r.mode.isWorkspace || r.mode == .sandbox) &&
    (r.operation == "file.read" || r.operation == "file.write") &&
    !r.targets.isEmpty && r.targets.all (fun t => inside r.workspaceRoot t)

def trustedProjectRead (r : Request) : Bool :=
  r.operation == "file.read" && !r.targets.isEmpty &&
    r.targets.all (fun t => inside r.workspaceRoot t)

def routineWebRead (r : Request) : Bool :=
  (r.mode == .ask || r.mode.isWorkspace || r.mode == .sandbox) &&
    r.operation == "network.fetch" && webReadTools.contains r.tool

def routineCommandAllowed (r : Request) : Bool :=
  (r.mode == .ask || r.mode.isWorkspace || r.mode == .sandbox) &&
    r.operation == "process.exec" && r.routineCommand

/-- Decision tail after the early branches: sensitive coverage, in-process,
sandbox backend, routine project operations, scoped grants, fallback review. -/
def decideTail (r : Request) (grants : List Grant) : Decision :=
  let sens := sensitiveCaps r
  if !sens.isEmpty then
    if coveredByGrants r grants sens then
      ⟨.allowed, "scoped grant covers sensitive", sens⟩
    else
      ⟨.pending, "sensitive capability requires explicit approval", sens⟩
  else if inProcess r then
    ⟨.allowed, "in-process operation", []⟩
  else if r.mode == .sandbox && r.operation == "process.exec" && r.backend != "sandbox" then
    ⟨.pending, "sandbox mode requires isolated backend", []⟩
  else if trustedProjectRead r then
    ⟨.allowed, "trusted project read", []⟩
  else if routineFileOp r then
    ⟨.allowed, "routine project file operation", []⟩
  else if routineWebRead r then
    ⟨.allowed, "built-in web read (backend validates URLs)", []⟩
  else if routineCommandAllowed r then
    ⟨.allowed, "routine trusted project command", []⟩
  else if grants.any (fun g => scopedGrantAllows r g) then
    ⟨.allowed, "matching scoped grant", []⟩
  else if r.operation == "file.write" || r.operation == "process.exec" ||
      (!r.targets.isEmpty && !r.targets.all (fun t => inside r.workspaceRoot t)) then
    ⟨.pending, "write/exec or out-of-scope access requires approval", []⟩
  else
    ⟨.pending, "action requires approval", []⟩

/-- Total policy decision mirroring `machina.permissions.policy.decide`. -/
def decide (r : Request) (grants : List Grant := []) : Decision :=
  match decideEarly r grants with
  | some d => d
  | none => decideTail r grants

-- ─── Universal properties ───────────────────────────────────────────────────

/-- Irreversible external sends always require a fresh human decision, even
with a full-mode session grant. -/
theorem confirm_send_pending (r : Request) (grants : List Grant)
    (h : confirmCondition r = true) : (decide r grants).verdict = .pending := by
  simp [decide, decideEarly, h]

theorem mcp_external_pending (r : Request) (grants : List Grant)
    (h : mcpExternalReview r = true) : (decide r grants).verdict = .pending := by
  unfold decide decideEarly
  by_cases hc : confirmCondition r = true
  · simp [hc]
  · simp [hc, h]

theorem mode_isFull_eq {m : Mode} (h : m.isFull = true) : m = .full := by
  cases m <;> simp [Mode.isFull] at h ⊢

/-- Full mode without a live, digest-bound session grant never auto-allows
(except the explicit resident-life private journal branch, excluded here). -/
theorem full_mode_no_grant_pending (r : Request) (grants : List Grant)
    (hMode : r.mode = .full)
    (hNoGrant : hasFullGrant r grants = false)
    (hNotMaki : makiLifePrivateWrite r = false) :
    (decide r grants).verdict = .pending := by
  unfold decide decideEarly
  simp only [hMode, hNoGrant, hNotMaki, Mode.isFull]
  by_cases h1 : confirmCondition r = true
  · simp [h1]
  · by_cases h2 : mcpExternalReview r = true
    · simp [h1, h2]
    · by_cases h3 : r.operation ∈ desktopOperations ∧ desktopReviewRequired r.desktopSetting r grants = true
      · simp [h1, h2, h3]
      · simp [h1, h2, h3]

/-- A full grant is usable, full-mode, session-scoped, and digest-bound. -/
theorem full_grant_member (r : Request) (grants : List Grant)
    (h : hasFullGrant r grants = true) :
    ∃ g ∈ grants, isFullGrant g r = true := by
  simpa [hasFullGrant, List.any_eq_true] using h

theorem full_grant_identity {r : Request} {g : Grant} (h : isFullGrant g r = true) :
    usable g r = true ∧ g.mode = .full ∧ g.capabilities.contains "session" = true ∧
      g.grantDigest = "full-mode-session" := by
  simp only [isFullGrant, Bool.and_eq_true] at h
  obtain ⟨⟨⟨hu, hm⟩, hc⟩, hd⟩ := h
  refine ⟨hu, mode_isFull_eq hm, ?_, by simpa using hd⟩
  simpa [List.contains_iff_mem] using hc

theorem full_grant_usable (r : Request) (g : Grant)
    (h : isFullGrant g r = true) : usable g r = true :=
  (full_grant_identity h).1

/-- Revocation fails closed. -/
theorem usable_revoked_false (r : Request) (g : Grant) (h : g.revoked = true) :
    usable g r = false := by
  simp [usable, h]

/-- A mismatched session binding fails closed. -/
theorem usable_session_mismatch_false (r : Request) (g : Grant) (s : String)
    (hBound : g.sessionId = some s) (hNe : s ≠ r.sessionId) :
    usable g r = false := by
  simp [usable, hBound, hNe]

/-- An expired grant fails closed. -/
theorem usable_expired_false (r : Request) (g : Grant) (h : g.expired = true) :
    usable g r = false := by
  simp [usable, h]

/-- Desktop review: unknown config values fail closed to requiring review. -/
theorem desktop_unknown_review (r : Request) (grants : List Grant) :
    desktopReviewRequired .unknown r grants = true := rfl

theorem desktop_always_review (r : Request) (grants : List Grant) :
    desktopReviewRequired .always r grants = true := rfl

theorem desktop_never_no_review (r : Request) (grants : List Grant) :
    desktopReviewRequired .never r grants = false := rfl

/-- `auto` desktop review is disabled only for a live full-mode session grant. -/
theorem desktop_auto_no_review_requires_full_grant (r : Request) (grants : List Grant)
    (h : desktopReviewRequired .auto r grants = false) :
    r.mode = .full ∧ hasFullGrant r grants = true := by
  simp [desktopReviewRequired] at h
  obtain ⟨hm, hg⟩ := h
  exact ⟨mode_isFull_eq hm, hg⟩

/-- Sensitive capabilities require exact coverage: an allowed sensitive decision
cannot occur unless every required sensitive capability is covered by a live,
exact digest-bound grant. -/
theorem sensitive_allowed_implies_covered (r : Request) (grants : List Grant)
    (hEarly : decideEarly r grants = none)
    (hNe : sensitiveCaps r ≠ [])
    (hAllowed : (decide r grants).verdict = .allowed) :
    coveredByGrants r grants (sensitiveCaps r) = true := by
  by_cases hc : coveredByGrants r grants (sensitiveCaps r) = true
  · exact hc
  · simp [decide, hEarly, decideTail, hNe, hc] at hAllowed

/-- A missing required sensitive capability leaves the action pending with the
sensitive labels attached for the approval card. -/
theorem sensitive_uncovered_pending (r : Request) (grants : List Grant)
    (hEarly : decideEarly r grants = none)
    (hNe : sensitiveCaps r ≠ [])
    (hUncovered : coveredByGrants r grants (sensitiveCaps r) = false) :
    (decide r grants).verdict = .pending ∧
      (decide r grants).sensitive = sensitiveCaps r := by
  simp [decide, hEarly, decideTail, hNe, hUncovered]

/-- Mutating scoped grants bind the exact action digest. -/
theorem scoped_grant_mutating_requires_digest (r : Request) (g : Grant)
    (hMut : mutatingOp r = true) (h : scopedGrantAllows r g = true) :
    usable g r = true ∧ scopeAllows g r = true ∧ g.grantDigest = r.digest := by
  simp [scopedGrantAllows, hMut] at h
  obtain ⟨⟨hu, hs⟩, hd⟩ := h
  exact ⟨hu, hs, by simpa using hd⟩

/-- `session` capability on a scoped grant is never a blanket pass: it must be
the exact live full-grant identity. -/
theorem scoped_grant_session_requires_full_identity (r : Request) (g : Grant)
    (hNotMut : mutatingOp r = false)
    (hSessionCap : g.capabilities.contains "session" = true)
    (h : scopedGrantAllows r g = true) :
    g.mode = .full ∧ g.grantDigest = "full-mode-session" := by
  have h1 := h
  rw [scopedGrantAllows_expand, hNotMut] at h1
  simp only [Bool.false_eq_true, ite_false] at h1
  rw [hSessionCap] at h1
  simp only [ite_true] at h1
  have hif : (g.mode.isFull && (g.grantDigest == "full-mode-session")) = true :=
    (Bool.and_eq_true_iff.mp h1).2
  exact ⟨mode_isFull_eq (Bool.and_eq_true_iff.mp hif).1, beq_iff_eq.mp (Bool.and_eq_true_iff.mp hif).2⟩

-- ─── Path scope concrete and universal checks ───────────────────────────────

theorem file_scope_exact (scope : List String) (targets : List (List String)) :
    fileScopeAllows scope targets = true ↔ ∀ t ∈ targets, t = scope := by
  simp [fileScopeAllows, List.all_eq_true]

/-- `report.txt` never covers `report.txt.backup` (sibling with shared prefix). -/
theorem file_scope_backup_not_covered :
    fileScopeAllows ["proj", "report.txt"] [["proj", "report.txt", "backup"]] = false := by
  decide

theorem file_scope_self_covered :
    fileScopeAllows ["proj", "report.txt"] [["proj", "report.txt"]] = true := by
  decide

/-- `project` directory scope never covers `project-other` or a sibling component. -/
theorem dir_scope_sibling_not_covered :
    dirScopeAllows ["proj"] [["proj-other", "x"]] = false := by
  decide

theorem dir_scope_parent_prefix_not_covered :
    dirScopeAllows ["proj", "sub"] [["proj", "subway", "x"]] = false := by
  decide

theorem dir_scope_descendant_covered :
    dirScopeAllows ["proj"] [["proj", "src", "a.py"]] = true := by
  decide

theorem dir_scope_root_itself_covered :
    dirScopeAllows ["proj"] [["proj"]] = true := by
  decide

theorem dir_scope_all_impl (scope : List String) (targets : List (List String)) :
    dirScopeAllows scope targets = true ↔ ∀ t ∈ targets, inside scope t = true := by
  simp [dirScopeAllows, List.all_eq_true]

theorem inside_trans {a b c : List String} (hab : inside a b = true) (hbc : inside b c = true) :
    inside a c = true := listPrefix_trans hab hbc

private def encodeField (s : List Char) : Nat × List Char := (s.length, s)

private theorem encodeField_injective : Function.Injective encodeField := by
  intro a b h
  exact congrArg Prod.snd h

/-- Length-prefixed framing (the design of `_digest_of` / `_canonical_list`) is
injective on modeled fields, so distinct field lists cannot collide by
separator ambiguity (e.g. `["echo", "a|b"]` vs `["echo", "a", "b"]`). -/
theorem lengthPrefixed_injective :
    Function.Injective
      (fun parts : List (List Char) => parts.map encodeField) := by
  intro xs ys h
  induction xs generalizing ys with
  | nil =>
      cases ys <;> simp_all
  | cons x xs ih =>
      cases ys with
      | nil => simp_all
      | cons y ys =>
          simp only [List.map_cons, List.cons.injEq] at h
          have hx : x = y := encodeField_injective h.1
          have hxs : xs = ys := ih h.2
          rw [hx, hxs]

private theorem boundary_encoding_distinct :
    ([[ 'e', 'c', 'h', 'o' ], [ 'a', '|', 'b' ]] : List (List Char)).map encodeField ≠
      ([[ 'e', 'c', 'h', 'o' ], [ 'a' ], [ 'b' ]] : List (List Char)).map encodeField := by
  decide

-- ─── Concrete executable unit checks (mirroring real fixtures) ──────────────

private def readReq : Request :=
  { operation := "file.read", tool := "read_file", workspaceRoot := ["ws"], targets := [["ws", "a.py"]],
    sessionId := "s1", agentId := "harness", digest := "d-read" }

private def fullGrant : Grant :=
  { mode := .full, capabilities := ["session"], grantDigest := "full-mode-session", sessionId := some "s1" }

private def confirmReq : Request :=
  { readReq with operation := "tool.apple_mail_send", tool := "apple_mail_send", mode := .full }

private def outsideWriteReq : Request :=
  { readReq with operation := "file.write", targets := [["outside.txt"]] }

private def insideWriteReq : Request :=
  { readReq with operation := "file.write", targets := [["ws", "src", "a.py"]] }

private def sensitiveReq : Request :=
  { readReq with operation := "file.read", targets := [["ws", ".env"]], digest := "d-env", derivedSensitive := ["credential_access"] }

private def sensitiveGrant : Grant :=
  { mode := .ask, capabilities := ["file.read", "credential_access"], grantDigest := "d-env", sessionId := some "s1" }

private def fullReq : Request := { readReq with mode := .full }

private def fullExecReq : Request := { readReq with mode := .full, operation := "process.exec", backend := "host" }

private def desktopAutoReq : Request := { readReq with mode := .full }

#guard decide readReq [] == { verdict := .allowed, reason := "trusted project read", sensitive := [] }
#guard decide fullReq [] == { verdict := .pending, reason := "full mode requires explicit session activation (/mode full)", sensitive := [] }
#guard decide fullReq [fullGrant] == { verdict := .allowed, reason := "full-mode session grant", sensitive := [] }
#guard (decide confirmReq [fullGrant]).verdict == .pending
#guard (decide outsideWriteReq []).verdict == .pending
#guard (decide insideWriteReq []).verdict == .allowed
#guard (decide sensitiveReq []).verdict == .pending
#guard (decide sensitiveReq [sensitiveGrant]).verdict == .allowed
#guard desktopReviewRequired .unknown readReq [] == true
#guard desktopReviewRequired .auto desktopAutoReq [fullGrant] == false
#guard (decide fullExecReq [fullGrant]).verdict == .allowed

end MachinaVerification.Policy
