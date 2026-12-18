import MachinaVerification.Basic

/-!
# Receipt compaction, checkpoint, and budget model

Pure model of `machina/core/receipts.py`, `machina/core/checkpoint.py`, and
`machina/core/compression.py` invariants. Token counting is an explicit field
on modeled receipts; hashing/UUIDv5 and real tokenizer behavior are checked by
conformance fixtures against Python rather than reimplemented here.
-/

namespace MachinaVerification.Receipts

-- ─── Generic list helpers ────────────────────────────────────────────────────

/-- Last `n` elements of a list (Python `xs[-n:]`). -/
def takeLast (n : Nat) (xs : List α) : List α := (xs.reverse.take n).reverse

theorem mem_of_mem_take {α : Type} {x : α} {n : Nat} {l : List α}
    (h : x ∈ l.take n) : x ∈ l := by
  induction l generalizing n with
  | nil => simp at h
  | cons y ys ih =>
      cases n with
      | zero => simp at h
      | succ n =>
          simp only [List.take_succ_cons, List.mem_cons] at h
          cases h with
          | inl hxy => subst hxy; simp
          | inr hys => simp [ih hys]

theorem mem_takeLast {α : Type} {x : α} {n : Nat} {xs : List α}
    (h : x ∈ takeLast n xs) : x ∈ xs := by
  unfold takeLast at h
  rw [List.mem_reverse] at h
  have h2 : x ∈ xs.reverse := mem_of_mem_take h
  rw [List.mem_reverse] at h2
  exact h2

theorem all_eq_false_of_mem {α : Type} {p : α → Bool} {x : α} {l : List α}
    (hmem : x ∈ l) (hf : p x = false) : l.all p = false := by
  induction l with
  | nil => simp at hmem
  | cons y ys ih =>
      simp only [List.mem_cons] at hmem
      cases hmem with
      | inl hxy =>
          subst hxy
          simp [hf]
      | inr hys =>
          simp [ih hys]

theorem takeLast_length_le {α : Type} (n : Nat) (xs : List α) :
    (takeLast n xs).length ≤ n := by
  unfold takeLast
  rw [List.length_reverse, List.length_take]
  exact Nat.min_le_left n xs.reverse.length

theorem takeLast_of_le {α : Type} {n : Nat} {xs : List α} (h : xs.length ≤ n) :
    takeLast n xs = xs := by
  unfold takeLast
  have htake : xs.reverse.take n = xs.reverse := by
    apply List.take_of_length_le
    rw [List.length_reverse]
    exact h
  rw [htake, List.reverse_reverse]

-- ─── Excerpt bounding ────────────────────────────────────────────────────────

theorem two_mul_div_three_le (n : Nat) : (n * 2) / 3 ≤ n :=
  Nat.div_le_of_le_mul (by omega)

def ellipsis : List Char := ['.', '.', '.']

theorem ellipsis_length : ellipsis.length = 3 := rfl

/-- Character-level model of `_excerpt` (whitespace collapse and redaction are
separate passes; both only shorten or replace characters). -/
def excerptChars (text : List Char) (maxChars : Nat) : List Char :=
  if text.length ≤ maxChars then text
  else if maxChars ≤ 8 then text.take maxChars
  else
    let head := (maxChars * 2) / 3
    let tail := maxChars - head - 3
    text.take head ++ ellipsis ++ (if tail > 0 then text.drop (text.length - tail) else ([] : List Char))

