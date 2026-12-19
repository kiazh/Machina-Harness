import MachinaVerification.Basic

/-!
# Deterministic routing, playbook, and task-descriptor models

Pure models of the token-free routing decision layer:
- `machina/core/agent_routing.py`: family/trigger score arithmetic (6 per
  matching trigger, capped at 18; family hit 10; core tie-break 1 vs 0).
- `machina/core/capability_router.py`: ordered dedupe/add tools, route table
  profiles (read-only profiles never include `write_file`), base-confidence
  formula/clamping, clarification-branch precedence, ambiguous suppression and
  bounded confidence.
- `machina/core/playbooks.py`: task-class to playbook mapping and subclass
  priority.
- `machina/core/intent.py` + `task_descriptor.py`: sticky constraint merge with
  explicit release, operation-scope rules.
- `machina/core/routing/router.py`: context-fit buckets, eligible-route
  filtering (availability/transport/fit/local-only), free-session route
  filtering, auto worker-count rules, version-key padding and tier budgets.

Regex classifiers, live provider catalogs, cost floats/network, model
inventory files, and actual provider execution are unmodeled; conformance
fixtures + repository tests exercise the real Python helpers.
-/

namespace MachinaVerification.Routing

-- ─── Ordered dedupe / add helpers ───────────────────────────────────────────

theorem mem_uniqueStrings_intro {x : String} {xs : List String}
    (h : x ∈ xs) : x ∈ uniqueStrings xs := by
  unfold uniqueStrings
  have aux : ∀ (ys : List String) (acc : List String),
      x ∈ acc ∨ x ∈ ys →
      x ∈ ys.foldl (fun acc v => if acc.contains v then acc else acc ++ [v]) acc := by
    intro ys
    induction ys with
    | nil =>
        intro acc h
        rcases h with ha | hy
        · exact ha
        · simp at hy
    | cons y ys ih =>
        intro acc h
        rcases h with ha | hy
        · have hstep : x ∈ (if acc.contains y then acc else acc ++ [y]) := by
            by_cases hc : acc.contains y = true
            · rw [ite_eq_left hc]; exact ha
            · rw [ite_eq_right hc]; simp [ha]
          exact ih _ (Or.inl hstep)
        · simp only [List.mem_cons] at hy
          rcases hy with hxy | hys
          · have hstep : x ∈ (if acc.contains y then acc else acc ++ [y]) := by
              by_cases hc : acc.contains y = true
              · rw [ite_eq_left hc]
                have hmem := List.contains_iff_mem.mp hc
                rwa [← hxy] at hmem
              · rw [ite_eq_right hc]
                simp [hxy]
            exact ih _ (Or.inl hstep)
          · exact ih _ (Or.inr hys)
  exact aux xs [] (Or.inr h)

def dedupeNonEmpty (xs : List String) : List String :=
  uniqueStrings (xs.filter (fun s => s != ""))

theorem dedupeNonEmpty_subset {x : String} {xs : List String}
    (h : x ∈ dedupeNonEmpty xs) : x ∈ xs := by
  unfold dedupeNonEmpty at h
  exact (List.mem_filter.mp (mem_uniqueStrings h)).1

theorem dedupeNonEmpty_mem {x : String} {xs : List String}
    (hx : x ∈ xs) (hne : x ≠ "") : x ∈ dedupeNonEmpty xs := by
  unfold dedupeNonEmpty
  apply mem_uniqueStrings_intro
  rw [List.mem_filter]
  refine ⟨hx, ?_⟩
  simp [hne]

theorem dedupeNonEmpty_no_empty {xs : List String} :
    "".contains "" = true → "" ∉ dedupeNonEmpty xs := by
  intro _ h
  have hmem := (List.mem_filter.mp (mem_uniqueStrings h)).2
  simp at hmem

def addTools (tools names : List String) : List String :=
  dedupeNonEmpty (tools ++ names)

theorem addTools_preserves {t : String} {tools names : List String}
    (h : t ∈ tools) (hne : t ≠ "") : t ∈ addTools tools names := by
  apply dedupeNonEmpty_mem
  · exact List.mem_append_left names h
  · exact hne

theorem addTools_added {t : String} {tools names : List String}
    (h : t ∈ names) (hne : t ≠ "") : t ∈ addTools tools names := by
  apply dedupeNonEmpty_mem
  · exact List.mem_append_right tools h
  · exact hne

theorem addTools_subset {t : String} {tools names : List String}
    (h : t ∈ addTools tools names) : t ∈ tools ∨ t ∈ names := by
  have hmem := dedupeNonEmpty_subset h
  exact List.mem_append.mp hmem

-- ─── Capability route profiles and base confidence ──────────────────────────

structure Profile where
  tools : List String := []
  skills : List String := []
  agent : String := "harness"
  deriving DecidableEq, Repr

