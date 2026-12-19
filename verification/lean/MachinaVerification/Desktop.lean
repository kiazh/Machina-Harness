import MachinaVerification.Basic

/-!
# Desktop/native Apple-tool deterministic kernels

Pure models of:
- `tools/computer.py`: native-input timeout-warning predicate, output/snapshot
  bounds, browser-backend selection precedence.
- `tools/browser.py`: loopback-only verify URL guard, check-action vocabulary,
  artifact limits.
- `tools/web_browse.py`: public-URL pre-DNS decision policy, blocked-request
  scheme guard, loopback/blocked-suffix lists, constants.
- `tools/web_form.py`: public HTTPS origin guard, form field/name/marker/budget
  validation, input-type/CSRF vocabularies, action-rewrite rules.
- `tools/private_browser.py`: session-name grammar, target validation, ref
  selector, state/page/element bounds.
- `tools/opencli.py`: session/site grammars, positional-arg/timeout/URL guards,
  vocabulary constants.
- `tools/design_extract.py`: settle-time clamp and rank top/minimum bounds.
- `tools/apple.py`: recipient validation + JXA timeout constants.

OS accessibility/TCC permissions, AppleScript/JXA execution, Playwright/Chrome
processes, DNS resolution, HTTP requests, HTML/DOM parsing, waiting/polling,
and screenshot/voice surfaces are unmodeled; conformance fixtures + repository
tests cover them.
-/

namespace MachinaVerification.Desktop

-- ─── Computer tool kernels ──────────────────────────────────────────────────

def nativeInputCommands : List String := ["click", "type", "press", "launch"]

def timeoutNeedsVerificationWarningModel (command : String) : Bool :=
  nativeInputCommands.contains command

theorem timeoutNeedsVerificationWarningModel_values :
    timeoutNeedsVerificationWarningModel "click" = true ∧
      timeoutNeedsVerificationWarningModel "type" = true ∧
      timeoutNeedsVerificationWarningModel "observe" = false := by decide

def COMPUTER_MAX_OUTPUT : Nat := 256000
def COMPUTER_MAX_ERROR_OUTPUT : Nat := 16000
def COMPUTER_MAX_SNAPSHOT_LINES : Nat := 240
def COMPUTER_MAX_SNAPSHOT_CHARS : Nat := 24000
def COMPUTER_DEFAULT_TIMEOUT : Nat := 30
def BROWSER_ARTIFACT_MAX_BYTES : Nat := 50000000
def BROWSER_ARTIFACT_MAX_FILES : Nat := 500

theorem computer_browser_constants :
    COMPUTER_MAX_OUTPUT = 256000 ∧ COMPUTER_MAX_ERROR_OUTPUT = 16000 ∧
      COMPUTER_MAX_SNAPSHOT_LINES = 240 ∧ COMPUTER_MAX_SNAPSHOT_CHARS = 24000 ∧
      COMPUTER_DEFAULT_TIMEOUT = 30 ∧ BROWSER_ARTIFACT_MAX_BYTES = 50000000 ∧
      BROWSER_ARTIFACT_MAX_FILES = 500 := by decide

def snapshotLinesCapModel {α : Type} (lines : List α) : List α := lines.take 240

theorem snapshotLinesCapModel_length_le {α : Type} (lines : List α) :
    (snapshotLinesCapModel lines).length ≤ 240 := by
  unfold snapshotLinesCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def safeTextModel {α : Type} (limit : Nat) (text : List α) : List α := text.take limit

theorem safeTextModel_length_le {α : Type} (limit : Nat) (text : List α) :
    (safeTextModel limit text).length ≤ limit := by
  unfold safeTextModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def browserBackendModel (requested : String) (siteIsBrowser : Bool) (configured : String) :
    Option String :=
  if requested != "auto" && requested != "private" && requested != "opencli" then none
  else if requested == "private" && !siteIsBrowser then none
  else if requested == "private" then some "private"
  else if requested == "opencli" then some "opencli"
  else if !siteIsBrowser then some "opencli"
  else if configured == "private" || configured == "opencli" then some configured
  else some "private"

theorem browserBackendModel_invalid (siteIsBrowser : Bool) (configured : String) :
    browserBackendModel "bogus" siteIsBrowser configured = none := by
  unfold browserBackendModel
  simp

theorem browserBackendModel_site_adapter_auto :
    browserBackendModel "auto" false "private" = some "opencli" := by decide

theorem browserBackendModel_explicit_private_adapter_rejected :
    browserBackendModel "private" false "private" = none := by decide