theorem excerptChars_length_le (text : List Char) (maxChars : Nat) :
    (excerptChars text maxChars).length ≤ maxChars := by
  unfold excerptChars
  by_cases h1 : text.length ≤ maxChars
  · simp [h1]
  · by_cases h2 : maxChars ≤ 8
    · simp [h1, h2, List.length_take]
      omega
    · simp only [h1, h2, ↓reduceIte]
      by_cases ht : maxChars - (maxChars * 2) / 3 - 3 > 0
      · have htakeLen : (text.take ((maxChars * 2) / 3)).length = (maxChars * 2) / 3 := by
          rw [List.length_take]
          exact Nat.min_eq_left (by omega)
        have hdropLen : (text.drop (text.length - (maxChars - (maxChars * 2) / 3 - 3))).length =
            maxChars - (maxChars * 2) / 3 - 3 := by
          rw [List.length_drop]
          omega
        simp only [ht, ↓reduceIte, List.length_append, ellipsis_length, htakeLen, hdropLen]
        omega
      · have htakeLen : (text.take ((maxChars * 2) / 3)).length = (maxChars * 2) / 3 := by
          rw [List.length_take]
          exact Nat.min_eq_left (by omega)
        simp only [ht, ↓reduceIte, List.length_append, ellipsis_length, htakeLen, List.length_nil]
        omega

-- ─── Checkpoint task-brief bound ─────────────────────────────────────────────

def truncMarker : List Char := "\n[... task truncated ...]\n".toList

theorem truncMarker_length : truncMarker.length = 26 := by decide

/-- Character model of `bound_task_brief`; the adapter passes the stripped
brief, matching `text.strip()`. -/
def boundTaskBrief (text : List Char) (limit : Nat := 1600) : List Char :=
  if limit = 0 then []
  else if text.length ≤ limit then text
  else if limit ≤ truncMarker.length then text.take limit
  else
    let keep := limit - truncMarker.length
    let head := (keep * 2) / 3
    text.take head ++ truncMarker ++ text.drop (text.length - (keep - head))

/-- Bounding never exceeds the requested limit (including limit 0 → empty). -/
theorem boundTaskBrief_length_le (text : List Char) (limit : Nat) :
    (boundTaskBrief text limit).length ≤ limit := by
  unfold boundTaskBrief
  by_cases h0 : limit = 0
  · simp [h0]
  · by_cases h1 : text.length ≤ limit
    · simp [h0, h1]
    · by_cases h2 : limit ≤ truncMarker.length
      · rw [ite_eq_right h0, ite_eq_right h1, ite_eq_left h2, List.length_take]
        exact Nat.min_le_left limit text.length
      · rw [ite_eq_right h0, ite_eq_right h1, ite_eq_right h2]
        have hm : truncMarker.length = 26 := truncMarker_length
        have hheadLe := two_mul_div_three_le (limit - 26)
        have hheadText : ((limit - 26) * 2) / 3 ≤ text.length := by omega
        rw [List.length_append, List.length_append, List.length_take, List.length_drop, hm,
          Nat.min_eq_left hheadText]
        omega

-- ─── Checkpoint validation and instruction precedence ───────────────────────

def isSpaceChar (c : Char) : Bool :=
  c == ' ' || c == '\t' || c == '\n' || c == '\r'

def nonBlank (s : String) : Bool := s.toList.any (fun c => !isSpaceChar c)

structure Finding where
  finding : String
  count : Nat
  deriving DecidableEq, Repr

structure Checkpoint where
  objective : String := ""
  expectedArtifact : String := ""
  constraints : List String := []
  readOnlyScope : String := ""
  findings : List Finding := []
  unresolvedQuestions : List String := []
  nextAction : String := ""
  taskBrief : List Char := []
  deriving DecidableEq, Repr

def checkpointValid (c : Checkpoint) : Bool :=
  nonBlank c.objective && nonBlank c.expectedArtifact && nonBlank c.nextAction &&
    c.findings.all (fun f => nonBlank f.finding)

/-- `validate_checkpoint` on typed input: required fields/types are enforced by
the structure; non-empty strings and findings are checked; task brief is bounded. -/
def validateCheckpoint (c : Checkpoint) : Option Checkpoint :=
  if checkpointValid c then
    some { c with taskBrief := boundTaskBrief c.taskBrief 1600 }
  else none

theorem checkpointValid_of_some {c v : Checkpoint}
    (h : validateCheckpoint c = some v) : checkpointValid c = true := by
  unfold validateCheckpoint at h
  split at h
  next hc => exact hc
  · simp at h