def routeProfile : String → Profile
  | "bug-fix" => { tools := ["search_files", "read_file", "terminal", "write_file"] }
  | "feature" => { tools := ["read_file", "search_files", "write_file", "terminal"] }
  | "refactor" => { tools := ["read_file", "search_files", "write_file", "terminal"] }
  | "perf" => { tools := ["read_file", "search_files", "terminal", "write_file"] }
  | "review" => { tools := ["read_file", "search_files"], agent := "code-reviewer" }
  | "research" => { tools := ["web_search", "web_extract", "read_file", "write_file"], agent := "researcher" }
  | "explore" => { tools := ["list_files", "search_files", "read_file"], agent := "code-explorer" }
  | "complex" => { tools := ["read_file", "search_files", "write_file", "terminal", "delegate"] }
  | "design" =>
      { tools := ["read_file", "write_file", "skill_read", "browser_verify", "web_verify"],
        skills := ["web-frontend"] }
  | "web" =>
      { tools := ["web_extract", "web_browse", "browser_verify", "write_file"],
        agent := "researcher" }
  | "self-config" =>
      { tools := ["config_get", "config_set", "harness_status", "harness_catalog",
          "mcp_connect", "skill_learn", "repo_stage", "terminal"] }
  | _ => {}

theorem review_profile_readonly :
    (routeProfile "review").tools = ["read_file", "search_files"] ∧
      (routeProfile "review").agent = "code-reviewer" := by
  constructor <;> rfl

theorem explore_profile_readonly :
    (routeProfile "explore").tools = ["list_files", "search_files", "read_file"] ∧
      (routeProfile "explore").agent = "code-explorer" := by
  constructor <;> rfl

theorem research_profile_agent :
    (routeProfile "research").agent = "researcher" := rfl

theorem design_profile_skills :
    (routeProfile "design").skills = ["web-frontend"] := rfl

theorem read_only_profiles_no_write :
    (routeProfile "review").tools.contains "write_file" = false ∧
      (routeProfile "explore").tools.contains "write_file" = false := by
  decide

theorem default_profile_empty : (routeProfile "unknown-playbook").tools = [] := rfl

/-- Clamp to 98 hundredths (the Python `min(0.98, ...)` cap). -/
def clamp98 (s : Nat) : Nat := if s > 98 then 98 else s

theorem clamp98_le (s : Nat) : clamp98 s ≤ 98 := by
  unfold clamp98
  split <;> omega

theorem clamp98_mono {a b : Nat} (h : a ≤ b) : clamp98 a ≤ clamp98 b := by
  unfold clamp98
  split <;> split <;> omega

/-- `_base_confidence` in hundredths: class base, +12 playbook, +4 families,
-8 unresolved task family, clamped to 98. -/
def baseConfidenceModel (taskClass : String) (hasPlaybook hasFamilies unresolvedTaskFamily : Bool) :
    Nat :=
  let base :=
    match taskClass with
    | "debug" => 78
    | "implement" => 74
    | "review-readonly" => 74
    | "learn-directory" => 74
    | "ambiguous" => 28
    | "explain" => 18
    | "conversational" => 8
    | _ => 25
  let s0 := base + (if hasPlaybook then 12 else 0) + (if hasFamilies then 4 else 0)
  let s1 := if unresolvedTaskFamily then s0 - 8 else s0
  clamp98 s1

theorem baseConfidenceModel_le_98 (taskClass : String) (bp bf bu : Bool) :
    baseConfidenceModel taskClass bp bf bu ≤ 98 := by
  unfold baseConfidenceModel
  exact clamp98_le _

theorem baseConfidenceModel_playbook_mono (taskClass : String) (bf bu : Bool) :
    baseConfidenceModel taskClass false bf bu ≤ baseConfidenceModel taskClass true bf bu := by
  unfold baseConfidenceModel
  cases bf <;> cases bu <;>
    simp only [Bool.false_eq_true, ite_false, ite_true] <;>
    apply clamp98_mono <;> split <;> omega

theorem baseConfidenceModel_families_mono (taskClass : String) (bp bu : Bool) :
    baseConfidenceModel taskClass bp false bu ≤ baseConfidenceModel taskClass bp true bu := by
  unfold baseConfidenceModel
  cases bp <;> cases bu <;>
    simp only [Bool.false_eq_true, ite_false, ite_true] <;>
    apply clamp98_mono <;> split <;> omega

theorem baseConfidenceModel_unresolved_le (taskClass : String) (bp bf : Bool) :
    baseConfidenceModel taskClass bp bf true ≤ baseConfidenceModel taskClass bp bf false := by
  unfold baseConfidenceModel
  cases bp <;> cases bf <;>
    simp only [Bool.false_eq_true, ite_false, ite_true] <;>
    apply clamp98_mono <;> split <;> omega

