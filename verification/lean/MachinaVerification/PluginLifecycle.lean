import MachinaVerification.Basic

/-!
# Plugin lifecycle deterministic kernels

Pure models of:
- `platform/rules.py`: wildcard pattern matching (`*`, `?`, literals) over
  character codes with case-insensitive lowering model.
- `platform/plugins.py`: semantic-version grammar (2..4 numeric segments plus
  optional `-`/`+` suffix), path entrypoint safety (delegated to PlatformRules).
- `plugin_sdk.py`: SDK tool-name grammar (`[a-z][a-z0-9_]{0,63}`), duplicate
  rejection, and request-handling decision precedence (initialize/shutdown/
  unknown method/unknown tool/invalid args/handler failure/result).
- `plugins/registry.py`: non-empty/unique registration, unregister filtering,
  hook vocabulary, timeout floor/default, circuit-breaker failure/cooldown
  transition.
- `plugins/loader.py`: skip-already-loaded/no-entry-point/name-mismatch/
  register decision order.

Filesystem/JSON manifest discovery, importlib entry-point loading, plugin
subprocess JSON-RPC transport/stdio, async hook execution/timeouts/thread pools,
and live registry/logging side effects are unmodeled runtime boundaries; repo
tests + conformance fixtures cover them.
-/

namespace MachinaVerification.PluginLifecycle

-- ─── Wildcard glob matching (`platform/rules.py`) ───────────────────────────

def globMatchAux : Nat → List Nat → List Nat → Bool
  | 0, _, _ => false
  | _fuel + 1, [], [] => true
  | _fuel + 1, [], _ :: _ => false
  | fuel + 1, 42 :: p, s =>
      (match s with
       | [] => false
       | _ :: rest => globMatchAux fuel (42 :: p) rest) ||
        globMatchAux fuel p s
  | fuel + 1, 63 :: p, _ :: s => globMatchAux fuel p s
  | _fuel + 1, 63 :: _, [] => false
  | fuel + 1, c :: p, x :: s => (c == x) && globMatchAux fuel p s
  | _fuel + 1, _ :: _, [] => false

def globMatch (pattern text : List Nat) : Bool :=
  globMatchAux (pattern.length + text.length + 1) pattern text

def asciiLowerCode (n : Nat) : Nat :=
  if 65 ≤ n && n ≤ 90 then n + 32 else n

def globMatchIgnoreCaseModel (pattern text : List Nat) : Bool :=
  globMatch (pattern.map asciiLowerCode) (text.map asciiLowerCode)

theorem asciiLowerCode_not_upper (n : Nat) :
    asciiLowerCode n < 65 ∨ asciiLowerCode n > 90 := by
  unfold asciiLowerCode
  split
  · rename_i h
    simp only [Bool.and_eq_true, decide_eq_true_eq] at h
    omega
  · rename_i h
    simp only [Bool.and_eq_true, decide_eq_true_eq, not_and] at h
    omega

theorem globMatch_nil_nil : globMatch [] [] = true := by decide
theorem globMatch_nil_cons (x : Nat) (xs : List Nat) :
    globMatch [] (x :: xs) = false := by
  unfold globMatch globMatchAux
  simp

theorem globMatch_star_nil : globMatch [42] [] = true := by decide
theorem globMatchAux_star (xs : List Nat) :
    ∀ fuel, xs.length + 2 ≤ fuel → globMatchAux fuel [42] xs = true := by
  induction xs with
  | nil =>
      intro fuel h
      cases fuel with
      | zero => omega
      | succ f =>
          cases f with
          | zero => omega
          | succ f' =>
              simp [globMatchAux]
  | cons x rest ih =>
      intro fuel h
      cases fuel with
      | zero => omega
      | succ f =>
          have hle : rest.length + 2 ≤ f := by simp at h; omega
          have hrec := ih f hle
          simp [globMatchAux, hrec]

theorem globMatch_star_any (xs : List Nat) : globMatch [42] xs = true := by
  have h := globMatchAux_star xs (xs.length + 2) (by omega)
  simpa [globMatch, Nat.add_assoc, Nat.add_comm, Nat.add_left_comm] using h

theorem globMatch_question_one (x : Nat) : globMatch [63] [x] = true := by
  rfl

theorem globMatch_question_empty : globMatch [63] [] = false := by decide
theorem globMatch_question_two (x y : Nat) : globMatch [63] [x, y] = false := by
  rfl

theorem globMatch_ignore_case_values :
    globMatchIgnoreCaseModel [71, 73, 84, 32, 42] [103, 105, 116, 32, 115, 116, 97, 116, 117, 115] =
      true := by decide

