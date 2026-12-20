import MachinaVerification.Basic

/-!
# Platform contract, questions, and config validation models

Pure models of:
- `machina/platform/contract.py`: canonical operation-name normalization and
  the core operation → live gateway method table (unknown names pass through).
- `machina/core/questions.py`: option cleanup cap/dedupe, question bounds,
  owner/session/turn authorization predicates, and allow-other answer rules.
- `machina/core/config.py`: configured-secret placeholder classification,
  reasoning-effort vocabulary normalization, and boolean string coercion.

Question future/event-loop persistence, FastAPI/RPC transport, config file
precedence/YAML/env loading, network/DB, and full enum/bounds tables beyond the
modeled helpers are unmodeled; conformance fixtures + repository tests cover
the real implementations.
-/

namespace MachinaVerification.Protocol

-- ─── Platform contract (`platform/contract.py`) ──────────────────────────────

def coreOperationPairs : List (String × String) :=
  [ ("agent.get", "agents.get"), ("agent.list", "agents.list"),
    ("approval.get", "approvals.get"), ("approval.list", "approvals.list"),
    ("approval.reply", "approvals.resolve"), ("artifact.get", "artifacts.get"),
    ("artifact.list", "artifacts.list"), ("config.get", "config.get"),
    ("config.set", "config.set"), ("model.list", "models.list"),
    ("permission.evaluate", "permissions.evaluate"), ("plugin.list", "platform.plugins"),
    ("provider.list", "providers.list"), ("session.create", "session.create"),
    ("session.delete", "session.delete"), ("session.get", "session.get"),
    ("session.interrupt", "prompt.cancel"), ("session.list", "session.list"),
    ("session.prompt", "prompt.submit"), ("session.compact", "context.compress"),
    ("skill.list", "skills.list"), ("tool.list", "tools.list"),
    ("workspace.get", "workspace.get"),
    ("acp.approval.resolve", "acp.resolvePermission"), ("acp.cancel", "acp.cancel"),
    ("acp.close", "acp.close"), ("acp.connect", "acp.connect"),
    ("acp.discover", "acp.discover"), ("acp.prompt", "acp.prompt.start"),
    ("fleet.overview", "fleet.overview"), ("ship.execute", "ship.execute"),
    ("ship.plan", "ship.plan"), ("team.me", "team.me"),
    ("trigger.approve", "triggers.approve"), ("trigger.list", "triggers.list"),
    ("trigger.reject", "triggers.reject"), ("worktree.list", "worktrees.list") ]

theorem coreOperationPairs_length : coreOperationPairs.length = 37 := rfl

def resolveOperationModel (name : String) : String :=
  match coreOperationPairs.find? (fun p => p.1 == name) with
  | some p => p.2
  | none => name

theorem resolveOperationModel_session_prompt :
    resolveOperationModel "session.prompt" = "prompt.submit" := rfl
theorem resolveOperationModel_approval_reply :
    resolveOperationModel "approval.reply" = "approvals.resolve" := rfl
theorem resolveOperationModel_identity :
    resolveOperationModel "config.get" = "config.get" := rfl
theorem resolveOperationModel_unknown_passthrough :
    resolveOperationModel "bogus.method" = "bogus.method" := rfl
theorem resolveOperationModel_passthrough_native :
    resolveOperationModel "prompt.submit" = "prompt.submit" := rfl

theorem CONTRACT_VERSION_model : "1.0" = "1.0" := rfl

theorem coreOperationPairs_targets_nonempty :
    coreOperationPairs.all (fun p => !p.2.isEmpty) = true := by decide

-- ─── Questions (`core/questions.py`) ────────────────────────────────────────

def MAX_QUESTION_CHARS : Nat := 2000
def MAX_OPTIONS : Nat := 6
def MAX_ANSWER_CHARS : Nat := 4000
def QUESTION_TIMEOUT_SECONDS : Nat := 600

theorem question_constants :
    MAX_QUESTION_CHARS = 2000 ∧ MAX_OPTIONS = 6 ∧
      MAX_ANSWER_CHARS = 4000 ∧ QUESTION_TIMEOUT_SECONDS = 600 := by decide

