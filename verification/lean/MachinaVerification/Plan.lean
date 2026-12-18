import MachinaVerification.Basic
import MachinaVerification.Receipts

/-!
# Plan graph state-machine model

Pure model of `machina/plan/store.py` and the validation order in
`machina/plan/service.py`: change states (draft/approved/active/done/archived),
task states (pending/running/review/blocked/done/cancelled), dependency
blocking, evidence-gated completion, cancellation/retry, worker settlement, and
confirmation-gated archive. PostgreSQL transactions/row locks and `git`/file
application are modeled as atomic state transitions; the file-level OpenSpec
merge is modeled in `OpenSpec.lean`.
-/

namespace MachinaVerification.Plan

inductive ChangeStatus where
  | draft
  | approved
  | active
  | done
  | archived
  deriving DecidableEq, Repr, BEq

namespace ChangeStatus
def isArchived : ChangeStatus → Bool
  | .archived => true
  | _ => false

/-- `store.start_task` accepts approved/active/done; publish/archive use the
same set. -/
def isRunnable : ChangeStatus → Bool
  | .approved => true
  | .active => true
  | .done => true
  | _ => false

def isReopenable : ChangeStatus → Bool
  | .approved => true
  | .active => true
  | .done => true
  | _ => false

def isApprovable : ChangeStatus → Bool
  | .draft => true
  | .approved => true
  | _ => false
end ChangeStatus

inductive TaskStatus where
  | pending
  | running
  | review
  | blocked
  | done
  | cancelled
  deriving DecidableEq, Repr, BEq

namespace TaskStatus
def isDone : TaskStatus → Bool
  | .done => true
  | _ => false

def isCancelled : TaskStatus → Bool
  | .cancelled => true
  | _ => false

def isRunning : TaskStatus → Bool
  | .running => true
  | _ => false

/-- `start_task` rejects tasks already done/cancelled. -/
def isClosed : TaskStatus → Bool
  | .done => true
  | .cancelled => true
  | _ => false

/-- `finish_task` accepts only pending/running/review/blocked. -/
def isOpenForFinish : TaskStatus → Bool
  | .pending => true
  | .running => true
  | .review => true
  | .blocked => true
  | _ => false

def isDoneOrCancelled : TaskStatus → Bool
  | .done => true
  | .cancelled => true
  | _ => false
end TaskStatus

structure Task where
  key : String
  title : String := ""
  status : TaskStatus := .pending
  dependsOn : List String := []
  goalId : Option String := none
  evidence : String := ""
  deriving DecidableEq, Repr

structure Change where
  status : ChangeStatus := .draft
  tasks : List Task := []
  deriving DecidableEq, Repr

def findTask (tasks : List Task) (key : String) : Option Task :=
  tasks.find? (fun t => t.key == key)

/-- All declared dependencies exist and are done. Creation-time validation
(`normalize_tasks`) rejects unknown dependencies and cycles, so normalized plans
have no dangling keys; the model treats a missing dependency as not done
(stricter fail-closed). -/
def depsDone (tasks : List Task) (task : Task) : Bool :=
  task.dependsOn.all (fun key =>
    match findTask tasks key with
    | some dep => dep.status.isDone
    | none => false)

def updateTask (tasks : List Task) (key : String) (f : Task → Task) : List Task :=
  tasks.map (fun t => if t.key == key then f t else t)

def nonBlankString (s : String) : Bool :=
  s.toList.any (fun c => !(c == ' ' || c == '\t' || c == '\n' || c == '\r'))

theorem boolFalse_of_not_true {b : Bool} (h : ¬ b = true) : b = false := by
  cases b <;> simp_all

/-- `store.approve`: draft/approved → approved (service rejects archived). -/
def approveChange (c : Change) : Option Change :=
  if c.status.isApprovable then some { c with status := .approved } else none

/-- `store.reopen`: approved/active/done → draft. -/
def reopenChange (c : Change) : Option Change :=
  if c.status.isReopenable then some { c with status := .draft } else none