theorem validate_nonblank_fields {c v : Checkpoint}
    (h : validateCheckpoint c = some v) :
    nonBlank v.objective = true ∧ nonBlank v.expectedArtifact = true ∧
      nonBlank v.nextAction = true ∧ ∀ f ∈ v.findings, nonBlank f.finding = true := by
  have hc := checkpointValid_of_some h
  unfold checkpointValid at hc
  simp only [Bool.and_eq_true] at hc
  obtain ⟨⟨⟨ho, ha⟩, hn⟩, hf⟩ := hc
  have hvobj : v.objective = c.objective := by
    unfold validateCheckpoint at h
    split at h
    · injection h with hv; subst hv; rfl
    · simp at h
  have hvart : v.expectedArtifact = c.expectedArtifact := by
    unfold validateCheckpoint at h
    split at h
    · injection h with hv; subst hv; rfl
    · simp at h
  have hvnxt : v.nextAction = c.nextAction := by
    unfold validateCheckpoint at h
    split at h
    · injection h with hv; subst hv; rfl
    · simp at h
  have hvfind : v.findings = c.findings := by
    unfold validateCheckpoint at h
    split at h
    · injection h with hv; subst hv; rfl
    · simp at h
  refine ⟨by rw [hvobj]; exact ho, by rw [hvart]; exact ha, by rw [hvnxt]; exact hn, ?_⟩
  intro f hfmem
  rw [hvfind] at hfmem
  exact List.all_eq_true.mp hf f hfmem

theorem validate_bounds_task_brief {c v : Checkpoint}
    (h : validateCheckpoint c = some v) : v.taskBrief.length ≤ 1600 := by
  unfold validateCheckpoint at h
  split at h
  · injection h with hv
    subst hv
    exact boundTaskBrief_length_le c.taskBrief 1600
  · simp at h

theorem validate_rejects_blank_objective (c : Checkpoint)
    (h : nonBlank c.objective = false) : validateCheckpoint c = none := by
  unfold validateCheckpoint
  have hc : checkpointValid c = false := by simp [checkpointValid, h]
  simp [hc]

theorem validate_rejects_blank_next_action (c : Checkpoint)
    (h : nonBlank c.nextAction = false) : validateCheckpoint c = none := by
  unfold validateCheckpoint
  have hc : checkpointValid c = false := by simp [checkpointValid, h]
  simp [hc]

theorem validate_rejects_blank_finding (c : Checkpoint) (f : Finding)
    (hmem : f ∈ c.findings) (hblank : nonBlank f.finding = false) :
    validateCheckpoint c = none := by
  unfold validateCheckpoint
  have hc : checkpointValid c = false := by
    have hall : c.findings.all (fun f => nonBlank f.finding) = false :=
      all_eq_false_of_mem hmem hblank
    simp [checkpointValid, hall]
  simp [hc]

/-- `effective_instruction`: a nonblank latest explicit instruction always wins;
otherwise the checkpoint's next action is used; otherwise none. -/
def effectiveInstruction (cp : Option Checkpoint) (latest : Option String) :
    Option String :=
  match latest with
  | some s => if nonBlank s then some s else match cp with
      | some c => if nonBlank c.nextAction then some c.nextAction else none
      | none => none
  | none => match cp with
      | some c => if nonBlank c.nextAction then some c.nextAction else none
      | none => none

theorem latest_instruction_overrides (cp : Option Checkpoint) (s : String)
    (h : nonBlank s = true) : effectiveInstruction cp (some s) = some s := by
  simp [effectiveInstruction, h]

theorem effective_instruction_falls_back (cp : Option Checkpoint) (s : String)
    (h : nonBlank s = false) :
    effectiveInstruction cp (some s) =
      match cp with
      | some c => if nonBlank c.nextAction then some c.nextAction else none
      | none => none := by
  simp [effectiveInstruction, h]

theorem effective_instruction_none_none :
    effectiveInstruction none none = none := rfl

-- ─── Receipts: pairing, dedupe, bound ───────────────────────────────────────

inductive ReceiptKind where
  | user
  | assistant
  | tool
  | result
  | memory
  | system
  | summary
  deriving DecidableEq, Repr, BEq

