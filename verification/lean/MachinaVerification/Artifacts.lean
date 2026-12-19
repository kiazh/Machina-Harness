import MachinaVerification.Basic

set_option maxRecDepth 8192

/-!
# Artifact, line-packing, text-search, and reducer models

Pure models of:
- `machina/core/line_pack.py`: whole-line-or-pointer budget packing with
  separator accounting, omission accounting, exact pointer format, and bounded
  disclosure appending.
- `machina/core/text_search.py`: stopword filtering, ordered de-duplication and
  the 16-term OR-query cap.
- `machina/core/reducers.py`: stable priority ordering and deterministic
  whole-line packing plus the bounded omitted-remainder artifact pointer.
- `machina/core/artifacts.py`: token/flag/count cleaning, completeness-claim
  selection for disclosure text, cursor version validation, read/rank bounds,
  and constant limits.

PostgreSQL storage/tsquery/ranking, base64/JSON cursor encoding, regex/CSV/JSON
format detectors, tokenizer/tiktoken counts, and file/network effects are
unmodeled; conformance fixtures + repository tests cover the real functions.
-/

namespace MachinaVerification.Artifacts

-- ─── Line packing (`line_pack.py`) ──────────────────────────────────────────

structure LinePointer where
  kind : String := "artifact"
  identifier : String := ""
  charStart : Option Nat := none
  charEnd : Option Nat := none
  deriving DecidableEq, Repr

def pointerLineModel (p : LinePointer) : String :=
  match p.kind, p.charStart, p.charEnd with
  | "artifact", some s, some e =>
      "[machina pointer: artifact=" ++ p.identifier ++
        " chars=" ++ toString s ++ "-" ++ toString e ++ "]"
  | _, _, _ =>
      "[machina pointer: " ++ p.kind ++ "=" ++ p.identifier ++ "]"

theorem pointerLine_artifact_concrete :
    pointerLineModel { kind := "artifact", identifier := "abc", charStart := some 12, charEnd := some 34 } =
      "[machina pointer: artifact=abc chars=12-34]" := rfl

theorem pointerLine_chunk_concrete :
    pointerLineModel { kind := "chunk", identifier := "cid" } =
      "[machina pointer: chunk=cid]" := rfl

structure PackLine where
  text : String := ""
  pointer : Option LinePointer := none
  deriving DecidableEq, Repr

structure PackAcc where
  emitted : List String := []
  pointers : List LinePointer := []
  kept : Nat := 0
  omitted : Nat := 0
  used : Nat := 0
  deriving DecidableEq, Repr

/-- Join strings with a separator (no trailing separator). -/
def joinLines (sep : String) : List String → String
  | [] => ""
  | [x] => x
  | x :: y :: rest => x ++ sep ++ joinLines sep (y :: rest)

def joinLen (sepLen : Nat) : List String → Nat
  | [] => 0
  | [x] => x.length
  | x :: y :: rest => x.length + sepLen + joinLen sepLen (y :: rest)

theorem joinLines_length (sep : String) (xs : List String) :
    (joinLines sep xs).length = joinLen sep.length xs := by
  induction xs with
  | nil => simp [joinLines, joinLen]
  | cons x rest ih =>
      cases rest with
      | nil => simp [joinLines, joinLen]
      | cons y ys =>
          simp only [joinLines, joinLen, String.length_append]
          rw [ih]

theorem joinLen_append_single (sepLen : Nat) (xs : List String) (x : String) :
    joinLen sepLen (xs ++ [x]) =
      joinLen sepLen xs + (if xs.isEmpty then 0 else sepLen) + x.length := by
  induction xs with
  | nil => simp [joinLen]
  | cons a rest ih =>
      cases rest with
      | nil =>
          simp only [List.cons_append, List.nil_append, joinLen,
            List.isEmpty_cons, Bool.false_eq_true, ite_false]
      | cons b bs =>
          have hrest : joinLen sepLen ((b :: bs) ++ [x]) =
              joinLen sepLen (b :: bs) + sepLen + x.length := by
            simpa using ih
          change a.length + sepLen + joinLen sepLen ((b :: bs) ++ [x]) =
            a.length + sepLen + joinLen sepLen (b :: bs) + sepLen + x.length
          rw [hrest]
          omega

