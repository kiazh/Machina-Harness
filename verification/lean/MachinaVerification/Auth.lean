import MachinaVerification.Basic

/-!
# Authentication, RPC guard, rate-limit, and usage-budget models

Pure models of:
- `machina/api/device_tokens.py` (token shape, device scopes, denied scopes)
- `machina/api/auth.py` (operator vs device separation, mobile scope guard)
- `machina/resident/token.py` (local notch token comparison fail-closed)
- `machina/api/routes/rpc.py` (HTTP turn refusal, remote control-plane refusal,
  OIDC host opt-in, notch-only method scoping)
- `machina/api/rate_limit.py` (sliding-window accounting, zero = unlimited)
- `machina/core/usage.py` and `machina/core/token_budget.py` (request/token
  budgets, conservative reservations, repair token pressure)

Transport, DB-backed device revocation, constant-time primitives, OS file
permissions, and wall-clock conversion are unmodeled here and covered by
conformance checks + the Python test suite.
-/

namespace MachinaVerification.Auth

-- Model of Python `str.startswith` on decode-free character lists so kernel
-- reduction/`decide` can evaluate concrete fixtures without native code.
def startsWithChars : List Char → List Char → Bool
  | [], _ => true
  | _ :: _, [] => false
  | a :: as, b :: bs => (a == b) && startsWithChars as bs

def startsWithStr (s pre : String) : Bool :=
  startsWithChars pre.toList s.toList

theorem startsWithStr_self (s : String) : startsWithStr s s = true := by
  unfold startsWithStr
  suffices ∀ (xs : List Char), startsWithChars xs xs = true from this s.toList
  intro xs
  induction xs with
  | nil => rfl
  | cons x xs ih => simp [startsWithChars, ih]

-- ─── Device token shape and scopes ──────────────────────────────────────────

def devicePrefix : List Char := ['m', 'd', 'c', '_']

def dropPrefix : List Char → List Char → Option (List Char)
  | [], xs => some xs
  | _ :: _, [] => none
  | p :: ps, x :: xs => if p == x then dropPrefix ps xs else none

theorem dropPrefix_some_append {pre rest cs : List Char}
    (h : dropPrefix pre cs = some rest) : cs = pre ++ rest := by
  induction pre generalizing cs with
  | nil =>
      simp [dropPrefix] at h
      subst h
      rfl
  | cons p ps ih =>
      cases cs with
      | nil => simp [dropPrefix] at h
      | cons x xs =>
          unfold dropPrefix at h
          by_cases hp : (p == x) = true
          · rw [ite_eq_left hp] at h
            have hx : p = x := beq_iff_eq.mp hp
            have htail := ih h
            rw [hx, htail]
            simp
          · rw [ite_eq_right hp] at h
            simp at h

def isLowerHexChar (c : Char) : Bool :=
  ('0' ≤ c && c ≤ '9') || ('a' ≤ c && c ≤ 'f')

def isTokenChar (c : Char) : Bool :=
  ('0' ≤ c && c ≤ '9') || ('a' ≤ c && c ≤ 'z') || ('A' ≤ c && c ≤ 'Z') ||
    c == '_' || c == '-'

/-- Model of `device_tokens._TOKEN_RE`: `mdc_` + 16 lowercase hex + `_` +
32..128 URL-safe token chars. Length bounds 53..149 are implied by the regex
and checked explicitly. -/
def isDeviceTokenChars (cs : List Char) : Bool :=
  decide (53 ≤ cs.length) && decide (cs.length ≤ 149) &&
    match dropPrefix devicePrefix cs with
    | none => false
    | some rest =>
        let prefixPart := rest.take 16
        let afterPrefix := rest.drop 16
        let secret := afterPrefix.drop 1
        (prefixPart.length == 16) && prefixPart.all isLowerHexChar &&
          (afterPrefix.head? == some '_') &&
          decide (32 ≤ secret.length) && decide (secret.length ≤ 128) &&
          secret.all isTokenChar

theorem device_token_has_prefix (cs : List Char) (h : isDeviceTokenChars cs = true) :
    ∃ rest, cs = devicePrefix ++ rest := by
  unfold isDeviceTokenChars at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨_, _, hmatch⟩ := h
  cases hp : dropPrefix devicePrefix cs with
  | none => rw [hp] at hmatch; simp at hmatch
  | some rest => exact ⟨rest, dropPrefix_some_append hp⟩

