import MachinaVerification.Basic

/-!
# Jobs, cron, scripts, shell-job, and background-task kernels

Pure models of:
- `core/cron.py`: field part validation/expansion preconditions, DOM/DOW
  OR-vs-AND matching semantics, search-window constant.
- `core/job_scripts.py`: script extension allow-list, path-part safety,
  output/timeout bounds.
- `core/shell_jobs.py`: foreground timeout defaulting, output-cap minimum,
  admission cap (16 running/starting), update announcement/retention cap.
- `core/background_tasks.py`: bounded join constants.
- `gateway/features/jobs.py`: job kind/script-path/interval/prompt validation
  and session-ownership guard.

DB job_store persistence, subprocess execution, asyncio cancellation/waits,
filesystem symlink checks, and gateway transport are unmodeled; conformance
fixtures + repository tests cover them.
-/

namespace MachinaVerification.Jobs

-- ─── Cron (`core/cron.py`) ──────────────────────────────────────────────────

def expandCronPartModel (start endV step minV maxV : Nat) : Option (List Nat) :=
  if start < minV || endV > maxV || start > endV || step = 0 then none
  else some ((List.range (((endV - start) / step) + 1)).map (fun k => start + k * step))

theorem expandCronPartModel_some_valid (start endV step minV maxV : Nat) (vals : List Nat)
    (h : expandCronPartModel start endV step minV maxV = some vals) :
    minV ≤ start ∧ endV ≤ maxV ∧ start ≤ endV ∧ 0 < step := by
  unfold expandCronPartModel at h
  by_cases hbad : (start < minV || endV > maxV || start > endV || step = 0) = true
  · rw [ite_eq_left hbad] at h; simp at h
  · rw [ite_eq_right hbad] at h
    simp only [Bool.or_eq_true, decide_eq_true_eq, not_or] at hbad
    rcases hbad with ⟨⟨⟨h1, h2⟩, h3⟩, h4⟩
    omega

theorem expandCronPartModel_none_of_bad (start endV step minV maxV : Nat)
    (h : start < minV ∨ endV > maxV ∨ start > endV ∨ step = 0) :
    expandCronPartModel start endV step minV maxV = none := by
  unfold expandCronPartModel
  have hbad : (start < minV || endV > maxV || start > endV || step = 0) = true := by
    rcases h with h1 | h2 | h3 | h4
    · simp [h1]
    · simp [h2]
    · simp [h3]
    · simp [h4]
  simp [hbad]

def cronDateMatchesModel (domStar dowStar domMatch dowMatch : Bool) : Bool :=
  if !domStar && !dowStar then domMatch || dowMatch else domMatch && dowMatch

theorem cronDateMatches_both_restricted (domMatch dowMatch : Bool) :
    cronDateMatchesModel false false domMatch dowMatch = (domMatch || dowMatch) := rfl

theorem cronDateMatches_star_and (domStar dowStar domMatch dowMatch : Bool)
    (h : domStar = true ∨ dowStar = true) :
    cronDateMatchesModel domStar dowStar domMatch dowMatch = (domMatch && dowMatch) := by
  unfold cronDateMatchesModel
  rcases h with rfl | rfl <;> simp

theorem cronDateMatches_both_star :
    cronDateMatchesModel true true true true = true ∧
      cronDateMatchesModel true true false true = false := by decide

def CRON_MAX_SEARCH_DAYS : Nat := 8 * 366 + 1

theorem cron_search_bound_value : CRON_MAX_SEARCH_DAYS = 2929 := rfl

-- ─── Job scripts (`core/job_scripts.py`) ────────────────────────────────────

def SCRIPT_TIMEOUT_SECONDS : Nat := 30
def MAX_SCRIPT_OUTPUT_BYTES : Nat := 65536
def SCRIPT_ENTRY_MAX_BYTES : Nat := 200000
def SCRIPT_DEPS_MAX_BYTES : Nat := 2000000
def SCRIPT_POLICY_MAX_BYTES : Nat := 65536

