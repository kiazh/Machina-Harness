import MachinaVerification.Basic

/-!
# Memory digest selection and redaction models

Pure models of:
- `machina/memory/digest.py`: duplicate collapse, bounded MMR-style selection
  (max items, character budget, header reserve), omission accounting, and
  bounded relevance arithmetic.
- `machina/memory/redaction.py`: marker-based redaction contract (no secret
  segments survive; markers are not rewritten on re-scan), configured-secret
  length floor, Luhn-gated credit-card redaction, and the fail-closed public
  text fallback.

Retrieval/embedding quality, regex engine details, Unicode normalization, and
database access are unmodeled; fixtures in `verification/conformance/` exercise
the real Python functions.
-/

namespace MachinaVerification.Memory

structure Memory where
  content : String
  score : Nat := 0
  importance : Nat := 0
  chars : Nat := 0
  deriving DecidableEq, Repr

def MIN_DIGEST_CHARS : Nat := 80
def DIGEST_HEADER_RESERVE : Nat := 64

-- ─── Duplicate collapse ──────────────────────────────────────────────────────

def keyOf (m : Memory) : String := m.content

def insertMemory (acc : List Memory) (m : Memory) : List Memory :=
  if acc.any (fun x => keyOf x == keyOf m) then acc else acc ++ [m]

def dedupeMemories (ms : List Memory) : List Memory :=
  ms.foldl insertMemory []

theorem mem_dedupeMemories {x : Memory} {ms : List Memory}
    (h : x ∈ dedupeMemories ms) : x ∈ ms := by
  unfold dedupeMemories at h
  have aux : ∀ (ys : List Memory) (init : List Memory),
      x ∈ ys.foldl insertMemory init → x ∈ init ∨ x ∈ ys := by
    intro ys
    induction ys with
    | nil =>
        intro init h
        simp at h
        exact Or.inl h
    | cons m ms ih =>
        intro init h
        simp only [List.foldl_cons] at h
        have h' := ih (insertMemory init m) h
        cases h' with
        | inl hacc =>
            unfold insertMemory at hacc
            by_cases hc : init.any (fun y => keyOf y == keyOf m) = true
            · rw [ite_eq_left hc] at hacc
              exact Or.inl hacc
            · rw [ite_eq_right hc] at hacc
              simp only [List.mem_append, List.mem_singleton] at hacc
              cases hacc with
              | inl hin => exact Or.inl hin
              | inr hm => exact Or.inr (by simp [hm])
        | inr hms => exact Or.inr (by simp [hms])
  have h' := aux ms [] h
  cases h' with
  | inl hnil => simp at hnil
  | inr hms => exact hms

theorem dedupeMemories_length_le (ms : List Memory) :
    (dedupeMemories ms).length ≤ ms.length := by
  unfold dedupeMemories
  have aux : ∀ (ys : List Memory) (init : List Memory),
      (ys.foldl insertMemory init).length ≤ init.length + ys.length := by
    intro ys
    induction ys with
    | nil => intro init; simp
    | cons m ms ih =>
        intro init
        simp only [List.foldl_cons, List.length_cons]
        have hstep : (insertMemory init m).length ≤ init.length + 1 := by
          unfold insertMemory
          split <;> simp_all
        have hrest := ih (insertMemory init m)
        omega
  simpa using aux ms []

/-- Key-level duplicate-free property for a memory list. -/
def KeysNodup : List Memory → Prop
  | [] => True
  | m :: rest => (∀ x ∈ rest, keyOf x ≠ keyOf m) ∧ KeysNodup rest

theorem keysNodup_append_single {acc : List Memory} {m : Memory}
    (h : KeysNodup acc) (hnew : ∀ x ∈ acc, keyOf x ≠ keyOf m) :
    KeysNodup (acc ++ [m]) := by
  induction acc with
  | nil => simp [KeysNodup]
  | cons a as ih =>
      rw [List.cons_append]
      constructor
      · intro x hx
        simp only [List.mem_append, List.mem_singleton] at hx
        cases hx with
        | inl hxas => exact h.1 x hxas
        | inr hxm =>
            subst hxm
            exact Ne.symm (hnew a (by simp))
      · apply ih h.2
        intro x hx
        exact hnew x (by simp [hx])