def questionTextValidModel (chars : Nat) : Bool :=
  chars > 0 && chars ≤ MAX_QUESTION_CHARS

theorem questionTextValid_bounds (chars : Nat) (h : questionTextValidModel chars = true) :
    1 ≤ chars ∧ chars ≤ 2000 := by
  unfold questionTextValidModel MAX_QUESTION_CHARS at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  omega

def cleanOptionLabelsModel (labels : List String) : List String :=
  (uniqueStrings (labels.filter (fun l => !l.isEmpty))).take MAX_OPTIONS

def optionsAcceptedModel (labels : List String) : Bool :=
  let distinct := uniqueStrings (labels.filter (fun l => !l.isEmpty))
  2 ≤ distinct.length

theorem cleanOptionLabelsModel_length_le (labels : List String) :
    (cleanOptionLabelsModel labels).length ≤ 6 := by
  unfold cleanOptionLabelsModel
  simp only [List.length_take, MAX_OPTIONS]
  exact Nat.min_le_left _ _

theorem optionsAcceptedModel_bounds (labels : List String)
    (h : optionsAcceptedModel labels = true) :
    2 ≤ (cleanOptionLabelsModel labels).length ∧
      (cleanOptionLabelsModel labels).length ≤ 6 := by
  unfold optionsAcceptedModel at h
  dsimp only at h
  simp only [decide_eq_true_eq] at h
  have hlen : 2 ≤ (uniqueStrings (labels.filter (fun l => !l.isEmpty))).length := h
  unfold cleanOptionLabelsModel
  have htake : (List.take MAX_OPTIONS
      (uniqueStrings (labels.filter (fun l => !l.isEmpty)))).length =
      min MAX_OPTIONS (uniqueStrings (labels.filter (fun l => !l.isEmpty))).length := by
    simp [List.length_take]
  rw [htake]
  constructor
  · apply Nat.le_min.mpr
    exact ⟨by decide, hlen⟩
  · have hm : min MAX_OPTIONS (uniqueStrings (labels.filter (fun l => !l.isEmpty))).length ≤
        MAX_OPTIONS := Nat.min_le_left _ _
    simpa [MAX_OPTIONS] using hm

structure PendingQuestion where
  ownerSession : String := ""
  session : String := ""
  done : Bool := false
  allowOther : Bool := true
  optionLabels : List String := []
  deriving DecidableEq, Repr

def pendingForOwnerModel (owner : String) (pending : List PendingQuestion) :
    List PendingQuestion :=
  pending.filter (fun p => p.ownerSession == owner && !p.done)

theorem pendingForOwnerModel_props (owner : String) (pending : List PendingQuestion)
    (p : PendingQuestion) (h : p ∈ pendingForOwnerModel owner pending) :
    p ∈ pending ∧ p.ownerSession = owner ∧ p.done = false := by
  unfold pendingForOwnerModel at h
  have hf := (List.mem_filter.mp h).2
  rw [Bool.and_eq_true_iff, beq_iff_eq] at hf
  have h1 := hf.1
  have h2 : (!p.done) = true := hf.2
  have hdone : p.done = false := by
    cases hd : p.done <;> simp_all
  exact ⟨(List.mem_filter.mp h).1, h1, hdone⟩

def canAnswerModel (ownerSession session : String) (pending : Option PendingQuestion) : Bool :=
  match pending with
  | none => false
  | some p =>
      p.ownerSession == ownerSession && p.session == session && !p.done

theorem canAnswerModel_props (owner session : String) (pending : Option PendingQuestion)
    (h : canAnswerModel owner session pending = true) :
    ∃ p, pending = some p ∧ p.ownerSession = owner ∧ p.session = session ∧ p.done = false := by
  unfold canAnswerModel at h
  cases pending with
  | none => simp at h
  | some p =>
      simp only [Bool.and_eq_true_iff, beq_iff_eq] at h
      have hdone : p.done = false := by
        cases hd : p.done <;> simp_all
      exact ⟨p, rfl, h.1.1, h.1.2, hdone⟩

