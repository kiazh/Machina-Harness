import MachinaVerification.Basic

/-!
# RAG deterministic kernels

Pure models of:
- `machina/rag/search.py`: weighted reciprocal-rank-fusion key order
  (first occurrence across dense then sparse), de-duplicated result ids,
  contribution denominators/weights, and rank-order positivity.
- `machina/rag/reranker.py`: identity/passthrough top-k bounds, backend
  selection matrix (none/cohere/local/http/auto, local-first), and positive
  timeout fallback.
- `machina/rag/chunker.py`: chunk-allocation count/char-bound arithmetic and
  language-alias normalization.

PostgreSQL/pgvector/turbovec queries, embedding/ONNX/HTTP models, tokenizer
counts, floating-point score summation, document loaders/network, and regex
separation details are unmodeled; conformance fixtures + repository tests
cover the real functions.
-/

namespace MachinaVerification.Rag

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

-- ─── Reciprocal Rank Fusion (`rag/search.py`) ───────────────────────────────

/-- Dict insertion order of `rrf_fuse`: dense ids first, then new sparse ids.
This is exactly first-occurrence de-duplication of `denseIds ++ sparseIds`. -/
def fuseKeys (denseIds sparseIds : List String) : List String :=
  uniqueStrings (denseIds ++ sparseIds)

theorem fuseKeys_mem_iff {id : String} {denseIds sparseIds : List String} :
    id ∈ fuseKeys denseIds sparseIds ↔ id ∈ denseIds ∨ id ∈ sparseIds := by
  unfold fuseKeys
  constructor
  · intro h
    exact List.mem_append.mp (mem_uniqueStrings h)
  · intro h
    apply mem_uniqueStrings_intro
    exact List.mem_append.mpr h

theorem fuseKeys_empty : fuseKeys [] [] = [] := rfl

theorem fuseKeys_dense_only_subset (denseIds sparseIds : List String) (id : String)
    (h : id ∈ fuseKeys denseIds sparseIds) :
    id ∈ denseIds ∨ id ∈ sparseIds := (fuseKeys_mem_iff).mp h

/-- One RRF contribution is `weight / (k + rank)`; we carry numerator and
denominator symbolically. -/
structure RRFContribution where
  weight : Nat := 1
  denom : Nat := 61
  deriving DecidableEq, Repr

def denseContributions (weight k : Nat) (id : String) (ranked : List (String × Nat)) :
    List RRFContribution :=
  (ranked.filter (fun p => p.1 == id)).map (fun p => { weight := weight, denom := k + p.2 })

def sparseContributions (weight k : Nat) (id : String) (ranked : List (String × Nat)) :
    List RRFContribution :=
  denseContributions weight k id ranked

def allRRFContributions (k denseWeight keywordWeight : Nat) (id : String)
    (dense sparse : List (String × Nat)) : List RRFContribution :=
  denseContributions denseWeight k id dense ++
    sparseContributions keywordWeight k id sparse

theorem rrf_contributions_empty (k dw kw : Nat) (id : String) :
    allRRFContributions k dw kw id [] [] = [] := by simp [allRRFContributions, denseContributions, sparseContributions]

theorem denseContributions_mem (weight k : Nat) (id : String) (ranked : List (String × Nat))
    (r : Nat) (h : (id, r) ∈ ranked) :
    { weight := weight, denom := k + r } ∈ denseContributions weight k id ranked := by
  unfold denseContributions
  rw [List.mem_map]
  refine ⟨(id, r), ?_, rfl⟩
  rw [List.mem_filter]
  exact ⟨h, by simp⟩

theorem denseContributions_positive (weight k : Nat) (id : String)
    (ranked : List (String × Nat)) (hw : 0 < weight) (hk : 0 < k)
    (h : ∀ p ∈ ranked, 0 < p.2) :
    ∀ c ∈ denseContributions weight k id ranked, 0 < c.weight ∧ 0 < c.denom := by
  intro c hc
  unfold denseContributions at hc
  rw [List.mem_map] at hc
  rcases hc with ⟨p, hp, rfl⟩
  have hpf := (List.mem_filter.mp hp).1
  refine ⟨hw, ?_⟩
  have hp2 := h p hpf
  change 0 < k + p.2
  omega

