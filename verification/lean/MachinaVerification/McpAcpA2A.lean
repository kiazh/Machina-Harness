import MachinaVerification.Basic

/-!
# MCP server / ACP bridge / A2A deterministic kernels

Pure models of:
- `mcp_server/__init__.py`: mode ranking/ceiling admission, bounded-text
  truncation with marker, chat-argument validation precedence/limits,
  session-UUID shape, constants.
- `acp_bridge.py`: tool-kind exact/prefix classification, mode fallback.
- `api/routes/a2a.py`: task-state resolution precedence, history tail bound,
  timeout clamp, request-id acceptance, body/message bounds, agent-card
  constants.

Stdio/HTTP transport, subprocess spawning/cancellation, database persistence,
JSON parsing, redaction/regex engines, ACP SDK objects, and A2A HTTP/gateway
handlers are unmodeled; conformance fixtures + repository tests cover them.
-/

namespace MachinaVerification.McpAcpA2A

-- ─── MCP mode ceiling (`mcp_server/__init__.py`) ────────────────────────────

def modeRankModel (mode : String) : Option Nat :=
  match mode with
  | "ask" => some 0
  | "workspace" => some 1
  | "sandbox" => some 2
  | "full" => some 3
  | _ => none

theorem modeRankModel_values :
    modeRankModel "ask" = some 0 ∧ modeRankModel "workspace" = some 1 ∧
      modeRankModel "sandbox" = some 2 ∧ modeRankModel "full" = some 3 ∧
      modeRankModel "bogus" = none := by decide

theorem modeRankModel_valid_le_three (m : String) (r : Nat)
    (h : modeRankModel m = some r) : r ≤ 3 := by
  unfold modeRankModel at h
  split at h <;> simp_all <;> omega

def modeAllowedModel (requested ceiling : String) : Bool :=
  match modeRankModel requested, modeRankModel ceiling with
  | some r, some c => decide (r ≤ c)
  | _, _ => false

theorem modeAllowedModel_iff (requested ceiling : String) (r c : Nat)
    (hr : modeRankModel requested = some r) (hc : modeRankModel ceiling = some c) :
    modeAllowedModel requested ceiling = true ↔ r ≤ c := by
  unfold modeAllowedModel
  rw [hr, hc]
  simp

theorem modeAllowedModel_refl (m : String) (r : Nat) (h : modeRankModel m = some r) :
    modeAllowedModel m m = true := by
  have hiff := modeAllowedModel_iff m m r r h h
  exact hiff.mpr (Nat.le_refl r)

theorem modeAllowedModel_ask_full :
    modeAllowedModel "ask" "full" = true ∧
      modeAllowedModel "full" "workspace" = false ∧
      modeAllowedModel "bogus" "full" = false := by decide

theorem modeAllowedModel_full_workspace_false :
    modeAllowedModel "full" "workspace" = false := by decide

-- ─── Bounded text (`mcp_server/__init__.py:_bounded`) ───────────────────────

def mcpBoundedModel {α : Type} (limit : Nat) (marker items : List α) : List α :=
  if items.length ≤ limit then items
  else items.take (if limit ≤ marker.length then 0 else limit - marker.length) ++ marker

theorem mcpBoundedModel_short {α : Type} (limit : Nat) (marker items : List α)
    (h : items.length ≤ limit) : mcpBoundedModel limit marker items = items := by
  unfold mcpBoundedModel
  rw [ite_eq_left (by simpa using h)]

theorem mcpBoundedModel_length_le_max {α : Type} (limit : Nat) (marker items : List α) :
    (mcpBoundedModel limit marker items).length ≤ max limit marker.length := by
  unfold mcpBoundedModel
  by_cases h : items.length ≤ limit
  · rw [ite_eq_left (by simpa using h)]
    exact Nat.le_trans h (Nat.le_max_left limit marker.length)
  · rw [ite_eq_right (by simpa using h)]
    rw [List.length_append, List.length_take]
    by_cases h2 : limit ≤ marker.length
    · rw [ite_eq_left (by simpa using h2)]
      simp
      omega
    · rw [ite_eq_right (by simpa using h2)]
      have hle : min (limit - marker.length) items.length ≤ limit - marker.length :=
        Nat.min_le_left _ _
      omega

-- ─── Chat argument validation (`mcp_server/__init__.py:_validate_chat_args`) ─

