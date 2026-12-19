import MachinaVerification.Basic

/-!
# Workspace/editor/review deterministic kernels

Pure models of:
- `workspace/models.py`: line-ending detection over CR/LF/CRLF streams,
  language/LSP extension mapping tables, revision token format, and editor
  size/limit constants.
- `workspace/quickopen.py`: subsequence matching, ranking-tier assignment,
  and bounded ranked selection.
- `workspace/reviews.py`: severity normalization/ordering, finding caps,
  compact preview truncation, and coverage reviewed-count accounting.

Filesystem reads/writes, snapshots/diffs, git/gh execution, LSP processes,
review regex rules, model review calls, and JSON persistence are unmodeled;
conformance fixtures + repository tests cover them.
-/

namespace MachinaVerification.Workspace

-- ─── Line endings (`workspace/models.py:detect_line_ending`) ────────────────

inductive EChar where
  | cr
  | lf
  | other
  deriving DecidableEq, Repr

inductive LineEnding where
  | lf
  | crlf
  | cr
  | mixed
  deriving DecidableEq, Repr

def scanLineEndings : List EChar → Nat × Nat × Nat
  | [] => (0, 0, 0)
  | .cr :: .lf :: rest =>
      match scanLineEndings rest with
      | (c, cr, lf) => (c + 1, cr, lf)
  | .cr :: rest =>
      match scanLineEndings rest with
      | (c, cr, lf) => (c, cr + 1, lf)
  | .lf :: rest =>
      match scanLineEndings rest with
      | (c, cr, lf) => (c, cr, lf + 1)
  | .other :: rest => scanLineEndings rest

def detectLineEndingModel (data : List EChar) : LineEnding :=
  let (crlf, cr, lf) := scanLineEndings data
  if crlf > 0 && cr == 0 && lf == 0 then .crlf
  else if cr > 0 && crlf == 0 && lf == 0 then .cr
  else if lf > 0 && crlf == 0 && cr == 0 then .lf
  else if crlf > 0 || cr > 0 || lf > 0 then .mixed
  else .lf

theorem scanLineEndings_no_terminators (xs : List EChar)
    (h : ∀ x ∈ xs, x = EChar.other) : scanLineEndings xs = (0, 0, 0) := by
  induction xs with
  | nil => rfl
  | cons x rest ih =>
      have hx : x = EChar.other := h x (by simp)
      have hrest : ∀ y ∈ rest, y = EChar.other := by
        intro y hy; exact h y (by simp [hy])
      subst hx
      simp [scanLineEndings, ih hrest]

theorem detectLineEndingModel_no_terminators (xs : List EChar)
    (h : ∀ x ∈ xs, x = EChar.other) : detectLineEndingModel xs = .lf := by
  unfold detectLineEndingModel
  rw [scanLineEndings_no_terminators xs h]
  decide

theorem detectLineEndingModel_empty : detectLineEndingModel [] = .lf := rfl
theorem detectLineEndingModel_crlf :
    detectLineEndingModel [.cr, .lf] = .crlf := rfl
theorem detectLineEndingModel_cr : detectLineEndingModel [.cr] = .cr := rfl
theorem detectLineEndingModel_lf : detectLineEndingModel [.lf] = .lf := rfl
theorem detectLineEndingModel_mixed :
    detectLineEndingModel [.cr, .cr, .lf] = .mixed := rfl
theorem detectLineEndingModel_mixed2 :
    detectLineEndingModel [.lf, .other, .cr] = .mixed := rfl

-- ─── Language ids, LSP profiles, revision token (`workspace/models.py`) ────

def languageForExtModel (ext : String) : String :=
  match ext with
  | ".py" | ".pyi" => "python"
  | ".ts" | ".mts" | ".cts" | ".tsx" => "typescript"
  | ".js" | ".mjs" | ".cjs" | ".jsx" => "javascript"
  | ".json" => "json"
  | ".md" | ".markdown" => "markdown"
  | ".yml" | ".yaml" => "yaml"
  | ".toml" => "toml"
  | ".rs" => "rust"
  | ".go" => "go"
  | ".java" => "java"
  | ".swift" => "swift"
  | ".sh" | ".bash" | ".zsh" => "shellscript"
  | ".html" | ".htm" => "html"
  | ".css" => "css"
  | ".sql" => "sql"
  | ".txt" => "plaintext"
  | _ => "plaintext"

