import MachinaVerification.Basic
import MachinaVerification.OpenSpec

/-!
# Evidence and request projection models

Pure models of:
- `machina/core/projection.py`: raw duplicate removal accounting, protected
  compaction-summary retention, token-budgeted selection accounting/cost, and
  non-empty output for non-empty input.
- `machina/core/request_projection.py`: input validation rules, floor
  composition (protected/required/latest+recent history groups + pinned
  groups), refusal vs success exclusivity, budget/omission accounting, pinned
  survival, and largest-prefix optional selection.
- `machina/core/request_gate.py`: working-set protection of instruction roles
  and hard-guard failure semantics.
- `machina/core/context_windows.py`: positive default/catalog window resolution
  and `turn_token_budget` compatibility helper.

Actual Python string hashing, tokenizers, artifact-view replacement, near-dup
lexical signatures, JSON/rendering, and provider catalogs are unmodeled and
covered by conformance fixtures + repository tests.
-/

namespace MachinaVerification.Projection

-- ─── Evidence projection ────────────────────────────────────────────────────

structure Evidence where
  key : String := ""
  tokens : Nat := 1
  isProtected : Bool := false
  deriving DecidableEq, Repr

structure DedupeAcc where
  kept : List Evidence := []
  removed : Nat := 0
  deriving DecidableEq, Repr

def dedupeStep (acc : DedupeAcc) (e : Evidence) : DedupeAcc :=
  if (e.key == "") then { acc with kept := acc.kept ++ [e] }
  else if acc.kept.any (fun x => x.key != "" && x.key == e.key) then
    { acc with removed := acc.removed + 1 }
  else { acc with kept := acc.kept ++ [e] }

def dedupeEvidence (entries : List Evidence) : List Evidence × Nat :=
  let acc := entries.foldl dedupeStep {}
  (acc.kept, acc.removed)

theorem dedupeFold_accounting (xs : List Evidence) (init : DedupeAcc) :
    (xs.foldl dedupeStep init).kept.length + (xs.foldl dedupeStep init).removed =
      init.kept.length + init.removed + xs.length := by
  induction xs generalizing init with
  | nil => simp
  | cons e rest ih =>
      simp only [List.foldl_cons, List.length_cons]
      rw [ih (dedupeStep init e)]
      dsimp only [dedupeStep]
      by_cases hblank : (e.key == "") = true
      · simp [hblank]; omega
      · have hblankF := boolFalse_of_not_true hblank
        by_cases hdup : init.kept.any (fun x => x.key != "" && x.key == e.key) = true
        · simp [hblankF, hdup]; omega
        · have hdupF := boolFalse_of_not_true hdup
          simp [hblankF, hdupF]; omega

theorem dedupeEvidence_accounting (entries : List Evidence) :
    (dedupeEvidence entries).1.length + (dedupeEvidence entries).2 = entries.length := by
  unfold dedupeEvidence
  simpa using dedupeFold_accounting entries {}

theorem dedupeEvidence_mem {e : Evidence} {entries : List Evidence}
    (h : e ∈ (dedupeEvidence entries).1) : e ∈ entries := by
  unfold dedupeEvidence at h
  have aux : ∀ (xs : List Evidence) (init : DedupeAcc),
      e ∈ (xs.foldl dedupeStep init).kept → e ∈ init.kept ∨ e ∈ xs := by
    intro xs
    induction xs with
    | nil =>
        intro init h
        simp at h
        exact Or.inl h
    | cons x xs ih =>
        intro init h
        simp only [List.foldl_cons] at h
        have h' := ih (dedupeStep init x) h
        cases h' with
        | inl hacc =>
            dsimp only [dedupeStep] at hacc
            by_cases hb : (x.key == "") = true
            · simp only [hb, ite_true, List.mem_append, List.mem_singleton] at hacc
              cases hacc with
              | inl hi => exact Or.inl hi
              | inr hx => exact Or.inr (by simp [hx])
            · have hbF := boolFalse_of_not_true hb
              by_cases hdup : init.kept.any (fun y => y.key != "" && y.key == x.key) = true
              · simp only [hbF, Bool.false_eq_true, ite_false, hdup, ite_true] at hacc
                exact Or.inl hacc
              · have hdupF := boolFalse_of_not_true hdup
                simp only [hbF, Bool.false_eq_true, ite_false, hdupF, Bool.false_eq_true, ite_false,
                  List.mem_append, List.mem_singleton] at hacc
                cases hacc with
                | inl hi => exact Or.inl hi
                | inr hx => exact Or.inr (by simp [hx])
        | inr hxs => exact Or.inr (by simp [hxs])
  have h' := aux entries {} h
  cases h' with
  | inl hnil => simp at hnil
  | inr hxs => exact hxs

