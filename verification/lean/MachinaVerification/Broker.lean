import MachinaVerification.Basic
import MachinaVerification.Delegation

/-!
# Broker / tool-batch authority models

Pure models of:
- `machina/core/tool_authority.py` and `tool_scope.py`: overlay composition
  (`merge_authority` + ambient mode-cap check), coordinator `delegate` worker
  tool caps, `terminal_job` observation addition without launch capability,
  tool-limit intersection, and the delegation parent-question scope predicate.
- `machina/core/tool_batch.py`: whole-batch denial predicate ordering (agent
  allow-list before step surface), output-recovery flag, timeout resolution for
  terminal/compute/MCP tools, and the bounded delegate concurrency clamp.
- `machina/core/tool_batch_guards.py`: typed-result normalization, completion
  failure shaping, and raw tool-result saving/classification.

OS/process execution, asyncio scheduling/cancellation, ContextVar storage,
durable approval/audit logging, and provider streaming are unmodeled and
covered by conformance fixtures + repository tests.
-/

namespace MachinaVerification.Broker

open MachinaVerification.Delegation

-- ─── Tool authority overlay (`tool_authority.py`) ───────────────────────────

/-- Coordinator `delegate` calls use the worker tool cap when present; all
other calls use the agent's own allow-list. -/
def effectiveToolLimit (toolName : String) (allowed : Option (List String))
    (residentCoordinator : Bool) (workerTools : Option (Option (List String))) :
    Option (List String) :=
  if toolName == "delegate" && residentCoordinator then
    match workerTools with
    | some limit => limit
    | none => allowed
  else allowed

theorem effectiveToolLimit_non_delegate (toolName : String) (allowed : Option (List String))
    (residentCoordinator : Bool) (workerTools : Option (Option (List String)))
    (h : (toolName == "delegate" && residentCoordinator) = false) :
    effectiveToolLimit toolName allowed residentCoordinator workerTools = allowed := by
  unfold effectiveToolLimit
  simp [h]

theorem effectiveToolLimit_coordinator_delegate_worker_cap
    (allowed limit : Option (List String)) :
    effectiveToolLimit "delegate" allowed true (some limit) = limit := rfl

theorem effectiveToolLimit_coordinator_delegate_fallback
    (allowed : Option (List String)) :
    effectiveToolLimit "delegate" allowed true none = allowed := rfl

/-- Terminal observation: a restricted tool list containing `terminal` gains
`terminal_job`, which launches no process. -/
def addTerminalJob : Option (List String) → Option (List String)
  | none => none
  | some tools =>
      if tools.contains "terminal" && !tools.contains "terminal_job" then
        some (tools ++ ["terminal_job"])
      else some tools

theorem addTerminalJob_preserves (tools : List String) (t : String)
    (h : t ∈ tools) : t ∈ (addTerminalJob (some tools)).getD [] := by
  unfold addTerminalJob
  dsimp only
  split
  · simp only [Option.getD_some, List.mem_append]
    exact Or.inl h
  · simpa using h

theorem addTerminalJob_only_adds_terminal_job (tools : List String) (t : String)
    (h : t ∈ (addTerminalJob (some tools)).getD []) :
    t ∈ tools ∨ t = "terminal_job" := by
  unfold addTerminalJob at h
  dsimp only at h
  split at h
  · simp only [Option.getD_some, List.mem_append] at h
    rcases h with h1 | h2
    · exact Or.inl h1
    · simp only [List.mem_singleton] at h2
      exact Or.inr h2
  · simp at h
    exact Or.inl h

theorem addTerminalJob_adds_terminal_job (tools : List String)
    (hTerm : tools.contains "terminal" = true)
    (hNoJob : tools.contains "terminal_job" = false) :
    "terminal_job" ∈ (addTerminalJob (some tools)).getD [] := by
  unfold addTerminalJob
  dsimp only
  have hc : (tools.contains "terminal" && !tools.contains "terminal_job") = true := by
    rw [Bool.and_eq_true_iff]
    refine ⟨hTerm, ?_⟩
    cases h : tools.contains "terminal_job" <;> simp_all
  rw [ite_eq_left hc]
  simp

theorem addTerminalJob_none : addTerminalJob none = none := rfl