structure Receipt where
  kind : ReceiptKind := .user
  chunkId : String := ""
  text : String := ""
  tool : String := ""
  target : String := ""
  status : String := ""
  artifact : String := ""
  resultChunkId : String := ""
  tokens : Nat := 0
  deriving DecidableEq, Repr

def MAX_RECEIPTS : Nat := 64

def receiptKey (r : Receipt) : ReceiptKind × String := (r.kind, r.chunkId)

def dedupeStep (acc : List Receipt) (r : Receipt) : List Receipt :=
  if acc.any (fun x => receiptKey x == receiptKey r) then acc else acc ++ [r]

def dedupeReceipts (rs : List Receipt) : List Receipt :=
  rs.foldl dedupeStep []

theorem foldl_grow_length_le {α : Type} (step : List α → α → List α)
    (hstep : ∀ acc x, (step acc x).length ≤ acc.length + 1)
    (xs : List α) (init : List α) :
    (xs.foldl step init).length ≤ init.length + xs.length := by
  induction xs generalizing init with
  | nil => simp
  | cons x xs ih =>
      simp only [List.foldl_cons, List.length_cons]
      have h1 := hstep init x
      have h2 := ih (step init x)
      omega

theorem dedupeReceipts_length_le (rs : List Receipt) :
    (dedupeReceipts rs).length ≤ rs.length := by
  unfold dedupeReceipts
  have h := foldl_grow_length_le dedupeStep
    (by intro acc r; unfold dedupeStep; split <;> simp_all) rs []
  simpa using h

theorem mem_dedupeReceipts_aux {r : Receipt} :
    ∀ (xs init : List Receipt),
      r ∈ xs.foldl dedupeStep init → r ∈ init ∨ r ∈ xs := by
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
          unfold dedupeStep at hacc
          by_cases hc : init.any (fun y => receiptKey y == receiptKey x) = true
          · rw [ite_eq_left hc] at hacc
            exact Or.inl hacc
          · rw [ite_eq_right hc] at hacc
            simp only [List.mem_append, List.mem_singleton] at hacc
            cases hacc with
            | inl hi => exact Or.inl hi
            | inr hx => exact Or.inr (by simp [hx])
      | inr hxs => exact Or.inr (by simp [hxs])

theorem mem_dedupeReceipts {r : Receipt} {rs : List Receipt}
    (h : r ∈ dedupeReceipts rs) : r ∈ rs := by
  unfold dedupeReceipts at h
  have h' := mem_dedupeReceipts_aux rs [] h
  cases h' with
  | inl hinit => simp at hinit
  | inr hxs => exact hxs

def boundReceipts (rs : List Receipt) : List Receipt :=
  if rs.length ≤ MAX_RECEIPTS then rs else takeLast MAX_RECEIPTS rs

theorem boundReceipts_length_le (rs : List Receipt) :
    (boundReceipts rs).length ≤ MAX_RECEIPTS := by
  unfold boundReceipts
  split
  next h => exact h
  · exact takeLast_length_le _ _

theorem mem_boundReceipts {r : Receipt} {rs : List Receipt}
    (h : r ∈ boundReceipts rs) : r ∈ rs := by
  unfold boundReceipts at h
  split at h
  · exact h
  · exact mem_takeLast h

/-- Tool call/result merging preserves both exact chunk pointers. -/
def mergeToolPair (call result : Receipt) : Receipt :=
  { call with
    kind := .tool
    resultChunkId := result.chunkId
    status := result.status
    artifact := result.artifact
    text := result.text }

theorem mergeToolPair_preserves_pointers (call result : Receipt) :
    (mergeToolPair call result).chunkId = call.chunkId ∧
      (mergeToolPair call result).resultChunkId = result.chunkId := by
  exact ⟨rfl, rfl⟩

-- ─── Budgeted selection (monotonic selected cost, 64-receipt cap) ───────────

def selectStep (limit : Nat) (acc : List Receipt × Nat) (r : Receipt) :
    List Receipt × Nat :=
  let sel := acc.1
  let rem := acc.2
  let cost := r.tokens + 1
  if sel.length < limit && cost ≤ rem then (sel ++ [r], rem - cost) else acc