def answerAcceptedModel (session : String) (pending : Option PendingQuestion)
    (cancelled blank : Bool) (cleaned : String) : Bool :=
  match pending with
  | none => false
  | some p =>
      p.session == session && !p.done &&
        (cancelled || blank || p.allowOther || p.optionLabels.contains cleaned)

theorem answerAcceptedModel_props (session : String) (pending : Option PendingQuestion)
    (cancelled blank : Bool) (cleaned : String)
    (h : answerAcceptedModel session pending cancelled blank cleaned = true) :
    ∃ p, pending = some p ∧ p.session = session ∧ p.done = false ∧
      (cancelled = true ∨ blank = true ∨ p.allowOther = true ∨
        p.optionLabels.contains cleaned = true) := by
  unfold answerAcceptedModel at h
  cases pending with
  | none => simp at h
  | some p =>
      simp only [Bool.and_eq_true_iff, beq_iff_eq, and_assoc] at h
      rcases h with ⟨hs, hdoneT, hor⟩
      have hdone : p.done = false := by
        cases hd : p.done <;> simp_all
      have hor' : cancelled = true ∨ blank = true ∨ p.allowOther = true ∨
          p.optionLabels.contains cleaned = true := by
        simp only [Bool.or_eq_true] at hor
        rcases hor with ((hc | hb) | ha) | hopt
        · exact Or.inl hc
        · exact Or.inr (Or.inl hb)
        · exact Or.inr (Or.inr (Or.inl ha))
        · exact Or.inr (Or.inr (Or.inr hopt))
      exact ⟨p, rfl, hs, hdone, hor'⟩

theorem answerAccepted_rejects_other_label (session : String) (p : PendingQuestion)
    (hs : p.session = session) (hd : p.done = false) (hallow : p.allowOther = false)
    (cancelled blank : Bool) (hc : cancelled = false) (hb : blank = false)
    (cleaned : String) (hnot : p.optionLabels.contains cleaned = false) :
    answerAcceptedModel session (some p) cancelled blank cleaned = false := by
  have hnotMem : cleaned ∉ p.optionLabels := by
    intro hm
    have hc' := List.contains_iff_mem.mpr hm
    rw [hnot] at hc'
    simp at hc'
  unfold answerAcceptedModel
  simp [hs, hd, hallow, hc, hb, hnotMem]

-- ─── Config validation helpers (`core/config.py`) ───────────────────────────

def placeholderSecrets : List String :=
  ["sk-or-...", "sk-...", "sk-ant-...", "gsk_",
   "replace-with-a-long-random-key", "replace-with-a-separate-long-random-key"]

def isConfiguredSecretModel (trimmed : String) : Bool :=
  !trimmed.isEmpty && !placeholderSecrets.contains trimmed

theorem isConfiguredSecretModel_nonempty_nonplaceholder (s : String)
    (hne : s ≠ "") (hp : placeholderSecrets.contains s = false) :
    isConfiguredSecretModel s = true := by
  have hmem : s ∉ placeholderSecrets := by
    intro hm
    have hc := List.contains_iff_mem.mpr hm
    rw [hp] at hc
    simp at hc
  unfold isConfiguredSecretModel
  simp [hne, hmem]

theorem isConfiguredSecretModel_empty : isConfiguredSecretModel "" = false := rfl

theorem isConfiguredSecretModel_placeholder (s : String)
    (hp : placeholderSecrets.contains s = true) :
    isConfiguredSecretModel s = false := by
  have hm := List.contains_iff_mem.mp hp
  unfold isConfiguredSecretModel
  simp [hm]

def reasoningUnsetEfforts : List String := ["", "none", "off", "default", "auto"]
def reasoningValidEfforts : List String := ["low", "medium", "high", "minimal", "xhigh", "max"]

def normalizeReasoningEffortModel (normalized : String) : Option String :=
  if reasoningUnsetEfforts.contains normalized then some ""
  else if reasoningValidEfforts.contains normalized then some normalized
  else none

theorem normalizeReasoningEffort_unset (s : String)
    (h : reasoningUnsetEfforts.contains s = true) :
    normalizeReasoningEffortModel s = some "" := by
  have hm := List.contains_iff_mem.mp h
  unfold normalizeReasoningEffortModel
  simp [hm]

