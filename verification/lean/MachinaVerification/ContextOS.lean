import MachinaVerification.Basic

/-!
# Context OS deterministic kernels

Pure models of the standalone Context OS engine (`machina/context_os/`):

* reversible compression: every record preserves its source; exact recovery is
  independent of the rendered view, mode, and tier; paged reads at offset 0
  with the full limit return the source; model-supplied adaptive summaries fall
  back to deterministic receipts when invalid/empty.
* budget packing: whole-line atomic selection never exceeds the budget, keeps
  a subset of the input lines with pointers intact, and accounts omissions as
  `total - kept` (disclosure truthfulness); when every line fits, nothing is
  omitted; default/min/max budget constants are ordered.
* checkpoints: incomplete or malformed checkpoints are rejected; valid
  checkpoints retain non-empty objective/artifact/next-action fields and
  latest-instruction precedence is preserved.
* cursors/scopes/authorization: cursor validity requires matching protocol
  version, operation, scope id, and generation; a stale generation never
  validates; authorized scopes never cross project boundaries and pinned
  tokens never cross session boundaries; page ends stay within total bounds.
* protocol metadata: modern requests require per-request metadata and
  capabilities; unsupported versions and missing capabilities are rejected
  independently; tool catalog constants are pinned.
* crash/restart store recovery: staging only touches a pending buffer, crashing
  discards pending rows without altering committed rows, committing preserves
  the whole staged batch, and recovery is idempotent and schema-preserving.

SQLite/WAL runtime behavior, SHA-256 hashing, regex redaction, network/HTTP
transport validation, Python validation plumbing, and JSON parsing are
unmodeled runtime boundaries exercised by Python conformance fixtures and
repository tests.
-/

namespace MachinaVerification.ContextOS

-- ─── Constants ──────────────────────────────────────────────────────────────

def PROTOCOL_VERSION : String := "2026-07-28"
def MIN_BUDGET_CHARS : Nat := 640
def MAX_BUDGET_CHARS : Nat := 8000
def DEFAULT_BUDGET_CHARS : Nat := 3000
def MIN_OUTPUT_CHARS : Nat := 720
def MAX_OUTPUT_CHARS : Nat := 20000
def MAX_RECEIPTS : Nat := 64
def MAX_ENTRIES : Nat := 200
def RECEIPT_EXCERPT_CHARS : Nat := 220
def CURSOR_VERSION : Nat := 1
def TOOL_LIST_PAGE_SIZE : Nat := 5
def STORE_SCHEMA_VERSION : Nat := 1

def TOOL_NAMES : List String :=
  [ "context_checkpoint", "context_compress", "context_decompress"
  , "context_search", "context_read", "artifact_read", "artifact_search"
  , "memory_digest", "memory_remember", "memory_recall" ]

theorem tool_names_count : TOOL_NAMES.length = 10 := rfl

theorem budget_constants : MIN_BUDGET_CHARS ≤ DEFAULT_BUDGET_CHARS ∧
    DEFAULT_BUDGET_CHARS ≤ MAX_BUDGET_CHARS := by
  decide

/-- Budget validity predicate mirrored by tool schema bounds. -/
def validBudget (b : Nat) : Bool := decide (MIN_BUDGET_CHARS ≤ b ∧ b ≤ MAX_BUDGET_CHARS)

theorem default_budget_valid : validBudget DEFAULT_BUDGET_CHARS = true := by
  decide

theorem below_min_budget_invalid (b : Nat) (h : b < MIN_BUDGET_CHARS) :
    validBudget b = false := by
  unfold validBudget
  have hnot : ¬ (MIN_BUDGET_CHARS ≤ b ∧ b ≤ MAX_BUDGET_CHARS) := by omega
  simp [hnot]

theorem above_max_budget_invalid (b : Nat) (h : MAX_BUDGET_CHARS < b) :
    validBudget b = false := by
  unfold validBudget
  have hnot : ¬ (MIN_BUDGET_CHARS ≤ b ∧ b ≤ MAX_BUDGET_CHARS) := by omega
  simp [hnot]

theorem valid_budget_bounds (b : Nat) (h : validBudget b = true) :
    MIN_BUDGET_CHARS ≤ b ∧ b ≤ MAX_BUDGET_CHARS := by
  unfold validBudget at h
  simpa using of_decide_eq_true h

-- ─── Reversible compression / tiers / adaptive fallback ──────────────────────

