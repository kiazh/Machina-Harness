import MachinaVerification.Basic

/-!
# Delegation authority-cap model

Pure model of `machina/core/agent_factory.py`:
`cap_child_authority`, `definition_tool_cap`, `merge_authority`,
`check_mode_cap`, and the authority-composition rules (tool intersection,
mode-cap minimum, full-grant source union, sandbox backend pinning).
The model uses `Option (List String)` for tools (none = unrestricted, some [] =
zero tools), matching the durability/loop semantics; adapters map Python dicts
and strings into it. Repository tests + conformance fixtures exercise the real
Python helpers.
-/

namespace MachinaVerification.Delegation

inductive ModeCap where
  | ask
  | workspace
  | sandbox
  | full
  deriving DecidableEq, Repr, BEq

namespace ModeCap
def rank : ModeCap → Nat
  | .ask => 0
  | .workspace => 1
  | .sandbox => 2
  | .full => 3

def ofString (s : String) : ModeCap :=
  if s == "full" then .full
  else if s == "sandbox" then .sandbox
  else if s == "workspace" then .workspace
  else .ask

def le (a b : ModeCap) : Bool := decide (a.rank ≤ b.rank)
end ModeCap

/-- `cap_child_authority`: child tools = definition ∩ parent caps, with
`none` meaning unrestricted and `some []` meaning zero tools. -/
def capChildAuthority (parentTools : Option (List String))
    (definitionTools : Option (List String)) : Option (List String) :=
  match parentTools with
  | none => definitionTools
  | some p =>
      match definitionTools with
      | none => some p
      | some d => some (d.filter (fun t => p.contains t))

/-- `definition_tool_cap`: AgentDef convention (empty list = every tool) to
authority convention (`none` = unrestricted, `some []` = zero tools). -/
def definitionToolCap (definitionTools : List String) : Option (List String) :=
  if definitionTools.isEmpty then none else some definitionTools

theorem definition_tool_cap_empty : definitionToolCap [] = none := rfl

theorem definition_tool_cap_nonempty (x : String) (xs : List String) :
    definitionToolCap (x :: xs) = some (x :: xs) := rfl

/-- Authority record covering all keys composed by `merge_authority`. -/
structure Authority where
  tools : Option (List String) := none
  maxMode : Option ModeCap := none
  fullGrantSources : List String := []
  terminalBackend : Option String := none
  deriving DecidableEq, Repr

def minModeCap (a b : ModeCap) : ModeCap :=
  if a.rank ≤ b.rank then a else b

def mergeMaxMode (base overlay : Option ModeCap) : Option ModeCap :=
  match base, overlay with
  | some a, some b => some (minModeCap a b)
  | some a, none => some a
  | none, some b => some b
  | none, none => none

def unionSources (base overlay : List String) : List String :=
  base ++ overlay.filter (fun s => !(base.contains s))

def mergeTerminalBackend (base overlay : Option String) : Option String :=
  if base == some "sandbox" then some "sandbox"
  else
    match overlay with
    | some t => some t
    | none => base

/-- `merge_authority`: overlay composition that can never widen tools or
mode cap, preserves grant-source order/dedupe, and pins sandbox backend. -/
def mergeAuthority (base overlay : Authority) : Authority :=
  { tools := capChildAuthority base.tools overlay.tools
    maxMode := mergeMaxMode base.maxMode overlay.maxMode
    fullGrantSources := unionSources base.fullGrantSources overlay.fullGrantSources
    terminalBackend := mergeTerminalBackend base.terminalBackend overlay.terminalBackend }

/-- `check_mode_cap`: allow unless a present parent cap is exceeded. -/
def modeCapAllows (parent : Option Authority) (requested : ModeCap) : Bool :=
  match parent with
  | none => true
  | some a =>
      match a.maxMode with
      | none => true
      | some cap => requested.le cap

theorem modeCapAllows_none (requested : ModeCap) : modeCapAllows none requested = true := rfl