structure PublishInput where
  inherited : Authority := {}
  ambient : Authority := {}
  toolName : String := ""
  allowedTools : Option (List String) := none
  residentCoordinator : Bool := false
  residentWorkerTools : Option (Option (List String)) := none
  deriving DecidableEq, Repr

def overlayTools (inp : PublishInput) (merged : Authority) : Option (List String) :=
  let limit := effectiveToolLimit inp.toolName inp.allowedTools
    inp.residentCoordinator inp.residentWorkerTools
  let parentTools := addTerminalJob merged.tools
  match parentTools with
  | none => limit
  | some p =>
      match limit with
      | none => some p
      | some l => some (l.filter (fun t => p.contains t))

def finalizePublished (inp : PublishInput) (merged : Authority) : Authority :=
  { merged with tools := overlayTools inp merged }

/-- `publish_authority`: reject ambient mode escalation before merging, then
compose inherited/ambient authority and apply the tool limit + terminal_job
observation rule. -/
def publishAuthorityModel (inp : PublishInput) : Option Authority :=
  match inp.ambient.maxMode with
  | some requested =>
      if !modeCapAllows (some inp.inherited) requested then none
      else some (finalizePublished inp (mergeAuthority inp.inherited inp.ambient))
  | none => some (finalizePublished inp (mergeAuthority inp.inherited inp.ambient))

theorem publishAuthority_denies_mode_escalation (inp : PublishInput) (requested : ModeCap)
    (hMode : inp.ambient.maxMode = some requested)
    (hDeny : modeCapAllows (some inp.inherited) requested = false) :
    publishAuthorityModel inp = none := by
  unfold publishAuthorityModel
  rw [hMode]
  simp [hDeny]

theorem publishAuthority_no_ambient_mode (inp : PublishInput)
    (hMode : inp.ambient.maxMode = none) :
    publishAuthorityModel inp =
      some (finalizePublished inp (mergeAuthority inp.inherited inp.ambient)) := by
  unfold publishAuthorityModel
  simp [hMode]

theorem overlayTools_subset_limit (inp : PublishInput) (merged : Authority)
    (L R : List String)
    (hLimit : effectiveToolLimit inp.toolName inp.allowedTools
      inp.residentCoordinator inp.residentWorkerTools = some L)
    (hOut : overlayTools inp merged = some R) :
    ∀ t ∈ R, t ∈ L := by
  intro t ht
  unfold overlayTools at hOut
  cases hp : addTerminalJob merged.tools with
  | none =>
      simp only [hp, hLimit] at hOut
      injection hOut with hEq
      rw [← hEq] at ht
      exact ht
  | some p =>
      cases hl : effectiveToolLimit inp.toolName inp.allowedTools
          inp.residentCoordinator inp.residentWorkerTools with
      | none =>
          rw [hl] at hLimit
          simp at hLimit
      | some l =>
          simp only [hp, hl] at hOut
          injection hOut with hEq
          rw [hl] at hLimit
          injection hLimit with hLL
          subst hLL
          rw [← hEq] at ht
          exact (List.mem_filter.mp ht).1

theorem overlayTools_subset_parent (inp : PublishInput) (merged : Authority)
    (P R : List String)
    (hParent : addTerminalJob merged.tools = some P)
    (hOut : overlayTools inp merged = some R) :
    ∀ t ∈ R, t ∈ P := by
  intro t ht
  unfold overlayTools at hOut
  rw [hParent] at hOut
  cases hl : effectiveToolLimit inp.toolName inp.allowedTools
      inp.residentCoordinator inp.residentWorkerTools with
  | none =>
      simp only [hl] at hOut
      injection hOut with hEq
      rw [← hEq] at ht
      exact ht
  | some l =>
      simp only [hl] at hOut
      injection hOut with hEq
      rw [← hEq] at ht
      exact (List.mem_filter.mp ht).2 |> List.contains_iff_mem.mp

