import MachinaVerification.Basic

/-!
# MCP client/connector deterministic validation kernels

Pure models of:
- `connectors/models.py`: connector id/env/tool/header-name grammars,
  disallowed transport headers, literal-loopback predicate, config bounds,
  and catalog/schema limits.
- `connectors/oauth_models.py`: callback-path safety checks, OAuth client
  mode/auth-method vocabularies, and OAuth resource bounds.

Network/stdio transports, MCP SDK calls, OAuth browser/callback servers,
token exchange/refresh, credential encryption/keychain, URL/DNS resolution,
remote schema validation, and config persistence are unmodeled; conformance
fixtures + repository tests cover them.
-/

namespace MachinaVerification.Connectors

def lowerAlphaCode (n : Nat) : Bool := 97 ≤ n && n ≤ 122
def upperAlphaCode (n : Nat) : Bool := 65 ≤ n && n ≤ 90
def digitCode (n : Nat) : Bool := 48 ≤ n && n ≤ 57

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

-- ─── Connector id grammar (`[a-z0-9][a-z0-9\-_]{0,63}`) ────────────────────

def connectorStartOk (n : Nat) : Bool := lowerAlphaCode n || digitCode n
def connectorRestOk (n : Nat) : Bool :=
  connectorStartOk n || n == 45 || n == 95

def connectorIdCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      connectorStartOk first && decide (rest.length ≤ 63) &&
        allCodes connectorRestOk rest

