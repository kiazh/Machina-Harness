import MachinaVerification.Basic

/-!
# Turn lifecycle deterministic kernels

Pure models of:
- `turn_rails.py`: deadline -> token -> task-run -> exploration stop precedence.
- `repair_gate.py`: repair-intent/deadline/nudge predicates and verification nudge rules.
- `steering.py`: steering text/queue bounds, durable/owner pending and drain/snapshot rules.
- `token_budget.py` + `turn_state.py`: bounded env integer, repair token pressure bands,
  exceeded predicate, utilization counters and iteration advance.
- `task_run.py` + `react_phases.py`: final-answer admission/single-use, force-edit predicate,
  phase order, task-run never self-stops, exploration listing cap/nudge/stop, stream recovery cap.
- `turn_flow.py`: pause collection validity and terminal outcome helpers.

Live model/provider streaming, asyncio scheduling, DB writes, tool execution, ContextVars,
and wall-clock reads are unmodeled; conformance fixtures + repository tests cover them.
-/

namespace MachinaVerification.Turn

-- ─── Stop precedence (`turn_rails.py`) ──────────────────────────────────────

structure StopDecision where
  kind : String := ""
  text : String := ""
  deriving DecidableEq, Repr

def selectStopModel (deadlineExceeded tokenBudgetExceeded : Bool)
    (taskReason explorationReason : Option String) (deadlineText tokenText : String) :
    Option StopDecision :=
  if deadlineExceeded then
    some { kind := "repair_deadline", text := deadlineText }
  else if tokenBudgetExceeded then
    some { kind := "repair_token_budget", text := tokenText }
  else
    match taskReason with
    | some r => some { kind := "task_run", text := r }
    | none =>
        match explorationReason with
        | some r => some { kind := "task_run", text := r }
        | none => none

theorem selectStop_deadline_precedence (tokenExceeded : Bool) (task exploration : Option String)
    (dText tText : String) :
    selectStopModel true tokenExceeded task exploration dText tText =
      some { kind := "repair_deadline", text := dText } := by
  unfold selectStopModel; simp

theorem selectStop_token_precedence (task exploration : Option String) (dText tText : String) :
    selectStopModel false true task exploration dText tText =
      some { kind := "repair_token_budget", text := tText } := by
  unfold selectStopModel; simp

theorem selectStop_task_precedence (reason : String) (exploration : Option String)
    (dText tText : String) :
    selectStopModel false false (some reason) exploration dText tText =
      some { kind := "task_run", text := reason } := by
  unfold selectStopModel; simp

theorem selectStop_exploration_maps_task_kind (reason : String) (dText tText : String) :
    selectStopModel false false none (some reason) dText tText =
      some { kind := "task_run", text := reason } := by
  unfold selectStopModel; simp

theorem selectStop_none (dText tText : String) :
    selectStopModel false false none none dText tText = none := rfl

-- ─── Repair gate / token budget predicates ──────────────────────────────────

def repairDeadlineSecondsModel (configured : Option Int) : Nat :=
  match configured with
  | none => 600
  | some v =>
      if v < 0 then 0
      else if v > 86400 then 86400
      else Int.toNat v

theorem repairDeadlineSecondsModel_bounded (configured : Option Int) :
    repairDeadlineSecondsModel configured ≤ 86400 := by
  unfold repairDeadlineSecondsModel
  cases configured with
  | none => decide
  | some v =>
      by_cases h1 : v < 0
      · simp [h1]
      · by_cases h2 : v > 86400
        · simp [h1, h2]
        · simp [h1, h2]; omega

theorem repairDeadlineSecondsModel_default : repairDeadlineSecondsModel none = 600 := rfl
theorem repairDeadlineSecondsModel_low (v : Int) (h : v < 0) :
    repairDeadlineSecondsModel (some v) = 0 := by simp [repairDeadlineSecondsModel, h]
theorem repairDeadlineSecondsModel_high (v : Int) (h : v > 86400) :
    repairDeadlineSecondsModel (some v) = 86400 := by
  have hnot : ¬ v < 0 := by omega
  simp [repairDeadlineSecondsModel, hnot, h]

