import MachinaVerification.Basic

/-!
# Core runtime support deterministic kernels

Pure models of:
- `core/progress.py`: stagnation round coverage/no-bytes predicate and trailing
  K=3 stagnation decision.
- `core/models.py`: LLMResponse cache-hit/cache-source coherence correction.
- `core/model_response.py`: context-token fallback accounting.
- `core/session_service.py`: creation-validation precedence and initial-state
  presence rules.
- `core/deliverables.py`: extraction cap, basename matching, satisfied/unmet
  equivalence, scratch segment vocabulary.
- `core/retention.py`: positive-days pruning gate, batch/limit constants,
  preserved context types.
- `core/prompt.py` + `core/tool_views.py`: paged-tool preview limits, exempt
  append caps, page-refusal bound, upstream-truncation marker table.
- `core/tool_views.py` / `controller/wiring.py`: target keys and stagnation-
  eligible tool sets.
- `controller/triage.py`: ambiguous task classification resolution.
- `controller/complexity.py`: capped score contributions and direct/single/
  subagents level partition.
- `controller/preselect.py`: normalized-query token filtering bound.
- `core/serialization.py`: embedding-token optional parsing bound.

Database/model/provider IO, streaming, actual tokenization/regex classifiers,
filesystem checks/artifact storage, prompt rendering, session persistence, and
controller trace hooks are unmodeled; conformance fixtures + repository tests
cover them.
-/

namespace MachinaVerification.CoreSupport

-- ─── Progress/stagnation (`core/progress.py`) ───────────────────────────────

def roundStagnantModel (seenTargets : List String) (target : String) (newBytes : Nat) : Bool :=
  (if target == "" then true else seenTargets.contains target) && newBytes == 0

theorem roundStagnantModel_positive_bytes (seen : List String) (target : String)
    (bytes : Nat) (h : bytes > 0) : roundStagnantModel seen target bytes = false := by
  unfold roundStagnantModel
  have hb : (bytes == 0) = false := beq_eq_false_iff_ne.mpr (by omega)
  rw [hb]
  simp

theorem roundStagnantModel_empty_target (seen : List String) (bytes : Nat) (h : bytes = 0) :
    roundStagnantModel seen "" bytes = true := by
  unfold roundStagnantModel
  simp [h]

theorem roundStagnantModel_repeated_target (seen : List String) (target : String)
    (bytes : Nat) (hmem : seen.contains target = true) (hbytes : bytes = 0) :
    roundStagnantModel seen target bytes = true := by
  unfold roundStagnantModel
  rw [hbytes]
  simp only [beq_self_eq_true, Bool.and_true]
  by_cases h : (target == "") = true
  · simp [h]
  · simp [h]
    exact List.contains_iff_mem.mp hmem

def trailingStagnantModel (flags : List Bool) : Bool :=
  decide (3 ≤ flags.length) && (flags.reverse.take 3).all (fun b => b)

theorem trailingStagnantModel_short (flags : List Bool) (h : flags.length < 3) :
    trailingStagnantModel flags = false := by
  unfold trailingStagnantModel
  have hdec : decide (3 ≤ flags.length) = false := by simp; omega
  simp [hdec]

theorem trailingStagnantModel_iff (flags : List Bool) :
    trailingStagnantModel flags = true ↔
      3 ≤ flags.length ∧ (flags.reverse.take 3).all (fun b => b) = true := by
  unfold trailingStagnantModel
  simp only [Bool.and_eq_true, decide_eq_true_eq]

-- ─── LLMResponse cache coherence (`core/models.py`) ─────────────────────────

def cacheCoherenceModel (cacheHit : Bool) (cacheSource : String) : Bool × String :=
  if cacheHit && cacheSource == "none" then (true, "exact")
  else if !cacheHit && cacheSource != "none" then (true, cacheSource)
  else (cacheHit, cacheSource)