theorem device_token_length_bounds (cs : List Char)
    (h : isDeviceTokenChars cs = true) : 53 ≤ cs.length ∧ cs.length ≤ 149 := by
  unfold isDeviceTokenChars at h
  simp only [Bool.and_eq_true_iff, and_assoc] at h
  obtain ⟨hlen1, hlen2, _⟩ := h
  exact ⟨of_decide_eq_true hlen1, of_decide_eq_true hlen2⟩

-- Mobile scope vocabulary. String names match device_tokens.MOBILE_SCOPES.
-- ``sandbox`` is opt-in: it permits driving sessions pinned to isolated
-- sandbox mode; it is never assignable through denied host/full scopes.
def mobileScopes : List String :=
  ["chat", "approve", "resident:read", "resident:write", "events", "push", "sandbox"]

def deniedScopes : List String :=
  [ "resident.grant", "resident.grant.kill", "resident.kill", "resident.setup"
  , "resident_desktop", "host", "host.*", "interop.run", "secrets", "secrets.*"
  , "config.set", "providers", "providers.*", "rpc" ]

def isMobileScopeName (s : String) : Bool := mobileScopes.contains s
def isDeniedScopeName (s : String) : Bool := deniedScopes.contains s

/-- `normalize_scopes` for an explicit scope list: empty, denied, and unknown
scopes are rejected; accepted scopes are deduplicated. (Omitted scopes default
to the Python API's legacy default `DEFAULT_SCOPES`; explicit lists may
select any scope in `mobileScopes`, including the opt-in `sandbox` scope.) -/
def normalizeScopes (raw : List String) : Option (List String) :=
  if raw.isEmpty then none
  else if raw.any isDeniedScopeName then none
  else if raw.any (fun s => !isMobileScopeName s) then none
  else some (uniqueStrings raw)

theorem normalizeScopes_subset (raw out : List String)
    (h : normalizeScopes raw = some out) :
    ∀ s ∈ out, isMobileScopeName s = true := by
  unfold normalizeScopes at h
  by_cases h0 : raw.isEmpty = true
  · simp [h0] at h
  · simp only [h0, Bool.false_eq_true, ite_false] at h
    by_cases hd : raw.any isDeniedScopeName = true
    · simp [hd] at h
    · simp only [hd, Bool.false_eq_true, ite_false] at h
      by_cases hu : raw.any (fun s => !isMobileScopeName s) = true
      · simp [hu] at h
      · simp only [hu, Bool.false_eq_true, ite_false] at h
        injection h with hEq
        subst hEq
        intro s hs
        have hmem := mem_uniqueStrings hs
        have hAnyFalse : raw.any (fun s => !isMobileScopeName s) = false :=
          boolFalse_of_not_true hu
        cases hsm : isMobileScopeName s with
        | true => rfl
        | false =>
            have htrue : raw.any (fun s => !isMobileScopeName s) = true :=
              any_true_of_mem hmem (by simp [hsm])
            rw [hAnyFalse] at htrue
            simp at htrue

theorem normalizeScopes_rejects_empty : normalizeScopes [] = none := rfl

theorem normalizeScopes_rejects_denied (raw : List String)
    (h : raw.any isDeniedScopeName = true) : normalizeScopes raw = none := by
  unfold normalizeScopes
  have hne : raw.isEmpty = false := by
    cases raw with
    | nil => simp at h
    | cons _ _ => rfl
  simp [hne, h]

theorem normalizeScopes_rejects_unknown (raw : List String)
    (h : raw.any (fun s => !isMobileScopeName s) = true) :
    normalizeScopes raw = none := by
  unfold normalizeScopes
  by_cases h0 : raw.isEmpty = true
  · simp [h0]
  · simp only [h0, Bool.false_eq_true, ite_false]
    by_cases hd : raw.any isDeniedScopeName = true
    · simp [hd]
    · simp [hd, h]

theorem denied_scopes_disjoint :
    deniedScopes.all (fun s => !isMobileScopeName s) = true := by decide

theorem denied_scopes_never_mobile (s : String)
    (hDenied : isDeniedScopeName s = true) : isMobileScopeName s = false := by
  unfold isDeniedScopeName at hDenied
  have hmem : s ∈ deniedScopes := List.contains_iff_mem.mp hDenied
  have hall := List.all_eq_true.mp denied_scopes_disjoint s hmem
  simpa using hall

-- ─── Auth context and operator/device separation ─────────────────────────────