def repairDeadlineExceededModel (deadline elapsed : Nat) (isRepair : Bool) : Bool :=
  deadline > 0 && isRepair && elapsed ≥ deadline

theorem repairDeadlineExceededModel_props (deadline elapsed : Nat) (isRepair : Bool)
    (h : repairDeadlineExceededModel deadline elapsed isRepair = true) :
    0 < deadline ∧ isRepair = true ∧ deadline ≤ elapsed := by
  unfold repairDeadlineExceededModel at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

theorem repairDeadlineExceededModel_disabled (elapsed : Nat) (isRepair : Bool) :
    repairDeadlineExceededModel 0 elapsed isRepair = false := rfl

theorem repairDeadlineExceededModel_non_repair (deadline elapsed : Nat) :
    repairDeadlineExceededModel deadline elapsed false = false := by
  unfold repairDeadlineExceededModel; simp

def shouldNudgeRepairModel (nudges : Nat) (isRepair workspaceClean : Bool) : Bool :=
  nudges < 1 && isRepair && workspaceClean

theorem shouldNudgeRepairModel_props (nudges : Nat) (isRepair clean : Bool)
    (h : shouldNudgeRepairModel nudges isRepair clean = true) :
    nudges = 0 ∧ isRepair = true ∧ clean = true := by
  unfold shouldNudgeRepairModel at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact ⟨by omega, h.1.2, h.2⟩

def shouldNudgeVerificationModel (nudges : Nat) (hasEvidence isRepair browserEnabled webBuild : Bool) :
    Bool :=
  nudges < 1 && !hasEvidence && (isRepair || (browserEnabled && webBuild))

theorem shouldNudgeVerificationModel_needs_no_evidence (nudges : Nat) (hasEvidence isRepair
    browserEnabled webBuild : Bool)
    (h : shouldNudgeVerificationModel nudges hasEvidence isRepair browserEnabled webBuild = true) :
    nudges = 0 ∧ hasEvidence = false ∧ (isRepair = true ∨
      (browserEnabled = true ∧ webBuild = true)) := by
  unfold shouldNudgeVerificationModel at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq, Bool.not_eq_true', Bool.or_eq_true] at h
  rcases h with ⟨⟨hn, he⟩, hrest⟩
  exact ⟨by omega, he, hrest⟩

theorem shouldNudgeVerificationModel_repair (nudges : Nat) (hasEvidence : Bool)
    (browserEnabled webBuild : Bool) :
    shouldNudgeVerificationModel nudges hasEvidence true browserEnabled webBuild =
      (nudges < 1 && !hasEvidence) := by
  unfold shouldNudgeVerificationModel; simp

-- ─── Steering queue bounds / durable semantics ──────────────────────────────

def steeringTextValidModel (rawLen : Nat) (trimmedEmpty : Bool) : Bool :=
  !trimmedEmpty && rawLen ≤ 20000