theorem languageForExtModel_py : languageForExtModel ".py" = "python" := rfl
theorem languageForExtModel_tsx : languageForExtModel ".tsx" = "typescript" := rfl
theorem languageForExtModel_unknown : languageForExtModel ".xyz" = "plaintext" := rfl

def lspLanguageForModel (ext : String) : Option String :=
  if ext == ".py" || ext == ".pyi" then some "python"
  else if ext == ".ts" || ext == ".tsx" || ext == ".mts" || ext == ".cts" ||
      ext == ".js" || ext == ".jsx" || ext == ".mjs" || ext == ".cjs" then
    some "typescript"
  else none

theorem lspLanguageForModel_cases (ext : String) :
    lspLanguageForModel ext = some "python" ∨
      lspLanguageForModel ext = some "typescript" ∨
      lspLanguageForModel ext = none := by
  unfold lspLanguageForModel
  by_cases h : (ext == ".py" || ext == ".pyi") = true
  · rw [ite_eq_left h]; simp
  · rw [ite_eq_right h]
    by_cases h2 : (ext == ".ts" || ext == ".tsx" || ext == ".mts" || ext == ".cts" ||
        ext == ".js" || ext == ".jsx" || ext == ".mjs" || ext == ".cjs") = true
    · rw [ite_eq_left h2]; simp
    · rw [ite_eq_right h2]; simp

theorem lspLanguageForModel_unknown (ext : String)
    (h1 : ext ≠ ".py") (h2 : ext ≠ ".pyi") (h3 : ext ≠ ".ts") (h4 : ext ≠ ".tsx")
    (h5 : ext ≠ ".mts") (h6 : ext ≠ ".cts") (h7 : ext ≠ ".js") (h8 : ext ≠ ".jsx")
    (h9 : ext ≠ ".mjs") (h10 : ext ≠ ".cjs") :
    lspLanguageForModel ext = none := by
  have e1 : (ext == ".py") = false := beq_eq_false_iff_ne.mpr h1
  have e2 : (ext == ".pyi") = false := beq_eq_false_iff_ne.mpr h2
  have e3 : (ext == ".ts") = false := beq_eq_false_iff_ne.mpr h3
  have e4 : (ext == ".tsx") = false := beq_eq_false_iff_ne.mpr h4
  have e5 : (ext == ".mts") = false := beq_eq_false_iff_ne.mpr h5
  have e6 : (ext == ".cts") = false := beq_eq_false_iff_ne.mpr h6
  have e7 : (ext == ".js") = false := beq_eq_false_iff_ne.mpr h7
  have e8 : (ext == ".jsx") = false := beq_eq_false_iff_ne.mpr h8
  have e9 : (ext == ".mjs") = false := beq_eq_false_iff_ne.mpr h9
  have e10 : (ext == ".cjs") = false := beq_eq_false_iff_ne.mpr h10
  unfold lspLanguageForModel
  simp [e1, e2, e3, e4, e5, e6, e7, e8, e9, e10]

def lowerHexDigitModel (n : Nat) : Bool :=
  (48 ≤ n && n ≤ 57) || (97 ≤ n && n ≤ 102)

def decimalDigitModel (n : Nat) : Bool := 48 ≤ n && n ≤ 57

def allCodes (p : Nat → Bool) : List Nat → Bool
  | [] => true
  | n :: ns => p n && allCodes p ns

theorem allCodes_mem (p : Nat → Bool) (xs : List Nat)
    (h : allCodes p xs = true) : ∀ x ∈ xs, p x = true := by
  induction xs with
  | nil => intro x hx; simp at hx
  | cons y ys ih =>
      simp only [allCodes, Bool.and_eq_true] at h
      intro x hx
      rcases List.mem_cons.mp hx with rfl | hmem
      · exact h.1
      · exact ih h.2 x hmem

def revisionTokenOkModel (hex : List Nat) (sizeDigits : List Nat) : Bool :=
  hex.length == 32 && allCodes lowerHexDigitModel hex &&
    decide (1 ≤ sizeDigits.length) && allCodes decimalDigitModel sizeDigits