/-- Source is modeled as ordered chunks (already redacted before the store boundary). -/
abbrev Source := List String

structure CompressionRecord where
  source : Source
  view : String
  tier1 : String
  tier2 : String
  budget : Nat
  modeRequested : String
  modeUsed : String
  adaptiveValid : Bool
  deriving DecidableEq, Repr

def modeUsedModel (requested : String) (adaptiveValid : Bool) : String :=
  if requested == "adaptive" && adaptiveValid then "adaptive" else "receipts"

def fallbackModel (requested : String) (adaptiveValid : Bool) : Bool :=
  requested == "adaptive" && !adaptiveValid

/-- Compression always stores the exact source alongside the bounded view. -/
def compressModel (src : Source) (view tier1 tier2 : String) (budget : Nat)
    (requested : String) (adaptiveValid : Bool) : CompressionRecord :=
  { source := src
    view := view
    tier1 := tier1
    tier2 := tier2
    budget := budget
    modeRequested := requested
    modeUsed := modeUsedModel requested adaptiveValid
    adaptiveValid := adaptiveValid }

inductive Tier where
  | exact
  | l1
  | l2
  deriving DecidableEq, Repr

def decompressTierModel (rec : CompressionRecord) : Tier → Source
  | .exact => rec.source
  | .l1 => [rec.tier1]
  | .l2 => [rec.tier2]

/-- Exact recovery returns the original source chunks unchanged. -/
theorem decompress_compress_exact (src : Source) (view tier1 tier2 : String)
    (budget : Nat) (requested : String) (adaptiveValid : Bool) :
    decompressTierModel (compressModel src view tier1 tier2 budget requested adaptiveValid) .exact = src := rfl

/-- Exact recovery is independent of the rendered view, tiers, mode, and budget. -/
theorem exact_recovery_independent_of_view (src : Source) (view1 view2 t1 t2 u1 u2 : String)
    (b1 b2 : Nat) (m1 m2 : String) (a1 a2 : Bool) :
    decompressTierModel (compressModel src view1 t1 t2 b1 m1 a1) .exact =
      decompressTierModel (compressModel src view2 u1 u2 b2 m2 a2) .exact := rfl

/-- Model of a paged exact read: drop `offset` characters, then take at most `limit`. -/
def pageModel (offset limit : Nat) (chars : List Char) : List Char :=
  (chars.drop offset).take limit

theorem page_full_roundtrip (chars : List Char) :
    pageModel 0 chars.length chars = chars := by
  simp [pageModel]

theorem page_never_exceeds_limit (offset limit : Nat) (chars : List Char) :
    (pageModel offset limit chars).length ≤ limit := by
  unfold pageModel
  exact List.length_take_le limit (chars.drop offset)

/-- If the adaptive summary is invalid or empty, the engine falls back to receipts. -/
theorem adaptive_invalid_falls_back (src : Source) (view t1 t2 : String) (budget : Nat) :
    (compressModel src view t1 t2 budget "adaptive" false).modeUsed = "receipts" ∧
      fallbackModel "adaptive" false = true := by
  simp [compressModel, modeUsedModel, fallbackModel]

theorem adaptive_valid_uses_adaptive (src : Source) (view t1 t2 : String) (budget : Nat) :
    (compressModel src view t1 t2 budget "adaptive" true).modeUsed = "adaptive" ∧
      fallbackModel "adaptive" true = false := by
  simp [compressModel, modeUsedModel, fallbackModel]

theorem receipts_mode_never_falls_back (src : Source) (view t1 t2 : String) (budget : Nat)
    (a : Bool) :
    (compressModel src view t1 t2 budget "receipts" a).modeUsed = "receipts" ∧
      fallbackModel "receipts" a = false := by
  cases a <;> simp [compressModel, modeUsedModel, fallbackModel]

/-- Compression with an empty source still yields an exact (empty) roundtrip. -/
theorem empty_source_roundtrip (view t1 t2 : String) (budget : Nat) :
    decompressTierModel (compressModel [] view t1 t2 budget "receipts" true) .exact = [] := rfl

-- ─── Budget packing, atomic lines, pointers, omissions ──────────────────────

structure Line where
  text : String
  pointer : Option String
  isReceipt : Bool
  deriving DecidableEq, Repr

def lineCost (l : Line) : Nat := l.text.length + 1

