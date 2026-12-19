import MachinaVerification.Basic

/-!
# Context pipeline deterministic kernels

Pure models of:
- `machina/core/chunking.py`: target/hard clamp arithmetic and a line-partition
  model of structural chunk closing (whole lines only, ordered partition,
  nonempty chunks, fence-aware/natural-boundary close predicate).
- `machina/core/assembler.py`: deterministic offline token estimate arithmetic
  (empty -> 0, nonempty -> positive; weighted quarter units).
- `machina/core/prompt_archive.py`: query length/dedupe/limit selection, archive
  hit merge by key/agreement score with excluded ids/digests, and greedy
  max-items/max-chars bounded selection.
- `machina/core/continuity.py`: summary length cap and history ordering helpers.

PostgreSQL context/archive storage, tiktoken encoding/model loading, markdown
heading/fence regex parsing, full prompt assembly rendering, and network/RAG
retrieval are unmodeled; conformance fixtures + repository tests cover them.
-/

namespace MachinaVerification.Context

-- ─── Chunking (`core/chunking.py`) ──────────────────────────────────────────

def clampChunkTarget (target : Nat) : Nat := max 256 target
def clampChunkHardMax (target hardMax : Nat) : Nat :=
  max (clampChunkTarget target) hardMax

theorem clampChunkTarget_ge_256 (target : Nat) : 256 ≤ clampChunkTarget target := by
  unfold clampChunkTarget; omega
theorem clampChunkHardMax_ge_target (target hardMax : Nat) :
    clampChunkTarget target ≤ clampChunkHardMax target hardMax := by
  unfold clampChunkHardMax; omega
theorem clampChunkHardMax_ge_256 (target hardMax : Nat) :
    256 ≤ clampChunkHardMax target hardMax := by
  have h := clampChunkHardMax_ge_target target hardMax
  have h2 := clampChunkTarget_ge_256 target
  omega

structure ChunkLine where
  len : Nat := 0
  naturalBoundary : Bool := false
  opensFence : Bool := false
  closesFence : Bool := false
  deriving DecidableEq, Repr

structure ChunkState where
  done : List (List ChunkLine) := []
  current : List ChunkLine := []
  used : Nat := 0
  fence : Bool := false
  deriving DecidableEq, Repr

def nextFenceState (fence : Bool) (line : ChunkLine) : Bool :=
  if !fence && line.opensFence then true
  else if fence && line.closesFence then false
  else fence

def chunkShouldClose (target hard : Nat) (fence : Bool) (line : ChunkLine) (used : Nat) :
    Bool :=
  if used < target then false
  else if fence && used < hard then false
  else if used < hard && !line.naturalBoundary then false
  else true

