import MachinaVerification.Basic

/-!
# Standards compatibility deterministic kernels

Pure models of:
- `core/project_instructions.py`: AGENTS.md override/AGENTS per-directory
  selection, instruction budget allowance/truncation, bounded file counts.
- `platform/agent_plugins.py`, `platform/apm.py`: Agent Plugins 1.0/1.1
  schema/component vocabulary, default skills-only capability allowlist
  requiring explicit MCP/hook approval, plugin-name grammar and relative-path
  safety, APM lockfile version, policy enforcement decision, and allowlist
  narrowing.
- `connectors/stateless.py`, `mcp_server/stateless.py`: stateless MCP
  2026-07-28 version negotiation, discover probe action classification,
  result-type classification, MRTR retry decision, header-value safety and
  routing-header validation outcomes, and Tasks status/transition/poll rules
  plus poll-interval clamping.

Filesystem reads/copying, JSON/YAML parsing, redaction, subprocess hook
execution, base64 bytes, HTTP/stdio transports, async polling/cancellation,
and DB/session state are unmodeled boundaries covered by repository tests and
conformance fixtures.
-/

namespace MachinaVerification.StandardsCompat

-- ─── AGENTS.md project instructions (`core/project_instructions.py`) ─────────

/-- One instruction file per directory: an override shadows `AGENTS.md`. -/
def instructionChoiceModel (overridePresent agentsPresent : Bool) : Option String :=
  if overridePresent then some "AGENTS.override.md"
  else if agentsPresent then some "AGENTS.md"
  else none

theorem instructionChoiceModel_override_wins (agentsPresent : Bool) :
    instructionChoiceModel true agentsPresent = some "AGENTS.override.md" := by
  simp [instructionChoiceModel]

theorem instructionChoiceModel_agents_fallback :
    instructionChoiceModel false true = some "AGENTS.md" := rfl

theorem instructionChoiceModel_none_iff (o a : Bool) :
    instructionChoiceModel o a = none ↔ o = false ∧ a = false := by
  unfold instructionChoiceModel
  cases o <;> cases a <;> simp

/-- Per-file bytes allowed by `min(max(0, per_file), remaining)`. -/
def instructionAllowanceModel (remaining perFile : Nat) : Nat :=
  min perFile remaining

theorem instructionAllowanceModel_le_remaining (remaining perFile : Nat) :
    instructionAllowanceModel remaining perFile ≤ remaining := by
  unfold instructionAllowanceModel
  exact Nat.min_le_right _ _

theorem instructionAllowanceModel_le_per_file (remaining perFile : Nat) :
    instructionAllowanceModel remaining perFile ≤ perFile := by
  unfold instructionAllowanceModel
  exact Nat.min_le_left _ _

theorem instructionAllowanceModel_zero (perFile : Nat) :
    instructionAllowanceModel 0 perFile = 0 := by
  simp [instructionAllowanceModel]

/-- Deterministic safe UTF-8/byte budget prefix (take `limit`). -/
def instructionTruncateModel {α : Type} (budget : Nat) (raw : List α) : List α :=
  raw.take budget

theorem instructionTruncateModel_length_le {α : Type} (budget : Nat) (raw : List α) :
    (instructionTruncateModel budget raw).length ≤ budget := by
  unfold instructionTruncateModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem instructionTruncateModel_short {α : Type} (budget : Nat) (raw : List α)
    (h : raw.length ≤ budget) :
    instructionTruncateModel budget raw = raw := by
  unfold instructionTruncateModel
  exact List.take_of_length_le h

/-- Instruction file-count cap (`max_files`). -/
def instructionFileCapModel {α : Type} (limit : Nat) (items : List α) : List α :=
  items.take limit

theorem instructionFileCapModel_length_le {α : Type} (limit : Nat) (items : List α) :
    (instructionFileCapModel limit items).length ≤ limit := by
  unfold instructionFileCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

-- ─── Agent Plugins 1.0/1.1 + APM (`platform/agent_plugins.py`, `apm.py`) ────

def pluginSchemaSupportedModel (uri : String) : Bool :=
  uri == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json" ||
    uri == "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json"