/-- `store.start_task`: approve first, task not closed, Maki not paused,
dependencies done, no existing goal, then task running with a goal and change
active. -/
def startTask (paused : Bool) (key : String) (c : Change) : Option Change :=
  match findTask c.tasks key with
  | none => none
  | some task =>
      if !c.status.isRunnable then none
      else if task.status.isClosed then none
      else if paused then none
      else if !depsDone c.tasks task then none
      else if task.goalId.isSome then none
      else
        let tasks' := updateTask c.tasks key
          (fun t => { t with status := .running, goalId := some ("goal:" ++ key) })
        some { c with status := .active, tasks := tasks' }

/-- `service.finish_task` + `store.finish_task`: nonblank evidence is required;
open task → done; when no non-done/non-cancelled task remains, change → done. -/
def finishTask (evidence : String) (key : String) (c : Change) : Option Change :=
  if !nonBlankString evidence then none
  else
    match findTask c.tasks key with
    | none => none
    | some task =>
        if !task.status.isOpenForFinish then none
        else
          let tasks' := updateTask c.tasks key
            (fun t => { t with status := .done, evidence := evidence })
          let remaining := tasks'.any (fun t => !t.status.isDoneOrCancelled)
          some { c with
            tasks := tasks'
            status := if remaining then c.status else .done }

/-- `store.cancel_task`: done cannot be cancelled; cancelled is idempotent;
anything else becomes cancelled. -/
def cancelTask (key : String) (c : Change) : Option Change :=
  match findTask c.tasks key with
  | none => none
  | some task =>
      if task.status.isDone then none
      else if task.status.isCancelled then some c
      else some { c with tasks := updateTask c.tasks key (fun t => { t with status := .cancelled }) }

/-- `store.retry_task`: done cannot be retried; reset to pending with cleared
goal and evidence. -/
def retryTask (key : String) (c : Change) : Option Change :=
  match findTask c.tasks key with
  | none => none
  | some task =>
      if task.status.isDone then none
      else
        some { c with
          tasks := updateTask c.tasks key
            (fun t => { t with status := .pending, goalId := none, evidence := "" }) }

/-- `store.worker_finished`: a running task moves to review when the worker
completed, otherwise blocked. -/
def workerFinished (complete : Bool) (key : String) (c : Change) : Option Change :=
  match findTask c.tasks key with
  | none => none
  | some task =>
      if !task.status.isRunning then none
      else
        let next := if complete then TaskStatus.review else TaskStatus.blocked
        some { c with tasks := updateTask c.tasks key (fun t => { t with status := next }) }

/-- `service.archive`: explicit confirmation, approved/active/done (or already
archived idempotently), and every task done (cancelled tasks block archive). -/
def archiveChange (confirm : Bool) (c : Change) : Option Change :=
  if !confirm then none
  else if c.status.isArchived then some c
  else if !c.status.isRunnable then none
  else if c.tasks.all (fun t => t.status.isDone) then
    some { c with status := .archived }
  else none

def publishAllowed (c : Change) : Bool := c.status.isRunnable

-- ─── Update/lookup helper lemmas ─────────────────────────────────────────────

theorem updateTask_length (tasks : List Task) (key : String) (f : Task → Task) :
    (updateTask tasks key f).length = tasks.length := by
  unfold updateTask
  simp

theorem findTask_updateTask_same_key (tasks : List Task) (key : String)
    (f : Task → Task) (hkey : ∀ t, (f t).key = t.key) :
    findTask (updateTask tasks key f) key =
      (findTask tasks key).map f := by
  unfold findTask updateTask
  induction tasks with
  | nil => rfl
  | cons t ts ih =>
      by_cases hk : t.key = key
      · subst hk
        have hbeq : (t.key == t.key) = true := by simp
        have hbeq2 : ((f t).key == t.key) = true := by
          rw [hkey t]; simp
        simp [List.map, List.find?, hbeq2]
      · have hbeq : (t.key == key) = false := by simp [hk]
        have hbeq2 : ((f t).key == key) = false := by rw [hkey t]; simp [hk]
        simp only [List.map, List.find?, hbeq, Bool.false_eq_true, ite_false]
        exact ih

theorem findTask_some_mem {tasks : List Task} {key : String} {task : Task}
    (h : findTask tasks key = some task) : task ∈ tasks := by
  unfold findTask at h
  exact List.mem_of_find?_eq_some h

-- ─── Universal properties ────────────────────────────────────────────────────

theorem approve_requires_draft_or_approved (c c' : Change)
    (h : approveChange c = some c') :
    (c.status = .draft ∨ c.status = .approved) ∧ c'.status = .approved := by
  unfold approveChange at h
  by_cases hc : c.status.isApprovable = true
  · rw [ite_eq_left hc] at h
    injection h with hEq
    subst hEq
    refine ⟨?_, rfl⟩
    cases hs : c.status <;> simp_all [ChangeStatus.isApprovable]
  · rw [ite_eq_right hc] at h
    simp at h

theorem archived_cannot_be_approved (c : Change) (h : c.status = .archived) :
    approveChange c = none := by
  simp [approveChange, ChangeStatus.isApprovable, h]

theorem reopen_only_runnable_to_draft (c c' : Change)
    (h : reopenChange c = some c') :
    c.status.isReopenable = true ∧ c'.status = .draft := by
  unfold reopenChange at h
  by_cases hc : c.status.isReopenable = true
  · rw [ite_eq_left hc] at h
    injection h with hEq
    subst hEq
    exact ⟨hc, rfl⟩
  · rw [ite_eq_right hc] at h
    simp at h

theorem reopen_archived_none (c : Change) (h : c.status = .archived) :
    reopenChange c = none := by
  simp [reopenChange, ChangeStatus.isReopenable, h]

theorem start_unapproved_none (paused : Bool) (key : String) (c : Change)
    (h : c.status.isRunnable = false) : startTask paused key c = none := by
  unfold startTask
  cases ht : findTask c.tasks key with
  | none => rfl
  | some task =>
      simp only [h, Bool.not_false, ite_true]

theorem archived_cannot_start_task (paused : Bool) (key : String) (c : Change)
    (h : c.status = .archived) : startTask paused key c = none := by
  apply start_unapproved_none
  simp [ChangeStatus.isRunnable, h]

theorem start_closed_task_none (paused : Bool) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hClosed : task.status.isClosed = true)
    (hRun : c.status.isRunnable = true) : startTask paused key c = none := by
  unfold startTask
  simp only [ht]
  have hnot : (!c.status.isRunnable) = false := by simp [hRun]
  simp [hnot, hClosed]

theorem start_done_task_none (paused : Bool) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hDone : task.status = .done) (hRun : c.status.isRunnable = true) :
    startTask paused key c = none := by
  apply start_closed_task_none paused key c task ht _ hRun
  simp [TaskStatus.isClosed, hDone]

theorem start_cancelled_task_none (paused : Bool) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hCan : task.status = .cancelled) (hRun : c.status.isRunnable = true) :
    startTask paused key c = none := by
  apply start_closed_task_none paused key c task ht _ hRun
  simp [TaskStatus.isClosed, hCan]

theorem start_paused_none (key : String) (c : Change) (task : Task)
    (ht : findTask c.tasks key = some task) (hRun : c.status.isRunnable = true)
    (hClosed : task.status.isClosed = false) :
    startTask true key c = none := by
  unfold startTask
  simp only [ht]
  have hnot : (!c.status.isRunnable) = false := by simp [hRun]
  simp [hnot, hClosed]

theorem depsDone_false_of_unfinished_dep (tasks : List Task) (task : Task)
    (key : String) (dep : Task) (hmem : findTask tasks key = some dep)
    (hDepends : key ∈ task.dependsOn) (hNotDone : dep.status.isDone = false) :
    depsDone tasks task = false := by
  unfold depsDone
  have hall : (task.dependsOn.all (fun k =>
      match findTask tasks k with
      | some d => d.status.isDone
      | none => false)) = false := by
    apply Receipts.all_eq_false_of_mem (x := key)
    · exact hDepends
    · simp [hmem, hNotDone]
  exact hall

theorem start_blocked_dependency_none (paused : Bool) (key : String) (c : Change)
    (task dep : Task) (ht : findTask c.tasks key = some task)
    (hRun : c.status.isRunnable = true) (hClosed : task.status.isClosed = false)
    (hNotPaused : paused = false) (depKey : String) (hDep : findTask c.tasks depKey = some dep)
    (hDepends : depKey ∈ task.dependsOn) (hNotDone : dep.status.isDone = false)
    (_hGoal : task.goalId = none) :
    startTask paused key c = none := by
  have hdeps := depsDone_false_of_unfinished_dep c.tasks task depKey dep hDep hDepends hNotDone
  unfold startTask
  simp only [ht]
  have hnotRun : (!c.status.isRunnable) = false := by simp [hRun]
  have hnotDeps : (!depsDone c.tasks task) = true := by simp [hdeps]
  simp [hnotRun, hClosed, hNotPaused, hnotDeps]

theorem start_success_sets_active (paused : Bool) (key : String) (c c' : Change)
    (h : startTask paused key c = some c') : c'.status = .active := by
  unfold startTask at h
  cases ht : findTask c.tasks key with
  | none => simp [ht] at h
  | some task =>
      simp only [ht] at h
      by_cases h1 : c.status.isRunnable = true
      · by_cases h2 : task.status.isClosed = true
        · simp [h1, h2] at h
        · have h2f : task.status.isClosed = false := boolFalse_of_not_true h2
          by_cases h3 : paused = true
          · simp [h1, h2f, h3] at h
          · have h3f : paused = false := boolFalse_of_not_true h3
            by_cases h4 : depsDone c.tasks task = true
            · have h4not : (!depsDone c.tasks task) = false := by simp [h4]
              by_cases h5 : task.goalId.isSome = true
              · simp [h1, h2f, h3f, h4not, h5] at h
              · have h5f : task.goalId.isSome = false := boolFalse_of_not_true h5
                simp [h1, h2f, h3f, h4not, h5f] at h
                cases h
                rfl
            · have h4f : depsDone c.tasks task = false := boolFalse_of_not_true h4
              simp [h1, h2f, h3f, h4f] at h
      · have h1f : c.status.isRunnable = false := boolFalse_of_not_true h1
        simp [h1f] at h

theorem finish_blank_evidence_none (evidence : String) (key : String) (c : Change)
    (h : nonBlankString evidence = false) : finishTask evidence key c = none := by
  unfold finishTask
  have hnot : (!nonBlankString evidence) = true := by simp [h]
  simp [hnot]

theorem finish_requires_evidence (evidence : String) (key : String) (c c' : Change)
    (h : finishTask evidence key c = some c') : nonBlankString evidence = true := by
  unfold finishTask at h
  by_cases he : nonBlankString evidence = true
  · exact he
  · have heF : nonBlankString evidence = false := boolFalse_of_not_true he
    simp [heF] at h

theorem finish_only_open_task (evidence : String) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hClosed : task.status.isOpenForFinish = false)
    (hEv : nonBlankString evidence = true) : finishTask evidence key c = none := by
  unfold finishTask
  have hnot : (!nonBlankString evidence) = false := by simp [hEv]
  have hnotOpen : (!task.status.isOpenForFinish) = true := by simp [hClosed]
  simp [hnot, ht, hnotOpen]

theorem finish_done_task_none (evidence : String) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hDone : task.status = .done) (hEv : nonBlankString evidence = true) :
    finishTask evidence key c = none := by
  apply finish_only_open_task evidence key c task ht _ hEv
  simp [TaskStatus.isOpenForFinish, hDone]

theorem finish_cancelled_task_none (evidence : String) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hCan : task.status = .cancelled) (hEv : nonBlankString evidence = true) :
    finishTask evidence key c = none := by
  apply finish_only_open_task evidence key c task ht _ hEv
  simp [TaskStatus.isOpenForFinish, hCan]

theorem finish_success_sets_task_count (evidence : String) (key : String) (c c' : Change)
    (h : finishTask evidence key c = some c') : c'.tasks.length = c.tasks.length := by
  unfold finishTask at h
  by_cases he : nonBlankString evidence = true
  · have hnot : (!nonBlankString evidence) = false := by simp [he]
    simp only [hnot, Bool.false_eq_true, ite_false] at h
    cases ht : findTask c.tasks key with
    | none => simp [ht] at h
    | some task =>
        simp only [ht] at h
        by_cases ho : task.status.isOpenForFinish = true
        · have hnotO : (!task.status.isOpenForFinish) = false := by simp [ho]
          simp only [hnotO, Bool.false_eq_true, ite_false] at h
          injection h with hEq
          subst hEq
          exact updateTask_length c.tasks key _
        · have hoF : task.status.isOpenForFinish = false := boolFalse_of_not_true ho
          have hnotO : (!task.status.isOpenForFinish) = true := by simp [hoF]
          simp [hnotO] at h
  · have heF : nonBlankString evidence = false := boolFalse_of_not_true he
    have hnot : (!nonBlankString evidence) = true := by simp [heF]
    simp [hnot] at h

theorem cancel_done_task_none (key : String) (c : Change) (task : Task)
    (ht : findTask c.tasks key = some task) (hDone : task.status = .done) :
    cancelTask key c = none := by
  unfold cancelTask
  simp [ht, TaskStatus.isDone, hDone]

theorem cancel_cancelled_task_idempotent (key : String) (c : Change) (task : Task)
    (ht : findTask c.tasks key = some task) (hCan : task.status = .cancelled) :
    cancelTask key c = some c := by
  unfold cancelTask
  simp [ht, TaskStatus.isDone, TaskStatus.isCancelled, hCan]

theorem retry_done_task_none (key : String) (c : Change) (task : Task)
    (ht : findTask c.tasks key = some task) (hDone : task.status = .done) :
    retryTask key c = none := by
  unfold retryTask
  simp [ht, TaskStatus.isDone, hDone]

theorem worker_finished_non_running_none (complete : Bool) (key : String) (c : Change)
    (task : Task) (ht : findTask c.tasks key = some task)
    (hNotRunning : task.status.isRunning = false) :
    workerFinished complete key c = none := by
  unfold workerFinished
  have hnot : (!task.status.isRunning) = true := by simp [hNotRunning]
  simp [ht, hnot]

theorem worker_finished_success_result_status (complete : Bool) (key : String)
    (c c' : Change) (h : workerFinished complete key c = some c') :
    ∃ task, findTask c.tasks key = some task ∧ task.status.isRunning = true ∧
      (findTask c'.tasks key).map (fun t => t.status) =
        some (if complete then TaskStatus.review else TaskStatus.blocked) := by
  unfold workerFinished at h
  cases ht : findTask c.tasks key with
  | none => simp [ht] at h
  | some task =>
      simp only [ht] at h
      by_cases hr : task.status.isRunning = true
      · have hnot : (!task.status.isRunning) = false := by simp [hr]
        simp only [hnot, Bool.false_eq_true, ite_false] at h
        injection h with hEq
        subst hEq
        refine ⟨task, rfl, hr, ?_⟩
        have := findTask_updateTask_same_key c.tasks key
          (fun t => { t with status := if complete then TaskStatus.review else TaskStatus.blocked })
          (by intro t; rfl)
        rw [this, ht]
        rfl
      · have hrF : task.status.isRunning = false := boolFalse_of_not_true hr
        have hnot : (!task.status.isRunning) = true := by simp [hrF]
        simp [hnot] at h

theorem archive_requires_confirm (c : Change) : archiveChange false c = none := by
  simp [archiveChange]

theorem archive_success_status (confirm : Bool) (c c' : Change)
    (h : archiveChange confirm c = some c') :
    confirm = true ∧ (c.status = .archived ∨
      (c.status.isRunnable = true ∧ ∀ t ∈ c.tasks, t.status.isDone = true)) ∧
      c'.status = .archived := by
  unfold archiveChange at h
  by_cases hc : confirm = true
  · have hnot : (!confirm) = false := by simp [hc]
    simp only [hnot, Bool.false_eq_true, ite_false] at h
    by_cases ha : c.status.isArchived = true
    · simp only [ha, ite_true] at h
      injection h with hEq
      have harch : c.status = .archived := by
        cases hs : c.status <;> simp_all [ChangeStatus.isArchived]
      refine ⟨hc, Or.inl harch, ?_⟩
      rw [← hEq]
      exact harch
    · have haF : c.status.isArchived = false := boolFalse_of_not_true ha
      simp only [haF, Bool.false_eq_true, ite_false] at h
      by_cases hrun : c.status.isRunnable = true
      · have hnotRun : (!c.status.isRunnable) = false := by simp [hrun]
        simp only [hnotRun, Bool.false_eq_true, ite_false] at h
        by_cases hall : c.tasks.all (fun t => t.status.isDone) = true
        · simp only [hall, ite_true] at h
          injection h with hEq
          subst hEq
          have hmem := List.all_eq_true.mp hall
          exact ⟨hc, Or.inr ⟨hrun, hmem⟩, rfl⟩
        · have hallF : c.tasks.all (fun t => t.status.isDone) = false := boolFalse_of_not_true hall
          simp [hallF] at h
      · have hrunF : c.status.isRunnable = false := boolFalse_of_not_true hrun
        have hnotRun : (!c.status.isRunnable) = true := by simp [hrunF]
        simp [hnotRun] at h
  · have hcF : confirm = false := boolFalse_of_not_true hc
    simp [hcF] at h

theorem archived_publish_disallowed (c : Change) (h : c.status = .archived) :
    publishAllowed c = false := by
  simp [publishAllowed, ChangeStatus.isRunnable, h]

theorem archived_all_archive_transitions_safe (paused : Bool) (key : String) (c : Change)
    (h : c.status = .archived) :
    startTask paused key c = none ∧ approveChange c = none ∧ reopenChange c = none ∧
      publishAllowed c = false := by
  exact ⟨archived_cannot_start_task paused key c h, archived_cannot_be_approved c h,
    reopen_archived_none c h, archived_publish_disallowed c h⟩

-- ─── Concrete executable unit checks ────────────────────────────────────────

private def t1 : Task := { key := "k1", title := "Add A" }
private def t2 : Task := { key := "k2", title := "Add B", dependsOn := ["k1"] }

private def draftPlan : Change := { status := .draft, tasks := [t1, t2] }

private def approvedPlan : Change := { status := .approved, tasks := [t1, t2] }

private def runningPlan : Change :=
  { status := .active, tasks := [{ t1 with status := .running, goalId := some "g1" }, t2] }

private def doneTask1Plan : Change :=
  { status := .approved, tasks := [{ t1 with status := .done }, t2] }

private def doneAllPlan : Change :=
  { status := .done, tasks := [{ t1 with status := .done }, { t2 with status := .done }] }

private def cancelledDepPlan : Change :=
  { status := .done, tasks := [{ t1 with status := .done }, { t2 with status := .cancelled }] }

#guard approveChange draftPlan == some approvedPlan
#guard approveChange { draftPlan with status := .archived } == none
#guard reopenChange approvedPlan == some { approvedPlan with status := .draft }
#guard reopenChange { draftPlan with status := .archived } == none
#guard startTask false "k1" draftPlan == none
#guard (startTask false "k1" approvedPlan).isSome
#guard (startTask false "k2" approvedPlan) == none
#guard startTask true "k1" approvedPlan == none
#guard startTask false "unknown" approvedPlan == none
#guard startTask false "k1" runningPlan == none
#guard finishTask "" "k1" runningPlan == none
#guard finishTask "   " "k1" runningPlan == none
#guard (finishTask "pytest passed" "k1" runningPlan).isSome
#guard (finishTask "pytest passed" "k1" approvedPlan).isSome
#guard (cancelTask "k1" runningPlan).map (fun c => (findTask c.tasks "k1").map (fun t => t.status)) == some (some .cancelled)
#guard cancelTask "k1" { approvedPlan with tasks := [{ t1 with status := .done }] } == none
#guard (retryTask "k1" runningPlan).map (fun c => (findTask c.tasks "k1").map (fun t => t.status)) == some (some .pending)
#guard retryTask "k1" { approvedPlan with tasks := [{ t1 with status := .done }] } == none
#guard (workerFinished true "k1" runningPlan).map (fun c => (findTask c.tasks "k1").map (fun t => t.status)) == some (some .review)
#guard (workerFinished false "k1" runningPlan).map (fun c => (findTask c.tasks "k1").map (fun t => t.status)) == some (some .blocked)
#guard workerFinished true "k1" approvedPlan == none
#guard archiveChange false doneAllPlan == none
#guard archiveChange true doneAllPlan == some { doneAllPlan with status := .archived }
#guard archiveChange true { approvedPlan with status := .active } == none
#guard archiveChange true cancelledDepPlan == none

end MachinaVerification.Plan