theorem insertMemory_nodup (acc : List Memory) (m : Memory)
    (h : KeysNodup acc) : KeysNodup (insertMemory acc m) := by
  unfold insertMemory
  by_cases hc : acc.any (fun x => keyOf x == keyOf m) = true
  · rw [ite_eq_left hc]
    exact h
  · rw [ite_eq_right hc]
    have hfalse : acc.any (fun x => keyOf x == keyOf m) = false :=
      boolFalse_of_not_true hc
    apply keysNodup_append_single h
    intro x hx heq
    have htrue : acc.any (fun y => keyOf y == keyOf m) = true :=
      any_true_of_mem hx (by simp [heq])
    rw [hfalse] at htrue
    simp at htrue

theorem dedupeMemories_keysNodup (ms : List Memory) :
    KeysNodup (dedupeMemories ms) := by
  unfold dedupeMemories
  have aux : ∀ (ys : List Memory) (acc : List Memory),
      KeysNodup acc → KeysNodup (ys.foldl insertMemory acc) := by
    intro ys
    induction ys with
    | nil => intro acc h; exact h
    | cons m ms ih =>
        intro acc h
        simp only [List.foldl_cons]
        exact ih (insertMemory acc m) (insertMemory_nodup acc m h)
  exact aux ms [] trivial

/-- In a key-duplicate-free list, equal keys imply identical records. -/
theorem keysNodup_eq_of_key_eq {ms : List Memory} (h : KeysNodup ms)
    {x y : Memory} (hx : x ∈ ms) (hy : y ∈ ms) (hk : keyOf x = keyOf y) : x = y := by
  induction ms with
  | nil => simp at hx
  | cons m rest ih =>
      simp only [List.mem_cons] at hx hy
      cases hx with
      | inl hxm =>
          subst hxm
          cases hy with
          | inl hym => subst hym; rfl
          | inr hyr =>
              have hne := h.1 y hyr
              exact False.elim (hne hk.symm)
      | inr hxr =>
          cases hy with
          | inl hym =>
              subst hym
              have hne := h.1 x hxr
              exact False.elim (hne hk)
          | inr hyr => exact ih h.2 hxr hyr

-- ─── Bounded digest selection ───────────────────────────────────────────────

def memoryCost (m : Memory) : Nat := m.chars + 1

def sumMemoryCost : List Memory → Nat
  | [] => 0
  | m :: ms => memoryCost m + sumMemoryCost ms

theorem sumMemoryCost_append (xs ys : List Memory) :
    sumMemoryCost (xs ++ ys) = sumMemoryCost xs + sumMemoryCost ys := by
  induction xs with
  | nil => simp [sumMemoryCost]
  | cons x xs ih => simp [sumMemoryCost, ih]; omega

def selectStepMem (maxItems : Nat) (acc : List Memory × Nat) (m : Memory) :
    List Memory × Nat :=
  let sel := acc.1
  let rem := acc.2
  let cost := memoryCost m
  if sel.length < maxItems ∧ cost ≤ rem then (sel ++ [m], rem - cost) else acc

def selectDigest (maxItems maxChars : Nat) (ms : List Memory) : List Memory :=
  if maxItems = 0 then []
  else if maxChars < MIN_DIGEST_CHARS then []
  else
    ((dedupeMemories ms).foldl (selectStepMem maxItems)
      ([], maxChars - DIGEST_HEADER_RESERVE)).1

theorem selectDigest_below_min_empty (maxItems maxChars : Nat) (ms : List Memory)
    (h : maxChars < MIN_DIGEST_CHARS) : selectDigest maxItems maxChars ms = [] := by
  unfold selectDigest
  by_cases hm : maxItems = 0
  · rw [ite_eq_left hm]
  · rw [ite_eq_right hm, ite_eq_left h]

theorem selectDigest_zero_items_empty (maxChars : Nat) (ms : List Memory) :
    selectDigest 0 maxChars ms = [] := by
  simp [selectDigest]

theorem selectStepMem_length_le (maxItems : Nat) (sel : List Memory) (rem : Nat)
    (m : Memory) (hsel : sel.length ≤ maxItems) :
    (selectStepMem maxItems (sel, rem) m).1.length ≤ maxItems := by
  unfold selectStepMem
  by_cases hc : sel.length < maxItems ∧ memoryCost m ≤ rem
  · rw [ite_eq_left hc]
    simp only [List.length_append, List.length_singleton]
    omega
  · rw [ite_eq_right hc]
    exact hsel