theorem modeCapAllows_no_cap (a : Authority) (requested : ModeCap)
    (h : a.maxMode = none) : modeCapAllows (some a) requested = true := by
  simp [modeCapAllows, h]

theorem cap_child_unrestricted_parent (defTools : Option (List String)) :
    capChildAuthority none defTools = defTools := rfl

theorem cap_child_unrestricted_def (parent : List String) :
    capChildAuthority (some parent) none = some parent := rfl

theorem cap_child_zero_parent_zero_def :
    capChildAuthority (some []) none = some [] := rfl

theorem cap_child_empty_def_gives_empty (parent : List String) :
    capChildAuthority (some parent) (some []) = some [] := by
  simp [capChildAuthority]

theorem mem_cap_child_of_parent (p d : List String) {t : String}
    (h : t ∈ (capChildAuthority (some p) (some d)).getD []) :
    t ∈ p := by
  unfold capChildAuthority at h
  simp only [Option.getD_some, List.mem_filter] at h
  have hc : p.contains t = true := h.2
  exact List.contains_iff_mem.mp hc

theorem cap_child_subset_definition (p d : List String) {t : String}
    (h : t ∈ (capChildAuthority (some p) (some d)).getD []) : t ∈ d := by
  unfold capChildAuthority at h
  simp only [Option.getD_some, List.mem_filter] at h
  exact h.1

theorem cap_child_subset_parent_opt (p : List String) (defTools : Option (List String))
    {t : String} (h : t ∈ (capChildAuthority (some p) defTools).getD []) : t ∈ p := by
  cases defTools with
  | none =>
      simp [capChildAuthority] at h
      exact h
  | some d => exact mem_cap_child_of_parent p d h

/-- Composition never widens a restricted base or overlay tool list. -/
theorem merge_tools_subset_base (base overlay : Authority)
    {p r : List String} (hBase : base.tools = some p)
    (hMerged : (mergeAuthority base overlay).tools = some r) :
    ∀ t ∈ r, t ∈ p := by
  intro t ht
  unfold mergeAuthority at hMerged
  simp only at hMerged
  rw [hBase] at hMerged
  cases hOverlay : overlay.tools with
  | none =>
      simp [hOverlay] at hMerged
      have hpr : p = r := by injection hMerged
      rw [← hpr] at ht
      exact ht
  | some d =>
      simp [capChildAuthority, hOverlay] at hMerged
      have hr : r = d.filter (fun t => decide (t ∈ p)) := hMerged.symm
      rw [hr] at ht
      simp only [List.mem_filter] at ht
      exact of_decide_eq_true ht.2

theorem merge_tools_subset_overlay (base overlay : Authority)
    {d r : List String} (hOverlay : overlay.tools = some d)
    (hMerged : (mergeAuthority base overlay).tools = some r) :
    ∀ t ∈ r, t ∈ d := by
  intro t ht
  unfold mergeAuthority at hMerged
  simp only at hMerged
  rw [hOverlay] at hMerged
  cases hBase : base.tools with
  | none =>
      simp [capChildAuthority, hBase] at hMerged
      have hdr : d = r := hMerged
      rw [← hdr] at ht
      exact ht
  | some p =>
      simp [capChildAuthority, hBase] at hMerged
      have hr : r = d.filter (fun t => decide (t ∈ p)) := hMerged.symm
      rw [hr] at ht
      simp only [List.mem_filter] at ht
      exact ht.1

theorem merge_tools_unrestricted_both :
    (mergeAuthority {} {}).tools = none := rfl