theorem baseConfidenceModel_debug_full :
    baseConfidenceModel "debug" true true false = 94 := rfl

theorem baseConfidenceModel_debug_unresolved :
    baseConfidenceModel "debug" true true true = 86 := rfl

theorem baseConfidenceModel_default_playbook :
    baseConfidenceModel "other" true false false = 37 := rfl

theorem baseConfidenceModel_empty_chat :
    baseConfidenceModel "conversational" false false true = 0 := rfl

/-- Clarification branch order from `_clarification`. -/
inductive ClarifyKind where
  | destructiveUntargeted
  | readOnlyConflict
  | ambiguousFixNoObject
  | reviewMutation
  | actionNoObject
  | ambiguousShort
  | none
  deriving DecidableEq, Repr

def clarifyKindModel (destructiveUntargeted readOnlyConflict ambiguousFixNoObject
    reviewMutation actionHintNoObject ambiguousNoPlaybookShort : Bool) : ClarifyKind :=
  if destructiveUntargeted then .destructiveUntargeted
  else if readOnlyConflict then .readOnlyConflict
  else if ambiguousFixNoObject then .ambiguousFixNoObject
  else if reviewMutation then .reviewMutation
  else if actionHintNoObject then .actionNoObject
  else if ambiguousNoPlaybookShort then .ambiguousShort
  else .none

theorem clarify_destructive_precedence (conflict fixMut reviewMut actionNoObj ambShort : Bool) :
    clarifyKindModel true conflict fixMut reviewMut actionNoObj ambShort = .destructiveUntargeted := by
  unfold clarifyKindModel
  simp

theorem clarify_none_when_no_signals :
    clarifyKindModel false false false false false false = .none := rfl

theorem clarify_readonly_conflict_before_ambiguous (fixMut reviewMut actionNoObj ambShort : Bool) :
    clarifyKindModel false true fixMut reviewMut actionNoObj ambShort = .readOnlyConflict := by
  unfold clarifyKindModel
  simp

def ambiguousTools (readReference : Bool) : List String :=
  if readReference then ["read_file", "search_files"] else []

def ambiguousScope (readReference : Bool) : String :=
  if readReference then "read-only" else "unknown"

theorem ambiguousTools_no_write (readReference : Bool) :
    (ambiguousTools readReference).contains "write_file" = false := by
  cases readReference <;> decide

theorem ambiguousTools_eq (readReference : Bool) :
    ambiguousTools readReference =
      (if readReference then ["read_file", "search_files"] else []) := rfl

-- ─── Agent specialty scoring (`agent_routing.py`) ───────────────────────────

def triggerScoreModel (hits : Nat) : Nat :=
  if 6 * hits ≥ 18 then 18 else 6 * hits

theorem triggerScoreModel_le_18 (hits : Nat) : triggerScoreModel hits ≤ 18 := by
  unfold triggerScoreModel
  split <;> omega

theorem triggerScoreModel_zero : triggerScoreModel 0 = 0 := rfl

theorem triggerScoreModel_saturates {hits : Nat} (h : 3 ≤ hits) :
    triggerScoreModel hits = 18 := by
  unfold triggerScoreModel
  have : 6 * hits ≥ 18 := by omega
  simp [this]

theorem triggerScoreModel_mono {a b : Nat} (h : a ≤ b) :
    triggerScoreModel a ≤ triggerScoreModel b := by
  unfold triggerScoreModel
  split <;> split <;> omega

structure AgentScore where
  total : Nat := 0
  familyHits : Nat := 0
  trigger : Nat := 0
  coreTiebreak : Nat := 0
  deriving DecidableEq, Repr

def scoreAgentModel (familyHits triggerMatches : Nat) (core : Bool) : AgentScore :=
  { total := familyHits * 10 + triggerScoreModel triggerMatches,
    familyHits := familyHits,
    trigger := triggerScoreModel triggerMatches,
    coreTiebreak := if core then 1 else 0 }

theorem scoreAgentModel_total_exact (f t : Nat) (core : Bool) :
    (scoreAgentModel f t core).total = f * 10 + triggerScoreModel t := rfl

theorem scoreAgentModel_trigger_le (f t : Nat) (core : Bool) :
    (scoreAgentModel f t core).trigger ≤ 18 :=
  triggerScoreModel_le_18 t

theorem scoreAgentModel_total_le (f t : Nat) (core : Bool) :
    (scoreAgentModel f t core).total ≤ f * 10 + 18 := by
  change f * 10 + triggerScoreModel t ≤ f * 10 + 18
  have h := triggerScoreModel_le_18 t
  omega

theorem scoreAgentModel_core_tiebreak_true (f t : Nat) :
    (scoreAgentModel f t true).coreTiebreak = 1 := rfl

