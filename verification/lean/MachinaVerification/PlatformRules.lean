import MachinaVerification.Basic

/-!
# Platform policy-rule and plugin-manifest kernels

Pure models of:
- `machina/platform/rules.py`: ordered last-match-wins rule selection and
  strictest-effect (allow < ask < deny) aggregation.
- `machina/platform/plugins.py` + `plugin_host.py`: plugin id/version/
  entrypoint/description/capability/apiVersion validation bounds and host
  discovery limits.

Wildcard regex compilation, mappings/JSON parsing, filesystem discovery,
symlink checks, and plugin process execution are unmodeled; conformance
fixtures + repository tests cover them.
-/

namespace MachinaVerification.PlatformRules

inductive Effect where
  | allow
  | ask
  | deny
  deriving DecidableEq, Repr

def effectRank : Effect → Nat
  | .allow => 0
  | .ask => 1
  | .deny => 2

theorem effectRank_le_two (e : Effect) : effectRank e ≤ 2 := by cases e <;> decide
theorem deny_strictest (e : Effect) : effectRank e ≤ effectRank .deny := by cases e <;> decide
theorem allow_least (e : Effect) : effectRank .allow ≤ effectRank e := by cases e <;> decide

structure Rule where
  action : String := ""
  resource : String := ""
  effect : Effect := .ask
  deriving DecidableEq, Repr

/-- One rule with its precomputed wildcard-match flag (adapter supplies the
regex result). -/
structure RuleMatch where
  rule : Rule := {}
  matched : Bool := false
  deriving DecidableEq, Repr

def chooseLastModel (pairs : List RuleMatch) : Option Rule :=
  pairs.foldl (fun acc p => if p.matched then some p.rule else acc) none

theorem chooseLastModel_nil : chooseLastModel [] = none := rfl
theorem chooseLastModel_ignores_false (pairs : List RuleMatch) :
    chooseLastModel (pairs ++ [{ rule := {}, matched := false }]) = chooseLastModel pairs := by
  unfold chooseLastModel
  simp only [List.foldl_append, List.foldl_cons, List.foldl_nil]
  have h : (fun acc (p : RuleMatch) => if p.matched then some p.rule else acc) =
      (fun acc (p : RuleMatch) => if p.matched then some p.rule else acc) := rfl
  simp

def worstEffectModel (effects : List Effect) : Option Effect :=
  effects.foldl (fun acc e =>
    match acc with
    | none => some e
    | some cur => if effectRank e > effectRank cur then some e else some cur) none

theorem worstEffectModel_nil : worstEffectModel [] = none := rfl

def allowsModel (effects : List Effect) : Bool :=
  match worstEffectModel effects with
  | some .allow => true
  | _ => false

theorem allowsModel_iff (effects : List Effect) :
    allowsModel effects = true ↔ worstEffectModel effects = some .allow := by
  unfold allowsModel
  cases worstEffectModel effects with
  | none => simp
  | some e => cases e <;> simp

-- ─── Plugin manifest validation (`platform/plugins.py`) ─────────────────────

def lowerOrDigit (n : Nat) : Bool := (97 ≤ n && n ≤ 122) || (48 ≤ n && n ≤ 57)
def idStartOk (n : Nat) : Bool := lowerOrDigit n
def idRestCharOk (n : Nat) : Bool :=
  lowerOrDigit n || n == 46 || n == 95 || n == 45

def idRestOk : List Nat → Bool
  | [] => true
  | n :: ns => idRestCharOk n && idRestOk ns

def pluginIdOkCodes : List Nat → Bool
  | [] => false
  | n :: rest => idStartOk n && 1 ≤ rest.length && rest.length ≤ 79 && idRestOk rest

theorem pluginIdOkCodes_props (codes : List Nat) (h : pluginIdOkCodes codes = true) :
    ∃ first rest, codes = first :: rest ∧ lowerOrDigit first = true ∧
      1 ≤ rest.length ∧ rest.length ≤ 79 ∧ idRestOk rest = true := by
  cases codes with
  | nil => simp [pluginIdOkCodes] at h
  | cons first rest =>
      simp only [pluginIdOkCodes, Bool.and_eq_true_iff, decide_eq_true_eq] at h
      exact ⟨first, rest, rfl, h.1.1.1, h.1.1.2, h.1.2, h.2⟩