theorem cacheCoherenceModel_valid_values (cacheHit : Bool) :
    cacheCoherenceModel cacheHit "exact" = (true, "exact") ∧
      cacheCoherenceModel cacheHit "semantic" = (true, "semantic") ∧
      cacheCoherenceModel cacheHit "none" = (cacheHit, if cacheHit then "exact" else "none") := by
  cases cacheHit <;> decide

theorem cacheCoherenceModel_coherent (cacheHit : Bool) (cacheSource : String)
    (hsrc : cacheSource = "none" ∨ cacheSource = "exact" ∨ cacheSource = "semantic") :
    (cacheCoherenceModel cacheHit cacheSource).1 = true ↔
      (cacheCoherenceModel cacheHit cacheSource).2 ≠ "none" := by
  unfold cacheCoherenceModel
  rcases hsrc with rfl | rfl | rfl
  · by_cases h : cacheHit = true <;> simp [h]
  · by_cases h : cacheHit = true <;> simp [h]
  · by_cases h : cacheHit = true <;> simp [h]

-- ─── Context token fallback (`core/model_response.py`) ──────────────────────

def effectiveContextTokensModel (usageContext promptTokens completionTokens gateRequestTokens : Nat) :
    Nat :=
  if usageContext != 0 then usageContext
  else if promptTokens != 0 then promptTokens + completionTokens
  else gateRequestTokens

theorem effectiveContextTokensModel_usage (u p c g : Nat) (h : u ≠ 0) :
    effectiveContextTokensModel u p c g = u := by
  unfold effectiveContextTokensModel
  have hb : (u != 0) = true := bne_iff_ne.mpr h
  simp [hb]

theorem effectiveContextTokensModel_prompt (p c g : Nat) (h : p ≠ 0) :
    effectiveContextTokensModel 0 p c g = p + c := by
  unfold effectiveContextTokensModel
  have hp : (p != 0) = true := bne_iff_ne.mpr h
  simp [hp]

theorem effectiveContextTokensModel_gate (c g : Nat) :
    effectiveContextTokensModel 0 0 c g = g := by
  unfold effectiveContextTokensModel; simp

-- ─── Session creation validation (`core/session_service.py`) ────────────────

inductive SessionCreateValidation where
  | ok
  | unknownEmotion
  | unknownProvider
  | invalidModel
  deriving DecidableEq, Repr

def validateSessionCreateModel (emotionBad providerBad modelBad : Bool) :
    SessionCreateValidation :=
  if emotionBad then .unknownEmotion
  else if providerBad then .unknownProvider
  else if modelBad then .invalidModel
  else .ok

theorem validateSessionCreateModel_ok_iff (e p m : Bool) :
    validateSessionCreateModel e p m = .ok ↔ e = false ∧ p = false ∧ m = false := by
  unfold validateSessionCreateModel
  by_cases h1 : e = true <;> by_cases h2 : p = true <;> by_cases h3 : m = true <;> simp_all

theorem validateSessionCreateModel_emotion_precedence (p m : Bool) :
    validateSessionCreateModel true p m = .unknownEmotion := by
  unfold validateSessionCreateModel; simp

theorem validateSessionCreateModel_provider_precedence (m : Bool) :
    validateSessionCreateModel false true m = .unknownProvider := by
  unfold validateSessionCreateModel; simp

theorem validateSessionCreateModel_model (m : Bool) (h : m = true) :
    validateSessionCreateModel false false m = .invalidModel := by
  unfold validateSessionCreateModel; simp [h]

def initialStateFieldsModel (emotionPresent rootPresent : Bool) : List String :=
  (if emotionPresent then ["emotion"] else []) ++
    (if rootPresent then ["desktop_workspace_root"] else [])

theorem initialStateFieldsModel_none :
    initialStateFieldsModel false false = [] := by decide