theorem scoreAgentModel_core_tiebreak_false (f t : Nat) :
    (scoreAgentModel f t false).coreTiebreak = 0 := rfl

theorem scoreAgentModel_family_dominates_trigger (f1 f2 t1 : Nat) (core : Bool)
    (hf : f1 + 2 ≤ f2) : (scoreAgentModel f1 t1 core).total ≤ f2 * 10 := by
  change f1 * 10 + triggerScoreModel t1 ≤ f2 * 10
  have h1 := triggerScoreModel_le_18 t1
  omega

-- ─── Task-descriptor constraint/scope kernels ───────────────────────────────

def mergeConstraintsModel (prior stated released : List String) : List String :=
  (uniqueStrings (prior ++ stated)).filter (fun c => !released.contains c)

theorem mergeConstraintsModel_excludes_released {prior stated released : List String} {c : String}
    (h : c ∈ mergeConstraintsModel prior stated released) : c ∉ released := by
  unfold mergeConstraintsModel at h
  have hf := List.mem_filter.mp h
  intro hm
  have hc := List.contains_iff_mem.mpr hm
  have hnot := hf.2
  rw [hc] at hnot
  simp at hnot

theorem mergeConstraintsModel_subset {prior stated released : List String} {c : String}
    (h : c ∈ mergeConstraintsModel prior stated released) : c ∈ prior ∨ c ∈ stated := by
  unfold mergeConstraintsModel at h
  have hf := List.mem_filter.mp h
  exact List.mem_append.mp (mem_uniqueStrings hf.1)

theorem mergeConstraintsModel_includes_prior {prior stated released : List String} {c : String}
    (hp : c ∈ prior) (hr : c ∉ released) :
    c ∈ mergeConstraintsModel prior stated released := by
  unfold mergeConstraintsModel
  rw [List.mem_filter]
  refine ⟨mem_uniqueStrings_intro (List.mem_append_left stated hp), ?_⟩
  have hf : released.contains c = false := by
    cases hc : released.contains c
    · rfl
    · exact False.elim (hr (List.contains_iff_mem.mp hc))
  simpa [hf] using hr

theorem mergeConstraintsModel_includes_stated {prior stated released : List String} {c : String}
    (hs : c ∈ stated) (hr : c ∉ released) :
    c ∈ mergeConstraintsModel prior stated released := by
  unfold mergeConstraintsModel
  rw [List.mem_filter]
  refine ⟨mem_uniqueStrings_intro (List.mem_append_right prior hs), ?_⟩
  have hf : released.contains c = false := by
    cases hc : released.contains c
    · rfl
    · exact False.elim (hr (List.contains_iff_mem.mp hc))
  simpa [hf] using hr

def operationScopeModel (taskClass : String) (constraints : List String) : String :=
  if constraints.contains "read-only" || constraints.contains "no-edit" then "read-only"
  else if taskClass == "conversational" || taskClass == "explain" ||
      taskClass == "learn-directory" || taskClass == "review-readonly" then "read-only"
  else if taskClass == "implement" || taskClass == "debug" then "mutating"
  else "unknown"

theorem operationScope_readonly_constraint (taskClass : String) (cs : List String)
    (h : cs.contains "read-only" = true) :
    operationScopeModel taskClass cs = "read-only" := by
  unfold operationScopeModel
  have hc : ("read-only" ∈ cs) := List.contains_iff_mem.mp h
  simp [hc]

theorem operationScope_implement_mutating (cs : List String)
    (hr : cs.contains "read-only" = false) (he : cs.contains "no-edit" = false) :
    operationScopeModel "implement" cs = "mutating" := by
  have h1 : "read-only" ∉ cs := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hr] at hc; simp at hc
  have h2 : "no-edit" ∉ cs := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [he] at hc; simp at hc
  unfold operationScopeModel
  simp [h1, h2]

theorem operationScope_explain_readonly (cs : List String)
    (hr : cs.contains "read-only" = false) (he : cs.contains "no-edit" = false) :
    operationScopeModel "explain" cs = "read-only" := by
  have h1 : "read-only" ∉ cs := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hr] at hc; simp at hc
  have h2 : "no-edit" ∉ cs := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [he] at hc; simp at hc
  unfold operationScopeModel
  simp [h1, h2]

theorem operationScope_ambiguous_unknown (cs : List String)
    (hr : cs.contains "read-only" = false) (he : cs.contains "no-edit" = false) :
    operationScopeModel "ambiguous" cs = "unknown" := by
  have h1 : "read-only" ∉ cs := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hr] at hc; simp at hc
  have h2 : "no-edit" ∉ cs := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [he] at hc; simp at hc
  unfold operationScopeModel
  simp [h1, h2]