inductive AuthMethod where
  | apiKey
  | oidc
  | device
  | notch
  deriving DecidableEq, Repr, BEq

structure AuthCtx where
  principal : String := ""
  scopes : List String := []
  method : AuthMethod := .apiKey
  deviceId : Option String := none
  deriving DecidableEq, Repr

namespace AuthCtx
def isDevice (a : AuthCtx) : Bool :=
  match a.method with
  | .device => true
  | _ => false

def isOidc (a : AuthCtx) : Bool :=
  match a.method with
  | .oidc => true
  | _ => false
end AuthCtx

def operatorAuth : AuthCtx := { principal := "http", scopes := mobileScopes, method := .apiKey }

/-- `require_principal` / `require_api_key`: devices are rejected even though
`authenticate` can resolve them. -/
def requireOperator (a : Option AuthCtx) : Option AuthCtx :=
  match a with
  | none => none
  | some x => if x.isDevice then none else some x

/-- `require_scope`: mobile-scope guard; operator credentials carry all mobile
scopes, devices only their normalized subset. -/
def requireScope (a : AuthCtx) (scope : String) : Bool :=
  isMobileScopeName scope && a.scopes.contains scope

theorem operator_rejects_device (d : AuthCtx) (h : d.isDevice = true) :
    requireOperator (some d) = none := by
  simp [requireOperator, h]

theorem operator_accepts_non_device (a : AuthCtx) (h : a.isDevice = false) :
    requireOperator (some a) = some a := by
  simp [requireOperator, h]

theorem scope_requires_mobile_name (a : AuthCtx) (scope : String)
    (h : requireScope a scope = true) : isMobileScopeName scope = true := by
  unfold requireScope at h
  exact (Bool.and_eq_true_iff.mp h).1

theorem scope_requires_membership (a : AuthCtx) (scope : String)
    (h : requireScope a scope = true) : a.scopes.contains scope = true := by
  unfold requireScope at h
  exact (Bool.and_eq_true_iff.mp h).2

theorem scope_missing_rejected (a : AuthCtx) (scope : String)
    (h : a.scopes.contains scope = false) : requireScope a scope = false := by
  unfold requireScope
  rw [h]
  simp

theorem operator_has_all_mobile_scopes (s : String)
    (h : s ∈ mobileScopes) : requireScope operatorAuth s = true := by
  unfold requireScope operatorAuth
  have hm : isMobileScopeName s = true := by
    unfold isMobileScopeName
    simpa using h
  simp [hm, h]

theorem normalized_device_scopes_subset_mobile (raw out : List String)
    (h : normalizeScopes raw = some out) :
    ∀ s ∈ out, requireScope { scopes := out, method := .device } s = true := by
  intro s hs
  have hm := normalizeScopes_subset raw out h s hs
  have hc : out.contains s = true := by
    simpa [List.contains_iff_mem] using hs
  unfold requireScope
  rw [hm, hc]
  rfl

-- ─── Local notch token ───────────────────────────────────────────────────────

def isNotchToken (expected presented : Option String) : Bool :=
  match expected, presented with
  | some e, some p => e != "" && p == e
  | _, _ => false

theorem notch_absent_expected_false (p : Option String) :
    isNotchToken none p = false := by
  cases p <;> rfl

theorem notch_absent_presented_false (e : Option String) :
    isNotchToken e none = false := by
  cases e <;> rfl

theorem notch_empty_expected_false (p : String) :
    isNotchToken (some "") (some p) = false := by
  simp [isNotchToken]

theorem notch_token_match_implies_equal (e p : String)
    (h : isNotchToken (some e) (some p) = true) : e ≠ "" ∧ p = e := by
  unfold isNotchToken at h
  simp only [Bool.and_eq_true_iff] at h
  exact ⟨by simpa using (bne_iff_ne.mp h.1), beq_iff_eq.mp h.2⟩

/-- `require_rpc_auth`: a valid notch header yields the local notch context;
otherwise an operator credential is required and device credentials are
rejected. -/
def notchAuth : AuthCtx :=
  { principal := "notch", scopes := mobileScopes, method := .notch }

def resolveRpcAuth (notchHeaderOk : Bool) (operatorCred : Option AuthCtx) : Option AuthCtx :=
  if notchHeaderOk then some notchAuth
  else requireOperator operatorCred

theorem rpc_auth_notch_header_wins (cred : Option AuthCtx) :
    resolveRpcAuth true cred = some notchAuth := by
  simp [resolveRpcAuth]