def greedySelect (budget headerCost limit : Nat) (rs : List Receipt) : List Receipt :=
  (rs.foldl (selectStep limit) ([], if headerCost ≤ budget then budget - headerCost else 0)).1

def sumCost : List Receipt → Nat
  | [] => 0
  | r :: rs => (r.tokens + 1) + sumCost rs

theorem sumCost_append (xs ys : List Receipt) :
    sumCost (xs ++ ys) = sumCost xs + sumCost ys := by
  induction xs with
  | nil => simp [sumCost]
  | cons x xs ih => simp [sumCost, ih]; omega

theorem selectStep_length_le (limit : Nat) (sel : List Receipt) (rem : Nat)
    (r : Receipt) (hsel : sel.length ≤ limit) :
    (selectStep limit (sel, rem) r).1.length ≤ limit := by
  unfold selectStep
  by_cases hc : (sel.length < limit && r.tokens + 1 ≤ rem) = true
  · rw [ite_eq_left hc]
    have hlen : sel.length < limit := of_decide_eq_true (Bool.and_eq_true_iff.mp hc).1
    simp only [List.length_append, List.length_singleton]
    omega
  · rw [ite_eq_right hc]
    exact hsel

theorem selectStep_sum (limit : Nat) (sel : List Receipt) (rem : Nat)
    (r : Receipt) :
    sumCost (selectStep limit (sel, rem) r).1 + (selectStep limit (sel, rem) r).2 =
      sumCost sel + rem := by
  unfold selectStep
  by_cases hc : (sel.length < limit && r.tokens + 1 ≤ rem) = true
  · rw [ite_eq_left hc]
    have hle : r.tokens + 1 ≤ rem := of_decide_eq_true (Bool.and_eq_true_iff.mp hc).2
    simp only [sumCost_append, sumCost]
    omega
  · rw [ite_eq_right hc]

theorem greedySelect_length_le (budget headerCost limit : Nat) (rs : List Receipt) :
    (greedySelect budget headerCost limit rs).length ≤ limit := by
  unfold greedySelect
  have aux : ∀ (xs : List Receipt) (sel : List Receipt) (rem : Nat),
      sel.length ≤ limit → (xs.foldl (selectStep limit) (sel, rem)).1.length ≤ limit := by
    intro xs
    induction xs with
    | nil => intro sel rem h; simpa using h
    | cons r rs ih =>
        intro sel rem h
        simp only [List.foldl_cons]
        exact ih _ _ (selectStep_length_le limit sel rem r h)
  exact aux rs [] _ (Nat.zero_le _)

theorem greedySelect_cost_le (budget headerCost limit : Nat) (rs : List Receipt)
    (hHeader : headerCost ≤ budget) :
    sumCost (greedySelect budget headerCost limit rs) + headerCost ≤ budget := by
  unfold greedySelect
  have hstart : (if headerCost ≤ budget then budget - headerCost else 0) = budget - headerCost := by
    simp [hHeader]
  have aux : ∀ (xs : List Receipt) (sel : List Receipt) (rem : Nat),
      sumCost (xs.foldl (selectStep limit) (sel, rem)).1 +
          (xs.foldl (selectStep limit) (sel, rem)).2 = sumCost sel + rem := by
    intro xs
    induction xs with
    | nil => intro sel rem; simp
    | cons r rs ih =>
        intro sel rem
        simp only [List.foldl_cons]
        exact (ih (selectStep limit (sel, rem) r).1 (selectStep limit (sel, rem) r).2).trans
          (selectStep_sum limit sel rem r)
  rw [hstart]
  rw [hstart] at *
  have h := aux rs [] (budget - headerCost)
  simp only [sumCost, Nat.zero_add] at h
  omega