theorem dedupeStep_mem_kept {acc : DedupeAcc} {e x : Evidence}
    (h : x ∈ acc.kept) : x ∈ (dedupeStep acc e).kept := by
  dsimp only [dedupeStep]
  by_cases hb : (e.key == "") = true
  · simp [hb, h]
  · have hbF := boolFalse_of_not_true hb
    by_cases hdup : acc.kept.any (fun y => y.key != "" && y.key == e.key) = true
    · simp [hbF, hdup, h]
    · have hdupF := boolFalse_of_not_true hdup
      simp [hbF, hdupF, h]

theorem dedupeFold_mem_kept (xs : List Evidence) (init : DedupeAcc) {x : Evidence}
    (h : x ∈ init.kept) : x ∈ (xs.foldl dedupeStep init).kept := by
  induction xs generalizing init with
  | nil => simpa using h
  | cons e rest ih =>
      simp only [List.foldl_cons]
      exact ih (dedupeStep init e) (dedupeStep_mem_kept h)

theorem dedupeEvidence_blanks_kept (entries : List Evidence) (e : Evidence)
    (he : e ∈ entries) (hblank : (e.key == "") = true) : e ∈ (dedupeEvidence entries).1 := by
  unfold dedupeEvidence
  have aux : ∀ (xs : List Evidence) (init : DedupeAcc),
      e ∈ xs → e ∈ (xs.foldl dedupeStep init).kept := by
    intro xs
    induction xs with
    | nil => intro init hx; simp at hx
    | cons x xs ih =>
        intro init hx
        simp only [List.mem_cons] at hx
        cases hx with
        | inl hxe =>
            subst hxe
            simp only [List.foldl_cons]
            have hstep : e ∈ (dedupeStep init e).kept := by
              dsimp only [dedupeStep]
              simp [hblank]
            exact dedupeFold_mem_kept xs (dedupeStep init e) hstep
        | inr hxs =>
            simp only [List.foldl_cons]
            exact ih (dedupeStep init x) hxs
  exact aux entries {} he

-- ─── Budgeted evidence selection ────────────────────────────────────────────

structure SelectAcc where
  kept : List Evidence := []
  omitted : Nat := 0
  used : Nat := 0
  deriving DecidableEq, Repr

def selectStep (ordinaryBudget : Nat) (acc : SelectAcc) (e : Evidence) : SelectAcc :=
  if e.isProtected then
    { acc with kept := acc.kept ++ [e] }
  else if acc.used + e.tokens > ordinaryBudget then
    { acc with omitted := acc.omitted + 1 }
  else
    { acc with kept := acc.kept ++ [e], used := acc.used + e.tokens }

def selectFold (ordinaryBudget : Nat) (entries : List Evidence) : SelectAcc :=
  entries.foldl (selectStep ordinaryBudget) {}

def sumTokens (entries : List Evidence) : Nat :=
  entries.foldl (fun n e => n + e.tokens) 0

theorem foldl_add_eq_ev (xs : List Evidence) (init : Nat) :
    xs.foldl (fun n e => n + e.tokens) init =
      init + xs.foldl (fun n e => n + e.tokens) 0 := by
  induction xs generalizing init with
  | nil => simp
  | cons x xs ih =>
      simp only [List.foldl_cons, Nat.zero_add]
      rw [ih (init + x.tokens), ih x.tokens]
      omega

theorem sumTokens_append (xs ys : List Evidence) :
    sumTokens (xs ++ ys) = sumTokens xs + sumTokens ys := by
  unfold sumTokens
  rw [List.foldl_append, foldl_add_eq_ev]

theorem selectFold_accounting (ob : Nat) (xs : List Evidence) (init : SelectAcc) :
    (xs.foldl (selectStep ob) init).kept.length +
        (xs.foldl (selectStep ob) init).omitted =
      init.kept.length + init.omitted + xs.length := by
  induction xs generalizing init with
  | nil => simp
  | cons e rest ih =>
      simp only [List.foldl_cons, List.length_cons]
      have hrec := ih (selectStep ob init e)
      dsimp only [selectStep] at hrec ⊢
      by_cases hp : e.isProtected = true
      · simp [hp] at hrec ⊢
        omega
      · have hpf := boolFalse_of_not_true hp
        by_cases hbig : init.used + e.tokens > ob
        · simp [hpf, hbig] at hrec ⊢
          omega
        · simp [hpf, hbig] at hrec ⊢
          omega

theorem selectStep_used_le (ob : Nat) (acc : SelectAcc) (e : Evidence)
    (h : acc.used ≤ ob) : (selectStep ob acc e).used ≤ ob := by
  dsimp only [selectStep]
  by_cases hp : e.isProtected = true
  · simp [hp]; exact h
  · have hpf := boolFalse_of_not_true hp
    by_cases hbig : acc.used + e.tokens > ob
    · simp [hpf, hbig]; exact h
    · simp [hpf, hbig]; omega

theorem selectFold_used_le (ob : Nat) (xs : List Evidence) (init : SelectAcc)
    (hInit : init.used ≤ ob) :
    (xs.foldl (selectStep ob) init).used ≤ ob := by
  induction xs generalizing init with
  | nil => simpa using hInit
  | cons e rest ih =>
      simp only [List.foldl_cons]
      exact ih (selectStep ob init e) (selectStep_used_le ob init e hInit)

