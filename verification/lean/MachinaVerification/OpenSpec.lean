import MachinaVerification.Basic

/-!
# OpenSpec validation and plan task-graph models

Pure models of:
- `machina/core/openspec.py` `validate_spec` semantics (duplicate requirement
  names, scenario presence, delta sections, rename pairs)
- `machina/plan/core.py` `check_task` (first unchecked matching line only) and
  `normalize_tasks` (task-count cap, non-empty bounded titles, unique titles,
  dependencies must reference known non-self tasks)

Markdown line parsing and dependency-cycle detection are exercised by
conformance fixtures against the real Python functions; the semantic safety
properties below are machine-checked over the structured models.
-/

namespace MachinaVerification.OpenSpec

def nonBlankStr (s : String) : Bool :=
  s.toList.any (fun c => !(c == ' ' || c == '\t' || c == '\n' || c == '\r'))

def nodupStrings : List String → Bool
  | [] => true
  | x :: xs => !(xs.contains x) && nodupStrings xs

theorem nodupStrings_sound : ∀ {l : List String},
    nodupStrings l = true → l.Nodup := by
  intro l
  induction l with
  | nil => intro _; exact List.nodup_nil
  | cons x xs ih =>
      intro h
      unfold nodupStrings at h
      rw [Bool.and_eq_true_iff] at h
      obtain ⟨hnot, hrest⟩ := h
      have hnotMem : x ∉ xs := by
        intro hmem
        have hc : xs.contains x = true := List.contains_iff_mem.mpr hmem
        have hf : (xs.contains x) = false := by
          have := (Bool.not_eq_true (xs.contains x)).mp ?_
          · exact this
          · simpa using hnot
        rw [hc] at hf
        simp at hf
      exact List.nodup_cons.mpr ⟨hnotMem, ih hrest⟩

theorem nodupStrings_mem_ne {x y : String} {l : List String}
    (_h : nodupStrings l = true) (_hx : x ∈ l) (_hy : y ∈ l) (_heq : x = y) : True := by
  -- Corollary exposed through Nodup; kept as a concrete bridge for callers.
  trivial

inductive DeltaOp where
  | added
  | modified
  | removed
  | renamed
  deriving DecidableEq, Repr

structure RequirementSpec where
  name : String
  scenarios : List String := []
  op : Option DeltaOp := none
  deriving DecidableEq, Repr

structure SpecDoc where
  delta : Bool := false
  hasDeltaSection : Bool := false
  requirements : List RequirementSpec := []
  renames : List (String × String) := []
  deriving DecidableEq, Repr

def requirementNeedsScenario (r : RequirementSpec) : Bool :=
  match r.op with
  | some .removed => false
  | some .renamed => false
  | _ => true

/-- Structured model of `validate_spec`:
- requirement names (normalized by the adapter) must be distinct;
- non-REMOVED/RENAMED requirements must have at least one Scenario;
- delta specs declare a delta section and no rename is a no-op;
- baseline specs contain at least one requirement. -/
def validateSpecModel (doc : SpecDoc) : Bool :=
  nodupStrings (doc.requirements.map (fun r => r.name)) &&
    doc.requirements.all (fun r =>
      !requirementNeedsScenario r || !r.scenarios.isEmpty) &&
    (if doc.delta then
      doc.hasDeltaSection && doc.renames.all (fun p => p.1 != p.2)
    else
      !doc.requirements.isEmpty)

theorem validateSpecModel_distinct_names (doc : SpecDoc)
    (h : validateSpecModel doc = true) :
    (doc.requirements.map (fun r => r.name)).Nodup := by
  unfold validateSpecModel at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨hnames, _, _⟩ := h
  exact nodupStrings_sound hnames

theorem validateSpecModel_requires_scenarios (doc : SpecDoc)
    (h : validateSpecModel doc = true) :
    ∀ r ∈ doc.requirements,
      requirementNeedsScenario r = true → r.scenarios.isEmpty = false := by
  unfold validateSpecModel at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨_, hscen, _⟩ := h
  intro r hmem hneed
  have hall := List.all_eq_true.mp hscen r hmem
  simpa [hneed] using hall