-- ─── Playbook mapping / subclass priority ───────────────────────────────────

def playbookNameForModel (taskClass subclass : String) : String :=
  if taskClass == "debug" then "bug-fix"
  else if taskClass == "review-readonly" then "review"
  else if taskClass == "learn-directory" then "explore"
  else if taskClass == "implement" then subclass
  else ""

theorem playbookNameFor_debug (sub : String) :
    playbookNameForModel "debug" sub = "bug-fix" := rfl
theorem playbookNameFor_review (sub : String) :
    playbookNameForModel "review-readonly" sub = "review" := rfl
theorem playbookNameFor_explore (sub : String) :
    playbookNameForModel "learn-directory" sub = "explore" := rfl
theorem playbookNameFor_implement (sub : String) :
    playbookNameForModel "implement" sub = sub := rfl
theorem playbookNameFor_explain (sub : String) :
    playbookNameForModel "explain" sub = "" := rfl

def subclassModel (research perf web explore multiStepEng refactor data complex design : Bool) :
    String :=
  if research then "research"
  else if perf then "perf"
  else if web then "web"
  else if explore then "explore"
  else if multiStepEng then "complex"
  else if refactor then "refactor"
  else if data then "feature"
  else if complex then "complex"
  else if design then "design"
  else "feature"

theorem subclassModel_mem (research perf web explore multiStepEng refactor data complex design : Bool) :
    subclassModel research perf web explore multiStepEng refactor data complex design ∈
      ["research", "perf", "web", "explore", "complex", "refactor", "feature", "design"] := by
  unfold subclassModel
  split
  · simp
  · split
    · simp
    · split
      · simp
      · split
        · simp
        · split
          · simp
          · split
            · simp
            · split
              · simp
              · split
                · simp
                · split <;> simp

theorem subclassModel_research_wins (perf web explore multiStepEng refactor data complex design : Bool) :
    subclassModel true perf web explore multiStepEng refactor data complex design = "research" := rfl

theorem subclassModel_perf_without_research (web explore multiStepEng refactor data complex design : Bool) :
    subclassModel false true web explore multiStepEng refactor data complex design = "perf" := rfl

theorem subclassModel_default_feature :
    subclassModel false false false false false false false false false = "feature" := rfl

def playbookKnown (name : String) : Bool :=
  ["bug-fix", "feature", "refactor", "perf", "review", "research", "explore",
    "complex", "design", "web", "self-config"].contains name

theorem playbookNameForModel_mem (taskClass subclass : String)
    (hSub : playbookKnown subclass = true) (hClass : taskClass = "implement") :
    playbookKnown (playbookNameForModel taskClass subclass) = true := by
  subst hClass
  simpa [playbookNameForModel] using hSub

-- ─── Model router formulas (`routing/router.py`) ────────────────────────────

structure TierBudget where
  inputTokens : Nat := 0
  outputTokens : Nat := 0
  costWeightCenti : Nat := 0
  deriving DecidableEq, Repr

def tierBudgetModel (tier : String) : TierBudget :=
  if tier == "low" then { inputTokens := 6000, outputTokens := 1200, costWeightCenti := 250 }
  else if tier == "high" then { inputTokens := 18000, outputTokens := 4000, costWeightCenti := 15 }
  else { inputTokens := 10000, outputTokens := 2500, costWeightCenti := 55 }

theorem tierBudget_low : tierBudgetModel "low" =
    { inputTokens := 6000, outputTokens := 1200, costWeightCenti := 250 } := rfl
theorem tierBudget_balanced : tierBudgetModel "balanced" =
    { inputTokens := 10000, outputTokens := 2500, costWeightCenti := 55 } := rfl
theorem tierBudget_high : tierBudgetModel "high" =
    { inputTokens := 18000, outputTokens := 4000, costWeightCenti := 15 } := rfl
theorem tierBudget_unknown_defaults_balanced : tierBudgetModel "bogus" = tierBudgetModel "balanced" := rfl

theorem tierBudget_input_monotone :
    (tierBudgetModel "low").inputTokens < (tierBudgetModel "balanced").inputTokens ∧
      (tierBudgetModel "balanced").inputTokens < (tierBudgetModel "high").inputTokens := by decide

/-- `_context_fit` in hundredths: 100/85/55/0 with 100 for zero tokens and
50 for a non-positive window (matching the Python float buckets). -/
def contextFitCents (contextTokens window : Nat) : Nat :=
  if contextTokens = 0 then 100
  else if window = 0 then 50
  else if contextTokens * 4 ≤ window then 100
  else if contextTokens * 10 ≤ window * 6 then 85
  else if contextTokens * 10 ≤ window * 9 then 55
  else 0

