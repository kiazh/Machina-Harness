import MachinaVerification.Basic

/-!
# External harness interop deterministic kernels

Pure models of:
- `interop.py`: platform descriptors/scopes, literal prompt-passing mechanism,
  bounded diagnostics, presence/absence verification truth tables, suggested-
  model retry guards, run-list constants.
- `core/harness_inventory.py`: parse-line/line-length caps and constants.
- `core/harness_jobs.py`: job/stdout/stderr limits and question/transient-hint
  vocabulary constants.
- `core/harness_team.py`: team member cap clamp and timeout limits.
- `core/harness_communications.py`: event/byte/payload caps, bounded middle
  truncation, safe-value depth/count limits, sensitive-key vocabulary.

External CLI execution/auth files, subprocess supervision/cancellation, regex
parsing/ANSI stripping/redaction engines, HTTP proxy calls, SQLite persistence,
and meta-harness vector/route scoring are unmodeled; conformance fixtures +
repository tests cover them.
-/

namespace MachinaVerification.Interop

-- ─── Platform descriptors / scopes (`interop.py`) ───────────────────────────

def platformScopesModel (key : String) : List String :=
  match key with
  | "opencode" => ["project", "global"]
  | "codex" => ["global"]
  | "hermes" => ["global"]
  | "claude" => ["project", "global"]
  | _ => []

theorem platformScopesModel_values :
    platformScopesModel "opencode" = ["project", "global"] ∧
      platformScopesModel "codex" = ["global"] ∧
      platformScopesModel "hermes" = ["global"] ∧
      platformScopesModel "claude" = ["project", "global"] ∧
      platformScopesModel "unknown" = [] := by decide

def removeSupportedModel (key : String) : Bool :=
  key == "codex" || key == "hermes" || key == "claude"

theorem removeSupportedModel_values :
    removeSupportedModel "opencode" = false ∧
      removeSupportedModel "codex" = true ∧
      removeSupportedModel "hermes" = true ∧
      removeSupportedModel "claude" = true := by decide

def effectiveScopeModel (supported : List String) (requested : String) : Option String :=
  if requested != "project" && requested != "global" then none
  else if supported.contains requested then some requested
  else if supported.contains "global" then some "global"
  else some requested

theorem effectiveScopeModel_supported (supported : List String) (requested : String)
    (hreq : requested = "project" ∨ requested = "global")
    (h : supported.contains requested = true) :
    effectiveScopeModel supported requested = some requested := by
  unfold effectiveScopeModel
  have hbad : (requested != "project" && requested != "global") = false := by
    rcases hreq with rfl | rfl <;> decide
  rw [ite_eq_right (by simpa using hbad)]
  rw [ite_eq_left h]

theorem effectiveScopeModel_project_supported :
    effectiveScopeModel (platformScopesModel "opencode") "project" = some "project" := by
  unfold effectiveScopeModel platformScopesModel
  decide

theorem effectiveScopeModel_codex_project_clamps_global :
    effectiveScopeModel (platformScopesModel "codex") "project" = some "global" := by
  unfold effectiveScopeModel platformScopesModel
  decide

theorem effectiveScopeModel_invalid_scope (supported : List String) (requested : String)
    (h : requested ≠ "project" ∧ requested ≠ "global") :
    effectiveScopeModel supported requested = none := by
  unfold effectiveScopeModel
  have hbad : (requested != "project" && requested != "global") = true := by
    simp [bne_iff_ne, h.1, h.2]
  rw [ite_eq_left hbad]

-- ─── Literal prompt mechanism (`interop.py:_literal_prompt_invocation`) ────

inductive PromptMechanism where
  | dashDash
  | stdinDash
  | queryFileStdin
  deriving DecidableEq, Repr

def promptMechanismModel (key : String) : Option PromptMechanism :=
  match key with
  | "opencode" => some .dashDash
  | "codex" => some .stdinDash
  | "hermes" => some .queryFileStdin
  | "claude" => some .dashDash
  | _ => none

theorem promptMechanismModel_supported (key : String)
    (h : key = "opencode" ∨ key = "codex" ∨ key = "hermes" ∨ key = "claude") :
    promptMechanismModel key ≠ none := by
  rcases h with rfl | rfl | rfl | rfl <;> decide