inductive ChatArgsResult where
  | ok
  | emptyPrompt
  | promptTooLong
  | badSessionId
  | badMode
  deriving DecidableEq, Repr

def validateChatArgsModel (promptEmpty promptTooLong : Bool)
    (sessionBad modeBad : Bool) : ChatArgsResult :=
  if promptEmpty then .emptyPrompt
  else if promptTooLong then .promptTooLong
  else if sessionBad then .badSessionId
  else if modeBad then .badMode
  else .ok

theorem validateChatArgsModel_ok_iff (e l s m : Bool) :
    validateChatArgsModel e l s m = .ok ↔ e = false ∧ l = false ∧ s = false ∧ m = false := by
  unfold validateChatArgsModel
  by_cases h1 : e = true <;> by_cases h2 : l = true <;> by_cases h3 : s = true <;>
    by_cases h4 : m = true <;> simp_all

theorem validateChatArgsModel_empty_precedence (l s m : Bool) :
    validateChatArgsModel true l s m = .emptyPrompt := by
  unfold validateChatArgsModel; simp

theorem validateChatArgsModel_long_precedence (s m : Bool) :
    validateChatArgsModel false true s m = .promptTooLong := by
  unfold validateChatArgsModel; simp

theorem validateChatArgsModel_session_precedence (m : Bool) :
    validateChatArgsModel false false true m = .badSessionId := by
  unfold validateChatArgsModel; simp

theorem validateChatArgsModel_mode (m : Bool) (h : m = true) :
    validateChatArgsModel false false false m = .badMode := by
  unfold validateChatArgsModel; simp [h]

-- ─── UUID shape (`mcp_server/__init__.py:SESSION_ID_PATTERN`) ───────────────

def hexDigitCode (n : Nat) : Bool :=
  (48 ≤ n && n ≤ 57) || (97 ≤ n && n ≤ 102) || (65 ≤ n && n ≤ 70)

def uuidCharOk (index n : Nat) : Bool :=
  if index == 8 || index == 13 || index == 18 || index == 23 then n == 45
  else hexDigitCode n

def uuidShapeAux : Nat → List Nat → Bool
  | _, [] => true
  | i, n :: ns => uuidCharOk i n && uuidShapeAux (i + 1) ns

def uuidShapeModel (codes : List Nat) : Bool :=
  codes.length == 36 && uuidShapeAux 0 codes

theorem uuidShapeModel_length (codes : List Nat) (h : uuidShapeModel codes = true) :
    codes.length = 36 := by
  unfold uuidShapeModel at h
  simp only [Bool.and_eq_true, beq_iff_eq] at h
  exact h.1

theorem uuidShapeAux_head (start x : Nat) (xs : List Nat)
    (h : uuidShapeAux start (x :: xs) = true) : uuidCharOk start x = true := by
  simp [uuidShapeAux] at h
  exact h.1

theorem uuidShapeModel_zero_hyphen (tail : List Nat)
    (h : uuidShapeModel (45 :: tail) = true) : uuidCharOk 0 45 = true := by
  exact uuidShapeAux_head 0 45 tail (by
    unfold uuidShapeModel at h
    simp only [Bool.and_eq_true] at h
    exact h.2)

-- ─── ACP mode/tool classification (`acp_bridge.py`) ─────────────────────────

def validModesModel : List String := ["ask", "workspace", "sandbox", "full"]

def acpModeDefaultModel (mode : String) : String :=
  if validModesModel.contains mode then mode else "ask"

theorem acpModeDefaultModel_valid (mode : String) :
    validModesModel.contains (acpModeDefaultModel mode) = true := by
  unfold acpModeDefaultModel
  by_cases h : validModesModel.contains mode = true
  · rw [ite_eq_left h]; exact h
  · have hf : validModesModel.contains mode = false := by
      cases hb : validModesModel.contains mode <;> simp_all
    rw [ite_eq_right (by simpa using hf)]
    decide

theorem acpModeDefaultModel_invalid (mode : String)
    (h : mode ∉ validModesModel) : acpModeDefaultModel mode = "ask" := by
  unfold acpModeDefaultModel
  have hf : validModesModel.contains mode = false := by
    cases hb : validModesModel.contains mode with
    | false => rfl
    | true => exact absurd (List.contains_iff_mem.mp hb) h
  rw [ite_eq_right (by simpa using hf)]