theorem selectStep_mem_kept {ob : Nat} {acc : SelectAcc} {e x : Evidence}
    (h : x ∈ acc.kept) : x ∈ (selectStep ob acc e).kept := by
  dsimp only [selectStep]
  by_cases hp : e.isProtected = true
  · simp [hp, h]
  · have hpf := boolFalse_of_not_true hp
    by_cases hbig : acc.used + e.tokens > ob
    · simp [hpf, hbig, h]
    · simp [hpf, hbig, h]

theorem selectFold_protected_mem (ob : Nat) (xs : List Evidence) (init : SelectAcc)
    (x : Evidence) (hx : x ∈ xs) (hprot : x.isProtected = true) :
    x ∈ (xs.foldl (selectStep ob) init).kept := by
  induction xs generalizing init with
  | nil => simp at hx
  | cons e rest ih =>
      simp only [List.foldl_cons]
      simp only [List.mem_cons] at hx
      cases hx with
      | inl hxe =>
          subst hxe
          have preserve : ∀ (ys : List Evidence) (acc : SelectAcc),
              x ∈ acc.kept → x ∈ (ys.foldl (selectStep ob) acc).kept := by
            intro ys
            induction ys with
            | nil => intro acc h; simpa using h
            | cons y ys ihy =>
                intro acc h
                simp only [List.foldl_cons]
                exact ihy (selectStep ob acc y) (selectStep_mem_kept h)
          apply preserve rest
          dsimp only [selectStep]
          simp [hprot]
      | inr hrest => exact ih (selectStep ob init e) hrest

def protectedCost (entries : List Evidence) : Nat :=
  sumTokens (entries.filter (fun e => e.isProtected))

def ordinaryBudget (entries : List Evidence) (budget : Nat) : Nat :=
  if protectedCost entries ≤ budget then budget - protectedCost entries else 0

def selectEvidence (entries : List Evidence) (budget : Nat) : List Evidence × Nat :=
  if budget = 0 then (entries, 0)
  else if (selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
      !entries.isEmpty then
    (entries.take 1, (selectFold (ordinaryBudget entries budget) entries).omitted - 1)
  else
    ((selectFold (ordinaryBudget entries budget) entries).kept,
      (selectFold (ordinaryBudget entries budget) entries).omitted)

theorem selectEvidence_budget_zero (entries : List Evidence) :
    selectEvidence entries 0 = (entries, 0) := rfl

theorem selectEvidence_accounting (entries : List Evidence) (budget : Nat) :
    (selectEvidence entries budget).1.length + (selectEvidence entries budget).2 =
      entries.length := by
  unfold selectEvidence
  by_cases hb : budget = 0
  · simp [hb]
  · simp only [hb, ↓reduceIte]
    have hacc : (selectFold (ordinaryBudget entries budget) entries).kept.length +
        (selectFold (ordinaryBudget entries budget) entries).omitted = entries.length := by
      simpa [selectFold] using selectFold_accounting (ordinaryBudget entries budget) entries {}
    by_cases hfb : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
        !entries.isEmpty) = true
    · rw [ite_eq_left hfb]
      have hparts := Bool.and_eq_true_iff.mp hfb
      have hkeptEmpty : (selectFold (ordinaryBudget entries budget) entries).kept.isEmpty = true :=
        hparts.1
      have hkeptNil : (selectFold (ordinaryBudget entries budget) entries).kept = [] :=
        List.isEmpty_iff.mp hkeptEmpty
      have homit : (selectFold (ordinaryBudget entries budget) entries).omitted = entries.length := by
        simp [hkeptNil] at hacc
        exact hacc
      have hnonzero : entries ≠ [] := by
        intro he; rw [he] at hfb; simp at hfb
      have htake : (entries.take 1).length = 1 := by
        cases entries with
        | nil => exact False.elim (hnonzero rfl)
        | cons x xs => simp
      have hpos : 1 ≤ entries.length := by
        cases entries with
        | nil => exact False.elim (hnonzero rfl)
        | cons _ _ => simp
      rw [htake, homit]
      omega
    · have hfbF : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
          !entries.isEmpty) = false := boolFalse_of_not_true hfb
      rw [ite_eq_right (by simp [hfbF])]
      exact hacc