theorem selectStepMem_sum (maxItems : Nat) (sel : List Memory) (rem : Nat)
    (m : Memory) :
    sumMemoryCost (selectStepMem maxItems (sel, rem) m).1 +
        (selectStepMem maxItems (sel, rem) m).2 = sumMemoryCost sel + rem := by
  unfold selectStepMem
  by_cases hc : sel.length < maxItems ∧ memoryCost m ≤ rem
  · rw [ite_eq_left hc]
    simp only [sumMemoryCost_append, sumMemoryCost]
    omega
  · rw [ite_eq_right hc]

theorem selectDigest_length_le_items (maxItems maxChars : Nat) (ms : List Memory) :
    (selectDigest maxItems maxChars ms).length ≤ maxItems := by
  unfold selectDigest
  by_cases hm : maxItems = 0
  · rw [ite_eq_left hm]; simp
  · rw [ite_eq_right hm]
    by_cases hc : maxChars < MIN_DIGEST_CHARS
    · rw [ite_eq_left hc]; simp
    · rw [ite_eq_right hc]
      have aux : ∀ (xs : List Memory) (sel : List Memory × Nat),
          sel.1.length ≤ maxItems →
          (xs.foldl (selectStepMem maxItems) sel).1.length ≤ maxItems := by
        intro xs
        induction xs with
        | nil => intro sel h; simpa using h
        | cons m ms ih =>
            intro sel h
            simp only [List.foldl_cons]
            exact ih _ (selectStepMem_length_le maxItems sel.1 sel.2 m h)
      exact aux (dedupeMemories ms) ([], _) (Nat.zero_le _)

theorem selectDigest_mem {x : Memory} {maxItems maxChars : Nat} {ms : List Memory}
    (h : x ∈ selectDigest maxItems maxChars ms) : x ∈ ms := by
  unfold selectDigest at h
  by_cases hm : maxItems = 0
  · rw [ite_eq_left hm] at h; simp at h
  · rw [ite_eq_right hm] at h
    by_cases hc : maxChars < MIN_DIGEST_CHARS
    · rw [ite_eq_left hc] at h; simp at h
    · rw [ite_eq_right hc] at h
      have aux : ∀ (xs : List Memory) (sel : List Memory × Nat),
          x ∈ (xs.foldl (selectStepMem maxItems) sel).1 → x ∈ sel.1 ∨ x ∈ xs := by
        intro xs
        induction xs with
        | nil => intro sel h; exact Or.inl h
        | cons m ms ih =>
            intro sel h
            simp only [List.foldl_cons] at h
            have h' := ih _ h
            cases h' with
            | inl hacc =>
                unfold selectStepMem at hacc
                by_cases hcond : sel.1.length < maxItems ∧ memoryCost m ≤ sel.2
                · rw [ite_eq_left hcond] at hacc
                  simp only [List.mem_append, List.mem_singleton] at hacc
                  cases hacc with
                  | inl hs => exact Or.inl hs
                  | inr hm => exact Or.inr (by simp [hm])
                · rw [ite_eq_right hcond] at hacc
                  exact Or.inl hacc
            | inr hms => exact Or.inr (by simp [hms])
      have h' := aux (dedupeMemories ms) ([], _) h
      cases h' with
      | inl hnil => simp at hnil
      | inr hded => exact mem_dedupeMemories hded

theorem selectDigest_budget (maxItems maxChars : Nat) (ms : List Memory)
    (hMin : MIN_DIGEST_CHARS ≤ maxChars) :
    sumMemoryCost (selectDigest maxItems maxChars ms) + DIGEST_HEADER_RESERVE ≤ maxChars := by
  unfold selectDigest
  by_cases hm : maxItems = 0
  · rw [ite_eq_left hm]; simp [sumMemoryCost]
    unfold DIGEST_HEADER_RESERVE MIN_DIGEST_CHARS at *
    omega
  · rw [ite_eq_right hm]
    by_cases hc : maxChars < MIN_DIGEST_CHARS
    · rw [ite_eq_left hc]; simp [sumMemoryCost]
      unfold DIGEST_HEADER_RESERVE MIN_DIGEST_CHARS at *
      omega
    · rw [ite_eq_right hc]
      have aux : ∀ (xs : List Memory) (sel : List Memory × Nat),
          sumMemoryCost (xs.foldl (selectStepMem maxItems) sel).1 +
              (xs.foldl (selectStepMem maxItems) sel).2 = sumMemoryCost sel.1 + sel.2 := by
        intro xs
        induction xs with
        | nil => intro sel; simp
        | cons m ms ih =>
            intro sel
            simp only [List.foldl_cons]
            exact (ih (selectStepMem maxItems sel m)).trans
              (selectStepMem_sum maxItems sel.1 sel.2 m)
      have h := aux (dedupeMemories ms) ([], maxChars - DIGEST_HEADER_RESERVE)
      simp only [sumMemoryCost, Nat.zero_add] at h
      unfold DIGEST_HEADER_RESERVE MIN_DIGEST_CHARS at *
      omega