theorem rpc_auth_rejects_device (d : AuthCtx) (h : d.isDevice = true) :
    resolveRpcAuth false (some d) = none := by
  simp [resolveRpcAuth, requireOperator, h]

theorem rpc_auth_result_not_device (notchOk : Bool) (cred : Option AuthCtx)
    (a : AuthCtx) (h : resolveRpcAuth notchOk cred = some a) : a.isDevice = false := by
  unfold resolveRpcAuth at h
  by_cases hn : notchOk = true
  · rw [ite_eq_left hn] at h
    injection h with ha
    subst ha
    rfl
  · rw [ite_eq_right hn] at h
    unfold requireOperator at h
    cases cred with
    | none => simp at h
    | some x =>
        by_cases hd : x.isDevice = true
        · simp [hd] at h
        · have hdf : x.isDevice = false := boolFalse_of_not_true hd
          simp [hdf] at h
          rw [← h]
          exact hdf

-- ─── HTTP /rpc guards ────────────────────────────────────────────────────────

def httpTurnRejected (rawMethod : String) : Bool :=
  let m := if rawMethod == "session.prompt" then "prompt.submit" else rawMethod
  m == "prompt.submit" || m == "prompt.cancel" || m == "shutdown" || m == "initialize"

theorem http_prompt_submit_rejected : httpTurnRejected "prompt.submit" = true := rfl
theorem http_prompt_cancel_rejected : httpTurnRejected "prompt.cancel" = true := rfl
theorem http_prompt_alias_rejected : httpTurnRejected "session.prompt" = true := rfl
theorem http_shutdown_rejected : httpTurnRejected "shutdown" = true := rfl
theorem http_initialize_rejected : httpTurnRejected "initialize" = true := rfl

def remoteControlMethods : List String :=
  [ "agents.delete", "agents.save"
  , "auth.chatgpt.importCodex", "auth.chatgpt.login", "auth.chatgpt.logout"
  , "auth.copilot.importGh", "auth.copilot.login", "auth.copilot.logout"
  , "auth.grok.login", "auth.grok.logout"
  , "auth.hermes.setup", "auth.hermes.start", "auth.hermes.stop"
  , "auth.kiro.fallback", "auth.kiro.setup", "auth.kiro.start", "auth.kiro.stop"
  , "auth.opencode.login", "auth.opencode.logout"
  , "config.set"
  , "interop.disable", "interop.enable", "interop.run"
  , "mcp.configure", "mcp.connect", "mcp.disconnect"
  , "mcp.oauth.cancel", "mcp.oauth.forget", "mcp.oauth.open", "mcp.oauth.start"
  , "mcp.remove"
  , "mode.revoke", "mode.set", "nowplaying.command"
  , "providers.add", "providers.remove"
  , "runtime.selectWorkspace", "secrets.set"
  , "skills.curator", "skills.delete", "skills.learn", "skills.marketplace.install"
  , "workspace.open" ]

/-- `reject_remote_control_plane`: non-local gateways refuse control-plane
methods, except `host.*` for an OIDC identity when the operator explicitly
opts in. `secrets.*`/`config.*` remain refused even for that opt-in. -/
def remoteControlRejected (localOnly allowOidcHost isOidc : Bool) (method : String) : Bool :=
  if localOnly then false
  else
    let hostAllowed := allowOidcHost && isOidc && startsWithStr method "host."
    if hostAllowed then false
    else method ∈ remoteControlMethods || startsWithStr method "host." || startsWithStr method "secrets."

theorem local_gateway_never_remote_rejected (allowOidcHost isOidc : Bool) (method : String) :
    remoteControlRejected true allowOidcHost isOidc method = false := rfl

theorem config_set_rejected_remote (allowOidcHost isOidc : Bool) :
    remoteControlRejected false allowOidcHost isOidc "config.set" = true := by
  have h1 : startsWithStr "config.set" "host." = false := by decide
  have h2 : startsWithStr "config.set" "secrets." = false := by decide
  unfold remoteControlRejected
  simp [remoteControlMethods, h1, h2]

theorem secrets_set_rejected_even_with_host_optin (isOidc : Bool) :
    remoteControlRejected false true isOidc "secrets.set" = true := by
  have h1 : startsWithStr "secrets.set" "host." = false := by decide
  have h2 : startsWithStr "secrets.set" "secrets." = true := by decide
  unfold remoteControlRejected
  simp [remoteControlMethods, h1, h2]