theorem initialStateFieldsModel_length_le (e r : Bool) :
    (initialStateFieldsModel e r).length ≤ 2 := by
  unfold initialStateFieldsModel
  by_cases he : e = true <;> by_cases hr : r = true <;> simp [he, hr]

theorem initialStateFieldsModel_emotion (r : Bool) :
    "emotion" ∈ initialStateFieldsModel true r := by
  unfold initialStateFieldsModel
  cases r <;> simp

-- ─── Deliverables (`core/deliverables.py`) ──────────────────────────────────

def deliverableCapModel {α : Type} (specs : List α) : List α := specs.take 8

theorem deliverableCapModel_length_le {α : Type} (specs : List α) :
    (deliverableCapModel specs).length ≤ 8 := by
  unfold deliverableCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem deliverableCapModel_le_input {α : Type} (specs : List α) :
    (deliverableCapModel specs).length ≤ specs.length := by
  unfold deliverableCapModel
  simp only [List.length_take]
  exact Nat.min_le_right _ _

def basenameMatchesModel (writeName specName : String) : Bool := writeName == specName

theorem basenameMatchesModel_iff (writeName specName : String) :
    basenameMatchesModel writeName specName = true ↔ writeName = specName := by
  unfold basenameMatchesModel; simp [beq_iff_eq]

def satisfiedModel (statuses : List String) : Bool :=
  statuses.all (fun s => s == "satisfied")

def unmetModel (statuses : List String) : List String :=
  statuses.filter (fun s => s != "satisfied")

theorem satisfiedModel_iff_no_unmet (statuses : List String) :
    satisfiedModel statuses = true ↔ unmetModel statuses = [] := by
  unfold satisfiedModel unmetModel
  rw [List.filter_eq_nil_iff]
  constructor
  · intro h s hs
    have h1 := List.all_eq_true.mp h s hs
    simpa [beq_iff_eq] using h1
  · intro h
    apply List.all_eq_true.mpr
    intro s hs
    have hne := h s hs
    simpa [bne_iff_ne, beq_iff_eq] using hne

def scratchSegments : List String := ["scratch", ".scratch", "tmp", "temp", ".tmp"]

theorem scratchSegments_membership :
    scratchSegments.contains "scratch" = true ∧
      scratchSegments.contains "temp" = true ∧
      scratchSegments.contains "src" = false := by decide

-- ─── Retention (`core/retention.py`) ────────────────────────────────────────

def retentionEnabledModel (days : Int) : Bool := decide (0 < days)

theorem retentionEnabledModel_props (days : Int) (h : retentionEnabledModel days = true) :
    0 < days := by
  unfold retentionEnabledModel at h
  exact of_decide_eq_true h

theorem retentionEnabledModel_zero : retentionEnabledModel 0 = false := by decide

def preservedContextTypes : List String := ["compression_summary", "document"]

theorem retained_context_preserved :
    preservedContextTypes.contains "compression_summary" = true ∧
      preservedContextTypes.contains "document" = true ∧
      preservedContextTypes.contains "text" = false := by decide

def RETENTION_CONTEXT_BATCH : Nat := 1000
def RETENTION_CONTEXT_MAX_BATCHES : Nat := 20

theorem retention_constants :
    RETENTION_CONTEXT_BATCH = 1000 ∧ RETENTION_CONTEXT_MAX_BATCHES = 20 := by decide

-- ─── Prompt/tool-view limits (`core/prompt.py`, `core/tool_views.py`) ───────

def pagedPreviewTools : List String :=
  ["skill_read", "skill_resource", "harness_status", "harness_catalog",
   "search_documents", "artifact_read", "artifact_search", "artifact_describe",
   "browser_verify", "web_verify", "computer"]

def toolMessageLimitModel (toolName : String) : Nat :=
  if pagedPreviewTools.contains toolName then 9000 else 1000

