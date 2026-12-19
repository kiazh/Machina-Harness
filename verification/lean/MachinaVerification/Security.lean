import MachinaVerification.Basic

/-!
# Security validation kernels

Pure models of:
- `security/providers.py`: provider-name grammar (lowercase start, lowercase
  letters/digits/dashes, max 32 chars), reserved-name rejection, loopback host
  classification, base-URL authorization rules, selected constants.
- `security/env_file.py`: env-key grammar (uppercase start, uppercase/digits/
  underscores, 2..64 chars), byte/line limits.
- `security/fetch.py`: Host authority formatting (IPv6 brackets/default-port
  elision), control-character rejection predicate, IP public-address policy,
  response/header limits.
- `security/store_fence.py`: lock timeout and file/directory modes.

Filesystem/symlink/TOCTOU mechanics, actual URL parsing library, DNS/socket/TLS,
keyring/subprocess/network clients, and file IO are unmodeled; conformance
fixtures + repository tests cover them.
-/

namespace MachinaVerification.Security

-- ─── Provider name / URL policy (`security/providers.py`) ───────────────────

def isLowerAscii (n : Nat) : Bool := 97 ≤ n && n ≤ 122
def isUpperAscii (n : Nat) : Bool := 65 ≤ n && n ≤ 90
def isDigitAscii (n : Nat) : Bool := 48 ≤ n && n ≤ 57

def providerRestOk : List Nat → Bool
  | [] => true
  | n :: ns => (isLowerAscii n || isDigitAscii n || n == 45) && providerRestOk ns

def providerNameOkCodes : List Nat → Bool
  | [] => false
  | n :: ns => isLowerAscii n && ns.length ≤ 31 && providerRestOk ns

theorem providerRestOk_mem (ns : List Nat) (h : providerRestOk ns = true) :
    ∀ n ∈ ns, isLowerAscii n = true ∨ isDigitAscii n = true ∨ n = 45 := by
  induction ns with
  | nil => intro n hn; simp at hn
  | cons x xs ih =>
      simp only [providerRestOk, Bool.and_eq_true_iff, Bool.or_eq_true, beq_iff_eq] at h
      intro n hn
      simp only [List.mem_cons] at hn
      rcases hn with rfl | hmem
      · rcases h.1 with h12 | h3
        · rcases h12 with h1 | h2
          · exact Or.inl h1
          · exact Or.inr (Or.inl h2)
        · exact Or.inr (Or.inr h3)
      · exact ih h.2 n hmem

theorem providerNameOkCodes_props (codes : List Nat) (h : providerNameOkCodes codes = true) :
    ∃ first rest, codes = first :: rest ∧ isLowerAscii first = true ∧
      rest.length ≤ 31 ∧ providerRestOk rest = true := by
  cases codes with
  | nil => simp [providerNameOkCodes] at h
  | cons first rest =>
      simp only [providerNameOkCodes, Bool.and_eq_true_iff, decide_eq_true_eq] at h
      exact ⟨first, rest, rfl, h.1.1, h.1.2, h.2⟩

def reservedProviderNames : List String :=
  ["openrouter", "openai", "anthropic", "google", "mistral", "groq", "together",
   "deepseek", "xai", "opencode", "opencode-go", "kimi", "kiro", "hermes",
   "chatgpt", "copilot", "grok", "custom", "ollama"]

def validateNameModel (name : String) : Option String :=
  let codes := name.toList.map Char.toNat
  if !providerNameOkCodes codes then none
  else if reservedProviderNames.contains name then none
  else some name

theorem validateNameModel_reserved (name : String)
    (h : reservedProviderNames.contains name = true) : validateNameModel name = none := by
  unfold validateNameModel
  dsimp only
  by_cases hok : providerNameOkCodes (name.toList.map Char.toNat) = true
  · have hcond : (!providerNameOkCodes (name.toList.map Char.toNat)) = false := by simp [hok]
    rw [ite_eq_right (by simp [hcond] : ¬ ((!providerNameOkCodes (name.toList.map Char.toNat)) = true))]
    rw [ite_eq_left h]
  · have hcond : (!providerNameOkCodes (name.toList.map Char.toNat)) = true := by simp [hok]
    rw [ite_eq_left hcond]