theorem promptMechanismModel_unknown (key : String)
    (h1 : key ≠ "opencode") (h2 : key ≠ "codex") (h3 : key ≠ "hermes")
    (h4 : key ≠ "claude") :
    promptMechanismModel key = none := by
  unfold promptMechanismModel
  split
  · contradiction
  · contradiction
  · contradiction
  · contradiction
  · rfl

def promptUsesStdinModel (m : PromptMechanism) : Bool :=
  match m with
  | .dashDash => false
  | .stdinDash => true
  | .queryFileStdin => true

theorem promptUsesStdinModel_values :
    promptUsesStdinModel .dashDash = false ∧
      promptUsesStdinModel .stdinDash = true ∧
      promptUsesStdinModel .queryFileStdin = true := by decide

-- ─── Claude Code interop (`interop.py` claude platform) ──────────────────────

/-- Claude Code `mcp add --scope` flag mapping (global -> user). -/
def claudeScopeFlagModel (scope : String) : Option String :=
  match scope with
  | "project" => some "project"
  | "global" => some "user"
  | _ => none

theorem claudeScopeFlagModel_values :
    claudeScopeFlagModel "project" = some "project" ∧
      claudeScopeFlagModel "global" = some "user" ∧
      claudeScopeFlagModel "bogus" = none := by decide

/-- Auth-required status reported from the CLI probe + MCP list health. -/
def claudeAuthRequiredModel (loggedIn : Option Bool) (mcpNeedsAuth : Bool) : Option Bool :=
  match loggedIn with
  | some false => some true
  | some true => if mcpNeedsAuth then some true else some false
  | none => if mcpNeedsAuth then some true else none

theorem claudeAuthRequiredModel_values :
    claudeAuthRequiredModel (some false) false = some true ∧
      claudeAuthRequiredModel (some false) true = some true ∧
      claudeAuthRequiredModel (some true) false = some false ∧
      claudeAuthRequiredModel (some true) true = some true ∧
      claudeAuthRequiredModel none false = none ∧
      claudeAuthRequiredModel none true = some true := by decide

theorem claudeAuthRequiredModel_logged_out (mcpNeedsAuth : Bool) :
    claudeAuthRequiredModel (some false) mcpNeedsAuth = some true := by
  cases mcpNeedsAuth <;> rfl

inductive ClaudeOutcomeModel where
  | ok
  | authRequired
  | failed
  | rawPassThrough
  deriving DecidableEq, Repr

/-- Print-mode JSON outcome classification (ok/auth-required/failed/raw). -/
def claudeOutcomeModel (parsed returncodeZero payloadIsError authText : Bool) :
    ClaudeOutcomeModel :=
  if !parsed then
    if returncodeZero then .rawPassThrough else .failed
  else if returncodeZero && !payloadIsError then .ok
  else if authText then .authRequired
  else .failed

theorem claudeOutcomeModel_ok_iff (parsed returncodeZero payloadIsError authText : Bool) :
    claudeOutcomeModel parsed returncodeZero payloadIsError authText = .ok ↔
      parsed = true ∧ returncodeZero = true ∧ payloadIsError = false := by
  unfold claudeOutcomeModel
  cases parsed <;> cases returncodeZero <;> cases payloadIsError <;> cases authText <;> decide

theorem claudeOutcomeModel_auth_required_implies (parsed returncodeZero payloadIsError authText : Bool)
    (h : claudeOutcomeModel parsed returncodeZero payloadIsError authText = .authRequired) :
    parsed = true ∧ authText = true ∧
      (returncodeZero = false ∨ payloadIsError = true) := by
  unfold claudeOutcomeModel at h
  cases parsed <;> cases returncodeZero <;> cases payloadIsError <;> cases authText <;>
    simp_all

-- ─── Bounded diagnostics (`interop.py:_bounded`) ────────────────────────────

def interopBoundedModel {α : Type} (limit : Nat) (marker items : List α) : List α :=
  if limit = 0 then []
  else if items.length ≤ limit then items
  else if limit ≤ marker.length then marker.take limit
  else items.take (limit - marker.length) ++ marker