theorem revisionTokenOkModel_props (hex sizeDigits : List Nat)
    (h : revisionTokenOkModel hex sizeDigits = true) :
    hex.length = 32 ∧ (∀ x ∈ hex, lowerHexDigitModel x = true) ∧
      1 ≤ sizeDigits.length ∧ (∀ x ∈ sizeDigits, decimalDigitModel x = true) := by
  unfold revisionTokenOkModel at h
  simp only [Bool.and_eq_true, beq_iff_eq, decide_eq_true_eq] at h
  obtain ⟨⟨⟨hlen, hhex⟩, hsize⟩, hdigits⟩ := h
  exact ⟨hlen, allCodes_mem _ _ hhex, hsize, allCodes_mem _ _ hdigits⟩

theorem revisionTokenOkModel_rejects_short (hex sizeDigits : List Nat)
    (h : hex.length ≠ 32) : revisionTokenOkModel hex sizeDigits = false := by
  unfold revisionTokenOkModel
  have hb : (hex.length == 32) = false := by simp [h]
  simp [hb]

theorem revisionTokenOkModel_rejects_nonhex (hex sizeDigits : List Nat)
    (h : allCodes lowerHexDigitModel hex = false) :
    revisionTokenOkModel hex sizeDigits = false := by
  unfold revisionTokenOkModel; simp [h]

-- Size constants (`workspace/models.py` / `reviews.py`)
def MAX_WORKSPACE_LIST_LIMIT : Nat := 200
def MAX_WORKSPACE_READ_BYTES : Nat := 1048576
def MAX_WORKSPACE_SAVE_BYTES : Nat := 1048576
def MAX_WORKSPACE_PATH_CHARS : Nat := 4096
def MAX_WORKSPACE_QUERY_CHARS : Nat := 2000
def MAX_WORKSPACE_CHANGES : Nat := 512
def MAX_WORKSPACE_QUICK_OPEN_LIMIT : Nat := 200
def MAX_REVIEW_FINDINGS : Nat := 200
def MAX_MODEL_FINDINGS : Nat := 100
def REVIEW_ROUNDS : Nat := 2
def REVIEW_TOOL_ROUNDS : Nat := 3
def REVIEW_MAX_TOOL_CALLS : Nat := 12
def REVIEW_TOOL_LINES : Nat := 400
def REVIEW_TOOL_CHARS : Nat := 60000
def REVIEW_SEARCH_FILES : Nat := 2500
def REVIEW_SEARCH_MATCHES : Nat := 80
def REVIEW_GUIDANCE_CHARS : Nat := 4000

theorem workspace_constants :
    MAX_WORKSPACE_LIST_LIMIT = 200 ∧ MAX_WORKSPACE_READ_BYTES = 1048576 ∧
      MAX_WORKSPACE_SAVE_BYTES = 1048576 ∧ MAX_WORKSPACE_PATH_CHARS = 4096 ∧
      MAX_WORKSPACE_QUERY_CHARS = 2000 ∧ MAX_WORKSPACE_CHANGES = 512 ∧
      MAX_WORKSPACE_QUICK_OPEN_LIMIT = 200 := by decide

theorem workspace_review_constants :
    MAX_REVIEW_FINDINGS = 200 ∧ MAX_MODEL_FINDINGS = 100 ∧
      REVIEW_ROUNDS = 2 ∧ REVIEW_TOOL_ROUNDS = 3 ∧ REVIEW_MAX_TOOL_CALLS = 12 ∧
      REVIEW_TOOL_LINES = 400 ∧ REVIEW_TOOL_CHARS = 60000 ∧
      REVIEW_SEARCH_FILES = 2500 ∧ REVIEW_SEARCH_MATCHES = 80 ∧
      REVIEW_GUIDANCE_CHARS = 4000 := by decide

-- ─── Quick open (`workspace/quickopen.py`) ──────────────────────────────────

def isSubsequenceModel {α : Type} [DecidableEq α] : List α → List α → Bool
  | [], _ => true
  | _ :: _, [] => false
  | n :: ns, h :: hs =>
      if n == h then isSubsequenceModel ns hs else isSubsequenceModel (n :: ns) hs