inductive AcpToolKind where
  | read
  | edit
  | delete
  | execute
  | search
  | fetch
  | other
  deriving DecidableEq, Repr

def acpExactKindModel (operation : String) : Option AcpToolKind :=
  match operation with
  | "file.read" => some .read
  | "file.write" => some .edit
  | "file.edit" => some .edit
  | "file.delete" => some .delete
  | "terminal" => some .execute
  | "terminal.exec" => some .execute
  | "search" => some .search
  | "web" => some .fetch
  | "network" => some .fetch
  | _ => none

def acpToolKindModel (exact pref : Option AcpToolKind) : AcpToolKind :=
  match exact with
  | some k => k
  | none => match pref with
    | some k => k
    | none => .other

theorem acpToolKindModel_exact_wins (k p : AcpToolKind) :
    acpToolKindModel (some k) (some p) = k := rfl

theorem acpToolKindModel_prefix (p : AcpToolKind) :
    acpToolKindModel none (some p) = p := rfl

theorem acpToolKindModel_other : acpToolKindModel none none = .other := rfl

theorem acpExactKindModel_values :
    acpExactKindModel "file.read" = some .read ∧
      acpExactKindModel "file.edit" = some .edit ∧
      acpExactKindModel "terminal.exec" = some .execute ∧
      acpExactKindModel "web" = some .fetch ∧
      acpExactKindModel "mystery" = none := by decide

-- ─── A2A state/task kernels (`api/routes/a2a.py`) ───────────────────────────

def resolveTaskStateModel (active pendingApproval : Bool) (marker : String) : String :=
  if active then "working"
  else if pendingApproval then "input-required"
  else if marker == "working" then "completed"
  else marker

theorem resolveTaskStateModel_active (pending : Bool) (marker : String) :
    resolveTaskStateModel true pending marker = "working" := by
  unfold resolveTaskStateModel; simp

theorem resolveTaskStateModel_pending (marker : String) :
    resolveTaskStateModel false true marker = "input-required" := by
  unfold resolveTaskStateModel; simp

theorem resolveTaskStateModel_stale_working :
    resolveTaskStateModel false false "working" = "completed" := by
  unfold resolveTaskStateModel; simp

theorem resolveTaskStateModel_other_marker (marker : String) (h : marker ≠ "working") :
    resolveTaskStateModel false false marker = marker := by
  unfold resolveTaskStateModel
  have hb : (marker == "working") = false := beq_eq_false_iff_ne.mpr h
  simp [hb]

def historyTailModel {α : Type} (items : List α) : List α :=
  (items.reverse.take 20).reverse

theorem historyTailModel_length_le (items : List α) :
    (historyTailModel items).length ≤ 20 := by
  unfold historyTailModel
  simp only [List.length_reverse, List.length_take]
  exact Nat.min_le_left _ _

theorem historyTailModel_le_input (items : List α) :
    (historyTailModel items).length ≤ items.length := by
  unfold historyTailModel
  simp only [List.length_reverse, List.length_take]
  have hmin := Nat.min_le_right 20 items.reverse.length
  simpa using hmin

def a2aTimeoutClampModel (timeout : Nat) : Nat :=
  max 1 (min timeout 300)

theorem a2aTimeoutClampModel_bounds (timeout : Nat) :
    1 ≤ a2aTimeoutClampModel timeout ∧ a2aTimeoutClampModel timeout ≤ 300 := by
  unfold a2aTimeoutClampModel
  constructor <;> omega

theorem a2aTimeoutClampModel_low (timeout : Nat) (h : timeout ≤ 1) :
    a2aTimeoutClampModel timeout = 1 := by
  unfold a2aTimeoutClampModel
  have : min timeout 300 = timeout := Nat.min_eq_left (by omega)
  rw [this]
  omega

theorem a2aTimeoutClampModel_high (timeout : Nat) (h : 300 ≤ timeout) :
    a2aTimeoutClampModel timeout = 300 := by
  unfold a2aTimeoutClampModel
  have : min timeout 300 = 300 := Nat.min_eq_right h
  rw [this]
  omega

def requestIdAcceptedModel (isString isInt : Bool) : Bool :=
  isString || isInt

