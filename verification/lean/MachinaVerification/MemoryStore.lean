import MachinaVerification.Basic

/-!
# Memory store/learning deterministic validation kernels

Pure models of:
- `memory/models.py`: category vocabulary, importance/base-strength clamp to
  [0,1], nonnegative age clamp.
- `memory/forgetting.py`: threshold predicate, importance-modulated decay
  factor ordering (high importance -> slower decay).
- `memory/proposals.py`: kind/origin validation, title/payload bounds,
  pending/history caps.
- `memory/growth.py`: teach key/content/notes bounds, origin/kind validation.
- `memory/experience.py`: bounded tool-name selection and brief cap.
- `memory/authority.py`: ordinary-vs-catalog authority tier.

PostgreSQL/pgvector persistence, embeddings/MMR retrieval, mathematical
exponential floating-point decay, LLM extraction/consolidation, redaction
regexes, and RSI apply/orchestration are unmodeled; conformance fixtures +
repo tests cover them.
-/

namespace MachinaVerification.MemoryStore

def validCategories : List String :=
  ["preference", "decision", "fact", "event", "transient"]

def validCategoryModel (category : String) : Bool := validCategories.contains category

theorem validCategoryModel_mem (category : String)
    (h : validCategoryModel category = true) :
    category = "preference" ∨ category = "decision" ∨ category = "fact" ∨
      category = "event" ∨ category = "transient" := by
  unfold validCategoryModel validCategories at h
  simpa using h

theorem validCategory_rejects_other (category : String)
    (h1 : category ≠ "preference") (h2 : category ≠ "decision") (h3 : category ≠ "fact")
    (h4 : category ≠ "event") (h5 : category ≠ "transient") :
    validCategoryModel category = false := by
  unfold validCategoryModel validCategories
  simp [h1, h2, h3, h4, h5]

def clampPermilleModel (value : Int) : Nat :=
  if value < 0 then 0
  else if value > 1000 then 1000
  else Int.toNat value

theorem clampPermilleModel_le (value : Int) : clampPermilleModel value ≤ 1000 := by
  unfold clampPermilleModel
  by_cases h1 : value < 0
  · simp [h1]
  · by_cases h2 : value > 1000
    · simp [h1, h2]
    · simp [h1, h2]; omega

theorem clampPermilleModel_in_range (value : Int) (h1 : 0 ≤ value) (h2 : value ≤ 1000) :
    clampPermilleModel value = Int.toNat value := by
  unfold clampPermilleModel
  have h1' : ¬ value < 0 := by omega
  have h2' : ¬ value > 1000 := by omega
  simp [h1', h2']

def ageDaysModel (nowMs dtMs : Int) : Nat :=
  if nowMs ≤ dtMs then 0 else Int.toNat (nowMs - dtMs)

theorem ageDaysModel_future_zero (nowMs dtMs : Int) (h : nowMs ≤ dtMs) :
    ageDaysModel nowMs dtMs = 0 := by
  unfold ageDaysModel; simp [h]

def shouldForgetModel (strength threshold : Nat) : Bool := strength < threshold

theorem shouldForgetModel_iff (strength threshold : Nat) :
    shouldForgetModel strength threshold = true ↔ strength < threshold := by
  unfold shouldForgetModel; simp

theorem shouldForgetModel_threshold_zero (strength : Nat) :
    shouldForgetModel strength 0 = false := by
  unfold shouldForgetModel
  have : ¬ strength < 0 := by omega
  simp [this]

def importanceDecayFactorModel (importancePermille : Nat) : Nat :=
  1000 - (min importancePermille 1000)

theorem importanceDecayFactor_bounds (importance : Nat) :
    importanceDecayFactorModel importance ≤ 1000 := by
  unfold importanceDecayFactorModel
  exact Nat.sub_le _ _

-- ─── Proposals (`memory/proposals.py`) ──────────────────────────────────────

def proposalKinds : List String := ["skill", "note", "strategy", "harness"]
def proposalOrigins : List String := ["turn", "autonomous"]

def MAX_TITLE : Nat := 160
def MAX_RATIONALE : Nat := 2000
def MAX_DIFF : Nat := 40000
def MAX_PAYLOAD_BYTES : Nat := 65536
def MAX_PENDING : Nat := 64
def MAX_HISTORY : Nat := 200

theorem proposal_constants :
    MAX_TITLE = 160 ∧ MAX_RATIONALE = 2000 ∧ MAX_DIFF = 40000 ∧
      MAX_PAYLOAD_BYTES = 65536 ∧ MAX_PENDING = 64 ∧ MAX_HISTORY = 200 := by decide

def validateProposalModel (kind origin : String) (titleNonEmpty : Bool)
    (payloadBytes : Nat) : Bool :=
  proposalKinds.contains kind && proposalOrigins.contains origin &&
    titleNonEmpty && payloadBytes ≤ MAX_PAYLOAD_BYTES

theorem validateProposalModel_props (kind origin : String) (titleNonEmpty : Bool)
    (payloadBytes : Nat) (h : validateProposalModel kind origin titleNonEmpty payloadBytes = true) :
    proposalKinds.contains kind = true ∧ proposalOrigins.contains origin = true ∧
      titleNonEmpty = true ∧ payloadBytes ≤ 65536 := by
  unfold validateProposalModel MAX_PAYLOAD_BYTES at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  exact ⟨h.1.1.1, h.1.1.2, h.1.2, h.2⟩