theorem pluginSchemaSupportedModel_values :
    pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json" = true ∧
      pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json" = true ∧
      pluginSchemaSupportedModel
        "https://agent-plugins.org/schemas/2.0.0/plugin.schema.json" = false := by
  decide

/-- Component vocabulary by schema version: hooks are 1.1-only. -/
def pluginComponentAllowedModel (version component : String) : Bool :=
  match component with
  | "skills" => version == "1.0.0" || version == "1.1.0"
  | "mcp" => version == "1.0.0" || version == "1.1.0"
  | "hooks" => version == "1.1.0"
  | _ => false

theorem pluginComponentAllowedModel_hooks_iff (version : String) :
    pluginComponentAllowedModel version "hooks" = true ↔ version = "1.1.0" := by
  unfold pluginComponentAllowedModel
  simp [beq_iff_eq]

theorem pluginComponentAllowedModel_unknown (version : String) :
    pluginComponentAllowedModel version "bogus" = false := by
  simp [pluginComponentAllowedModel]

/-- Capability allowlist recorded at import; defaults to skills only. -/
structure CapabilityAllowlistModel where
  skills : Bool := true
  mcp : Bool := false
  hooks : Bool := false
  deriving DecidableEq, Repr

def capabilityEffectiveModel (present : Bool) (capability : String)
    (allow : CapabilityAllowlistModel) : Bool :=
  match capability with
  | "skills" => present && allow.skills
  | "mcp" => present && allow.mcp
  | "hooks" => present && allow.hooks
  | _ => false

theorem capabilityEffectiveModel_default_skills_only (present : Bool) :
    capabilityEffectiveModel present "skills" {} = present ∧
      capabilityEffectiveModel present "mcp" {} = false ∧
      capabilityEffectiveModel present "hooks" {} = false := by
  simp [capabilityEffectiveModel]

theorem capabilityEffectiveModel_mcp_requires_allowlist (present : Bool)
    (allow : CapabilityAllowlistModel)
    (h : capabilityEffectiveModel present "mcp" allow = true) : allow.mcp = true := by
  simp only [capabilityEffectiveModel, Bool.and_eq_true] at h
  exact h.2

theorem capabilityEffectiveModel_hooks_requires_allowlist (present : Bool)
    (allow : CapabilityAllowlistModel)
    (h : capabilityEffectiveModel present "hooks" allow = true) : allow.hooks = true := by
  simp only [capabilityEffectiveModel, Bool.and_eq_true] at h
  exact h.2

def pluginNameEdgeAlnum (n : Nat) : Bool :=
  (97 ≤ n && n ≤ 122) || (48 ≤ n && n ≤ 57)

def pluginNameCharAllowed (n : Nat) : Bool :=
  pluginNameEdgeAlnum n || n == 46 || n == 45

def listHeadCode : List Nat → Nat
  | [] => 0
  | c :: _ => c

def listLastCode : List Nat → Nat
  | [] => 0
  | [c] => c
  | _ :: rest => listLastCode rest

def pluginNameShapeOk (name : List Nat) : Bool :=
  !name.isEmpty && decide (name.length ≤ 64)

def pluginNameEdgesOk (name : List Nat) : Bool :=
  pluginNameEdgeAlnum (listHeadCode name) && pluginNameEdgeAlnum (listLastCode name)

def pluginNameValidModel (name : List Nat) : Bool :=
  pluginNameShapeOk name && name.all pluginNameCharAllowed && pluginNameEdgesOk name

theorem pluginNameValidModel_length_le (name : List Nat)
    (h : pluginNameValidModel name = true) : name.length ≤ 64 := by
  unfold pluginNameValidModel pluginNameShapeOk at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  exact h.1.1.2

theorem pluginNameValidModel_nonempty (name : List Nat)
    (h : pluginNameValidModel name = true) : name ≠ [] := by
  intro hempty
  subst hempty
  simp [pluginNameValidModel, pluginNameShapeOk] at h