theorem selectEvidence_protected_kept (entries : List Evidence) (budget : Nat)
    (e : Evidence) (he : e ∈ entries) (hprot : e.isProtected = true) :
    e ∈ (selectEvidence entries budget).1 := by
  unfold selectEvidence
  by_cases hb : budget = 0
  · simp [hb, he]
  · simp only [hb, ↓reduceIte]
    have hmem : e ∈ (selectFold (ordinaryBudget entries budget) entries).kept := by
      simpa [selectFold] using
        selectFold_protected_mem (ordinaryBudget entries budget) entries {} e he hprot
    have hnotEmpty : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
        !entries.isEmpty) = false := by
      have hkeptNonEmpty : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty) = false := by
        cases h : (selectFold (ordinaryBudget entries budget) entries).kept.isEmpty with
        | false => rfl
        | true =>
            have hnil : (selectFold (ordinaryBudget entries budget) entries).kept = [] :=
              List.isEmpty_iff.mp h
            rw [hnil] at hmem
            simp at hmem
      have hnotEntries : (!entries.isEmpty) = true := by
        cases entries with
        | nil => simp at he
        | cons _ _ => rfl
      simp [hkeptNonEmpty, hnotEntries]
    simp [hnotEmpty, hmem]

theorem selectEvidence_kept_nonempty (entries : List Evidence) (budget : Nat)
    (hne : entries ≠ []) : (selectEvidence entries budget).1 ≠ [] := by
  unfold selectEvidence
  by_cases hb : budget = 0
  · simp [hb, hne]
  · simp only [hb, ↓reduceIte]
    by_cases hfb : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
        !entries.isEmpty) = true
    · rw [ite_eq_left hfb]
      cases entries with
      | nil => exact False.elim (hne rfl)
      | cons x xs => simp
    · have hfbF : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
          !entries.isEmpty) = false := boolFalse_of_not_true hfb
      rw [ite_eq_right (by simp [hfbF])]
      intro hempty
      have hkept : (selectFold (ordinaryBudget entries budget) entries).kept = [] := by
        simpa using hempty
      have hkeptEmpty : (selectFold (ordinaryBudget entries budget) entries).kept.isEmpty = true := by
        simp [hkept]
      have hnotEntries : (!entries.isEmpty) = true := by
        cases entries with
        | nil => exact False.elim (hne rfl)
        | cons _ _ => rfl
      have htrue : ((selectFold (ordinaryBudget entries budget) entries).kept.isEmpty &&
          !entries.isEmpty) = true := by simp [hkeptEmpty, hnotEntries]
      rw [hfbF] at htrue
      simp at htrue

-- ─── Request projection model ───────────────────────────────────────────────

inductive UnitRole where
  | system
  | user
  | assistant
  | tool
  deriving DecidableEq, Repr

inductive UnitKind where
  | history
  | required
  | retrieved
  deriving DecidableEq, Repr

structure RUnit where
  id : String := ""
  role : UnitRole := .user
  kind : UnitKind := .history
  isProtected : Bool := false
  historyGroup : Option Nat := none
  priority : Nat := 0
  tokens : Nat := 1
  toolCalls : Nat := 0
  hasToolCallId : Bool := false
  deriving DecidableEq, Repr

def validRUnit (u : RUnit) : Bool :=
  !u.id.isEmpty &&
    (if u.kind != .history then u.toolCalls == 0 && !u.hasToolCallId else true) &&
    (if u.role == .tool then u.kind == .history && u.hasToolCallId else true) &&
    (if u.role == .assistant && u.toolCalls > 0 then u.kind == .history else true)

def idsUnique (us : List RUnit) : Bool :=
  OpenSpec.nodupStrings (us.map (fun u => u.id)) &&
    us.all (fun u => !u.id.isEmpty)

def validProjectionInput (messages : List RUnit) (providerRequired : List String)
    (minRecentGroups : Nat) : Bool :=
  decide (minRecentGroups ≥ 1) && idsUnique messages &&
    messages.all validRUnit &&
    providerRequired.all (fun id => messages.any (fun u => u.id == id))

theorem validProjectionInput_parts (messages : List RUnit)
    (providerRequired : List String) (minRecent : Nat)
    (h : validProjectionInput messages providerRequired minRecent = true) :
    minRecent ≥ 1 ∧ idsUnique messages = true ∧
      messages.all validRUnit = true ∧
      providerRequired.all (fun id => messages.any (fun u => u.id == id)) = true := by
  unfold validProjectionInput at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq, and_assoc] at h
  rcases h with ⟨h1, h2, h3, h4⟩
  exact ⟨h1, h2, h3, h4⟩

theorem validProjectionInput_min_groups (messages : List RUnit)
    (providerRequired : List String) (minRecent : Nat)
    (h : validProjectionInput messages providerRequired minRecent = true) :
    minRecent ≥ 1 := (validProjectionInput_parts messages providerRequired minRecent h).1

theorem validProjectionInput_unique_ids (messages : List RUnit)
    (providerRequired : List String) (minRecent : Nat)
    (h : validProjectionInput messages providerRequired minRecent = true) :
    (messages.map (fun u => u.id)).Nodup := by
  have hparts := validProjectionInput_parts messages providerRequired minRecent h
  unfold idsUnique at hparts
  simp only [Bool.and_eq_true_iff] at hparts
  exact OpenSpec.nodupStrings_sound hparts.2.1.1

