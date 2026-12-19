import MachinaVerification.Basic

/-!
# Provider alias, reasoning-effort, and pricing kernels

Pure models of:
- `core/provider/aliases.py`: canonical provider alias resolution.
- `core/provider/reasoning.py`: supported effort vocabularies per provider,
  unset aliases, and normalization outcomes.
- `core/pricing.py`: override provenance defaults, selective token-cost
  summation (missing rate for a used category -> unknown; zero total -> unknown),
  and price table constants.

HTTP transports, JSON parsing/overrides loading, catalog/network fetches,
floating-point division/rounding, and live pricing sources are unmodeled;
conformance fixtures + repository tests cover them.
-/

namespace MachinaVerification.Providers

-- ─── Provider aliases ───────────────────────────────────────────────────────

def canonicalProviderModel (normalized : String) : String :=
  if normalized == "hermes-proxy" then "hermes" else normalized

theorem canonicalProviderModel_alias :
    canonicalProviderModel "hermes-proxy" = "hermes" := rfl

theorem canonicalProviderModel_id (s : String) (h : s ≠ "hermes-proxy") :
    canonicalProviderModel s = s := by
  unfold canonicalProviderModel
  have hb : (s == "hermes-proxy") = false := by simp [h]
  simp [hb]

def PROVIDER_ALIASES_length : Nat := 1

theorem provider_alias_table : canonicalProviderModel "hermes-proxy" = "hermes" := rfl

-- ─── Reasoning-effort normalization ─────────────────────────────────────────

def reasoningUnsetEfforts : List String := ["", "none", "off", "default", "auto"]

def supportedEffortsModel (provider : String) : List String :=
  if provider == "kiro" then []
  else if provider == "opencode-go" then
    ["minimal", "low", "medium", "high", "xhigh", "max"]
  else if provider == "kimi" then ["low", "high", "max"]
  else ["low", "medium", "high"]

def normalizeReasoningEffortModel (value : Option String) (provider : String) :
    Option String :=
  match value with
  | none => some ""
  | some v =>
      if reasoningUnsetEfforts.contains v then some ""
      else if (supportedEffortsModel provider).contains v then some v
      else none

theorem normalizeReasoningEffort_none (provider : String) :
    normalizeReasoningEffortModel none provider = some "" := rfl

theorem normalizeReasoningEffort_unset (v provider : String)
    (h : reasoningUnsetEfforts.contains v = true) :
    normalizeReasoningEffortModel (some v) provider = some "" := by
  have hm := List.contains_iff_mem.mp h
  unfold normalizeReasoningEffortModel
  simp [hm]

theorem normalizeReasoningEffort_valid (v provider : String)
    (hnot : reasoningUnsetEfforts.contains v = false)
    (h : (supportedEffortsModel provider).contains v = true) :
    normalizeReasoningEffortModel (some v) provider = some v := by
  have hmNot : v ∉ reasoningUnsetEfforts := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hnot] at hc; simp at hc
  have hm := List.contains_iff_mem.mp h
  unfold normalizeReasoningEffortModel
  simp [hmNot, hm]

theorem normalizeReasoningEffort_invalid (v provider : String)
    (hnot : reasoningUnsetEfforts.contains v = false)
    (hbad : (supportedEffortsModel provider).contains v = false) :
    normalizeReasoningEffortModel (some v) provider = none := by
  have hm1 : v ∉ reasoningUnsetEfforts := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hnot] at hc; simp at hc
  have hm2 : v ∉ supportedEffortsModel provider := by
    intro hm; have hc := List.contains_iff_mem.mpr hm; rw [hbad] at hc; simp at hc
  unfold normalizeReasoningEffortModel
  simp [hm1, hm2]

theorem kiro_no_supported_adv_effort (v : String)
    (hnot : reasoningUnsetEfforts.contains v = false) :
    normalizeReasoningEffortModel (some v) "kiro" = none := by
  apply normalizeReasoningEffort_invalid
  · exact hnot
  · simp [supportedEffortsModel]

theorem effort_vocab_values :
    supportedEffortsModel "kimi" = ["low", "high", "max"] ∧
      supportedEffortsModel "opencode-go" = ["minimal", "low", "medium", "high", "xhigh", "max"] ∧
      supportedEffortsModel "openai" = ["low", "medium", "high"] := by decide

