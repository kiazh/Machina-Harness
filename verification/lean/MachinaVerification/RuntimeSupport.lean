import MachinaVerification.Basic

/-!
# Runtime support kernels: gateway, skills/planning, observability, config

Pure models of:
- `gateway/errors.py`, `gateway/local_transport.py`: JSON-RPC error code
  constants and local-only transport admission (`local_only || notch_local`).
- `protocol/__init__.py`: legacy event-name canonicalization/idempotence.
- `skills/registry.py`, `skills/metadata.py`, `skills/sections.py`,
  `skills/planned_steps.py`: skill-name grammar, metadata/trigger/content
  bounds, schema/stage vocabularies, slug character constraints, constraint
  dedupe/cap, revision nonnegativity, plan diagnostic/omitted caps.
- `observability/traces.py`, `instrumentation.py`, `audit.py`: retention
  limits, bounded list retention, and field-budget truncation arithmetic.
- `core/config.py`: enum normalization, numeric range predicates, policy-rule
  bounds, and config byte caps.

DB/file persistence, logging sinks, trace/span ContextVars, skill parsing and
injection regexes, semantic ranking, plugin/gateway handlers, config file/env
precedence, install/setup/host/update processes, and telemetry transport are
unmodeled; conformance fixtures + repository tests cover them.
-/

namespace MachinaVerification.RuntimeSupport

-- ─── Gateway errors and local-only transport gate ───────────────────────────

def RPC_PARSE_ERROR : Int := -32700
def RPC_INVALID_REQUEST : Int := -32600
def RPC_METHOD_NOT_FOUND : Int := -32601
def RPC_INVALID_PARAMS : Int := -32602
def RPC_INTERNAL_ERROR : Int := -32603
def RPC_DATABASE_UNAVAILABLE : Int := 1001
def RPC_NOT_FOUND : Int := 1002
def RPC_TURN_IN_PROGRESS : Int := 1003
def RPC_OPERATION_FAILED : Int := 1004
def RPC_UNAUTHORIZED : Int := 1005

theorem gateway_error_codes :
    RPC_PARSE_ERROR = -32700 ∧ RPC_INVALID_REQUEST = -32600 ∧
      RPC_METHOD_NOT_FOUND = -32601 ∧ RPC_INVALID_PARAMS = -32602 ∧
      RPC_INTERNAL_ERROR = -32603 ∧ RPC_DATABASE_UNAVAILABLE = 1001 ∧
      RPC_NOT_FOUND = 1002 ∧ RPC_TURN_IN_PROGRESS = 1003 ∧
      RPC_OPERATION_FAILED = 1004 ∧ RPC_UNAUTHORIZED = 1005 := by decide

def localOnlyAllowedModel (localOnly notchLocal : Bool) : Bool :=
  localOnly || notchLocal

theorem localOnlyAllowedModel_iff (localOnly notchLocal : Bool) :
    localOnlyAllowedModel localOnly notchLocal = true ↔
      localOnly = true ∨ notchLocal = true := by
  unfold localOnlyAllowedModel
  simp [Bool.or_eq_true]

theorem localOnlyAllowedModel_rejects (localOnly notchLocal : Bool)
    (h1 : localOnly = false) (h2 : notchLocal = false) :
    localOnlyAllowedModel localOnly notchLocal = false := by
  simp [localOnlyAllowedModel, h1, h2]

theorem localOnlyAllowedModel_accepts_local (notchLocal : Bool) :
    localOnlyAllowedModel true notchLocal = true := by
  simp [localOnlyAllowedModel]

-- ─── Protocol legacy event-name canonicalization ────────────────────────────

def legacyEventNameModel (name : String) : String :=
  if name == "needs_approval" then "permission.required"
  else if name == "approval.resolved" then "permission.resolved"
  else name

theorem legacyEventNameModel_needs_approval :
    legacyEventNameModel "needs_approval" = "permission.required" := by decide

theorem legacyEventNameModel_approval_resolved :
    legacyEventNameModel "approval.resolved" = "permission.resolved" := by decide

