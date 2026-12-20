import MachinaVerification.Basic

/-!
# Private resident boundaries (Maki): budgets, channels, receipts, vault, approvals

Pure deterministic models of the kernels in:
- `machina/resident/budgets.py` (daily token/cost/action/storage envelopes,
  denial ordering, cooldown, pause/vault gates, charging)
- `machina/resident/channels/policy.py` (pairing single-use/binding/expiry/
  revocation, capability-separated read/prompt/approve scopes, replay
  idempotency, rate/size bounds, human-only approval principals)
- `machina/resident/receipts.py` (append-only chain links, mandatory limits
  disclosure, redaction disclosure, honest signed-local vs unsigned-local
  provenance, tamper evidence modulo hash collisions)
- `machina/resident/vault.py` (key-state gates: locked/corrupt/permission/
  uninitialized deny access; all-or-nothing delete that clears data and key;
  retention keep/expiry; storage limits)
- `machina/resident/voice.py` (push-to-talk gating, permission states,
  privacy indicator, reduced-motion waveform, text-only fallback)

PostgreSQL transactions/locks, asyncpg, filesystem permissions/symlinks,
AES-256-GCM/SHA-256/Ed25519 primitives, HMAC, network transports, Swift
AVSpeech/Apple Speech, and browser Web Speech are runtime boundaries exercised
by conformance fixtures and repository tests; no full-program proof is claimed.
-/

namespace MachinaVerification.PrivateResident

-- ─── Budget envelopes and denial ordering ───────────────────────────────────

structure BudgetLimits where
  dailyTokens : Nat
  dailyCostMicros : Nat
  dailyActions : Nat
  dailyStorageBytes : Nat
  deriving DecidableEq, Repr

structure BudgetUsage where
  tokens : Nat
  costMicros : Nat
  actions : Nat
  storageBytes : Nat
  deriving DecidableEq, Repr

structure BudgetRequest where
  tokens : Nat
  costMicros : Nat
  actions : Nat
  storageBytes : Nat
  actionKey : String := ""
  deriving DecidableEq, Repr

inductive BudgetDenial where
  | ok
  | residentPaused
  | budgetDisabled
  | vaultUnavailable
  | cooldownActive
  | tokenBudgetExhausted
  | costBudgetExhausted
  | actionBudgetExhausted
  | storageBudgetExhausted
  deriving DecidableEq, Repr

/-- All four daily dimensions fit within the envelope. -/
def budgetFits (l : BudgetLimits) (u : BudgetUsage) (r : BudgetRequest) : Bool :=
  (u.tokens + r.tokens <= l.dailyTokens) &&
  (u.costMicros + r.costMicros <= l.dailyCostMicros) &&
  (u.actions + r.actions <= l.dailyActions) &&
  (u.storageBytes + r.storageBytes <= l.dailyStorageBytes)

def cooldownHolds (r : BudgetRequest) : Bool :=
  decide (r.actions > 0) && (r.actionKey.isEmpty = false)

/-- Fixed-order denial reason mirroring `budgets.denial_reason`. -/
def budgetDenial (l : BudgetLimits) (u : BudgetUsage) (r : BudgetRequest)
    (enabled : Bool) (cooldownActive : Bool) (paused : Bool) (vaultReady : Bool) : BudgetDenial :=
  if paused = true then .residentPaused
  else if enabled = false then .budgetDisabled
  else if vaultReady = false then .vaultUnavailable
  else if cooldownActive = true && cooldownHolds r = true then .cooldownActive
  else if u.tokens + r.tokens > l.dailyTokens then .tokenBudgetExhausted
  else if u.costMicros + r.costMicros > l.dailyCostMicros then .costBudgetExhausted
  else if u.actions + r.actions > l.dailyActions then .actionBudgetExhausted
  else if u.storageBytes + r.storageBytes > l.dailyStorageBytes then .storageBudgetExhausted
  else .ok

def applyBudgetCharge (u : BudgetUsage) (r : BudgetRequest) : BudgetUsage :=
  { tokens := u.tokens + r.tokens
    costMicros := u.costMicros + r.costMicros
    actions := u.actions + r.actions
    storageBytes := u.storageBytes + r.storageBytes }

theorem budgetDenial_paused (l : BudgetLimits) (u : BudgetUsage) (r : BudgetRequest)
    (en cd vr : Bool) :
    budgetDenial l u r en cd true vr = .residentPaused := by
  simp [budgetDenial]

theorem budgetDenial_disabled (l : BudgetLimits) (u : BudgetUsage) (r : BudgetRequest)
    (cd vr : Bool) :
    budgetDenial l u r false cd false vr = .budgetDisabled := by
  simp [budgetDenial]

