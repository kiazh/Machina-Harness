import MachinaVerification.Basic

/-!
# Tool projection, surface, schema compaction, and catalog models

Pure models of:
- `machina/core/tool_projection.py`: 12 always-on core names, dynamic
  loaded/deferred sets, explicit allow-list enforcement, visible-set subset /
  monotonicity properties, fail-open active definition selection, and
  description/schema compaction invariants.
- `machina/core/tool_surface.py`: role filtering (delegated agents never see
  delegation tools, non-residents never see resident_reply_worker), allow-list
  intersection, and definition preservation.
- `machina/core/self_model.py` + `machina/core/capability_catalog.py`: canonical
  counts consistency and catalog section rejection.

OS-level tool execution, registry side effects, deep prose rendering, RSI
weights, and regex/tokenizer details are unmodeled and covered by conformance
fixtures + repository tests (`tests/test_tool_projection.py`,
`tests/test_capability_catalog.py`, `tests/test_self_model.py`).
-/

namespace MachinaVerification.Tooling

-- ─── Tool surface state model ───────────────────────────────────────────────

def CORE_TOOL_NAMES : List String :=
  [ "read_file", "write_file", "list_files", "search_files", "terminal"
  , "terminal_job", "ask_user", "peer_message", "tool_load", "tool_search"
  , "tool_invoke", "computer" ]

theorem core_tool_names_length : CORE_TOOL_NAMES.length = 12 := rfl

/-- Membership helper for `uniqueStrings` (the converse of
`MachinaVerification.mem_uniqueStrings`). -/
theorem mem_uniqueStrings_of_mem {x : String} {xs : List String}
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
                rw [← hxy] at hc
                exact List.contains_iff_mem.mp hc
              · rw [ite_eq_right hc]
                simp [hxy]
            exact ih _ (Or.inl hstep)
          · exact ih _ (Or.inr hys)
  exact aux xs [] (Or.inr h)

structure ToolState where
  available : List String := []
  allowed : Option (List String) := none
  loaded : List String := []
  deferred : List String := []
  searchable : List String := []
  deferComputer : Bool := false
  deriving DecidableEq, Repr

def permittedName (s : ToolState) (name : String) : Bool :=
  s.available.contains name &&
    match s.allowed with
    | none => true
    | some allowed => allowed.contains name

def baseVisibleNames (s : ToolState) : List String :=
  uniqueStrings ((CORE_TOOL_NAMES ++ s.loaded).filter (fun n => s.available.contains n))

def allowedContains (s : ToolState) (n : String) : Bool :=
  match s.allowed with
  | none => true
  | some allowed => allowed.contains n

def allowedFilter (s : ToolState) (names : List String) : List String :=
  names.filter (fun n => allowedContains s n)

def deferredFilterActive (s : ToolState) (filtered : List String) : Bool :=
  s.deferComputer && filtered.contains "tool_load" && !s.loaded.contains "computer"

def visibleNames (s : ToolState) : List String :=
  let filtered := allowedFilter s (baseVisibleNames s)
  if deferredFilterActive s filtered then
    filtered.filter (fun n => n != "computer")
  else filtered

structure MarkResult where
  state : ToolState := {}
  accepted : List String := []
  rejected : List String := []
  deriving DecidableEq, Repr

def markToolsLoadedModel (s : ToolState) (names : List String) : MarkResult :=
  let accepted := names.filter (fun n => permittedName s n)
  let rejected := names.filter (fun n => !permittedName s n)
  { state := { s with loaded := uniqueStrings (s.loaded ++ accepted) }
    accepted := accepted, rejected := rejected }

def markToolsDeferredModel (s : ToolState) (names : List String) : MarkResult :=
  let accepted := names.filter (fun n => permittedName s n)
  let rejected := names.filter (fun n => !permittedName s n)
  { state := { s with deferred := uniqueStrings (s.deferred ++ accepted) }
    accepted := accepted, rejected := rejected }