theorem interopBoundedModel_length_le {α : Type} (limit : Nat) (marker items : List α) :
    (interopBoundedModel limit marker items).length ≤ limit := by
  unfold interopBoundedModel
  split
  · simp
  · rename_i h0
    split
    · assumption
    · split
      · rename_i hle
        simp only [List.length_take]
        exact Nat.min_le_left _ _
      · rename_i hgt
        rw [List.length_append, List.length_take]
        have hle : marker.length ≤ limit := by omega
        have hmin := Nat.min_le_left (limit - marker.length) items.length
        omega

theorem interopBoundedModel_short {α : Type} (limit : Nat) (marker items : List α)
    (hpos : limit ≠ 0) (h : items.length ≤ limit) :
    interopBoundedModel limit marker items = items := by
  unfold interopBoundedModel
  rw [ite_eq_right (by simpa using hpos)]
  rw [ite_eq_left (by simpa using h)]

theorem interopBoundedModel_zero {α : Type} (marker items : List α) :
    interopBoundedModel 0 marker items = [] := rfl

-- ─── Verification presence/absence truth tables ─────────────────────────────

def verifyPresenceModel (ran found hasPath registered : Bool) : Bool :=
  (ran && found) || (hasPath && registered)

theorem verifyPresenceModel_ok_iff (ran found hasPath registered : Bool) :
    verifyPresenceModel ran found hasPath registered = true ↔
      (ran = true ∧ found = true) ∨ (hasPath = true ∧ registered = true) := by
  unfold verifyPresenceModel
  simp [Bool.or_eq_true, Bool.and_eq_true]

def verifyAbsenceModel (ran found hasPath registered : Bool) : Bool :=
  if ran && found then false
  else if hasPath && registered then false
  else ran || hasPath

theorem verifyAbsenceModel_ok_implies (ran found hasPath registered : Bool)
    (h : verifyAbsenceModel ran found hasPath registered = true) :
    ¬ (ran = true ∧ found = true) ∧ ¬ (hasPath = true ∧ registered = true) ∧
      (ran = true ∨ hasPath = true) := by
  unfold verifyAbsenceModel at h
  by_cases h1 : (ran && found) = true
  · rw [ite_eq_left (by simpa using h1)] at h; simp at h
  · rw [ite_eq_right (by simpa using h1)] at h
    by_cases h2 : (hasPath && registered) = true
    · rw [ite_eq_left (by simpa using h2)] at h; simp at h
    · rw [ite_eq_right (by simpa using h2)] at h
      simp only [Bool.or_eq_true] at h ⊢
      refine ⟨?_, ?_, h⟩
      · intro hc; exact h1 (by simp [hc.1, hc.2])
      · intro hc; exact h2 (by simp [hc.1, hc.2])

-- ─── Suggested retry model guard / credit hints ─────────────────────────────

def retryModelAllowedModel (isHermes nonEmpty noLeadingDash familyOk noFlag : Bool) : Bool :=
  isHermes && nonEmpty && !noLeadingDash && familyOk && noFlag

theorem retryModelAllowedModel_iff (a b c d e : Bool) :
    retryModelAllowedModel a b c d e = true ↔
      a = true ∧ b = true ∧ c = false ∧ d = true ∧ e = true := by
  unfold retryModelAllowedModel
  simp [Bool.and_eq_true, and_assoc]

-- ─── Harness inventory/jobs/team/communications bounds ──────────────────────

def parseLinesCapModel {α : Type} (items : List α) : List α := items.take 200

theorem parseLinesCapModel_length_le {α : Type} (items : List α) :
    (parseLinesCapModel items).length ≤ 200 := by
  unfold parseLinesCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem parseLinesCapModel_le_input {α : Type} (items : List α) :
    (parseLinesCapModel items).length ≤ items.length := by
  unfold parseLinesCapModel
  simp only [List.length_take]
  exact Nat.min_le_right _ _

def lineTruncateModel {α : Type} (line : List α) : List α := line.take 300

theorem lineTruncateModel_length_le {α : Type} (line : List α) :
    (lineTruncateModel line).length ≤ 300 := by
  unfold lineTruncateModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def teamMemberCapModel (requested : Nat) : Nat := max 1 (min requested 8)