theorem publishAuthority_tools_subset_limit (inp : PublishInput) (out : Authority)
    (L R : List String)
    (hLimit : effectiveToolLimit inp.toolName inp.allowedTools
      inp.residentCoordinator inp.residentWorkerTools = some L)
    (hPub : publishAuthorityModel inp = some out)
    (hTools : out.tools = some R) :
    ∀ t ∈ R, t ∈ L := by
  unfold publishAuthorityModel at hPub
  cases hm : inp.ambient.maxMode with
  | none =>
      simp only [hm, Option.some.injEq] at hPub
      subst hPub
      exact overlayTools_subset_limit inp
        (mergeAuthority inp.inherited inp.ambient) L R hLimit hTools
  | some req =>
      simp only [hm] at hPub
      by_cases hdeny : (!modeCapAllows (some inp.inherited) req) = true
      · rw [ite_eq_left hdeny] at hPub
        simp at hPub
      · rw [ite_eq_right hdeny] at hPub
        simp only [Option.some.injEq] at hPub
        subst hPub
        exact overlayTools_subset_limit inp
          (mergeAuthority inp.inherited inp.ambient) L R hLimit hTools

theorem publishAuthority_tools_subset_parent (inp : PublishInput) (out : Authority)
    (merged : Authority) (P R : List String)
    (hMerged : mergeAuthority inp.inherited inp.ambient = merged)
    (hParent : addTerminalJob merged.tools = some P)
    (hPub : publishAuthorityModel inp = some out)
    (hTools : out.tools = some R) :
    ∀ t ∈ R, t ∈ P := by
  unfold publishAuthorityModel at hPub
  cases hm : inp.ambient.maxMode with
  | none =>
      simp only [hm, Option.some.injEq, hMerged] at hPub
      subst hPub
      exact overlayTools_subset_parent inp merged P R hParent hTools
  | some req =>
      simp only [hm] at hPub
      by_cases hdeny : (!modeCapAllows (some inp.inherited) req) = true
      · rw [ite_eq_left hdeny] at hPub
        simp at hPub
      · rw [ite_eq_right hdeny] at hPub
        simp only [Option.some.injEq, hMerged] at hPub
        subst hPub
        exact overlayTools_subset_parent inp merged P R hParent hTools

theorem publishAuthority_terminal_job_when_unrestricted (inp : PublishInput)
    (merged : Authority) (ts : List String)
    (hMerged : mergeAuthority inp.inherited inp.ambient = merged)
    (hTools : merged.tools = some ts)
    (hTerm : ts.contains "terminal" = true)
    (hNoJob : ts.contains "terminal_job" = false)
    (hLimit : effectiveToolLimit inp.toolName inp.allowedTools
      inp.residentCoordinator inp.residentWorkerTools = none)
    (hAllow : match inp.ambient.maxMode with
      | some req => modeCapAllows (some inp.inherited) req = true
      | none => True) :
    ∃ out : Authority, publishAuthorityModel inp = some out ∧
      ∃ tools : List String, out.tools = some tools ∧ "terminal_job" ∈ tools := by
  have hPub : publishAuthorityModel inp =
      some (finalizePublished inp (mergeAuthority inp.inherited inp.ambient)) := by
    unfold publishAuthorityModel
    cases hm : inp.ambient.maxMode with
    | none => simp
    | some req =>
        have hok : modeCapAllows (some inp.inherited) req = true := by
          simpa [hm] using hAllow
        have hnot : (!modeCapAllows (some inp.inherited) req) = false := by simp [hok]
        simp [hnot]
  refine ⟨finalizePublished inp (mergeAuthority inp.inherited inp.ambient), hPub, ?_⟩
  have hMergeTools : (mergeAuthority inp.inherited inp.ambient).tools = some ts := by
    rw [hMerged]; exact hTools
  refine ⟨addTerminalJob (some ts) |>.getD [], ?_⟩
  unfold finalizePublished overlayTools
  simp only [hMergeTools, hLimit]
  have hadd := addTerminalJob_adds_terminal_job ts hTerm hNoJob
  cases hp : addTerminalJob (some ts) with
  | none => simp [hp] at hadd
  | some p =>
      simp only [hp, Option.getD_some] at hadd ⊢
      exact ⟨trivial, hadd⟩