theorem interop_run_rejected_remote (allowOidcHost isOidc : Bool) :
    remoteControlRejected false allowOidcHost isOidc "interop.run" = true := by
  have h1 : startsWithStr "interop.run" "host." = false := by decide
  have h2 : startsWithStr "interop.run" "secrets." = false := by decide
  unfold remoteControlRejected
  simp [remoteControlMethods, h1, h2]

theorem host_setup_rejected_without_optin (isOidc : Bool) :
    remoteControlRejected false false isOidc "host.setup" = true := by
  have h1 : startsWithStr "host.setup" "host." = true := by decide
  unfold remoteControlRejected
  simp [h1]

theorem host_setup_rejected_for_apikey_even_with_optin :
    remoteControlRejected false true false "host.setup" = true := by
  have h1 : startsWithStr "host.setup" "host." = true := by decide
  unfold remoteControlRejected
  simp [h1]

theorem host_setup_allowed_for_oidc_optin :
    remoteControlRejected false true true "host.setup" = false := by
  have h1 : startsWithStr "host.setup" "host." = true := by decide
  unfold remoteControlRejected
  simp [h1]

def oidcHostRejected (method : String) (isOidc allowOidcHost : Bool) : Bool :=
  isOidc && startsWithStr method "host." && !allowOidcHost

theorem oidc_host_requires_explicit_optin (method : String) (h : startsWithStr method "host." = true) :
    oidcHostRejected method true false = true := by
  simp [oidcHostRejected, h]

theorem oidc_host_allowed_when_opted_in (method : String) :
    oidcHostRejected method true true = false := by
  simp [oidcHostRejected]

theorem api_key_host_not_oidc_rejected (method : String) :
    oidcHostRejected method false false = false := by
  simp [oidcHostRejected]

/-- Notch-only routes from `rpc_dispatch`: resident/nowplaying/plan/mcp prefixes
go through the notch-local path; otherwise only resident-session reads and
question answers owned by the resident are accepted. -/
def notchPrefixAllowed (method : String) : Bool :=
  startsWithStr method "resident." || startsWithStr method "nowplaying." ||
    startsWithStr method "plan." || startsWithStr method "mcp."

def notchSessionRead (method : String) : Bool :=
  method == "session.history" || method == "approvals.list"

def notchOnlyAllowed (method : String) (approvalsOwnerOk sessionReadOk questionOk : Bool) : Bool :=
  if notchPrefixAllowed method then
    if method == "resident.approval.list" || method == "resident.approval.resolve" then
      approvalsOwnerOk
    else true
  else if notchSessionRead method then sessionReadOk
  else if method == "question.answer" then questionOk
  else false

theorem notch_only_resident_methods_allowed (method : String)
    (h : startsWithStr method "resident." = true) :
    notchOnlyAllowed method true true true = true := by
  unfold notchOnlyAllowed notchPrefixAllowed
  simp [h]

theorem notch_only_generic_method_rejected (method : String)
    (hPrefix : notchPrefixAllowed method = false)
    (hSession : notchSessionRead method = false)
    (hQuestion : method ≠ "question.answer") :
    notchOnlyAllowed method true true true = false := by
  unfold notchOnlyAllowed
  simp [hPrefix, hSession, hQuestion]

def notchForbiddenMethods : List String :=
  [ "config.set", "secrets.set", "secrets.clear", "host.setup", "host.credentials"
  , "interop.run", "providers.add", "providers.remove", "workspace.open"
  , "skills.delete", "agents.save", "agents.delete", "prompt.submit", "prompt.cancel"
  , "shutdown", "initialize" ]

theorem notch_forbidden_methods_rejected :
    notchForbiddenMethods.all (fun m => !notchOnlyAllowed m true true true) = true := by
  decide

theorem notch_only_approvals_require_owner :
    notchOnlyAllowed "resident.approval.resolve" false true true = false := by
  decide

theorem notch_only_approvals_owned_allowed :
    notchOnlyAllowed "resident.approval.resolve" true true true = true := by
  decide

theorem notch_only_session_read_requires_owner :
    notchOnlyAllowed "session.history" true false false = false := by
  decide

theorem notch_only_question_requires_owner :
    notchOnlyAllowed "question.answer" true true false = false := by
  decide

-- ─── Rate limiting (sliding window) ─────────────────────────────────────────