theorem teamMemberCapModel_bounds (requested : Nat) :
    1 ≤ teamMemberCapModel requested ∧ teamMemberCapModel requested ≤ 8 := by
  unfold teamMemberCapModel
  constructor <;> omega

theorem teamMemberCapModel_zero : teamMemberCapModel 0 = 1 := by decide
theorem teamMemberCapModel_high : teamMemberCapModel 100 = 8 := by decide

def teamTimeoutCapModel (timeoutSeconds : Nat) : Nat := min timeoutSeconds 1800

theorem teamTimeoutCapModel_le (timeoutSeconds : Nat) :
    teamTimeoutCapModel timeoutSeconds ≤ 1800 := by
  unfold teamTimeoutCapModel
  exact Nat.min_le_right _ _

def commBoundedModel {α : Type} (limit : Nat) (marker items : List α) : List α :=
  if items.length ≤ limit then items
  else
    let remaining := if limit ≤ marker.length then 0 else limit - marker.length
    let headLen := (remaining * 2) / 3
    let tailLen := remaining - headLen
    let head := items.take headLen
    let tail := (items.reverse.take tailLen).reverse
    head ++ marker ++ tail

theorem commBoundedModel_length_le_max {α : Type} (limit : Nat) (marker items : List α) :
    (commBoundedModel limit marker items).length ≤ max limit marker.length := by
  unfold commBoundedModel
  by_cases h : items.length ≤ limit
  · rw [ite_eq_left (by simpa using h)]
    exact Nat.le_trans h (Nat.le_max_left limit marker.length)
  · rw [ite_eq_right (by simpa using h)]
    simp only [List.length_append, List.length_take, List.length_reverse]
    by_cases h2 : limit ≤ marker.length
    · simp only [ite_eq_left h2]
      simp
      have hm : marker.length ≤ max limit marker.length := Nat.le_max_right limit marker.length
      omega
    · simp only [ite_eq_right h2]
      have hlt : marker.length ≤ limit := by omega
      have hmm : max limit marker.length = limit := by omega
      rw [hmm]
      have h1 : min ((limit - marker.length) * 2 / 3) items.length ≤
          (limit - marker.length) * 2 / 3 := Nat.min_le_left _ _
      have h2' : min (limit - marker.length - (limit - marker.length) * 2 / 3)
          items.reverse.length ≤
          limit - marker.length - (limit - marker.length) * 2 / 3 := Nat.min_le_left _ _
      have hdiv : (limit - marker.length) * 2 / 3 ≤
          (limit - marker.length) * 2 / 3 := Nat.le_refl _
      omega

def commSafeDepthModel (depth : Nat) : Bool := depth ≤ 8
def commDictCapModel {α : Type} (items : List α) : List α := items.take 60
def commListCapModel {α : Type} (items : List α) : List α := items.take 30

theorem commSafeDepthModel_props (depth : Nat) (h : commSafeDepthModel depth = true) :
    depth ≤ 8 := by
  unfold commSafeDepthModel at h
  exact of_decide_eq_true h

theorem commDictCapModel_length_le {α : Type} (items : List α) :
    (commDictCapModel items).length ≤ 60 := by
  unfold commDictCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem commListCapModel_length_le {α : Type} (items : List α) :
    (commListCapModel items).length ≤ 30 := by
  unfold commListCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def INTEROP_VERSION_TIMEOUT : Nat := 10
def INTEROP_LIST_TIMEOUT : Nat := 20
def INTEROP_ACTION_TIMEOUT : Nat := 30
def INTEROP_RUNNING_TIMEOUT : Nat := 5
def INTEROP_MAX_OUTPUT_CHARS : Nat := 32000
def INTEROP_MAX_STDERR_CHARS : Nat := 8000
def INTEROP_MAX_VERSION_CHARS : Nat := 200
def INTEROP_MAX_DETAIL_CHARS : Nat := 500
def HARNESS_MAX_JOBS : Nat := 64
def HARNESS_MAX_RUNNING_PER_SESSION : Nat := 8
def HARNESS_MAX_STDOUT_CHARS : Nat := 16000
def HARNESS_MAX_STDERR_CHARS : Nat := 8000
def HARNESS_DEFAULT_MAX_MEMBERS : Nat := 4
def HARNESS_MAX_MEMBERS : Nat := 8
def HARNESS_DEFAULT_MEMBER_TIMEOUT : Nat := 300
def HARNESS_MAX_MEMBER_TIMEOUT : Nat := 1800
def HARNESS_CACHE_TTL : Nat := 600
def HARNESS_MAX_LINES : Nat := 200
def HARNESS_MAX_TEXT : Nat := 4000
def COMM_MAX_EVENTS : Nat := 1000
def COMM_MAX_BYTES : Nat := 4 * 1024 * 1024
def COMM_PAYLOAD_MAX_CHARS : Nat := 12000
def COMM_SAFE_DEPTH : Nat := 8
def COMM_DICT_ITEMS : Nat := 60
def COMM_LIST_ITEMS : Nat := 30
def COMM_KEY_CHARS : Nat := 120