/-- One packing step: whole line if it fits, else its exact pointer if that
fits, else omitted. The budget includes separators. -/
def packStep (budget sepLen : Nat) (pointerFor : PackLine → Option LinePointer)
    (acc : PackAcc) (line : PackLine) : PackAcc :=
  if acc.used + (line.text.length + (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget then
    { acc with
      emitted := acc.emitted ++ [line.text],
      kept := acc.kept + 1,
      used := acc.used + (line.text.length + (if acc.emitted.isEmpty then 0 else sepLen)) }
  else
    match pointerFor line with
    | some p =>
        if acc.used + ((pointerLineModel p).length +
            (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget then
          { acc with
            emitted := acc.emitted ++ [pointerLineModel p],
            pointers := acc.pointers ++ [p],
            used := acc.used + ((pointerLineModel p).length +
              (if acc.emitted.isEmpty then 0 else sepLen)) }
        else
          { acc with omitted := acc.omitted + 1 }
    | none => { acc with omitted := acc.omitted + 1 }

def packLinesAcc (budget sepLen : Nat) (pointerFor : PackLine → Option LinePointer)
    (lines : List PackLine) : PackAcc :=
  lines.foldl (packStep budget sepLen pointerFor) {}

structure PackedResult where
  text : String := ""
  kept : Nat := 0
  omitted : Nat := 0
  pointers : List LinePointer := []
  deriving DecidableEq, Repr

def packLinesModel (lines : List PackLine) (budget : Nat) (sep : String)
    (pointerFor : PackLine → Option LinePointer) : PackedResult :=
  let acc := packLinesAcc budget sep.length pointerFor lines
  { text := joinLines sep acc.emitted,
    kept := acc.kept,
    omitted := acc.omitted,
    pointers := acc.pointers }

theorem packStep_bounds (budget sepLen : Nat) (pf : PackLine → Option LinePointer)
    (acc : PackAcc) (line : PackLine)
    (hle : acc.used ≤ budget) (heq : acc.used = joinLen sepLen acc.emitted) :
    (packStep budget sepLen pf acc line).used ≤ budget ∧
      (packStep budget sepLen pf acc line).used =
        joinLen sepLen (packStep budget sepLen pf acc line).emitted := by
  unfold packStep
  by_cases hfit : acc.used + (line.text.length +
      (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
  · rw [ite_eq_left hfit]
    constructor
    · exact hfit
    · dsimp only
      have hjs := joinLen_append_single sepLen acc.emitted line.text
      rw [hjs, heq]
      omega
  · rw [ite_eq_right hfit]
    cases hp : pf line with
    | none => exact ⟨hle, heq⟩
    | some p =>
        dsimp only
        by_cases mfit : acc.used + ((pointerLineModel p).length +
            (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
        · rw [ite_eq_left mfit]
          constructor
          · exact mfit
          · dsimp only
            have hjs := joinLen_append_single sepLen acc.emitted (pointerLineModel p)
            rw [hjs, heq]
            omega
        · rw [ite_eq_right mfit]
          exact ⟨hle, heq⟩

theorem packStep_accounting (budget sepLen : Nat) (pf : PackLine → Option LinePointer)
    (acc : PackAcc) (line : PackLine) :
    (packStep budget sepLen pf acc line).kept +
        (packStep budget sepLen pf acc line).pointers.length +
        (packStep budget sepLen pf acc line).omitted =
      acc.kept + acc.pointers.length + acc.omitted + 1 := by
  unfold packStep
  by_cases hfit : acc.used + (line.text.length +
      (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
  · rw [ite_eq_left hfit]
    dsimp only
    omega
  · rw [ite_eq_right hfit]
    cases hp : pf line with
    | none =>
        dsimp only
        omega
    | some p =>
        dsimp only
        by_cases mfit : acc.used + ((pointerLineModel p).length +
            (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
        · rw [ite_eq_left mfit]
          dsimp only
          simp only [List.length_append, List.length_singleton]
          omega
        · rw [ite_eq_right mfit]
          dsimp only
          omega

theorem packStep_emitted_origin (budget sepLen : Nat) (pf : PackLine → Option LinePointer)
    (acc : PackAcc) (line : PackLine) (s : String)
    (h : s ∈ (packStep budget sepLen pf acc line).emitted) :
    s ∈ acc.emitted ∨ s = line.text ∨
      ∃ p : LinePointer, pf line = some p ∧ s = pointerLineModel p := by
  unfold packStep at h
  by_cases hfit : acc.used + (line.text.length +
      (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
  · rw [ite_eq_left hfit] at h
    dsimp only at h
    simp only [List.mem_append, List.mem_singleton] at h
    rcases h with h1 | h2
    · exact Or.inl h1
    · exact Or.inr (Or.inl h2)
  · rw [ite_eq_right hfit] at h
    cases hp : pf line with
    | none =>
        rw [hp] at h
        dsimp only at h
        exact Or.inl h
    | some p =>
        rw [hp] at h
        dsimp only at h
        by_cases mfit : acc.used + ((pointerLineModel p).length +
            (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
        · rw [ite_eq_left mfit] at h
          dsimp only at h
          simp only [List.mem_append, List.mem_singleton] at h
          rcases h with h1 | h2
          · exact Or.inl h1
          · exact Or.inr (Or.inr ⟨p, rfl, h2⟩)
        · rw [ite_eq_right mfit] at h
          exact Or.inl h

theorem packStep_pointers_origin (budget sepLen : Nat) (pf : PackLine → Option LinePointer)
    (acc : PackAcc) (line : PackLine) (q : LinePointer)
    (h : q ∈ (packStep budget sepLen pf acc line).pointers) :
    q ∈ acc.pointers ∨ ∃ p : LinePointer, pf line = some p ∧ q = p := by
  unfold packStep at h
  by_cases hfit : acc.used + (line.text.length +
      (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
  · rw [ite_eq_left hfit] at h
    exact Or.inl h
  · rw [ite_eq_right hfit] at h
    cases hp : pf line with
    | none =>
        rw [hp] at h
        dsimp only at h
        exact Or.inl h
    | some p =>
        rw [hp] at h
        dsimp only at h
        by_cases mfit : acc.used + ((pointerLineModel p).length +
            (if acc.emitted.isEmpty then 0 else sepLen)) ≤ budget
        · rw [ite_eq_left mfit] at h
          dsimp only at h
          simp only [List.mem_append, List.mem_singleton] at h
          rcases h with h1 | h2
          · exact Or.inl h1
          · exact Or.inr ⟨p, rfl, h2⟩
        · rw [ite_eq_right mfit] at h
          exact Or.inl h

theorem packFold_bounds (lines : List PackLine) (acc : PackAcc) (budget sepLen : Nat)
    (pf : PackLine → Option LinePointer)
    (hle : acc.used ≤ budget) (heq : acc.used = joinLen sepLen acc.emitted) :
    (lines.foldl (packStep budget sepLen pf) acc).used ≤ budget ∧
      (lines.foldl (packStep budget sepLen pf) acc).used =
        joinLen sepLen (lines.foldl (packStep budget sepLen pf) acc).emitted := by
  induction lines generalizing acc with
  | nil => exact ⟨hle, heq⟩
  | cons line rest ih =>
      simp only [List.foldl_cons]
      have hstep := packStep_bounds budget sepLen pf acc line hle heq
      exact ih (packStep budget sepLen pf acc line) hstep.1 hstep.2

theorem packFold_accounting (lines : List PackLine) (acc : PackAcc) (budget sepLen : Nat)
    (pf : PackLine → Option LinePointer) :
    (lines.foldl (packStep budget sepLen pf) acc).kept +
        (lines.foldl (packStep budget sepLen pf) acc).pointers.length +
        (lines.foldl (packStep budget sepLen pf) acc).omitted =
      acc.kept + acc.pointers.length + acc.omitted + lines.length := by
  induction lines generalizing acc with
  | nil => simp
  | cons line rest ih =>
      simp only [List.foldl_cons, List.length_cons]
      rw [ih (packStep budget sepLen pf acc line)]
      have hstep := packStep_accounting budget sepLen pf acc line
      omega

theorem packFold_emitted_origin (lines : List PackLine) (acc : PackAcc)
    (budget sepLen : Nat) (pf : PackLine → Option LinePointer) (s : String)
    (h : s ∈ (lines.foldl (packStep budget sepLen pf) acc).emitted) :
    s ∈ acc.emitted ∨
      ∃ line ∈ lines, s = line.text ∨
        ∃ p : LinePointer, pf line = some p ∧ s = pointerLineModel p := by
  induction lines generalizing acc with
  | nil =>
      simp only [List.foldl_nil] at h
      exact Or.inl h
  | cons line rest ih =>
      simp only [List.foldl_cons] at h
      have h' := ih (packStep budget sepLen pf acc line) h
      rcases h' with hacc | ⟨l, hl, horigin⟩
      · have hstep := packStep_emitted_origin budget sepLen pf acc line s hacc
        rcases hstep with hin | htext | ⟨p, hp, hmarker⟩
        · exact Or.inl hin
        · exact Or.inr ⟨line, by simp, Or.inl htext⟩
        · exact Or.inr ⟨line, by simp, Or.inr ⟨p, hp, hmarker⟩⟩
      · exact Or.inr ⟨l, by simp [hl], horigin⟩

theorem packLinesModel_text_length_le (lines : List PackLine) (budget : Nat) (sep : String)
    (pf : PackLine → Option LinePointer) :
    (packLinesModel lines budget sep pf).text.length ≤ budget := by
  unfold packLinesModel
  have hfold := packFold_bounds lines {} budget sep.length pf (Nat.zero_le _) (by simp [joinLen])
  dsimp only
  rw [joinLines_length]
  exact hfold.2 ▸ hfold.1

theorem packLinesModel_accounting (lines : List PackLine) (budget : Nat) (sep : String)
    (pf : PackLine → Option LinePointer) :
    (packLinesModel lines budget sep pf).kept +
        (packLinesModel lines budget sep pf).pointers.length +
        (packLinesModel lines budget sep pf).omitted = lines.length := by
  unfold packLinesModel packLinesAcc
  have h := packFold_accounting lines {} budget sep.length pf
  dsimp only at h ⊢
  simpa using h

theorem packLinesModel_origin (lines : List PackLine) (budget : Nat) (sep : String)
    (pf : PackLine → Option LinePointer) {s : String}
    (h : s ∈ (packLinesAcc budget sep.length pf lines).emitted) :
    (∃ line ∈ lines, s = line.text) ∨
      ∃ line ∈ lines, ∃ p : LinePointer, pf line = some p ∧
        s = pointerLineModel p := by
  unfold packLinesAcc at h
  have h' := packFold_emitted_origin lines {} budget sep.length pf s h
  rcases h' with hinit | ⟨line, hl, horigin⟩
  · simp at hinit
  · rcases horigin with htext | ⟨p, hp, hmarker⟩
    · exact Or.inl ⟨line, hl, htext⟩
    · exact Or.inr ⟨line, hl, p, hp, hmarker⟩

theorem packFold_pointers_origin (lines : List PackLine) (acc : PackAcc)
    (budget sepLen : Nat) (pf : PackLine → Option LinePointer) (q : LinePointer)
    (h : q ∈ (lines.foldl (packStep budget sepLen pf) acc).pointers) :
    q ∈ acc.pointers ∨ ∃ line ∈ lines, pf line = some q := by
  induction lines generalizing acc with
  | nil =>
      simp only [List.foldl_nil] at h
      exact Or.inl h
  | cons line rest ih =>
      simp only [List.foldl_cons] at h
      have h' := ih (packStep budget sepLen pf acc line) h
      rcases h' with hstep | ⟨l, hl, hpf⟩
      · have horigin := packStep_pointers_origin budget sepLen pf acc line q hstep
        rcases horigin with hacc | ⟨p, hp, hqp⟩
        · exact Or.inl hacc
        · exact Or.inr ⟨line, by simp, by simpa [hqp] using hp⟩
      · exact Or.inr ⟨l, by simp [hl], hpf⟩

theorem packLinesModel_pointers_subset (lines : List PackLine) (budget : Nat) (sep : String)
    (pf : PackLine → Option LinePointer) (p : LinePointer)
    (h : p ∈ (packLinesModel lines budget sep pf).pointers) :
    ∃ line ∈ lines, pf line = some p := by
  unfold packLinesModel at h
  dsimp only at h
  have h' := packFold_pointers_origin lines {} budget sep.length pf p h
  rcases h' with hinit | ⟨line, hl, hp⟩
  · simp at hinit
  · exact ⟨line, hl, hp⟩

/-- `truncate_lines_safe`: append a pre-stripped disclosure only if it fits,
never cutting it. -/
def truncateLinesSafeModel (lines : List PackLine) (budget : Nat) (sep : String)
    (pf : PackLine → Option LinePointer) (disclosure : String) : String :=
  let packed := packLinesModel lines budget sep pf
  if disclosure == "" then packed.text
  else
    let addition := (if packed.text == "" then "" else sep) ++ disclosure
    if packed.text.length + addition.length ≤ budget then
      packed.text ++ addition
    else packed.text

theorem truncateLinesSafeModel_length_le (lines : List PackLine) (budget : Nat) (sep : String)
    (pf : PackLine → Option LinePointer) (disclosure : String) :
    (truncateLinesSafeModel lines budget sep pf disclosure).length ≤ budget := by
  unfold truncateLinesSafeModel
  have hbase := packLinesModel_text_length_le lines budget sep pf
  by_cases hd : disclosure == ""
  · simp only [hd, ite_true]; exact hbase
  · simp only [hd, Bool.false_eq_true, ite_false]
    by_cases hfit : (packLinesModel lines budget sep pf).text.length +
        ((if (packLinesModel lines budget sep pf).text == "" then "" else sep) ++
          disclosure).length ≤ budget
    · simp only [hfit, ite_true]
      rw [String.length_append]
      exact hfit
    · simp only [hfit, ite_false]
      exact hbase

theorem truncateLinesSafeModel_disclosure_never_cut (lines : List PackLine) (budget : Nat)
    (sep : String) (pf : PackLine → Option LinePointer) (disclosure : String)
    (hne : disclosure ≠ "")
    (hfit : (packLinesModel lines budget sep pf).text.length +
      ((if (packLinesModel lines budget sep pf).text == "" then "" else sep) ++
        disclosure).length ≤ budget) :
    (truncateLinesSafeModel lines budget sep pf disclosure).length ≤ budget ∧
      truncateLinesSafeModel lines budget sep pf disclosure =
        (packLinesModel lines budget sep pf).text ++
          ((if (packLinesModel lines budget sep pf).text == "" then "" else sep) ++
            disclosure) := by
  have hd : (disclosure == "") = false := by simp [hne]
  unfold truncateLinesSafeModel
  simp only [hd, Bool.false_eq_true, ite_false]
  rw [ite_eq_left hfit]
  constructor
  · rw [String.length_append]; exact hfit
  · rfl

-- ─── Text search query terms (`text_search.py`) ─────────────────────────────

def searchStopwords : List String :=
  ["a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
   "from", "how", "in", "is", "it", "of", "on", "or", "the", "to", "was", "were",
   "what", "when", "where", "which", "who", "why", "with"]

def selectSearchTerms (tokens : List String) : List String :=
  ((uniqueStrings tokens).filter (fun w => !searchStopwords.contains w)).take 16

theorem selectSearchTerms_length_le (tokens : List String) :
    (selectSearchTerms tokens).length ≤ 16 := by
  unfold selectSearchTerms
  have h := List.length_take (l := List.filter (fun w => !searchStopwords.contains w)
    (uniqueStrings tokens)) (i := 16)
  simp only [List.length_take]
  omega

theorem selectSearchTerms_mem (tokens : List String) (w : String)
    (h : w ∈ selectSearchTerms tokens) : w ∈ tokens := by
  unfold selectSearchTerms at h
  have htake := List.mem_of_mem_take h
  have hf := (List.mem_filter.mp htake).1
  exact mem_uniqueStrings hf

theorem selectSearchTerms_not_stopword (tokens : List String) (w : String)
    (h : w ∈ selectSearchTerms tokens) : searchStopwords.contains w = false := by
  unfold selectSearchTerms at h
  have htake := List.mem_of_mem_take h
  have hf := (List.mem_filter.mp htake).2
  simpa using hf

-- ─── Reducer candidate ordering and packing (`reducers.py`) ─────────────────

structure Candidate where
  priority : Nat := 0
  text : String := ""
  deriving DecidableEq, Repr

def insertCandidate (c : Candidate) : List Candidate → List Candidate
  | [] => [c]
  | x :: xs =>
      if c.priority < x.priority then c :: x :: xs
      else x :: insertCandidate c xs

def sortCandidates (cs : List Candidate) : List Candidate :=
  cs.foldl (fun acc c => insertCandidate c acc) []

theorem insertCandidate_length (c : Candidate) (xs : List Candidate) :
    (insertCandidate c xs).length = xs.length + 1 := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
      unfold insertCandidate
      split
      · simp
      · simp [ih]

theorem sortCandidates_length (cs : List Candidate) :
    (sortCandidates cs).length = cs.length := by
  unfold sortCandidates
  have aux : ∀ (ls : List Candidate) (acc : List Candidate),
      (ls.foldl (fun acc c => insertCandidate c acc) acc).length = acc.length + ls.length := by
    intro ls
    induction ls with
    | nil => intro acc; simp
    | cons c rest ih =>
        intro acc
        simp only [List.foldl_cons, List.length_cons]
        rw [ih (insertCandidate c acc), insertCandidate_length]
        omega
  simpa using aux cs []

theorem insertCandidate_mem_iff (c x : Candidate) (xs : List Candidate) :
    x ∈ insertCandidate c xs ↔ x = c ∨ x ∈ xs := by
  induction xs with
  | nil => simp [insertCandidate]
  | cons y ys ih =>
      unfold insertCandidate
      split
      · simp [List.mem_cons]
      · simp only [List.mem_cons]
        constructor
        · intro h
          rcases h with hxy | hrest
          · exact Or.inr (Or.inl hxy)
          · rcases ih.mp hrest with hc | hys
            · exact Or.inl hc
            · exact Or.inr (Or.inr hys)
        · intro h
          rcases h with hxc | hy | hys
          · right; exact ih.mpr (Or.inl hxc)
          · left; exact hy
          · right; exact ih.mpr (Or.inr hys)

theorem sortCandidates_mem_iff (cs : List Candidate) (x : Candidate) :
    x ∈ sortCandidates cs ↔ x ∈ cs := by
  unfold sortCandidates
  have aux : ∀ (ls : List Candidate) (acc : List Candidate),
      x ∈ ls.foldl (fun acc c => insertCandidate c acc) acc ↔ x ∈ acc ∨ x ∈ ls := by
    intro ls
    induction ls with
    | nil => intro acc; simp
    | cons c rest ih =>
        intro acc
        simp only [List.foldl_cons]
        rw [ih (insertCandidate c acc), insertCandidate_mem_iff]
        simp only [List.mem_cons]
        constructor
        · intro h
          rcases h with h1 | h2
          · rcases h1 with hc | hacc
            · exact Or.inr (Or.inl hc)
            · exact Or.inl hacc
          · exact Or.inr (Or.inr h2)
        · intro h
          rcases h with hacc | hc | h2
          · exact Or.inl (Or.inr hacc)
          · exact Or.inl (Or.inl hc)
          · exact Or.inr h2
  have h := aux cs []
  simpa using h

theorem sortCandidates_mem_original (cs : List Candidate) (x : Candidate)
    (h : x ∈ sortCandidates cs) : x ∈ cs := by
  rw [sortCandidates_mem_iff] at h
  exact h

def packReducerLines (budget : Nat) (sep : String) (candidates : List Candidate)
    (pointerFor : PackLine → Option LinePointer) : PackedResult :=
  let ordered := (sortCandidates candidates).map (fun c => ({ text := c.text } : PackLine))
  packLinesModel ordered budget sep pointerFor

theorem packReducerLines_text_length_le (budget : Nat) (sep : String)
    (candidates : List Candidate) (pf : PackLine → Option LinePointer) :
    (packReducerLines budget sep candidates pf).text.length ≤ budget :=
  packLinesModel_text_length_le _ budget sep pf

def omittedPointerLine (artifactId : String) (sourceLen : Nat) : String :=
  "[machina pointer: artifact=" ++ artifactId ++ " chars=0-" ++ toString sourceLen ++ "]"

def appendOmittedPointer (budget : Nat) (text : String) (dropped : Nat)
    (artifactId : String) (sourceLen : Nat) : String :=
  if dropped == 0 || artifactId == "" || sourceLen == 0 then text
  else if text.length + ("\n" ++ omittedPointerLine artifactId sourceLen).length ≤ budget then
    text ++ ("\n" ++ omittedPointerLine artifactId sourceLen)
  else text

theorem appendOmittedPointer_length_le (budget : Nat) (text : String) (dropped : Nat)
    (artifactId : String) (sourceLen : Nat) (htext : text.length ≤ budget) :
    (appendOmittedPointer budget text dropped artifactId sourceLen).length ≤ budget := by
  unfold appendOmittedPointer
  by_cases hskip : (dropped == 0 || artifactId == "" || sourceLen == 0) = true
  · rw [ite_eq_left hskip]
    exact htext
  · rw [ite_eq_right hskip]
    by_cases hfit : text.length + ("\n" ++ omittedPointerLine artifactId sourceLen).length ≤ budget
    · rw [ite_eq_left hfit]
      rw [String.length_append]
      exact hfit
    · rw [ite_eq_right hfit]
      exact htext

theorem truncateLineModel_identity (line : String) : line = line := rfl

-- ─── Artifacts pure helpers/constants (`artifacts.py`) ──────────────────────

def cleanTokenModel (trimmed : String) (limit : Nat) : Option String :=
  if trimmed.isEmpty || trimmed.length > limit then none else some trimmed

theorem cleanTokenModel_some (s : String) (limit : Nat)
    (hne : s.isEmpty = false) (hlen : ¬ s.length > limit) :
    cleanTokenModel s limit = some s := by
  unfold cleanTokenModel
  simp [hne, hlen]

theorem cleanTokenModel_none_empty (s : String) (limit : Nat) (h : s.isEmpty = true) :
    cleanTokenModel s limit = none := by
  unfold cleanTokenModel
  simp [h]

theorem cleanTokenModel_none_long (s : String) (limit : Nat) (h : s.length > limit) :
    cleanTokenModel s limit = none := by
  unfold cleanTokenModel
  simp [h]

theorem cleanTokenModel_some_bounds (s : String) (limit : Nat) (out : String)
    (h : cleanTokenModel s limit = some out) :
    out = s ∧ out.length ≤ limit ∧ out.isEmpty = false := by
  unfold cleanTokenModel at h
  by_cases hb : (s.isEmpty || s.length > limit) = true
  · rw [ite_eq_left hb] at h
    simp at h
  · rw [ite_eq_right hb] at h
    injection h with hEq
    rw [← hEq]
    have h1 : s.isEmpty = false := by
      by_cases he : s.isEmpty = true
      · have hcond : (s.isEmpty || s.length > limit) = true := by rw [he]; simp
        exact False.elim (hb hcond)
      · exact boolFalse_of_not_true he
    have h2 : ¬ s.length > limit := by
      intro hgt
      have htrue : (s.isEmpty || s.length > limit) = true := by
        rw [h1]; simp [hgt]
      exact hb htrue
    exact ⟨rfl, by omega, h1⟩

def cleanFlagModel (value : Option Bool) : Option Bool := value

theorem cleanFlagModel_preserves (value : Option Bool) : cleanFlagModel value = value := rfl

def cleanCountModel (value : Option Int) : Option Int :=
  match value with
  | none => none
  | some n => if n < 0 then none else some n

theorem cleanCountModel_nonneg (n : Int) (h : 0 ≤ n) :
    cleanCountModel (some n) = some n := by
  unfold cleanCountModel
  have hnot : ¬ n < 0 := by omega
  simp [hnot]

theorem cleanCountModel_negative (n : Int) (h : n < 0) :
    cleanCountModel (some n) = none := by
  unfold cleanCountModel
  simp [h]

theorem cleanCountModel_some_nonneg (v : Option Int) (n : Int)
    (h : cleanCountModel v = some n) : 0 ≤ n := by
  unfold cleanCountModel at h
  cases v with
  | none => simp at h
  | some m =>
      by_cases hm : m < 0
      · simp [hm] at h
      · simp only [hm, ite_false, Option.some.injEq] at h
        omega

inductive DisclosureClaim where
  | upstreamTruncated
  | incomplete
  | unverified
  | exact
  deriving DecidableEq, Repr

def disclosureClaimModel (upstreamTruncated complete : Option Bool) : DisclosureClaim :=
  match upstreamTruncated with
  | some true => .upstreamTruncated
  | _ =>
      match complete with
      | some false => .incomplete
      | none => .unverified
      | some true => .exact

theorem disclosureClaim_upstream_precedence (complete : Option Bool) :
    disclosureClaimModel (some true) complete = .upstreamTruncated := rfl

theorem disclosureClaim_upstream_false_complete (complete : Option Bool) (h : complete ≠ none) :
    disclosureClaimModel (some false) complete = .exact ∨
      disclosureClaimModel (some false) complete = .incomplete := by
  cases complete with
  | none => contradiction
  | some b => cases b <;> simp [disclosureClaimModel]

theorem disclosureClaim_exact_iff (upstream complete : Option Bool) :
    disclosureClaimModel upstream complete = .exact ↔
      upstream ≠ some true ∧ complete = some true := by
  cases upstream with
  | none =>
      cases complete with
      | none => simp [disclosureClaimModel]
      | some b => cases b <;> simp [disclosureClaimModel]
  | some u =>
      cases u <;> cases complete with
      | none => simp [disclosureClaimModel]
      | some b => cases b <;> simp [disclosureClaimModel]

def cursorVersionValid (version : Option Int) : Bool :=
  version == some 1

theorem cursorVersionValid_iff (version : Option Int) :
    cursorVersionValid version = true ↔ version = some 1 := by
  unfold cursorVersionValid
  simp

def rankLimitModel (offset limit maxCandidates : Nat) : Nat :=
  min (offset + limit + 2) maxCandidates

theorem rankLimitModel_le_max (offset limit maxCandidates : Nat) :
    rankLimitModel offset limit maxCandidates ≤ maxCandidates := by
  unfold rankLimitModel
  exact Nat.min_le_right _ _

theorem rankLimitModel_ge_offset_limit (offset limit maxCandidates : Nat)
    (h : offset + limit + 2 ≤ maxCandidates) :
    offset + limit + 2 ≤ rankLimitModel offset limit maxCandidates := by
  unfold rankLimitModel
  have : min (offset + limit + 2) maxCandidates = offset + limit + 2 := by
    rw [Nat.min_eq_left h]
  rw [this]
  omega

def readPageValid (offset : Int) (limit : Int) (maxRead : Nat) : Bool :=
  decide (0 ≤ offset) && decide (1 ≤ limit) &&
    decide (limit ≤ Int.ofNat maxRead)

theorem readPageValid_bounds (offset limit : Int) (maxRead : Nat)
    (h : readPageValid offset limit maxRead = true) :
    0 ≤ offset ∧ 1 ≤ limit ∧ limit ≤ Int.ofNat maxRead := by
  unfold readPageValid at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

def readCursorCompatible (requestedOffset : Int) (cursorOffset : Option Int) : Bool :=
  match cursorOffset with
  | none => true
  | some bound => decide (0 ≤ bound) && (requestedOffset == 0 || requestedOffset == bound)

theorem readCursorCompatible_implies (requestedOffset : Int) (cursorOffset : Option Int)
    (h : readCursorCompatible requestedOffset cursorOffset = true) :
    match cursorOffset with
    | none => True
    | some bound => 0 ≤ bound ∧ (requestedOffset = 0 ∨ requestedOffset = bound) := by
  unfold readCursorCompatible at h
  cases cursorOffset with
  | none => trivial
  | some bound =>
      simp only [Bool.and_eq_true_iff, decide_eq_true_eq, Bool.or_eq_true, beq_iff_eq] at h
      exact ⟨h.1, h.2⟩

def MAX_READ_CHARS : Nat := 20000
def MAX_QUERY_CHARS : Nat := 200
def MAX_TOKEN_CHARS : Nat := 256
def SNIPPET_CHARS : Nat := 800
def MAX_RANK_CANDIDATES : Nat := 400
def SEARCH_SCAN_LIMIT : Nat := 50
def MAX_SEARCH_SCAN : Nat := 200
def CURSOR_VERSION : Nat := 1

theorem artifact_constants :
    MAX_READ_CHARS = 20000 ∧ MAX_TOKEN_CHARS = 256 ∧ SNIPPET_CHARS = 800 ∧
      MAX_RANK_CANDIDATES = 400 ∧ SEARCH_SCAN_LIMIT = 50 ∧ MAX_SEARCH_SCAN = 200 ∧
      CURSOR_VERSION = 1 := by decide

-- ─── Executable checks ──────────────────────────────────────────────────────

private def lineA : PackLine := { text := "alpha" }
private def lineLong : PackLine :=
  { text := String.ofList (List.replicate 50 'x'), pointer := some { kind := "artifact", identifier := "a", charStart := some 0, charEnd := some 50 } }

#guard (packLinesModel [lineA, lineLong, { text := "tail" }] 46 "\n" (fun l => l.pointer)).text.length == 46
#guard (packLinesModel [lineA, lineLong, { text := "tail" }] 46 "\n" (fun l => l.pointer)).kept == 1
#guard (packLinesModel [lineA, lineLong, { text := "tail" }] 46 "\n" (fun l => l.pointer)).pointers.length == 1
#guard (packLinesModel [lineA, lineLong, { text := "tail" }] 46 "\n" (fun l => l.pointer)).omitted == 1
#guard (packLinesModel [lineA, lineLong] 5 "\n" (fun l => l.pointer)).kept == 1
#guard (packLinesModel [lineA, lineLong] 5 "\n" (fun l => l.pointer)).omitted == 1
#guard (packLinesModel [lineA, lineLong] 5 "\n" (fun l => l.pointer)).pointers.length == 0
#guard pointerLineModel { kind := "artifact", identifier := "abc", charStart := some 1, charEnd := some 2 } ==
  "[machina pointer: artifact=abc chars=1-2]"
#guard (truncateLinesSafeModel [{ text := "short" }] 40 "\n" (fun _ => none) "note").length ≤ 40
#guard (truncateLinesSafeModel [{ text := "short" }] 9 "\n" (fun _ => none) "note") == "short"
#guard (truncateLinesSafeModel [{ text := "short" }] 10 "\n" (fun _ => none) "note") == "short\nnote"
#guard selectSearchTerms ["the", "alpha", "alpha", "beta"] == ["alpha", "beta"]
#guard (selectSearchTerms (List.replicate 20 "w")).length == 1
#guard (sortCandidates [{ priority := 2, text := "c" }, { priority := 0, text := "a" },
  { priority := 0, text := "b" }]).map (fun c => c.text) == ["a", "b", "c"]
#guard cleanTokenModel "abc" 3 == some "abc"
#guard cleanTokenModel "" 3 == none
#guard cleanTokenModel "abcd" 3 == none
#guard cleanCountModel (some 0) == some 0
#guard cleanCountModel (some (-1)) == none
#guard disclosureClaimModel (some true) (some true) == .upstreamTruncated
#guard disclosureClaimModel (some false) none == .unverified
#guard disclosureClaimModel none (some false) == .incomplete
#guard disclosureClaimModel none (some true) == .exact
#guard cursorVersionValid (some 1) == true
#guard cursorVersionValid (some 2) == false
#guard rankLimitModel 10 20 400 == 32
#guard rankLimitModel 390 20 400 == 400

end MachinaVerification.Artifacts