theorem budgetDenial_vault_unavailable (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (cd : Bool) :
    budgetDenial l u r true cd false false = .vaultUnavailable := by
  simp [budgetDenial]

theorem budgetDenial_cooldown (l : BudgetLimits) (u : BudgetUsage) (r : BudgetRequest)
    (hkey : r.actionKey.isEmpty = false) (hact : r.actions > 0) :
    budgetDenial l u r true true false true = .cooldownActive := by
  have hc : cooldownHolds r = true := by simp [cooldownHolds, hkey, hact]
  simp [budgetDenial, hc]

theorem budgetDenial_token_exhausted (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : u.tokens + r.tokens > l.dailyTokens) :
    budgetDenial l u r true false false true = .tokenBudgetExhausted := by
  simp [budgetDenial, h]

theorem budgetDenial_cost_exhausted (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (htok : ¬ u.tokens + r.tokens > l.dailyTokens)
    (hcost : u.costMicros + r.costMicros > l.dailyCostMicros) :
    budgetDenial l u r true false false true = .costBudgetExhausted := by
  have htokF : (u.tokens + r.tokens > l.dailyTokens) = false := by
    simp [show u.tokens + r.tokens ≤ l.dailyTokens by omega]
  simp [budgetDenial, htokF, hcost]

theorem budgetDenial_action_exhausted (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (htok : u.tokens + r.tokens <= l.dailyTokens)
    (hcost : u.costMicros + r.costMicros <= l.dailyCostMicros)
    (hact : u.actions + r.actions > l.dailyActions) :
    budgetDenial l u r true false false true = .actionBudgetExhausted := by
  have htokF : (u.tokens + r.tokens > l.dailyTokens) = false := by
    simp [show u.tokens + r.tokens ≤ l.dailyTokens by omega]
  have hcostF : (u.costMicros + r.costMicros > l.dailyCostMicros) = false := by
    simp [show u.costMicros + r.costMicros ≤ l.dailyCostMicros by omega]
  simp [budgetDenial, htokF, hcostF, hact]

theorem budgetDenial_storage_exhausted (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (htok : u.tokens + r.tokens <= l.dailyTokens)
    (hcost : u.costMicros + r.costMicros <= l.dailyCostMicros)
    (hact : u.actions + r.actions <= l.dailyActions)
    (hstor : u.storageBytes + r.storageBytes > l.dailyStorageBytes) :
    budgetDenial l u r true false false true = .storageBudgetExhausted := by
  have htokF : (u.tokens + r.tokens > l.dailyTokens) = false := by
    simp [show u.tokens + r.tokens ≤ l.dailyTokens by omega]
  have hcostF : (u.costMicros + r.costMicros > l.dailyCostMicros) = false := by
    simp [show u.costMicros + r.costMicros ≤ l.dailyCostMicros by omega]
  have hactF : (u.actions + r.actions > l.dailyActions) = false := by
    simp [show u.actions + r.actions ≤ l.dailyActions by omega]
  simp [budgetDenial, htokF, hcostF, hactF, hstor]

theorem budgetDenial_ok_no_token_overflow (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : budgetDenial l u r true false false true = .ok) :
    ¬ u.tokens + r.tokens > l.dailyTokens := by
  intro hgt
  simp [budgetDenial, hgt] at h

theorem budgetDenial_ok_no_cost_overflow (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : budgetDenial l u r true false false true = .ok) :
    ¬ u.costMicros + r.costMicros > l.dailyCostMicros := by
  intro hgt
  by_cases ht : u.tokens + r.tokens > l.dailyTokens
  · simp [budgetDenial, ht] at h
  · have htF : (u.tokens + r.tokens > l.dailyTokens) = false := by simp [ht]
    simp [budgetDenial, htF, hgt] at h

theorem budgetDenial_ok_no_action_overflow (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : budgetDenial l u r true false false true = .ok) :
    ¬ u.actions + r.actions > l.dailyActions := by
  intro hgt
  by_cases ht : u.tokens + r.tokens > l.dailyTokens
  · simp [budgetDenial, ht] at h
  · have htF : (u.tokens + r.tokens > l.dailyTokens) = false := by simp [ht]
    by_cases hc : u.costMicros + r.costMicros > l.dailyCostMicros
    · simp [budgetDenial, htF, hc] at h
    · have hcF : (u.costMicros + r.costMicros > l.dailyCostMicros) = false := by simp [hc]
      simp [budgetDenial, htF, hcF, hgt] at h

theorem budgetDenial_ok_no_storage_overflow (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : budgetDenial l u r true false false true = .ok) :
    ¬ u.storageBytes + r.storageBytes > l.dailyStorageBytes := by
  intro hgt
  by_cases ht : u.tokens + r.tokens > l.dailyTokens
  · simp [budgetDenial, ht] at h
  · have htF : (u.tokens + r.tokens > l.dailyTokens) = false := by simp [ht]
    by_cases hc : u.costMicros + r.costMicros > l.dailyCostMicros
    · simp [budgetDenial, htF, hc] at h
    · have hcF : (u.costMicros + r.costMicros > l.dailyCostMicros) = false := by simp [hc]
      by_cases ha : u.actions + r.actions > l.dailyActions
      · simp [budgetDenial, htF, hcF, ha] at h
      · have haF : (u.actions + r.actions > l.dailyActions) = false := by simp [ha]
        simp [budgetDenial, htF, hcF, haF, hgt] at h

theorem budgetDenial_ok_implies_fits (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : budgetDenial l u r true false false true = .ok) :
    budgetFits l u r = true := by
  have htok : u.tokens + r.tokens <= l.dailyTokens := by
    have := budgetDenial_ok_no_token_overflow l u r h; omega
  have hcost : u.costMicros + r.costMicros <= l.dailyCostMicros := by
    have := budgetDenial_ok_no_cost_overflow l u r h; omega
  have hact : u.actions + r.actions <= l.dailyActions := by
    have := budgetDenial_ok_no_action_overflow l u r h; omega
  have hstor : u.storageBytes + r.storageBytes <= l.dailyStorageBytes := by
    have := budgetDenial_ok_no_storage_overflow l u r h; omega
  simp [budgetFits, htok, hcost, hact, hstor]

theorem budgetFits_implies_denial_ok (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : budgetFits l u r = true) :
    budgetDenial l u r true false false true = .ok := by
  simp only [budgetFits, Bool.and_eq_true] at h
  rcases h with ⟨⟨⟨htok, hcost⟩, hact⟩, hstor⟩
  have htokP : u.tokens + r.tokens <= l.dailyTokens := by simpa using htok
  have hcostP : u.costMicros + r.costMicros <= l.dailyCostMicros := by simpa using hcost
  have hactP : u.actions + r.actions <= l.dailyActions := by simpa using hact
  have hstorP : u.storageBytes + r.storageBytes <= l.dailyStorageBytes := by simpa using hstor
  have htok' : ¬ u.tokens + r.tokens > l.dailyTokens := by omega
  have hcost' : ¬ u.costMicros + r.costMicros > l.dailyCostMicros := by omega
  have hact' : ¬ u.actions + r.actions > l.dailyActions := by omega
  have hstor' : ¬ u.storageBytes + r.storageBytes > l.dailyStorageBytes := by omega
  simp [budgetDenial, htok', hcost', hact', hstor']

theorem budget_charge_monotone (u : BudgetUsage) (r : BudgetRequest) :
    u.tokens <= (applyBudgetCharge u r).tokens ∧
    u.costMicros <= (applyBudgetCharge u r).costMicros ∧
    u.actions <= (applyBudgetCharge u r).actions ∧
    u.storageBytes <= (applyBudgetCharge u r).storageBytes := by
  simp [applyBudgetCharge]

theorem budget_charge_exhausts_tokens (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (h : u.tokens + r.tokens > l.dailyTokens) :
    budgetFits l (applyBudgetCharge u r)
      { tokens := 1, costMicros := 0, actions := 0, storageBytes := 0 } = false := by
  have hle : ¬ (applyBudgetCharge u r).tokens + 1 <= l.dailyTokens := by
    simp [applyBudgetCharge]
    omega
  simp [budgetFits, hle]

theorem budget_paused_never_admits (l : BudgetLimits) (u : BudgetUsage)
    (r : BudgetRequest) (en cd vr : Bool) :
    budgetDenial l u r en cd true vr ≠ .ok := by
  simp [budgetDenial]

-- ─── Channel scopes, pairing, replay, approval principals ───────────────────

inductive ChannelScope where
  | read
  | prompt
  | approve
  deriving DecidableEq, Repr

inductive ChannelAction where
  | status
  | receipts
  | help
  | prompt
  | approve
  | deny
  | approvals
  | grant
  | grantRevoke
  | budgetSet
  | widenScope
  | kill
  | vaultExport
  | vaultDelete
  | channelCreate
  | pairingCreate
  | rotateKey
  | unknown
  deriving DecidableEq, Repr

def isPrivilegedAction (a : ChannelAction) : Bool :=
  match a with
  | .grant | .grantRevoke | .budgetSet | .widenScope | .kill | .vaultExport
  | .vaultDelete | .channelCreate | .pairingCreate | .rotateKey | .unknown => true
  | _ => false

/-- Capability separation: each action needs exactly one scope; privileged
actions are never authorized by any channel scope. -/
def scopeAllows (s : ChannelScope) (a : ChannelAction) : Bool :=
  match a with
  | .status | .receipts | .help => s == .read
  | .prompt => s == .prompt
  | .approve | .deny | .approvals => s == .approve
  | _ => false

def channelAllows (scopes : List ChannelScope) (a : ChannelAction) : Bool :=
  scopes.any (fun s => scopeAllows s a)

theorem scopeAllows_privileged_false (s : ChannelScope) (a : ChannelAction)
    (h : isPrivilegedAction a = true) : scopeAllows s a = false := by
  cases a <;> simp [isPrivilegedAction, scopeAllows] at h ⊢

theorem channelAllows_privileged_false (scopes : List ChannelScope) (a : ChannelAction)
    (h : isPrivilegedAction a = true) : channelAllows scopes a = false := by
  unfold channelAllows
  have hnone : ∀ s ∈ scopes, scopeAllows s a = false := by
    intro s _; exact scopeAllows_privileged_false s a h
  induction scopes with
  | nil => rfl
  | cons x xs ih =>
      have hx := hnone x (by simp)
      have hxs : ∀ s ∈ xs, scopeAllows s a = false := by
        intro s hs; exact hnone s (by simp [hs])
      simp [List.any_cons, hx, ih hxs]

theorem channel_scope_separation_read :
    channelAllows [.read] .prompt = false ∧ channelAllows [.read] .approve = false ∧
    channelAllows [.read] .status = true := by
  simp [channelAllows, scopeAllows]

theorem channel_prompt_scope_never_approves :
    channelAllows [.prompt] .approve = false ∧ channelAllows [.prompt] .deny = false ∧
    channelAllows [.prompt] .status = false ∧ channelAllows [.prompt] .prompt = true := by
  simp [channelAllows, scopeAllows]

theorem channel_approve_scope_never_prompts :
    channelAllows [.approve] .prompt = false ∧ channelAllows [.approve] .status = false ∧
    channelAllows [.approve] .approve = true := by
  simp [channelAllows, scopeAllows]

theorem channel_never_grants (scopes : List ChannelScope) :
    channelAllows scopes .grant = false :=
  channelAllows_privileged_false scopes .grant rfl

theorem channel_never_changes_budget (scopes : List ChannelScope) :
    channelAllows scopes .budgetSet = false :=
  channelAllows_privileged_false scopes .budgetSet rfl

theorem channel_never_widens_scope (scopes : List ChannelScope) :
    channelAllows scopes .widenScope = false :=
  channelAllows_privileged_false scopes .widenScope rfl

theorem channel_never_exports_vault (scopes : List ChannelScope) :
    channelAllows scopes .vaultExport = false :=
  channelAllows_privileged_false scopes .vaultExport rfl

theorem channel_never_kills (scopes : List ChannelScope) :
    channelAllows scopes .kill = false :=
  channelAllows_privileged_false scopes .kill rfl

structure Pairing where
  channelActive : Bool
  revoked : Bool
  expired : Bool
  used : Bool
  senderMatches : Bool
  deriving DecidableEq, Repr

def pairingRedeemable (p : Pairing) : Bool :=
  p.channelActive = true && p.revoked = false && p.expired = false &&
    p.used = false && p.senderMatches = true

def redeemPairing (p : Pairing) : Option Pairing :=
  if pairingRedeemable p = true then some { p with used := true } else none

theorem redeemPairing_some_marks_used (p p' : Pairing)
    (h : redeemPairing p = some p') : p'.used = true := by
  unfold redeemPairing at h
  split at h
  · injection h with hp'
    simp [← hp']
  · simp at h

theorem pairing_single_use (p p' : Pairing)
    (h : redeemPairing p = some p') : redeemPairing p' = none := by
  have hused := redeemPairing_some_marks_used p p' h
  simp [redeemPairing, pairingRedeemable, hused]

theorem pairing_revoked_denied (p : Pairing) (h : p.revoked = true) :
    redeemPairing p = none := by
  simp [redeemPairing, pairingRedeemable, h]

theorem pairing_expired_denied (p : Pairing) (h : p.expired = true) :
    redeemPairing p = none := by
  simp [redeemPairing, pairingRedeemable, h]

theorem pairing_inactive_channel_denied (p : Pairing) (h : p.channelActive = false) :
    redeemPairing p = none := by
  simp [redeemPairing, pairingRedeemable, h]

theorem pairing_wrong_sender_denied (p : Pairing) (h : p.senderMatches = false) :
    redeemPairing p = none := by
  simp [redeemPairing, pairingRedeemable, h]

theorem pairing_used_denied (p : Pairing) (h : p.used = true) :
    redeemPairing p = none := by
  simp [redeemPairing, pairingRedeemable, h]

/-- Replaying an already-seen external id never re-executes the action. -/
def processInboundOnce (seen : Bool) (executed : Nat) : Nat :=
  if seen = true then executed else executed + 1

theorem replay_does_not_reexecute (executed : Nat) :
    processInboundOnce true executed = executed := by
  simp [processInboundOnce]

theorem fresh_message_executes_once (executed : Nat) :
    processInboundOnce false executed = executed + 1 := by
  simp [processInboundOnce]

def rateLimitOk (recent limit : Nat) : Bool := decide (recent <= limit)

theorem rate_limit_denies_over (recent limit : Nat) (h : ¬ recent <= limit) :
    rateLimitOk recent limit = false := by
  simp [rateLimitOk, h]

def messageSizeOk (bodyBytes textBytes maxBytes : Nat) : Bool :=
  decide (bodyBytes <= maxBytes) && decide (textBytes <= maxBytes)

theorem oversized_body_denied (b t m : Nat) (h : b > m) : messageSizeOk b t m = false := by
  simp [messageSizeOk, show ¬ b <= m by omega]

theorem oversized_text_denied (b t m : Nat) (h : t > m) : messageSizeOk b t m = false := by
  simp [messageSizeOk, show ¬ t <= m by omega]

inductive Principal where
  | humanOperator
  | pairedChannelHuman
  | residentAgent
  | modelPolicy
  deriving DecidableEq, Repr

def isHumanPrincipal (p : Principal) : Bool :=
  match p with
  | .humanOperator => true
  | .pairedChannelHuman => true
  | .residentAgent => false
  | .modelPolicy => false

/-- Irreversible outbound sends require an explicit human approval for the
exact action digest. -/
def outboundSendAuthorized (approved exactDigest : Bool) (p : Principal) : Bool :=
  approved = true && exactDigest = true && isHumanPrincipal p = true

theorem irreversible_send_requires_human (approved exactDigest : Bool) (p : Principal)
    (h : outboundSendAuthorized approved exactDigest p = true) : isHumanPrincipal p = true := by
  simp only [outboundSendAuthorized, Bool.and_eq_true] at h
  exact of_decide_eq_true h.2

theorem resident_cannot_self_approve_send (approved : Bool) :
    outboundSendAuthorized approved true .residentAgent = false := by
  simp [outboundSendAuthorized, isHumanPrincipal]

theorem model_policy_cannot_approve_send (approved : Bool) :
    outboundSendAuthorized approved true .modelPolicy = false := by
  simp [outboundSendAuthorized, isHumanPrincipal]

theorem wrong_digest_never_sends (approved : Bool) (p : Principal) :
    outboundSendAuthorized approved false p = false := by
  simp [outboundSendAuthorized]

theorem human_send_requires_approval (exactDigest : Bool) (p : Principal)
    (h : outboundSendAuthorized false exactDigest p = true) : False := by
  simp [outboundSendAuthorized] at h

-- ─── Receipts: chain links, limits disclosure, redaction, provenance ────────

inductive ProvenanceLabel where
  | unsignedLocal
  | signedLocal
  deriving DecidableEq, Repr

structure ReceiptLink where
  seq : Nat
  prevHash : Nat
  payloadHash : Nat
  chainHash : Nat
  signature : Option Nat
  label : ProvenanceLabel
  limitsDisclosed : List String
  redacted : Bool
  bodyOmitted : Bool
  deriving DecidableEq, Repr

def linkHash (prev payload : Nat) : Nat := prev + payload

def provenanceHonest (label : ProvenanceLabel) (signature : Option Nat) : Bool :=
  match label, signature with
  | .signedLocal, some _ => true
  | .signedLocal, none => false
  | .unsignedLocal, none => true
  | .unsignedLocal, some _ => false

def validReceipt (r : ReceiptLink) : Bool :=
  (!r.limitsDisclosed.isEmpty) && r.redacted = true &&
  r.bodyOmitted = true && (r.chainHash == linkHash r.prevHash r.payloadHash) &&
  provenanceHonest r.label r.signature

def appendReceipt (prev : ReceiptLink) (seq payloadHash : Nat)
    (signature : Option Nat) (label : ProvenanceLabel) (limits : List String) : ReceiptLink :=
  { seq := seq
    prevHash := prev.chainHash
    payloadHash := payloadHash
    chainHash := linkHash prev.chainHash payloadHash
    signature := signature
    label := label
    limitsDisclosed := limits
    redacted := true
    bodyOmitted := true }

theorem validReceipt_requires_limits (r : ReceiptLink)
    (h : validReceipt r = true) : r.limitsDisclosed ≠ [] := by
  intro hempty
  simp [validReceipt, hempty] at h

theorem validReceipt_redacted (r : ReceiptLink) (h : validReceipt r = true) :
    r.redacted = true := by
  cases hr : r.redacted with
  | true => rfl
  | false => simp [validReceipt, hr] at h

theorem validReceipt_body_omitted (r : ReceiptLink) (h : validReceipt r = true) :
    r.bodyOmitted = true := by
  cases hb : r.bodyOmitted with
  | true => rfl
  | false => simp [validReceipt, hb] at h

theorem validReceipt_requires_redaction (r : ReceiptLink)
    (h : validReceipt r = true) : r.redacted = true ∧ r.bodyOmitted = true :=
  ⟨validReceipt_redacted r h, validReceipt_body_omitted r h⟩

theorem validReceipt_requires_link (r : ReceiptLink)
    (h : validReceipt r = true) : r.chainHash = linkHash r.prevHash r.payloadHash := by
  by_cases hb : (r.chainHash == linkHash r.prevHash r.payloadHash) = true
  · exact beq_iff_eq.mp hb
  · have hbf : (r.chainHash == linkHash r.prevHash r.payloadHash) = false := by
      cases hbe : (r.chainHash == linkHash r.prevHash r.payloadHash) <;> simp_all
    simp [validReceipt, hbf] at h

theorem validReceipt_provenance_honest (r : ReceiptLink) (h : validReceipt r = true) :
    provenanceHonest r.label r.signature = true := by
  cases hp : provenanceHonest r.label r.signature with
  | true => rfl
  | false => simp [validReceipt, hp] at h

theorem validReceipt_signed_requires_signature (r : ReceiptLink)
    (h : validReceipt r = true) (hl : r.label = .signedLocal) :
    r.signature.isSome = true := by
  have hprov : provenanceHonest r.label r.signature = true := validReceipt_provenance_honest r h
  rw [hl] at hprov
  cases hs : r.signature with
  | none => simp [provenanceHonest, hs] at hprov
  | some _ => rfl

theorem validReceipt_unsigned_has_no_signature (r : ReceiptLink)
    (h : validReceipt r = true) (hl : r.label = .unsignedLocal) :
    r.signature = none := by
  have hprov : provenanceHonest r.label r.signature = true := validReceipt_provenance_honest r h
  rw [hl] at hprov
  cases hs : r.signature with
  | none => rfl
  | some _ => simp [provenanceHonest, hs] at hprov

theorem forged_signed_without_signature_rejected (r : ReceiptLink)
    (hl : r.label = .signedLocal) (hs : r.signature = none) :
    provenanceHonest r.label r.signature = false := by
  simp [provenanceHonest, hl, hs]

theorem unsigned_with_signature_rejected (r : ReceiptLink)
    (hl : r.label = .unsignedLocal) (hs : r.signature = some 1) :
    provenanceHonest r.label r.signature = false := by
  simp [provenanceHonest, hl, hs]

theorem forged_label_receipt_invalid (r : ReceiptLink)
    (hl : r.label = .signedLocal) (hs : r.signature = none) :
    validReceipt r = false := by
  have hp : provenanceHonest r.label r.signature = false :=
    forged_signed_without_signature_rejected r hl hs
  simp [validReceipt, hp]

theorem appendReceipt_prev_link (prev : ReceiptLink) (seq payloadHash : Nat)
    (sig : Option Nat) (label : ProvenanceLabel) (limits : List String) :
    (appendReceipt prev seq payloadHash sig label limits).prevHash = prev.chainHash ∧
    (appendReceipt prev seq payloadHash sig label limits).chainHash =
      linkHash prev.chainHash payloadHash := by
  exact ⟨rfl, rfl⟩

theorem appendReceipt_without_limits_invalid (prev : ReceiptLink) (seq payloadHash : Nat)
    (sig : Option Nat) (label : ProvenanceLabel) :
    validReceipt (appendReceipt prev seq payloadHash sig label []) = false := by
  simp [validReceipt, appendReceipt]

theorem appendReceipt_preserves_redaction (prev : ReceiptLink) (seq payloadHash : Nat)
    (sig : Option Nat) (label : ProvenanceLabel) (limits : List String) :
    (appendReceipt prev seq payloadHash sig label limits).redacted = true ∧
    (appendReceipt prev seq payloadHash sig label limits).bodyOmitted = true := by
  exact ⟨rfl, rfl⟩

/-- A forged payload that still verifies against an unchanged chain hash requires
a hash collision (`linkHash` not being collision-free on the changed payload). -/
theorem tampered_payload_requires_collision (prev oldPayload newPayload : Nat)
    (hne : newPayload ≠ oldPayload) (hcol : linkHash prev newPayload = linkHash prev oldPayload) :
    newPayload ≠ oldPayload ∧ linkHash prev newPayload = linkHash prev oldPayload :=
  ⟨hne, hcol⟩

/-- Sequential verification from an expected previous chain hash. -/
def verifyFrom (expectedPrev : Nat) : List ReceiptLink → Bool
  | [] => true
  | r :: rs =>
      (r.prevHash == expectedPrev) && validReceipt r && verifyFrom r.chainHash rs

def lastHash (p : Nat) : List ReceiptLink → Nat
  | [] => p
  | r :: rs => lastHash r.chainHash rs

theorem verifyFrom_requires_links (p : Nat) (r : ReceiptLink) (rs : List ReceiptLink)
    (h : verifyFrom p (r :: rs) = true) :
    r.prevHash = p ∧ validReceipt r = true ∧ verifyFrom r.chainHash rs = true := by
  simp only [verifyFrom, Bool.and_eq_true] at h
  rcases h with ⟨⟨hpa, hva⟩, hrest⟩
  exact ⟨beq_iff_eq.mp hpa, hva, hrest⟩

theorem verifyFrom_append_valid (p : Nat) (xs : List ReceiptLink) (r : ReceiptLink)
    (hxs : verifyFrom p xs = true) (hprev : r.prevHash = lastHash p xs)
    (hr : validReceipt r = true) : verifyFrom p (xs ++ [r]) = true := by
  induction xs generalizing p with
  | nil =>
      simp [lastHash] at hprev
      simp [verifyFrom, hprev, hr]
  | cons a as ih =>
      have hd := verifyFrom_requires_links p a as hxs
      rcases hd with ⟨hpa, hva, hrest⟩
      have hprev' : r.prevHash = lastHash a.chainHash as := hprev
      have ih' := ih a.chainHash hrest hprev'
      simp [verifyFrom, List.cons_append, hpa, hva, ih']

theorem verifyFrom_rejects_wrong_prev (p : Nat) (r : ReceiptLink) (rs : List ReceiptLink)
    (h : r.prevHash ≠ p) : verifyFrom p (r :: rs) = false := by
  simp [verifyFrom, beq_iff_eq, h]

-- ─── Vault: key-state gates, all-or-nothing deletion, retention ─────────────

inductive VaultState where
  | uninitialized
  | locked
  | ready
  | corrupt
  | permissionError
  deriving DecidableEq, Repr

structure VaultModel where
  state : VaultState
  keyPresent : Bool
  items : List Nat
  deriving DecidableEq, Repr

def vaultAccessible (v : VaultModel) : Bool :=
  v.state == .ready && v.keyPresent = true

theorem locked_vault_denies (v : VaultModel) (h : v.state = .locked) :
    vaultAccessible v = false := by
  simp [vaultAccessible, h]

theorem corrupt_vault_denies (v : VaultModel) (h : v.state = .corrupt) :
    vaultAccessible v = false := by
  simp [vaultAccessible, h]

theorem permission_error_vault_denies (v : VaultModel) (h : v.state = .permissionError) :
    vaultAccessible v = false := by
  simp [vaultAccessible, h]

theorem missing_key_denies (v : VaultModel) (h : v.keyPresent = false) :
    vaultAccessible v = false := by
  simp [vaultAccessible, h]

theorem uninitialized_vault_denies (v : VaultModel) (h : v.state = .uninitialized) :
    vaultAccessible v = false := by
  simp [vaultAccessible, h]

/-- All-or-nothing deletion: only an accessible vault changes; it loses every
item and its key, and is no longer accessible. -/
def deleteAllVaultItems (v : VaultModel) : VaultModel :=
  if vaultAccessible v = true then { state := .uninitialized, keyPresent := false, items := [] } else v

theorem delete_all_requires_access (v : VaultModel) (h : vaultAccessible v = false) :
    deleteAllVaultItems v = v := by
  simp [deleteAllVaultItems, h]

theorem delete_all_clears_items_and_key (v : VaultModel) (h : vaultAccessible v = true) :
    (deleteAllVaultItems v).items = [] ∧ (deleteAllVaultItems v).keyPresent = false := by
  simp [deleteAllVaultItems, h]

theorem deleted_vault_inaccessible (v : VaultModel) :
    vaultAccessible (deleteAllVaultItems v) = false := by
  unfold deleteAllVaultItems
  by_cases h : vaultAccessible v = true
  · have hif : (if vaultAccessible v = true then
        { state := .uninitialized, keyPresent := false, items := [] } else v) =
        { state := .uninitialized, keyPresent := false, items := [] } := by simp [h]
    rw [hif]
    simp [vaultAccessible]
  · have hf : vaultAccessible v = false := by cases hv : vaultAccessible v <;> simp_all
    have hif : (if vaultAccessible v = true then
        { state := .uninitialized, keyPresent := false, items := [] } else v) = v := by simp [hf]
    rw [hif]
    exact hf

def retentionKeep (expiresAt : Option Nat) (now : Nat) : Bool :=
  match expiresAt with
  | none => true
  | some e => decide (now < e)

def purgeExpired (now : Nat) : List (Nat × Option Nat) → List (Nat × Option Nat)
  | [] => []
  | item :: rest =>
      if retentionKeep item.2 now = true then item :: purgeExpired now rest
      else purgeExpired now rest

theorem retention_future_kept (e now : Nat) (h : now < e) :
    retentionKeep (some e) now = true := by
  simp [retentionKeep, h]

theorem retention_expired_dropped (e now : Nat) (h : ¬ now < e) :
    retentionKeep (some e) now = false := by
  simp [retentionKeep, h]

theorem retention_no_expiry_kept (now : Nat) :
    retentionKeep none now = true := rfl

theorem purge_length_le (now : Nat) (items : List (Nat × Option Nat)) :
    (purgeExpired now items).length <= items.length := by
  induction items with
  | nil => simp [purgeExpired]
  | cons item rest ih =>
      simp only [purgeExpired]
      by_cases h : retentionKeep item.2 now = true
      · simp [h, ih]
      · simp [h]
        omega

theorem purge_never_keeps_expired (now : Nat) (items : List (Nat × Option Nat)) :
    ∀ pair ∈ purgeExpired now items, retentionKeep pair.2 now = true := by
  induction items with
  | nil => intro pair hp; simp [purgeExpired] at hp
  | cons item rest ih =>
      intro pair hp
      simp only [purgeExpired] at hp
      by_cases h : retentionKeep item.2 now = true
      · simp [h] at hp
        rcases hp with hp | hp
        · rw [hp]; exact h
        · exact ih pair hp
      · simp [h] at hp
        exact ih pair hp

def vaultWithinLimits (itemCount totalBytes maxItems maxBytes addedCount addedBytes : Nat) : Bool :=
  decide (itemCount + addedCount <= maxItems) && decide (totalBytes + addedBytes <= maxBytes)

theorem vault_limit_exceeded_denied (ic tb mi mb ac ab : Nat)
    (h : ic + ac > mi ∨ tb + ab > mb) : vaultWithinLimits ic tb mi mb ac ab = false := by
  rcases h with hc | hb
  · simp [vaultWithinLimits, show ¬ ic + ac <= mi by omega]
  · simp [vaultWithinLimits, show ¬ tb + ab <= mb by omega]

-- ─── Voice surface state (push-to-talk, permission, privacy, reduced motion) ─

inductive VoiceMode where
  | idle
  | listening
  | thinking
  | speaking
  | permissionRequired
  | blocked
  | textOnlyFallback
  deriving DecidableEq, Repr

inductive MicPermission where
  | granted
  | denied
  | restricted
  | notDetermined
  | unknown
  deriving DecidableEq, Repr

structure VoicePrefs where
  outputEnabled : Bool
  pushToTalk : Bool
  reducedMotion : Bool
  privacyIndicator : Bool
  deriving DecidableEq, Repr

structure VoiceInput where
  listening : Bool
  held : Bool
  permission : MicPermission
  sttAvailable : Bool
  speaking : Bool
  thinking : Bool
  ttsAvailable : Bool
  deriving DecidableEq, Repr

def voiceMode (p : VoicePrefs) (i : VoiceInput) : VoiceMode :=
  if i.listening = true then
    if p.pushToTalk = true && i.held = false then .blocked
    else if i.sttAvailable = false then .textOnlyFallback
    else if i.permission ≠ .granted then .permissionRequired
    else .listening
  else if i.thinking = true then .thinking
  else if i.speaking = true then
    if p.outputEnabled = false then .idle
    else if i.ttsAvailable = false then .textOnlyFallback
    else .speaking
  else .idle

def micOpenModel (p : VoicePrefs) (i : VoiceInput) : Bool :=
  voiceMode p i == .listening

def indicatorVisibleModel (p : VoicePrefs) (i : VoiceInput) : Bool :=
  p.privacyIndicator = true && micOpenModel p i = true

def animateWaveformModel (p : VoicePrefs) (i : VoiceInput) : Bool :=
  p.reducedMotion = false && micOpenModel p i = true

theorem push_to_talk_not_held_blocks (p : VoicePrefs) (i : VoiceInput)
    (hp : p.pushToTalk = true) (hi : i.listening = true) (hh : i.held = false) :
    voiceMode p i = .blocked := by
  simp [voiceMode, hp, hi, hh]

theorem blocked_never_opens_mic (p : VoicePrefs) (i : VoiceInput)
    (hp : p.pushToTalk = true) (hi : i.listening = true) (hh : i.held = false) :
    micOpenModel p i = false := by
  simp [micOpenModel, voiceMode, hp, hi, hh]

theorem denied_permission_never_opens_mic (p : VoicePrefs) (i : VoiceInput)
    (hi : i.listening = true) (hstt : i.sttAvailable = true)
    (hperm : i.permission = .denied) :
    micOpenModel p i = false := by
  cases hp : p.pushToTalk <;> cases hh : i.held <;> simp_all [micOpenModel, voiceMode]

theorem missing_permission_requires_consent (p : VoicePrefs) (i : VoiceInput)
    (hi : i.listening = true) (hstt : i.sttAvailable = true)
    (hperm : i.permission = .notDetermined)
    (hnotblocked : ¬ (p.pushToTalk = true ∧ i.held = false)) :
    voiceMode p i = .permissionRequired := by
  cases hp : p.pushToTalk <;> cases hh : i.held <;> simp_all [voiceMode]

theorem listening_mic_open (p : VoicePrefs) (i : VoiceInput)
    (h : voiceMode p i = .listening) : micOpenModel p i = true := by
  simp [micOpenModel, h]

theorem idle_mic_closed (p : VoicePrefs) (i : VoiceInput)
    (h : voiceMode p i = .idle) : micOpenModel p i = false := by
  simp [micOpenModel, h]

theorem privacy_indicator_only_when_mic_open (p : VoicePrefs) (i : VoiceInput)
    (hclosed : micOpenModel p i = false) : indicatorVisibleModel p i = false := by
  simp [indicatorVisibleModel, hclosed]

theorem privacy_indicator_visible_implies_mic_open (p : VoicePrefs) (i : VoiceInput)
    (h : indicatorVisibleModel p i = true) : micOpenModel p i = true := by
  simp only [indicatorVisibleModel, Bool.and_eq_true] at h
  exact beq_iff_eq.mp h.2

theorem reduced_motion_disables_waveform (p : VoicePrefs) (i : VoiceInput)
    (h : p.reducedMotion = true) : animateWaveformModel p i = false := by
  simp [animateWaveformModel, h]

theorem voice_output_disabled_text_only (p : VoicePrefs) (i : VoiceInput)
    (hi : i.listening = false) (hthink : i.thinking = false)
    (hspeak : i.speaking = true) (hout : p.outputEnabled = false) :
    voiceMode p i = .idle := by
  simp [voiceMode, hi, hthink, hspeak, hout]

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def lim : BudgetLimits :=
  { dailyTokens := 100, dailyCostMicros := 50, dailyActions := 3, dailyStorageBytes := 20 }

private def use : BudgetUsage :=
  { tokens := 10, costMicros := 10, actions := 1, storageBytes := 5 }

private def req : BudgetRequest :=
  { tokens := 5, costMicros := 5, actions := 1, storageBytes := 5, actionKey := "k" }

#guard budgetFits lim use req == true
#guard budgetDenial lim use req true false false true == .ok
#guard budgetDenial lim use req true false true true == .residentPaused
#guard budgetDenial lim use req false false false true == .budgetDisabled
#guard budgetDenial lim use req true false false false == .vaultUnavailable
#guard budgetDenial lim use req true true false true == .cooldownActive
#guard budgetDenial lim { use with tokens := 96 } { req with costMicros := 0 } true false false true == .tokenBudgetExhausted
#guard budgetDenial lim { use with costMicros := 45 } { req with tokens := 0, costMicros := 6 } true false false true == .costBudgetExhausted
#guard budgetDenial lim { use with actions := 3 } { req with tokens := 0, costMicros := 0, storageBytes := 0 } true false false true == .actionBudgetExhausted
#guard budgetDenial lim { use with storageBytes := 16 } { req with tokens := 0, costMicros := 0, storageBytes := 5 } true false false true == .storageBudgetExhausted
#guard budgetDenial lim { use with actions := 3 } { req with actions := 0, tokens := 0, costMicros := 0, storageBytes := 0, actionKey := "" } true true false true == .ok
#guard (applyBudgetCharge use req).tokens == 15
#guard (applyBudgetCharge use req).actions == 2

#guard channelAllows [.read] .status == true
#guard channelAllows [.read] .prompt == false
#guard channelAllows [.read] .approve == false
#guard channelAllows [.prompt] .prompt == true
#guard channelAllows [.prompt] .approve == false
#guard channelAllows [.approve] .approve == true
#guard channelAllows [.approve] .prompt == false
#guard channelAllows [.read, .prompt, .approve] .grant == false
#guard channelAllows [.read, .prompt, .approve] .budgetSet == false
#guard channelAllows [.read, .prompt, .approve] .widenScope == false
#guard channelAllows [.read, .prompt, .approve] .kill == false
#guard channelAllows [.read, .prompt, .approve] .vaultExport == false
#guard channelAllows [.read, .prompt, .approve] .unknown == false
#guard redeemPairing { channelActive := true, revoked := false, expired := false, used := false, senderMatches := true } != none
#guard redeemPairing { channelActive := true, revoked := true, expired := false, used := false, senderMatches := true } == none
#guard redeemPairing { channelActive := true, revoked := false, expired := true, used := false, senderMatches := true } == none
#guard redeemPairing { channelActive := true, revoked := false, expired := false, used := true, senderMatches := true } == none
#guard redeemPairing { channelActive := true, revoked := false, expired := false, used := false, senderMatches := false } == none
#guard redeemPairing { channelActive := false, revoked := false, expired := false, used := false, senderMatches := true } == none
#guard processInboundOnce true 4 == 4
#guard processInboundOnce false 4 == 5
#guard rateLimitOk 2 2 == true
#guard rateLimitOk 3 2 == false
#guard messageSizeOk 10 10 10 == true
#guard messageSizeOk 11 10 10 == false
#guard outboundSendAuthorized true true .humanOperator == true
#guard outboundSendAuthorized true true .pairedChannelHuman == true
#guard outboundSendAuthorized true true .residentAgent == false
#guard outboundSendAuthorized true true .modelPolicy == false
#guard outboundSendAuthorized false true .humanOperator == false
#guard outboundSendAuthorized true false .humanOperator == false

private def goodReceipt : ReceiptLink :=
  { seq := 1, prevHash := 0, payloadHash := 7, chainHash := linkHash 0 7,
    signature := some 42, label := .signedLocal,
    limitsDisclosed := ["local receipt limit"], redacted := true, bodyOmitted := true }

#guard validReceipt goodReceipt == true
#guard validReceipt { goodReceipt with limitsDisclosed := [] } == false
#guard validReceipt { goodReceipt with redacted := false } == false
#guard validReceipt { goodReceipt with bodyOmitted := false } == false
#guard validReceipt { goodReceipt with signature := none } == false
#guard validReceipt { goodReceipt with label := .unsignedLocal } == false
#guard validReceipt { goodReceipt with label := .unsignedLocal, signature := none } == true
#guard validReceipt { goodReceipt with chainHash := linkHash 0 8 } == false
#guard (appendReceipt goodReceipt 2 9 (some 43) .signedLocal ["limits"]).prevHash == goodReceipt.chainHash
#guard verifyFrom 0 [goodReceipt] == true
#guard verifyFrom 0 [{ goodReceipt with prevHash := 5 }] == false
#guard verifyFrom 0 ([goodReceipt, appendReceipt goodReceipt 2 9 (some 43) .signedLocal ["limits"]]) == true

#guard vaultAccessible { state := .ready, keyPresent := true, items := [1, 2] } == true
#guard vaultAccessible { state := .locked, keyPresent := true, items := [1] } == false
#guard vaultAccessible { state := .corrupt, keyPresent := true, items := [1] } == false
#guard vaultAccessible { state := .permissionError, keyPresent := true, items := [1] } == false
#guard vaultAccessible { state := .ready, keyPresent := false, items := [1] } == false
#guard vaultAccessible { state := .uninitialized, keyPresent := false, items := [] } == false
#guard (deleteAllVaultItems { state := .ready, keyPresent := true, items := [1, 2] }).items == []
#guard (deleteAllVaultItems { state := .ready, keyPresent := true, items := [1, 2] }).keyPresent == false
#guard deleteAllVaultItems { state := .locked, keyPresent := true, items := [1, 2] } == { state := .locked, keyPresent := true, items := [1, 2] }
#guard retentionKeep none 100 == true
#guard retentionKeep (some 101) 100 == true
#guard retentionKeep (some 100) 100 == false
#guard (purgeExpired 100 [(1, some 50), (2, none), (3, some 150)]).length == 2
#guard vaultWithinLimits 1 10 2 20 1 10 == true
#guard vaultWithinLimits 2 10 2 20 1 0 == false
#guard vaultWithinLimits 0 20 10 20 1 1 == false

private def prefs : VoicePrefs :=
  { outputEnabled := true, pushToTalk := true, reducedMotion := false, privacyIndicator := true }

private def vin : VoiceInput :=
  { listening := true, held := true, permission := .granted, sttAvailable := true,
    speaking := false, thinking := false, ttsAvailable := true }

#guard voiceMode prefs vin == .listening
#guard micOpenModel prefs vin == true
#guard indicatorVisibleModel prefs vin == true
#guard animateWaveformModel prefs vin == true
#guard voiceMode prefs { vin with held := false } == .blocked
#guard micOpenModel prefs { vin with held := false } == false
#guard voiceMode prefs { vin with permission := .denied } == .permissionRequired
#guard micOpenModel prefs { vin with permission := .notDetermined } == false
#guard voiceMode prefs { vin with sttAvailable := false } == .textOnlyFallback
#guard voiceMode { prefs with reducedMotion := true } vin == .listening
#guard animateWaveformModel { prefs with reducedMotion := true } vin == false
#guard indicatorVisibleModel { prefs with privacyIndicator := false } vin == false
#guard voiceMode prefs { vin with listening := false, speaking := true } == .speaking
#guard voiceMode prefs { vin with listening := false, speaking := true, ttsAvailable := false } == .textOnlyFallback
#guard voiceMode { prefs with outputEnabled := false } { vin with listening := false, speaking := true } == .idle
#guard voiceMode prefs { vin with listening := false, thinking := true } == .thinking
#guard voiceMode prefs { vin with listening := false, thinking := false, speaking := false } == .idle

end MachinaVerification.PrivateResident