theorem legacyEventNameModel_other (name : String) (h1 : name ≠ "needs_approval")
    (h2 : name ≠ "approval.resolved") : legacyEventNameModel name = name := by
  have e1 : (name == "needs_approval") = false := beq_eq_false_iff_ne.mpr h1
  have e2 : (name == "approval.resolved") = false := beq_eq_false_iff_ne.mpr h2
  unfold legacyEventNameModel
  simp [e1, e2]

theorem legacyEventNameModel_idempotent (name : String) :
    legacyEventNameModel (legacyEventNameModel name) =
      legacyEventNameModel name := by
  by_cases h1 : (name == "needs_approval") = true
  · have heq : name = "needs_approval" := beq_iff_eq.mp h1
    subst heq
    rw [legacyEventNameModel_needs_approval]
    decide
  · have e1 : (name == "needs_approval") = false := by
      cases hb : name == "needs_approval" <;> simp_all
    have hne1 : name ≠ "needs_approval" := by
      intro h; have hc : (name == "needs_approval") = true := beq_iff_eq.mpr h
      rw [e1] at hc; simp at hc
    by_cases h2 : (name == "approval.resolved") = true
    · have heq : name = "approval.resolved" := beq_iff_eq.mp h2
      subst heq
      rw [legacyEventNameModel_approval_resolved]
      decide
    · have e2 : (name == "approval.resolved") = false := by
        cases hb : name == "approval.resolved" <;> simp_all
      have hne2 : name ≠ "approval.resolved" := by
        intro h; have hc : (name == "approval.resolved") = true := beq_iff_eq.mpr h
        rw [e2] at hc; simp at hc
      rw [legacyEventNameModel_other name hne1 hne2]
      exact legacyEventNameModel_other name hne1 hne2

-- ─── Skill metadata/name/content bounds ─────────────────────────────────────

def lowerAlphaCode (n : Nat) : Bool := 97 ≤ n && n ≤ 122
def upperAlphaCode (n : Nat) : Bool := 65 ≤ n && n ≤ 90
def digitCode (n : Nat) : Bool := 48 ≤ n && n ≤ 57
def alnumCode (n : Nat) : Bool := upperAlphaCode n || lowerAlphaCode n || digitCode n
def skillRestCode (n : Nat) : Bool := alnumCode n || n == 95 || n == 45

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

def skillNameCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      alnumCode first && decide (2 ≤ rest.length) && decide (rest.length ≤ 79) &&
        allCodes skillRestCode rest