theorem validateNameModel_ok (name : String) (h : validateNameModel name = some name) :
    providerNameOkCodes (name.toList.map Char.toNat) = true ∧
      reservedProviderNames.contains name = false := by
  unfold validateNameModel at h
  dsimp only at h
  by_cases hok : providerNameOkCodes (name.toList.map Char.toNat) = true
  · have hcond : (!providerNameOkCodes (name.toList.map Char.toNat)) = false := by simp [hok]
    rw [ite_eq_right (by simp [hcond] : ¬ ((!providerNameOkCodes (name.toList.map Char.toNat)) = true))] at h
    by_cases hres : reservedProviderNames.contains name = true
    · rw [ite_eq_left hres] at h; simp at h
    · have hresF : reservedProviderNames.contains name = false :=
        boolFalse_of_not_true hres
      exact ⟨hok, hresF⟩
  · have hcond : (!providerNameOkCodes (name.toList.map Char.toNat)) = true := by simp [hok]
    rw [ite_eq_left hcond] at h; simp at h

def isLoopbackHostModel (host : String) : Bool :=
  host == "127.0.0.1" || host == "localhost" || host == "::1"

theorem isLoopbackHostModel_values :
    isLoopbackHostModel "127.0.0.1" = true ∧
      isLoopbackHostModel "localhost" = true ∧
      isLoopbackHostModel "::1" = true ∧
      isLoopbackHostModel "0.0.0.0" = false ∧
      isLoopbackHostModel "example.com" = false := by decide

structure ParsedBaseUrl where
  scheme : String := ""
  host : String := ""
  rawLen : Nat := 0
  hasCredentials : Bool := false
  hasQuery : Bool := false
  hasFragment : Bool := false
  deriving DecidableEq, Repr

def baseUrlAllowedModel (allowPlaintext : Bool) (u : ParsedBaseUrl) : Bool :=
  u.rawLen > 0 && u.rawLen ≤ 500 &&
    (u.scheme == "http" || u.scheme == "https") && u.host != "" &&
    !u.hasCredentials && !u.hasQuery && !u.hasFragment &&
    (u.scheme != "http" || isLoopbackHostModel u.host || allowPlaintext)

theorem baseUrlAllowedModel_props (allowPlaintext : Bool) (u : ParsedBaseUrl)
    (h : baseUrlAllowedModel allowPlaintext u = true) :
    1 ≤ u.rawLen ∧ u.rawLen ≤ 500 ∧ u.hasCredentials = false ∧
      u.hasQuery = false ∧ u.hasFragment = false ∧ u.host ≠ "" ∧
      (u.scheme = "http" → isLoopbackHostModel u.host = true ∨ allowPlaintext = true) := by
  unfold baseUrlAllowedModel at h
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq, Bool.not_eq_true',
    bne_iff_ne, Bool.or_eq_true, beq_iff_eq] at h
  obtain ⟨⟨⟨⟨⟨⟨⟨hlenPos, hlenMax⟩, hscheme⟩, hhost⟩, hcred⟩, hquery⟩, hfrag⟩, hhttp⟩ := h
  refine ⟨by omega, hlenMax, hcred, hquery, hfrag, hhost, ?_⟩
  intro hsch
  have hschemeHttp : u.scheme = "http" := hsch
  rw [hschemeHttp] at hhttp
  simp only [ne_eq, not_true_eq_false] at hhttp
  simpa using hhttp

-- ─── Env key grammar / limits (`security/env_file.py`) ──────────────────────

def envKeyRestOk : List Nat → Bool
  | [] => true
  | n :: ns => (isUpperAscii n || isDigitAscii n || n == 95) && envKeyRestOk ns

def envKeyCodesOk : List Nat → Bool
  | [] => false
  | n :: ns => isUpperAscii n && 2 ≤ ns.length + 1 && ns.length + 1 ≤ 64 &&
      envKeyRestOk ns