theorem validateProposalModel_bad_kind (kind origin : String) (titleNonEmpty : Bool)
    (payloadBytes : Nat) (h : proposalKinds.contains kind = false) :
    validateProposalModel kind origin titleNonEmpty payloadBytes = false := by
  have hm : kind ∉ proposalKinds := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [h] at hc; simp at hc
  unfold validateProposalModel
  simp [hm]

theorem validateProposalModel_oversize (kind origin : String) (titleNonEmpty : Bool)
    (payloadBytes : Nat) (h : payloadBytes > MAX_PAYLOAD_BYTES) :
    validateProposalModel kind origin titleNonEmpty payloadBytes = false := by
  unfold validateProposalModel
  have hdec : decide (payloadBytes ≤ MAX_PAYLOAD_BYTES) = false := by
    simp; omega
  simp [hdec]

def pendingCapAllowsModel (pending : Nat) : Bool := pending < MAX_PENDING

theorem pendingCapAllowsModel_props (pending : Nat) (h : pendingCapAllowsModel pending = true) :
    pending < 64 := by
  unfold pendingCapAllowsModel MAX_PENDING at h
  simpa using h

theorem pendingCapAllowsModel_full (pending : Nat) (h : pending ≥ 64) :
    pendingCapAllowsModel pending = false := by
  unfold pendingCapAllowsModel MAX_PENDING
  have hlt : ¬ pending < 64 := by omega
  simp [hlt]

-- ─── Growth teach / experience brief / authority ────────────────────────────

def MAX_NOTES_CHARS : Nat := 2400
def MAX_EPISODES : Nat := 500

def teachOriginValidModel (origin : String) : Bool :=
  origin == "human" || origin == "agent"

def teachKindValidModel (kind : String) : Bool :=
  kind == "preference" || kind == "style" || kind == "lesson"

def teachPayloadValidModel (keyLen contentLen notesBytes : Nat) : Bool :=
  decide (1 ≤ keyLen) && decide (keyLen ≤ 64) && decide (1 ≤ contentLen) &&
    decide (contentLen ≤ 500) && decide (notesBytes ≤ MAX_NOTES_CHARS)

theorem teachPayloadValidModel_props (keyLen contentLen notesBytes : Nat)
    (h : teachPayloadValidModel keyLen contentLen notesBytes = true) :
    1 ≤ keyLen ∧ keyLen ≤ 64 ∧ 1 ≤ contentLen ∧ contentLen ≤ 500 ∧
      notesBytes ≤ 2400 := by
  unfold teachPayloadValidModel MAX_NOTES_CHARS at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at h
  obtain ⟨⟨⟨⟨h1, h2⟩, h3⟩, h4⟩, h5⟩ := h
  exact ⟨h1, h2, h3, h4, h5⟩

def takeNamesModel (names : List String) : List String :=
  (uniqueStrings names).take 3

theorem takeNamesModel_length_le (names : List String) : (takeNamesModel names).length ≤ 3 := by
  unfold takeNamesModel
  simp only [List.length_take]
  omega

theorem takeNamesModel_mem (names : List String) (x : String)
    (h : x ∈ takeNamesModel names) : x ∈ names := by
  unfold takeNamesModel at h
  exact mem_uniqueStrings (List.mem_of_mem_take h)

def briefMaxCharsModel (maxChars requestedLen : Nat) : Nat :=
  if maxChars < 80 then 0 else min requestedLen maxChars

theorem briefMaxCharsModel_le (maxChars requestedLen : Nat) :
    briefMaxCharsModel maxChars requestedLen ≤ maxChars := by
  unfold briefMaxCharsModel
  by_cases h : maxChars < 80
  · simp [h]
  · simp [h]; exact Nat.min_le_right _ _

theorem briefMaxCharsModel_too_small (maxChars requestedLen : Nat) (h : maxChars < 80) :
    briefMaxCharsModel maxChars requestedLen = 0 := by
  unfold briefMaxCharsModel; simp [h]

inductive AuthorityTier where
  | ordinary
  | catalog
  deriving DecidableEq, Repr

def authorityTierModel (isCatalog : Bool) : AuthorityTier :=
  if isCatalog then .catalog else .ordinary

theorem authorityTierModel_cases (isCatalog : Bool) :
    authorityTierModel isCatalog = .ordinary ∨ authorityTierModel isCatalog = .catalog := by
  unfold authorityTierModel; split <;> simp

theorem authorityTierModel_ordinary :
    authorityTierModel false = .ordinary ∧ authorityTierModel true = .catalog := by decide

#guard validCategoryModel "fact" == true
#guard validCategoryModel "bogus" == false
#guard clampPermilleModel (-5) == 0
#guard clampPermilleModel 1500 == 1000
#guard clampPermilleModel 500 == 500
#guard ageDaysModel 100 100 == 0
#guard ageDaysModel 100 50 == 50
#guard shouldForgetModel 4 5 == true
#guard shouldForgetModel 5 5 == false
#guard importanceDecayFactorModel 1000 == 0
#guard importanceDecayFactorModel 900 == 100
#guard validateProposalModel "skill" "turn" true 100 == true
#guard validateProposalModel "bogus" "turn" true 100 == false
#guard validateProposalModel "skill" "turn" true 65537 == false
#guard pendingCapAllowsModel 63 == true
#guard pendingCapAllowsModel 64 == false
#guard teachKindValidModel "lesson" == true
#guard teachPayloadValidModel 1 500 2400 == true
#guard teachPayloadValidModel 65 1 1 == false
#guard takeNamesModel ["a", "b", "c", "d"] == ["a", "b", "c"]
#guard briefMaxCharsModel 79 100 == 0
#guard briefMaxCharsModel 700 900 == 700
#guard authorityTierModel true == .catalog

end MachinaVerification.MemoryStore