structure Bucket where
  times : List Nat := []
  deriving DecidableEq, Repr

def activeTimes (now : Nat) (times : List Nat) : List Nat :=
  times.filter (fun x => now < x + 60)

/-- Sliding-window consume step matching `RateLimitMiddleware._consume`:
active timestamps are those with age < 60; reject at `limit`; limit 0 is
unlimited and leaves the bucket untouched. -/
def rateStep (limit now : Nat) (b : Bucket) : Bucket × Bool :=
  if limit = 0 then (b, true)
  else if (activeTimes now b.times).length ≥ limit then
    ({ times := activeTimes now b.times }, false)
  else
    ({ times := activeTimes now b.times ++ [now] }, true)

theorem rate_limit_zero_unlimited (now : Nat) (b : Bucket) :
    rateStep 0 now b = (b, true) := by
  simp [rateStep]

theorem rate_step_rejects_at_limit (limit now : Nat) (b : Bucket) (h : limit ≠ 0)
    (hlen : (activeTimes now b.times).length ≥ limit) :
    (rateStep limit now b).2 = false ∧
      (rateStep limit now b).1.times = activeTimes now b.times := by
  unfold rateStep
  rw [ite_eq_right h]
  rw [ite_eq_left hlen]
  exact ⟨rfl, rfl⟩

theorem rate_step_accepts_below_limit (limit now : Nat) (b : Bucket) (h : limit ≠ 0)
    (hlen : (activeTimes now b.times).length < limit) :
    (rateStep limit now b).2 = true ∧
      (rateStep limit now b).1.times = activeTimes now b.times ++ [now] := by
  unfold rateStep
  rw [ite_eq_right h]
  have hnotGe : ¬ (activeTimes now b.times).length ≥ limit := by omega
  rw [ite_eq_right hnotGe]
  exact ⟨rfl, rfl⟩

theorem rate_step_accepted_within_limit (limit now : Nat) (b : Bucket)
    (h : limit ≠ 0) (hlen : (activeTimes now b.times).length < limit) :
    (rateStep limit now b).1.times.length ≤ limit := by
  have hres := rate_step_accepts_below_limit limit now b h hlen
  rw [hres.2, List.length_append, List.length_singleton]
  omega

def effectiveBudget (defaultLimit localLimit : Nat) (isNotch : Bool) : Nat :=
  if isNotch then localLimit else defaultLimit

theorem notch_budget_is_local (d l : Nat) : effectiveBudget d l true = l := rfl
theorem operator_budget_is_default (d l : Nat) : effectiveBudget d l false = d := rfl

-- ─── Usage, token reservation, and repair budget arithmetic ─────────────────

def checkRequestLimit (requests requestLimit : Nat) : Bool :=
  if requestLimit = 0 then true else decide (requests + 1 ≤ requestLimit)

def checkTokenLimit (tokens reservation tokenLimit : Nat) : Bool :=
  if tokenLimit = 0 then true else decide (tokens + reservation ≤ tokenLimit)

theorem request_limit_zero_unlimited (requests : Nat) :
    checkRequestLimit requests 0 = true := rfl

theorem token_limit_zero_unlimited (tokens reservation : Nat) :
    checkTokenLimit tokens reservation 0 = true := rfl

theorem request_limit_accept_bound (requests requestLimit : Nat)
    (hLimit : requestLimit ≠ 0) (h : checkRequestLimit requests requestLimit = true) :
    requests + 1 ≤ requestLimit := by
  unfold checkRequestLimit at h
  rw [ite_eq_right hLimit] at h
  exact of_decide_eq_true h

theorem request_limit_rejects_over_budget (requests requestLimit : Nat)
    (hLimit : requestLimit ≠ 0) (h : requests + 1 > requestLimit) :
    checkRequestLimit requests requestLimit = false := by
  unfold checkRequestLimit
  have hle : ¬ requests + 1 ≤ requestLimit := by omega
  rw [ite_eq_right hLimit]
  simp [hle]

theorem token_limit_accept_bound (tokens reservation tokenLimit : Nat)
    (hLimit : tokenLimit ≠ 0) (h : checkTokenLimit tokens reservation tokenLimit = true) :
    tokens + reservation ≤ tokenLimit := by
  unfold checkTokenLimit at h
  rw [ite_eq_right hLimit] at h
  exact of_decide_eq_true h