theorem publishAuthority_preserves_inherited (inp : PublishInput)
    (merged : Authority) (ts : List String) (t : String)
    (hMerged : mergeAuthority inp.inherited inp.ambient = merged)
    (hTools : merged.tools = some ts) (hMem : t ∈ ts)
    (hLimit : effectiveToolLimit inp.toolName inp.allowedTools
      inp.residentCoordinator inp.residentWorkerTools = none)
    (hAllow : match inp.ambient.maxMode with
      | some req => modeCapAllows (some inp.inherited) req = true
      | none => True) :
    ∃ out : Authority, publishAuthorityModel inp = some out ∧
      ∃ tools : List String, out.tools = some tools ∧ t ∈ tools := by
  have hPub : publishAuthorityModel inp =
      some (finalizePublished inp (mergeAuthority inp.inherited inp.ambient)) := by
    unfold publishAuthorityModel
    cases hm : inp.ambient.maxMode with
    | none => simp
    | some req =>
        have hok : modeCapAllows (some inp.inherited) req = true := by
          simpa [hm] using hAllow
        have hnot : (!modeCapAllows (some inp.inherited) req) = false := by simp [hok]
        simp [hnot]
  refine ⟨finalizePublished inp (mergeAuthority inp.inherited inp.ambient), hPub, ?_⟩
  have hMergeTools : (mergeAuthority inp.inherited inp.ambient).tools = some ts := by
    rw [hMerged]; exact hTools
  refine ⟨addTerminalJob (some ts) |>.getD [], ?_⟩
  unfold finalizePublished overlayTools
  simp only [hMergeTools, hLimit]
  have hpres := addTerminalJob_preserves ts t hMem
  cases hp : addTerminalJob (some ts) with
  | none => simp [hp] at hpres
  | some p =>
      simp only [hp, Option.getD_some] at hpres ⊢
      exact ⟨trivial, hpres⟩

-- ─── Batch admission / planning predicates (`tool_batch.py`) ────────────────

inductive DenialKind where
  | allowed
  | agentDenied
  | surfaceDenied
  deriving DecidableEq, Repr

/-- `_denial_result`: agent allow-list denial takes precedence over the
current-step tool surface. `none` means unrestricted. -/
def denialModel (agentAllowed stepAllowed : Option (List String)) (tool : String) :
    DenialKind :=
  match agentAllowed with
  | none =>
      match stepAllowed with
      | none => .allowed
      | some s => if s.contains tool then .allowed else .surfaceDenied
  | some a =>
      if a.contains tool then
        match stepAllowed with
        | none => .allowed
        | some s => if s.contains tool then .allowed else .surfaceDenied
      else .agentDenied

theorem denial_both_unrestricted (tool : String) :
    denialModel none none tool = .allowed := rfl

theorem denial_agent_denied_precedence (a step : List String) (tool : String)
    (h : a.contains tool = false) :
    denialModel (some a) (some step) tool = .agentDenied := by
  have hnot : tool ∉ a := by
    intro hm
    have hc := List.contains_iff_mem.mpr hm
    rw [h] at hc
    simp at hc
  unfold denialModel
  simp [hnot]

theorem denial_surface_when_agent_allows (a s : List String) (tool : String)
    (ha : a.contains tool = true) (hs : s.contains tool = false) :
    denialModel (some a) (some s) tool = .surfaceDenied := by
  have hin : tool ∈ a := List.contains_iff_mem.mp ha
  have hnot : tool ∉ s := by
    intro hm
    have hc := List.contains_iff_mem.mpr hm
    rw [hs] at hc
    simp at hc
  unfold denialModel
  simp [hin, hnot]

theorem denial_allowed_requires_membership (agentAllowed stepAllowed : Option (List String))
    (tool : String) (h : denialModel agentAllowed stepAllowed tool = .allowed) :
    (agentAllowed = none ∨ ∃ a, agentAllowed = some a ∧ tool ∈ a) ∧
      (stepAllowed = none ∨ ∃ s, stepAllowed = some s ∧ tool ∈ s) := by
  unfold denialModel at h
  cases agentAllowed with
  | none =>
      cases stepAllowed with
      | none => exact ⟨Or.inl rfl, Or.inl rfl⟩
      | some s =>
          by_cases hs : tool ∈ s
          · exact ⟨Or.inl rfl, Or.inr ⟨s, rfl, hs⟩⟩
          · simp [hs] at h
  | some a =>
      by_cases ha : tool ∈ a
      · cases stepAllowed with
        | none => exact ⟨Or.inr ⟨a, rfl, ha⟩, Or.inl rfl⟩
        | some s =>
            by_cases hs : tool ∈ s
            · exact ⟨Or.inr ⟨a, rfl, ha⟩, Or.inr ⟨s, rfl, hs⟩⟩
            · simp [ha, hs] at h
      · simp [ha] at h