theorem selectDigest_length_le_unique (maxItems maxChars : Nat) (ms : List Memory) :
    (selectDigest maxItems maxChars ms).length ≤ (dedupeMemories ms).length := by
  unfold selectDigest
  by_cases hm : maxItems = 0
  · rw [ite_eq_left hm]; simp
  · rw [ite_eq_right hm]
    by_cases hc : maxChars < MIN_DIGEST_CHARS
    · rw [ite_eq_left hc]; simp
    · rw [ite_eq_right hc]
      have aux : ∀ (xs : List Memory) (sel : List Memory × Nat),
          (xs.foldl (selectStepMem maxItems) sel).1.length ≤ sel.1.length + xs.length := by
        intro xs
        induction xs with
        | nil => intro sel; simp
        | cons m ms ih =>
            intro sel
            simp only [List.foldl_cons, List.length_cons]
            have hstep : (selectStepMem maxItems sel m).1.length ≤ sel.1.length + 1 := by
              unfold selectStepMem
              by_cases hcond : sel.1.length < maxItems ∧ memoryCost m ≤ sel.2
              · rw [ite_eq_left hcond]
                simp only [List.length_append, List.length_singleton]
                omega
              · rw [ite_eq_right hcond]
                omega
            have hrest := ih (selectStepMem maxItems sel m)
            omega
      have h := aux (dedupeMemories ms) ([], maxChars - DIGEST_HEADER_RESERVE)
      simpa using h

/-- Omission accounting: selected + omitted = unique candidate count. -/
def omittedCount (uniqueCount selectedCount : Nat) : Nat := uniqueCount - selectedCount

theorem omitted_accounts_for_all (uniqueCount selectedCount : Nat)
    (h : selectedCount ≤ uniqueCount) :
    selectedCount + omittedCount uniqueCount selectedCount = uniqueCount := by
  unfold omittedCount
  omega

theorem digest_selected_plus_omitted (maxItems maxChars : Nat) (ms : List Memory) :
    (selectDigest maxItems maxChars ms).length +
        omittedCount (dedupeMemories ms).length (selectDigest maxItems maxChars ms).length =
      (dedupeMemories ms).length :=
  omitted_accounts_for_all _ _ (selectDigest_length_le_unique maxItems maxChars ms)

-- ─── Bounded relevance arithmetic ───────────────────────────────────────────

/-- Scaled relevance `min(1000, (78*normScore + 22*importanceScaled)/100)`,
mirroring `0.78 * normalized_score + 0.22 * importance` clamped to `[0,1]`. -/
def relevanceMilli (normScore importanceScaled : Nat) : Nat :=
  min 1000 ((78 * normScore + 22 * importanceScaled) / 100)

theorem relevance_bounded (normScore importanceScaled : Nat) :
    relevanceMilli normScore importanceScaled ≤ 1000 :=
  Nat.min_le_left 1000 _

theorem relevance_monotone_score (a b c : Nat) (h : a ≤ b) :
    relevanceMilli a c ≤ relevanceMilli b c := by
  unfold relevanceMilli
  apply Nat.le_min.mpr
  constructor
  · exact Nat.le_trans (Nat.min_le_left 1000 _) (Nat.le_refl 1000)
  · exact Nat.le_trans (Nat.min_le_right 1000 _) (Nat.div_le_div_right (by omega))

-- ─── Redaction contract model ───────────────────────────────────────────────

inductive Segment where
  | plain (text : String)
  | secret (kind : String) (marker : String)
  deriving DecidableEq, Repr

/-- One redaction pass replaces every secret segment with its marker as plain
text; markers are plain text and therefore never rewritten by a re-scan. -/
def redactSegments : List Segment → List Segment
  | [] => []
  | .plain s :: rest => .plain s :: redactSegments rest
  | .secret _ marker :: rest => .plain marker :: redactSegments rest