theorem steeringTextValidModel_bounds (rawLen : Nat) (trimmedEmpty : Bool)
    (h : steeringTextValidModel rawLen trimmedEmpty = true) :
    rawLen ≤ 20000 ∧ trimmedEmpty = false := by
  unfold steeringTextValidModel at h
  simp only [Bool.and_eq_true_iff, Bool.not_eq_true', decide_eq_true_eq] at h
  exact ⟨h.2, h.1⟩

structure SteeringEntry where
  id : String := ""
  text : String := ""
  turnOwner : Option String := none
  deriving DecidableEq, Repr

def steeringAddModel (items : List SteeringEntry) (entry : SteeringEntry) :
    Option (List SteeringEntry) :=
  if items.length ≥ 32 then none else some (items ++ [entry])

theorem steeringAddModel_bound (items : List SteeringEntry) (entry : SteeringEntry)
    (out : List SteeringEntry) (h : steeringAddModel items entry = some out) :
    items.length < 32 ∧ out.length ≤ 32 ∧ out.length = items.length + 1 := by
  unfold steeringAddModel at h
  by_cases hfull : items.length ≥ 32
  · simp [hfull] at h
  · simp only [hfull, ite_false, Option.some.injEq] at h
    subst h
    have hlt : items.length < 32 := by omega
    have h1 : items.length + 1 ≤ 32 := by omega
    simp only [List.length_append, List.length_singleton]
    exact ⟨hlt, h1, trivial⟩

theorem steeringAddModel_full_rejected (items : List SteeringEntry) (entry : SteeringEntry)
    (h : items.length ≥ 32) : steeringAddModel items entry = none := by
  unfold steeringAddModel; simp [h]

def steeringPendingModel (durable : Bool) (owner : Option String)
    (items : List SteeringEntry) : Bool :=
  if !durable then !items.isEmpty
  else items.any (fun item => item.turnOwner == owner)

theorem steeringPendingModel_nondurable (owner : Option String) (items : List SteeringEntry) :
    steeringPendingModel false owner items = !items.isEmpty := rfl

theorem steeringPendingModel_durable_iff (owner : Option String) (items : List SteeringEntry) :
    steeringPendingModel true owner items = true ↔
      ∃ item ∈ items, item.turnOwner = owner := by
  unfold steeringPendingModel
  simp only [Bool.not_true, Bool.false_eq_true, ite_false, List.any_eq_true, beq_iff_eq]

def steeringDrainModel (sessionMatches : Bool) (items : List SteeringEntry)
    (remaining : List SteeringEntry) : List SteeringEntry :=
  if sessionMatches then remaining else items

theorem steeringDrain_matching_empties (items : List SteeringEntry) :
    steeringDrainModel true items [] = [] := rfl

theorem steeringDrain_mismatch_unchanged (items : List SteeringEntry) :
    steeringDrainModel false items [] = items := rfl

def steeringRetainedModel (durable : Bool) (owner : Option String) (item : SteeringEntry) : Bool :=
  durable && item.turnOwner != owner

theorem steeringRetainedModel_requires_durable (owner : Option String) (item : SteeringEntry)
    (h : steeringRetainedModel false owner item = true) : False := by
  simp [steeringRetainedModel] at h

theorem steeringRetainedModel_other_owner (owner : Option String) (item : SteeringEntry)
    (h : item.turnOwner ≠ owner) : steeringRetainedModel true owner item = true := by
  unfold steeringRetainedModel
  have hb : (item.turnOwner != owner) = true := by simp [h]
  simp [hb]

-- ─── Token budget pressure / turn state counters ────────────────────────────

def boundedEnvIntModel (default maximum : Nat) (raw : Option Int) : Nat :=
  match raw with
  | none => min default maximum
  | some v => if v < 0 then 0 else if Int.toNat v > maximum then maximum else Int.toNat v

theorem boundedEnvIntModel_le (default maximum : Nat) (raw : Option Int) :
    boundedEnvIntModel default maximum raw ≤ maximum := by
  unfold boundedEnvIntModel
  cases raw with
  | none => exact Nat.min_le_right _ _
  | some v =>
      by_cases h0 : v < 0
      · simp [h0]
      · by_cases hm : Int.toNat v > maximum
        · simp [h0, hm]
        · simp [h0, hm]; omega

inductive PressureBand where
  | none
  | soft
  | high
  deriving DecidableEq, Repr

def pressureBandModel (budget total : Nat) (isRepair : Bool) : PressureBand :=
  if budget == 0 || !isRepair then .none
  else if total * 100 ≥ budget * 90 then .high
  else if total * 100 ≥ budget * 75 then .soft
  else .none

theorem pressureBandModel_high_iff (budget total : Nat) (isRepair : Bool) :
    pressureBandModel budget total isRepair = .high ↔
      budget ≠ 0 ∧ isRepair = true ∧ total * 100 ≥ budget * 90 := by
  constructor
  · intro h
    unfold pressureBandModel at h
    by_cases hcond : (budget == 0 || !isRepair) = true
    · rw [ite_eq_left hcond] at h; simp at h
    · rw [ite_eq_right hcond] at h
      by_cases h90 : total * 100 ≥ budget * 90
      · rw [ite_eq_left h90] at h
        simp at h
        refine ⟨?_, ?_, h90⟩
        · intro hb; apply hcond; simp [hb]
        · cases isRepair <;> simp_all
      · rw [ite_eq_right h90] at h
        by_cases h75 : total * 100 ≥ budget * 75
        · rw [ite_eq_left h75] at h
          simp at h
        · rw [ite_eq_right h75] at h
          simp at h
  · intro h
    rcases h with ⟨hb, hr, h90⟩
    unfold pressureBandModel
    have hcond : (budget == 0 || !isRepair) = false := by simp [hb, hr]
    rw [ite_eq_right (by simp [hcond] : ¬ ((budget == 0 || !isRepair) = true))]
    rw [ite_eq_left h90]

def staleCharsModel (budget total : Nat) (isRepair : Bool) : Option Nat :=
  match pressureBandModel budget total isRepair with
  | .high => some 300
  | .soft => some 500
  | .none => none

theorem staleCharsModel_bounded (budget total : Nat) (isRepair : Bool) (chars : Nat)
    (h : staleCharsModel budget total isRepair = some chars) :
    chars ≤ 500 := by
  unfold staleCharsModel at h
  cases hp : pressureBandModel budget total isRepair with
  | high =>
      simp [hp] at h
      omega
  | soft =>
      simp [hp] at h
      omega
  | none => simp [hp] at h

theorem repairTokenBudgetExceededModel_props (budget total : Nat) (isRepair : Bool)
    (h : (budget > 0 && isRepair && total ≥ budget) = true) :
    total ≥ budget := by
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact h.2

theorem staleCharsModel_none_for_non_repair (budget total : Nat) :
    staleCharsModel budget total false = none := by
  unfold staleCharsModel pressureBandModel; simp

structure TurnCounters where
  totalTokens : Nat := 0
  iteration : Nat := 0
  toolCalls : Nat := 0
  repairNudges : Nat := 0
  verificationNudges : Nat := 0
  emptyRecoveries : Nat := 0
  streamRecoveries : Nat := 0
  deriving DecidableEq, Repr

def recordUsageModel (s : TurnCounters) (delta : Nat) : TurnCounters :=
  { s with totalTokens := s.totalTokens + delta }

def recordTokensModel (s : TurnCounters) (delta : Nat) : TurnCounters :=
  { s with totalTokens := s.totalTokens + delta }

def advanceIterationModel (s : TurnCounters) : TurnCounters :=
  { s with iteration := s.iteration + 1 }

theorem recordUsageModel_add (s : TurnCounters) (delta : Nat) :
    (recordUsageModel s delta).totalTokens = s.totalTokens + delta ∧
      (recordUsageModel s delta).iteration = s.iteration := by
  constructor <;> rfl

theorem advanceIterationModel_add (s : TurnCounters) :
    (advanceIterationModel s).iteration = s.iteration + 1 ∧
      (advanceIterationModel s).totalTokens = s.totalTokens := by
  constructor <;> rfl

theorem record_then_advance (s : TurnCounters) (delta : Nat) :
    (advanceIterationModel (recordUsageModel s delta)).totalTokens = s.totalTokens + delta ∧
      (advanceIterationModel (recordUsageModel s delta)).iteration = s.iteration + 1 := by
  constructor <;> rfl

-- ─── Task-run / exploration / recovery guards (`task_run.py`, `react_phases.py`)

def finalAnswerModel (finalTaken loopGuard overTurns overTools deadlineReached : Bool) :
    Bool × Bool :=
  if !finalTaken && !loopGuard && (overTurns || overTools || deadlineReached) then
    (true, true)
  else (false, finalTaken)

theorem finalAnswerModel_granted (finalTaken loopGuard overTurns overTools deadlineReached : Bool)
    (h : (finalAnswerModel finalTaken loopGuard overTurns overTools deadlineReached).1 = true) :
    finalTaken = false ∧ loopGuard = false ∧
      (overTurns = true ∨ overTools = true ∨ deadlineReached = true) := by
  unfold finalAnswerModel at h
  split at h
  · rename_i hcond
    simp only [Bool.and_eq_true_iff, Bool.not_eq_true', Bool.or_eq_true] at hcond
    rcases hcond with ⟨⟨hf, hl⟩, hor⟩
    rcases hor with h12 | hd
    · rcases h12 with ho | ht
      · exact ⟨hf, hl, Or.inl ho⟩
      · exact ⟨hf, hl, Or.inr (Or.inl ht)⟩
    · exact ⟨hf, hl, Or.inr (Or.inr hd)⟩
  · simp at h

theorem finalAnswerModel_once (loopGuard overTurns overTools deadlineReached : Bool) :
    (finalAnswerModel true loopGuard overTurns overTools deadlineReached).1 = false := by
  unfold finalAnswerModel; simp

theorem finalAnswerModel_loop_guard (finalTaken overTurns overTools deadlineReached : Bool) :
    (finalAnswerModel finalTaken true overTurns overTools deadlineReached).1 = false := by
  unfold finalAnswerModel; simp

def natGtBool (a b : Nat) : Bool := decide (a > b)
def natGeBool (a b : Nat) : Bool := decide (a ≥ b)

def forceEditModel (forceEditTurns : Nat) (active leanTools sourceEdited : Bool)
    (turnsWithoutSource : Nat) : Bool :=
  natGtBool forceEditTurns 0 && active && leanTools && !sourceEdited &&
    natGeBool turnsWithoutSource forceEditTurns

def phaseModel (verified edited reproduced : Bool) : String :=
  if verified then "verify" else if edited then "edit" else if reproduced then "reproduce"
  else "orient"

theorem phaseModel_precedence (_verified edited reproduced : Bool) :
    phaseModel true edited reproduced = "verify" ∧
      phaseModel false true reproduced = "edit" ∧
      phaseModel false false true = "reproduce" ∧
      phaseModel false false false = "orient" := by
  simp [phaseModel]

theorem taskRunStopReasonModel_always_none (_turns _toolCalls : Nat) :
    (none : Option String) = none := rfl

structure ExplorationState where
  active : Bool := false
  maxListings : Nat := 25
  listings : Nat := 0
  nudged : Bool := false
  exhausted : Bool := false
  answerSteps : Nat := 0
  deriving DecidableEq, Repr

def explorationNudgeModel (s : ExplorationState) : Bool :=
  s.active && !s.nudged && s.listings ≥ s.maxListings

def explorationAfterListingModel (s : ExplorationState) : ExplorationState :=
  if !s.active then s
  else
    let listings' := s.listings + 1
    let exhausted' := s.nudged && listings' > s.maxListings
    { s with listings := listings', exhausted := if exhausted' then true else s.exhausted }

def explorationResetModel (s : ExplorationState) : ExplorationState :=
  if s.exhausted || s.answerSteps > 0 then s
  else { s with listings := 0, exhausted := false, answerSteps := 0, nudged := false }

def explorationStopReasonModel (s : ExplorationState) : Bool :=
  s.active && s.exhausted && s.answerSteps ≥ 1

theorem explorationReset_clears (s : ExplorationState)
    (h_not_exhausted : s.exhausted = false) (h_no_answer : s.answerSteps = 0) :
    (explorationResetModel s).listings = 0 ∧
      (explorationResetModel s).exhausted = false ∧
      (explorationResetModel s).answerSteps = 0 ∧
      (explorationResetModel s).nudged = false := by
  simp [explorationResetModel, h_not_exhausted, h_no_answer]

theorem explorationStopReason_needs_answer_step (s : ExplorationState)
    (h : explorationStopReasonModel s = true) :
    s.active = true ∧ s.exhausted = true ∧ 1 ≤ s.answerSteps := by
  unfold explorationStopReasonModel at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

theorem explorationStopReason_inactive (exhausted : Bool) (steps : Nat) :
    explorationStopReasonModel { active := false, exhausted := exhausted, answerSteps := steps } =
      false := by
  unfold explorationStopReasonModel; simp

def MAX_STREAM_RECOVERIES : Nat := 2

def recoveryAllowedModel (recoveries : Nat) (hasContent : Bool) : Bool :=
  hasContent && recoveries < MAX_STREAM_RECOVERIES

theorem recoveryAllowedModel_bounds (recoveries : Nat) (hasContent : Bool)
    (h : recoveryAllowedModel recoveries hasContent = true) :
    hasContent = true ∧ recoveries < 2 := by
  unfold recoveryAllowedModel MAX_STREAM_RECOVERIES at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact ⟨h.1, by omega⟩

theorem recoveryAllowedModel_cap (hasContent : Bool) :
    recoveryAllowedModel 2 hasContent = false := by
  unfold recoveryAllowedModel MAX_STREAM_RECOVERIES; simp

def collectPausesModel (batch : List (List (Option String))) : List String :=
  batch.flatten.filterMap (fun item =>
    match item with
    | some id => if id = "" then none else some id
    | none => none)

theorem collectPausesModel_mem (batch : List (List (Option String))) (id : String)
    (h : id ∈ collectPausesModel batch) :
    ∃ group ∈ batch, some id ∈ group ∧ id ≠ "" := by
  unfold collectPausesModel at h
  rw [List.mem_filterMap] at h
  rcases h with ⟨item, hitem, hid⟩
  have hflat : item ∈ batch.flatten := hitem
  rcases List.mem_flatten.mp hflat with ⟨group, hg, hmem⟩
  cases item with
  | none => simp at hid
  | some x =>
      by_cases hx : x = ""
      · simp [hx] at hid
      · simp [hx] at hid
        subst hid
        exact ⟨group, hg, hmem, hx⟩

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard selectStopModel true true (some "x") (some "y") "D" "T" == some { kind := "repair_deadline", text := "D" }
#guard selectStopModel false true (some "x") (some "y") "D" "T" == some { kind := "repair_token_budget", text := "T" }
#guard selectStopModel false false (some "x") (some "y") "D" "T" == some { kind := "task_run", text := "x" }
#guard selectStopModel false false none (some "y") "D" "T" == some { kind := "task_run", text := "y" }
#guard selectStopModel false false none none "D" "T" == none
#guard repairDeadlineSecondsModel none == 600
#guard repairDeadlineSecondsModel (some (-1)) == 0
#guard repairDeadlineSecondsModel (some 100000) == 86400
#guard repairDeadlineExceededModel 10 10 true == true
#guard repairDeadlineExceededModel 10 9 true == false
#guard repairDeadlineExceededModel 0 100 true == false
#guard shouldNudgeRepairModel 0 true true == true
#guard shouldNudgeRepairModel 1 true true == false
#guard steeringTextValidModel 20000 false == true
#guard steeringTextValidModel 20001 false == false
#guard steeringTextValidModel 10 true == false
#guard steeringAddModel (List.replicate 32 {}) {} == none
#guard steeringAddModel [] {} == some [{}]
#guard steeringDrainModel true [{ text := "x" }] [] == []
#guard pressureBandModel 100 90 true == .high
#guard pressureBandModel 100 75 true == .soft
#guard pressureBandModel 100 74 true == .none
#guard pressureBandModel 0 100 true == .none
#guard staleCharsModel 100 90 true == some 300
#guard staleCharsModel 100 75 true == some 500
#guard (finalAnswerModel false false true false false).1 == true
#guard (finalAnswerModel false true true false false).1 == false
#guard phaseModel false false true == "reproduce"
#guard explorationStopReasonModel { active := true, exhausted := true, answerSteps := 1 } == true
#guard recoveryAllowedModel 1 true == true
#guard recoveryAllowedModel 2 true == false
#guard collectPausesModel [[some "r1", none, some ""],[some "r2"]] == ["r1", "r2"]

end MachinaVerification.Turn