theorem validProjectionInput_provider_required_exists (messages : List RUnit)
    (providerRequired : List String) (minRecent : Nat)
    (h : validProjectionInput messages providerRequired minRecent = true) :
    ∀ id ∈ providerRequired, ∃ u ∈ messages, u.id = id := by
  have hparts := validProjectionInput_parts messages providerRequired minRecent h
  intro id hid
  have hdec := List.all_eq_true.mp hparts.2.2.2 id hid
  obtain ⟨u, hum, hueq⟩ := List.any_eq_true.mp hdec
  exact ⟨u, hum, beq_iff_eq.mp hueq⟩

theorem validProjectionInput_unit_rules (messages : List RUnit)
    (providerRequired : List String) (minRecent : Nat)
    (h : validProjectionInput messages providerRequired minRecent = true)
    (u : RUnit) (hu : u ∈ messages) : validRUnit u = true := by
  have hparts := validProjectionInput_parts messages providerRequired minRecent h
  exact List.all_eq_true.mp hparts.2.2.1 u hu

def isFloorUnit (minRecent : Nat) (messages : List RUnit) (u : RUnit) : Bool :=
  u.isProtected || u.kind == .required ||
    (u.kind == .history &&
      match u.historyGroup with
      | none => false
      | some g =>
          decide (g < minRecent) ||
            messages.any (fun x => x.historyGroup == some g &&
              (x.isProtected || x.kind == .required)))

def floorUnits (minRecent : Nat) (messages : List RUnit) : List RUnit :=
  messages.filter (fun u => isFloorUnit minRecent messages u)

def optionalUnits (minRecent : Nat) (messages : List RUnit) : List RUnit :=
  messages.filter (fun u => !isFloorUnit minRecent messages u)

structure RequestProjectionModel where
  refused : Bool := false
  retained : List RUnit := []
  omittedCount : Nat := 0
  deriving DecidableEq, Repr

structure ReqAcc where
  kept : List RUnit := []
  omitted : Nat := 0
  used : Nat := 0
  deriving DecidableEq, Repr

def optionalStep (budget : Nat) (acc : ReqAcc) (u : RUnit) : ReqAcc :=
  if acc.used + u.tokens > budget then
    { acc with omitted := acc.omitted + 1 }
  else
    { acc with kept := acc.kept ++ [u], used := acc.used + u.tokens }

def optionalFold (budget : Nat) (xs : List RUnit) : ReqAcc :=
  xs.foldl (optionalStep budget) {}

def sumRUnitTokens (us : List RUnit) : Nat :=
  us.foldl (fun n u => n + u.tokens) 0

theorem foldl_add_eq_ru (xs : List RUnit) (init : Nat) :
    xs.foldl (fun n u => n + u.tokens) init =
      init + xs.foldl (fun n u => n + u.tokens) 0 := by
  induction xs generalizing init with
  | nil => simp
  | cons x xs ih =>
      simp only [List.foldl_cons, Nat.zero_add]
      rw [ih (init + x.tokens), ih x.tokens]
      omega

theorem sumRUnitTokens_append (xs ys : List RUnit) :
    sumRUnitTokens (xs ++ ys) = sumRUnitTokens xs + sumRUnitTokens ys := by
  unfold sumRUnitTokens
  rw [List.foldl_append, foldl_add_eq_ru]

theorem sumRUnitTokens_single (u : RUnit) : sumRUnitTokens [u] = u.tokens := by
  simp [sumRUnitTokens]

theorem optionalStep_used_le (budget : Nat) (acc : ReqAcc) (u : RUnit)
    (h : acc.used ≤ budget) : (optionalStep budget acc u).used ≤ budget := by
  dsimp only [optionalStep]
  by_cases hbig : acc.used + u.tokens > budget
  · simp [hbig]; exact h
  · simp [hbig]; omega

theorem optionalFold_used_le (budget : Nat) (xs : List RUnit) (init : ReqAcc)
    (hInit : init.used ≤ budget) :
    (xs.foldl (optionalStep budget) init).used ≤ budget := by
  induction xs generalizing init with
  | nil => simpa using hInit
  | cons u rest ih =>
      simp only [List.foldl_cons]
      exact ih (optionalStep budget init u) (optionalStep_used_le budget init u hInit)

theorem optionalFold_accounting (budget : Nat) (xs : List RUnit) (init : ReqAcc) :
    (xs.foldl (optionalStep budget) init).kept.length +
        (xs.foldl (optionalStep budget) init).omitted =
      init.kept.length + init.omitted + xs.length := by
  induction xs generalizing init with
  | nil => simp
  | cons u rest ih =>
      simp only [List.foldl_cons, List.length_cons]
      have hrec := ih (optionalStep budget init u)
      dsimp only [optionalStep] at hrec ⊢
      by_cases hbig : init.used + u.tokens > budget
      · simp [hbig] at hrec ⊢
        omega
      · simp [hbig] at hrec ⊢
        omega