theorem contextFitCents_le_100 (tokens window : Nat) : contextFitCents tokens window ≤ 100 := by
  unfold contextFitCents
  split
  · omega
  · split
    · omega
    · split
      · omega
      · split
        · omega
        · split
          · omega
          · omega

theorem contextFitCents_zero_tokens (window : Nat) :
    contextFitCents 0 window = 100 := rfl

theorem contextFitCents_zero_window (tokens : Nat) (h : tokens ≠ 0) :
    contextFitCents tokens 0 = 50 := by
  unfold contextFitCents
  simp [h]

theorem contextFitCents_positive_of_ratio_within (tokens window : Nat)
    (h : tokens * 10 ≤ window * 9) : 0 < contextFitCents tokens window := by
  unfold contextFitCents
  by_cases h0 : tokens = 0
  · simp [h0]
  · by_cases hw : window = 0
    · simp [h0, hw]
    · simp only [h0, hw, ite_false]
      by_cases h3 : tokens * 4 ≤ window
      · simp [h3]
      · simp only [h3, ite_false]
        by_cases h4 : tokens * 10 ≤ window * 6
        · simp [h4]
        · simp only [h4, ite_false]
          simp [h]

structure RouteInfo where
  key : String := ""
  provider : String := ""
  model : String := ""
  transport : String := "native"
  available : Bool := true
  free : Bool := false
  contextWindow : Nat := 0
  deriving DecidableEq, Repr

def transportAllowed (allowed : List String) (r : RouteInfo) : Bool :=
  allowed.contains r.transport

def routeEligible (contextTokens : Nat) (localOnly : Bool) (allowed : List String)
    (r : RouteInfo) : Bool :=
  r.available && transportAllowed allowed r &&
    (contextFitCents contextTokens r.contextWindow > 0) &&
    (!localOnly || r.provider == "ollama" || r.provider == "custom")

def eligibleRoutesModel (contextTokens : Nat) (localOnly : Bool) (allowed : List String)
    (routes : List RouteInfo) : List RouteInfo :=
  routes.filter (routeEligible contextTokens localOnly allowed)

theorem eligibleRoutesModel_subset (contextTokens : Nat) (localOnly : Bool)
    (allowed : List String) (routes : List RouteInfo) :
    ∀ r ∈ eligibleRoutesModel contextTokens localOnly allowed routes, r ∈ routes := by
  intro r hr
  exact (List.mem_filter.mp hr).1

theorem eligibleRoutesModel_conditions (contextTokens : Nat) (localOnly : Bool)
    (allowed : List String) (routes : List RouteInfo) (r : RouteInfo)
    (hr : r ∈ eligibleRoutesModel contextTokens localOnly allowed routes) :
    r.available = true ∧ allowed.contains r.transport = true ∧
      0 < contextFitCents contextTokens r.contextWindow ∧
      (localOnly = false ∨ r.provider = "ollama" ∨ r.provider = "custom") := by
  unfold eligibleRoutesModel at hr
  have hf := (List.mem_filter.mp hr).2
  unfold routeEligible at hf
  simp only [Bool.and_eq_true_iff] at hf
  obtain ⟨⟨⟨hav, htr⟩, hfit⟩, hloc⟩ := hf
  refine ⟨hav, htr, ?_, ?_⟩
  · cases h : contextFitCents contextTokens r.contextWindow <;> simp_all
  · cases localOnly with
    | false => exact Or.inl rfl
    | true =>
        simp only [Bool.not_true, Bool.false_or] at hloc
        simp only [Bool.or_eq_true, beq_iff_eq] at hloc
        exact Or.inr hloc

def freeFilterFor (provider : String) (routes : List RouteInfo) : List RouteInfo :=
  if provider == "hermes" then
    routes.filter (fun r => !(r.provider == "hermes") || r.free)
  else
    routes.filter (fun r => r.provider == provider && r.free)

def preferFreeHermesRoutesModel (provider : String) (sessionFree : Bool)
    (routes : List RouteInfo) : List RouteInfo :=
  if !(provider != "" && sessionFree) then routes
  else
    let filtered := freeFilterFor provider routes
    if filtered.isEmpty then routes else filtered

theorem freeFilterFor_subset (provider : String) (routes : List RouteInfo) :
    ∀ r ∈ freeFilterFor provider routes, r ∈ routes := by
  intro r hr
  unfold freeFilterFor at hr
  split at hr
  · exact (List.mem_filter.mp hr).1
  · exact (List.mem_filter.mp hr).1

theorem preferFreeHermesRoutesModel_subset (provider : String) (sessionFree : Bool)
    (routes : List RouteInfo) :
    ∀ r ∈ preferFreeHermesRoutesModel provider sessionFree routes, r ∈ routes := by
  intro r hr
  unfold preferFreeHermesRoutesModel at hr
  split at hr
  · exact hr
  · rename_i _h
    let filtered := freeFilterFor provider routes
    by_cases hempty : filtered.isEmpty = true
    · rw [ite_eq_left hempty] at hr
      exact hr
    · rw [ite_eq_right hempty] at hr
      exact freeFilterFor_subset provider routes r hr