theorem rrf_denom_lt_of_rank_lt (k r1 r2 : Nat) (h : r1 < r2) :
    k + r1 < k + r2 := by omega

theorem rrf_earlier_rank_larger_cross_product (weight k r1 r2 : Nat)
    (hw : 0 < weight) (h : r1 < r2) :
    weight * (k + r1) < weight * (k + r2) := by
  exact Nat.mul_lt_mul_of_pos_left (by omega : k + r1 < k + r2) hw

/-- Weight monotonicity in the symbolic denominator (cross-multiplied form). -/
theorem rrf_weight_mono (w1 w2 denom : Nat) (h : w1 < w2) (hd : 0 < denom) :
    w1 * denom < w2 * denom :=
  Nat.mul_lt_mul_of_pos_right h hd

-- ─── Reranker selection / identity (`rag/reranker.py`) ──────────────────────

structure RerankerInput where
  backend : String := "auto"
  url : String := ""
  cohereKey : Bool := false
  localAvailable : Bool := false
  deriving DecidableEq, Repr

inductive RerankerKind where
  | cohere
  | local
  | http
  | none
  deriving DecidableEq, Repr

def rerankerSelectionModel (inp : RerankerInput) : RerankerKind :=
  if inp.backend == "none" then .none
  else if inp.backend == "cohere" then if inp.cohereKey then .cohere else .none
  else if inp.backend == "local" then if inp.localAvailable then .local else .none
  else if inp.backend == "http" then if inp.url == "" then .none else .http
  else if inp.backend == "auto" then
    if inp.localAvailable then .local
    else if inp.cohereKey then .cohere
    else .none
  else .none

theorem reranker_none_selected_none : rerankerSelectionModel { backend := "none" } = .none := rfl

theorem reranker_cohere_requires_key (key : Bool) :
    rerankerSelectionModel { backend := "cohere", cohereKey := key } =
      (if key then .cohere else .none) := rfl

theorem reranker_local_requires_available (avail : Bool) :
    rerankerSelectionModel { backend := "local", localAvailable := avail } =
      (if avail then .local else .none) := rfl

theorem reranker_http_requires_url (url : String) :
    rerankerSelectionModel { backend := "http", url := url } =
      (if url == "" then .none else .http) := rfl

theorem reranker_auto_local_first (key : Bool) :
    rerankerSelectionModel { backend := "auto", cohereKey := key, localAvailable := true } = .local := rfl

theorem reranker_auto_cohere_fallback :
    rerankerSelectionModel { backend := "auto", cohereKey := true, localAvailable := false } = .cohere := rfl

theorem reranker_auto_none_available :
    rerankerSelectionModel { backend := "auto", cohereKey := false, localAvailable := false } = .none := rfl