theorem toolMessageLimitModel_paged :
    toolMessageLimitModel "skill_read" = 9000 ∧
      toolMessageLimitModel "artifact_read" = 9000 ∧
      toolMessageLimitModel "browser_verify" = 9000 := by decide

theorem toolMessageLimitModel_default :
    toolMessageLimitModel "terminal" = 1000 ∧ toolMessageLimitModel "" = 1000 := by decide

def appendLimitModel (baseLimit pageLimit : Nat) (exempt : Bool) : Nat :=
  if exempt then max baseLimit pageLimit else baseLimit

theorem appendLimitModel_ge_base (baseLimit pageLimit : Nat) (exempt : Bool) :
    baseLimit ≤ appendLimitModel baseLimit pageLimit exempt := by
  unfold appendLimitModel
  by_cases h : exempt = true
  · rw [ite_eq_left h]
    exact Nat.le_max_left _ _
  · have hf : exempt = false := by cases exempt <;> simp_all
    rw [ite_eq_right (by simpa using hf)]
    exact Nat.le_refl _

def pageRefusalModel {α : Type} (limit : Nat) (marker : List α) : List α :=
  marker.take limit

theorem pageRefusalModel_length_le {α : Type} (limit : Nat) (marker : List α) :
    (pageRefusalModel limit marker).length ≤ limit := by
  unfold pageRefusalModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def upstreamMarkerTool (toolName : String) : Bool :=
  toolName == "terminal" || toolName == "read_file" || toolName == "learn_directory"

def upstreamTruncatedModel (toolName : String) (markerPresent : Bool) : Bool :=
  if upstreamMarkerTool toolName then markerPresent else false

theorem upstreamTruncatedModel_unknown_false (markerPresent : Bool) :
    upstreamTruncatedModel "web_search" markerPresent = false := by
  unfold upstreamTruncatedModel upstreamMarkerTool; simp

theorem upstreamTruncatedModel_listed_iff (markerPresent : Bool) :
    upstreamTruncatedModel "terminal" markerPresent = markerPresent := by
  unfold upstreamTruncatedModel upstreamMarkerTool; simp

def REDUCER_EXEMPT_LIST : List String :=
  ["skill_read", "skill_resource", "harness_status", "search_documents",
   "artifact_read", "artifact_search", "artifact_describe"]

def PAGE_REFUSAL_TOOLS : List String := ["artifact_read", "artifact_search"]

theorem tool_view_vocabularies :
    REDUCER_EXEMPT_LIST.contains "skill_read" = true ∧
      REDUCER_EXEMPT_LIST.contains "terminal" = false ∧
      PAGE_REFUSAL_TOOLS.contains "artifact_read" = true ∧
      PAGE_REFUSAL_TOOLS.contains "terminal" = false := by decide

def STAGNATION_ELIGIBLE : List String :=
  ["session_recall", "session_recall_window", "recall", "search_documents",
   "search_files", "skill_list", "web_search", "web_extract", "web_research",
   "web_crawl", "harness_status", "list_agents"]

def RESULT_KEYED_TOOLS : List String := ["harness_status", "list_agents", "skill_list"]

theorem stagnation_vocabularies :
    STAGNATION_ELIGIBLE.contains "web_extract" = true ∧
      STAGNATION_ELIGIBLE.contains "write_file" = false ∧
      RESULT_KEYED_TOOLS.contains "harness_status" = true ∧
      RESULT_KEYED_TOOLS.contains "web_search" = false := by decide

-- ─── Controller triage/complexity/preselect ─────────────────────────────────

def TASK_CLASSES : List String :=
  ["conversational", "explain", "learn-directory", "review-readonly",
   "debug", "implement", "ambiguous"]

def validNonAmbiguousModel (c : String) : Bool :=
  TASK_CLASSES.contains c && c != "ambiguous"