theorem selectStep_mem {x : Receipt} {limit : Nat} {sel : List Receipt} {rem : Nat}
    {r : Receipt} (h : x ∈ (selectStep limit (sel, rem) r).1) :
    x ∈ sel ∨ x = r := by
  unfold selectStep at h
  by_cases hc : (sel.length < limit && r.tokens + 1 ≤ rem) = true
  · rw [ite_eq_left hc] at h
    simp only [List.mem_append, List.mem_singleton] at h
    cases h with
    | inl hsel => exact Or.inl hsel
    | inr hx => exact Or.inr hx
  · rw [ite_eq_right hc] at h
    exact Or.inl h

theorem greedySelect_mem {x : Receipt} {budget headerCost limit : Nat}
    {rs : List Receipt} (h : x ∈ greedySelect budget headerCost limit rs) :
    x ∈ rs := by
  unfold greedySelect at h
  have aux : ∀ (xs : List Receipt) (sel : List Receipt) (rem : Nat),
      x ∈ (xs.foldl (selectStep limit) (sel, rem)).1 → x ∈ sel ∨ x ∈ xs := by
    intro xs
    induction xs with
    | nil => intro sel rem h; exact Or.inl h
    | cons r rs ih =>
        intro sel rem h
        simp only [List.foldl_cons] at h
        have h' := ih _ _ h
        cases h' with
        | inl hacc =>
            have hm := selectStep_mem hacc
            cases hm with
            | inl hsel => exact Or.inl hsel
            | inr hxr => exact Or.inr (by simp [hxr])
        | inr hxs => exact Or.inr (by simp [hxs])
  have h' := aux rs [] _ h
  cases h' with
  | inl hnil => simp at hnil
  | inr hxs => exact hxs

-- ─── Compression recent-window split ────────────────────────────────────────

/-- Newest-first split used by `ContextCompressor._split_preserve_recent`
before tool-pair closure grows the preserved side. -/
def splitRecent (chunks : List α) (preserve : Nat) : List α × List α :=
  (chunks.take preserve, chunks.drop preserve)

theorem splitRecent_partition (chunks : List α) (preserve : Nat) :
    (splitRecent chunks preserve).1 ++ (splitRecent chunks preserve).2 = chunks := by
  unfold splitRecent
  exact List.take_append_drop preserve chunks

theorem splitRecent_preserved_prefix (chunks : List α) (preserve : Nat) :
    (splitRecent chunks preserve).1 = chunks.take preserve := rfl

-- ─── Working ledger folding and bounds ──────────────────────────────────────

structure ArtifactEntry where
  artifact : String
  tool : String := ""
  chunkId : String := ""
  deriving DecidableEq, Repr

structure FailureEntry where
  tool : String
  status : String := ""
  text : String := ""
  chunkId : String := ""
  deriving DecidableEq, Repr

structure OutcomeEntry where
  tool : String
  status : String := ""
  text : String := ""
  chunkId : String := ""
  deriving DecidableEq, Repr

structure NoteEntry where
  text : String
  chunkId : String := ""
  deriving DecidableEq, Repr

structure Ledger where
  artifacts : List ArtifactEntry := []
  targets : List String := []
  failures : List FailureEntry := []
  outcomes : List OutcomeEntry := []
  notes : List NoteEntry := []
  toolCount : Nat := 0
  deriving DecidableEq, Repr

def MAX_LEDGER_ARTIFACTS : Nat := 12
def MAX_LEDGER_TARGETS : Nat := 12
def MAX_LEDGER_FAILURES : Nat := 6
def MAX_LEDGER_OUTCOMES : Nat := 12
def MAX_LEDGER_NOTES : Nat := 12

def addUnique {α : Type} [DecidableEq α] (xs : List α) (v : α) : List α :=
  if v ∈ xs then xs else xs ++ [v]

theorem addUnique_mem_old {α : Type} [DecidableEq α] {x y : α} {xs : List α}
    (h : x ∈ xs) : x ∈ addUnique xs y := by
  unfold addUnique
  by_cases hc : y ∈ xs
  · rw [ite_eq_left hc]; exact h
  · rw [ite_eq_right hc]; simp [h]

theorem addUnique_mem_new {α : Type} [DecidableEq α] (xs : List α) (y : α) :
    y ∈ addUnique xs y := by
  unfold addUnique
  by_cases hc : y ∈ xs
  · rw [ite_eq_left hc]; exact hc
  · rw [ite_eq_right hc]; simp