theorem pluginNameValidModel_chars (name : List Nat)
    (h : pluginNameValidModel name = true) : ∀ c ∈ name, pluginNameCharAllowed c = true := by
  unfold pluginNameValidModel at h
  simp only [Bool.and_eq_true, List.all_eq_true] at h
  exact h.1.2

theorem pluginNameValidModel_rejects_empty : pluginNameValidModel [] = false := rfl

theorem pluginNameValidModel_rejects_upper (c : Nat) (rest : List Nat) (hc : c = 65) :
    pluginNameValidModel (c :: rest) = false := by
  subst hc
  simp [pluginNameValidModel, pluginNameEdgesOk, listHeadCode, pluginNameEdgeAlnum]

theorem pluginNameValidModel_rejects_too_long :
    pluginNameValidModel (List.replicate 65 97) = false := by decide

/-- Package-relative path safety: each segment non-empty and not `.`/`..`. -/
def pathSegmentSafeModel (segment : String) : Bool :=
  segment != "" && segment != "." && segment != ".."

def relativePathSafeModel (segments : List String) : Bool :=
  !segments.isEmpty && segments.all pathSegmentSafeModel

theorem relativePathSafeModel_props (segments : List String)
    (h : relativePathSafeModel segments = true) :
    segments ≠ [] ∧ ".." ∉ segments ∧ "." ∉ segments := by
  unfold relativePathSafeModel at h
  simp only [Bool.and_eq_true, List.all_eq_true] at h
  refine ⟨?_, ?_, ?_⟩
  · intro hempty
    subst hempty
    simp at h
  · intro hmem
    have hs := h.2 ".." hmem
    simp [pathSegmentSafeModel] at hs
  · intro hmem
    have hs := h.2 "." hmem
    simp [pathSegmentSafeModel] at hs

def apmLockfileVersionValidModel (version : String) : Bool :=
  version == "1" || version == "2" || version == "3" || version == "4"

theorem apmLockfileVersionValidModel_values :
    apmLockfileVersionValidModel "4" = true ∧
      apmLockfileVersionValidModel "5" = false ∧
      apmLockfileVersionValidModel "" = false := by
  decide

def apmEnforcementValidModel (enforcement : String) : Bool :=
  enforcement == "off" || enforcement == "warn" || enforcement == "block"

def apmPolicyAllowsModel (enforcement : String) (hasViolations : Bool) : Bool :=
  !(enforcement == "block" && hasViolations)

theorem apmPolicyAllowsModel_warn_never_blocks (hasViolations : Bool) :
    apmPolicyAllowsModel "warn" hasViolations = true := by
  simp [apmPolicyAllowsModel]

theorem apmPolicyAllowsModel_block_requires_no_violations (hasViolations : Bool) :
    apmPolicyAllowsModel "block" hasViolations = true ↔ hasViolations = false := by
  unfold apmPolicyAllowsModel
  cases hasViolations <;> simp

/-- Policy/executable deny can only narrow an existing capability allowlist. -/
def narrowAllowlistModel (allow : CapabilityAllowlistModel)
    (executableBlocked mcpKept : Bool) : CapabilityAllowlistModel :=
  { skills := allow.skills
    mcp := allow.mcp && mcpKept && !executableBlocked
    hooks := allow.hooks && !executableBlocked }

theorem narrowAllowlistModel_preserves_skills (allow : CapabilityAllowlistModel)
    (executableBlocked mcpKept : Bool) :
    (narrowAllowlistModel allow executableBlocked mcpKept).skills = allow.skills := rfl