/-- `can_recover_output` in `_plan_batch`: an unrestricted step surface can
recover; otherwise only when `artifact_read` or `tool_load` was advertised. -/
def canRecoverOutput (stepAllowed : Option (List String)) : Bool :=
  match stepAllowed with
  | none => true
  | some s => s.contains "artifact_read" || s.contains "tool_load"

theorem canRecoverOutput_none : canRecoverOutput none = true := rfl

theorem canRecoverOutput_some (s : List String) :
    canRecoverOutput (some s) =
      (s.contains "artifact_read" || s.contains "tool_load") := rfl

theorem canRecoverOutput_implies (s : List String)
    (h : canRecoverOutput (some s) = true) :
    "artifact_read" ∈ s ∨ "tool_load" ∈ s := by
  unfold canRecoverOutput at h
  simp only [Bool.or_eq_true] at h
  rcases h with h1 | h2
  · exact Or.inl (List.contains_iff_mem.mp h1)
  · exact Or.inr (List.contains_iff_mem.mp h2)

theorem canRecoverOutput_false_without_tools (s : List String)
    (ha : s.contains "artifact_read" = false)
    (ht : s.contains "tool_load" = false) :
    canRecoverOutput (some s) = false := by
  have h1 : "artifact_read" ∉ s := by
    intro hm
    have hc := List.contains_iff_mem.mpr hm
    rw [ha] at hc
    simp at hc
  have h2 : "tool_load" ∉ s := by
    intro hm
    have hc := List.contains_iff_mem.mpr hm
    rw [ht] at hc
    simp at hc
  unfold canRecoverOutput
  simp [h1, h2]

/-- `_set_tool_timeout` plus the static defaults. `current` is the initial
tool-specific/default timeout (30 unless overridden). -/
def isMcpTimeoutTool (name : String) : Bool :=
  name == "mcp_call" || name == "mcp_connect" || name == "mcp_disconnect"

def clampTerminalTimeout (n : Nat) : Nat :=
  min (max n 1) 300

def setToolTimeoutModel (name : String) (arg : Nat) (background : Bool)
    (current : Nat) : Nat :=
  if isMcpTimeoutTool name then arg + 1
  else if name == "terminal" then
    if background then 60 else clampTerminalTimeout arg
  else if name == "compute" then clampTerminalTimeout arg + 5
  else current

theorem setToolTimeout_mcp (name : String) (arg : Nat) (background : Bool) (current : Nat)
    (h : isMcpTimeoutTool name = true) :
    setToolTimeoutModel name arg background current = arg + 1 := by
  unfold setToolTimeoutModel
  simp [h]

theorem setToolTimeout_terminal_background (arg current : Nat) :
    setToolTimeoutModel "terminal" arg true current = 60 := by
  unfold setToolTimeoutModel isMcpTimeoutTool clampTerminalTimeout
  simp

theorem setToolTimeout_terminal_bounded (arg current : Nat) :
    1 ≤ setToolTimeoutModel "terminal" arg false current ∧
      setToolTimeoutModel "terminal" arg false current ≤ 300 := by
  have hm : isMcpTimeoutTool "terminal" = false := by decide
  have ht : ("terminal" == "terminal") = true := by decide
  unfold setToolTimeoutModel clampTerminalTimeout
  simp only [hm, Bool.false_eq_true, ite_false, ht, ite_true]
  omega

theorem setToolTimeout_compute_bounded (arg current : Nat) :
    6 ≤ setToolTimeoutModel "compute" arg false current ∧
      setToolTimeoutModel "compute" arg false current ≤ 305 := by
  have hm : isMcpTimeoutTool "compute" = false := by decide
  have ht : ("compute" == "terminal") = false := by decide
  have hc : ("compute" == "compute") = true := by decide
  unfold setToolTimeoutModel clampTerminalTimeout
  simp only [hm, Bool.false_eq_true, ite_false, ht, hc, ite_true]
  constructor <;> omega