theorem envKeyCodesOk_bounds (codes : List Nat) (h : envKeyCodesOk codes = true) :
    2 ≤ codes.length ∧ codes.length ≤ 64 := by
  cases codes with
  | nil => simp [envKeyCodesOk] at h
  | cons n ns =>
      simp only [envKeyCodesOk, Bool.and_eq_true_iff, decide_eq_true_eq] at h
      have h1 := h.1.1
      simp only [List.length_cons]
      omega

theorem envKeyCodesOk_first_upper (n : Nat) (ns : List Nat)
    (h : envKeyCodesOk (n :: ns) = true) : isUpperAscii n = true := by
  simp only [envKeyCodesOk, Bool.and_eq_true_iff] at h
  exact h.1.1.1

theorem envKeyCodesOk_rejects_lower (n : Nat) (ns : List Nat)
    (h : isUpperAscii n = false) : envKeyCodesOk (n :: ns) = false := by
  simp [envKeyCodesOk, h]

def ENV_MAX_BYTES : Nat := 256 * 1024
def LINE_MAX_BYTES : Nat := 4096

theorem env_file_limits : ENV_MAX_BYTES = 262144 ∧ LINE_MAX_BYTES = 4096 := by decide

def envFileSizeOkModel (bytes : Nat) : Bool := bytes ≤ ENV_MAX_BYTES
def envValueLineOkModel (bytes : Nat) : Bool := bytes ≤ LINE_MAX_BYTES

theorem envFileSizeOkModel_props (bytes : Nat) (h : envFileSizeOkModel bytes = true) :
    bytes ≤ 262144 := by
  unfold envFileSizeOkModel ENV_MAX_BYTES at h
  simpa using h

theorem envValueLineOkModel_props (bytes : Nat) (h : envValueLineOkModel bytes = true) :
    bytes ≤ 4096 := by
  unfold envValueLineOkModel LINE_MAX_BYTES at h
  simpa using h

-- ─── Fetch authority / control chars / IP policy (`security/fetch.py`) ──────

def MAX_BYTES : Nat := 200000
def MAX_REDIRECTS : Nat := 3
def CONNECT_TIMEOUT : Nat := 10
def MAX_HEADER_BYTES : Nat := 32768
def MAX_HEADER_COUNT : Nat := 100
def MAX_LINE_BYTES : Nat := 8192

theorem fetch_constants :
    MAX_BYTES = 200000 ∧ MAX_REDIRECTS = 3 ∧ CONNECT_TIMEOUT = 10 ∧
      MAX_HEADER_BYTES = 32768 ∧ MAX_HEADER_COUNT = 100 ∧ MAX_LINE_BYTES = 8192 := by decide

def hostHasColon (hostname : String) : Bool :=
  hostname.toList.any (fun c => c == ':')

def hostAuthorityModel (hostname scheme : String) (explicitPort : Option Nat) : String :=
  let host := if hostHasColon hostname then "[" ++ hostname ++ "]" else hostname
  let defaultPort := if scheme == "https" then 443 else 80
  match explicitPort with
  | none => host
  | some port => if port == defaultPort then host else host ++ ":" ++ toString port

theorem hostAuthority_ipv6_no_port :
    hostAuthorityModel "::1" "https" none = "[::1]" := rfl
theorem hostAuthority_default_https_elided :
    hostAuthorityModel "example.com" "https" (some 443) = "example.com" := rfl
theorem hostAuthority_default_http_elided :
    hostAuthorityModel "example.com" "http" (some 80) = "example.com" := rfl
theorem hostAuthority_nondefault_port :
    hostAuthorityModel "example.com" "https" (some 8443) = "example.com:8443" := rfl

def urlControlCodesValidModel (codes : List Nat) : Bool :=
  codes.all (fun c => 32 ≤ c && c != 127)

theorem urlControlCodesValidModel_props (codes : List Nat)
    (h : urlControlCodesValidModel codes = true) (c : Nat) (hc : c ∈ codes) :
    32 ≤ c ∧ c ≠ 127 := by
  unfold urlControlCodesValidModel at h
  have hf := (List.all_eq_true.mp h) c hc
  simp only [Bool.and_eq_true_iff, decide_eq_true_eq, bne_iff_ne] at hf
  exact hf