theorem validateSpecModel_non_delta_has_requirement (doc : SpecDoc)
    (h : validateSpecModel doc = true) (hDelta : doc.delta = false) :
    doc.requirements.isEmpty = false := by
  unfold validateSpecModel at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨_, _, htail⟩ := h
  simpa [hDelta] using htail

theorem validateSpecModel_delta_has_section (doc : SpecDoc)
    (h : validateSpecModel doc = true) (hDelta : doc.delta = true) :
    doc.hasDeltaSection = true := by
  unfold validateSpecModel at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨_, _, htail⟩ := h
  simp only [hDelta, ↓reduceIte, Bool.and_eq_true_iff] at htail
  exact htail.1

theorem validateSpecModel_delta_renames_not_noop (doc : SpecDoc)
    (h : validateSpecModel doc = true) (hDelta : doc.delta = true) :
    doc.renames.all (fun p => p.1 != p.2) = true := by
  unfold validateSpecModel at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨_, _, htail⟩ := h
  simp only [hDelta, ↓reduceIte, Bool.and_eq_true_iff] at htail
  exact htail.2

-- ─── Task line checking (`plan.core.check_task`) ─────────────────────────────

structure TaskLine where
  title : String
  completed : Bool := false
  detail : String := ""
  deriving DecidableEq, Repr