theorem pluginIdRejectsUpper (n : Nat) (ns : List Nat) (h : lowerOrDigit n = false) :
    pluginIdOkCodes (n :: ns) = false := by simp [pluginIdOkCodes, idStartOk, h]

def entryPartSafeModel (part : String) : Bool :=
  part != "" && part != "." && part != ".."

def entrypointSafeModel (isAbsolute : Bool) (parts : List String) : Bool :=
  !isAbsolute && parts.all entryPartSafeModel

theorem entrypointSafeModel_props (isAbsolute : Bool) (parts : List String)
    (h : entrypointSafeModel isAbsolute parts = true) :
    isAbsolute = false ∧ ∀ p ∈ parts, p ≠ "" ∧ p ≠ "." ∧ p ≠ ".." := by
  unfold entrypointSafeModel entryPartSafeModel at h
  simp only [Bool.and_eq_true_iff, Bool.not_eq_true', List.all_eq_true] at h
  refine ⟨h.1, ?_⟩
  intro p hp
  have hp' := h.2 p hp
  simp only [bne_iff_ne] at hp'
  exact ⟨hp'.1.1, hp'.1.2, hp'.2⟩

def pluginCapabilities : List String :=
  ["agents", "commands", "filesystem", "hooks", "network", "providers", "storage", "tools", "ui"]

def capabilityValidModel (cap : String) : Bool := pluginCapabilities.contains cap

def PLUGIN_API_VERSION : String := "1"

def manifestValidModel (idCodes : List Nat) (versionVersionOk apiVersion : String)
    (isAbsolute : Bool) (entryParts : List String) (descriptionLen : Nat)
    (caps : List String) : Bool :=
  pluginIdOkCodes idCodes && versionVersionOk == "ok" && apiVersion == PLUGIN_API_VERSION &&
    entrypointSafeModel isAbsolute entryParts && descriptionLen ≤ 500 &&
    caps.all capabilityValidModel

theorem manifestValidModel_props (idCodes : List Nat) (versionOk apiVersion : String)
    (isAbsolute : Bool) (entryParts : List String) (descriptionLen : Nat) (caps : List String)
    (h : manifestValidModel idCodes versionOk apiVersion isAbsolute entryParts
      descriptionLen caps = true) :
    pluginIdOkCodes idCodes = true ∧ apiVersion = "1" ∧ isAbsolute = false ∧
      descriptionLen ≤ 500 ∧ ∀ c ∈ caps, capabilityValidModel c = true := by
  unfold manifestValidModel at h
  simp only [Bool.and_eq_true_iff, beq_iff_eq, decide_eq_true_eq, List.all_eq_true] at h
  obtain ⟨⟨⟨⟨⟨hid, hver⟩, hapi⟩, hentry⟩, hdesc⟩, hcaps⟩ := h
  exact ⟨hid, hapi, (entrypointSafeModel_props isAbsolute entryParts hentry).1,
    hdesc, hcaps⟩

def MAX_PLUGINS : Nat := 128
def MAX_MANIFEST_BYTES : Nat := 65536

theorem plugin_host_constants : MAX_PLUGINS = 128 ∧ MAX_MANIFEST_BYTES = 65536 := by decide

def manifestSizeOkModel (bytes : Nat) : Bool := bytes ≤ MAX_MANIFEST_BYTES

theorem manifestSizeOkModel_props (bytes : Nat) (h : manifestSizeOkModel bytes = true) :
    bytes ≤ 65536 := by
  unfold manifestSizeOkModel MAX_MANIFEST_BYTES at h
  simpa using h

#guard effectRank .deny == 2
#guard worstEffectModel [.allow, .ask] == some .ask
#guard worstEffectModel [.ask, .deny, .allow] == some .deny
#guard allowsModel [.allow, .allow] == true
#guard allowsModel [.allow, .ask] == false
#guard pluginIdOkCodes [97, 98, 46, 95, 45] == true
#guard pluginIdOkCodes [65, 98] == false
#guard pluginIdOkCodes [97] == false
#guard entrypointSafeModel false ["pkg", "mod.py"] == true
#guard entrypointSafeModel false ["..", "x"] == false
#guard entrypointSafeModel true ["x"] == false
#guard capabilityValidModel "tools" == true
#guard capabilityValidModel "bogus" == false
#guard manifestSizeOkModel 65536 == true
#guard manifestSizeOkModel 65537 == false

end MachinaVerification.PlatformRules