theorem connectorIdCodesOk_props (codes : List Nat)
    (h : connectorIdCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ connectorStartOk first = true ∧
      rest.length ≤ 63 ∧ ∀ x ∈ rest, connectorRestOk x = true := by
  cases codes with
  | nil => simp [connectorIdCodesOk] at h
  | cons first rest =>
      simp only [connectorIdCodesOk, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨hstart, hlen⟩, hrest⟩ := h
      exact ⟨first, rest, rfl, hstart, hlen, allCodes_mem _ _ hrest⟩

theorem connectorIdCodesOk_rejects_upper (rest : List Nat) :
    connectorIdCodesOk (65 :: rest) = false := by
  unfold connectorIdCodesOk connectorStartOk lowerAlphaCode digitCode
  simp

theorem connectorIdCodesOk_rejects_oversize (first : Nat) (rest : List Nat)
    (hlen : rest.length > 63) : connectorIdCodesOk (first :: rest) = false := by
  unfold connectorIdCodesOk
  have hdec : decide (rest.length ≤ 63) = false := by simp; omega
  simp [hdec]

-- ─── Env-name grammar (`[A-Z_][A-Z0-9_]*`) ──────────────────────────────────

def envNameStartOk (n : Nat) : Bool := upperAlphaCode n || n == 95
def envNameRestOk (n : Nat) : Bool :=
  upperAlphaCode n || digitCode n || n == 95

def envNameCodesOk : List Nat → Bool
  | [] => false
  | first :: rest => envNameStartOk first && allCodes envNameRestOk rest

theorem envNameCodesOk_props (codes : List Nat)
    (h : envNameCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ envNameStartOk first = true ∧
      ∀ x ∈ rest, envNameRestOk x = true := by
  cases codes with
  | nil => simp [envNameCodesOk] at h
  | cons first rest =>
      simp only [envNameCodesOk, Bool.and_eq_true] at h
      exact ⟨first, rest, rfl, h.1, allCodes_mem _ _ h.2⟩

theorem envNameCodesOk_rejects_lower (rest : List Nat) :
    envNameCodesOk (97 :: rest) = false := by
  unfold envNameCodesOk envNameStartOk upperAlphaCode
  simp

theorem envNameCodesOk_accepts_underscore (rest : List Nat)
    (h : allCodes envNameRestOk rest = true) :
    envNameCodesOk (95 :: rest) = true := by
  simp [envNameCodesOk, envNameStartOk, h]

-- ─── Tool-name grammar (`[A-Za-z0-9][A-Za-z0-9._\-]{0,127}`) ─────────────────

def toolNameStartOk (n : Nat) : Bool :=
  upperAlphaCode n || lowerAlphaCode n || digitCode n
def toolNameRestOk (n : Nat) : Bool :=
  toolNameStartOk n || n == 46 || n == 95 || n == 45

def toolNameCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      toolNameStartOk first && decide (rest.length ≤ 127) &&
        allCodes toolNameRestOk rest

theorem toolNameCodesOk_props (codes : List Nat)
    (h : toolNameCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ toolNameStartOk first = true ∧
      rest.length ≤ 127 ∧ ∀ x ∈ rest, toolNameRestOk x = true := by
  cases codes with
  | nil => simp [toolNameCodesOk] at h
  | cons first rest =>
      simp only [toolNameCodesOk, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨hstart, hlen⟩, hrest⟩ := h
      exact ⟨first, rest, rfl, hstart, hlen, allCodes_mem _ _ hrest⟩

theorem toolNameCodesOk_rejects_punct (rest : List Nat) :
    toolNameCodesOk (45 :: rest) = false := by
  unfold toolNameCodesOk toolNameStartOk upperAlphaCode lowerAlphaCode digitCode
  simp

-- ─── Header-name grammar (`[A-Za-z0-9][A-Za-z0-9-]{0,63}`) ──────────────────

def headerStartOk (n : Nat) : Bool :=
  upperAlphaCode n || lowerAlphaCode n || digitCode n
def headerRestOk (n : Nat) : Bool := headerStartOk n || n == 45

def headerNameCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      headerStartOk first && decide (rest.length ≤ 63) &&
        allCodes headerRestOk rest

theorem headerNameCodesOk_props (codes : List Nat)
    (h : headerNameCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ headerStartOk first = true ∧
      rest.length ≤ 63 ∧ ∀ x ∈ rest, headerRestOk x = true := by
  cases codes with
  | nil => simp [headerNameCodesOk] at h
  | cons first rest =>
      simp only [headerNameCodesOk, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨hstart, hlen⟩, hrest⟩ := h
      exact ⟨first, rest, rfl, hstart, hlen, allCodes_mem _ _ hrest⟩

def disallowedHeaders : List String :=
  ["host", "content-length", "transfer-encoding", "connection", "upgrade",
   "proxy-authorization", "proxy-authenticate"]

def headerAllowedModel (lowerName : String) : Bool :=
  !disallowedHeaders.contains lowerName

theorem headerAllowedModel_rejects_host :
    headerAllowedModel "host" = false := by decide

theorem headerAllowedModel_allows_content_type :
    headerAllowedModel "content-type" = true := by decide

theorem headerAllowedModel_props (s : String)
    (h : headerAllowedModel s = true) : s ∉ disallowedHeaders := by
  unfold headerAllowedModel at h
  intro hm
  have hc : disallowedHeaders.contains s = true := List.contains_iff_mem.mpr hm
  rw [hc] at h
  simp at h

-- ─── Literal loopback / callback path / OAuth vocabularies ──────────────────

def isLiteralLoopbackModel (host : String) : Bool :=
  host == "localhost" || host == "127.0.0.1" || host == "::1"

theorem isLiteralLoopbackModel_cases (host : String)
    (h : isLiteralLoopbackModel host = true) :
    host = "localhost" ∨ host = "127.0.0.1" ∨ host = "::1" := by
  unfold isLiteralLoopbackModel at h
  simp only [Bool.or_eq_true, beq_iff_eq] at h
  rcases h with (h | h) | h
  · exact Or.inl h
  · exact Or.inr (Or.inl h)
  · exact Or.inr (Or.inr h)

theorem isLiteralLoopbackModel_rejects_domain :
    isLiteralLoopbackModel "example.com" = false := by decide

def callbackCharOk (n : Nat) : Bool :=
  n == 47 || lowerAlphaCode n || upperAlphaCode n || digitCode n ||
    n == 46 || n == 95 || n == 126 || n == 45

def callbackPathCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      first == 47 && decide (1 ≤ rest.length) && decide (rest.length + 1 ≤ 1024) &&
        allCodes callbackCharOk rest &&
        !(match rest with | h :: _ => h == 47 | [] => false)

theorem callbackPathCodesOk_props (codes : List Nat)
    (h : callbackPathCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ first = 47 ∧ 1 ≤ rest.length ∧
      rest.length + 1 ≤ 1024 ∧ ∀ x ∈ rest, callbackCharOk x = true := by
  cases codes with
  | nil => simp [callbackPathCodesOk] at h
  | cons first rest =>
      simp only [callbackPathCodesOk, Bool.and_eq_true, beq_iff_eq, decide_eq_true_eq] at h
      obtain ⟨⟨⟨⟨hfirst, hlen1⟩, hlen2⟩, hchars⟩, _⟩ := h
      exact ⟨first, rest, rfl, hfirst, hlen1, hlen2, allCodes_mem _ _ hchars⟩

theorem callbackPathCodesOk_rejects_double_slash (rest : List Nat) :
    callbackPathCodesOk (47 :: 47 :: rest) = false := by
  unfold callbackPathCodesOk
  simp

theorem callbackPathCodesOk_rejects_relative (rest : List Nat) :
    callbackPathCodesOk (97 :: rest) = false := by
  unfold callbackPathCodesOk
  simp

def callbackSegmentsOk (segments : List String) : Bool :=
  segments.all (fun s => s != "." && s != "..")

theorem callbackSegmentsOk_props (segments : List String)
    (h : callbackSegmentsOk segments = true) :
    ∀ s ∈ segments, s ≠ "." ∧ s ≠ ".." := by
  intro s hs
  unfold callbackSegmentsOk at h
  have h1 := List.all_eq_true.mp h s hs
  simp only [Bool.and_eq_true, bne_iff_ne] at h1
  exact h1

theorem callbackSegmentsOk_rejects_dotdot (pre post : List String) :
    callbackSegmentsOk (pre ++ ".." :: post) = false := by
  unfold callbackSegmentsOk
  simp [List.all_append]

theorem callbackSegmentsOk_rejects_dot (rest : List String) :
    callbackSegmentsOk ("." :: rest) = false := by
  unfold callbackSegmentsOk
  simp

def clientModes : List String := ["auto", "preregistered", "metadata_document"]
def authMethods : List String := ["none", "client_secret_basic", "client_secret_post"]

theorem oauthVocabularies :
    clientModes.contains "auto" = true ∧
      clientModes.contains "bogus" = false ∧
      authMethods.contains "client_secret_basic" = true ∧
      authMethods.contains "bogus" = false := by decide

-- ─── Config bounds and limits (`connectors/models.py`, `oauth_models.py`) ───

def timeoutMillisOkModel (ms : Nat) : Bool := 1 ≤ ms && ms ≤ 600000
def resultLimitOkModel (n : Nat) : Bool := 1 ≤ n && n ≤ 1048576
def concurrencyOkModel (n : Nat) : Bool := 1 ≤ n && n ≤ 16
def maxRetriesOkModel (n : Nat) : Bool := n ≤ 5
def displayNameOkModel (n : Nat) : Bool := n ≤ 80
def argvOkModel (count maxLen : Nat) : Bool := count ≤ 64 && maxLen ≤ 1024

theorem timeoutMillisOkModel_props (ms : Nat) (h : timeoutMillisOkModel ms = true) :
    1 ≤ ms ∧ ms ≤ 600000 := by
  simpa [timeoutMillisOkModel] using h

theorem resultLimitOkModel_props (n : Nat) (h : resultLimitOkModel n = true) :
    1 ≤ n ∧ n ≤ 1048576 := by
  simpa [resultLimitOkModel] using h

theorem concurrencyOkModel_props (n : Nat) (h : concurrencyOkModel n = true) :
    1 ≤ n ∧ n ≤ 16 := by
  simpa [concurrencyOkModel] using h

theorem maxRetriesOkModel_props (n : Nat) (h : maxRetriesOkModel n = true) : n ≤ 5 := by
  unfold maxRetriesOkModel at h; exact of_decide_eq_true h

theorem displayNameOkModel_props (n : Nat) (h : displayNameOkModel n = true) : n ≤ 80 := by
  unfold displayNameOkModel at h; exact of_decide_eq_true h

theorem argvOkModel_props (count maxLen : Nat) (h : argvOkModel count maxLen = true) :
    count ≤ 64 ∧ maxLen ≤ 1024 := by
  simpa [argvOkModel] using h

def MAX_CATALOG_TOOLS : Nat := 200
def MAX_SCHEMA_DEPTH : Nat := 8
def MAX_DESCRIPTION_CHARS : Nat := 2000
def MAX_SCHEMA_BYTES : Nat := 65536
def MAX_RESULT_BYTES : Nat := 256000
def MAX_STDERR_BYTES : Nat := 64000
def MAX_TOOL_NAME_CHARS : Nat := 128
def MAX_ARGV_ENTRIES : Nat := 64
def MAX_ARGV_ENTRY_CHARS : Nat := 1024

def OAUTH_PREVIEW_DISCOVERY_SECONDS : Nat := 20
def OAUTH_METADATA_FETCH_SECONDS : Nat := 3
def OAUTH_METADATA_MAX_BYTES : Nat := 131072
def OAUTH_TOKEN_MAX_BYTES : Nat := 65536
def OAUTH_CALLBACK_MAX_BYTES : Nat := 8192
def OAUTH_CALLBACK_MAX_PARAMS : Nat := 16
def OAUTH_CALLBACK_PARAM_MAX : Nat := 4096
def OAUTH_MAX_ISSUERS : Nat := 8
def OAUTH_MAX_SCOPES : Nat := 64
def OAUTH_SCOPE_MAX_CHARS : Nat := 256
def OAUTH_TOKEN_MAX_CHARS : Nat := 16384
def OAUTH_GRANT_FILE_MAX_BYTES : Nat := 262144
def OAUTH_INDEX_MAX_BYTES : Nat := 1048576
def OAUTH_MAX_OPERATIONS : Nat := 8
def OAUTH_MAX_PREVIEWS : Nat := 8

theorem connector_limits :
    MAX_CATALOG_TOOLS = 200 ∧ MAX_SCHEMA_DEPTH = 8 ∧
      MAX_DESCRIPTION_CHARS = 2000 ∧ MAX_SCHEMA_BYTES = 65536 ∧
      MAX_RESULT_BYTES = 256000 ∧ MAX_STDERR_BYTES = 64000 ∧
      MAX_TOOL_NAME_CHARS = 128 ∧ MAX_ARGV_ENTRIES = 64 ∧
      MAX_ARGV_ENTRY_CHARS = 1024 := by decide

theorem oauth_limits :
    OAUTH_PREVIEW_DISCOVERY_SECONDS = 20 ∧ OAUTH_METADATA_FETCH_SECONDS = 3 ∧
      OAUTH_METADATA_MAX_BYTES = 131072 ∧ OAUTH_TOKEN_MAX_BYTES = 65536 ∧
      OAUTH_CALLBACK_MAX_BYTES = 8192 ∧ OAUTH_CALLBACK_MAX_PARAMS = 16 ∧
      OAUTH_CALLBACK_PARAM_MAX = 4096 ∧ OAUTH_MAX_ISSUERS = 8 ∧
      OAUTH_MAX_SCOPES = 64 ∧ OAUTH_SCOPE_MAX_CHARS = 256 ∧
      OAUTH_TOKEN_MAX_CHARS = 16384 ∧ OAUTH_GRANT_FILE_MAX_BYTES = 262144 ∧
      OAUTH_INDEX_MAX_BYTES = 1048576 ∧ OAUTH_MAX_OPERATIONS = 8 ∧
      OAUTH_MAX_PREVIEWS = 8 := by decide

#guard connectorIdCodesOk [97, 98, 45, 95] == true
#guard connectorIdCodesOk [65, 98] == false
#guard connectorIdCodesOk [45, 98] == false
#guard envNameCodesOk [95, 65, 49] == true
#guard envNameCodesOk [97, 65] == false
#guard toolNameCodesOk [65, 46, 95, 45] == true
#guard toolNameCodesOk [46, 65] == false
#guard headerNameCodesOk [67, 111, 110, 116, 101, 110, 116, 45, 84, 121, 112, 101] == true
#guard headerNameCodesOk [95, 65] == false
#guard isLiteralLoopbackModel "localhost" == true
#guard isLiteralLoopbackModel "127.0.0.1" == true
#guard isLiteralLoopbackModel "0.0.0.0" == false
#guard callbackPathCodesOk (47 :: List.replicate 3 97) == true
#guard callbackPathCodesOk (47 :: 47 :: List.replicate 3 97) == false
#guard callbackSegmentsOk ["oauth", "callback"] == true
#guard callbackSegmentsOk ["oauth", "..", "x"] == false
#guard timeoutMillisOkModel 600000 == true
#guard timeoutMillisOkModel 600001 == false
#guard concurrencyOkModel 16 == true
#guard concurrencyOkModel 17 == false

end MachinaVerification.Connectors