-- ─── Pricing model ──────────────────────────────────────────────────────────

def PRICE_TABLE_VERSION : String := "2026-11-27"

def sumCostsModel : List (Nat × Option Nat) → Option Nat
  | [] => some 0
  | (tokens, rate) :: rest =>
      if tokens = 0 then sumCostsModel rest
      else
        match rate, sumCostsModel rest with
        | none, _ => none
        | some _, none => none
        | some r, some acc => some (tokens * r + acc)

def estimateCostUnitsModel (inputRate outputRate cacheReadRate cacheWriteRate : Option Nat)
    (uncachedInput cacheRead cacheWrite output : Nat) : Option Nat :=
  let total := uncachedInput + cacheRead + cacheWrite + output
  if total = 0 then none
  else sumCostsModel [(uncachedInput, inputRate), (cacheRead, cacheReadRate),
    (cacheWrite, cacheWriteRate), (output, outputRate)]

theorem sumCostsModel_empty : sumCostsModel [] = some 0 := rfl

theorem sumCostsModel_skips_zero : sumCostsModel [(0, none)] = some 0 := rfl

theorem sumCostsModel_none_missing_rate :
    sumCostsModel [(3, none)] = none := rfl

theorem sumCostsModel_known :
    sumCostsModel [(2, some 3), (0, none), (1, some 5)] = some 11 := rfl

theorem estimateCostUnitsModel_zero_total :
    estimateCostUnitsModel (some 1) (some 1) (some 1) (some 1) 0 0 0 0 = none := rfl

theorem estimateCostUnitsModel_unknown_used_category :
    estimateCostUnitsModel (some 1) (some 1) none (some 1) 0 5 0 0 = none := rfl

theorem estimateCostUnitsModel_zero_category_skips_missing_rate :
    estimateCostUnitsModel (some 2) (some 3) (some 4) none 4 0 0 0 = some 8 := rfl

theorem estimateCostUnitsModel_computes_sum :
    estimateCostUnitsModel (some 2) (some 3) (some 4) (some 5) 4 2 1 3 =
      some (4 * 2 + 2 * 4 + 1 * 5 + 3 * 3) := by decide

def overrideProvenanceModel (verified source : Option String) : String × String :=
  (verified.getD "unverified", source.getD "override")

theorem overrideProvenance_defaults :
    overrideProvenanceModel none none = ("unverified", "override") := rfl

theorem overrideProvenance_preserves :
    overrideProvenanceModel (some "2026-01-01") (some "source") =
      ("2026-01-01", "source") := rfl

def entryRatesPresentModel (inputRate outputRate : Option Nat) : Bool :=
  inputRate.isSome || outputRate.isSome

theorem entryRatesPresent_none_both (a b : Option Nat)
    (h : entryRatesPresentModel a b = false) :
    a = none ∧ b = none := by
  unfold entryRatesPresentModel at h
  cases a with
  | none =>
      cases b with
      | none => exact ⟨rfl, rfl⟩
      | some _ => simp at h
  | some _ => simp at h

#guard canonicalProviderModel "hermes-proxy" == "hermes"
#guard canonicalProviderModel "openai" == "openai"
#guard normalizeReasoningEffortModel none "openai" == some ""
#guard normalizeReasoningEffortModel (some "off") "openai" == some ""
#guard normalizeReasoningEffortModel (some "medium") "openai" == some "medium"
#guard normalizeReasoningEffortModel (some "medium") "kimi" == none
#guard normalizeReasoningEffortModel (some "xhigh") "opencode-go" == some "xhigh"
#guard normalizeReasoningEffortModel (some "low") "kiro" == none
#guard estimateCostUnitsModel (some 1) (some 1) none none 0 0 0 0 == none
#guard estimateCostUnitsModel (some 1) (some 1) none none 2 0 0 0 == some 2
#guard sumCostsModel [(2, some 3), (0, none)] == some 6
#guard overrideProvenanceModel none none == ("unverified", "override")
#guard entryRatesPresentModel none none == false

end MachinaVerification.Providers