def upsertArtifact (xs : List ArtifactEntry) (a : ArtifactEntry) : List ArtifactEntry :=
  xs.filter (fun e => !(e.artifact == a.artifact)) ++ [a]

theorem upsertArtifact_mem_new (xs : List ArtifactEntry) (a : ArtifactEntry) :
    a ∈ upsertArtifact xs a := by
  unfold upsertArtifact
  simp

theorem upsertArtifact_mem_old (xs : List ArtifactEntry) (a b : ArtifactEntry)
    (hmem : b ∈ xs) (hNe : b.artifact ≠ a.artifact) :
    b ∈ upsertArtifact xs a := by
  unfold upsertArtifact
  simp only [List.mem_append, List.mem_singleton]
  left
  apply List.mem_filter.mpr
  refine ⟨hmem, ?_⟩
  simp [hNe]

def isFailureStatus (s : String) : Bool :=
  s == "error" || s == "failed" || s == "failure" || s == "denied" || s == "permission denied"

def hasDecisionPrefix (s : String) : Bool :=
  ["decision", "decided", "plan:", "next:", "todo", "blocker", "constraint"].any (fun p => s.startsWith p)

def receiptTarget (r : Receipt) : String :=
  if r.target != "" then r.target else r.tool

def applyReceipt (l : Ledger) (r : Receipt) : Ledger :=
  match r.kind with
  | .memory =>
      if r.text == "" then l
      else { l with notes := addUnique l.notes { text := r.text, chunkId := r.chunkId } }
  | .assistant =>
      if hasDecisionPrefix r.text then
        { l with notes := addUnique l.notes { text := r.text, chunkId := r.chunkId } }
      else l
  | .tool | .result =>
      let pointer := if r.resultChunkId != "" then r.resultChunkId else r.chunkId
      let tool := if r.tool != "" then r.tool else "tool"
      let target := receiptTarget r
      let l1 := { l with
        toolCount := l.toolCount + 1
        artifacts :=
          if r.artifact == "" then l.artifacts
          else upsertArtifact l.artifacts { artifact := r.artifact, tool := tool, chunkId := pointer }
        targets := if target == "" then l.targets else addUnique l.targets target }
      if isFailureStatus r.status then
        let status := if r.status == "" then "failed" else r.status
        let failure : FailureEntry := { tool := tool, status := status, text := r.text, chunkId := pointer }
        { l1 with failures := addUnique l1.failures failure }
      else if r.text != "" then
        let status := if r.status == "" then "ok" else r.status
        let outcome : OutcomeEntry := { tool := tool, status := status, text := r.text, chunkId := pointer }
        { l1 with outcomes := addUnique l1.outcomes outcome }
      else l1
  | _ => l

def foldReceipts (rs : List Receipt) (init : Ledger) : Ledger :=
  rs.foldl applyReceipt init

def mergeLedger (acc : Ledger) (l : Ledger) : Ledger :=
  { artifacts := l.artifacts.foldl upsertArtifact acc.artifacts
    targets := l.targets.foldl addUnique acc.targets
    failures := l.failures.foldl addUnique acc.failures
    outcomes := l.outcomes.foldl addUnique acc.outcomes
    notes := l.notes.foldl addUnique acc.notes
    toolCount := acc.toolCount }

def buildLedger (receipts : List Receipt) (prior : List Ledger := []) : Ledger :=
  foldReceipts receipts (prior.foldl mergeLedger {})

def boundLedger (l : Ledger) : Ledger :=
  { l with
    artifacts := takeLast MAX_LEDGER_ARTIFACTS l.artifacts
    targets := takeLast MAX_LEDGER_TARGETS l.targets
    failures := takeLast MAX_LEDGER_FAILURES l.failures
    outcomes := takeLast MAX_LEDGER_OUTCOMES l.outcomes
    notes := takeLast MAX_LEDGER_NOTES l.notes }