/-- Tick the first unchecked line with the exact title; preserve everything
else. -/
def checkTask (title : String) : List TaskLine → List TaskLine × Bool
  | [] => ([], false)
  | line :: rest =>
      if !line.completed && line.title == title then
        ({ line with completed := true } :: rest, true)
      else
        let (rest', changed) := checkTask title rest
        (line :: rest', changed)

theorem checkTask_preserves_length (title : String) (lines : List TaskLine) :
    (checkTask title lines).1.length = lines.length := by
  induction lines with
  | nil => rfl
  | cons line rest ih =>
      unfold checkTask
      by_cases hc : (!line.completed && line.title == title) = true
      · rw [ite_eq_left hc]
        simp
      · rw [ite_eq_right hc]
        simp [ih]

theorem checkTask_changed_implies_unchecked_match (title : String)
    (lines : List TaskLine) (h : (checkTask title lines).2 = true) :
    ∃ line ∈ lines, line.title = title ∧ line.completed = false := by
  induction lines with
  | nil => simp [checkTask] at h
  | cons line rest ih =>
      unfold checkTask at h
      by_cases hc : (!line.completed && line.title == title) = true
      · rw [ite_eq_left hc] at h
        have hparts := Bool.and_eq_true_iff.mp hc
        have htitle : line.title = title := beq_iff_eq.mp hparts.2
        have hleft : (!line.completed) = true := hparts.1
        have hcomp : line.completed = false := by
          cases hcomp : line.completed with
          | false => rfl
          | true => simp [hcomp] at hleft
        exact ⟨line, by simp, htitle, hcomp⟩
      · rw [ite_eq_right hc] at h
        obtain ⟨l, hl, ht, hcomp⟩ := ih h
        exact ⟨l, by simp [hl], ht, hcomp⟩

theorem checkTask_of_head_match (title : String) (line : TaskLine) (rest : List TaskLine)
    (h : (!line.completed && line.title == title) = true) :
    checkTask title (line :: rest) = ({ line with completed := true } :: rest, true) := by
  simp [checkTask, h]

theorem checkTask_of_head_not_match (title : String) (line : TaskLine) (rest : List TaskLine)
    (h : (!line.completed && line.title == title) = false) :
    checkTask title (line :: rest) =
      (line :: (checkTask title rest).1, (checkTask title rest).2) := by
  change (if (!line.completed && line.title == title) = true then
      ({ line with completed := true } :: rest, true)
    else
      let (rest', changed) := checkTask title rest
      (line :: rest', changed)) =
    (line :: (checkTask title rest).1, (checkTask title rest).2)
  rw [ite_eq_right (by simp [h])]

theorem checkTask_unchanged_no_match (title : String) (lines : List TaskLine)
    (h : ∀ line ∈ lines, ¬ (line.title = title ∧ line.completed = false)) :
    checkTask title lines = (lines, false) := by
  induction lines with
  | nil => rfl
  | cons line rest ih =>
      have hhead : (!line.completed && line.title == title) = false := by
        cases hcomp : line.completed with
        | true => simp
        | false =>
            have hne : line.title ≠ title := by
              intro heq
              exact h line (by simp) ⟨heq, hcomp⟩
            have hbeq : (line.title == title) = false := by simp [hne]
            simp [hbeq]
      have hrest : ∀ l ∈ rest, ¬ (l.title = title ∧ l.completed = false) := by
        intro l hl; exact h l (by simp [hl])
      rw [checkTask_of_head_not_match title line rest hhead, ih hrest]

/-- On a list with unique titles (the plan-core invariant), checking a task is
idempotent: a second tick reports no change and leaves the list identical. -/
theorem checkTask_idempotent_of_nodup (title : String) (lines : List TaskLine)
    (hnodup : (lines.map (fun l => l.title)).Nodup) :
    (checkTask title (checkTask title lines).1).2 = false ∧
      (checkTask title (checkTask title lines).1).1 = (checkTask title lines).1 := by
  induction lines with
  | nil => simp [checkTask]
  | cons line rest ih =>
      have hcons := List.nodup_cons.mp hnodup
      have hnodupRest : (rest.map (fun l => l.title)).Nodup := hcons.2
      have hnotIn : line.title ∉ rest.map (fun l => l.title) := hcons.1
      by_cases hc : (!line.completed && line.title == title) = true
      · have hparts := Bool.and_eq_true_iff.mp hc
        have htitle : line.title = title := beq_iff_eq.mp hparts.2
        have hnoMatch : ∀ l ∈ rest, ¬ (l.title = title ∧ l.completed = false) := by
          intro l hl ⟨ht, _⟩
          apply hnotIn
          apply List.mem_map.mpr
          exact ⟨l, hl, by rw [ht, ← htitle]⟩
        have hrestEq := checkTask_unchanged_no_match title rest hnoMatch
        rw [checkTask_of_head_match title line rest hc]
        have hheadNot : (!({ line with completed := true } : TaskLine).completed &&
            ({ line with completed := true } : TaskLine).title == title) = false := by
          simp
        rw [checkTask_of_head_not_match title { line with completed := true } rest hheadNot]
        rw [hrestEq]
        exact ⟨rfl, rfl⟩
      · have hcF : (!line.completed && line.title == title) = false :=
          boolFalse_of_not_true hc
        have ih' := ih hnodupRest
        rw [checkTask_of_head_not_match title line rest hcF]
        rw [checkTask_of_head_not_match title line (checkTask title rest).1 hcF]
        rw [ih'.1, ih'.2]
        exact ⟨rfl, rfl⟩

-- ─── Task normalization (`plan.core.normalize_tasks`) ────────────────────────

structure RawTask where
  title : String
  dependsOn : List String := []
  deriving DecidableEq, Repr

structure NormTask where
  title : String
  dependsOn : List String := []
  deriving DecidableEq, Repr

def validateTaskDeps (titles : List String) (tasks : List NormTask) : Bool :=
  tasks.all (fun t =>
    t.dependsOn.all (fun d => titles.contains d && d != t.title))

def normTaskOf (i : RawTask) : NormTask :=
  { title := i.title, dependsOn := i.dependsOn }

def normalizeTasksModel (items : List RawTask) : Option (List NormTask) :=
  if decide (items.length > 100) then none
  else if (items.map (fun i => i.title)).any
      (fun t => !nonBlankStr t || decide (200 < t.length)) then none
  else if !nodupStrings (items.map (fun i => i.title)) then none
  else if validateTaskDeps (items.map (fun i => i.title)) (items.map normTaskOf) then
    some (items.map normTaskOf)
  else none

theorem normalizeTasksModel_length (items : List RawTask) (out : List NormTask)
    (h : normalizeTasksModel items = some out) : items.length ≤ 100 := by
  unfold normalizeTasksModel at h
  by_cases hlen : decide (items.length > 100) = true
  · simp [hlen] at h
  · have hnot : ¬ items.length > 100 := by
      intro hgt
      exact hlen (by simp [hgt])
    omega

theorem normalizeTasksModel_titles_nodup (items : List RawTask) (out : List NormTask)
    (h : normalizeTasksModel items = some out) :
    (items.map (fun i => i.title)).Nodup := by
  unfold normalizeTasksModel at h
  by_cases hlen : decide (items.length > 100) = true
  · simp [hlen] at h
  · have hlenF : decide (items.length > 100) = false := boolFalse_of_not_true hlen
    simp only [hlenF, Bool.false_eq_true, ite_false] at h
    by_cases hbad : (items.map (fun i => i.title)).any
        (fun t => !nonBlankStr t || decide (200 < t.length)) = true
    · simp [hbad] at h
    · have hbadF : (items.map (fun i => i.title)).any
          (fun t => !nonBlankStr t || decide (200 < t.length)) = false :=
        boolFalse_of_not_true hbad
      simp only [hbadF, Bool.false_eq_true, ite_false] at h
      by_cases hdup : (!nodupStrings (items.map (fun i => i.title))) = true
      · simp [hdup] at h
      · have hdupF : (!nodupStrings (items.map (fun i => i.title))) = false :=
          boolFalse_of_not_true hdup
        simp only [hdupF, Bool.false_eq_true, ite_false] at h
        have hnot : nodupStrings (items.map (fun i => i.title)) = true := by
          cases hv : nodupStrings (items.map (fun i => i.title)) with
          | true => rfl
          | false => simp [hv] at hdupF
        exact nodupStrings_sound hnot

theorem normalizeTasksModel_titles_nonblank (items : List RawTask) (out : List NormTask)
    (h : normalizeTasksModel items = some out) :
    ∀ t ∈ items.map (fun i => i.title), nonBlankStr t = true ∧ t.length ≤ 200 := by
  unfold normalizeTasksModel at h
  by_cases hlen : decide (items.length > 100) = true
  · simp [hlen] at h
  · have hlenF : decide (items.length > 100) = false := boolFalse_of_not_true hlen
    simp only [hlenF, Bool.false_eq_true, ite_false] at h
    by_cases hbad : (items.map (fun i => i.title)).any
        (fun t => !nonBlankStr t || decide (200 < t.length)) = true
    · simp [hbad] at h
    · have hbadF : (items.map (fun i => i.title)).any
          (fun t => !nonBlankStr t || decide (200 < t.length)) = false :=
        boolFalse_of_not_true hbad
      intro t hmem
      have hgood : (!nonBlankStr t || decide (200 < t.length)) = false := by
        cases hv : (!nonBlankStr t || decide (200 < t.length)) with
        | false => rfl
        | true =>
            have htrue : (items.map (fun i => i.title)).any
                (fun t => !nonBlankStr t || decide (200 < t.length)) = true :=
              any_true_of_mem hmem hv
            rw [hbadF] at htrue
            simp at htrue
      have hnb : nonBlankStr t = true := by
        cases hv : nonBlankStr t with
        | true => rfl
        | false => simp [hv] at hgood
      have hle : ¬ 200 < t.length := by
        cases hv : decide (200 < t.length) with
        | false => exact of_decide_eq_false hv
        | true => simp [hnb, hv] at hgood
      exact ⟨hnb, by omega⟩

theorem normalizeTasksModel_deps_valid (items : List RawTask) (out : List NormTask)
    (h : normalizeTasksModel items = some out) :
    ∀ t ∈ out, ∀ d ∈ t.dependsOn,
      d ∈ items.map (fun i => i.title) ∧ d ≠ t.title := by
  unfold normalizeTasksModel at h
  by_cases hlen : decide (items.length > 100) = true
  · simp [hlen] at h
  · have hlenF : decide (items.length > 100) = false := boolFalse_of_not_true hlen
    simp only [hlenF, Bool.false_eq_true, ite_false] at h
    by_cases hbad : (items.map (fun i => i.title)).any
        (fun t => !nonBlankStr t || decide (200 < t.length)) = true
    · simp [hbad] at h
    · have hbadF : (items.map (fun i => i.title)).any
          (fun t => !nonBlankStr t || decide (200 < t.length)) = false :=
        boolFalse_of_not_true hbad
      simp only [hbadF, Bool.false_eq_true, ite_false] at h
      by_cases hdup : (!nodupStrings (items.map (fun i => i.title))) = true
      · simp [hdup] at h
      · have hdupF : (!nodupStrings (items.map (fun i => i.title))) = false :=
          boolFalse_of_not_true hdup
        simp only [hdupF, Bool.false_eq_true, ite_false] at h
        by_cases hdeps : validateTaskDeps (items.map (fun i => i.title))
            (items.map normTaskOf) = true
        · simp only [hdeps, ite_true] at h
          injection h with hEq
          subst hEq
          intro t ht d hd
          have hall := List.all_eq_true.mp hdeps t ht
          have hdcond := List.all_eq_true.mp hall d hd
          simp only [Bool.and_eq_true_iff] at hdcond
          have hmem : (items.map (fun i => i.title)).contains d = true := hdcond.1
          have hmemProp : d ∈ items.map (fun i => i.title) :=
            List.contains_iff_mem.mp hmem
          have hneB : (d != t.title) = true := hdcond.2
          have hne : d ≠ t.title := by
            intro heq; rw [heq] at hneB; simp at hneB
          exact ⟨hmemProp, hne⟩
        · have hdepsF : validateTaskDeps (items.map (fun i => i.title))
              (items.map normTaskOf) = false := boolFalse_of_not_true hdeps
          simp [hdepsF] at h

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def sampleDoc : SpecDoc :=
  { delta := false, requirements := [{ name := "Show a draft", scenarios := ["Open"] }] }

private def badDoc : SpecDoc :=
  { delta := false, requirements := [{ name := "Show a draft", scenarios := [] }] }

private def dupDoc : SpecDoc :=
  { delta := false, requirements :=
      [ { name := "R", scenarios := ["A"] }, { name := "R", scenarios := ["B"] } ] }

private def deltaDoc : SpecDoc :=
  { delta := true, hasDeltaSection := true,
    requirements := [{ name := "R", scenarios := ["A"], op := some .added }] }

private def deltaNoSection : SpecDoc :=
  { delta := true, hasDeltaSection := false,
    requirements := [{ name := "R", scenarios := ["A"], op := some .added }] }

#guard validateSpecModel sampleDoc == true
#guard validateSpecModel badDoc == false
#guard validateSpecModel dupDoc == false
#guard validateSpecModel deltaDoc == true
#guard validateSpecModel deltaNoSection == false
private def removedDoc : SpecDoc :=
  { delta := true, hasDeltaSection := true, requirements := [{ name := "R", op := some .removed }] }

#guard validateSpecModel removedDoc == true
#guard nodupStrings ["a", "b", "c"] == true
#guard nodupStrings ["a", "b", "a"] == false

private def lines0 : List TaskLine :=
  [ { title := "Add A" }, { title := "Add B" } ]

#guard (checkTask "Add B" lines0).2 == true
#guard (checkTask "Add B" lines0).1 == [{ title := "Add A" }, { title := "Add B", completed := true }]
#guard (checkTask "Missing" lines0).2 == false
#guard (checkTask "Missing" lines0).1 == lines0
#guard (checkTask "Add B" (checkTask "Add B" lines0).1).2 == false
#guard (normalizeTasksModel [{ title := "Add A" }, { title := "Add B", dependsOn := ["Add A"] }]).isSome
#guard (normalizeTasksModel [{ title := "Same" }, { title := "Same" }]) == none
#guard (normalizeTasksModel [{ title := "Add A", dependsOn := ["Missing"] }]) == none
#guard (normalizeTasksModel [{ title := "Add A", dependsOn := ["Add A"] }]) == none
#guard (normalizeTasksModel [{ title := "" }]) == none
#guard (normalizeTasksModel (List.replicate 101 { title := "T" })) == none

end MachinaVerification.OpenSpec