theorem browserBackendModel_auto_browser_configured :
    browserBackendModel "auto" true "opencli" = some "opencli" ∧
      browserBackendModel "auto" true "bogus" = some "private" ∧
      browserBackendModel "auto" true "" = some "private" := by decide

theorem browserBackendModel_explicit_values :
    browserBackendModel "private" true "" = some "private" ∧
      browserBackendModel "opencli" false "" = some "opencli" := by decide

-- ─── Browser verify / web browse / web form ─────────────────────────────────

def browserVerifyUrlOkModel (nonEmpty schemeOk loopbackHost noCreds : Bool) : Bool :=
  nonEmpty && schemeOk && loopbackHost && !noCreds

theorem browserVerifyUrlOkModel_props (a b c d : Bool)
    (h : browserVerifyUrlOkModel a b c d = true) :
    a = true ∧ b = true ∧ c = true ∧ d = false := by
  unfold browserVerifyUrlOkModel at h
  simp only [Bool.and_eq_true, Bool.not_eq_true'] at h
  obtain ⟨⟨⟨ha, hb⟩, hc⟩, hd⟩ := h
  exact ⟨ha, hb, hc, hd⟩

theorem browserVerifyUrlOkModel_rejects_remote (d : Bool) :
    browserVerifyUrlOkModel true true false d = false := by
  unfold browserVerifyUrlOkModel; simp

theorem browserVerifyUrlOkModel_rejects_creds (c : Bool) :
    browserVerifyUrlOkModel true true c true = false := by
  unfold browserVerifyUrlOkModel; simp

def browserCheckActions : List String :=
  ["click", "fill", "press", "wait", "wait_for_selector", "reload", "set_viewport",
   "assert_selector", "expect_selector", "assert_text", "expect_text", "assert_attribute",
   "expect_attribute", "assert_local_storage", "expect_local_storage", "assert_url",
   "expect_url", "screenshot"]

theorem browserCheckActions_membership :
    browserCheckActions.contains "click" = true ∧
      browserCheckActions.contains "expect_url" = true ∧
      browserCheckActions.contains "bogus" = false := by decide

inductive PublicUrlDecision where
  | blocked
  | literalPublic
  | resolveDns
  deriving DecidableEq, Repr

def publicUrlDecisionModel (empty schemeOk creds hostOk hostBlocked isLiteral ipGlobal : Bool) :
    PublicUrlDecision :=
  if empty || !schemeOk || creds || !hostOk || hostBlocked then .blocked
  else if isLiteral then (if ipGlobal then .literalPublic else .blocked)
  else .resolveDns

theorem publicUrlDecisionModel_clean_nonliteral (ipGlobal : Bool) :
    publicUrlDecisionModel false true false true false false ipGlobal = .resolveDns := by
  unfold publicUrlDecisionModel; simp

theorem publicUrlDecisionModel_literal_global :
    publicUrlDecisionModel false true false true false true true = .literalPublic := by
  unfold publicUrlDecisionModel; simp

theorem publicUrlDecisionModel_literal_private :
    publicUrlDecisionModel false true false true false true false = .blocked := by
  unfold publicUrlDecisionModel; simp

theorem publicUrlDecisionModel_blocked_if (empty schemeOk creds hostOk hostBlocked isLiteral
    ipGlobal : Bool) (h : empty = true ∨ schemeOk = false ∨ creds = true ∨ hostOk = false ∨
      hostBlocked = true) :
    publicUrlDecisionModel empty schemeOk creds hostOk hostBlocked isLiteral ipGlobal =
      .blocked := by
  unfold publicUrlDecisionModel
  rcases h with rfl | hb | rfl | hb | hb
  · simp
  · simp [hb]
  · simp
  · simp [hb]
  · simp [hb]

def blockedRequestDecisionModel (schemeAllowed schemeInert hostBlocked : Bool) : Bool :=
  if schemeInert then false
  else if !schemeAllowed then true
  else hostBlocked

theorem blockedRequestDecisionModel_inert_not_blocked (hostBlocked : Bool) :
    blockedRequestDecisionModel false true hostBlocked = false := by
  unfold blockedRequestDecisionModel; simp

theorem blockedRequestDecisionModel_other_scheme_blocked (inert hostBlocked : Bool)
    (h : inert = false) : blockedRequestDecisionModel false inert hostBlocked = true := by
  unfold blockedRequestDecisionModel; simp [h]

theorem blockedRequestDecisionModel_http_host (hostBlocked : Bool) :
    blockedRequestDecisionModel true false hostBlocked = hostBlocked := by
  unfold blockedRequestDecisionModel; simp

def WEB_BROWSE_MAX_WAIT_MS : Nat := 8000
def WEB_BROWSE_MAX_CHARS : Nat := 20000
def WEB_BROWSE_DEFAULT_WAIT_MS : Nat := 2500
def WEB_BROWSE_DEFAULT_CHARS : Nat := 12000
def WEB_BROWSE_GOTO_TIMEOUT_MS : Nat := 60000
def WEB_FORM_MAX_BODY : Nat := 192000
def WEB_FORM_MAX_FIELDS : Nat := 32
def WEB_FORM_MAX_FIELD : Nat := 2000
def WEB_FORM_MAX_TOTAL_BYTES : Nat := 16000
def WEB_FORM_MAX_FORMS : Nat := 16

theorem web_bounds_constants :
    WEB_BROWSE_MAX_WAIT_MS = 8000 ∧ WEB_BROWSE_MAX_CHARS = 20000 ∧
      WEB_BROWSE_DEFAULT_WAIT_MS = 2500 ∧ WEB_BROWSE_DEFAULT_CHARS = 12000 ∧
      WEB_BROWSE_GOTO_TIMEOUT_MS = 60000 ∧ WEB_FORM_MAX_BODY = 192000 ∧
      WEB_FORM_MAX_FIELDS = 32 ∧ WEB_FORM_MAX_FIELD = 2000 ∧
      WEB_FORM_MAX_TOTAL_BYTES = 16000 ∧ WEB_FORM_MAX_FORMS = 16 := by decide

def webFormInputTypes : List String := ["text", "email", "url", "tel", "textarea"]

theorem webFormInputTypes_membership :
    webFormInputTypes.contains "email" = true ∧
      webFormInputTypes.contains "hidden" = false := by decide

def publicOriginOkModel (isStr nonEmpty lenOk printable schemeHttps hostOk noCreds noFragment
    noBackslash portNonZero : Bool) : Bool :=
  isStr && nonEmpty && lenOk && printable && schemeHttps && hostOk && !noCreds &&
    !noFragment && !noBackslash && portNonZero

theorem publicOriginOkModel_props (a b c d e f g h i j : Bool)
    (hok : publicOriginOkModel a b c d e f g h i j = true) :
    a = true ∧ b = true ∧ c = true ∧ d = true ∧ e = true ∧ f = true ∧
      g = false ∧ h = false ∧ i = false ∧ j = true := by
  unfold publicOriginOkModel at hok
  simp only [Bool.and_eq_true, Bool.not_eq_true'] at hok
  simpa [and_assoc] using hok

def submitSpecOkModel (originMatch revisionHex fieldsCountOk namesOk valuesLenOk totalBytesOk
    markerLenOk markerPrintable receiptKeyOk markerNotInValues : Bool) : Bool :=
  originMatch && revisionHex && fieldsCountOk && namesOk && valuesLenOk && totalBytesOk &&
    markerLenOk && markerPrintable && receiptKeyOk && markerNotInValues

theorem submitSpecOkModel_props (a b c d e f g h i j : Bool)
    (hok : submitSpecOkModel a b c d e f g h i j = true) :
    a = true ∧ b = true ∧ c = true ∧ d = true ∧ e = true ∧ f = true ∧ g = true ∧
      h = true ∧ i = true ∧ j = true := by
  unfold submitSpecOkModel at hok
  simp only [Bool.and_eq_true] at hok
  simpa [and_assoc] using hok

def webFormFieldCountOkModel (count : Nat) : Bool := 1 ≤ count && count ≤ 32

theorem webFormFieldCountOkModel_props (count : Nat)
    (h : webFormFieldCountOkModel count = true) : 1 ≤ count ∧ count ≤ 32 := by
  simpa [webFormFieldCountOkModel] using h

def webFormMarkerLenOkModel (len : Nat) : Bool := 8 ≤ len && len ≤ 160

theorem webFormMarkerLenOkModel_props (len : Nat)
    (h : webFormMarkerLenOkModel len = true) : 8 ≤ len ∧ len ≤ 160 := by
  simpa [webFormMarkerLenOkModel] using h

def webFormBytesOkModel (totalBytes : Nat) : Bool := totalBytes ≤ 16000

theorem webFormBytesOkModel_props (totalBytes : Nat)
    (h : webFormBytesOkModel totalBytes = true) : totalBytes ≤ 16000 := by
  simpa [webFormBytesOkModel] using h

-- ─── Private browser kernels ────────────────────────────────────────────────

def lowerAlphaCode (n : Nat) : Bool := 97 ≤ n && n ≤ 122
def upperAlphaCode (n : Nat) : Bool := 65 ≤ n && n ≤ 90
def digitCode (n : Nat) : Bool := 48 ≤ n && n ≤ 57
def alnumCode (n : Nat) : Bool := upperAlphaCode n || lowerAlphaCode n || digitCode n
def sessionRestCode (n : Nat) : Bool := alnumCode n || n == 46 || n == 95 || n == 45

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

def sessionCodesOk : List Nat → Bool
  | [] => false
  | first :: rest =>
      alnumCode first && decide (rest.length ≤ 63) && allCodes sessionRestCode rest

theorem sessionCodesOk_props (codes : List Nat) (h : sessionCodesOk codes = true) :
    ∃ first rest, codes = first :: rest ∧ alnumCode first = true ∧
      rest.length ≤ 63 ∧ ∀ x ∈ rest, sessionRestCode x = true := by
  cases codes with
  | nil => simp [sessionCodesOk] at h
  | cons first rest =>
      simp only [sessionCodesOk, Bool.and_eq_true, decide_eq_true_eq] at h
      obtain ⟨⟨hfirst, hlen⟩, hrest⟩ := h
      exact ⟨first, rest, rfl, hfirst, hlen, allCodes_mem _ _ hrest⟩

theorem sessionCodesOk_rejects_dash_start (rest : List Nat) :
    sessionCodesOk (45 :: rest) = false := by
  unfold sessionCodesOk alnumCode upperAlphaCode lowerAlphaCode digitCode allCodes; simp

def privateTargetOkModel (nonEmpty lenOk noNul : Bool) : Bool :=
  nonEmpty && lenOk && noNul

theorem privateTargetOkModel_props (a b c : Bool)
    (h : privateTargetOkModel a b c = true) : a = true ∧ b = true ∧ c = true := by
  unfold privateTargetOkModel at h
  simp only [Bool.and_eq_true] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

def PRIVATE_MAX_TEXT : Nat := 12000
def PRIVATE_MAX_STATE : Nat := 24000
def PRIVATE_MAX_ELEMENTS : Nat := 300
def PRIVATE_MAX_PAGES : Nat := 8
def PRIVATE_IDLE_SECONDS : Nat := 900
def PRIVATE_MAX_TARGET_CHARS : Nat := 500
def PRIVATE_REF_MAX_DIGITS : Nat := 12

theorem private_browser_constants :
    PRIVATE_MAX_TEXT = 12000 ∧ PRIVATE_MAX_STATE = 24000 ∧
      PRIVATE_MAX_ELEMENTS = 300 ∧ PRIVATE_MAX_PAGES = 8 ∧
      PRIVATE_IDLE_SECONDS = 900 ∧ PRIVATE_MAX_TARGET_CHARS = 500 := by decide

def privateElementsCapModel {α : Type} (elements : List α) : List α := elements.take 300

theorem privateElementsCapModel_length_le {α : Type} (elements : List α) :
    (privateElementsCapModel elements).length ≤ 300 := by
  unfold privateElementsCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

def privateRefSelectorModel (numberText : List Nat) : List Nat :=
  91 :: 100 :: 97 :: 116 :: 97 :: 45 :: 109 :: 97 :: 99 :: 104 :: 105 :: 110 :: 97 ::
    45 :: 114 :: 101 :: 102 :: 61 :: 34 :: 101 :: numberText ++ [34, 93]

theorem privateRefSelectorModel_prefix_length (numberText : List Nat) :
    (privateRefSelectorModel numberText).length = 22 + numberText.length := by
  unfold privateRefSelectorModel
  simp
  omega

#guard privateRefSelectorModel [49] == [91, 100, 97, 116, 97, 45, 109, 97, 99, 104, 105, 110, 97, 45, 114, 101, 102, 61, 34, 101, 49, 34, 93]

-- ─── OpenCLI kernels ────────────────────────────────────────────────────────

def siteCharCode (n : Nat) : Bool := lowerAlphaCode n || digitCode n || n == 45

def siteCodesOk (codes : List Nat) : Bool :=
  decide (1 ≤ codes.length && codes.length ≤ 40) && allCodes siteCharCode codes

theorem siteCodesOk_props (codes : List Nat) (h : siteCodesOk codes = true) :
    1 ≤ codes.length ∧ codes.length ≤ 40 ∧ ∀ x ∈ codes, siteCharCode x = true := by
  unfold siteCodesOk at h
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h
  exact ⟨h.1.1, h.1.2, allCodes_mem _ _ h.2⟩

theorem siteCodesOk_rejects_upper (rest : List Nat) :
    siteCodesOk (65 :: rest) = false := by
  unfold siteCodesOk siteCharCode lowerAlphaCode digitCode allCodes
  simp

def opencliTimeoutOkModel (timeout : Nat) : Bool := 1 ≤ timeout && timeout ≤ 180

theorem opencliTimeoutOkModel_props (timeout : Nat)
    (h : opencliTimeoutOkModel timeout = true) : 1 ≤ timeout ∧ timeout ≤ 180 := by
  simpa [opencliTimeoutOkModel] using h

def opencliArgsOkModel (isList countOk allStrings allLenOk allNoControl allNoDash : Bool) : Bool :=
  isList && countOk && allStrings && allLenOk && allNoControl && allNoDash

theorem opencliArgsOkModel_props (a b c d e f : Bool)
    (h : opencliArgsOkModel a b c d e f = true) :
    a = true ∧ b = true ∧ c = true ∧ d = true ∧ e = true ∧ f = true := by
  unfold opencliArgsOkModel at h
  simp only [Bool.and_eq_true] at h
  simpa [and_assoc] using h

def opencliUrlOkModel (nonEmpty lenOk printable : Bool) : Bool :=
  nonEmpty && lenOk && printable

theorem opencliUrlOkModel_props (a b c : Bool)
    (h : opencliUrlOkModel a b c = true) : a = true ∧ b = true ∧ c = true := by
  unfold opencliUrlOkModel at h
  simp only [Bool.and_eq_true] at h
  exact ⟨h.1.1, h.1.2, h.2⟩

def OPENCLI_DEFAULT_TIMEOUT : Nat := 90
def OPENCLI_MAX_TIMEOUT : Nat := 180
def OPENCLI_MAX_ARGS : Nat := 8
def OPENCLI_MAX_ARG_CHARS : Nat := 4000
def OPENCLI_MAX_STDOUT_BYTES : Nat := 192000
def OPENCLI_MAX_STDERR_BYTES : Nat := 64000
def OPENCLI_MAX_URL_CHARS : Nat := 2048
def OPENCLI_DNS_TIMEOUT_SECONDS : Nat := 2
def OPENCLI_WAIT_KINDS : List String := ["selector", "text", "time", "xhr"]
def OPENCLI_GET_FIELDS : List String := ["text", "value", "attributes", "html", "title", "url"]

theorem opencli_constants :
    OPENCLI_DEFAULT_TIMEOUT = 90 ∧ OPENCLI_MAX_TIMEOUT = 180 ∧
      OPENCLI_MAX_ARGS = 8 ∧ OPENCLI_MAX_ARG_CHARS = 4000 ∧
      OPENCLI_MAX_STDOUT_BYTES = 192000 ∧ OPENCLI_MAX_STDERR_BYTES = 64000 ∧
      OPENCLI_MAX_URL_CHARS = 2048 ∧ OPENCLI_DNS_TIMEOUT_SECONDS = 2 := by decide

theorem opencli_vocabularies :
    OPENCLI_WAIT_KINDS.contains "selector" = true ∧
      OPENCLI_WAIT_KINDS.contains "download" = false ∧
      OPENCLI_GET_FIELDS.contains "attributes" = true ∧
      OPENCLI_GET_FIELDS.contains "cookies" = false := by decide

def opencliArgCountOkModel (count : Nat) : Bool := count ≤ 8

theorem opencliArgCountOkModel_props (count : Nat)
    (h : opencliArgCountOkModel count = true) : count ≤ 8 := by
  unfold opencliArgCountOkModel at h
  exact of_decide_eq_true h

def opencliArgLenOkModel (len : Nat) : Bool := len ≤ 4000

theorem opencliArgLenOkModel_props (len : Nat)
    (h : opencliArgLenOkModel len = true) : len ≤ 4000 := by
  unfold opencliArgLenOkModel at h
  exact of_decide_eq_true h

-- ─── Design extract + Apple Mail pure guards ────────────────────────────────

def settleClampModel (ms : Nat) : Nat := min (max ms 0) 5000

theorem settleClampModel_bounds (ms : Nat) :
    settleClampModel ms ≤ 5000 := by
  unfold settleClampModel; exact Nat.min_le_right _ _

theorem settleClampModel_high (ms : Nat) (h : 5000 ≤ ms) :
    settleClampModel ms = 5000 := by
  unfold settleClampModel
  have hmax : max ms 0 = ms := Nat.max_eq_left (Nat.zero_le ms)
  rw [hmax]
  exact Nat.min_eq_right h

theorem settleClampModel_identity (ms : Nat) (h : ms ≤ 5000) :
    settleClampModel ms = ms := by
  unfold settleClampModel
  have hmax : max ms 0 = ms := Nat.max_eq_left (Nat.zero_le ms)
  rw [hmax]
  exact Nat.min_eq_left h

def rankCapModel {α : Type} (counts : List (α × Nat)) (top minimum : Nat) :
    List (α × Nat) :=
  (counts.filter (fun p => decide (minimum ≤ p.2))).take top

theorem rankCapModel_length_le_top {α : Type} (counts : List (α × Nat)) (top minimum : Nat) :
    (rankCapModel counts top minimum).length ≤ top := by
  unfold rankCapModel
  simp only [List.length_take]
  exact Nat.min_le_left _ _

theorem rankCapModel_minimum {α : Type} (counts : List (α × Nat)) (top minimum : Nat)
    (p : α × Nat) (h : p ∈ rankCapModel counts top minimum) : minimum ≤ p.2 := by
  unfold rankCapModel at h
  have hf := List.mem_of_mem_take h
  have hp := (List.mem_filter.mp hf).2
  exact of_decide_eq_true hp

def DESIGN_GOTO_TIMEOUT_MS : Nat := 20000
def DESIGN_DEFAULT_SETTLE_MS : Nat := 600
def DESIGN_MAX_SETTLE_MS : Nat := 5000
def DESIGN_MAX_ELEMENTS : Nat := 4000
def DESIGN_MAX_PAGES : Nat := 3

theorem design_extract_constants :
    DESIGN_GOTO_TIMEOUT_MS = 20000 ∧ DESIGN_DEFAULT_SETTLE_MS = 600 ∧
      DESIGN_MAX_SETTLE_MS = 5000 ∧ DESIGN_MAX_ELEMENTS = 4000 ∧
      DESIGN_MAX_PAGES = 3 := by decide

def emailValidModel (hasAt lenOk : Bool) : Bool := hasAt && lenOk

theorem emailValidModel_iff (hasAt lenOk : Bool) :
    emailValidModel hasAt lenOk = true ↔ hasAt = true ∧ lenOk = true := by
  unfold emailValidModel; simp [Bool.and_eq_true]

def APPLE_EMAIL_MAX_CHARS : Nat := 320
def APPLE_OSASCRIPT_TIMEOUT : Nat := 30

theorem apple_mail_bounds :
    APPLE_EMAIL_MAX_CHARS = 320 ∧ APPLE_OSASCRIPT_TIMEOUT = 30 := by decide

#guard timeoutNeedsVerificationWarningModel "click" == true
#guard timeoutNeedsVerificationWarningModel "observe" == false
#guard browserBackendModel "auto" false "private" == some "opencli"
#guard browserBackendModel "private" false "private" == none
#guard browserBackendModel "auto" true "private" == some "private"
#guard browserBackendModel "bogus" true "" == none
#guard browserVerifyUrlOkModel true true true false == true
#guard browserVerifyUrlOkModel true true false false == false
#guard publicUrlDecisionModel false true false true false false true == .resolveDns
#guard publicUrlDecisionModel false true false true false true false == .blocked
#guard blockedRequestDecisionModel false true true == false
#guard blockedRequestDecisionModel false false true == true
#guard publicOriginOkModel true true true true true true false false false true == true
#guard submitSpecOkModel true true true true true true true true true true == true
#guard sessionCodesOk [109, 97, 107, 105, 45, 49] == true
#guard sessionCodesOk [45, 109] == false
#guard privateTargetOkModel true true true == true
#guard siteCodesOk [98, 114, 111, 119, 115, 101, 114] == true
#guard siteCodesOk [66] == false
#guard opencliTimeoutOkModel 90 == true
#guard opencliTimeoutOkModel 181 == false
#guard opencliArgsOkModel true true true true true true == true
#guard opencliArgsOkModel true true true true true false == false
#guard settleClampModel 6000 == 5000
#guard settleClampModel 300 == 300
#guard rankCapModel [("a", 2), ("b", 0)] 8 1 == [("a", 2)]
#guard emailValidModel true true == true
#guard emailValidModel false true == false

end MachinaVerification.Desktop