theorem merge_mode_rank_le_base (base overlay : Authority)
    {mb mr : ModeCap} (hBase : base.maxMode = some mb)
    (hMerged : (mergeAuthority base overlay).maxMode = some mr) :
    mr.rank ≤ mb.rank := by
  unfold mergeAuthority at hMerged
  simp only at hMerged
  rw [hBase] at hMerged
  cases hOverlay : overlay.maxMode with
  | none =>
      simp [mergeMaxMode, hOverlay] at hMerged
      rw [hMerged]
      exact Nat.le_refl _
  | some mo =>
      simp only [mergeMaxMode, hOverlay] at hMerged
      have hmr : mr = minModeCap mb mo := by
        injection hMerged with hEq
        exact hEq.symm
      subst hmr
      unfold minModeCap
      by_cases hle : mb.rank ≤ mo.rank
      · simp [hle]
      · simp [hle]
        omega

theorem merge_mode_rank_le_overlay (base overlay : Authority)
    {mo mr : ModeCap} (hOverlay : overlay.maxMode = some mo)
    (hMerged : (mergeAuthority base overlay).maxMode = some mr) :
    mr.rank ≤ mo.rank := by
  unfold mergeAuthority at hMerged
  simp only at hMerged
  rw [hOverlay] at hMerged
  cases hBase : base.maxMode with
  | none =>
      simp [mergeMaxMode, hBase] at hMerged
      rw [hMerged]
      exact Nat.le_refl _
  | some mb =>
      simp only [mergeMaxMode, hBase] at hMerged
      have hmr : mr = minModeCap mb mo := by
        injection hMerged with hEq
        exact hEq.symm
      subst hmr
      unfold minModeCap
      by_cases hle : mb.rank ≤ mo.rank
      · simp [hle]
      · simp [hle]

theorem merge_no_widen_mode_cap (base overlay : Authority)
    {mb mo mr : ModeCap} (hBase : base.maxMode = some mb)
    (hOverlay : overlay.maxMode = some mo)
    (hMerged : (mergeAuthority base overlay).maxMode = some mr) :
    mr.rank ≤ mb.rank ∧ mr.rank ≤ mo.rank :=
  ⟨merge_mode_rank_le_base base overlay hBase hMerged,
   merge_mode_rank_le_overlay base overlay hOverlay hMerged⟩

theorem modeCapAllow_implies_le (a : Authority) (cap requested : ModeCap)
    (hCap : a.maxMode = some cap)
    (hAllow : modeCapAllows (some a) requested = true) :
    requested.rank ≤ cap.rank := by
  simp [modeCapAllows, hCap, ModeCap.le] at hAllow
  exact hAllow

theorem modeCapAllow_full_cap (a : Authority) (requested : ModeCap)
    (hCap : a.maxMode = some .full) :
    modeCapAllows (some a) requested = true := by
  simp [modeCapAllows, hCap, ModeCap.le, ModeCap.rank]
  cases requested <;> decide

theorem modeCapDeny_ask_workspace (a : Authority) (hCap : a.maxMode = some .ask) :
    modeCapAllows (some a) .workspace = false := by
  simp [modeCapAllows, hCap, ModeCap.le, ModeCap.rank]

theorem merge_cap_allows_both (base overlay : Authority)
    {mb mo mr : ModeCap} (hBase : base.maxMode = some mb)
    (hOverlay : overlay.maxMode = some mo)
    (hMerged : (mergeAuthority base overlay).maxMode = some mr)
    (requested : ModeCap)
    (hAllow : modeCapAllows (some (mergeAuthority base overlay)) requested = true) :
    modeCapAllows (some base) requested = true ∧
      modeCapAllows (some overlay) requested = true := by
  have hle := merge_no_widen_mode_cap base overlay hBase hOverlay hMerged
  have hr := modeCapAllow_implies_le (mergeAuthority base overlay) mr requested hMerged hAllow
  constructor
  · unfold modeCapAllows
    simp only [hBase, ModeCap.le]
    rw [decide_eq_true_eq]
    have := hle.1
    omega
  · unfold modeCapAllows
    simp only [hOverlay, ModeCap.le]
    rw [decide_eq_true_eq]
    have := hle.2
    omega