theorem token_limit_rejects_over_budget (tokens reservation tokenLimit : Nat)
    (hLimit : tokenLimit ≠ 0) (h : tokens + reservation > tokenLimit) :
    checkTokenLimit tokens reservation tokenLimit = false := by
  unfold checkTokenLimit
  have hle : ¬ tokens + reservation ≤ tokenLimit := by omega
  rw [ite_eq_right hLimit]
  simp [hle]

theorem token_budget_step_preserves_bound (tokens r1 r2 limit : Nat)
    (hLimit : limit ≠ 0)
    (h1 : checkTokenLimit tokens r1 limit = true)
    (h2 : checkTokenLimit (tokens + r1) r2 limit = true) :
    tokens + r1 ≤ limit ∧ tokens + r1 + r2 ≤ limit := by
  have hb1 := token_limit_accept_bound tokens r1 limit hLimit h1
  have hb2 := token_limit_accept_bound (tokens + r1) r2 limit hLimit h2
  exact ⟨hb1, hb2⟩

def checkBudget (requests tokens reservation requestLimit tokenLimit : Nat) : Bool :=
  checkRequestLimit requests requestLimit && checkTokenLimit tokens reservation tokenLimit

theorem budget_accept_both_bounds (requests tokens reservation requestLimit tokenLimit : Nat)
    (hReq : requestLimit ≠ 0) (hTok : tokenLimit ≠ 0)
    (h : checkBudget requests tokens reservation requestLimit tokenLimit = true) :
    requests + 1 ≤ requestLimit ∧ tokens + reservation ≤ tokenLimit := by
  unfold checkBudget at h
  simp only [Bool.and_eq_true_iff] at h
  exact ⟨request_limit_accept_bound requests requestLimit hReq h.1,
    token_limit_accept_bound tokens reservation tokenLimit hTok h.2⟩

/-- Conservative estimate model (`usage._estimate_tokens`):
`max(1, (prompt + visual) * 1.2 + 16 + max_tokens)` with integer `1.2`
modeled as `12/10` (floor). -/
def estimateTokens (promptTokens visualTokens maxTokens : Nat) : Nat :=
  max 1 (((promptTokens + visualTokens) * 12) / 10 + 16 + maxTokens)

theorem estimateTokens_reserves_at_least_completion (p v m : Nat) :
    m + 16 ≤ estimateTokens p v m := by
  unfold estimateTokens
  have h1 : m + 16 ≤ ((p + v) * 12) / 10 + 16 + m := by omega
  exact Nat.le_trans h1 (Nat.le_max_right 1 _)

theorem estimateTokens_positive (p v m : Nat) : 1 ≤ estimateTokens p v m :=
  Nat.le_max_left 1 _

/-- `normalize prompt tokens = uncached + cache_read + cache_write`; cache-absent
responses fall back to the whole prompt as uncached (upper bound). -/
def normalizePromptTokens (uncached cacheRead cacheWrite : Nat) : Nat :=
  uncached + cacheRead + cacheWrite

theorem normalized_prompt_ge_uncached (u r w : Nat) : u ≤ normalizePromptTokens u r w := by
  unfold normalizePromptTokens; omega

theorem cache_absent_is_upper_bound_for_cache_read (u w : Nat) :
    normalizePromptTokens u 0 w = u + w := by
  unfold normalizePromptTokens; omega

/-- Repair token pressure in thousandths (0..1000), matching
`token_budget.repair_token_pressure` for repair turns with a nonzero budget;
non-repair/disabled budgets stay 0. -/
def pressureMilli (total budget : Nat) (repair : Bool) : Nat :=
  if !repair then 0
  else if budget = 0 then 0
  else min 1000 (total * 1000 / budget)

theorem pressure_bounded (total budget : Nat) (repair : Bool) :
    pressureMilli total budget repair ≤ 1000 := by
  unfold pressureMilli
  split
  · omega
  · split
    · omega
    · exact Nat.min_le_left 1000 (total * 1000 / budget)

theorem pressure_disabled_zero (total budget : Nat) :
    pressureMilli total budget false = 0 := rfl

/-- Repair token budget exceeded predicate; false for non-repair turns and when
the budget is disabled (0). -/
def repairBudgetExceeded (total budget : Nat) (repair : Bool) : Bool :=
  repair && (if budget = 0 then false else decide (total ≥ budget))

theorem repair_exceeded_false_disabled (total budget : Nat) :
    repairBudgetExceeded total budget false = false := rfl