theorem narrowAllowlistModel_mcp_only_narrows (allow : CapabilityAllowlistModel)
    (executableBlocked mcpKept : Bool)
    (h : (narrowAllowlistModel allow executableBlocked mcpKept).mcp = true) :
    allow.mcp = true ∧ mcpKept = true ∧ executableBlocked = false := by
  simp only [narrowAllowlistModel, Bool.and_eq_true, Bool.not_eq_true'] at h
  rcases h with ⟨⟨hmcp, hkept⟩, hblocked⟩
  exact ⟨hmcp, hkept, by simpa using hblocked⟩

theorem narrowAllowlistModel_hooks_only_narrows (allow : CapabilityAllowlistModel)
    (executableBlocked mcpKept : Bool)
    (h : (narrowAllowlistModel allow executableBlocked mcpKept).hooks = true) :
    allow.hooks = true ∧ executableBlocked = false := by
  simp only [narrowAllowlistModel, Bool.and_eq_true, Bool.not_eq_true'] at h
  rcases h with ⟨hhook, hblocked⟩
  exact ⟨hhook, by simpa using hblocked⟩

-- ─── Stateless MCP 2026-07-28 (`connectors/stateless.py`) ───────────────────

def MCP_MODERN_VERSION : String := "2026-07-28"
def MCP_TASKS_EXTENSION : String := "io.modelcontextprotocol/tasks"
def MCP_ERROR_HEADER_MISMATCH : Int := -32020
def MCP_ERROR_MISSING_CLIENT_CAPABILITY : Int := -32021
def MCP_ERROR_UNSUPPORTED_PROTOCOL_VERSION : Int := -32022
def MCP_MAX_MRTR_ROUNDS : Nat := 10
def MCP_MAX_TASK_POLLS : Nat := 120
def MCP_DEFAULT_TASK_POLL_INTERVAL_MS : Nat := 250
def MCP_MIN_TASK_POLL_INTERVAL_MS : Nat := 10
def MCP_MAX_TASK_POLL_INTERVAL_MS : Nat := 30000

def mcpModernVersions : List String := [MCP_MODERN_VERSION]
def mcpLegacyVersions : List String :=
  ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
def mcpKnownVersions : List String := mcpModernVersions ++ mcpLegacyVersions

def pickSupportedModel : List String → List String → Option String
  | [], _ => none
  | candidate :: rest, supported =>
      if candidate ∈ supported then some candidate
      else pickSupportedModel rest supported

theorem pickSupportedModel_some_mem : ∀ (preferences supported : List String) (v : String),
    pickSupportedModel preferences supported = some v →
      v ∈ preferences ∧ v ∈ supported
  | [], _, _, h => by simp [pickSupportedModel] at h
  | p :: ps, supported, v, h => by
      unfold pickSupportedModel at h
      split at h
      · rename_i hp
        simp only [Option.some.injEq] at h
        subst h
        exact ⟨by simp, hp⟩
      · have hrec := pickSupportedModel_some_mem ps supported v h
        exact ⟨by simp [hrec.1], hrec.2⟩

/-- Client version negotiation: prefer a mutual modern version, else legacy. -/
def negotiateVersionModel (supported : List String) : Option String :=
  match pickSupportedModel mcpModernVersions supported with
  | some version => some version
  | none => pickSupportedModel mcpLegacyVersions supported

theorem negotiateVersionModel_some_mem (supported : List String) (version : String)
    (h : negotiateVersionModel supported = some version) : version ∈ supported := by
  unfold negotiateVersionModel at h
  cases hmodern : pickSupportedModel mcpModernVersions supported with
  | none =>
      simp [hmodern] at h
      exact (pickSupportedModel_some_mem mcpLegacyVersions supported version h).2
  | some modern =>
      simp [hmodern] at h
      subst h
      exact (pickSupportedModel_some_mem mcpModernVersions supported modern hmodern).2

theorem negotiateVersionModel_prefers_modern (supported : List String)
    (h : MCP_MODERN_VERSION ∈ supported) :
    negotiateVersionModel supported = some MCP_MODERN_VERSION := by
  unfold negotiateVersionModel pickSupportedModel
  simp [mcpModernVersions, h]

inductive DiscoverAction where
  | modern
  | retrySupported
  | modernIncompatible
  | legacyFallback
  deriving DecidableEq, Repr

def discoverErrorActionModel (errorCode : Int) (errorSupported : List String) : DiscoverAction :=
  if errorCode == MCP_ERROR_UNSUPPORTED_PROTOCOL_VERSION && !errorSupported.isEmpty then
    if MCP_MODERN_VERSION ∈ errorSupported then .retrySupported
    else if errorSupported.any (fun version => version ∈ mcpLegacyVersions) then .legacyFallback
    else .modernIncompatible
  else .legacyFallback

def discoverActionModel (success : Bool) (supported : List String)
    (errorCode : Int) (errorSupported : List String) : DiscoverAction :=
  if success then
    if MCP_MODERN_VERSION ∈ supported then .modern else .legacyFallback
  else discoverErrorActionModel errorCode errorSupported

theorem discoverActionModel_modern (supported : List String)
    (h : MCP_MODERN_VERSION ∈ supported) :
    discoverActionModel true supported 0 [] = .modern := by
  simp [discoverActionModel, h]

theorem discoverActionModel_retry_supported :
    discoverActionModel false [] (-32022) [MCP_MODERN_VERSION] = .retrySupported := by
  decide

theorem discoverActionModel_modern_incompatible :
    discoverActionModel false [] (-32022) ["2099-01-01"] = .modernIncompatible := by
  decide

theorem discoverActionModel_other_error_legacy :
    discoverActionModel false [] (-32601) [] = .legacyFallback := by
  decide

inductive ResultKind where
  | complete
  | inputRequired
  | task
  | unknown
  deriving DecidableEq, Repr

def resultKindModel : Option String → ResultKind
  | none => .complete
  | some "complete" => .complete
  | some "input_required" => .inputRequired
  | some "task" => .task
  | some _ => .unknown

theorem resultKindModel_values :
    resultKindModel none = .complete ∧
      resultKindModel (some "complete") = .complete ∧
      resultKindModel (some "input_required") = .inputRequired ∧
      resultKindModel (some "task") = .task ∧
      resultKindModel (some "weird") = .unknown := by
  decide

/-- MRTR retry requires an `input_required` result, answered `inputRequests`,
and either present requests or a sealed `requestState`. -/
def mrtrRetryAllowedModel (resultType : String) (hasRequests stateNone covered : Bool) : Bool :=
  resultType == "input_required" &&
    !((!hasRequests) && stateNone) &&
    ((!hasRequests) || covered)

theorem mrtrRetryAllowedModel_requires_input_required (resultType : String)
    (hasRequests stateNone covered : Bool)
    (h : mrtrRetryAllowedModel resultType hasRequests stateNone covered = true) :
    resultType = "input_required" := by
  unfold mrtrRetryAllowedModel at h
  simp only [Bool.and_eq_true] at h
  exact beq_iff_eq.mp h.1.1

theorem mrtrRetryAllowedModel_uncovered_false (stateNone : Bool) :
    mrtrRetryAllowedModel "input_required" true stateNone false = false := by
  simp [mrtrRetryAllowedModel]

theorem mrtrRetryAllowedModel_no_requests_no_state_false (resultType : String)
    (covered : Bool) :
    mrtrRetryAllowedModel resultType false true covered = false := by
  simp [mrtrRetryAllowedModel]

theorem mrtrRetryAllowedModel_covered_true (stateNone : Bool) :
    mrtrRetryAllowedModel "input_required" true stateNone true = true := by
  simp [mrtrRetryAllowedModel]

/-- Plain field-value characters: printable ASCII or tab. -/
def headerCharSafe (n : Nat) : Bool :=
  (32 ≤ n && n ≤ 126) || n == 9

def headerEdgeSafe (n : Nat) : Bool :=
  n != 32 && n != 9

def headerLengthOk (chars : List Nat) : Bool := !chars.isEmpty
def headerCharsOk (chars : List Nat) : Bool := chars.all headerCharSafe
def headerHeadOk (chars : List Nat) : Bool :=
  match chars with
  | [] => false
  | c :: _ => headerEdgeSafe c
def headerLastOk (chars : List Nat) : Bool :=
  match chars.reverse with
  | [] => false
  | c :: _ => headerEdgeSafe c
def headerEdgesOk (chars : List Nat) : Bool := headerHeadOk chars && headerLastOk chars

def headerValueSafeModel (chars : List Nat) : Bool :=
  headerLengthOk chars && headerCharsOk chars && headerEdgesOk chars

theorem headerValueSafeModel_nonempty (chars : List Nat)
    (h : headerValueSafeModel chars = true) : chars ≠ [] := by
  intro hempty
  subst hempty
  simp [headerValueSafeModel, headerLengthOk] at h

theorem headerValueSafeModel_chars (chars : List Nat)
    (h : headerValueSafeModel chars = true) : ∀ c ∈ chars, headerCharSafe c = true := by
  unfold headerValueSafeModel headerCharsOk at h
  simp only [Bool.and_eq_true, List.all_eq_true] at h
  exact h.1.2

theorem headerValueSafeModel_head (chars : List Nat)
    (h : headerValueSafeModel chars = true) :
    match chars with
    | [] => False
    | c :: _ => headerEdgeSafe c = true := by
  unfold headerValueSafeModel headerEdgesOk at h
  simp only [Bool.and_eq_true] at h
  have hhead := h.2.1
  unfold headerHeadOk at hhead
  cases chars with
  | nil => simp [headerLengthOk] at h
  | cons c rest => exact hhead

/-- Values needing base64 sentinel encoding: unsafe or sentinel-looking. -/
def headerEncodingNeedsBase64Model (safe sentinelLike : Bool) : Bool :=
  !safe || sentinelLike

theorem headerEncodingNeedsBase64Model_false_iff (safe sentinelLike : Bool) :
    headerEncodingNeedsBase64Model safe sentinelLike = false ↔
      safe = true ∧ sentinelLike = false := by
  unfold headerEncodingNeedsBase64Model
  cases safe <;> cases sentinelLike <;> simp

inductive HeaderOutcome where
  | ok
  | mismatch
  | unsupported
  deriving DecidableEq, Repr

def headerOutcomeCodeModel : HeaderOutcome → Int
  | .ok => 0
  | .mismatch => -32020
  | .unsupported => -32022

theorem headerOutcomeCodeModel_values :
    headerOutcomeCodeModel .ok = 0 ∧
      headerOutcomeCodeModel .mismatch = -32020 ∧
      headerOutcomeCodeModel .unsupported = -32022 := by
  decide

def metaHeaderMatchesModel (metaVersion : Option String) (headerVersion : String) : Bool :=
  match metaVersion with
  | none => true
  | some mv => mv == headerVersion

theorem metaHeaderMatchesModel_iff (mv : Option String) (hv : String) :
    metaHeaderMatchesModel mv hv = true ↔ mv = none ∨ mv = some hv := by
  unfold metaHeaderMatchesModel
  cases mv with
  | none => simp
  | some m => simp [beq_iff_eq]

def methodHeaderMatchesModel (methodHeader : Option String) (bodyMethod : String) : Bool :=
  match methodHeader with
  | none => false
  | some mh => mh == bodyMethod

theorem methodHeaderMatchesModel_iff (mh : Option String) (bm : String) :
    methodHeaderMatchesModel mh bm = true ↔ mh = some bm := by
  unfold methodHeaderMatchesModel
  cases mh with
  | none => simp
  | some m => simp [beq_iff_eq]

def headerValidationModel (protocolVersion : String) (headerVersion metaVersion methodHeader :
    Option String) (bodyMethod : String) : HeaderOutcome :=
  if protocolVersion != MCP_MODERN_VERSION then .unsupported
  else if headerVersion.isNone then .mismatch
  else if headerVersion != some protocolVersion then .unsupported
  else if !metaHeaderMatchesModel metaVersion (headerVersion.getD "") then .mismatch
  else if !methodHeaderMatchesModel methodHeader bodyMethod then .mismatch
  else .ok

theorem headerValidationModel_ok_construct (pv : String) (hv mv mh : Option String)
    (bm : String) (hpv : pv = MCP_MODERN_VERSION) (hh : hv = some pv)
    (hmv : metaHeaderMatchesModel mv pv = true)
    (hmh : methodHeaderMatchesModel mh bm = true) :
    headerValidationModel pv hv mv mh bm = .ok := by
  subst hpv
  subst hh
  simp [headerValidationModel, hmv, hmh]

theorem headerValidationModel_values :
    headerValidationModel MCP_MODERN_VERSION (some MCP_MODERN_VERSION) none
        (some "tools/list") "tools/list" = .ok ∧
      headerValidationModel MCP_MODERN_VERSION none none (some "tools/list")
        "tools/list" = .mismatch ∧
      headerValidationModel MCP_MODERN_VERSION (some "2025-11-25") none
        (some "tools/list") "tools/list" = .unsupported ∧
      headerValidationModel MCP_MODERN_VERSION (some MCP_MODERN_VERSION)
        (some "2025-11-25") (some "tools/list") "tools/list" = .mismatch ∧
      headerValidationModel MCP_MODERN_VERSION (some MCP_MODERN_VERSION) none
        none "tools/list" = .mismatch ∧
      headerValidationModel MCP_MODERN_VERSION (some MCP_MODERN_VERSION) none
        (some "tools/call") "tools/list" = .mismatch ∧
      headerValidationModel "2025-11-25" (some "2025-11-25") none
        (some "tools/list") "tools/list" = .unsupported := by
  decide

-- ─── Tasks extension statuses, transitions, polling ─────────────────────────

inductive TaskStatusModel where
  | working
  | inputRequired
  | completed
  | failed
  | cancelled
  deriving DecidableEq, Repr

def TaskStatusModel.isTerminal : TaskStatusModel → Bool
  | .completed | .failed | .cancelled => true
  | _ => false

def taskTransitionAllowedModel (current target : TaskStatusModel) : Bool :=
  if current.isTerminal then current == target else true

theorem taskTransitionAllowedModel_terminal_immutable (current target : TaskStatusModel)
    (hc : current.isTerminal = true)
    (h : taskTransitionAllowedModel current target = true) : target = current := by
  cases current <;> cases target <;>
    simp [TaskStatusModel.isTerminal, taskTransitionAllowedModel] at hc h ⊢

theorem taskTransitionAllowedModel_working_valid (target : TaskStatusModel) :
    taskTransitionAllowedModel .working target = true := by
  cases target <;> rfl

def taskStatusValidModel : String → Bool
  | "working" | "input_required" | "completed" | "failed" | "cancelled" => true
  | _ => false

def taskIsTerminalStringModel : String → Bool
  | "completed" | "failed" | "cancelled" => true
  | _ => false

theorem taskIsTerminalStringModel_implies_valid (status : String)
    (h : taskIsTerminalStringModel status = true) : taskStatusValidModel status = true := by
  unfold taskIsTerminalStringModel at h
  split at h
  all_goals simp_all [taskStatusValidModel]

def taskPollIntervalMsModel (ms : Nat) : Nat :=
  max MCP_MIN_TASK_POLL_INTERVAL_MS (min ms MCP_MAX_TASK_POLL_INTERVAL_MS)

theorem taskPollIntervalMsModel_bounds (ms : Nat) :
    MCP_MIN_TASK_POLL_INTERVAL_MS ≤ taskPollIntervalMsModel ms ∧
      taskPollIntervalMsModel ms ≤ MCP_MAX_TASK_POLL_INTERVAL_MS := by
  unfold taskPollIntervalMsModel MCP_MIN_TASK_POLL_INTERVAL_MS MCP_MAX_TASK_POLL_INTERVAL_MS
  omega

theorem taskPollIntervalMsModel_in_range (ms : Nat) (h1 : 10 ≤ ms) (h2 : ms ≤ 30000) :
    taskPollIntervalMsModel ms = ms := by
  unfold taskPollIntervalMsModel MCP_MIN_TASK_POLL_INTERVAL_MS MCP_MAX_TASK_POLL_INTERVAL_MS
  omega

theorem taskPollIntervalMsModel_low_clamps : taskPollIntervalMsModel 1 = 10 := by decide
theorem taskPollIntervalMsModel_high_clamps : taskPollIntervalMsModel 99999999 = 30000 := by decide

def taskPollDecisionModel (status : String) (polls maxPolls : Nat) : String :=
  if !taskStatusValidModel status then "exhausted"
  else if taskIsTerminalStringModel status then "terminal"
  else if status == "input_required" then "cancel_required"
  else if polls >= maxPolls then "exhausted"
  else "continue"

theorem taskPollDecisionModel_values :
    taskPollDecisionModel "working" 0 2 = "continue" ∧
      taskPollDecisionModel "working" 2 2 = "exhausted" ∧
      taskPollDecisionModel "completed" 0 2 = "terminal" ∧
      taskPollDecisionModel "cancelled" 0 2 = "terminal" ∧
      taskPollDecisionModel "input_required" 0 2 = "cancel_required" ∧
      taskPollDecisionModel "bogus" 0 2 = "exhausted" := by
  decide

theorem standardsCompat_constants :
    MCP_MODERN_VERSION = "2026-07-28" ∧
      MCP_TASKS_EXTENSION = "io.modelcontextprotocol/tasks" ∧
      MCP_ERROR_HEADER_MISMATCH = -32020 ∧
      MCP_ERROR_MISSING_CLIENT_CAPABILITY = -32021 ∧
      MCP_ERROR_UNSUPPORTED_PROTOCOL_VERSION = -32022 ∧
      MCP_MAX_MRTR_ROUNDS = 10 ∧ MCP_MAX_TASK_POLLS = 120 ∧
      MCP_DEFAULT_TASK_POLL_INTERVAL_MS = 250 ∧
      MCP_MIN_TASK_POLL_INTERVAL_MS = 10 ∧
      MCP_MAX_TASK_POLL_INTERVAL_MS = 30000 := by decide

#guard instructionChoiceModel true true == some "AGENTS.override.md"
#guard instructionChoiceModel false true == some "AGENTS.md"
#guard instructionChoiceModel false false == none
#guard instructionAllowanceModel 100 16000 == 100
#guard (instructionTruncateModel 4 [1, 2, 3, 4, 5]).length == 4
#guard pluginSchemaSupportedModel
  "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json" == true
#guard pluginComponentAllowedModel "1.0.0" "hooks" == false
#guard pluginComponentAllowedModel "1.1.0" "hooks" == true
#guard capabilityEffectiveModel true "skills" {} == true
#guard capabilityEffectiveModel true "mcp" {} == false
#guard pluginNameValidModel [97, 98, 45, 49] == true
#guard pluginNameValidModel [65, 98] == false
#guard relativePathSafeModel ["skills", "demo"] == true
#guard relativePathSafeModel ["..", "x"] == false
#guard apmPolicyAllowsModel "warn" true == true
#guard apmPolicyAllowsModel "block" true == false
#guard (narrowAllowlistModel { skills := true, mcp := true, hooks := true } true true).mcp == false
#guard negotiateVersionModel ["2025-11-25"] == some "2025-11-25"
#guard negotiateVersionModel ["2026-07-28", "2025-11-25"] == some "2026-07-28"
#guard negotiateVersionModel ["1999-01-01"] == none
#guard discoverActionModel true ["2026-07-28"] 0 [] == .modern
#guard discoverActionModel false [] (-32022) ["2026-07-28"] == .retrySupported
#guard discoverActionModel false [] (-32022) ["2099-01-01"] == .modernIncompatible
#guard discoverActionModel false [] (-32601) [] == .legacyFallback
#guard resultKindModel none == .complete
#guard resultKindModel (some "input_required") == .inputRequired
#guard resultKindModel (some "task") == .task
#guard mrtrRetryAllowedModel "input_required" true false true == true
#guard mrtrRetryAllowedModel "complete" true false true == false
#guard headerValueSafeModel [104, 105] == true
#guard headerValueSafeModel [32, 104] == false
#guard headerValidationModel "2026-07-28" (some "2026-07-28") none (some "tools/list") "tools/list"
  == .ok
#guard headerValidationModel "2026-07-28" (some "2026-07-28") (some "2025-11-25")
  (some "tools/list") "tools/list" == .mismatch
#guard taskTransitionAllowedModel .completed .working == false
#guard taskPollIntervalMsModel 1 == 10
#guard taskPollIntervalMsModel 99999999 == 30000
#guard taskPollDecisionModel "working" 0 120 == "continue"
#guard taskPollDecisionModel "completed" 0 120 == "terminal"
#guard taskPollDecisionModel "input_required" 0 120 == "cancel_required"

end MachinaVerification.StandardsCompat