theorem isSubsequenceModel_empty_needle {α : Type} [DecidableEq α] (hay : List α) :
    isSubsequenceModel [] hay = true := by
  cases hay <;> rfl

theorem isSubsequenceModel_refl {α : Type} [DecidableEq α] (xs : List α) :
    isSubsequenceModel xs xs = true := by
  induction xs with
  | nil => rfl
  | cons x rest ih =>
      simp [isSubsequenceModel, ih]

theorem isSubsequenceModel_nil_nonempty {α : Type} [DecidableEq α]
    (n : List α) (h : n ≠ []) : isSubsequenceModel n [] = false := by
  cases n with
  | nil => contradiction
  | cons _ _ => rfl

theorem isSubsequenceModel_append_left {α : Type} [DecidableEq α]
    (needle hay extra : List α) (h : isSubsequenceModel needle hay = true) :
    isSubsequenceModel needle (hay ++ extra) = true := by
  induction hay generalizing needle with
  | nil =>
      cases needle with
      | nil => exact isSubsequenceModel_empty_needle extra
      | cons n ns => simp [isSubsequenceModel] at h
  | cons x xs ih =>
      cases needle with
      | nil => exact isSubsequenceModel_empty_needle _
      | cons n ns =>
          by_cases hx : (n == x) = true
          · have h' : isSubsequenceModel ns xs = true := by
              simpa [isSubsequenceModel, hx] using h
            have hgoal : isSubsequenceModel ns (xs ++ extra) = true := ih ns h'
            simp [isSubsequenceModel, hx, hgoal]
          · have h' : isSubsequenceModel (n :: ns) xs = true := by
              simpa [isSubsequenceModel, hx] using h
            have hgoal : isSubsequenceModel (n :: ns) (xs ++ extra) = true := ih (n :: ns) h'
            simp [isSubsequenceModel, hx, hgoal]

structure ScoredPath where
  tier : Nat := 0
  len : Nat := 0
  path : String := ""
  deriving DecidableEq, Repr

def takeRankedModel (candidates : List ScoredPath) (limit : Nat) : List ScoredPath :=
  (candidates.filter (fun c => c.tier ≤ 4)).take limit

theorem takeRankedModel_length_le_limit (candidates : List ScoredPath) (limit : Nat) :
    (takeRankedModel candidates limit).length ≤ limit := by
  unfold takeRankedModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem takeRankedModel_length_le_input (candidates : List ScoredPath) (limit : Nat) :
    (takeRankedModel candidates limit).length ≤ candidates.length := by
  unfold takeRankedModel
  have h1 : (List.filter (fun c : ScoredPath => c.tier ≤ 4) candidates).length ≤
      candidates.length := List.length_filter_le _ _
  have h2 : ((List.filter (fun c : ScoredPath => c.tier ≤ 4) candidates).take limit).length ≤
      (List.filter (fun c : ScoredPath => c.tier ≤ 4) candidates).length := by
    simp only [List.length_take]; exact Nat.min_le_right _ _
  omega

theorem takeRankedModel_tier_le_four (candidates : List ScoredPath) (limit : Nat)
    (c : ScoredPath) (h : c ∈ takeRankedModel candidates limit) : c.tier ≤ 4 := by
  unfold takeRankedModel at h
  have hf : c ∈ candidates.filter (fun c : ScoredPath => c.tier ≤ 4) :=
    List.mem_of_mem_take h
  have hp := List.mem_filter.mp hf
  exact of_decide_eq_true hp.2

theorem takeRankedModel_eq_filter (candidates : List ScoredPath) (limit : Nat)
    (h : candidates.length ≤ limit) :
    takeRankedModel candidates limit =
      candidates.filter (fun c => c.tier ≤ 4) := by
  unfold takeRankedModel
  apply List.take_of_length_le
  have hle := List.length_filter_le (fun c : ScoredPath => decide (c.tier ≤ 4)) candidates
  omega

-- ─── Reviews (`workspace/reviews.py`) ───────────────────────────────────────

def severityOrderModel : List String := ["critical", "high", "medium", "low", "info"]

def normalizedSeverityModel (s : String) : String :=
  if s ∈ severityOrderModel then s else "medium"