def resolveTaskModel (label : String) (activeClass : Option String)
    (defaultClass : Option String) : String :=
  if label != "ambiguous" then label
  else
    match activeClass with
    | some a => if validNonAmbiguousModel a then a else
        match defaultClass with
        | some d => if validNonAmbiguousModel d then d else "ambiguous"
        | none => "ambiguous"
    | none =>
        match defaultClass with
        | some d => if validNonAmbiguousModel d then d else "ambiguous"
        | none => "ambiguous"

theorem resolveTaskModel_nonambiguous (label : String) (a d : Option String)
    (h : label ≠ "ambiguous") : resolveTaskModel label a d = label := by
  unfold resolveTaskModel
  have hb : (label != "ambiguous") = true := bne_iff_ne.mpr h
  simp [hb]

theorem resolveTaskModel_active (a : String) (d : Option String)
    (h : validNonAmbiguousModel a = true) :
    resolveTaskModel "ambiguous" (some a) d = a := by
  unfold resolveTaskModel
  simp [h]

theorem resolveTaskModel_default (d : String) (h : validNonAmbiguousModel d = true) :
    resolveTaskModel "ambiguous" none (some d) = d := by
  unfold resolveTaskModel
  simp [h]

theorem resolveTaskModel_fallback :
    resolveTaskModel "ambiguous" none none = "ambiguous" := by
  unfold resolveTaskModel; simp

theorem resolveTaskModel_invalid_active_uses_default :
    resolveTaskModel "ambiguous" (some "bogus") (some "debug") = "debug" := by
  unfold resolveTaskModel validNonAmbiguousModel TASK_CLASSES; decide

theorem resolveTaskModel_invalid_active_and_default :
    resolveTaskModel "ambiguous" (some "bogus") (some "ambiguous") = "ambiguous" := by
  unfold resolveTaskModel validNonAmbiguousModel TASK_CLASSES; decide

def levelModel (score : Nat) : String :=
  if score ≤ 0 then "direct"
  else if score ≥ 5 then "subagents"
  else "single"

theorem levelModel_props (score : Nat) :
    (levelModel score = "direct" ↔ score = 0) ∧
      (levelModel score = "subagents" ↔ score ≥ 5) ∧
      (levelModel score = "single" ↔ 1 ≤ score ∧ score ≤ 4) := by
  unfold levelModel
  by_cases h0 : score = 0
  · subst h0; decide
  · by_cases h5 : score ≥ 5
    · have hpos : ¬ score ≤ 0 := by omega
      simp [hpos, h5, h0]
      omega
    · have hpos : ¬ score ≤ 0 := by omega
      have hnot5 : ¬ score ≥ 5 := h5
      simp [hpos, hnot5, h0]
      omega

def scoreContributionModel (classWeight filesHit errorsHit repoFilesBonus repoLocBonus
    rediscoveryBonus multiFileBonus heavyRewriteBonus : Nat) : Nat :=
  classWeight + filesHit + errorsHit + repoFilesBonus + repoLocBonus +
    rediscoveryBonus + multiFileBonus + heavyRewriteBonus

def fileCapModel (n : Nat) : Nat := min n 3
def errorCapModel (n : Nat) : Nat := min n 4

theorem fileCapModel_le_three (n : Nat) : fileCapModel n ≤ 3 := by
  unfold fileCapModel; exact Nat.min_le_right _ _

theorem errorCapModel_le_four (n : Nat) : errorCapModel n ≤ 4 := by
  unfold errorCapModel; exact Nat.min_le_right _ _

def repoFileBonusModel (files : Nat) : Nat :=
  if files ≥ 500 then 2 else if files ≥ 100 then 1 else 0

def repoLocBonusModel (loc : Nat) : Nat :=
  if loc ≥ 50000 then 2 else if loc ≥ 10000 then 1 else 0

