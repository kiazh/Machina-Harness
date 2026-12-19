import MachinaVerification.Basic

/-!
# Question broker deterministic lifecycle kernels

Pure models of `core/questions.py`:
- session bind/unbind lookup and session-scoped pending cancellation;
- ask admission precedence (client bound, duplicate pending, empty/long text,
  distinct-option count);
- pending answer acceptance (session match, not done, allow-other or option
  label or cancel/blank) and post-answer done transition;
- answer/question length caps and skip-text substitution;
- timeout and size constants.

Async future waiting/timeout/cancellation mechanics, ContextVar wait hooks,
gateway event emission/transport, resident ownership DB queries, listener
exceptions, and tool-wrapper integration are unmodeled runtime pieces;
repository tests + conformance fixtures cover them.
-/

namespace MachinaVerification.QuestionBroker

structure Binding where
  session : String := ""
  owner : String := ""
  deriving DecidableEq, Repr

structure Pending where
  requestId : String := ""
  session : String := ""
  owner : String := ""
  done : Bool := false
  allowOther : Bool := true
  optionLabels : List String := []
  deriving DecidableEq, Repr

structure BrokerState where
  bindings : List Binding := []
  pending : List Pending := []
  deriving DecidableEq, Repr

-- ─── Bind/unbind/cancel lifecycle ───────────────────────────────────────────

def removeSessionBindings (session : String) : List Binding → List Binding
  | [] => []
  | b :: rest =>
      if b.session == session then removeSessionBindings session rest
      else b :: removeSessionBindings session rest

def lookupBinding (session : String) : List Binding → Option Binding
  | [] => none
  | b :: rest =>
      if b.session == session then some b else lookupBinding session rest

theorem lookupBinding_remove (session : String) (bindings : List Binding) :
    lookupBinding session (removeSessionBindings session bindings) = none := by
  induction bindings with
  | nil => rfl
  | cons b rest ih =>
      unfold removeSessionBindings
      by_cases h : (b.session == session) = true
      · rw [ite_eq_left h]
        exact ih
      · have hf : (b.session == session) = false := by
          cases hb : b.session == session <;> simp_all
        rw [ite_eq_right (by simpa using hf)]
        unfold lookupBinding
        rw [ite_eq_right (by simpa using hf)]
        exact ih

def bindModel (st : BrokerState) (session owner : String) : BrokerState :=
  { st with
    bindings :=
      { session := session, owner := owner } ::
        removeSessionBindings session st.bindings }

theorem lookupBinding_bindModel (st : BrokerState) (session owner : String) :
    lookupBinding session (bindModel st session owner).bindings =
      some { session := session, owner := owner } := by
  unfold bindModel lookupBinding
  simp

def hasBindingModel (session : String) (bindings : List Binding) : Bool :=
  (lookupBinding session bindings).isSome

theorem bindModel_hasBinding (st : BrokerState) (session owner : String) :
    hasBindingModel session (bindModel st session owner).bindings = true := by
  unfold hasBindingModel
  rw [lookupBinding_bindModel]
  rfl

-- ─── Pending cancellation ───────────────────────────────────────────────────

def cancelSessionPendings (session : String) : List Pending → List Pending
  | [] => []
  | p :: rest =>
      if p.session == session then cancelSessionPendings session rest
      else p :: cancelSessionPendings session rest

theorem cancelSessionPendings_mem (session : String) (ps : List Pending) (p : Pending)
    (h : p ∈ cancelSessionPendings session ps) :
    p ∈ ps ∧ p.session ≠ session := by
  induction ps with
  | nil => simp [cancelSessionPendings] at h
  | cons q rest ih =>
      unfold cancelSessionPendings at h
      by_cases hq : (q.session == session) = true
      · rw [ite_eq_left hq] at h
        have hrec := ih h
        exact ⟨List.mem_cons.mpr (Or.inr hrec.1), hrec.2⟩
      · have hf : (q.session == session) = false := by
          cases hb : q.session == session <;> simp_all
        rw [ite_eq_right (by simpa using hf)] at h
        rcases List.mem_cons.mp h with rfl | hrest
        · exact ⟨by simp, beq_eq_false_iff_ne.mp hf⟩
        · have hrec := ih hrest
          exact ⟨List.mem_cons.mpr (Or.inr hrec.1), hrec.2⟩