theorem optionalFold_used_eq_tokens (budget : Nat) (xs : List RUnit) (init : ReqAcc)
    (h : init.used = sumRUnitTokens init.kept) :
    (xs.foldl (optionalStep budget) init).used =
      sumRUnitTokens (xs.foldl (optionalStep budget) init).kept := by
  induction xs generalizing init with
  | nil => simpa using h
  | cons u rest ih =>
      simp only [List.foldl_cons]
      apply ih
      dsimp only [optionalStep]
      by_cases hbig : init.used + u.tokens > budget
      · simp [hbig]; exact h
      · simp [hbig]
        rw [sumRUnitTokens_append, h, sumRUnitTokens_single]

theorem filter_partition_length {α : Type} (p : α → Bool) (xs : List α) :
    (xs.filter p).length + (xs.filter (fun x => !p x)).length = xs.length := by
  induction xs with
  | nil => simp
  | cons x xs ih =>
      simp only [List.filter_cons, List.length_cons]
      by_cases h : p x = true
      · simp [h]; omega
      · have hf := boolFalse_of_not_true h
        simp [hf]; omega

def requestOptionalAcc (budget minRecent : Nat) (messages : List RUnit) : ReqAcc :=
  optionalFold (budget - sumRUnitTokens (floorUnits minRecent messages))
    (optionalUnits minRecent messages)

def projectRequestModel (budget minRecent : Nat) (messages : List RUnit) :
    RequestProjectionModel :=
  if sumRUnitTokens (floorUnits minRecent messages) > budget then
    { refused := true, retained := [], omittedCount := messages.length }
  else if sumRUnitTokens messages ≤ budget then
    { refused := false, retained := messages, omittedCount := 0 }
  else
    { refused := false,
      retained := floorUnits minRecent messages ++ (requestOptionalAcc budget minRecent messages).kept,
      omittedCount := (requestOptionalAcc budget minRecent messages).omitted }

theorem projectRequest_refusal_floor (budget minRecent : Nat) (messages : List RUnit)
    (h : sumRUnitTokens (floorUnits minRecent messages) > budget) :
    (projectRequestModel budget minRecent messages).refused = true ∧
      (projectRequestModel budget minRecent messages).retained = [] ∧
      (projectRequestModel budget minRecent messages).omittedCount = messages.length := by
  unfold projectRequestModel
  simp [h]

theorem projectRequest_floor_retained (budget minRecent : Nat) (messages : List RUnit)
    (u : RUnit) (hu : u ∈ messages) (hfloor : isFloorUnit minRecent messages u = true) :
    (projectRequestModel budget minRecent messages).refused = false →
      u ∈ (projectRequestModel budget minRecent messages).retained := by
  intro hnotRefused
  unfold projectRequestModel at hnotRefused ⊢
  have hmemFloor : u ∈ floorUnits minRecent messages := by
    simp [floorUnits, hu, hfloor]
  by_cases hgt : sumRUnitTokens (floorUnits minRecent messages) > budget
  · simp [hgt] at hnotRefused
  · by_cases hfit : sumRUnitTokens messages ≤ budget
    · simp [hgt, hfit]
      exact hu
    · simp only [hgt, hfit, ↓reduceIte]
      exact List.mem_append_left _ hmemFloor

theorem projectRequest_pinned_retained (budget minRecent : Nat) (messages : List RUnit)
    (u : RUnit) (hu : u ∈ messages)
    (hpin : u.isProtected = true ∨ u.kind = .required)
    (hnotRefused : (projectRequestModel budget minRecent messages).refused = false) :
    u ∈ (projectRequestModel budget minRecent messages).retained := by
  apply projectRequest_floor_retained budget minRecent messages u hu _ hnotRefused
  rcases hpin with hp | hk
  · simp [isFloorUnit, hp]
  · simp [isFloorUnit, hk]

theorem projectRequest_latest_group_retained (budget minRecent : Nat)
    (messages : List RUnit) (u : RUnit) (hu : u ∈ messages)
    (hkind : u.kind = .history)
    (hgroup : u.historyGroup = some 0) (hmin : 1 ≤ minRecent)
    (hnotRefused : (projectRequestModel budget minRecent messages).refused = false) :
    u ∈ (projectRequestModel budget minRecent messages).retained := by
  apply projectRequest_floor_retained budget minRecent messages u hu _ hnotRefused
  have hpos : 0 < minRecent := by omega
  simp [isFloorUnit, hkind, hgroup, hpos]