theorem reranker_unknown_backend_none (backend : String) (h : backend ≠ "none")
    (h2 : backend ≠ "cohere") (h3 : backend ≠ "local") (h4 : backend ≠ "http")
    (h5 : backend ≠ "auto") :
    rerankerSelectionModel { backend := backend } = .none := by
  unfold rerankerSelectionModel
  have h1' : (backend == "none") = false := by simp [h]
  have h2' : (backend == "cohere") = false := by simp [h2]
  have h3' : (backend == "local") = false := by simp [h3]
  have h4' : (backend == "http") = false := by simp [h4]
  have h5' : (backend == "auto") = false := by simp [h5]
  simp [h1', h2', h3', h4', h5']

def configuredTimeoutModel (configured : Option Nat) : Nat :=
  match configured with
  | some v => if v = 0 then 10 else v
  | none => 10

theorem configuredTimeoutModel_positive (configured : Option Nat) :
    0 < configuredTimeoutModel configured := by
  unfold configuredTimeoutModel
  cases configured with
  | none => decide
  | some v =>
      by_cases hv : v = 0
      · simp [hv]
      · simp [hv]; omega

def identityRerankModel (docs : List String) (topK : Nat) : List String :=
  docs.take topK

theorem identityRerankModel_length_le_topK (docs : List String) (topK : Nat) :
    (identityRerankModel docs topK).length ≤ topK := by
  unfold identityRerankModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem identityRerankModel_length_le_docs (docs : List String) (topK : Nat) :
    (identityRerankModel docs topK).length ≤ docs.length := by
  unfold identityRerankModel
  simp only [List.length_take]
  exact Nat.min_le_right _ _

theorem identityRerankModel_mem_docs (docs : List String) (topK : Nat) (doc : String)
    (h : doc ∈ identityRerankModel docs topK) : doc ∈ docs := by
  unfold identityRerankModel at h
  exact List.mem_of_mem_take h

-- ─── Chunker pure helpers (`rag/chunker.py`) ────────────────────────────────

/-- Language alias normalization after the adapter trims/lowercases/strips a
leading dot (the string-cleaning adapter is exercised by fixtures). -/
def normalizeLanguageModel (normalized : String) : String :=
  if normalized == "py" || normalized == "python" then "python"
  else if normalized == "js" || normalized == "javascript" then "javascript"
  else if normalized == "ts" || normalized == "typescript" then "typescript"
  else if normalized == "java" then "java"
  else if normalized == "go" then "go"
  else if normalized == "rs" || normalized == "rust" then "rust"
  else normalized

theorem normalizeLanguageModel_python : normalizeLanguageModel "py" = "python" := rfl
theorem normalizeLanguageModel_javascript : normalizeLanguageModel "js" = "javascript" := rfl
theorem normalizeLanguageModel_typescript : normalizeLanguageModel "ts" = "typescript" := rfl
theorem normalizeLanguageModel_rust : normalizeLanguageModel "rs" = "rust" := rfl
theorem normalizeLanguageModel_unknown (s : String) (h1 : s ≠ "py") (h2 : s ≠ "python")
    (h3 : s ≠ "js") (h4 : s ≠ "javascript") (h5 : s ≠ "ts") (h6 : s ≠ "typescript")
    (h7 : s ≠ "java") (h8 : s ≠ "go") (h9 : s ≠ "rs") (h10 : s ≠ "rust") :
    normalizeLanguageModel s = s := by
  unfold normalizeLanguageModel
  have e1 : (s == "py" || s == "python") = false := by simp [h1, h2]
  have e2 : (s == "js" || s == "javascript") = false := by simp [h3, h4]
  have e3 : (s == "ts" || s == "typescript") = false := by simp [h5, h6]
  have e4 : (s == "java") = false := by simp [h7]
  have e5 : (s == "go") = false := by simp [h8]
  have e6 : (s == "rs" || s == "rust") = false := by simp [h9, h10]
  simp [e1, e2, e3, e4, e5, e6]

def estimateTokensModel (chars : Nat) : Nat := chars / 4

theorem estimateTokensModel_mono {a b : Nat} (h : a ≤ b) :
    estimateTokensModel a ≤ estimateTokensModel b := by
  unfold estimateTokensModel
  exact Nat.div_le_div_right h

def MAX_RRF_CANDIDATES : Nat := 400
def DEFAULT_RRF_K : Nat := 60
def DEFAULT_TOP_K : Nat := 50
def DEFAULT_FINAL_TOP_K : Nat := 10

theorem rrf_default_constants :
    DEFAULT_RRF_K = 60 ∧ DEFAULT_TOP_K = 50 ∧ DEFAULT_FINAL_TOP_K = 10 := by decide

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard fuseKeys ["a", "b"] ["b", "c"] == ["a", "b", "c"]
#guard fuseKeys [] ["x", "x"] == ["x"]
#guard (allRRFContributions 60 1 1 "a" [("a", 1), ("b", 2)] [("a", 1)]).length == 2
#guard denseContributions 1 60 "a" [("a", 1), ("b", 2)] == [{ weight := 1, denom := 61 }]
#guard rerankerSelectionModel { backend := "cohere", cohereKey := true } == .cohere
#guard rerankerSelectionModel { backend := "http", url := "" } == .none
#guard rerankerSelectionModel { backend := "http", url := "http://localhost" } == .http
#guard rerankerSelectionModel { backend := "bogus" } == .none
#guard configuredTimeoutModel (some 0) == 10
#guard configuredTimeoutModel (some 15) == 15
#guard identityRerankModel ["a", "b", "c"] 2 == ["a", "b"]
#guard normalizeLanguageModel "ts" == "typescript"
#guard estimateTokensModel 11 == 2

end MachinaVerification.Rag