def lineTotal (lines : List Line) : Nat := (lines.map lineCost).sum

/-- Greedy newest-first packer: a line that exceeds the remaining budget is
skipped atomically (never sliced); later shorter lines may still fit. -/
def packLines : Nat → List Line → List Line × Nat
  | _, [] => ([], 0)
  | rem, l :: ls =>
      if lineCost l ≤ rem then
        let res := packLines (rem - lineCost l) ls
        (l :: res.1, lineCost l + res.2)
      else
        packLines rem ls

theorem packLines_length_le (rem : Nat) (lines : List Line) :
    (packLines rem lines).1.length ≤ lines.length := by
  induction lines generalizing rem with
  | nil => simp [packLines]
  | cons l ls ih =>
      unfold packLines
      split
      · simp only [List.length_cons]
        have h := ih (rem - lineCost l)
        omega
      · exact Nat.le_trans (ih rem) (Nat.le_succ _)

theorem packLines_cost_le (rem : Nat) (lines : List Line) :
    (packLines rem lines).2 ≤ rem := by
  induction lines generalizing rem with
  | nil => simp [packLines]
  | cons l ls ih =>
      by_cases hfit : lineCost l ≤ rem
      · simp only [packLines, hfit, ↓reduceIte]
        have h := ih (rem - lineCost l)
        omega
      · simp only [packLines, hfit, ↓reduceIte]
        exact ih rem

theorem packLines_cost_eq_kept (rem : Nat) (lines : List Line) :
    (packLines rem lines).2 = lineTotal (packLines rem lines).1 := by
  induction lines generalizing rem with
  | nil => simp [packLines, lineTotal]
  | cons l ls ih =>
      by_cases hfit : lineCost l ≤ rem
      · simp only [packLines, hfit, ↓reduceIte]
        have h := ih (rem - lineCost l)
        simp [lineTotal, List.map_cons, List.sum_cons, h]
      · simp only [packLines, hfit, ↓reduceIte]
        have h := ih rem
        simpa [lineTotal] using h

theorem packLines_subset (rem : Nat) (lines : List Line) :
    ∀ l ∈ (packLines rem lines).1, l ∈ lines := by
  induction lines generalizing rem with
  | nil => simp [packLines]
  | cons x xs ih =>
      by_cases hfit : lineCost x ≤ rem
      · simp only [packLines, hfit, ↓reduceIte]
        intro l hl
        simp only [List.mem_cons] at hl ⊢
        cases hl with
        | inl hlx => exact Or.inl hlx
        | inr hrest => exact Or.inr (ih (rem - lineCost x) l hrest)
      · simp only [packLines, hfit, ↓reduceIte]
        intro l hl
        exact List.mem_cons_of_mem x (ih rem l hl)

/-- Every pointer carried by a kept line is the exact pointer of an input line. -/
theorem packLines_pointers_preserved (rem : Nat) (lines : List Line) :
    ∀ l ∈ (packLines rem lines).1, ∃ orig ∈ lines, orig.pointer = l.pointer ∧ orig.text = l.text := by
  intro l hl
  exact ⟨l, packLines_subset rem lines l hl, rfl, rfl⟩

/-- Truthful omission accounting: kept + omitted = total input lines. -/
theorem packLines_omission_accounting (rem : Nat) (lines : List Line) :
    (packLines rem lines).1.length + (lines.length - (packLines rem lines).1.length) = lines.length := by
  have h := packLines_length_le rem lines
  omega

/-- Omission count is zero exactly when every input line was kept. -/
theorem packLines_zero_omission_iff (rem : Nat) (lines : List Line) :
    lines.length - (packLines rem lines).1.length = 0 ↔ (packLines rem lines).1.length = lines.length := by
  have h := packLines_length_le rem lines
  omega