theorem job_script_constants :
    SCRIPT_TIMEOUT_SECONDS = 30 ∧ MAX_SCRIPT_OUTPUT_BYTES = 65536 ∧
      SCRIPT_ENTRY_MAX_BYTES = 200000 ∧ SCRIPT_DEPS_MAX_BYTES = 2000000 ∧
      SCRIPT_POLICY_MAX_BYTES = 65536 := by decide

def scriptExtensionAllowedModel (ext : String) : Bool :=
  ext == ".py" || ext == ".sh" || ext == ".bash"

theorem scriptExtension_rejects_exe (ext : String)
    (h1 : ext ≠ ".py") (h2 : ext ≠ ".sh") (h3 : ext ≠ ".bash") :
    scriptExtensionAllowedModel ext = false := by
  unfold scriptExtensionAllowedModel
  have e1 : (ext == ".py") = false := by simp [h1]
  have e2 : (ext == ".sh") = false := by simp [h2]
  have e3 : (ext == ".bash") = false := by simp [h3]
  simp [e1, e2, e3]

def pathPartSafeModel (part : String) : Bool :=
  part != "" && part != "." && part != ".." && !part.startsWith "."

theorem pathPartSafeModel_props (part : String) (h : pathPartSafeModel part = true) :
    part ≠ "" ∧ part ≠ "." ∧ part ≠ ".." ∧ part.startsWith "." = false := by
  unfold pathPartSafeModel at h
  simp only [Bool.and_eq_true_iff, bne_iff_ne, Bool.not_eq_true'] at h
  exact ⟨h.1.1.1, h.1.1.2, h.1.2, h.2⟩

def scriptPathPartsSafeModel (isAbsolute : Bool) (parts : List String) : Bool :=
  !isAbsolute && parts.all pathPartSafeModel

theorem scriptPathPartsSafeModel_props (isAbsolute : Bool) (parts : List String)
    (h : scriptPathPartsSafeModel isAbsolute parts = true) :
    isAbsolute = false ∧ ∀ p ∈ parts, pathPartSafeModel p = true := by
  unfold scriptPathPartsSafeModel at h
  simp only [Bool.and_eq_true_iff, Bool.not_eq_true', List.all_eq_true] at h
  exact h

-- ─── Shell jobs / background tasks (`core/shell_jobs.py`, `background_tasks.py`)

def MAX_TAIL : Nat := 64000
def DEFAULT_FOREGROUND_TIMEOUT : Nat := 300
def TURN_JOIN_TIMEOUT_SECONDS : Nat := 30

theorem shell_job_constants :
    MAX_TAIL = 64000 ∧ DEFAULT_FOREGROUND_TIMEOUT = 300 ∧
      TURN_JOIN_TIMEOUT_SECONDS = 30 := by decide

def effectiveForegroundTimeoutModel (timeout : Option Nat) : Nat :=
  match timeout with
  | none => DEFAULT_FOREGROUND_TIMEOUT
  | some 0 => DEFAULT_FOREGROUND_TIMEOUT
  | some value => value

theorem effectiveForegroundTimeoutModel_positive (timeout : Option Nat) :
    0 < effectiveForegroundTimeoutModel timeout := by
  unfold effectiveForegroundTimeoutModel
  cases timeout with
  | none => decide
  | some value =>
      cases value with
      | zero => decide
      | succ n => simp

def outputCapModel (requested : Nat) : Nat := max MAX_TAIL requested

theorem outputCapModel_ge_max (requested : Nat) : MAX_TAIL ≤ outputCapModel requested := by
  unfold outputCapModel; omega

def canAdmitJobModel (starting activeJobs : Nat) : Bool :=
  starting + activeJobs < 16

theorem canAdmitJobModel_false_at_cap (starting activeJobs : Nat)
    (h : starting + activeJobs ≥ 16) : canAdmitJobModel starting activeJobs = false := by
  unfold canAdmitJobModel
  have hn : ¬ starting + activeJobs < 16 := by omega
  simp [hn]

def shouldAnnounceModel (foreground terminal alreadyAnnounced : Bool) : Bool :=
  !foreground && terminal && !alreadyAnnounced

theorem shouldAnnounceModel_props (foreground terminal alreadyAnnounced : Bool)
    (h : shouldAnnounceModel foreground terminal alreadyAnnounced = true) :
    foreground = false ∧ terminal = true ∧ alreadyAnnounced = false := by
  unfold shouldAnnounceModel at h
  simp only [Bool.and_eq_true_iff, Bool.not_eq_true'] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

def trimUpdates128 (updates : List Nat) : List Nat :=
  (updates.reverse.take 128).reverse

theorem trimUpdates128_length_le (updates : List Nat) : (trimUpdates128 updates).length ≤ 128 := by
  unfold trimUpdates128
  simp only [List.length_reverse, List.length_take]
  exact Nat.min_le_left _ _

theorem trimUpdates128_preserves_short (updates : List Nat) (h : updates.length ≤ 128) :
    trimUpdates128 updates = updates := by
  unfold trimUpdates128
  have htake : updates.reverse.take 128 = updates.reverse := by
    rw [List.take_of_length_le]
    simp [h]
  rw [htake, List.reverse_reverse]

-- ─── Gateway jobs validation (`gateway/features/jobs.py`) ───────────────────

def jobKindValidModel (kind : String) : Bool :=
  kind == "heartbeat" || kind == "interval" || kind == "cron"

theorem jobKindValid_rejects_other (kind : String) (h1 : kind ≠ "heartbeat")
    (h2 : kind ≠ "interval") (h3 : kind ≠ "cron") :
    jobKindValidModel kind = false := by
  unfold jobKindValidModel
  have e1 : (kind == "heartbeat") = false := by simp [h1]
  have e2 : (kind == "interval") = false := by simp [h2]
  have e3 : (kind == "cron") = false := by simp [h3]
  simp [e1, e2, e3]

def scriptPathAllowedModel (noAgent hasScriptPath : Bool) : Bool :=
  !(!noAgent && hasScriptPath)

theorem scriptPathAllowedModel_props (noAgent hasScriptPath : Bool)
    (h : scriptPathAllowedModel noAgent hasScriptPath = true) :
    hasScriptPath = true → noAgent = true := by
  unfold scriptPathAllowedModel at h
  intro hs
  by_cases hna : noAgent = true
  · exact hna
  · have hnf : noAgent = false := by cases noAgent <;> simp_all
    simp [hnf, hs] at h

def intervalSecondsValidModel (seconds : Nat) : Bool :=
  decide (10 ≤ seconds) && decide (seconds ≤ 86400)

theorem intervalSecondsValidModel_props (seconds : Nat)
    (h : intervalSecondsValidModel seconds = true) :
    10 ≤ seconds ∧ seconds ≤ 86400 := by
  unfold intervalSecondsValidModel at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact h

theorem intervalSeconds_default_valid : intervalSecondsValidModel 300 = true := by decide

def promptRequiredModel (kind : String) (noAgent : Bool) : Bool :=
  kind == "interval" && !noAgent

theorem promptRequiredModel_non_interval (kind : String) (noAgent : Bool)
    (h : kind ≠ "interval") : promptRequiredModel kind noAgent = false := by
  unfold promptRequiredModel
  have hb : (kind == "interval") = false := by simp [h]
  simp [hb]

def jobOwnershipAllowedModel (hasSession : Bool) (found owned : Bool) : Bool :=
  if hasSession then found && owned else true

theorem jobOwnershipAllowedModel_scoped (found owned : Bool)
    (h : jobOwnershipAllowedModel true found owned = true) : found = true ∧ owned = true := by
  unfold jobOwnershipAllowedModel at h
  simp only [ite_true, Bool.and_eq_true_iff] at h
  exact h

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard expandCronPartModel 0 59 15 0 59 == some [0, 15, 30, 45]
#guard expandCronPartModel 0 60 15 0 59 == none
#guard expandCronPartModel 10 5 1 0 59 == none
#guard expandCronPartModel 0 59 0 0 59 == none
#guard cronDateMatchesModel false false true false == true
#guard cronDateMatchesModel true false false false == false
#guard cronDateMatchesModel false true false false == false
#guard scriptExtensionAllowedModel ".py" == true
#guard scriptExtensionAllowedModel ".exe" == false
#guard pathPartSafeModel "src" == true
#guard pathPartSafeModel ".." == false
#guard pathPartSafeModel ".hidden" == false
#guard effectiveForegroundTimeoutModel none == 300
#guard effectiveForegroundTimeoutModel (some 0) == 300
#guard effectiveForegroundTimeoutModel (some 12) == 12
#guard outputCapModel 100 == 64000
#guard canAdmitJobModel 15 0 == true
#guard canAdmitJobModel 16 0 == false
#guard shouldAnnounceModel false true false == true
#guard shouldAnnounceModel true true false == false
#guard (trimUpdates128 (List.replicate 200 1)).length == 128
#guard jobKindValidModel "cron" == true
#guard jobKindValidModel "bogus" == false
#guard scriptPathAllowedModel true true == true
#guard scriptPathAllowedModel false true == false
#guard intervalSecondsValidModel 10 == true
#guard intervalSecondsValidModel 9 == false
#guard promptRequiredModel "interval" false == true
#guard promptRequiredModel "heartbeat" false == false
#guard jobOwnershipAllowedModel false false false == true
#guard jobOwnershipAllowedModel true true false == false

-- ─── Cron field expansion bounds / weekday / calendar arithmetic ────────────

theorem expandCronPartModel_mem_bounds (start endV step minV maxV : Nat) (vals : List Nat)
    (h : expandCronPartModel start endV step minV maxV = some vals) :
    ∀ v ∈ vals, minV ≤ v ∧ v ≤ maxV := by
  have hb := expandCronPartModel_some_valid start endV step minV maxV vals h
  rcases hb with ⟨hmin, hmax, hle, hstep⟩
  unfold expandCronPartModel at h
  by_cases hbad : (start < minV || endV > maxV || start > endV || step = 0) = true
  · rw [ite_eq_left hbad] at h; simp at h
  · rw [ite_eq_right hbad] at h
    simp only [Option.some.injEq] at h
    intro v hv
    rw [← h] at hv
    rcases List.mem_map.mp hv with ⟨k, hk, rfl⟩
    have hklt : k < (endV - start) / step + 1 := List.mem_range.mp hk
    have hkq : k ≤ (endV - start) / step := by omega
    have hmul : k * step ≤ ((endV - start) / step) * step :=
      Nat.mul_le_mul_right step hkq
    have hdiv : ((endV - start) / step) * step ≤ endV - start :=
      Nat.div_mul_le_self (endV - start) step
    constructor <;> omega

def expandCronPartsModel (minV maxV : Nat) :
    List (Nat × Nat × Nat) → Option (List Nat)
  | [] => some []
  | (s, e, st) :: rest =>
      match expandCronPartModel s e st minV maxV,
        expandCronPartsModel minV maxV rest with
      | some vals, some restVals => some (vals ++ restVals)
      | _, _ => none

theorem expandCronPartsModel_some_bounds (minV maxV : Nat)
    (parts : List (Nat × Nat × Nat)) (vals : List Nat)
    (h : expandCronPartsModel minV maxV parts = some vals) :
    ∀ v ∈ vals, minV ≤ v ∧ v ≤ maxV := by
  induction parts generalizing vals with
  | nil =>
      intro v hv
      simp [expandCronPartsModel] at h
      subst vals
      simp at hv
  | cons p rest ih =>
      rcases p with ⟨s, e, st⟩
      unfold expandCronPartsModel at h
      cases h1 : expandCronPartModel s e st minV maxV with
      | none =>
          rw [h1] at h; simp at h
      | some enumVals =>
          cases h2 : expandCronPartsModel minV maxV rest with
          | none =>
              rw [h1, h2] at h; simp at h
          | some restVals =>
              rw [h1, h2] at h
              simp only [Option.some.injEq] at h
              intro v hv
              rw [← h] at hv
              rcases List.mem_append.mp hv with hm | hm
              · exact expandCronPartModel_mem_bounds s e st minV maxV enumVals h1 v hm
              · exact ih restVals h2 v hm

def normalizeCronWeekdayModel (value : Nat) : Nat := value % 7

theorem normalizeCronWeekdayModel_le_six (value : Nat) :
    normalizeCronWeekdayModel value ≤ 6 := by
  unfold normalizeCronWeekdayModel
  have h := Nat.mod_lt value (show 0 < 7 by decide)
  omega

theorem normalizeCronWeekdayModel_seven : normalizeCronWeekdayModel 7 = 0 := by decide

def isLeapYearModel (year : Nat) : Bool :=
  (year % 4 == 0) && ((year % 100 != 0) || (year % 400 == 0))

def daysInMonthModel (year month : Nat) : Nat :=
  match month with
  | 1 => 31
  | 2 => if isLeapYearModel year then 29 else 28
  | 3 => 31
  | 4 => 30
  | 5 => 31
  | 6 => 30
  | 7 => 31
  | 8 => 31
  | 9 => 30
  | 10 => 31
  | 11 => 30
  | 12 => 31
  | _ => 0

theorem daysInMonthModel_bounds (year month : Nat) (h1 : 1 ≤ month) (h2 : month ≤ 12) :
    28 ≤ daysInMonthModel year month ∧ daysInMonthModel year month ≤ 31 := by
  have hm : month = 1 ∨ month = 2 ∨ month = 3 ∨ month = 4 ∨ month = 5 ∨ month = 6 ∨
      month = 7 ∨ month = 8 ∨ month = 9 ∨ month = 10 ∨ month = 11 ∨ month = 12 := by omega
  rcases hm with rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl | rfl <;>
    simp [daysInMonthModel]
  split <;> decide

theorem isLeapYearModel_values :
    isLeapYearModel 2000 = true ∧ isLeapYearModel 1900 = false ∧
      isLeapYearModel 2024 = true ∧ isLeapYearModel 2026 = false := by decide

theorem daysInMonthModel_values :
    daysInMonthModel 2024 2 = 29 ∧ daysInMonthModel 2026 2 = 28 ∧
      daysInMonthModel 2024 4 = 30 ∧ daysInMonthModel 2024 12 = 31 ∧
      daysInMonthModel 2024 0 = 0 := by decide

def calendarDaysInYearModel (year : Nat) : Nat :=
  if isLeapYearModel year then 366 else 365

theorem calendarDaysInYearModel_bounds (year : Nat) :
    365 ≤ calendarDaysInYearModel year ∧ calendarDaysInYearModel year ≤ 366 := by
  unfold calendarDaysInYearModel
  split <;> omega

def advancingWeekdayModel (weekday : Nat) (days : Nat) : Nat :=
  (weekday + days) % 7

theorem advancingWeekdayModel_le_six (weekday days : Nat) :
    advancingWeekdayModel weekday days ≤ 6 := by
  unfold advancingWeekdayModel
  have h := Nat.mod_lt (weekday + days) (show 0 < 7 by decide)
  omega

theorem advancingWeekdayModel_seven_days (weekday : Nat) :
    advancingWeekdayModel weekday 7 = weekday % 7 := by
  unfold advancingWeekdayModel
  rw [Nat.add_mod]
  simp

-- ─── Script allowlist / dependency path / approval checks ───────────────────

def dependencyPathSafeModel (isAbsolute : Bool) (parts : List String) : Bool :=
  !isAbsolute && parts.all (fun part => part != ".." && !part.startsWith ".")

theorem dependencyPathSafeModel_props (isAbsolute : Bool) (parts : List String)
    (h : dependencyPathSafeModel isAbsolute parts = true) :
    isAbsolute = false ∧ ∀ part ∈ parts, part ≠ ".." ∧ part.startsWith "." = false := by
  unfold dependencyPathSafeModel at h
  simp only [Bool.and_eq_true, Bool.not_eq_true', List.all_eq_true] at h
  refine ⟨h.1, ?_⟩
  intro part hp
  have hpart := h.2 part hp
  exact ⟨bne_iff_ne.mp hpart.1, hpart.2⟩

theorem dependencyPathSafeModel_rejects_absolute (parts : List String) :
    dependencyPathSafeModel true parts = false := by
  unfold dependencyPathSafeModel; simp

theorem dependencyPathSafeModel_rejects_dotdot (isAbsolute : Bool) (rest : List String) :
    dependencyPathSafeModel isAbsolute (".." :: rest) = false := by
  unfold dependencyPathSafeModel
  simp

def scriptDependencyListOkModel (depsCount maxLen : Nat) (allStringsNonEmpty : Bool) : Bool :=
  decide (depsCount ≤ 32) && decide (maxLen ≤ 500) && allStringsNonEmpty

theorem scriptDependencyListOkModel_props (depsCount maxLen : Nat)
    (allStringsNonEmpty : Bool)
    (h : scriptDependencyListOkModel depsCount maxLen allStringsNonEmpty = true) :
    depsCount ≤ 32 ∧ maxLen ≤ 500 ∧ allStringsNonEmpty = true := by
  unfold scriptDependencyListOkModel at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

def scriptAllowlistOkModel (versionOk scriptsDict : Bool) (entriesCount : Nat)
    (nameListed : Bool) (depsOk : Bool) : Bool :=
  versionOk && scriptsDict && decide (entriesCount ≤ 256) && nameListed && depsOk

theorem scriptAllowlistOkModel_props (versionOk scriptsDict : Bool) (entriesCount : Nat)
    (nameListed depsOk : Bool)
    (h : scriptAllowlistOkModel versionOk scriptsDict entriesCount nameListed depsOk = true) :
    versionOk = true ∧ scriptsDict = true ∧ entriesCount ≤ 256 ∧
      nameListed = true ∧ depsOk = true := by
  unfold scriptAllowlistOkModel at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  exact ⟨h.1.1.1.1, h.1.1.1.2, h.1.1.2, h.1.2, h.2⟩

def jobScriptApprovalModel (depsEqual policyEqual pathMatch contentMatch contentLenOk : Bool) :
    Bool :=
  depsEqual && policyEqual && pathMatch && contentMatch && contentLenOk

theorem jobScriptApprovalModel_iff (a b c d e : Bool) :
    jobScriptApprovalModel a b c d e = true ↔
      a = true ∧ b = true ∧ c = true ∧ d = true ∧ e = true := by
  unfold jobScriptApprovalModel
  simp only [Bool.and_eq_true, and_assoc]

def JOB_RETENTION_CAP : Nat := 128
def JOB_SCRIPT_REVIEW_LIMIT : Nat := 200000

theorem job_retention_constants :
    JOB_RETENTION_CAP = 128 ∧ JOB_SCRIPT_REVIEW_LIMIT = 200000 := by decide

-- ─── Additional executable checks ───────────────────────────────────────────

#guard expandCronPartModel 0 59 15 0 59 == some [0, 15, 30, 45]
#guard expandCronPartsModel 0 59 [(0, 59, 15), (5, 10, 2)] ==
  some ([0, 15, 30, 45] ++ [5, 7, 9])
#guard expandCronPartsModel 0 59 [(0, 60, 1)] == none
#guard normalizeCronWeekdayModel 7 == 0
#guard normalizeCronWeekdayModel 13 == 6
#guard isLeapYearModel 2000 == true
#guard isLeapYearModel 1900 == false
#guard daysInMonthModel 2024 2 == 29
#guard daysInMonthModel 2026 2 == 28
#guard daysInMonthModel 2024 4 == 30
#guard calendarDaysInYearModel 2024 == 366
#guard advancingWeekdayModel 3 7 == 3
#guard dependencyPathSafeModel false ["deps", "util.py"] == true
#guard dependencyPathSafeModel false ["..", "x"] == false
#guard dependencyPathSafeModel true ["x"] == false
#guard scriptDependencyListOkModel 32 500 true == true
#guard scriptDependencyListOkModel 33 500 true == false
#guard scriptAllowlistOkModel true true 256 true true == true
#guard scriptAllowlistOkModel true true 257 true true == false
#guard jobScriptApprovalModel true true true true true == true
#guard jobScriptApprovalModel true true true true false == false

end MachinaVerification.Jobs