theorem markLoaded_accepted_available (s : ToolState) (names : List String)
    (n : String) (hn : n ∈ (markToolsLoadedModel s names).accepted) :
    n ∈ s.available := by
  unfold markToolsLoadedModel at hn
  have hp : permittedName s n = true := (List.mem_filter.mp hn).2
  unfold permittedName at hp
  exact List.contains_iff_mem.mp (Bool.and_eq_true_iff.mp hp).1

theorem markLoaded_accepted_allowed (s : ToolState) (names : List String)
    (allowed : List String) (hs : s.allowed = some allowed)
    (n : String) (hn : n ∈ (markToolsLoadedModel s names).accepted) :
    n ∈ allowed := by
  unfold markToolsLoadedModel at hn
  have hp : permittedName s n = true := (List.mem_filter.mp hn).2
  unfold permittedName at hp
  have h2 : (match s.allowed with | none => true | some a => a.contains n) = true :=
    (Bool.and_eq_true_iff.mp hp).2
  simp only [hs] at h2
  exact List.contains_iff_mem.mp h2

theorem markLoaded_accepted_visible (s : ToolState) (names : List String)
    (n : String) (hn : n ∈ (markToolsLoadedModel s names).accepted) :
    n ∈ visibleNames (markToolsLoadedModel s names).state := by
  have havail := markLoaded_accepted_available s names n hn
  have hloadedMem : n ∈ (s.loaded ++ names.filter (fun n => permittedName s n)) := by
    simp only [List.mem_append]
    exact Or.inr (by simpa [markToolsLoadedModel] using hn)
  have hloaded' : n ∈ (markToolsLoadedModel s names).state.loaded := by
    dsimp only [markToolsLoadedModel]
    exact mem_uniqueStrings_of_mem hloadedMem
  have hbase : n ∈ baseVisibleNames (markToolsLoadedModel s names).state := by
    unfold baseVisibleNames
    apply mem_uniqueStrings_of_mem
    rw [List.mem_filter]
    refine ⟨?_, List.contains_iff_mem.mpr havail⟩
    rw [List.mem_append]
    exact Or.inr hloaded'
  have hallowed : allowedContains (markToolsLoadedModel s names).state n = true := by
    unfold allowedContains
    cases hall : (markToolsLoadedModel s names).state.allowed with
    | none => rfl
    | some allowed =>
        exact List.contains_iff_mem.mpr (markLoaded_accepted_allowed s names allowed hall n hn)
  have hfiltered : n ∈ allowedFilter (markToolsLoadedModel s names).state
      (baseVisibleNames (markToolsLoadedModel s names).state) := by
    unfold allowedFilter
    exact List.mem_filter.mpr ⟨hbase, hallowed⟩
  unfold visibleNames
  dsimp only
  by_cases hdef : deferredFilterActive (markToolsLoadedModel s names).state
      (allowedFilter (markToolsLoadedModel s names).state
        (baseVisibleNames (markToolsLoadedModel s names).state)) = true
  · simp only [hdef, ite_true, List.mem_filter]
    refine ⟨hfiltered, ?_⟩
    by_cases hnc : n = "computer"
    · subst hnc
      unfold deferredFilterActive at hdef
      simp only [Bool.and_eq_true_iff, Bool.not_eq_true'] at hdef
      have hnotComputer : (markToolsLoadedModel s names).state.loaded.contains "computer" = false :=
        hdef.2
      have hc : (markToolsLoadedModel s names).state.loaded.contains "computer" = true :=
        List.contains_iff_mem.mpr hloaded'
      rw [hc] at hnotComputer
      simp at hnotComputer
    · simp [hnc]
  · have hdefF := boolFalse_of_not_true hdef
    simp only [hdefF, Bool.false_eq_true, ite_false]
    exact hfiltered

theorem markDeferred_visible_unchanged (s : ToolState) (names : List String) :
    visibleNames (markToolsDeferredModel s names).state = visibleNames s := rfl

theorem markDeferred_accepted_available (s : ToolState) (names : List String)
    (n : String) (hn : n ∈ (markToolsDeferredModel s names).accepted) :
    n ∈ s.available := by
  unfold markToolsDeferredModel at hn
  have hp : permittedName s n = true := (List.mem_filter.mp hn).2
  unfold permittedName at hp
  exact List.contains_iff_mem.mp (Bool.and_eq_true_iff.mp hp).1

theorem markDeferred_accepted_allowed (s : ToolState) (names : List String)
    (allowed : List String) (hs : s.allowed = some allowed)
    (n : String) (hn : n ∈ (markToolsDeferredModel s names).accepted) :
    n ∈ allowed := by
  unfold markToolsDeferredModel at hn
  have hp : permittedName s n = true := (List.mem_filter.mp hn).2
  unfold permittedName at hp
  have h2 : (match s.allowed with | none => true | some a => a.contains n) = true :=
    (Bool.and_eq_true_iff.mp hp).2
  simp only [hs] at h2
  exact List.contains_iff_mem.mp h2

theorem baseVisible_subset_available (s : ToolState) (n : String)
    (h : n ∈ baseVisibleNames s) : n ∈ s.available := by
  unfold baseVisibleNames at h
  have h' := mem_uniqueStrings h
  have hf := List.mem_filter.mp h'
  exact List.contains_iff_mem.mp hf.2

theorem visible_subset_available (s : ToolState) (n : String)
    (h : n ∈ visibleNames s) : n ∈ s.available := by
  unfold visibleNames at h
  dsimp only at h
  by_cases hdef : deferredFilterActive s (allowedFilter s (baseVisibleNames s)) = true
  · simp only [hdef, ite_true] at h
    have hf := (List.mem_filter.mp h).1
    unfold allowedFilter at hf
    exact baseVisible_subset_available s n (List.mem_filter.mp hf).1
  · have hdefF := boolFalse_of_not_true hdef
    simp only [hdefF, Bool.false_eq_true, ite_false] at h
    unfold allowedFilter at h
    exact baseVisible_subset_available s n (List.mem_filter.mp h).1

theorem visible_subset_allowed (s : ToolState) (allowed : List String)
    (hs : s.allowed = some allowed) (n : String) (h : n ∈ visibleNames s) :
    n ∈ allowed := by
  have hvis : n ∈ allowedFilter s (baseVisibleNames s) := by
    unfold visibleNames at h
    dsimp only at h
    by_cases hdef : deferredFilterActive s (allowedFilter s (baseVisibleNames s)) = true
    · simp only [hdef, ite_true] at h
      exact (List.mem_filter.mp h).1
    · have hdefF := boolFalse_of_not_true hdef
      simp only [hdefF, Bool.false_eq_true, ite_false] at h
      exact h
  unfold allowedFilter at hvis
  have hallowed : allowedContains s n = true := (List.mem_filter.mp hvis).2
  unfold allowedContains at hallowed
  simp only [hs] at hallowed
  exact List.contains_iff_mem.mp hallowed

def surfaceSelectedNames (s : ToolState) (names : List String) : List String :=
  names.filter (fun n =>
    CORE_TOOL_NAMES.contains n || s.loaded.contains n || n == "tool_load")

def activeToolNames (s : ToolState) (names : List String) : List String :=
  let selected := surfaceSelectedNames s names
  if selected.isEmpty then names else selected

theorem activeToolNames_subset (s : ToolState) (names : List String)
    (n : String) (h : n ∈ activeToolNames s names) : n ∈ names := by
  unfold activeToolNames at h
  dsimp only at h
  by_cases hempty : (surfaceSelectedNames s names).isEmpty = true
  · simp only [hempty, ite_true] at h
    exact h
  · have hemptyF := boolFalse_of_not_true hempty
    simp only [hemptyF, Bool.false_eq_true, ite_false] at h
    unfold surfaceSelectedNames at h
    exact (List.mem_filter.mp h).1

theorem activeToolNames_nonempty (s : ToolState) (names : List String)
    (hne : names ≠ []) : activeToolNames s names ≠ [] := by
  unfold activeToolNames
  dsimp only
  by_cases hempty : (surfaceSelectedNames s names).isEmpty = true
  · simp only [hempty, ite_true]
    exact hne
  · have hemptyF := boolFalse_of_not_true hempty
    simp only [hemptyF, Bool.false_eq_true, ite_false]
    intro heq
    have : (surfaceSelectedNames s names).isEmpty = true := by simp [heq]
    rw [hemptyF] at this
    simp at this

-- ─── Schema/description compaction ──────────────────────────────────────────

inductive Schema where
  | scalar (value : String) : Schema
  | arr (items : List Schema) : Schema
  | obj (fields : List (String × Schema)) : Schema

mutual
def compactSchema : Schema → Schema
  | .scalar v => .scalar v
  | .arr xs => .arr (xs.map compactSchema)
  | .obj fs => .obj (compactFields fs)

def compactFields : List (String × Schema) → List (String × Schema)
  | [] => []
  | (k, v) :: rest =>
      if k == "description" then compactFields rest
      else (k, compactSchema v) :: compactFields rest
end

def schemaLookup (key : String) : List (String × Schema) → Option Schema
  | [] => none
  | (k, v) :: rest => if k == key then some v else schemaLookup key rest

theorem compactFields_preserves_field (fs : List (String × Schema))
    (key : String) (value : Schema) (hkey : key ≠ "description")
    (h : schemaLookup key fs = some value) :
    schemaLookup key (compactFields fs) = some (compactSchema value) := by
  induction fs with
  | nil => simp [schemaLookup] at h
  | cons pair rest ih =>
      rcases pair with ⟨fk, fv⟩
      unfold compactFields
      by_cases hdesc : (fk == "description") = true
      · simp only [hdesc, ite_true]
        have hfkN : fk ≠ key := by
          intro heq
          subst heq
          exact hkey (beq_iff_eq.mp hdesc)
        have hne : (fk == key) = false := by simp [hfkN]
        unfold schemaLookup at h
        simp only [hne, Bool.false_eq_true, ite_false] at h
        exact ih h
      · have hdescF := boolFalse_of_not_true hdesc
        by_cases hfk : fk = key
        · subst hfk
          have hbeq : (fk == fk) = true := by simp
          unfold schemaLookup at h
          simp only [hbeq, ite_true, Option.some.injEq] at h
          subst h
          simp only [hdescF, Bool.false_eq_true, ite_false, schemaLookup, hbeq, ite_true]
        · have hne : (fk == key) = false := by simp [hfk]
          unfold schemaLookup at h
          simp only [hne, Bool.false_eq_true, ite_false] at h
          simp only [hdescF, Bool.false_eq_true, ite_false, schemaLookup, hne]
          exact ih h

theorem compactFields_no_description (fs : List (String × Schema))
    (k : String) (hk : (k == "description") = true) :
    schemaLookup k (compactFields fs) = none := by
  induction fs with
  | nil => simp [compactFields, schemaLookup]
  | cons pair rest ih =>
      rcases pair with ⟨fk, fv⟩
      unfold compactFields
      by_cases hdesc : (fk == "description") = true
      · simp only [hdesc, ite_true]
        exact ih
      · have hdescF := boolFalse_of_not_true hdesc
        have hne : (fk == k) = false := by
          by_cases heq : fk = k
          · subst heq
            rw [hk] at hdesc
            simp at hdesc
          · simp [heq]
        simp only [hdescF, Bool.false_eq_true, ite_false, schemaLookup, hne]
        exact ih

def compactDescriptionChars (text : List Char) (limit : Nat) : List Char :=
  if text.length ≤ limit then text else text.take limit

theorem compactDescriptionChars_length_le (text : List Char) (limit : Nat) :
    (compactDescriptionChars text limit).length ≤ limit := by
  unfold compactDescriptionChars
  by_cases h : text.length ≤ limit
  · simp [h]
  · simp [h, List.length_take]
    exact Nat.min_le_left limit text.length

structure ToolDef where
  name : String := ""
  description : List Char := []
  parameters : Schema := .obj []

def compactToolDef (d : ToolDef) : ToolDef :=
  { name := d.name, description := compactDescriptionChars d.description 80,
    parameters := compactSchema d.parameters }

theorem compactToolDef_name (d : ToolDef) : (compactToolDef d).name = d.name := rfl

theorem compactToolDef_description_length (d : ToolDef) :
    (compactToolDef d).description.length ≤ 80 :=
  compactDescriptionChars_length_le d.description 80

def compactToolDefs (defs : List ToolDef) : List ToolDef :=
  defs.map compactToolDef

theorem compactToolDefs_names (defs : List ToolDef) :
    (compactToolDefs defs).map (fun d => d.name) = defs.map (fun d => d.name) := by
  unfold compactToolDefs
  induction defs with
  | nil => rfl
  | cons d rest ih =>
      simp only [List.map_cons, compactToolDef, ih]

theorem compactToolDefs_length (defs : List ToolDef) :
    (compactToolDefs defs).length = defs.length := by
  unfold compactToolDefs
  simp

-- ─── Agent tool surface rules ───────────────────────────────────────────────

def delegatedHidden : List String :=
  ["learn_personality", "delegate", "delegate_status", "list_agents"]

def roleHiddenNames (delegated residentCoordinator personalityMemoryEnabled : Bool) :
    List String :=
  (if delegated then delegatedHidden else []) ++
  (if !delegated then ["peer_message"] else []) ++
  (if !residentCoordinator then ["resident_reply_worker"] else []) ++
  (if !delegated && !personalityMemoryEnabled then ["learn_personality"] else [])

def filterRoleSurface (delegated residentCoordinator personalityMemoryEnabled : Bool)
    (names : List String) : List String :=
  let hidden := roleHiddenNames delegated residentCoordinator personalityMemoryEnabled
  names.filter (fun n => !hidden.contains n)

def surfaceAgentNames (delegated residentCoordinator personalityMemoryEnabled : Bool)
    (allowed : Option (List String)) (names : List String) : List String :=
  let filtered := filterRoleSurface delegated residentCoordinator personalityMemoryEnabled names
  match allowed with
  | none => filtered
  | some a => filtered.filter (fun n => a.contains n)

theorem filterRoleSurface_subset (delegated residentCoordinator personalityMemoryEnabled : Bool)
    (names : List String) (n : String)
    (h : n ∈ filterRoleSurface delegated residentCoordinator personalityMemoryEnabled names) :
    n ∈ names :=
  (List.mem_filter.mp h).1

theorem delegated_never_sees_delegation_tools (residentCoordinator : Bool)
    (personalityMemoryEnabled : Bool) (allowed : Option (List String)) (names : List String)
    (hiddenName : String) (hh : hiddenName ∈ delegatedHidden)
    (hsurf : hiddenName ∈ surfaceAgentNames true residentCoordinator
      personalityMemoryEnabled allowed names) : False := by
  have hmem : hiddenName ∈ filterRoleSurface true residentCoordinator
      personalityMemoryEnabled names := by
    unfold surfaceAgentNames at hsurf
    cases allowed with
    | none => exact hsurf
    | some a => exact (List.mem_filter.mp hsurf).1
  unfold filterRoleSurface at hmem
  have hf := List.mem_filter.mp hmem
  have hmemRole : hiddenName ∈ roleHiddenNames true residentCoordinator
      personalityMemoryEnabled := by
    unfold roleHiddenNames
    simp [hh]
  have hc : (roleHiddenNames true residentCoordinator personalityMemoryEnabled).contains
      hiddenName = true := List.contains_iff_mem.mpr hmemRole
  have hnot := hf.2
  rw [hc] at hnot
  simp at hnot

theorem nonresident_no_reply_worker (delegated : Bool) (personalityMemoryEnabled : Bool)
    (allowed : Option (List String)) (names : List String)
    (h : "resident_reply_worker" ∈ surfaceAgentNames delegated false
      personalityMemoryEnabled allowed names) : False := by
  have hmem : "resident_reply_worker" ∈ filterRoleSurface delegated false
      personalityMemoryEnabled names := by
    unfold surfaceAgentNames at h
    cases allowed with
    | none => exact h
    | some a => exact (List.mem_filter.mp h).1
  unfold filterRoleSurface at hmem
  have hf := List.mem_filter.mp hmem
  have hmemRole : "resident_reply_worker" ∈ roleHiddenNames delegated false
      personalityMemoryEnabled := by
    unfold roleHiddenNames
    simp
  have hc : (roleHiddenNames delegated false personalityMemoryEnabled).contains
      "resident_reply_worker" = true := List.contains_iff_mem.mpr hmemRole
  have hnot := hf.2
  rw [hc] at hnot
  simp at hnot

theorem nondelegated_no_peer_message (residentCoordinator : Bool)
    (personalityMemoryEnabled : Bool) (allowed : Option (List String)) (names : List String)
    (h : "peer_message" ∈ surfaceAgentNames false residentCoordinator
      personalityMemoryEnabled allowed names) : False := by
  have hmem : "peer_message" ∈ filterRoleSurface false residentCoordinator
      personalityMemoryEnabled names := by
    unfold surfaceAgentNames at h
    cases allowed with
    | none => exact h
    | some a => exact (List.mem_filter.mp h).1
  unfold filterRoleSurface at hmem
  have hf := List.mem_filter.mp hmem
  have hmemRole : "peer_message" ∈ roleHiddenNames false residentCoordinator
      personalityMemoryEnabled := by
    unfold roleHiddenNames
    simp
  have hc : (roleHiddenNames false residentCoordinator personalityMemoryEnabled).contains
      "peer_message" = true := List.contains_iff_mem.mpr hmemRole
  have hnot := hf.2
  rw [hc] at hnot
  simp at hnot

theorem surface_subset_input (delegated residentCoordinator personalityMemoryEnabled : Bool)
    (allowed : Option (List String)) (names : List String)
    (n : String) (h : n ∈ surfaceAgentNames delegated residentCoordinator
      personalityMemoryEnabled allowed names) : n ∈ names := by
  unfold surfaceAgentNames at h
  cases allowed with
  | none => exact filterRoleSurface_subset _ _ _ names n h
  | some a =>
      exact filterRoleSurface_subset _ _ _ names n (List.mem_filter.mp h).1

theorem surface_respects_allowlist (delegated residentCoordinator personalityMemoryEnabled : Bool)
    (allowed : List String) (names : List String)
    (n : String) (h : n ∈ surfaceAgentNames delegated residentCoordinator
      personalityMemoryEnabled (some allowed) names) : n ∈ allowed := by
  unfold surfaceAgentNames at h
  simp only [List.mem_filter] at h
  exact List.contains_iff_mem.mp h.2

-- ─── Catalog/self-model counts and section validation ───────────────────────

structure CatalogCounts where
  tools : Nat := 89
  toolGroups : Nat := 16
  providers : Nat := 20
  surfaces : Nat := 9
  mechanisms : Nat := 23
  playbooks : Nat := 11
  modes : Nat := 4
  workflows : Nat := 8
  routeRoles : Nat := 4
  agents : Nat := 75
  specialistAgents : Nat := 71
  coreAgents : Nat := 4
  uiSkins : Nat := 72
  slashCommands : Nat := 60
  cliCommands : Nat := 50
  cliGroups : Nat := 23
  deriving DecidableEq, Repr

def canonicalCountsModel : CatalogCounts := {}

theorem catalog_agents_sum : canonicalCountsModel.agents =
    canonicalCountsModel.coreAgents + canonicalCountsModel.specialistAgents := by decide

theorem catalog_pinned_counts :
    canonicalCountsModel.providers = 20 ∧
    canonicalCountsModel.toolGroups = 16 ∧
    canonicalCountsModel.surfaces = 9 ∧
    canonicalCountsModel.mechanisms = 23 ∧
    canonicalCountsModel.playbooks = 11 ∧
    canonicalCountsModel.modes = 4 ∧
    canonicalCountsModel.workflows = 8 ∧
    canonicalCountsModel.routeRoles = 4 ∧
    canonicalCountsModel.uiSkins = 72 ∧
    canonicalCountsModel.slashCommands = 60 ∧
    canonicalCountsModel.cliCommands = 50 ∧
    canonicalCountsModel.cliGroups = 23 := by decide

theorem catalog_core_tool_groups_positive :
    0 < canonicalCountsModel.toolGroups ∧ 0 < canonicalCountsModel.providers ∧
      0 < canonicalCountsModel.surfaces ∧ 0 < canonicalCountsModel.agents := by decide

/-- Real `CATALOG_SECTIONS` order (deep-model sections plus the legacy
top-level views). -/
def catalogTopSections : List String :=
  [ "summary", "deep", "identity", "architecture", "surfaces", "tools"
  , "providers", "authority", "context", "workflows", "delegation"
  , "extensions", "operations", "limitations", "self_change", "vocabularies"
  , "all" ]

#guard catalogTopSections.length == 17
#guard catalogTopSections.contains "deep" == true
#guard catalogTopSections.contains "self_change" == true

def catalogSectionValid (sections : List String) (sectionId : String) : Bool :=
  sections.contains sectionId

theorem catalog_unknown_section_rejected (sections : List String) (sectionId : String)
    (h : sections.contains sectionId = false) :
    catalogSectionValid sections sectionId = false := h

theorem catalog_invalid_top_section_rejected (sections : List String) (sectionId : String)
    (hsec : sectionId ∉ sections) : catalogSectionValid sections sectionId = false := by
  unfold catalogSectionValid
  cases hc : sections.contains sectionId with
  | false => rfl
  | true => exact False.elim (hsec (List.contains_iff_mem.mp hc))

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def baseState : ToolState :=
  { available := ["read_file", "terminal", "custom_tool", "tool_load", "computer"]
    allowed := none }

private def restrictedState : ToolState :=
  { available := ["read_file", "terminal", "custom_tool", "tool_load", "computer"]
    allowed := some ["read_file"] }

private def schemaFields : List (String × Schema) :=
  [("type", .scalar "object"), ("description", .scalar "prose"),
    ("required", .arr [.scalar "path"])]

#guard (visibleNames baseState).contains "read_file" == true
#guard (visibleNames baseState).contains "custom_tool" == false
#guard (markToolsLoadedModel baseState ["custom_tool", "missing"]).accepted == ["custom_tool"]
#guard (markToolsLoadedModel baseState ["custom_tool", "missing"]).rejected == ["missing"]
#guard (visibleNames (markToolsLoadedModel baseState ["custom_tool"]).state).contains "custom_tool" == true
#guard (visibleNames (markToolsDeferredModel baseState ["custom_tool"]).state) == visibleNames baseState
#guard (markToolsLoadedModel restrictedState ["custom_tool"]).accepted == []
#guard (visibleNames restrictedState).contains "terminal" == false
#guard activeToolNames baseState ["read_file", "custom_tool"] == ["read_file"]
#guard activeToolNames { baseState with available := [] } ["custom_tool"] == ["custom_tool"]
#guard (match schemaLookup "description" (compactFields schemaFields) with | none => true | some _ => false) == true
#guard (match schemaLookup "type" (compactFields schemaFields) with | some (.scalar "object") => true | _ => false) == true
#guard surfaceAgentNames true false true none ["delegate", "read_file"] == ["read_file"]
#guard surfaceAgentNames false true true none ["peer_message", "read_file"] == ["read_file"]
#guard surfaceAgentNames false false true none ["resident_reply_worker", "read_file"] == ["read_file"]
#guard canonicalCountsModel.agents == 75

end MachinaVerification.Tooling