/-- If the whole line set fits the budget, nothing is skipped or omitted. -/
theorem packLines_all_fit (rem : Nat) (lines : List Line) (h : lineTotal lines ≤ rem) :
    packLines rem lines = (lines, lineTotal lines) := by
  induction lines generalizing rem with
  | nil => simp [packLines, lineTotal]
  | cons l ls ih =>
      have hsum : lineCost l + lineTotal ls ≤ rem := by
        simpa [lineTotal, List.map_cons, List.sum_cons] using h
      have hcost : lineCost l ≤ rem := by omega
      have hrest : lineTotal ls ≤ rem - lineCost l := by omega
      have ih' := ih (rem - lineCost l) hrest
      simp only [packLines, hcost, ↓reduceIte, ih']
      simp [lineTotal, List.map_cons, List.sum_cons]

/-- A rendered disclosure count equals the modeled omitted count. -/
def omittedModel (lines kept : List Line) : Nat := lines.length - kept.length

theorem omitted_zero_means_complete (lines kept : List Line)
    (hlen : kept.length ≤ lines.length) (h : omittedModel lines kept = 0) :
    kept.length = lines.length := by
  unfold omittedModel at h
  omega

theorem omitted_positive_means_subset (lines kept : List Line)
    (hdrop : lines.length - kept.length > 0) :
    omittedModel lines kept > 0 := hdrop

-- ─── Memory digest omission / budget ────────────────────────────────────────

/-- Bounded digest accounting: selected facts plus omitted facts equal the unique count. -/
structure Digest where
  uniqueCount : Nat
  selectedCount : Nat
  omitted : Nat
  chars : Nat
  maxChars : Nat
  deriving DecidableEq, Repr

def digestConsistent (d : Digest) : Bool :=
  decide (d.selectedCount + d.omitted = d.uniqueCount ∧ d.chars ≤ d.maxChars)

theorem digest_selected_le_unique (d : Digest) (h : digestConsistent d = true) :
    d.selectedCount ≤ d.uniqueCount := by
  unfold digestConsistent at h
  have h' := of_decide_eq_true h
  omega

theorem digest_omission_accounting (d : Digest) (h : digestConsistent d = true) :
    d.selectedCount + d.omitted = d.uniqueCount := by
  unfold digestConsistent at h
  exact (of_decide_eq_true h).1

theorem digest_budget_bound (d : Digest) (h : digestConsistent d = true) :
    d.chars ≤ d.maxChars := by
  unfold digestConsistent at h
  exact (of_decide_eq_true h).2

-- ─── Checkpoints ────────────────────────────────────────────────────────────

structure CheckpointModel where
  objective : String
  expectedArtifact : String
  nextAction : String
  deriving DecidableEq, Repr

def checkpointValid (c : CheckpointModel) : Bool :=
  !c.objective.isEmpty && !c.expectedArtifact.isEmpty && !c.nextAction.isEmpty

theorem checkpoint_valid_fields (c : CheckpointModel) (h : checkpointValid c = true) :
    c.objective ≠ "" ∧ c.expectedArtifact ≠ "" ∧ c.nextAction ≠ "" := by
  unfold checkpointValid at h
  simp only [Bool.and_eq_true, Bool.not_eq_true'] at h
  exact ⟨by simpa using h.1.1, by simpa using h.1.2, by simpa using h.2⟩

theorem checkpoint_empty_objective_rejected (artifact next : String) :
    checkpointValid { objective := "", expectedArtifact := artifact, nextAction := next } = false := by
  simp [checkpointValid]

def effectiveInstructionModel (nextAction : String) (latest : Option String) : Option String :=
  match latest with
  | some s => if s = "" then some nextAction else some s
  | none => some nextAction

theorem latest_instruction_wins (nextAction latest : String) (h : latest ≠ "") :
    effectiveInstructionModel nextAction (some latest) = some latest := by
  simp [effectiveInstructionModel, h]

theorem blank_instruction_uses_checkpoint (nextAction : String) :
    effectiveInstructionModel nextAction (some "") = some nextAction := by
  simp [effectiveInstructionModel]

-- ─── Cursors, scopes, authorization ──────────────────────────────────────────

structure Scope where
  project : String
  session : String
  deriving DecidableEq, Repr

structure TokenScope where
  project : String
  session : String
  allSessions : Bool
  deriving DecidableEq, Repr

inductive AuthDecision where
  | allow (scope : Scope)
  | denyProject
  | denySession
  deriving DecidableEq, Repr

/-- Token authorization after the project/session labels are resolved. -/
def decideToken (tok : TokenScope) (project session : String) : AuthDecision :=
  if project = tok.project then
    if tok.allSessions = true then .allow { project := project, session := session }
    else if session = tok.session then .allow { project := project, session := session }
    else .denySession
  else .denyProject

/-- Token authorization is a pure function of token, requested labels, and local defaults. -/
def authorizeModel (token : Option TokenScope) (reqProject reqSession : Option String)
    (localProject localSession : String) : AuthDecision :=
  match token with
  | none =>
      let project := match reqProject with | some p => p | none => localProject
      let session := match reqSession with | some s => s | none => localSession
      .allow { project := project, session := session }
  | some tok =>
      let project := match reqProject with | some p => p | none => tok.project
      let session := match reqSession with | some s => s | none => tok.session
      decideToken tok project session

theorem decideToken_allow_project (tok : TokenScope) (p s : String) (scope : Scope)
    (h : decideToken tok p s = .allow scope) : scope.project = tok.project := by
  unfold decideToken at h
  by_cases hp : p = tok.project
  · by_cases hall : tok.allSessions = true
    · simp only [hp, hall, ↓reduceIte] at h
      cases h
      rfl
    · by_cases hs : s = tok.session
      · simp only [hp, hall, hs, ↓reduceIte] at h
        cases h
        rfl
      · simp [hp, hall, hs] at h
  · simp [hp] at h

theorem decideToken_allow_session (tok : TokenScope) (p s : String) (scope : Scope)
    (hAll : tok.allSessions = false) (h : decideToken tok p s = .allow scope) :
    scope.session = tok.session := by
  unfold decideToken at h
  by_cases hp : p = tok.project
  · by_cases hall : tok.allSessions = true
    · simp [hAll] at hall
    · by_cases hs : s = tok.session
      · simp only [hp, hall, hs, ↓reduceIte] at h
        cases h
        rfl
      · simp [hp, hall, hs] at h
  · simp [hp] at h

theorem authorize_cross_project_denied (tok : TokenScope) (p : String) (reqS : Option String)
    (localP localS : String) (hne : p ≠ tok.project) :
    authorizeModel (some tok) (some p) reqS localP localS = .denyProject := by
  simp [authorizeModel, decideToken, hne]

theorem authorize_pinned_session_denied (tok : TokenScope) (reqP : Option String) (s : String)
    (localP localS : String) (hAll : tok.allSessions = false) (hne : s ≠ tok.session)
    (hProj : reqP = none ∨ reqP = some tok.project) :
    authorizeModel (some tok) reqP (some s) localP localS = .denySession := by
  cases reqP with
  | none => simp [authorizeModel, decideToken, hAll, hne]
  | some p =>
      have hp : p = tok.project := by
        cases hProj with
        | inl hnone => simp at hnone
        | inr hsome => injection hsome
      subst hp
      simp [authorizeModel, decideToken, hAll, hne]

/-- Any allowed scope through a token stays inside the token's project. -/
theorem authorize_no_cross_project (tok : TokenScope) (reqP reqS : Option String)
    (localP localS : String) (scope : Scope)
    (h : authorizeModel (some tok) reqP reqS localP localS = .allow scope) :
    scope.project = tok.project := by
  unfold authorizeModel at h
  cases reqP with
  | none =>
      cases reqS with
      | none => exact decideToken_allow_project tok tok.project tok.session scope h
      | some s => exact decideToken_allow_project tok tok.project s scope h
  | some p =>
      cases reqS with
      | none => exact decideToken_allow_project tok p tok.session scope h
      | some s => exact decideToken_allow_project tok p s scope h

/-- A pinned token only allows its pinned session. -/
theorem authorize_no_cross_session (tok : TokenScope) (reqP reqS : Option String)
    (localP localS : String) (scope : Scope) (hAll : tok.allSessions = false)
    (h : authorizeModel (some tok) reqP reqS localP localS = .allow scope) :
    scope.session = tok.session := by
  unfold authorizeModel at h
  cases reqP with
  | none =>
      cases reqS with
      | none => exact decideToken_allow_session tok tok.project tok.session scope hAll h
      | some s => exact decideToken_allow_session tok tok.project s scope hAll h
  | some p =>
      cases reqS with
      | none => exact decideToken_allow_session tok p tok.session scope hAll h
      | some s => exact decideToken_allow_session tok p s scope hAll h

/-- A token with all-sessions still never widens to another project. -/
theorem all_sessions_token_same_project (tok : TokenScope) (reqP reqS : Option String)
    (localP localS : String) (scope : Scope)
    (h : authorizeModel (some tok) reqP reqS localP localS = .allow scope) :
    scope.project = tok.project :=
  authorize_no_cross_project tok reqP reqS localP localS scope h

/-- Local (token-less) authorization resolves defaults deterministically. -/
theorem local_defaults_allowed (p s localP localS : String) :
    authorizeModel none (some p) (some s) localP localS = .allow { project := p, session := s } := rfl

structure Cursor where
  version : Nat
  op : String
  scopeId : String
  generation : Nat
  offset : Nat
  deriving DecidableEq, Repr

def cursorValid (expectedOp scopeId : String) (gen : Nat) (c : Cursor) : Bool :=
  decide (c.version = CURSOR_VERSION ∧ c.op = expectedOp ∧ c.scopeId = scopeId ∧ c.generation = gen)

theorem cursor_valid_fields (expectedOp scopeId : String) (gen : Nat) (c : Cursor)
    (h : cursorValid expectedOp scopeId gen c = true) :
    c.version = CURSOR_VERSION ∧ c.op = expectedOp ∧ c.scopeId = scopeId ∧ c.generation = gen := by
  unfold cursorValid at h
  simpa using of_decide_eq_true h

/-- A cursor minted at generation `g` is invalid after the scope bumps to `g + 1`. -/
theorem cursor_invalidated_after_write (op scopeId : String) (g : Nat) (c : Cursor)
    (hgen : c.generation = g) :
    cursorValid op scopeId (g + 1) c = false := by
  unfold cursorValid
  have hnot : ¬ (c.generation = g + 1) := by omega
  simp [hnot]

/-- A cursor from another scope id never validates. -/
theorem cursor_wrong_scope_invalid (op expectedScope _otherScope : String) (gen : Nat) (c : Cursor)
    (hne : c.scopeId ≠ expectedScope) :
    cursorValid op expectedScope gen c = false := by
  unfold cursorValid
  simp [hne]

/-- A cursor used for another operation never validates. -/
theorem cursor_wrong_op_invalid (expectedOp _actualOp scopeId : String) (gen : Nat) (c : Cursor)
    (hne : c.op ≠ expectedOp) :
    cursorValid expectedOp scopeId gen c = false := by
  unfold cursorValid
  simp [hne]

def offsetValid (offset total : Nat) : Bool := decide (offset ≤ total)

theorem offset_valid_bounds (offset total : Nat) (h : offsetValid offset total = true) :
    offset ≤ total := by
  unfold offsetValid at h
  simpa using of_decide_eq_true h

theorem offset_beyond_total_invalid (offset total : Nat) (h : total < offset) :
    offsetValid offset total = false := by
  unfold offsetValid
  have hnot : ¬ offset ≤ total := by omega
  simp [hnot]

def pageEnd (offset limit total : Nat) : Nat := min (offset + limit) total

theorem pageEnd_le_total (offset limit total : Nat) : pageEnd offset limit total ≤ total := by
  unfold pageEnd
  exact Nat.min_le_right _ _

theorem pageEnd_ge_offset (offset limit total : Nat) (h : offset ≤ total) :
    offset ≤ pageEnd offset limit total := by
  unfold pageEnd
  have h1 : offset ≤ offset + limit := Nat.le_add_right offset limit
  exact Nat.le_min.mpr ⟨h1, h⟩

theorem pageEnd_within_limit (offset limit total : Nat) :
    pageEnd offset limit total ≤ offset + limit := by
  unfold pageEnd
  exact Nat.min_le_left _ _

theorem pageEnd_progress (offset limit total : Nat) (hlen : offset < total)
    (hpos : 0 < limit) : pageEnd offset limit total > offset := by
  unfold pageEnd
  have h1 : offset < offset + limit := by omega
  exact Nat.lt_min.mpr ⟨h1, hlen⟩

-- ─── Protocol metadata / stateless discovery ────────────────────────────────

inductive MetaCheck where
  | ok
  | missingMeta
  | missingCapabilities
  | unsupportedVersion
  deriving DecidableEq, Repr

def checkMetaModel (supported : List String) (version : Option String)
    (hasCapabilities : Bool) : MetaCheck :=
  match version with
  | none => .missingMeta
  | some v =>
      if v ∈ supported then
        if hasCapabilities = true then .ok else .missingCapabilities
      else .unsupportedVersion

theorem meta_missing_version_rejected (supported : List String) (caps : Bool) :
    checkMetaModel supported none caps = .missingMeta := rfl

theorem meta_missing_capabilities_rejected (supported : List String) (v : String) :
    checkMetaModel supported (some v) false ≠ .ok := by
  by_cases hmem : v ∈ supported <;> simp [checkMetaModel, hmem]

theorem meta_unsupported_version_rejected (supported : List String) (v : String) (caps : Bool)
    (h : v ∉ supported) :
    checkMetaModel supported (some v) caps = .unsupportedVersion := by
  simp [checkMetaModel, h]

theorem meta_supported_version_ok (supported : List String) (v : String)
    (h : v ∈ supported) :
    checkMetaModel supported (some v) true = .ok := by
  simp [checkMetaModel, h]

/-- Adding an unsupported version never weakens capability requirements. -/
theorem meta_ok_requires_capabilities (supported : List String) (v : String)
    (h : checkMetaModel supported (some v) false = .ok) : False := by
  by_cases hmem : v ∈ supported <;> simp [checkMetaModel, hmem] at h

structure ServerCapabilities where
  tools : Bool
  tasks : Bool
  deriving DecidableEq, Repr

/-- Context OS advertises tools only; it never claims the optional tasks extension. -/
def contextOSCapabilities : ServerCapabilities := { tools := true, tasks := false }

theorem context_os_no_tasks_capability : contextOSCapabilities.tasks = false := rfl

theorem context_os_advertises_tools : contextOSCapabilities.tools = true := rfl

-- ─── Crash/restart store recovery semantics ──────────────────────────────────

abbrev Row := String × String

structure StoreState where
  committed : List Row := []
  pending : List Row := []
  schemaVersion : Nat := STORE_SCHEMA_VERSION
  deriving DecidableEq, Repr

/-- Stage rows in the open transaction buffer only; committed state is untouched. -/
def stageModel (s : StoreState) (rows : List Row) : StoreState :=
  { s with pending := s.pending ++ rows }

/-- Commit atomically moves the whole pending buffer into committed rows. -/
def commitModel (s : StoreState) : StoreState :=
  { s with committed := s.committed ++ s.pending, pending := [] }

/-- A crash drops the pending buffer; committed rows survive untouched. -/
def crashModel (s : StoreState) : StoreState :=
  { s with pending := [] }

/-- Opening a store after a crash performs idempotent recovery. -/
def recoverModel (s : StoreState) : StoreState :=
  crashModel s

/-- Opening a store with an incompatible schema fails closed (no migration). -/
def schemaCompatible (s : StoreState) : Bool :=
  decide (s.schemaVersion = STORE_SCHEMA_VERSION)

theorem recover_preserves_committed (s : StoreState) :
    (recoverModel s).committed = s.committed := rfl

theorem recover_clears_pending (s : StoreState) :
    (recoverModel s).pending = [] := rfl

theorem recover_idempotent (s : StoreState) :
    recoverModel (recoverModel s) = recoverModel s := rfl

theorem recover_preserves_schema (s : StoreState) :
    (recoverModel s).schemaVersion = s.schemaVersion := rfl

theorem compatible_schema_stays_compatible (s : StoreState)
    (h : schemaCompatible s = true) : schemaCompatible (recoverModel s) = true := by
  unfold schemaCompatible at h ⊢
  dsimp only [recoverModel, crashModel]
  exact h

/-- A crash before commit leaves no partial rows from the staged batch. -/
theorem stage_crash_no_partial_rows (s : StoreState) (rows : List Row) :
    (crashModel (stageModel s rows)).committed = s.committed := rfl

/-- Committed rows remain durable across a later crash. -/
theorem commit_then_crash_durable (s : StoreState) :
    (crashModel (commitModel s)).committed = s.committed ++ s.pending := rfl

/-- Recovery after commit exposes every staged row and no pending residue. -/
theorem recover_after_commit_preserves_batch (s : StoreState) (rows : List Row) :
    (recoverModel (commitModel (stageModel s rows))).committed = s.committed ++ (s.pending ++ rows) ∧
      (recoverModel (commitModel (stageModel s rows))).pending = [] := by
  simp [recoverModel, crashModel, commitModel, stageModel]

/-- Staging alone is invisible to readers of committed state (no dirty reads). -/
theorem staged_rows_not_visible_until_commit (s : StoreState) (rows : List Row) :
    (stageModel s rows).committed = s.committed := rfl

/-- A second identical commit is idempotent because pending is empty after the first. -/
theorem double_commit_idempotent (s : StoreState) :
    commitModel (commitModel s) = commitModel s := by
  simp [commitModel]

end MachinaVerification.ContextOS