theorem setToolTimeout_other (name : String) (arg : Nat) (background : Bool) (current : Nat)
    (hm : isMcpTimeoutTool name = false) (ht : name ≠ "terminal") (hc : name ≠ "compute") :
    setToolTimeoutModel name arg background current = current := by
  unfold setToolTimeoutModel
  have ht' : (name == "terminal") = false := by simp [ht]
  have hc' : (name == "compute") = false := by simp [hc]
  simp [hm, ht', hc']

def clampDelegateConcurrency (requested : Nat) : Nat :=
  max 1 (min requested 64)

theorem clampDelegateConcurrency_bounds (requested : Nat) :
    1 ≤ clampDelegateConcurrency requested ∧ clampDelegateConcurrency requested ≤ 64 := by
  unfold clampDelegateConcurrency
  omega

def MAX_PARALLEL_TOOLS : Nat := 8
def TOOL_TIMEOUT_DEFAULT : Nat := 30
def TERMINAL_CAP : Nat := 300
def PREFLIGHT_TIMEOUT_SECONDS : Nat := 45
def CANCEL_JOIN_TIMEOUT_SECONDS : Nat := 5

theorem max_parallel_tools_value : MAX_PARALLEL_TOOLS = 8 := rfl
theorem terminal_cap_value : TERMINAL_CAP = 300 := rfl

/-- Parent-question scope applies only to delegate/delegate_status calls. -/
def usesParentQuestionScope (toolName : String) : Bool :=
  toolName == "delegate" || toolName == "delegate_status"

theorem usesParentQuestionScope_iff (toolName : String) :
    usesParentQuestionScope toolName = true ↔
      toolName = "delegate" ∨ toolName = "delegate_status" := by
  unfold usesParentQuestionScope
  simp

-- ─── Completion guards (`tool_batch_guards.py`) ─────────────────────────────

structure TypedResult where
  normalized : Bool := false
  result : String := ""
  failed : Bool := false
  completionFailed : Bool := false
  deriving DecidableEq, Repr

def ensureTypedResultModel (toolName : String) (existing : Option String) : TypedResult :=
  match existing with
  | some s => { normalized := false, result := s, failed := false, completionFailed := false }
  | none =>
      { normalized := true,
        result := "Error: tool '" ++ toolName ++ "' returned no textual result",
        failed := true, completionFailed := true }

theorem ensureTypedResult_existing (toolName s : String) :
    ensureTypedResultModel toolName (some s) =
      { normalized := false, result := s, failed := false, completionFailed := false } := rfl

theorem ensureTypedResult_missing (toolName : String) :
    (ensureTypedResultModel toolName none).normalized = true ∧
      (ensureTypedResultModel toolName none).failed = true ∧
      (ensureTypedResultModel toolName none).completionFailed = true := by
  simp [ensureTypedResultModel]

theorem ensureTypedResult_normalized_iff (toolName : String) (existing : Option String) :
    (ensureTypedResultModel toolName existing).normalized = true ↔ existing = none := by
  cases existing with
  | none => simp [ensureTypedResultModel]
  | some s => simp [ensureTypedResultModel]

structure FailureOutcome where
  result : String := ""
  failed : Bool := false
  completionFailed : Bool := false
  deriving DecidableEq, Repr

def normalizeFailureModel (toolName : String) (isTimeout : Bool) (detail : String) :
    FailureOutcome :=
  { result := if isTimeout then "Error: tool '" ++ toolName ++ "' timed out"
      else "Error: " ++ detail,
    failed := true, completionFailed := true }

theorem normalizeFailure_marks_failed (toolName detail : String) (isTimeout : Bool) :
    (normalizeFailureModel toolName isTimeout detail).failed = true ∧
      (normalizeFailureModel toolName isTimeout detail).completionFailed = true := by
  simp [normalizeFailureModel]

theorem normalizeFailure_timeout_text (toolName detail : String) :
    (normalizeFailureModel toolName true detail).result =
      "Error: tool '" ++ toolName ++ "' timed out" := rfl

structure CompletedResult where
  text : String := ""
  isError : Bool := false
  returncode : Option Int := none
  outcomeUnknown : Bool := false
  delegationStatus : String := ""
  deriving DecidableEq, Repr

structure SavedToolResult where
  result : String := ""
  failed : Bool := false
  returncode : Option Int := none
  outcomeUnknown : Bool := false
  delegationStatus : String := ""
  deriving DecidableEq, Repr