theorem repoBonusModel_le_two (files loc : Nat) :
    repoFileBonusModel files ≤ 2 ∧ repoLocBonusModel loc ≤ 2 := by
  have hf : repoFileBonusModel files ≤ 2 := by
    unfold repoFileBonusModel
    by_cases h1 : files ≥ 500
    · simp [h1]
    · by_cases h2 : files ≥ 100 <;> simp [h1, h2]
  have hl : repoLocBonusModel loc ≤ 2 := by
    unfold repoLocBonusModel
    by_cases h1 : loc ≥ 50000
    · simp [h1]
    · by_cases h2 : loc ≥ 10000 <;> simp [h1, h2]
  exact ⟨hf, hl⟩

def normalizeQueryTokensModel (tokens : List String) : List String :=
  tokens.filter (fun t => t != "")

theorem normalizeQueryTokensModel_length_le (tokens : List String) :
    (normalizeQueryTokensModel tokens).length ≤ tokens.length := by
  unfold normalizeQueryTokensModel
  exact List.length_filter_le _ _

theorem normalizeQueryTokensModel_subset (tokens : List String) (t : String)
    (h : t ∈ normalizeQueryTokensModel tokens) : t ∈ tokens := by
  unfold normalizeQueryTokensModel at h
  exact (List.mem_filter.mp h).1

-- ─── Serialization token parsing (`core/serialization.py`) ──────────────────

def parseEmbeddingTokensModel : List (Option Nat) → List Nat
  | [] => []
  | none :: rest => parseEmbeddingTokensModel rest
  | some n :: rest => n :: parseEmbeddingTokensModel rest

theorem parseEmbeddingTokensModel_length_le (tokens : List (Option Nat)) :
    (parseEmbeddingTokensModel tokens).length ≤ tokens.length := by
  induction tokens with
  | nil => simp [parseEmbeddingTokensModel]
  | cons t rest ih =>
      cases t with
      | none => simp [parseEmbeddingTokensModel]; omega
      | some n => simp [parseEmbeddingTokensModel]; omega

#guard roundStagnantModel ["a"] "a" 0 == true
#guard roundStagnantModel ["a"] "b" 0 == false
#guard roundStagnantModel ["a"] "a" 5 == false
#guard trailingStagnantModel [true, true, true] == true
#guard trailingStagnantModel [true, true, false] == false
#guard trailingStagnantModel [true, true] == false
#guard cacheCoherenceModel true "none" == (true, "exact")
#guard cacheCoherenceModel false "semantic" == (true, "semantic")
#guard effectiveContextTokensModel 0 10 2 99 == 12
#guard effectiveContextTokensModel 0 0 2 99 == 99
#guard validateSessionCreateModel false true true == .unknownProvider
#guard (deliverableCapModel [1,2,3,4,5,6,7,8,9]).length == 8
#guard basenameMatchesModel "a.txt" "a.txt" == true
#guard satisfiedModel ["satisfied", "satisfied"] == true
#guard satisfiedModel ["satisfied", "missing"] == false
#guard (unmetModel ["satisfied", "missing"]).length == 1
#guard retentionEnabledModel 3 == true
#guard retentionEnabledModel 0 == false
#guard toolMessageLimitModel "skill_read" == 9000
#guard toolMessageLimitModel "terminal" == 1000
#guard appendLimitModel 1000 4000 true == 4000
#guard appendLimitModel 9000 4000 true == 9000
#guard upstreamTruncatedModel "terminal" true == true
#guard upstreamTruncatedModel "web_search" true == false
#guard resolveTaskModel "debug" none none == "debug"
#guard resolveTaskModel "ambiguous" none (some "implement") == "implement"
#guard resolveTaskModel "ambiguous" (some "bogus") none == "ambiguous"
#guard levelModel 0 == "direct"
#guard levelModel 4 == "single"
#guard levelModel 5 == "subagents"
#guard normalizeQueryTokensModel ["a", "", "b"] == ["a", "b"]
#guard parseEmbeddingTokensModel [some 1, none, some 2] == [1, 2]

end MachinaVerification.CoreSupport