theorem urlControlCodesValidModel_rejects_control (codes : List Nat) (c : Nat)
    (hc : c ∈ codes) (h : c < 32 ∨ c = 127) : urlControlCodesValidModel codes = false := by
  unfold urlControlCodesValidModel
  cases hb : codes.all (fun x => decide (32 ≤ x) && x != 127) with
  | false => rfl
  | true =>
      have hp := (List.all_eq_true.mp hb) c hc
      rcases h with hlt | heq
      · have hdec : decide (32 ≤ c) = false := by simp; omega
        simp [hdec] at hp
      · subst heq
        simp at hp

def ipAddrAllowedModel (isMulticast isGlobal : Bool) : Bool :=
  !isMulticast && isGlobal

theorem ipAddrAllowedModel_iff (isMulticast isGlobal : Bool) :
    ipAddrAllowedModel isMulticast isGlobal = true ↔
      isMulticast = false ∧ isGlobal = true := by
  unfold ipAddrAllowedModel
  simp

theorem ipAddrAllowedModel_rejects_multicast :
    ipAddrAllowedModel true true = false := rfl
theorem ipAddrAllowedModel_rejects_private :
    ipAddrAllowedModel false false = false := rfl
theorem ipAddrAllowedModel_accepts_global :
    ipAddrAllowedModel false true = true := rfl

-- ─── Store fence constants (`security/store_fence.py`) ──────────────────────

def STORE_LOCK_TIMEOUT_SECONDS : Nat := 45
def MODE_FILE_0600 : Nat := 384
def MODE_DIR_0700 : Nat := 448

theorem store_fence_constants :
    STORE_LOCK_TIMEOUT_SECONDS = 45 ∧ MODE_FILE_0600 = 384 ∧ MODE_DIR_0700 = 448 := by decide

-- ─── Executable checks ──────────────────────────────────────────────────────

#guard providerNameOkCodes [97, 98, 45, 49] == true
#guard providerNameOkCodes [65, 98] == false
#guard providerNameOkCodes [97] == true
#guard providerNameOkCodes [] == false
#guard (providerRestOk (List.replicate 32 97)) == true
#guard providerNameOkCodes (97 :: List.replicate 32 97) == false
#guard isLowerAscii 97 == true
#guard isLowerAscii 65 == false
#guard isDigitAscii 48 == true
#guard isUpperAscii 65 == true
#guard isUpperAscii 97 == false
#guard validateNameModel "openai" == none
#guard validateNameModel "my-provider" == some "my-provider"
#guard validateNameModel "Bad" == none
#guard isLoopbackHostModel "127.0.0.1" == true
#guard isLoopbackHostModel "0.0.0.0" == false
#guard baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 20 } == true
#guard baseUrlAllowedModel false { scheme := "http", host := "example.com", rawLen := 20 } == false
#guard baseUrlAllowedModel false { scheme := "http", host := "127.0.0.1", rawLen := 20 } == true
#guard baseUrlAllowedModel true { scheme := "http", host := "example.com", rawLen := 20 } == true
#guard baseUrlAllowedModel false { scheme := "https", host := "example.com", rawLen := 20, hasQuery := true } == false
#guard envKeyCodesOk [79, 80, 69, 78, 65, 73] == true
#guard envKeyCodesOk [79] == false
#guard envKeyCodesOk [111, 112] == false
#guard envKeyCodesOk (List.replicate 64 65) == true
#guard envKeyCodesOk (List.replicate 65 65) == false
#guard envFileSizeOkModel 262144 == true
#guard envFileSizeOkModel 262145 == false
#guard hostAuthorityModel "::1" "https" none == "[::1]"
#guard hostAuthorityModel "example.com" "https" (some 443) == "example.com"
#guard hostAuthorityModel "example.com" "https" (some 8443) == "example.com:8443"
#guard urlControlCodesValidModel [65, 66] == true
#guard urlControlCodesValidModel [65, 10] == false
#guard urlControlCodesValidModel [65, 127] == false
#guard ipAddrAllowedModel false true == true
#guard ipAddrAllowedModel true true == false
#guard STORE_LOCK_TIMEOUT_SECONDS == 45

end MachinaVerification.Security