theorem normalizedSeverityModel_mem (s : String) :
    normalizedSeverityModel s ∈ severityOrderModel := by
  unfold normalizedSeverityModel
  by_cases hm : s ∈ severityOrderModel
  · rw [ite_eq_left hm]; exact hm
  · rw [ite_eq_right hm]; simp [severityOrderModel]

theorem normalizedSeverityModel_valid (s : String) :
    severityOrderModel.contains (normalizedSeverityModel s) = true :=
  List.contains_iff_mem.mpr (normalizedSeverityModel_mem s)

theorem normalizedSeverityModel_invalid_default (s : String)
    (h : s ∉ severityOrderModel) :
    normalizedSeverityModel s = "medium" := by
  unfold normalizedSeverityModel
  rw [ite_eq_right h]

def severityRankModel (s : String) : Nat :=
  if s == "critical" then 0
  else if s == "high" then 1
  else if s == "medium" then 2
  else if s == "low" then 3
  else if s == "info" then 4
  else 99

theorem severityRankModel_order :
    severityRankModel "critical" = 0 ∧ severityRankModel "high" = 1 ∧
      severityRankModel "medium" = 2 ∧ severityRankModel "low" = 3 ∧
      severityRankModel "info" = 4 ∧ severityRankModel "bogus" = 99 := by decide

theorem severityRankModel_valid_le_four (s : String)
    (h : severityOrderModel.contains s = true) : severityRankModel s ≤ 4 := by
  have hm := List.contains_iff_mem.mp h
  unfold severityOrderModel at hm
  simp only [List.mem_cons, List.not_mem_nil, or_false] at hm
  rcases hm with rfl | rfl | rfl | rfl | rfl <;> decide

def compactFindingsModel {α : Type} (findings : List α) (limit : Nat) : List α :=
  findings.take limit

theorem compactFindingsModel_length_le_limit {α : Type} (findings : List α) (limit : Nat) :
    (compactFindingsModel findings limit).length ≤ limit := by
  unfold compactFindingsModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem compactFindingsModel_preserves_total {α : Type} (findings : List α) (limit : Nat) :
    (compactFindingsModel findings limit).length ≤ findings.length := by
  unfold compactFindingsModel
  simp only [List.length_take]
  exact Nat.min_le_right _ _

def countTrueModel : List Bool → Nat
  | [] => 0
  | true :: rest => countTrueModel rest + 1
  | false :: rest => countTrueModel rest

theorem countTrueModel_le_length (flags : List Bool) :
    countTrueModel flags ≤ flags.length := by
  induction flags with
  | nil => simp [countTrueModel]
  | cons b rest ih =>
      cases b <;> simp [countTrueModel, ih] <;> omega

#guard scanLineEndings [] == (0, 0, 0)
#guard scanLineEndings [.cr, .lf, .lf] == (1, 0, 1)
#guard detectLineEndingModel [.cr, .lf] == .crlf
#guard detectLineEndingModel [.cr, .other] == .cr
#guard detectLineEndingModel [.other] == .lf
#guard detectLineEndingModel [.cr, .lf, .cr] == .mixed
#guard languageForExtModel ".py" == "python"
#guard languageForExtModel ".unknownext" == "plaintext"
#guard lspLanguageForModel ".tsx" == some "typescript"
#guard lspLanguageForModel ".rs" == none
#guard revisionTokenOkModel [48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99, 100, 101, 102, 48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 97, 98, 99, 100, 101, 102] [49] == true
#guard revisionTokenOkModel [] [49] == false
#guard isSubsequenceModel [1, 3] [1, 2, 3] == true
#guard isSubsequenceModel [3, 1] [1, 2, 3] == false
#guard isSubsequenceModel ([] : List Nat) [1] == true
#guard takeRankedModel [{ tier := 0, len := 3, path := "a" }, { tier := 5, len := 1, path := "b" }] 10 == [{ tier := 0, len := 3, path := "a" }]
#guard normalizedSeverityModel "HIGH" == "medium"
#guard normalizedSeverityModel "high" == "high"
#guard severityRankModel "info" == 4
#guard countTrueModel [true, false, true] == 2

end MachinaVerification.Workspace