-- ─── Version grammar (`platform/plugins.py`) ────────────────────────────────

def isDigitCode (n : Nat) : Bool := 48 ≤ n && n ≤ 57
def isUpperCode (n : Nat) : Bool := 65 ≤ n && n ≤ 90
def isLowerCode (n : Nat) : Bool := 97 ≤ n && n ≤ 122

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

def versionSegmentOk (digits : List Nat) : Bool :=
  !digits.isEmpty && allCodes isDigitCode digits

def versionSuffixChar (n : Nat) : Bool :=
  isDigitCode n || isUpperCode n || isLowerCode n || n == 46 || n == 45

def versionSuffixOk : List Nat → Bool
  | [] => true
  | sign :: rest =>
      (sign == 45 || sign == 43) && !rest.isEmpty && allCodes versionSuffixChar rest

def versionValidationModel (segments : List (List Nat)) (suffix : List Nat) : Bool :=
  decide (2 ≤ segments.length && segments.length ≤ 4) &&
    segments.all versionSegmentOk && versionSuffixOk suffix

theorem versionValidationModel_props (segments : List (List Nat)) (suffix : List Nat)
    (h : versionValidationModel segments suffix = true) :
    2 ≤ segments.length ∧ segments.length ≤ 4 ∧
      (∀ seg ∈ segments, seg ≠ [] ∧ allCodes isDigitCode seg = true) ∧
      versionSuffixOk suffix = true := by
  unfold versionValidationModel at h
  simp only [Bool.and_eq_true, decide_eq_true_eq, List.all_eq_true] at h
  obtain ⟨⟨hlen, hsegs⟩, hsuffix⟩ := h
  refine ⟨hlen.1, hlen.2, ?_, hsuffix⟩
  intro seg hmem
  have hs := hsegs seg hmem
  unfold versionSegmentOk at hs
  simp only [Bool.and_eq_true, Bool.not_eq_true', List.isEmpty_eq_false_iff] at hs
  exact ⟨hs.1, hs.2⟩

theorem versionValidationModel_rejects_one_segment (suffix : List Nat) :
    versionValidationModel [[49, 50]] suffix = false := by
  simp [versionValidationModel]

theorem versionValidationModel_rejects_five_segments (suffix : List Nat) :
    versionValidationModel [[49], [50], [51], [52], [53]] suffix = false := by
  simp [versionValidationModel]

theorem versionValidationModel_rejects_empty_segment :
    versionValidationModel [[49], []] [] = false := by
  unfold versionValidationModel versionSegmentOk; decide

theorem versionValidationModel_accepts_basic :
    versionValidationModel [[49], [50], [51]] [] = true ∧
      versionValidationModel [[49], [50], [51], [52]] [45, 98, 101, 116, 97] = true ∧
      versionValidationModel [[49], [50]] [43, 97, 46, 49] = true := by
  unfold versionValidationModel versionSegmentOk versionSuffixOk versionSuffixChar
    isDigitCode isUpperCode isLowerCode allCodes
  decide

-- ─── SDK tool names + duplicate handling (`plugin_sdk.py`) ──────────────────

def sdkToolRestOk (n : Nat) : Bool := isLowerCode n || isDigitCode n || n == 95

def sdkToolNameCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      isLowerCode first && decide (rest.length ≤ 63) &&
        allCodes sdkToolRestOk rest

theorem sdkToolNameCodesOk_props (codes : List Nat)
    (h : sdkToolNameCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ isLowerCode first = true ∧
      rest.length ≤ 63 ∧ ∀ x ∈ rest, sdkToolRestOk x = true := by
  cases codes with
  | nil => simp [sdkToolNameCodesOk] at h
  | cons first rest =>
      simp only [sdkToolNameCodesOk, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨hfirst, hlen⟩, hrest⟩ := h
      exact ⟨first, rest, rfl, hfirst, hlen, allCodes_mem _ _ hrest⟩

theorem sdkToolNameCodesOk_rejects_upper (rest : List Nat) :
    sdkToolNameCodesOk (65 :: rest) = false := by
  unfold sdkToolNameCodesOk isLowerCode; simp

theorem sdkToolNameCodesOk_rejects_dash (rest : List Nat) :
    sdkToolNameCodesOk (97 :: 45 :: rest) = false := by
  unfold sdkToolNameCodesOk sdkToolRestOk allCodes isLowerCode isDigitCode
  simp

def sdkRegisterToolModel (names : List String) (name : String) (nameOk : Bool) :
    Option (List String) :=
  if nameOk then
    (if names.contains name then none else some (names ++ [name]))
  else none

theorem sdkRegisterToolModel_some (names : List String) (name : String) (nameOk : Bool)
    (out : List String) (h : sdkRegisterToolModel names name nameOk = some out) :
    nameOk = true ∧ names.contains name = false ∧ out = names ++ [name] := by
  unfold sdkRegisterToolModel at h
  by_cases hok : nameOk = true
  · rw [ite_eq_left hok] at h
    by_cases hc : names.contains name = true
    · rw [ite_eq_left hc] at h; simp at h
    · rw [ite_eq_right hc] at h
      have hf : names.contains name = false := by
        cases hb : names.contains name with
        | false => rfl
        | true => exact absurd hb hc
      simp only [Option.some.injEq] at h
      exact ⟨hok, hf, h.symm⟩
  · rw [ite_eq_right hok] at h; simp at h

theorem sdkRegisterToolModel_duplicate_rejected (names : List String) (name : String)
    (h : names.contains name = true) (nameOk : Bool) :
    sdkRegisterToolModel names name nameOk = none := by
  unfold sdkRegisterToolModel
  by_cases hok : nameOk = true
  · rw [ite_eq_left hok]; rw [ite_eq_left h]
  · rw [ite_eq_right hok]

-- ─── SDK request-handling decision precedence ───────────────────────────────

inductive PluginMessageDecision where
  | initializeResult
  | stop
  | unknownMethodError
  | unknownMethodIgnore
  | unknownToolError
  | unknownToolIgnore
  | invalidArgsError
  | handlerTypeError
  | handlerError
  | toolResult
  deriving DecidableEq, Repr

def pluginHandleDecisionModel (isInitialize isShutdown isToolsCall hasRequestId toolExists
    argsMapping handlerOk handlerTypeError : Bool) : PluginMessageDecision :=
  if isInitialize then .initializeResult
  else if isShutdown then .stop
  else if !isToolsCall then
    if hasRequestId then .unknownMethodError else .unknownMethodIgnore
  else if !toolExists then
    if hasRequestId then .unknownToolError else .unknownToolIgnore
  else if !argsMapping then .invalidArgsError
  else if !handlerOk then
    if handlerTypeError then .handlerTypeError else .handlerError
  else .toolResult

theorem pluginHandleDecisionModel_initialize (shutdown toolsCall hasId tool args handlerOk
    handlerType : Bool) :
    pluginHandleDecisionModel true shutdown toolsCall hasId tool args handlerOk handlerType =
      .initializeResult := by
  unfold pluginHandleDecisionModel; simp

theorem pluginHandleDecisionModel_shutdown (toolsCall hasId tool args handlerOk handlerType : Bool) :
    pluginHandleDecisionModel false true toolsCall hasId tool args handlerOk handlerType =
      .stop := by
  unfold pluginHandleDecisionModel; simp

theorem pluginHandleDecisionModel_unknown_method (hasId toolExists argsMapping handlerOk
    handlerType : Bool) :
    pluginHandleDecisionModel false false false hasId toolExists argsMapping handlerOk
      handlerType = (if hasId then .unknownMethodError else .unknownMethodIgnore) := by
  unfold pluginHandleDecisionModel; simp

theorem pluginHandleDecisionModel_unknown_tool (hasId argsMapping handlerOk handlerType : Bool) :
    pluginHandleDecisionModel false false true hasId false argsMapping handlerOk handlerType =
      (if hasId then .unknownToolError else .unknownToolIgnore) := by
  unfold pluginHandleDecisionModel; simp

theorem pluginHandleDecisionModel_invalid_args (handlerOk handlerType : Bool) :
    pluginHandleDecisionModel false false true true true false handlerOk handlerType =
      .invalidArgsError := by
  unfold pluginHandleDecisionModel; simp

theorem pluginHandleDecisionModel_handler_failure (handlerType : Bool) :
    pluginHandleDecisionModel false false true true true true false handlerType =
      (if handlerType then .handlerTypeError else .handlerError) := by
  unfold pluginHandleDecisionModel; simp

theorem pluginHandleDecisionModel_success :
    pluginHandleDecisionModel false false true true true true true true = .toolResult := by
  unfold pluginHandleDecisionModel; simp

-- ─── Registry registration/unregister/circuit-breaker ───────────────────────

def registryRegisterModel (names : List String) (name : String) (nameOk : Bool) :
    Option (List String) :=
  if nameOk then
    (if names.contains name then none else some (names ++ [name]))
  else none

theorem registryRegisterModel_some (names : List String) (name : String) (nameOk : Bool)
    (out : List String) (h : registryRegisterModel names name nameOk = some out) :
    nameOk = true ∧ names.contains name = false ∧ out = names ++ [name] := by
  unfold registryRegisterModel at h
  by_cases hok : nameOk = true
  · rw [ite_eq_left hok] at h
    by_cases hc : names.contains name = true
    · rw [ite_eq_left hc] at h; simp at h
    · rw [ite_eq_right hc] at h
      have hf : names.contains name = false := by
        cases hb : names.contains name with
        | false => rfl
        | true => exact absurd hb hc
      simp only [Option.some.injEq] at h
      exact ⟨hok, hf, h.symm⟩
  · rw [ite_eq_right hok] at h; simp at h

theorem registryRegisterModel_duplicate_rejected (names : List String) (name : String)
    (h : names.contains name = true) (nameOk : Bool) :
    registryRegisterModel names name nameOk = none := by
  unfold registryRegisterModel
  by_cases hok : nameOk = true
  · rw [ite_eq_left hok]; rw [ite_eq_left h]
  · rw [ite_eq_right hok]

def registryUnregisterModel (names : List String) (name : String) : List String :=
  names.filter (fun n => n != name)

theorem registryUnregisterModel_absent (names : List String) (name : String) :
    (registryUnregisterModel names name).contains name = false := by
  unfold registryUnregisterModel
  cases h : (names.filter (fun n => n != name)).contains name with
  | false => rfl
  | true =>
      have hmem := List.mem_filter.mp (List.contains_iff_mem.mp h)
      have hself : (name != name) = true := hmem.2
      simp at hself

theorem registryUnregisterModel_preserves_other (names : List String) (name x : String)
    (hx : x ∈ registryUnregisterModel names name) : x ∈ names ∧ x ≠ name := by
  unfold registryUnregisterModel at hx
  have hp := List.mem_filter.mp hx
  have hneq : (x != name) = true := hp.2
  exact ⟨hp.1, bne_iff_ne.mp hneq⟩

def pluginHookValidModel (hook : String) : Bool :=
  hook == "pre_agent_run" || hook == "post_agent_run" || hook == "on_tool_call" ||
    hook == "on_tool_result" || hook == "on_memory_extract"

theorem pluginHookValidModel_values :
    pluginHookValidModel "pre_agent_run" = true ∧
      pluginHookValidModel "on_tool_call" = true ∧
      pluginHookValidModel "bogus" = false := by decide

def breakerStepModel (failures : Nat) (failed : Bool) : Nat × Bool :=
  if !failed then (0, false)
  else if failures + 1 < 3 then (failures + 1, false)
  else (0, true)

theorem breakerStepModel_success (failures : Nat) :
    breakerStepModel failures false = (0, false) := by
  unfold breakerStepModel; simp

theorem breakerStepModel_first_failure :
    breakerStepModel 0 true = (1, false) ∧ breakerStepModel 1 true = (2, false) := by
  unfold breakerStepModel; decide

theorem breakerStepModel_third_failure_trips :
    breakerStepModel 2 true = (0, true) := by
  unfold breakerStepModel; decide

theorem breakerStepModel_trips_at_limit (failures : Nat) (failed : Bool)
    (h : failures + 1 ≥ 3) (hf : failed = true) :
    (breakerStepModel failures failed).2 = true ∧ (breakerStepModel failures failed).1 = 0 := by
  unfold breakerStepModel
  rw [hf]
  have hnot : (failures + 1 < 3) = false := by
    simp; omega
  simp [hnot]

theorem breakerStepModel_below_limit (failures : Nat) (failed : Bool)
    (h : failures + 1 < 3) (hf : failed = true) :
    (breakerStepModel failures failed).1 = failures + 1 ∧
      (breakerStepModel failures failed).2 = false := by
  unfold breakerStepModel
  rw [hf]
  simp [h]

def pluginTimeoutMillisModel (parseOk : Bool) (configuredMillis : Nat) : Nat :=
  if !parseOk then 5000 else max 10 configuredMillis

theorem pluginTimeoutMillisModel_bounds (parseOk : Bool) (configuredMillis : Nat) :
    10 ≤ pluginTimeoutMillisModel parseOk configuredMillis := by
  unfold pluginTimeoutMillisModel
  by_cases h : parseOk = true
  · simp only [h, Bool.not_true, Bool.false_eq_true, ite_false]
    exact Nat.le_max_left 10 configuredMillis
  · simp [h]

theorem pluginTimeoutMillisModel_invalid_default (configuredMillis : Nat) :
    pluginTimeoutMillisModel false configuredMillis = 5000 := by
  unfold pluginTimeoutMillisModel; simp

theorem pluginTimeoutMillisModel_clamps_low (configuredMillis : Nat) :
    pluginTimeoutMillisModel true configuredMillis = max 10 configuredMillis := by
  unfold pluginTimeoutMillisModel; simp

-- ─── Loader decision precedence (`plugins/loader.py`) ───────────────────────

inductive LoaderAction where
  | skipLoaded
  | skipNoEntry
  | rejectNameMismatch
  | register
  deriving DecidableEq, Repr

def loaderActionModel (alreadyLoaded entryAvailable nameMatches : Bool) : LoaderAction :=
  if alreadyLoaded then .skipLoaded
  else if !entryAvailable then .skipNoEntry
  else if !nameMatches then .rejectNameMismatch
  else .register

theorem loaderActionModel_register_iff (loaded available nameMatches : Bool) :
    loaderActionModel loaded available nameMatches = .register ↔
      loaded = false ∧ available = true ∧ nameMatches = true := by
  unfold loaderActionModel
  by_cases h1 : loaded = true <;> by_cases h2 : available = true <;>
    by_cases h3 : nameMatches = true <;> simp_all

theorem loaderActionModel_loaded (available nameMatches : Bool) :
    loaderActionModel true available nameMatches = .skipLoaded := by
  unfold loaderActionModel; simp

theorem loaderActionModel_no_entry (nameMatches : Bool) :
    loaderActionModel false false nameMatches = .skipNoEntry := by
  unfold loaderActionModel; simp

theorem loaderActionModel_mismatch :
    loaderActionModel false true false = .rejectNameMismatch := by
  unfold loaderActionModel; simp

-- ─── Constants ──────────────────────────────────────────────────────────────

def PLUGIN_FAILURE_LIMIT : Nat := 3
def PLUGIN_COOLDOWN_SECONDS : Nat := 30
def PLUGIN_DEFAULT_TIMEOUT_MILLIS : Nat := 5000
def PLUGIN_MIN_TIMEOUT_MILLIS : Nat := 10
def PLUGIN_SDK_TOOL_MAX_REST : Nat := 63

theorem plugin_lifecycle_constants :
    PLUGIN_FAILURE_LIMIT = 3 ∧ PLUGIN_COOLDOWN_SECONDS = 30 ∧
      PLUGIN_DEFAULT_TIMEOUT_MILLIS = 5000 ∧ PLUGIN_MIN_TIMEOUT_MILLIS = 10 ∧
      PLUGIN_SDK_TOOL_MAX_REST = 63 := by decide

#guard globMatch [103, 105, 116, 32, 42] [103, 105, 116, 32, 115, 116, 97, 116, 117, 115] == true
#guard globMatch [103, 105, 116, 42] [103, 105, 116] == true
#guard globMatch [103, 63, 116] [103, 111, 116] == true
#guard globMatch [103, 46, 116] [103, 120, 116] == false
#guard globMatchIgnoreCaseModel [71, 73, 84, 32, 42] [103, 105, 116, 32, 115] == true
#guard versionValidationModel [[49], [50]] [] == true
#guard versionValidationModel [[49]] [] == false
#guard versionValidationModel [[49], [50], [51], [52], [53]] [] == false
#guard versionValidationModel [[49], []] [] == false
#guard sdkToolNameCodesOk [97, 98, 95, 49] == true
#guard sdkToolNameCodesOk [65, 98] == false
#guard sdkToolNameCodesOk [97, 45, 98] == false
#guard sdkRegisterToolModel ["a"] "b" true == some ["a", "b"]
#guard sdkRegisterToolModel ["a"] "a" true == none
#guard pluginHandleDecisionModel true false false false false false false false == .initializeResult
#guard pluginHandleDecisionModel false true false false false false false false == .stop
#guard pluginHandleDecisionModel false false false true false false false false == .unknownMethodError
#guard pluginHandleDecisionModel false false true true false false false false == .unknownToolError
#guard pluginHandleDecisionModel false false true true true false false false == .invalidArgsError
#guard pluginHandleDecisionModel false false true true true true true true == .toolResult
#guard registryRegisterModel ["a"] "a" true == none
#guard registryUnregisterModel ["a", "b"] "a" == ["b"]
#guard pluginHookValidModel "pre_agent_run" == true
#guard breakerStepModel 2 true == (0, true)
#guard breakerStepModel 0 false == (0, false)
#guard pluginTimeoutMillisModel false 100 == 5000
#guard pluginTimeoutMillisModel true 1 == 10
#guard loaderActionModel false false true == .skipNoEntry
#guard loaderActionModel false true false == .rejectNameMismatch
#guard loaderActionModel false true true == .register

end MachinaVerification.PluginLifecycle