theorem skillNameCodesOk_props (codes : List Nat) (h : skillNameCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ alnumCode first = true ∧
      2 ≤ rest.length ∧ rest.length ≤ 79 ∧ ∀ x ∈ rest, skillRestCode x = true := by
  cases codes with
  | nil => simp [skillNameCodesOk] at h
  | cons first rest =>
      simp only [skillNameCodesOk, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨⟨hfirst, hmin⟩, hmax⟩, hrest⟩ := h
      exact ⟨first, rest, rfl, hfirst, hmin, hmax, allCodes_mem _ _ hrest⟩

theorem skillNameCodesOk_rejects_short (rest : List Nat)
    (h : rest.length < 2) : skillNameCodesOk (97 :: rest) = false := by
  unfold skillNameCodesOk
  have hdec : decide (2 ≤ rest.length) = false := by simp; omega
  simp [hdec]

theorem skillNameCodesOk_rejects_hyphen_start (rest : List Nat) :
    skillNameCodesOk (45 :: rest) = false := by
  unfold skillNameCodesOk alnumCode upperAlphaCode lowerAlphaCode digitCode
  simp

def triggerLenOkModel (len : Nat) : Bool := 1 ≤ len && len ≤ 100

def triggersOkModel (lens : List Nat) : Bool :=
  decide (lens.length ≤ 32) && allCodes (fun n => decide (1 ≤ n && n ≤ 100)) lens

theorem triggersOkModel_props (lens : List Nat) (h : triggersOkModel lens = true) :
    lens.length ≤ 32 ∧ ∀ n ∈ lens, 1 ≤ n ∧ n ≤ 100 := by
  unfold triggersOkModel at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  refine ⟨h.1, ?_⟩
  intro n hn
  have h1 := allCodes_mem (fun n => decide (1 ≤ n && n ≤ 100)) lens h.2 n hn
  exact of_decide_eq_true h1

theorem triggersOkModel_rejects_too_many (lens : List Nat) (h : lens.length > 32) :
    triggersOkModel lens = false := by
  unfold triggersOkModel
  have hdec : decide (lens.length ≤ 32) = false := by simp; omega
  simp [hdec]

def SKILL_SCHEMA_VERSION : Nat := 2
def SKILL_SIDECAR_SCHEMA_VERSION : Nat := 1
def SKILL_MAX_CONTENT_SIZE : Nat := 1000000
def SKILL_MAX_LIST_ITEMS : Nat := 32
def SKILL_MAX_SECTIONS : Nat := 32
def SKILL_MAX_REQUIRES_PER_SECTION : Nat := 16
def SKILL_MAX_DEPENDENCY_DEPTH : Nat := 8
def SKILL_MAX_IDENTIFIER_LENGTH : Nat := 80
def SKILL_MAX_STRING_LENGTH : Nat := 300
def SKILL_MAX_EXTENSION_FIELDS : Nat := 16
def SKILL_MAX_EXTENSION_VALUE_BYTES : Nat := 2048
def SKILL_MAX_ENRICHMENT_SKILLS : Nat := 64
def SKILL_MAX_DIAGNOSTICS : Nat := 100
def SKILL_MAX_DIAGNOSTIC_MESSAGE : Nat := 300

theorem skill_metadata_constants :
    SKILL_SCHEMA_VERSION = 2 ∧ SKILL_SIDECAR_SCHEMA_VERSION = 1 ∧
      SKILL_MAX_LIST_ITEMS = 32 ∧ SKILL_MAX_SECTIONS = 32 ∧
      SKILL_MAX_REQUIRES_PER_SECTION = 16 ∧ SKILL_MAX_DEPENDENCY_DEPTH = 8 ∧
      SKILL_MAX_IDENTIFIER_LENGTH = 80 ∧ SKILL_MAX_STRING_LENGTH = 300 ∧
      SKILL_MAX_EXTENSION_FIELDS = 16 ∧ SKILL_MAX_EXTENSION_VALUE_BYTES = 2048 ∧
      SKILL_MAX_ENRICHMENT_SKILLS = 64 ∧ SKILL_MAX_DIAGNOSTICS = 100 ∧
      SKILL_MAX_DIAGNOSTIC_MESSAGE = 300 := by decide

def metadataStages : List String :=
  ["plan", "inspect", "implement", "verify", "debug", "review", "deliver", "maintain"]

def metadataStageValidModel (s : String) : Bool := metadataStages.contains s

def skillContentSizeOkModel (chars : Nat) : Bool := chars ≤ SKILL_MAX_CONTENT_SIZE

theorem skillContentSizeOkModel_props (chars : Nat)
    (h : skillContentSizeOkModel chars = true) : chars ≤ 1000000 := by
  unfold skillContentSizeOkModel SKILL_MAX_CONTENT_SIZE at h
  exact of_decide_eq_true h

theorem skillContentSizeOkModel_rejects (chars : Nat) (h : chars > 1000000) :
    skillContentSizeOkModel chars = false := by
  unfold skillContentSizeOkModel SKILL_MAX_CONTENT_SIZE
  have hdec : decide (chars ≤ 1000000) = false := by simp; omega
  exact hdec

-- ─── Section slug character model + planned steps ───────────────────────────

def slugCharOk (n : Nat) : Bool := lowerAlphaCode n || digitCode n || n == 45

def slugifyCode (n : Nat) : Nat :=
  if 65 ≤ n && n ≤ 90 then n + 32
  else if slugCharOk n then n
  else 45

theorem slugifyCode_ok (n : Nat) : slugCharOk (slugifyCode n) = true := by
  unfold slugifyCode
  split
  · rename_i h1
    simp only [Bool.and_eq_true, decide_eq_true_eq] at h1
    unfold slugCharOk lowerAlphaCode digitCode
    have hlo : 97 ≤ n + 32 := by omega
    have hhi : n + 32 ≤ 122 := by omega
    simp [hlo, hhi]
  · split
    · rename_i h2
      exact h2
    · unfold slugCharOk lowerAlphaCode digitCode
      simp

def stageSourcesModel : List String := ["user", "model", "observed"]

def normalizeStageSourceModel (s : String) : Option String :=
  if stageSourcesModel.contains s then some s else none

theorem normalizeStageSourceModel_some (s : String)
    (h : normalizeStageSourceModel s = some s) :
    stageSourcesModel.contains s = true := by
  unfold normalizeStageSourceModel at h
  by_cases hc : stageSourcesModel.contains s = true
  · exact hc
  · have hf : stageSourcesModel.contains s = false := by
      cases hb : stageSourcesModel.contains s <;> simp_all
    rw [ite_eq_right (by simpa using hf)] at h
    simp at h

theorem normalizeStageSourceModel_bogus :
    normalizeStageSourceModel "bogus" = none := by decide

def constraintsModel (xs : List String) : List String := (uniqueStrings xs).take 4

theorem constraintsModel_length_le (xs : List String) : (constraintsModel xs).length ≤ 4 := by
  unfold constraintsModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem constraintsModel_mem (xs : List String) (x : String)
    (h : x ∈ constraintsModel xs) : x ∈ xs := by
  unfold constraintsModel at h
  exact mem_uniqueStrings (List.mem_of_mem_take h)

def clampRevisionModel (raw : Int) : Nat :=
  if raw < 0 then 0 else Int.toNat raw

theorem clampRevisionModel_negative (raw : Int) (h : raw < 0) :
    clampRevisionModel raw = 0 := by
  unfold clampRevisionModel; simp [h]

theorem clampRevisionModel_nonneg (raw : Int) (h : 0 ≤ raw) :
    clampRevisionModel raw = Int.toNat raw := by
  unfold clampRevisionModel
  have hnot : ¬ raw < 0 := by omega
  simp [hnot]

def diagnosticCapModel {α : Type} (items : List α) : List α := items.take 16
def omittedCapModel {α : Type} (items : List α) : List α := items.take 12

theorem diagnosticCapModel_length_le {α : Type} (items : List α) :
    (diagnosticCapModel items).length ≤ 16 := by
  unfold diagnosticCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem omittedCapModel_length_le {α : Type} (items : List α) :
    (omittedCapModel items).length ≤ 12 := by
  unfold omittedCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def MAX_PLAN_DIAGNOSTICS : Nat := 16
def MAX_OMITTED : Nat := 12
def MAX_WHOLE_BODY_UNITS : Nat := 2
def MAX_CONSTRAINTS : Nat := 4
def MAX_CONSTRAINT_CHARS : Nat := 120

theorem plan_constants :
    MAX_PLAN_DIAGNOSTICS = 16 ∧ MAX_OMITTED = 12 ∧ MAX_WHOLE_BODY_UNITS = 2 ∧
      MAX_CONSTRAINTS = 4 ∧ MAX_CONSTRAINT_CHARS = 120 := by decide

-- ─── Observability retention / truncation bounds ────────────────────────────

def OBS_MAX_SPANS_PER_TURN : Nat := 500
def OBS_MAX_LEDGER_ENTRIES_PER_TURN : Nat := 500
def OBS_MAX_RESERVATIONS : Nat := 512
def OBS_MAX_TURNS_RETAINED : Nat := 128
def OBS_ARGS_PREVIEW_CHARS : Nat := 500
def OBS_DIAGNOSTICS_MAX_CHARS : Nat := 2000
def OBS_MAX_FIELD_CHARS : Nat := 512
def OBS_MAX_CONTAINER_ITEMS : Nat := 50
def OBS_MAX_CONTAINER_DEPTH : Nat := 4
def OBS_MAX_LOG_BYTES : Nat := 10485760
def OBS_AUDIT_SPILL_MAX_BYTES : Nat := 10485760

theorem observability_constants :
    OBS_MAX_SPANS_PER_TURN = 500 ∧ OBS_MAX_LEDGER_ENTRIES_PER_TURN = 500 ∧
      OBS_MAX_RESERVATIONS = 512 ∧ OBS_MAX_TURNS_RETAINED = 128 ∧
      OBS_ARGS_PREVIEW_CHARS = 500 ∧ OBS_DIAGNOSTICS_MAX_CHARS = 2000 ∧
      OBS_MAX_FIELD_CHARS = 512 ∧ OBS_MAX_CONTAINER_ITEMS = 50 ∧
      OBS_MAX_CONTAINER_DEPTH = 4 ∧ OBS_MAX_LOG_BYTES = 10485760 ∧
      OBS_AUDIT_SPILL_MAX_BYTES = 10485760 := by decide

def boundedRetentionModel {α : Type} (cap : Nat) (items : List α) : List α :=
  items.take cap

theorem boundedRetentionModel_length_le {α : Type} (cap : Nat) (items : List α) :
    (boundedRetentionModel cap items).length ≤ cap := by
  unfold boundedRetentionModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem boundedRetentionModel_le_input {α : Type} (cap : Nat) (items : List α) :
    (boundedRetentionModel cap items).length ≤ items.length := by
  unfold boundedRetentionModel
  simp only [List.length_take]
  exact Nat.min_le_right _ _

theorem boundedRetentionModel_short {α : Type} (cap : Nat) (items : List α)
    (h : items.length ≤ cap) : boundedRetentionModel cap items = items := by
  unfold boundedRetentionModel
  exact List.take_of_length_le h

def boundWithMarkerModel {α : Type} (limit : Nat) (marker : List α)
    (items : List α) : List α :=
  if items.length ≤ limit then items else items.take limit ++ marker

theorem boundWithMarkerModel_length_le {α : Type} (limit : Nat) (marker : List α)
    (items : List α) : (boundWithMarkerModel limit marker items).length ≤
      limit + marker.length := by
  unfold boundWithMarkerModel
  by_cases h : items.length ≤ limit
  · rw [ite_eq_left (by simpa using h)]
    omega
  · rw [ite_eq_right (by simpa using h)]
    rw [List.length_append, List.length_take]
    have hmin : min limit items.length = limit := Nat.min_eq_left (by omega)
    rw [hmin]
    omega

theorem boundWithMarkerModel_short {α : Type} (limit : Nat) (marker : List α)
    (items : List α) (h : items.length ≤ limit) :
    boundWithMarkerModel limit marker items = items := by
  unfold boundWithMarkerModel
  rw [ite_eq_left (by simpa using h)]

-- ─── Config normalization / range predicates ────────────────────────────────

def enumNormalizeModel (choices : List String) (value : String) : Option String :=
  if choices.contains value then some value else none

theorem enumNormalizeModel_some_mem (choices : List String) (value : String)
    (h : enumNormalizeModel choices value = some value) : value ∈ choices := by
  unfold enumNormalizeModel at h
  by_cases hc : choices.contains value = true
  · exact List.contains_iff_mem.mp hc
  · have hf : choices.contains value = false := by
      cases hb : choices.contains value <;> simp_all
    rw [ite_eq_right (by simpa using hf)] at h
    simp at h

theorem enumNormalizeModel_rejects_outside (choices : List String) (value : String)
    (h : value ∉ choices) : enumNormalizeModel choices value = none := by
  unfold enumNormalizeModel
  have hc : choices.contains value = false := by
    cases hb : choices.contains value with
    | false => rfl
    | true => exact absurd (List.contains_iff_mem.mp hb) h
  rw [ite_eq_right (by simpa using hc)]

def intInRangeModel (lo hi v : Int) : Bool := decide (lo ≤ v && v ≤ hi)

theorem intInRangeModel_props (lo hi v : Int) (h : intInRangeModel lo hi v = true) :
    lo ≤ v ∧ v ≤ hi := by
  unfold intInRangeModel at h
  exact of_decide_eq_true h

theorem intInRangeModel_rejects_low (lo hi v : Int) (h : v < lo) :
    intInRangeModel lo hi v = false := by
  unfold intInRangeModel
  have hdec : decide (lo ≤ v && v ≤ hi) = false := by
    simp; omega
  exact hdec

theorem intInRangeModel_rejects_high (lo hi v : Int) (h : hi < v) :
    intInRangeModel lo hi v = false := by
  unfold intInRangeModel
  have hdec : decide (lo ≤ v && v ≤ hi) = false := by
    simp; omega
  exact hdec

def policyEffectValidModel (s : String) : Bool :=
  s == "allow" || s == "ask" || s == "deny"

def policyRuleBoundsModel (actionLen resourceLen : Nat) (effect : String) : Bool :=
  decide (1 ≤ actionLen) && decide (actionLen ≤ 200) &&
    decide (1 ≤ resourceLen) && decide (resourceLen ≤ 500) &&
    policyEffectValidModel effect

theorem policyRuleBoundsModel_props (actionLen resourceLen : Nat) (effect : String)
    (h : policyRuleBoundsModel actionLen resourceLen effect = true) :
    1 ≤ actionLen ∧ actionLen ≤ 200 ∧ 1 ≤ resourceLen ∧ resourceLen ≤ 500 ∧
      policyEffectValidModel effect = true := by
  unfold policyRuleBoundsModel at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  obtain ⟨⟨⟨⟨h1, h2⟩, h3⟩, h4⟩, h5⟩ := h
  exact ⟨h1, h2, h3, h4, h5⟩

theorem policyRuleBoundsModel_rejects_bad_effect (actionLen resourceLen : Nat)
    (effect : String) (h : policyEffectValidModel effect = false) :
    policyRuleBoundsModel actionLen resourceLen effect = false := by
  unfold policyRuleBoundsModel; simp [h]

def CONFIG_MAX_TOKENS : Nat := 32768
def CONFIG_WORKSPACE_UI_STATE_MAX_BYTES : Nat := 65536
def CONFIG_UI_PREFERENCES_MAX_BYTES : Nat := 16384
def CONFIG_PRICING_TABLE_MAX_BYTES : Nat := 32768
def CONFIG_POLICY_RULES_MAX : Nat := 128

theorem config_limits :
    CONFIG_MAX_TOKENS = 32768 ∧ CONFIG_WORKSPACE_UI_STATE_MAX_BYTES = 65536 ∧
      CONFIG_UI_PREFERENCES_MAX_BYTES = 16384 ∧ CONFIG_PRICING_TABLE_MAX_BYTES = 32768 ∧
      CONFIG_POLICY_RULES_MAX = 128 := by decide

def bytesCapOkModel (cap bytes : Nat) : Bool := bytes ≤ cap

theorem bytesCapOkModel_props (cap bytes : Nat) (h : bytesCapOkModel cap bytes = true) :
    bytes ≤ cap := by
  unfold bytesCapOkModel at h
  exact of_decide_eq_true h

theorem bytesCapOkModel_rejects (cap bytes : Nat) (h : bytes > cap) :
    bytesCapOkModel cap bytes = false := by
  unfold bytesCapOkModel
  have hnot : ¬ bytes ≤ cap := by omega
  simp [hnot]

#guard localOnlyAllowedModel true false == true
#guard localOnlyAllowedModel false false == false
#guard localOnlyAllowedModel false true == true
#guard legacyEventNameModel "needs_approval" == "permission.required"
#guard legacyEventNameModel "message.delta" == "message.delta"
#guard skillNameCodesOk [97, 98, 99] == true
#guard skillNameCodesOk [97, 98] == false
#guard skillNameCodesOk [45, 97, 98] == false
#guard triggersOkModel [1, 100] == true
#guard triggersOkModel [0] == false
#guard metadataStageValidModel "verify" == true
#guard metadataStageValidModel "bogus" == false
#guard slugifyCode 65 == 97
#guard slugifyCode 32 == 45
#guard slugCharOk (slugifyCode 95) == true
#guard constraintsModel ["a", "a", "b", "c", "d", "e"] == ["a", "b", "c", "d"]
#guard clampRevisionModel (-3) == 0
#guard clampRevisionModel 5 == 5
#guard boundedRetentionModel 2 [1, 2, 3] == [1, 2]
#guard boundWithMarkerModel 2 [0] [1, 2, 3] == [1, 2, 0]
#guard intInRangeModel 0 10 5 == true
#guard intInRangeModel 0 10 11 == false
#guard policyRuleBoundsModel 1 1 "allow" == true
#guard policyRuleBoundsModel 1 1 "maybe" == false
#guard bytesCapOkModel 10 11 == false

end MachinaVerification.RuntimeSupport