theorem freeFilterFor_hermes_property (routes : List RouteInfo) (r : RouteInfo)
    (hr : r ∈ freeFilterFor "hermes" routes) :
    r.provider ≠ "hermes" ∨ r.free = true := by
  unfold freeFilterFor at hr
  have hh : ("hermes" == "hermes") = true := by decide
  simp only [hh, ite_true] at hr
  have hf := (List.mem_filter.mp hr).2
  simp only [Bool.or_eq_true, Bool.not_eq_true'] at hf
  rcases hf with h1 | h2
  · left
    intro heq
    have hc : (r.provider == "hermes") = true := by simp [heq]
    rw [hc] at h1
    simp at h1
  · exact Or.inr h2

theorem freeFilterFor_other_provider (provider : String) (routes : List RouteInfo)
    (r : RouteInfo) (hNotHermes : provider ≠ "hermes")
    (hr : r ∈ freeFilterFor provider routes) :
    r.provider = provider ∧ r.free = true := by
  unfold freeFilterFor at hr
  have hh : (provider == "hermes") = false := by simp [hNotHermes]
  simp only [hh, Bool.false_eq_true, ite_false] at hr
  have hf := (List.mem_filter.mp hr).2
  simp only [Bool.and_eq_true_iff, beq_iff_eq] at hf
  exact hf

def autoDefaultWorkerCount (mode : String) (parallel : Bool) (complexity : String) : Nat :=
  if mode == "single_model" then 1
  else if !parallel then 1
  else if complexity == "subagents" then 8
  else if complexity == "single" then 4
  else 2

def clampWorkerCount (n : Nat) : Nat :=
  if n < 1 then 1 else if n > 64 then 64 else n

def autoWorkerCountModel (mode : String) (parallel : Bool) (complexity : String)
    (requested : Option Nat) : Nat :=
  match requested with
  | some n => if n == 0 then autoDefaultWorkerCount mode parallel complexity
      else clampWorkerCount n
  | none => autoDefaultWorkerCount mode parallel complexity

theorem clampWorkerCount_bounds (n : Nat) :
    1 ≤ clampWorkerCount n ∧ clampWorkerCount n ≤ 64 := by
  unfold clampWorkerCount
  by_cases h1 : n < 1
  · simp [h1]
  · by_cases h2 : n > 64
    · simp [h1, h2]
    · simp [h1, h2]
      omega

theorem autoWorkerCountModel_explicit_bounds (mode : String) (parallel : Bool)
    (complexity : String) (n : Nat) (hn : n ≠ 0) :
    1 ≤ autoWorkerCountModel mode parallel complexity (some n) ∧
      autoWorkerCountModel mode parallel complexity (some n) ≤ 64 := by
  unfold autoWorkerCountModel
  have h0 : (n == 0) = false := by simp [hn]
  simp only [h0, Bool.false_eq_true, ite_false]
  exact clampWorkerCount_bounds n

theorem autoWorkerCountModel_single_model (parallel : Bool) (complexity : String) :
    autoWorkerCountModel "single_model" parallel complexity none = 1 := rfl

theorem autoWorkerCountModel_not_parallel (mode : String) (complexity : String) (hm : mode ≠ "single_model") :
    autoWorkerCountModel mode false complexity none = 1 := by
  unfold autoWorkerCountModel autoDefaultWorkerCount
  have hm' : (mode == "single_model") = false := by simp [hm]
  simp [hm']

theorem autoWorkerCountModel_subagents (mode : String) (hm : mode ≠ "single_model") :
    autoWorkerCountModel mode true "subagents" none = 8 := by
  unfold autoWorkerCountModel autoDefaultWorkerCount
  have hm' : (mode == "single_model") = false := by simp [hm]
  simp [hm']

theorem autoWorkerCountModel_single_complexity (mode : String) (hm : mode ≠ "single_model") :
    autoWorkerCountModel mode true "single" none = 4 := by
  unfold autoWorkerCountModel autoDefaultWorkerCount
  have hm' : (mode == "single_model") = false := by simp [hm]
  simp [hm']

theorem autoWorkerCountModel_default (mode : String) (complexity : String)
    (hm : mode ≠ "single_model") (hc : complexity ≠ "subagents") (hs : complexity ≠ "single") :
    autoWorkerCountModel mode true complexity none = 2 := by
  unfold autoWorkerCountModel autoDefaultWorkerCount
  have hm' : (mode == "single_model") = false := by simp [hm]
  have hc' : (complexity == "subagents") = false := by simp [hc]
  have hs' : (complexity == "single") = false := by simp [hs]
  simp [hm', hc', hs']

def versionKeyModel (nums : List Nat) : List Int :=
  let taken := nums.take 4
  taken.map (fun n => -(Int.ofNat n)) ++
    List.replicate (4 - taken.length) 0

theorem versionKeyModel_length (nums : List Nat) : (versionKeyModel nums).length = 4 := by
  unfold versionKeyModel
  have htake : (nums.take 4).length ≤ 4 := by
    simp [List.length_take]
    exact Nat.min_le_left _ _
  simp only [List.length_append, List.length_map, List.length_replicate]
  omega

def roleRequiresTools (role : String) : Bool :=
  role == "worker" || role == "supervisor"

def roleCandidateAllowed (needsTools : Bool) (role : String) (profileHasTools : Bool) : Bool :=
  !(needsTools && roleRequiresTools role) || profileHasTools

theorem roleCandidate_tool_required (role : String) (profileHasTools : Bool)
    (h : roleCandidateAllowed true role profileHasTools = true) (hr : roleRequiresTools role = true) :
    profileHasTools = true := by
  unfold roleCandidateAllowed at h
  rw [hr] at h
  simp at h
  exact h

-- ─── Executable checks ──────────────────────────────────────────────────────

private def sampleRoutes : List RouteInfo :=
  [ { key := "native:hermes/free1", provider := "hermes", model := "free1", transport := "native", available := true, free := true, contextWindow := 100000 }
  , { key := "native:hermes/paid1", provider := "hermes", model := "paid1", transport := "native", available := true, free := false, contextWindow := 100000 }
  , { key := "native:openrouter/x", provider := "openrouter", model := "x", transport := "native", available := true, free := true, contextWindow := 32000 }
  , { key := "proxy:ollama/local", provider := "ollama", model := "local", transport := "proxy", available := true, free := true, contextWindow := 8000 }
  , { key := "native:openrouter/off", provider := "openrouter", model := "off", transport := "native", available := false, free := false, contextWindow := 100000 } ]

#guard addTools ["read_file"] ["write_file", "read_file"] == ["read_file", "write_file"]
#guard (routeProfile "review").tools == ["read_file", "search_files"]
#guard baseConfidenceModel "debug" true true false == 94
#guard baseConfidenceModel "debug" true true true == 86
#guard baseConfidenceModel "explain" false false false == 18
#guard baseConfidenceModel "conversational" false false true == 0
#guard clarifyKindModel false false false true false false == .reviewMutation
#guard triggerScoreModel 0 == 0
#guard triggerScoreModel 2 == 12
#guard triggerScoreModel 3 == 18
#guard (scoreAgentModel 2 4 false).total == 38
#guard (scoreAgentModel 2 4 true).coreTiebreak == 1
#guard mergeConstraintsModel ["read-only"] ["no-edit"] ["read-only"] == ["no-edit"]
#guard operationScopeModel "implement" ["read-only"] == "read-only"
#guard playbookNameForModel "debug" "feature" == "bug-fix"
#guard subclassModel false true false false false false false false false == "perf"
#guard contextFitCents 0 100 == 100
#guard contextFitCents 10 0 == 50
#guard contextFitCents 25 100 == 100
#guard contextFitCents 26 100 == 85
#guard contextFitCents 61 100 == 55
#guard contextFitCents 91 100 == 0
#guard (eligibleRoutesModel 1000 false ["native", "proxy"] sampleRoutes).length == 4
#guard (eligibleRoutesModel 1000 true ["native", "proxy"] sampleRoutes).length == 1
#guard (eligibleRoutesModel 1000 false ["native"] sampleRoutes).length == 3
#guard (preferFreeHermesRoutesModel "hermes" true sampleRoutes).map (fun r => r.key) ==
  ["native:hermes/free1", "native:openrouter/x", "proxy:ollama/local", "native:openrouter/off"]
#guard (preferFreeHermesRoutesModel "openrouter" true sampleRoutes).map (fun r => r.key) ==
  ["native:openrouter/x"]
#guard (preferFreeHermesRoutesModel "openrouter" false sampleRoutes).length == 5
#guard autoWorkerCountModel "multi_model" true "subagents" none == 8
#guard autoWorkerCountModel "multi_model" true "single" none == 4
#guard autoWorkerCountModel "single_model" true "subagents" (some 5) == 5
#guard autoWorkerCountModel "single_model" true "subagents" none == 1
#guard autoWorkerCountModel "multi_model" true "subagents" (some 100) == 64
#guard autoWorkerCountModel "multi_model" true "subagents" (some 0) == 8
#guard (versionKeyModel [4, 2]).length == 4

end MachinaVerification.Routing