def chunkStep (target hard : Nat) (st : ChunkState) (line : ChunkLine) : ChunkState :=
  let current' := st.current ++ [line]
  let used' := st.used + line.len
  let fence' := nextFenceState st.fence line
  if chunkShouldClose target hard fence' line used' then
    { st with done := st.done ++ [current'], current := [], used := 0, fence := fence' }
  else
    { st with current := current', used := used', fence := fence' }

def chunkLinesModel (target hard : Nat) (lines : List ChunkLine) : List (List ChunkLine) :=
  let st := lines.foldl (chunkStep target hard) {}
  if st.current.isEmpty then st.done else st.done ++ [st.current]

theorem chunkStep_flatten (target hard : Nat) (st : ChunkState) (line : ChunkLine) :
    (chunkStep target hard st line).done.flatten ++
        (chunkStep target hard st line).current =
      st.done.flatten ++ st.current ++ [line] := by
  unfold chunkStep
  by_cases hc : chunkShouldClose target hard (nextFenceState st.fence line) line
      (st.used + line.len) = true
  · rw [ite_eq_left hc]
    simp
  · rw [ite_eq_right hc]
    simp

theorem chunkFold_flatten (target hard : Nat) (lines : List ChunkLine) (st : ChunkState) :
    (lines.foldl (chunkStep target hard) st).done.flatten ++
        (lines.foldl (chunkStep target hard) st).current =
      st.done.flatten ++ st.current ++ lines := by
  induction lines generalizing st with
  | nil => simp
  | cons line rest ih =>
      simp only [List.foldl_cons]
      rw [ih (chunkStep target hard st line)]
      rw [chunkStep_flatten]
      simp [List.append_assoc]

theorem chunkLinesModel_flatten (target hard : Nat) (lines : List ChunkLine) :
    (chunkLinesModel target hard lines).flatten = lines := by
  unfold chunkLinesModel
  have h := chunkFold_flatten target hard lines {}
  dsimp only at h ⊢
  have hnil : List.flatten ({} : ChunkState).done = [] := rfl
  rw [hnil] at h
  simp only [List.nil_append, List.append_nil] at h
  by_cases he : (List.foldl (chunkStep target hard) ({} : ChunkState) lines).current.isEmpty = true
  · rw [ite_eq_left he]
    have hcur : (List.foldl (chunkStep target hard) ({} : ChunkState) lines).current = [] :=
      List.isEmpty_iff.mp he
    rw [hcur] at h
    simpa using h
  · rw [ite_eq_right he]
    simp only [List.flatten_append, List.flatten_singleton]
    exact h

theorem chunkStep_done_nonempty (target hard : Nat) (st : ChunkState) (line : ChunkLine)
    (h : ∀ c ∈ st.done, c ≠ []) :
    ∀ c ∈ (chunkStep target hard st line).done, c ≠ [] := by
  intro c hc
  unfold chunkStep at hc
  by_cases hcl : chunkShouldClose target hard (nextFenceState st.fence line) line
      (st.used + line.len) = true
  · rw [ite_eq_left hcl] at hc
    simp only [List.mem_append, List.mem_singleton] at hc
    rcases hc with hmem | hnew
    · exact h c hmem
    · subst hnew
      simp
  · rw [ite_eq_right hcl] at hc
    exact h c hc

theorem chunkLinesModel_chunks_nonempty (target hard : Nat) (lines : List ChunkLine) :
    ∀ c ∈ chunkLinesModel target hard lines, c ≠ [] := by
  intro c hc
  unfold chunkLinesModel at hc
  have hdone : ∀ d ∈ (lines.foldl (chunkStep target hard) ({} : ChunkState)).done, d ≠ [] := by
    have aux : ∀ (ls : List ChunkLine) (st : ChunkState),
        (∀ d ∈ st.done, d ≠ []) →
        ∀ d ∈ (ls.foldl (chunkStep target hard) st).done, d ≠ [] := by
      intro ls
      induction ls with
      | nil => intro st hst d hd; exact hst d hd
      | cons line rest ih =>
          intro st hst d hd
          simp only [List.foldl_cons] at hd
          exact ih (chunkStep target hard st line)
            (chunkStep_done_nonempty target hard st line hst) d hd
    exact aux lines {} (by simp)
  by_cases he : (List.foldl (chunkStep target hard) ({} : ChunkState) lines).current.isEmpty = true
  · rw [ite_eq_left he] at hc
    exact hdone c hc
  · rw [ite_eq_right he] at hc
    simp only [List.mem_append, List.mem_singleton] at hc
    rcases hc with hmem | hnew
    · exact hdone c hmem
    · subst hnew
      intro hempty
      apply he
      exact List.isEmpty_iff.mpr hempty

-- ─── Deterministic fallback token counting (`core/assembler.py`) ────────────

def asciiFallbackTokensModel (chars : Nat) : Nat :=
  if chars = 0 then 0 else (chars + 3) / 4

theorem asciiFallbackTokensModel_empty : asciiFallbackTokensModel 0 = 0 := rfl

theorem asciiFallbackTokensModel_positive (chars : Nat) (h : chars ≠ 0) :
    0 < asciiFallbackTokensModel chars := by
  unfold asciiFallbackTokensModel
  simp only [h, ite_false]
  apply Nat.div_pos
  · omega
  · decide

def weightedTokenCountModel (weights : List Nat) : Nat :=
  if weights.isEmpty then 0
  else (weights.foldl (fun acc w => acc + w) 0 + 3) / 4

theorem weightedTokenCountModel_empty : weightedTokenCountModel [] = 0 := rfl

theorem foldl_add_shift (ws : List Nat) (init : Nat) :
    ws.foldl (fun acc x => acc + x) init =
      init + ws.foldl (fun acc x => acc + x) 0 := by
  induction ws generalizing init with
  | nil => simp
  | cons x xs ih =>
      simp only [List.foldl_cons, Nat.zero_add]
      rw [ih (init + x), ih x]
      omega

theorem weightedTokenCountModel_positive (weights : List Nat) (h : weights ≠ [])
    (hpos : ∀ w ∈ weights, 0 < w) :
    0 < weightedTokenCountModel weights := by
  unfold weightedTokenCountModel
  cases weights with
  | nil => contradiction
  | cons w ws =>
      simp only [List.isEmpty_cons, Bool.false_eq_true, ite_false]
      have hw : 0 < w := hpos w (by simp)
      have hfold := foldl_add_shift ws w
      have hfold' : (w :: ws).foldl (fun acc x => acc + x) 0 =
          w + ws.foldl (fun acc x => acc + x) 0 := by
        simp only [List.foldl_cons, Nat.zero_add]
        exact hfold
      rw [hfold']
      exact Nat.div_pos (by omega) (by decide)

def charQuarterWeightModel (code : Nat) : Nat :=
  if code < 0x80 then 1
  else if (0x3000 ≤ code ∧ code ≤ 0x303F) ∨ (0x4E00 ≤ code ∧ code ≤ 0x9FFF) ∨
      (0xF900 ≤ code ∧ code ≤ 0xFAFF) ∨ (0xFF00 ≤ code ∧ code ≤ 0xFFEF) then 4
  else if (0x3040 ≤ code ∧ code ≤ 0x30FF) ∨ (0xAC00 ≤ code ∧ code ≤ 0xD7AF) then 3
  else 2

theorem charQuarterWeightModel_positive (code : Nat) : 0 < charQuarterWeightModel code := by
  unfold charQuarterWeightModel
  split <;> try omega
  split <;> try omega
  split <;> omega

theorem charQuarterWeightModel_le_four (code : Nat) : charQuarterWeightModel code ≤ 4 := by
  unfold charQuarterWeightModel
  split <;> try omega
  split <;> try omega
  split <;> omega

-- ─── Prompt archive queries / merge / bounded selection ─────────────────────

def addArchiveQueryModel (queries : List String) (candidate : String) : List String :=
  if candidate.length < 3 || candidate.length > 200 || queries.contains candidate then queries
  else queries ++ [candidate]

def archiveQueriesModel (candidates : List String) (limit : Nat) : List String :=
  (candidates.foldl addArchiveQueryModel []).take (max 1 limit)

theorem archiveQueriesModel_length_le (candidates : List String) (limit : Nat) :
    (archiveQueriesModel candidates limit).length ≤ max 1 limit := by
  unfold archiveQueriesModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem addArchiveQueryModel_subset (queries : List String) (candidate : String) (q : String)
    (h : q ∈ addArchiveQueryModel queries candidate) :
    q ∈ queries ∨ q = candidate := by
  unfold addArchiveQueryModel at h
  by_cases hc : (candidate.length < 3 || candidate.length > 200 || queries.contains candidate) = true
  · rw [ite_eq_left hc] at h; exact Or.inl h
  · rw [ite_eq_right hc] at h
    simp only [List.mem_append, List.mem_singleton] at h
    rcases h with h1 | h2
    · exact Or.inl h1
    · exact Or.inr h2

theorem foldAddArchiveQuery_subset (cs queries : List String) (q : String)
    (h : q ∈ cs.foldl addArchiveQueryModel queries) : q ∈ cs ∨ q ∈ queries := by
  induction cs generalizing queries with
  | nil => simp at h; exact Or.inr h
  | cons c rest ih =>
      simp only [List.foldl_cons] at h
      have h' := ih (addArchiveQueryModel queries c) h
      rcases h' with hrest | hq
      · exact Or.inl (by simp [hrest])
      · have hq' := addArchiveQueryModel_subset queries c q hq
        rcases hq' with hqold | hqc
        · exact Or.inr hqold
        · exact Or.inl (by simp [hqc])

theorem archiveQueriesModel_subset (candidates : List String) (limit : Nat) (q : String)
    (h : q ∈ archiveQueriesModel candidates limit) : q ∈ candidates := by
  unfold archiveQueriesModel at h
  have htake := List.mem_of_mem_take h
  have hfold := foldAddArchiveQuery_subset candidates [] q htake
  rcases hfold with hc | hn
  · exact hc
  · simp at hn

structure ArchiveHit where
  key : String := ""
  digest : String := ""
  textLen : Nat := 0
  score : Nat := 0
  deriving DecidableEq, Repr

structure MergedHit where
  key : String := ""
  digest : String := ""
  matchCount : Nat := 0
  score : Nat := 0
  textLen : Nat := 0
  deriving DecidableEq, Repr

def mergeOneHit (merged : List MergedHit) (hit : ArchiveHit) : List MergedHit :=
  if merged.any (fun m => m.key == hit.key) then
    merged.map (fun m =>
      if m.key == hit.key then
        { m with matchCount := m.matchCount + 1, score := m.score + hit.score }
      else m)
  else
    merged ++ [{ key := hit.key, digest := hit.digest, matchCount := 1, score := hit.score, textLen := hit.textLen }]

def mergeArchiveModel (excludedIds excludedDigests : List String)
    (groups : List (List ArchiveHit)) : List MergedHit :=
  groups.foldl (fun acc group =>
    group.foldl (fun merged hit =>
      if excludedIds.contains hit.key || excludedDigests.contains hit.digest then merged
      else mergeOneHit merged hit) acc) []

structure SelectState where
  selected : List (String × Nat) := []
  used : Nat := 0
  stopped : Bool := false
  deriving DecidableEq, Repr

def selectBudgetStep (maxItems maxChars : Nat) (st : SelectState) (e : String × Nat) :
    SelectState :=
  if st.stopped then st
  else if st.selected.length ≥ maxItems then { st with stopped := true }
  else if st.selected.isEmpty then { st with selected := [e], used := e.2 }
  else if st.used + e.2 ≤ maxChars then
    { st with selected := st.selected ++ [e], used := st.used + e.2 }
  else { st with stopped := true }

def selectBudgetModel (maxItems maxChars : Nat) (entries : List (String × Nat)) :
    List (String × Nat) :=
  (entries.foldl (selectBudgetStep maxItems maxChars) {}).selected

theorem selectBudgetStep_length_le (maxItems maxChars : Nat) (st : SelectState)
    (e : String × Nat) (h : st.selected.length ≤ maxItems) :
    (selectBudgetStep maxItems maxChars st e).selected.length ≤ maxItems := by
  unfold selectBudgetStep
  by_cases hs : st.stopped = true
  · rw [ite_eq_left hs]; exact h
  · rw [ite_eq_right hs]
    by_cases hfull : st.selected.length ≥ maxItems
    · rw [ite_eq_left hfull]; exact h
    · rw [ite_eq_right hfull]
      by_cases hempty : st.selected.isEmpty = true
      · rw [ite_eq_left hempty]
        have hnil : st.selected = [] := List.isEmpty_iff.mp hempty
        have hnot : maxItems ≠ 0 := by
          intro hz
          apply hfull
          simp [hnil, hz]
        have hpos : 1 ≤ maxItems := by omega
        simp only [List.length_singleton]
        exact hpos
      · rw [ite_eq_right hempty]
        by_cases hfit : st.used + e.2 ≤ maxChars
        · rw [ite_eq_left hfit]
          simp only [List.length_append, List.length_singleton]
          omega
        · rw [ite_eq_right hfit]; exact h

theorem selectBudgetModel_length_le (maxItems maxChars : Nat) (entries : List (String × Nat)) :
    (selectBudgetModel maxItems maxChars entries).length ≤ maxItems := by
  unfold selectBudgetModel
  have aux : ∀ (es : List (String × Nat)) (st : SelectState),
      st.selected.length ≤ maxItems →
      (es.foldl (selectBudgetStep maxItems maxChars) st).selected.length ≤ maxItems := by
    intro es
    induction es with
    | nil => intro st h; exact h
    | cons e rest ih =>
        intro st h
        simp only [List.foldl_cons]
        exact ih _ (selectBudgetStep_length_le maxItems maxChars st e h)
  exact aux entries {} (by simp)

theorem selectBudgetStep_selected_subset (maxItems maxChars : Nat) (st : SelectState)
    (e : String × Nat) (x : String × Nat)
    (h : x ∈ (selectBudgetStep maxItems maxChars st e).selected) :
    x ∈ st.selected ∨ x = e := by
  unfold selectBudgetStep at h
  by_cases hs : st.stopped = true
  · rw [ite_eq_left hs] at h; exact Or.inl h
  · rw [ite_eq_right hs] at h
    by_cases hfull : st.selected.length ≥ maxItems
    · rw [ite_eq_left hfull] at h; exact Or.inl h
    · rw [ite_eq_right hfull] at h
      by_cases hempty : st.selected.isEmpty = true
      · rw [ite_eq_left hempty] at h
        simp only [List.mem_singleton] at h
        exact Or.inr h
      · rw [ite_eq_right hempty] at h
        by_cases hfit : st.used + e.2 ≤ maxChars
        · rw [ite_eq_left hfit] at h
          simp only [List.mem_append, List.mem_singleton] at h
          rcases h with h1 | h2
          · exact Or.inl h1
          · exact Or.inr h2
        · rw [ite_eq_right hfit] at h; exact Or.inl h

theorem selectBudgetModel_subset (maxItems maxChars : Nat) (entries : List (String × Nat))
    (x : String × Nat) (h : x ∈ selectBudgetModel maxItems maxChars entries) :
    x ∈ entries := by
  unfold selectBudgetModel at h
  have aux : ∀ (es : List (String × Nat)) (st : SelectState),
      ∀ y ∈ (es.foldl (selectBudgetStep maxItems maxChars) st).selected,
        y ∈ st.selected ∨ y ∈ es := by
    intro es
    induction es with
    | nil => intro st y hy; simp only [List.foldl_nil] at hy; exact Or.inl hy
    | cons e rest ih =>
        intro st y hy
        simp only [List.foldl_cons] at hy
        have h' := ih (selectBudgetStep maxItems maxChars st e) y hy
        rcases h' with hst | hrest
        · have hs := selectBudgetStep_selected_subset maxItems maxChars st e y hst
          rcases hs with hin | heq
          · exact Or.inl hin
          · exact Or.inr (by simp [heq])
        · exact Or.inr (by simp [hrest])
  have h' := aux entries {} x h
  rcases h' with h0 | hentries
  · simp at h0
  · exact hentries

-- ─── Continuity summary length cap (`core/continuity.py`) ───────────────────

def compactSummaryCapModel (textLen : Nat) : Nat := min textLen 8000

theorem compactSummaryCapModel_le (textLen : Nat) : compactSummaryCapModel textLen ≤ 8000 := by
  unfold compactSummaryCapModel
  exact Nat.min_le_right _ _

theorem compactSummaryCapModel_short (textLen : Nat) (h : textLen ≤ 8000) :
    compactSummaryCapModel textLen = textLen := by
  unfold compactSummaryCapModel
  exact Nat.min_eq_left h

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard clampChunkTarget 100 == 256
#guard clampChunkHardMax 100 50 == 256
#guard chunkLinesModel 10 20
  [{ len := 6, naturalBoundary := false }, { len := 6, naturalBoundary := true }]
  == [[{ len := 6, naturalBoundary := false }, { len := 6, naturalBoundary := true }]]
#guard (chunkLinesModel 8 100
  [{ len := 8, naturalBoundary := true }, { len := 8, naturalBoundary := true }]).length == 2
#guard asciiFallbackTokensModel 0 == 0
#guard asciiFallbackTokensModel 1 == 1
#guard asciiFallbackTokensModel 8 == 2
#guard weightedTokenCountModel [1, 1, 1, 1] == 1
#guard charQuarterWeightModel 65 == 1
#guard charQuarterWeightModel 0x4E00 == 4
#guard archiveQueriesModel ["abc", "abc", "ab", "abcd"] 4 == ["abc", "abcd"]
#guard archiveQueriesModel ["abc", "abcd", "efgh"] 2 == ["abc", "abcd"]
#guard mergeArchiveModel [] [] [[{ key := "a", digest := "d1", textLen := 10, score := 2 },
  { key := "a", digest := "d1", textLen := 10, score := 3 }, { key := "b", digest := "d2", textLen := 5, score := 1 }]]
  == [{ key := "a", digest := "d1", matchCount := 2, score := 5, textLen := 10 },
      { key := "b", digest := "d2", matchCount := 1, score := 1, textLen := 5 }]
#guard mergeArchiveModel ["a"] ["d2"] [[{ key := "a", digest := "d1", textLen := 1 },
  { key := "b", digest := "d2", textLen := 1 }, { key := "c", digest := "d3", textLen := 1 }]]
  == [{ key := "c", digest := "d3", matchCount := 1, score := 0, textLen := 1 }]
#guard selectBudgetModel 2 10 [("a", 6), ("b", 6), ("c", 4)] == [("a", 6)]
#guard selectBudgetModel 2 10 [("a", 6), ("b", 4), ("c", 1)] == [("a", 6), ("b", 4)]
#guard selectBudgetModel 2 5 [("a", 100), ("b", 1)] == [("a", 100)]
#guard compactSummaryCapModel 9000 == 8000

end MachinaVerification.Context