def saveToolResultModel (c : CompletedResult) : SavedToolResult :=
  { result := c.text,
    failed := c.isError || c.text.startsWith "Error:",
    returncode := c.returncode,
    outcomeUnknown := c.outcomeUnknown,
    delegationStatus := c.delegationStatus }

theorem saveToolResult_error_flag (c : CompletedResult) (h : c.isError = true) :
    (saveToolResultModel c).failed = true := by
  simp [saveToolResultModel, h]

theorem saveToolResult_preserves_result (c : CompletedResult) :
    (saveToolResultModel c).result = c.text := rfl

theorem saveToolResult_preserves_returncode (c : CompletedResult) :
    (saveToolResultModel c).returncode = c.returncode := rfl

theorem saveToolResult_preserves_outcome_unknown (c : CompletedResult) :
    (saveToolResultModel c).outcomeUnknown = c.outcomeUnknown := rfl

theorem saveToolResult_preserves_delegation_status (c : CompletedResult) :
    (saveToolResultModel c).delegationStatus = c.delegationStatus := rfl

theorem saveToolResult_failed_iff (c : CompletedResult) :
    (saveToolResultModel c).failed = true ↔
      c.isError = true ∨ c.text.startsWith "Error:" = true := by
  unfold saveToolResultModel
  simp only [Bool.or_eq_true]

-- ─── Executable checks ──────────────────────────────────────────────────────

private def baseInput : PublishInput :=
  { inherited := { tools := some ["read_file", "terminal", "write_file"], maxMode := some .workspace }
    ambient := { tools := some ["read_file", "write_file", "terminal"], maxMode := some .ask }
    toolName := "read_file"
    allowedTools := some ["read_file", "write_file", "other"] }

private def coordInput : PublishInput :=
  { inherited := { tools := some ["terminal", "read_file"], maxMode := some .full }
    ambient := { tools := some ["terminal", "read_file"] }
    toolName := "delegate"
    allowedTools := none
    residentCoordinator := true
    residentWorkerTools := none }

private def workerCapInput : PublishInput :=
  { coordInput with allowedTools := some ["read_file"], residentWorkerTools := some (some ["terminal"]) }

#guard (publishAuthorityModel baseInput).isSome == true
#guard match publishAuthorityModel baseInput with
  | some out => out.tools == some ["read_file", "write_file"]
  | none => false
#guard match publishAuthorityModel coordInput with
  | some out => out.tools == some ["terminal", "read_file", "terminal_job"]
  | none => false
#guard match publishAuthorityModel workerCapInput with
  | some out => out.tools == some ["terminal"]
  | none => false
#guard publishAuthorityModel
  { baseInput with ambient := { maxMode := some .full } } == none
#guard effectiveToolLimit "delegate" (some ["read_file"]) true (some none) == none
#guard addTerminalJob (some ["terminal"]) == some ["terminal", "terminal_job"]
#guard addTerminalJob (some ["terminal_job"]) == some ["terminal_job"]
#guard addTerminalJob none == none
#guard denialModel (some ["a"]) (some ["a", "b"]) "a" == .allowed
#guard denialModel (some ["a"]) (some ["b"]) "b" == .agentDenied
#guard denialModel (some ["a", "b"]) (some ["a"]) "b" == .surfaceDenied
#guard denialModel none none "x" == .allowed
#guard canRecoverOutput (some ["artifact_read"]) == true
#guard canRecoverOutput (some ["read_file"]) == false
#guard setToolTimeoutModel "terminal" 999 true 30 == 60
#guard setToolTimeoutModel "terminal" 999 false 30 == 300
#guard setToolTimeoutModel "compute" 0 false 30 == 6
#guard setToolTimeoutModel "mcp_call" 59 false 30 == 60
#guard setToolTimeoutModel "read_file" 10 false 30 == 30
#guard (ensureTypedResultModel "read_file" none).normalized == true
#guard (ensureTypedResultModel "read_file" (some "ok")).normalized == false
#guard (saveToolResultModel { text := "Error: no", isError := false }).failed == true
#guard (saveToolResultModel { text := "ok", isError := true }).failed == true

end MachinaVerification.Broker