theorem boundLedger_artifacts_le (l : Ledger) :
    (boundLedger l).artifacts.length ≤ MAX_LEDGER_ARTIFACTS :=
  takeLast_length_le _ _

theorem boundLedger_targets_le (l : Ledger) :
    (boundLedger l).targets.length ≤ MAX_LEDGER_TARGETS :=
  takeLast_length_le _ _

theorem boundLedger_failures_le (l : Ledger) :
    (boundLedger l).failures.length ≤ MAX_LEDGER_FAILURES :=
  takeLast_length_le _ _

theorem boundLedger_outcomes_le (l : Ledger) :
    (boundLedger l).outcomes.length ≤ MAX_LEDGER_OUTCOMES :=
  takeLast_length_le _ _

theorem boundLedger_notes_le (l : Ledger) :
    (boundLedger l).notes.length ≤ MAX_LEDGER_NOTES :=
  takeLast_length_le _ _

theorem boundLedger_toolCount (l : Ledger) : (boundLedger l).toolCount = l.toolCount := rfl

-- ─── Concrete executable unit checks (part 1) ───────────────────────────────

#guard nonBlank "  objective " == true
#guard nonBlank "   " == false
#guard nonBlank "" == false
#guard truncMarker.length == 26
#guard (boundTaskBrief ("x".toList) 0).length == 0
#guard (boundTaskBrief (List.replicate 5000 'x') 1600).length == 1600
#guard (boundTaskBrief (List.replicate 5000 'x') 20).length == 20
#guard (excerptChars (List.replicate 1000 'a') 220).length == 220
#guard (excerptChars (List.replicate 1000 'a') 5).length == 5
#guard (excerptChars "hello".toList 10) == "hello".toList
#guard validateCheckpoint { objective := "o", expectedArtifact := "a", constraints := ["c"], findings := [{ finding := "f", count := 2 }], nextAction := "n" } ==
  some { objective := "o", expectedArtifact := "a", constraints := ["c"], findings := [{ finding := "f", count := 2 }], nextAction := "n" }
#guard validateCheckpoint { objective := "  ", expectedArtifact := "a", nextAction := "n" } == none
#guard effectiveInstruction (some { nextAction := "checkpoint next" }) none == some "checkpoint next"
#guard effectiveInstruction (some { nextAction := "checkpoint next" }) (some "latest ask") == some "latest ask"
#guard effectiveInstruction (some { nextAction := "checkpoint next" }) (some "   ") == some "checkpoint next"

-- ─── Concrete executable unit checks (part 2) ───────────────────────────────

private def rToolA : Receipt :=
  { kind := .tool, chunkId := "c1", tool := "read_file", target := "src/a.py", text := "ok", status := "ok", tokens := 10 }

private def rToolB : Receipt :=
  { kind := .tool, chunkId := "c1", tool := "read_file", target := "src/a.py", text := "dup", tokens := 10 }

private def rMemory : Receipt :=
  { kind := .memory, chunkId := "c2", text := "User prefers pytest", tokens := 5 }

#guard (dedupeReceipts [rToolA, rToolB, rMemory]).length == 2
#guard (boundReceipts (List.replicate 100 rToolA)).length == 64
#guard (mergeToolPair { rToolA with chunkId := "call1" } { rToolA with chunkId := "res1" }) == { rToolA with kind := .tool, chunkId := "call1", resultChunkId := "res1" }
#guard sumCost (greedySelect 100 20 64 [rToolA, rMemory]) == 17
#guard (greedySelect 20 20 64 [rToolA]).length == 0
#guard (greedySelect 100 20 1 [rToolA, rMemory]).length == 1
#guard (greedySelect 100 20 0 [rToolA, rMemory]).length == 0
#guard (splitRecent [1, 2, 3, 4, 5] 3) == ([1, 2, 3], [4, 5])
#guard (boundLedger (buildLedger [rToolA, rMemory] [])).toolCount == 1
#guard (buildLedger [rToolA] []).targets == ["src/a.py"]
#guard (buildLedger [rToolA, rToolB] []).targets == ["src/a.py"]

end MachinaVerification.Receipts