def unbindModel (st : BrokerState) (session : String) : BrokerState :=
  { bindings := removeSessionBindings session st.bindings,
    pending := cancelSessionPendings session st.pending }

theorem unbindModel_lookup_none (st : BrokerState) (session : String) :
    lookupBinding session (unbindModel st session).bindings = none := by
  unfold unbindModel
  exact lookupBinding_remove session st.bindings

theorem unbindModel_no_pending_for_session (st : BrokerState) (session : String)
    (p : Pending) (h : p ∈ (unbindModel st session).pending) : p.session ≠ session := by
  unfold unbindModel at h
  exact (cancelSessionPendings_mem session st.pending p h).2

-- ─── Ask admission precedence ───────────────────────────────────────────────

inductive AskAdmission where
  | accepted
  | noClient
  | alreadyWaiting
  | emptyQuestion
  | tooLong
  | tooFewOptions
  deriving DecidableEq, Repr

def askAdmissionModel (hasClient duplicate textEmpty textTooLong optionsOk : Bool) :
    AskAdmission :=
  if !hasClient then .noClient
  else if duplicate then .alreadyWaiting
  else if textEmpty then .emptyQuestion
  else if textTooLong then .tooLong
  else if !optionsOk then .tooFewOptions
  else .accepted

theorem askAdmissionModel_accepted_iff (hasClient duplicate textEmpty textTooLong optionsOk : Bool) :
    askAdmissionModel hasClient duplicate textEmpty textTooLong optionsOk = .accepted ↔
      hasClient = true ∧ duplicate = false ∧ textEmpty = false ∧
        textTooLong = false ∧ optionsOk = true := by
  unfold askAdmissionModel
  by_cases h1 : hasClient = true <;> by_cases h2 : duplicate = true <;>
    by_cases h3 : textEmpty = true <;> by_cases h4 : textTooLong = true <;>
    by_cases h5 : optionsOk = true <;> simp_all

theorem askAdmissionModel_no_client (duplicate textEmpty textTooLong optionsOk : Bool) :
    askAdmissionModel false duplicate textEmpty textTooLong optionsOk = .noClient := by
  unfold askAdmissionModel; simp

theorem askAdmissionModel_duplicate (textEmpty textTooLong optionsOk : Bool) :
    askAdmissionModel true true textEmpty textTooLong optionsOk = .alreadyWaiting := by
  unfold askAdmissionModel; simp

theorem askAdmissionModel_empty (textTooLong optionsOk : Bool) :
    askAdmissionModel true false true textTooLong optionsOk = .emptyQuestion := by
  unfold askAdmissionModel; simp

theorem askAdmissionModel_too_long (optionsOk : Bool) :
    askAdmissionModel true false false true optionsOk = .tooLong := by
  unfold askAdmissionModel; simp

theorem askAdmissionModel_too_few (optionsOk : Bool) (h : optionsOk = false) :
    askAdmissionModel true false false false optionsOk = .tooFewOptions := by
  unfold askAdmissionModel; simp [h]

-- ─── Pending answer acceptance / done transition ────────────────────────────

def answerAcceptedModel (p : Pending) (session : String) (cancelled blank : Bool)
    (labelInOptions : Bool) : Bool :=
  p.session == session && !p.done &&
    (cancelled || blank || p.allowOther || labelInOptions)