theorem redactSegments_no_secret_segments (segs : List Segment) :
    (redactSegments segs).all (fun seg =>
      match seg with
      | .secret _ _ => false
      | .plain _ => true) = true := by
  induction segs with
  | nil => rfl
  | cons seg rest ih =>
      cases seg with
      | plain s => simp [redactSegments, ih]
      | secret k m => simp [redactSegments, ih]

theorem redactSegments_idempotent (segs : List Segment) :
    redactSegments (redactSegments segs) = redactSegments segs := by
  induction segs with
  | nil => rfl
  | cons seg rest ih =>
      cases seg with
      | plain s => simp [redactSegments, ih]
      | secret k m => simp [redactSegments, ih]

/-- Configured-secret length floor: shorter placeholders are not replaced. -/
def MIN_CONFIGURED_SECRET_LENGTH : Nat := 8

def shouldReplaceConfiguredSecret (len : Nat) : Bool :=
  decide (MIN_CONFIGURED_SECRET_LENGTH ≤ len)

theorem short_configured_secret_not_replaced (len : Nat) (h : len < 8) :
    shouldReplaceConfiguredSecret len = false := by
  unfold shouldReplaceConfiguredSecret MIN_CONFIGURED_SECRET_LENGTH
  simp [h]

/-- Luhn checksum over modeled digits (least-significant first after reverse). -/
def luhnDouble (d : Nat) : Nat :=
  if d * 2 > 9 then d * 2 - 9 else d * 2

def luhnSumAux : Nat → List Nat → Nat
  | _, [] => 0
  | i, d :: ds =>
      (if i % 2 = 1 then luhnDouble d else d) + luhnSumAux (i + 1) ds

def luhnValid (digits : List Nat) : Bool :=
  luhnSumAux 0 digits.reverse % 10 == 0

def creditCardRedaction (digits : List Nat) : Option String :=
  if luhnValid digits then some "[REDACTED_CC]" else none

theorem invalid_luhn_not_redacted (digits : List Nat) (h : luhnValid digits = false) :
    creditCardRedaction digits = none := by
  simp [creditCardRedaction, h]

/-- Fail-closed public-text boundary (`_redact_public_text`): when the redactor
is unavailable, return a constant mask rather than raw material. -/
def redactPublicText (input : String) (redactor : String → Option String) : String :=
  match redactor input with
  | some out => out
  | none => "[REDACTED]"

theorem public_text_fails_closed (input : String) :
    redactPublicText input (fun _ => none) = "[REDACTED]" := rfl

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def m1 : Memory := { content := "User likes tea", score := 90, importance := 80, chars := 16 }
private def m2 : Memory := { content := "User likes tea", score := 80, importance := 80, chars := 16 }
private def m3 : Memory := { content := "User uses PostgreSQL", score := 70, importance := 60, chars := 22 }

#guard dedupeMemories [m1, m2, m3] == [m1, m3]
#guard (selectDigest 6 1200 [m1, m2, m3]).length == 2
#guard selectDigest 6 79 [m1, m2, m3] == []
#guard selectDigest 0 1200 [m1, m2, m3] == []
#guard (selectDigest 1 1200 [m1, m3]).length == 1
#guard sumMemoryCost (selectDigest 6 80 [m1]) + DIGEST_HEADER_RESERVE ≤ 80
#guard omittedCount 5 2 == 3
#guard relevanceMilli 1000 1000 == 1000
#guard relevanceMilli 0 0 == 0
#guard redactSegments [.plain "a", .secret "openai" "[REDACTED_OPENAI_KEY]", .plain "b"] ==
  [.plain "a", .plain "[REDACTED_OPENAI_KEY]", .plain "b"]
#guard redactSegments (redactSegments [.secret "k" "[M]", .plain "x"]) == redactSegments [.secret "k" "[M]", .plain "x"]
#guard shouldReplaceConfiguredSecret 7 == false
#guard shouldReplaceConfiguredSecret 8 == true
#guard luhnValid [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,2] == true
#guard luhnValid [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,1] == false
#guard creditCardRedaction [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,1] == none
#guard creditCardRedaction [4,2,4,2,4,2,4,2,4,2,4,2,4,2,4,2] == some "[REDACTED_CC]"
#guard redactPublicText "sk-secret" (fun _ => none) == "[REDACTED]"

end MachinaVerification.Memory