theorem not_mem_of_contains_false {s : String} {l : List String}
    (h : l.contains s = false) : s ∉ l := by
  intro hmem
  have hc : l.contains s = true := List.contains_iff_mem.mpr hmem
  rw [h] at hc
  simp at hc

theorem union_sources_mem_union {b o : List String} {s : String}
    (h : s ∈ unionSources b o) : s ∈ b ∨ s ∈ o := by
  unfold unionSources at h
  rcases List.mem_append.mp h with hb | hf
  · exact Or.inl hb
  · exact Or.inr (List.mem_filter.mp hf).1

theorem union_sources_preserves_base {b o : List String} {s : String}
    (h : s ∈ b) : s ∈ unionSources b o := by
  unfold unionSources
  rw [List.mem_append]
  exact Or.inl h

theorem union_sources_preserves_overlay {b o : List String} {s : String}
    (h : s ∈ o) (hnot : b.contains s = false) : s ∈ unionSources b o := by
  unfold unionSources
  rw [List.mem_append]
  apply Or.inr
  apply List.mem_filter.mpr
  refine ⟨h, ?_⟩
  have hnm : s ∉ b := not_mem_of_contains_false hnot
  simpa using hnm

theorem merge_sandbox_pins_backend (base overlay : Authority)
    (h : base.terminalBackend = some "sandbox") :
    (mergeAuthority base overlay).terminalBackend = some "sandbox" := by
  unfold mergeAuthority mergeTerminalBackend
  simp [h]

theorem merge_terminal_overlay_when_not_sandbox (base overlay : Authority)
    (hBase : base.terminalBackend ≠ some "sandbox") :
    (mergeAuthority base overlay).terminalBackend =
      match overlay.terminalBackend with
      | some t => some t
      | none => base.terminalBackend := by
  unfold mergeAuthority mergeTerminalBackend
  simp [hBase]

theorem merge_definition_cap_restricted_parent (parent : List String)
    (defTools : List String) :
    capChildAuthority (some parent) (definitionToolCap (x :: defTools)) =
      some ((x :: defTools).filter (fun t => parent.contains t)) := by
  simp [definitionToolCap, capChildAuthority]

theorem merge_definition_cap_empty_definition (parent : List String) :
    capChildAuthority (some parent) (definitionToolCap []) = some parent := by
  simp [definitionToolCap, capChildAuthority]

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def capFull : Authority := { maxMode := some .full, tools := none }
private def capAsk : Authority := { maxMode := some .ask, tools := some [] }
private def restricted : Authority :=
  { tools := some ["read_file", "terminal"], maxMode := some .workspace,
    fullGrantSources := ["a"], terminalBackend := some "host" }

#guard capChildAuthority (some ["a", "b"]) (some ["b", "c"]) == some ["b"]
#guard capChildAuthority (some []) none == some []
#guard capChildAuthority none (some ["a"]) == some ["a"]
#guard definitionToolCap [] == none
#guard definitionToolCap ["bash"] == some ["bash"]
#guard (mergeAuthority capFull capAsk).maxMode == some .ask
#guard (mergeAuthority capFull capAsk).tools == some []
#guard (mergeAuthority { tools := some ["a", "b"] } { tools := some ["b", "c"] }).tools == some ["b"]
#guard (mergeAuthority { fullGrantSources := ["a", "b"] } { fullGrantSources := ["b", "c"] }).fullGrantSources == ["a", "b", "c"]
#guard (mergeAuthority { terminalBackend := some "sandbox" } { terminalBackend := some "host" }).terminalBackend == some "sandbox"
#guard (mergeAuthority { terminalBackend := some "host" } { terminalBackend := some "sandbox" }).terminalBackend == some "sandbox"
#guard modeCapAllows (some capAsk) .ask == true
#guard modeCapAllows (some capAsk) .workspace == false
#guard modeCapAllows (some capFull) .full == true
#guard modeCapAllows none .full == true
#guard ModeCap.ofString "FULL" == .ask

end MachinaVerification.Delegation