theorem normalizeReasoningEffort_valid (s : String)
    (hnot : reasoningUnsetEfforts.contains s = false)
    (h : reasoningValidEfforts.contains s = true) :
    normalizeReasoningEffortModel s = some s := by
  have hmNot : s ∉ reasoningUnsetEfforts := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hnot] at hc; simp at hc
  have hm := List.contains_iff_mem.mp h
  unfold normalizeReasoningEffortModel
  simp [hmNot, hm]

theorem normalizeReasoningEffort_invalid (s : String)
    (hnot1 : reasoningUnsetEfforts.contains s = false)
    (hnot2 : reasoningValidEfforts.contains s = false) :
    normalizeReasoningEffortModel s = none := by
  have hm1 : s ∉ reasoningUnsetEfforts := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hnot1] at hc; simp at hc
  have hm2 : s ∉ reasoningValidEfforts := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hnot2] at hc; simp at hc
  unfold normalizeReasoningEffortModel
  simp [hm1, hm2]

def parseBoolStringModel (s : String) : Option Bool :=
  if s == "true" || s == "1" || s == "yes" || s == "on" then some true
  else if s == "false" || s == "0" || s == "no" || s == "off" then some false
  else none

theorem parseBoolString_true (s : String)
    (h : s = "true" ∨ s = "1" ∨ s = "yes" ∨ s = "on") :
    parseBoolStringModel s = some true := by
  rcases h with rfl | rfl | rfl | rfl <;> rfl

theorem parseBoolString_false (s : String)
    (h : s = "false" ∨ s = "0" ∨ s = "no" ∨ s = "off") :
    parseBoolStringModel s = some false := by
  rcases h with rfl | rfl | rfl | rfl <;> rfl

theorem parseBoolString_unknown (s : String) (h : s ≠ "true") (h2 : s ≠ "1")
    (h3 : s ≠ "yes") (h4 : s ≠ "on") (h5 : s ≠ "false") (h6 : s ≠ "0")
    (h7 : s ≠ "no") (h8 : s ≠ "off") :
    parseBoolStringModel s = none := by
  unfold parseBoolStringModel
  have e1 : (s == "true") = false := by simp [h]
  have e2 : (s == "1") = false := by simp [h2]
  have e3 : (s == "yes") = false := by simp [h3]
  have e4 : (s == "on") = false := by simp [h4]
  have e5 : (s == "false") = false := by simp [h5]
  have e6 : (s == "0") = false := by simp [h6]
  have e7 : (s == "no") = false := by simp [h7]
  have e8 : (s == "off") = false := by simp [h8]
  simp [e1, e2, e3, e4, e5, e6, e7, e8]

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard (coreOperationPairs.length == 37) == true
#guard resolveOperationModel "session.prompt" == "prompt.submit"
#guard resolveOperationModel "acp.approval.resolve" == "acp.resolvePermission"
#guard resolveOperationModel "worktree.list" == "worktrees.list"
#guard resolveOperationModel "unknown" == "unknown"
#guard questionTextValidModel 0 == false
#guard questionTextValidModel 2000 == true
#guard optionsAcceptedModel ["A"] == false
#guard optionsAcceptedModel ["A", "A"] == false
#guard optionsAcceptedModel ["A", "B", "C", "D", "E", "F", "G"] == true
#guard (cleanOptionLabelsModel ["A", "A", "B", "C", "D", "E", "F", "G"]).length == 6
#guard canAnswerModel "owner" "worker"
  (some { ownerSession := "owner", session := "worker" }) == true
#guard answerAcceptedModel "worker"
  (some { session := "worker", allowOther := false, optionLabels := ["Work"] })
  false false "Other" == false
#guard isConfiguredSecretModel "sk-real-key" == true
#guard isConfiguredSecretModel "sk-..." == false
#guard normalizeReasoningEffortModel "none" == some ""
#guard normalizeReasoningEffortModel "xhigh" == some "xhigh"
#guard normalizeReasoningEffortModel "bogus" == none
#guard parseBoolStringModel "yes" == some true
#guard parseBoolStringModel "maybe" == none

end MachinaVerification.Protocol