theorem interop_constants :
    INTEROP_VERSION_TIMEOUT = 10 ∧ INTEROP_LIST_TIMEOUT = 20 ∧
      INTEROP_ACTION_TIMEOUT = 30 ∧ INTEROP_RUNNING_TIMEOUT = 5 ∧
      INTEROP_MAX_OUTPUT_CHARS = 32000 ∧ INTEROP_MAX_STDERR_CHARS = 8000 ∧
      INTEROP_MAX_VERSION_CHARS = 200 ∧ INTEROP_MAX_DETAIL_CHARS = 500 ∧
      HARNESS_MAX_JOBS = 64 ∧ HARNESS_MAX_RUNNING_PER_SESSION = 8 ∧
      HARNESS_MAX_STDOUT_CHARS = 16000 ∧ HARNESS_MAX_STDERR_CHARS = 8000 ∧
      HARNESS_DEFAULT_MAX_MEMBERS = 4 ∧ HARNESS_MAX_MEMBERS = 8 ∧
      HARNESS_DEFAULT_MEMBER_TIMEOUT = 300 ∧ HARNESS_MAX_MEMBER_TIMEOUT = 1800 ∧
      HARNESS_CACHE_TTL = 600 ∧ HARNESS_MAX_LINES = 200 ∧ HARNESS_MAX_TEXT = 4000 ∧
      COMM_MAX_EVENTS = 1000 ∧ COMM_MAX_BYTES = 4194304 ∧
      COMM_PAYLOAD_MAX_CHARS = 12000 ∧ COMM_SAFE_DEPTH = 8 ∧
      COMM_DICT_ITEMS = 60 ∧ COMM_LIST_ITEMS = 30 ∧ COMM_KEY_CHARS = 120 := by decide

#guard effectiveScopeModel (platformScopesModel "opencode") "project" == some "project"
#guard effectiveScopeModel (platformScopesModel "codex") "project" == some "global"
#guard effectiveScopeModel (platformScopesModel "codex") "bogus" == none
#guard promptMechanismModel "opencode" == some .dashDash
#guard promptMechanismModel "codex" == some .stdinDash
#guard promptMechanismModel "hermes" == some .queryFileStdin
#guard promptMechanismModel "claude" == some .dashDash
#guard promptMechanismModel "bogus" == none
#guard claudeScopeFlagModel "project" == some "project"
#guard claudeScopeFlagModel "global" == some "user"
#guard claudeScopeFlagModel "bogus" == none
#guard claudeAuthRequiredModel (some false) false == some true
#guard claudeAuthRequiredModel (some true) false == some false
#guard claudeOutcomeModel true true false false == .ok
#guard claudeOutcomeModel true false true true == .authRequired
#guard interopBoundedModel 5 [0, 0] [1, 2, 3, 4, 5, 6, 7] == [1, 2, 3, 0, 0]
#guard interopBoundedModel 0 [0] [1] == []
#guard verifyPresenceModel true false true true == true
#guard verifyAbsenceModel true false true false == true
#guard verifyAbsenceModel true true true false == false
#guard retryModelAllowedModel true true false true true == true
#guard teamMemberCapModel 0 == 1
#guard teamMemberCapModel 100 == 8
#guard (commBoundedModel 10 [0, 0, 0] [1, 2, 3, 4, 5]).length <= 10
#guard commSafeDepthModel 8 == true
#guard commSafeDepthModel 9 == false

end MachinaVerification.Interop