theorem repair_exceeded_false_zero_budget (total : Nat) :
    repairBudgetExceeded total 0 true = false := by
  simp [repairBudgetExceeded]

theorem repair_exceeded_iff (total budget : Nat) (repair : Bool)
    (hRepair : repair = true) (hBudget : budget ≠ 0) :
    repairBudgetExceeded total budget repair = true ↔ total ≥ budget := by
  unfold repairBudgetExceeded
  rw [hRepair]
  simp [hBudget, decide_eq_true_eq]

theorem repair_exceeded_monotone (total1 total2 budget : Nat) (repair : Bool)
    (hle : total1 ≤ total2)
    (h : repairBudgetExceeded total1 budget repair = true) :
    repairBudgetExceeded total2 budget repair = true := by
  unfold repairBudgetExceeded at *
  rw [Bool.and_eq_true_iff] at h
  obtain ⟨hr, hrest⟩ := h
  rw [Bool.and_eq_true_iff]
  refine ⟨hr, ?_⟩
  by_cases hb : budget = 0
  · rw [ite_eq_left hb] at hrest
    simp at hrest
  · rw [ite_eq_right hb] at hrest
    have hge' : total1 ≥ budget := of_decide_eq_true hrest
    have hge : total2 ≥ budget := by omega
    rw [ite_eq_right hb]
    rw [decide_eq_true_eq]
    exact hge

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def validDeviceToken : List Char :=
  ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "_" ++ String.ofList (List.replicate 32 'A')).toList

private def shortDeviceToken : List Char :=
  ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "_" ++ String.ofList (List.replicate 31 'A')).toList

#guard isDeviceTokenChars validDeviceToken == true
#guard isDeviceTokenChars shortDeviceToken == false
#guard isDeviceTokenChars ("mdc_" ++ String.ofList (List.replicate 16 'a') ++ "x" ++ String.ofList (List.replicate 32 'A')).toList == false
#guard isDeviceTokenChars ("mdc_" ++ String.ofList (List.replicate 16 'A') ++ "_" ++ String.ofList (List.replicate 32 'A')).toList == false
#guard normalizeScopes ["chat", "approve"] == some ["chat", "approve"]
#guard normalizeScopes [] == none
#guard normalizeScopes ["host"] == none
#guard normalizeScopes ["chat", "superuser"] == none
#guard isNotchToken (some "tok") (some "tok") == true
#guard isNotchToken (some "tok") (some "nope") == false
#guard isNotchToken none (some "tok") == false
#guard resolveRpcAuth false (some { principal := "phone", scopes := ["chat"], method := .device, deviceId := some "d1" }) == none
#guard resolveRpcAuth false (some operatorAuth) == some operatorAuth
#guard resolveRpcAuth true none == some notchAuth
#guard httpTurnRejected "session.prompt" == true
#guard remoteControlRejected false false false "config.set" == true
#guard remoteControlRejected false true true "secrets.set" == true
#guard remoteControlRejected false true true "host.setup" == false
#guard remoteControlRejected true false false "config.set" == false
#guard oidcHostRejected "host.setup" true false == true
#guard notchOnlyAllowed "resident.status" false false false == true
#guard notchOnlyAllowed "resident.approval.resolve" false true true == false
#guard notchOnlyAllowed "config.set" true true true == false
#guard notchOnlyAllowed "session.history" true false true == false
#guard rateStep 0 100 { times := [1, 2, 3] } == ({ times := [1, 2, 3] }, true)
#guard (rateStep 2 100 { times := [50, 60] }).2 == false
#guard (rateStep 2 100 { times := [50, 60] }).1 == { times := [50, 60] }
#guard (rateStep 2 100 { times := [10, 20] }).1 == { times := [100] }
#guard checkRequestLimit 4 5 == true
#guard checkRequestLimit 5 5 == false
#guard checkRequestLimit 999 0 == true
#guard checkTokenLimit 100 50 150 == true
#guard checkTokenLimit 101 50 150 == false
#guard checkTokenLimit 999 50 0 == true
#guard checkBudget 4 100 50 5 150 == true
#guard estimateTokens 0 0 10 == 26
#guard pressureMilli 75 100 true == 750
#guard pressureMilli 150 100 true == 1000
#guard pressureMilli 50 100 false == 0
#guard repairBudgetExceeded 100 100 true == true
#guard repairBudgetExceeded 99 100 true == false
#guard repairBudgetExceeded 100 0 true == false

end MachinaVerification.Auth