theorem answerAcceptedModel_props (p : Pending) (session : String)
    (cancelled blank labelInOptions : Bool)
    (h : answerAcceptedModel p session cancelled blank labelInOptions = true) :
    p.session = session ∧ p.done = false ∧
      (cancelled = true ∨ blank = true ∨ p.allowOther = true ∨ labelInOptions = true) := by
  unfold answerAcceptedModel at h
  simp only [Bool.and_eq_true, beq_iff_eq, Bool.not_eq_true'] at h
  obtain ⟨⟨hs, hdone⟩, hor⟩ := h
  have hcases : cancelled = true ∨ blank = true ∨ p.allowOther = true ∨
      labelInOptions = true := by
    simp only [Bool.or_eq_true] at hor
    rcases hor with ((hc | hb) | ha) | hopt
    · exact Or.inl hc
    · exact Or.inr (Or.inl hb)
    · exact Or.inr (Or.inr (Or.inl ha))
    · exact Or.inr (Or.inr (Or.inr hopt))
  exact ⟨hs, hdone, hcases⟩

theorem answerAcceptedModel_rejects_done (p : Pending) (session : String)
    (cancelled blank labelInOptions : Bool) (h : p.done = true) :
    answerAcceptedModel p session cancelled blank labelInOptions = false := by
  unfold answerAcceptedModel
  simp [h]

theorem answerAcceptedModel_rejects_wrong_session (p : Pending) (session : String)
    (h : p.session ≠ session) (cancelled blank labelInOptions : Bool) :
    answerAcceptedModel p session cancelled blank labelInOptions = false := by
  unfold answerAcceptedModel
  have hb : (p.session == session) = false := beq_eq_false_iff_ne.mpr h
  simp [hb]

theorem answerAcceptedModel_rejects_other_label (p : Pending) (session : String)
    (hs : p.session = session) (hd : p.done = false) (hallow : p.allowOther = false) :
    answerAcceptedModel p session false false false = false := by
  unfold answerAcceptedModel
  simp [hs, hd, hallow]

theorem answerAcceptedModel_cancel_bypasses_allowother (p : Pending) (session : String)
    (hs : p.session = session) (hd : p.done = false) :
    answerAcceptedModel p session true false false = true := by
  unfold answerAcceptedModel
  simp [hs, hd]

theorem answerAcceptedModel_blank_bypasses_allowother (p : Pending) (session : String)
    (hs : p.session = session) (hd : p.done = false) :
    answerAcceptedModel p session false true false = true := by
  unfold answerAcceptedModel
  simp [hs, hd]

def markAnsweredModel (p : Pending) : Pending := { p with done := true }

theorem markAnsweredModel_done (p : Pending) : (markAnsweredModel p).done = true := rfl

theorem markAnsweredModel_rejects_second_answer (p : Pending) (session : String)
    (cancelled blank labelInOptions : Bool) :
    answerAcceptedModel (markAnsweredModel p) session cancelled blank labelInOptions = false := by
  unfold answerAcceptedModel markAnsweredModel
  simp

-- ─── Length caps / text substitution ────────────────────────────────────────

def cleanQuestionLenModel (hasText cleanedLen : Nat) : Option Nat :=
  if hasText = 0 then none
  else if cleanedLen > 2000 then none
  else some cleanedLen

theorem cleanQuestionLenModel_some_bounds (hasText cleanedLen : Nat) (out : Nat)
    (h : cleanQuestionLenModel hasText cleanedLen = some out) :
    out ≤ 2000 := by
  unfold cleanQuestionLenModel at h
  split at h
  · simp at h
  · split at h
    · simp at h
    · simp at h; omega

theorem cleanQuestionLenModel_empty :
    cleanQuestionLenModel 0 0 = none := by decide

theorem cleanQuestionLenModel_too_long :
    cleanQuestionLenModel 1 2001 = none := by decide

def answerLengthClampModel (len : Nat) : Nat := min len 4000

theorem answerLengthClampModel_le (len : Nat) : answerLengthClampModel len ≤ 4000 := by
  unfold answerLengthClampModel
  exact Nat.min_le_right _ _

theorem answerLengthClampModel_short (len : Nat) (h : len ≤ 4000) :
    answerLengthClampModel len = len := by
  unfold answerLengthClampModel
  exact Nat.min_eq_left h

def optionLabelClampModel (len : Nat) : Nat := min len 200
def optionDescriptionClampModel (len : Nat) : Nat := min len 500

theorem optionClampModel_bounds (labelLen descLen : Nat) :
    optionLabelClampModel labelLen ≤ 200 ∧
      optionDescriptionClampModel descLen ≤ 500 := by
  unfold optionLabelClampModel optionDescriptionClampModel
  constructor
  · exact Nat.min_le_right _ _
  · exact Nat.min_le_right _ _

def skipAnswerTextModel (cancelled blank : Bool) (answer : String) : String :=
  if cancelled || blank then
    "The user skipped this question. Stop if the decision is required to proceed."
  else answer

theorem skipAnswerTextModel_cancelled (answer : String) :
    skipAnswerTextModel true false answer =
      "The user skipped this question. Stop if the decision is required to proceed." := by
  unfold skipAnswerTextModel; simp

theorem skipAnswerTextModel_blank (answer : String) :
    skipAnswerTextModel false true answer =
      "The user skipped this question. Stop if the decision is required to proceed." := by
  unfold skipAnswerTextModel; simp

theorem skipAnswerTextModel_answer (answer : String) :
    skipAnswerTextModel false false answer = answer := by
  unfold skipAnswerTextModel; simp

-- ─── Constants ──────────────────────────────────────────────────────────────

def QUESTION_TIMEOUT_SECONDS : Nat := 600
def QUESTION_MAX_CHARS : Nat := 2000
def QUESTION_MAX_OPTIONS : Nat := 6
def QUESTION_MAX_ANSWER_CHARS : Nat := 4000
def QUESTION_MAX_LABEL_CHARS : Nat := 200
def QUESTION_MAX_DESCRIPTION_CHARS : Nat := 500

theorem question_broker_constants :
    QUESTION_TIMEOUT_SECONDS = 600 ∧ QUESTION_MAX_CHARS = 2000 ∧
      QUESTION_MAX_OPTIONS = 6 ∧ QUESTION_MAX_ANSWER_CHARS = 4000 ∧
      QUESTION_MAX_LABEL_CHARS = 200 ∧ QUESTION_MAX_DESCRIPTION_CHARS = 500 := by decide

#guard (lookupBinding "s" (bindModel {} "s" "o").bindings).isSome == true
#guard (lookupBinding "s" (unbindModel (bindModel {} "s" "o") "s").bindings).isSome == false
#guard (cancelSessionPendings "s" [{requestId := "r", session := "s", owner := "s"},
  {requestId := "r2", session := "t", owner := "t"}]).length == 1
#guard askAdmissionModel false true true true false == .noClient
#guard askAdmissionModel true true false false true == .alreadyWaiting
#guard askAdmissionModel true false true false true == .emptyQuestion
#guard askAdmissionModel true false false true true == .tooLong
#guard askAdmissionModel true false false false false == .tooFewOptions
#guard askAdmissionModel true false false false true == .accepted
#guard answerAcceptedModel {session := "s"} "s" false false true == true
#guard answerAcceptedModel {session := "s", done := true} "s" true false false == false
#guard answerAcceptedModel {session := "s", allowOther := false} "s" false false false == false
#guard answerAcceptedModel {session := "s", allowOther := false} "t" true false false == false
#guard cleanQuestionLenModel 1 10 == some 10
#guard cleanQuestionLenModel 0 10 == none
#guard answerLengthClampModel 5000 == 4000
#guard skipAnswerTextModel true false "x" == "The user skipped this question. Stop if the decision is required to proceed."

end MachinaVerification.QuestionBroker