theorem requestIdAcceptedModel_iff (a b : Bool) :
    requestIdAcceptedModel a b = true ↔ a = true ∨ b = true := by
  unfold requestIdAcceptedModel; simp [Bool.or_eq_true]

def MCP_MAX_PROMPT_CHARS : Nat := 8000
def MCP_MAX_REPLY_CHARS : Nat := 16000
def MCP_MAX_ERROR_CHARS : Nat := 2000
def MCP_MAX_STATUS_CHARS : Nat := 4000
def MCP_MAX_OUTPUT_CHARS : Nat := 64000
def MCP_MAX_STDERR_CHARS : Nat := 8000
def MCP_MAX_DELEGATE_TASKS : Nat := 20
def MCP_MAX_AGENT_NAME_CHARS : Nat := 100
def MCP_MAX_EXPECTED_CHARS : Nat := 1000
def MCP_MAX_ARTIFACT_PATH_CHARS : Nat := 500
def MCP_MAX_DELEGATE_REPLY_CHARS : Nat := 8000
def MCP_MAX_BATCH_DELEGATE_REPLY_CHARS : Nat := 4000
def MCP_CANCEL_JOIN_SECONDS : Nat := 10
def A2A_MAX_BODY_BYTES : Nat := 1000000
def A2A_MAX_MESSAGE_ID_CHARS : Nat := 128
def A2A_MAX_TEXT_CHARS : Nat := 20000
def A2A_TIMEOUT_SECONDS : Nat := 300
def A2A_POLL_SECONDS : Nat := 1
def A2A_HISTORY_TAIL : Nat := 20
def A2A_AGENT_SKILLS : Nat := 4

theorem mcp_a2a_constants :
    MCP_MAX_PROMPT_CHARS = 8000 ∧ MCP_MAX_REPLY_CHARS = 16000 ∧
      MCP_MAX_ERROR_CHARS = 2000 ∧ MCP_MAX_STATUS_CHARS = 4000 ∧
      MCP_MAX_OUTPUT_CHARS = 64000 ∧ MCP_MAX_STDERR_CHARS = 8000 ∧
      MCP_MAX_DELEGATE_TASKS = 20 ∧ MCP_MAX_AGENT_NAME_CHARS = 100 ∧
      MCP_MAX_EXPECTED_CHARS = 1000 ∧ MCP_MAX_ARTIFACT_PATH_CHARS = 500 ∧
      MCP_MAX_DELEGATE_REPLY_CHARS = 8000 ∧
      MCP_MAX_BATCH_DELEGATE_REPLY_CHARS = 4000 ∧
      MCP_CANCEL_JOIN_SECONDS = 10 := by decide

theorem a2a_constants :
    A2A_MAX_BODY_BYTES = 1000000 ∧ A2A_MAX_MESSAGE_ID_CHARS = 128 ∧
      A2A_MAX_TEXT_CHARS = 20000 ∧ A2A_TIMEOUT_SECONDS = 300 ∧
      A2A_POLL_SECONDS = 1 ∧ A2A_HISTORY_TAIL = 20 ∧
      A2A_AGENT_SKILLS = 4 := by decide

#guard modeAllowedModel "ask" "full" == true
#guard modeAllowedModel "full" "ask" == false
#guard modeAllowedModel "bogus" "full" == false
#guard mcpBoundedModel 5 [0, 0, 0] [1, 2, 3] == [1, 2, 3]
#guard (mcpBoundedModel 5 [0, 0, 0] [1, 2, 3, 4, 5, 6]).length <= 5
#guard validateChatArgsModel false false false false == .ok
#guard validateChatArgsModel true false false false == .emptyPrompt
#guard acpModeDefaultModel "sandbox" == "sandbox"
#guard acpModeDefaultModel "bogus" == "ask"
#guard acpToolKindModel (acpExactKindModel "file.read") none == .read
#guard acpToolKindModel none (some .fetch) == .fetch
#guard resolveTaskStateModel true false "completed" == "working"
#guard resolveTaskStateModel false true "completed" == "input-required"
#guard resolveTaskStateModel false false "working" == "completed"
#guard (historyTailModel [1, 2, 3, 4]).length == 4
#guard a2aTimeoutClampModel 0 == 1
#guard a2aTimeoutClampModel 500 == 300
#guard requestIdAcceptedModel false true == true

end MachinaVerification.McpAcpA2A