theorem projectRequest_budget_bound (budget minRecent : Nat) (messages : List RUnit)
    (hfloorLe : sumRUnitTokens (floorUnits minRecent messages) ≤ budget) :
    (projectRequestModel budget minRecent messages).refused = false →
      sumRUnitTokens (projectRequestModel budget minRecent messages).retained ≤ budget := by
  intro hnotRefused
  unfold projectRequestModel at hnotRefused ⊢
  by_cases hgt : sumRUnitTokens (floorUnits minRecent messages) > budget
  · simp [hgt] at hnotRefused
  · by_cases hfit : sumRUnitTokens messages ≤ budget
    · simp [hgt, hfit]
    · simp only [hgt, hfit, ↓reduceIte]
      have hused : (requestOptionalAcc budget minRecent messages).used ≤
          budget - sumRUnitTokens (floorUnits minRecent messages) := by
        dsimp only [requestOptionalAcc]
        exact optionalFold_used_le _ _ {} (Nat.zero_le _)
      have heq : (requestOptionalAcc budget minRecent messages).used =
          sumRUnitTokens (requestOptionalAcc budget minRecent messages).kept := by
        dsimp only [requestOptionalAcc]
        exact optionalFold_used_eq_tokens _ _ {} (by simp [sumRUnitTokens])
      rw [sumRUnitTokens_append, ← heq]
      omega

theorem projectRequest_accounting (budget minRecent : Nat) (messages : List RUnit)
    (hnotRefused : (projectRequestModel budget minRecent messages).refused = false) :
    (projectRequestModel budget minRecent messages).retained.length +
        (projectRequestModel budget minRecent messages).omittedCount = messages.length := by
  unfold projectRequestModel at hnotRefused ⊢
  by_cases hgt : sumRUnitTokens (floorUnits minRecent messages) > budget
  · simp [hgt] at hnotRefused
  · by_cases hfit : sumRUnitTokens messages ≤ budget
    · simp [hgt, hfit]
    · simp only [hgt, hfit, ↓reduceIte]
      have hacc := optionalFold_accounting
        (budget - sumRUnitTokens (floorUnits minRecent messages))
        (optionalUnits minRecent messages) {}
      simp only [List.length_nil, Nat.zero_add] at hacc
      have hacc' : (requestOptionalAcc budget minRecent messages).kept.length +
          (requestOptionalAcc budget minRecent messages).omitted =
            (optionalUnits minRecent messages).length := by
        dsimp only [requestOptionalAcc]
        exact hacc
      have hlen : (floorUnits minRecent messages).length +
          (optionalUnits minRecent messages).length = messages.length := by
        unfold floorUnits optionalUnits
        exact filter_partition_length (fun u => isFloorUnit minRecent messages u) messages
      rw [List.length_append]
      change (floorUnits minRecent messages).length +
          (requestOptionalAcc budget minRecent messages).kept.length +
          (requestOptionalAcc budget minRecent messages).omitted = messages.length
      omega

-- ─── Working-set protection and hard guard ──────────────────────────────────

def protectInstructionUnits (messages : List RUnit) : List RUnit :=
  messages.map (fun u =>
    if (u.role == .system || u.role == .user || u.role == .assistant) && !u.isProtected then
      { u with isProtected := true }
    else u)

def projectWithWorkingSetModel (budget target minRecent : Nat) (messages : List RUnit) :
    RequestProjectionModel :=
  if 0 < target && target < budget then
    let result := projectRequestModel target minRecent (protectInstructionUnits messages)
    if result.refused then projectRequestModel budget minRecent messages else result
  else projectRequestModel budget minRecent messages

theorem protectInstructionUnits_retains_roles (target minRecent : Nat)
    (messages : List RUnit) (u : RUnit) (hu : u ∈ messages)
    (hRole : u.role = .system ∨ u.role = .user ∨ u.role = .assistant)
    (hnotRefused : (projectRequestModel target minRecent
      (protectInstructionUnits messages)).refused = false) :
    ∃ v ∈ (projectRequestModel target minRecent
      (protectInstructionUnits messages)).retained, v.id = u.id := by
  let mapped : RUnit :=
    if (u.role == .system || u.role == .user || u.role == .assistant) && !u.isProtected then
      { u with isProtected := true }
    else u
  have hmem : mapped ∈ protectInstructionUnits messages := by
    unfold protectInstructionUnits
    exact List.mem_map.mpr ⟨u, hu, rfl⟩
  have hprot : mapped.isProtected = true := by
    have hcond : (u.role == .system || u.role == .user || u.role == .assistant) = true := by
      rcases hRole with h | h | h <;> simp [h]
    dsimp only [mapped]
    by_cases hp : u.isProtected = true
    · simp [hcond, hp]
    · have hpf := boolFalse_of_not_true hp
      simp [hcond, hpf]
  have hid : mapped.id = u.id := by
    dsimp only [mapped]
    split <;> rfl
  have hret := projectRequest_pinned_retained target minRecent
    (protectInstructionUnits messages) mapped hmem (Or.inl hprot) hnotRefused
  exact ⟨mapped, hret, hid⟩

structure GateDecision where
  failure : Bool := false
  requestTokens : Nat := 0
  refused : Bool := false
  deriving DecidableEq, Repr

def gateDecisionModel (result : RequestProjectionModel) (effectiveBudget : Nat) :
    GateDecision :=
  if result.refused then
    { failure := true, requestTokens := 0, refused := true }
  else
    let tokens := sumRUnitTokens result.retained
    { failure := tokens > effectiveBudget, requestTokens := tokens, refused := false }

theorem gate_no_failure_within_budget (result : RequestProjectionModel) (budget : Nat)
    (h : (gateDecisionModel result budget).failure = false) :
    result.refused = false ∧
      (gateDecisionModel result budget).requestTokens ≤ budget := by
  by_cases hr : result.refused = true
  · unfold gateDecisionModel at h
    simp [hr] at h
  · have hrF := boolFalse_of_not_true hr
    have hle : sumRUnitTokens result.retained ≤ budget := by
      have h' := h
      unfold gateDecisionModel at h'
      simp [hrF] at h'
      exact h'
    refine ⟨hrF, ?_⟩
    have htok : (gateDecisionModel result budget).requestTokens =
        sumRUnitTokens result.retained := by
      unfold gateDecisionModel
      simp [hrF]
    rw [htok]
    exact hle

theorem gate_refusal_always_fails (result : RequestProjectionModel) (budget : Nat)
    (h : result.refused = true) :
    (gateDecisionModel result budget).failure = true ∧
      (gateDecisionModel result budget).refused = true := by
  simp [gateDecisionModel, h]

-- ─── Context window resolution model ────────────────────────────────────────

structure WindowCatalog where
  defaultWindow : Nat := 32000
  table : List (String × Nat) := []
  deriving DecidableEq, Repr

def windowLookup (cat : WindowCatalog) (name : String) : Option Nat :=
  (cat.table.find? (fun kv => kv.1 == name)).map Prod.snd

def resolveWindow (cat : WindowCatalog) (name : String) : Nat :=
  (windowLookup cat name).getD cat.defaultWindow

theorem resolveWindow_unknown_default (cat : WindowCatalog) (name : String)
    (h : windowLookup cat name = none) :
    resolveWindow cat name = cat.defaultWindow := by
  simp [resolveWindow, h]

theorem resolveWindow_positive (cat : WindowCatalog)
    (hDefault : 0 < cat.defaultWindow)
    (hTable : ∀ kv ∈ cat.table, 0 < kv.2) (name : String) :
    0 < resolveWindow cat name := by
  unfold resolveWindow windowLookup
  cases hfind : cat.table.find? (fun kv => kv.1 == name) with
  | none => simp [hDefault]
  | some kv =>
      simp only [Option.getD_some, Option.map_some]
      exact hTable kv (List.mem_of_find?_eq_some hfind)

def turnTokenBudgetModel (cat : WindowCatalog) (model : String)
    (_configuredBudget : Nat) : Nat :=
  resolveWindow cat model

theorem turnTokenBudget_ignores_legacy_budget (cat : WindowCatalog) (model : String)
    (a b : Nat) :
    turnTokenBudgetModel cat model a = turnTokenBudgetModel cat model b := rfl

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def ev (k : String) (t : Nat) (p : Bool := false) : Evidence :=
  { key := k, tokens := t, isProtected := p }

#guard (dedupeEvidence [ev "a" 5, ev "a" 5, ev "b" 3]) == ([ev "a" 5, ev "b" 3], 1)
#guard (dedupeEvidence [ev "" 1, ev "" 1]).1.length == 2
#guard (selectEvidence [ev "a" 10, ev "b" 10] 0) == ([ev "a" 10, ev "b" 10], 0)
#guard (selectEvidence [ev "prot" 100 true, ev "a" 10] 20) == ([ev "prot" 100 true], 1)
#guard (selectEvidence [ev "big" 100, ev "small" 5] 10) == ([ev "small" 5], 1)
#guard (selectEvidence [ev "big" 100] 10) == ([ev "big" 100], 0)

private def ru (id : String) (tokens : Nat := 10) (kind : UnitKind := .history)
    (prot : Bool := false) (grp : Option Nat := none) : RUnit :=
  { id := id, tokens := tokens, kind := kind, isProtected := prot, historyGroup := grp }

#guard (projectRequestModel 100 1
  [ru "u0" (kind := .history) (grp := some 0), ru "u1" (kind := .history) (grp := some 1)]).refused == false
#guard (projectRequestModel 5 1 [ru "big" 10 (kind := .required)]).refused == true
#guard (projectRequestModel 100 1 [ru "sys" 10 (prot := true)]).retained.length == 1
#guard validProjectionInput [ru "a", ru "b"] [] 1 == true
#guard validProjectionInput [ru "a", ru "a"] [] 1 == false
#guard validProjectionInput [ru "a"] ["missing"] 1 == false
#guard validProjectionInput [ru "a"] [] 0 == false
#guard (gateDecisionModel (projectRequestModel 5 1 [ru "big" 10 (kind := .required)]) 5).failure == true
#guard resolveWindow { defaultWindow := 32000, table := [("m", 128000)] } "unknown" == 32000
#guard resolveWindow { defaultWindow := 32000, table := [("m", 128000)] } "m" == 128000

end MachinaVerification.Projection
