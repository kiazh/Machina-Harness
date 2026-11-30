# Core turn/tool pipeline audit — 2026-11-29

Read-only audit of the Machina ReAct turn and tool pipeline. Repo state:
`898eb43f` ("Add the deep-audit plan and motion specification"). No code
changes, no gateway start, no live-DB writes.

**Scope read line by line:** `machina/core/agent.py`, `tool_batch.py`,
`tool_results.py`, `tool_views.py`, `tool_entries.py`, `tool_scope.py`,
`tool_authority.py`, `react_loop.py`, `react_phases.py`, `react_terminals.py`,
`turn_flow.py`, `turn_phases.py`, `turn_state.py`, `turn_rails.py`,
`model_step.py`, `llm_calls.py`, `context_prep.py`, `context_prompt.py`,
`post_turn.py`, `post_turn_tasks.py`, `background_tasks.py`, `orchestrator.py`,
`session.py`, `usage.py`, `continuity.py`, `request_gate.py`.

Supporting reads needed to close a path: `agent_support.py`, `model_response.py`,
`react_lifecycle.py`, `tool_surface.py`, `tool_projection.py`, `tool_events.py`,
`tool_outcomes.py`, `models.py`, `prompt.py`, `task_run.py`, `repair_gate.py`,
`token_budget.py`, `approval_resume.py`, `turn_engine.py`, `turn_lifecycle.py`,
`gateway/server.py`, `permissions/broker.py`, `permissions/store.py`,
`workspace/snapshots.py`, `tools/base.py`, `tools/agents.py`, `db/schema.sql`.

---

## 1. Severity summary

| # | Sev | Area | One line |
|---|-----|------|----------|
| F1 | **P1** | usage / terminal | A post-response accounting or attribution DB failure **discards a successful, already-billed answer** and reports a provider error. |
| F2 | **P1** | tool batch | `Phase C` silently swallows a wrapper exception, leaving `item["result"]=None`; `Phase D` then crashes with `TypeError` (the "fail-open" cap is not fail-open). |
| F3 | **P1** | react loop | Non-repair turns have **no turn/tool-call cap, no deadline, no token budget**, and `turn_timeout` defaults to `0`: the loop can run forever. |
| F4 | **P1** | teardown | `await_joined` is unbounded and swallows cancellation until the inner operation finishes; used in every turn/stream teardown. |
| F5 | P2 | tool batch | `asyncio.wait_for` per-tool timeout does not bound a cancellation-resistant tool; `_run_one` early-return also skips the contact-masking tail. |
| F6 | P2 | artifacts | Untabulated tools are stored as `complete=True` and get reducer views, contradicting the module contract and two inline comments. |
| F7 | P2 | tool batch | A pause (`Needs approval …`) is audited and metered as a **completed** tool call (`tool_call_complete`, `tool.X.calls`). |
| F8 | P2 | tool batch | Tool-call ids supplied by the provider are never de-duplicated (the docstring claims "turn-unique"). |
| F9 | P2 | tool entries | `returncode` is dead: `str(result)` drops the terminal result subclass before `build_tool_entry` reads it. |
| F10 | P2 | approvals | Approved-but-unclaimed approvals **never expire** and silently execute on a later turn matching the same digest. |
| F11 | P2 | approvals | HTTP/headless resume does not settle usage or call `mark_turn_accepted`; the resume terminal reports `tokens_used=0`. |
| F12 | P2 | turn phases | The final flush result is only used for the resident receipt; a lost assistant message still reports `completed`. |
| F13 | P2 | answer phase | Empty-response recovery replaces `state.messages` with a 2-message list, dropping the assembled system prompt for the rest of the turn. |
| F14 | P2 | model step | The queued-worker acknowledgement is appended to `state.messages` on every step while `queued_workers > 0`, never persisted. |
| F15 | P2 | request gate | Serial artifact lookups per model step; full `json.dumps`+tiktoken counting runs inline on the loop in the shadow/degraded path. |
| F16 | P2 | usage | Reservation/settlement does full-prompt tiktoken and a `LEFT JOIN … OR ancestor @> …` scan on the event loop for every model call. |
| F17 | P2 | tool surface | The per-step dynamic tool allow-list is written **after** the schema is computed and is immediately overwritten by the next `_tool_defs()` call. |
| F18 | P2 | authority | `parent_authority_var` is set twice per tool; the first reset token is dropped, so `clear_tool_scope` cannot restore the pre-tool value. |
| F19 | P2 | cancellation | The cancellation-safe flush can write two `[interrupted]` markers for one cancellation (batch path + loop path, both unkeyed). |
| F20 | P2 | performance | Snapshot finalization (git subprocess + file copies) and sync tools (`skill_read`, `tool_load`) run on the event loop; the terminal frame is emitted only after the cleanup tail. |
| F21 | P2 | event terminal | A gateway turn timeout emits `error`, then the still-running inner turn later emits `message.complete`; `_turn_finished` does not cover the timeout path. |
| F22 | P2 | delegation | `_delegate_capacity` can leak a slot if a second cancellation lands in its `finally` (permanent capacity loss until restart). |
| F23 | P2 | delegation | Every `mcp_call`/`mcp_list`/`mcp_describe` re-refreshes the connector service inside the batch; every tool call re-reads the session row fresh. |
| F24 | P2 | dead code | A layer of pass-through wrappers, duplicated constants, and unused seams (list in §6). |
| F25 | P2 | tests | `tests/test_repair_gate.py:154` monkeypatches `agent._append_repair_nudge`, a method the production path never calls; the assertion passes for an unrelated reason. |
| F26 | P2 | sessions | The turn's session comes from the 60 s display cache (deepcopy under a global lock), not the execution-critical fresh read. |

No P0 found. Nothing in the read-only pass proved data corruption on the happy
path; the P1s are "a successful turn can be lost", "an error path can crash the
turn", and "the loop has no bound".

---

## 2. End-to-end walkthrough (gateway prompt → terminal)

```
gateway._prompt
  └─ try_begin_turn claim ─► _run_turn_with_timeout
       └─ _run_turn
            ├─ TurnLifecycle(approval=interactive, hooks)
            ├─ lifecycle.start(): install approval handler, start claim renewal
            ├─ lifecycle.prepare(session): build agent, attach to TurnEngine
            └─ lifecycle.stream()
                 └─ TurnEngine.stream() ─► agent.run_stream() ─► react_loop()
```

1. **`react_loop`** — audit `agent_run_start`, `record_turn_advisory`
   (`wiring.record_triage`/`log_complexity`, guarded), `new_turn_state`
   (resets the dynamic-tool ContextVar, builds `TurnBudget`), then
   `joined_teardown(cleanup=finish_turn)`. `finish_turn` = `end_turn(snapshot)`
   + final flush — see **F4**, **F20**.
2. **`prepare_turn`** — `_prepare_context`:
   `session_manager.get` (cache, deepcopy, **stale up to 60 s**, **F26**) → image
   validation → resident evidence → continuity (`get_recent_context` +
   `get_continuity_history`, both DB) → user chunk queued. Then
   `begin_turn_snapshot` does a *second, fresh* session read via
   `resolve_execution_context` (**F23**), then the user message is flushed
   immediately (AH-015, good), then the auto-parallel gate.
3. **Loop — `prepare_model_step`**: `apply_job_updates`, `apply_steering`,
   `check_stop` (repair-only, **F3**), `_condense_for_budget` (full-history
   scan), `_prime_exploration`, `_acknowledge_queued_workers` (**F14**),
   `_select_tool_defs`, `_inject_exploration_directive`, `_set_dynamic_surface`
   (**F17**), then `evaluate_request`.
4. **Loop — `run_model_step`**: streaming path opens
   `joined_teardown(stream=llm_calls.stream(...))`; settlement of the usage
   reservation happens in the teardown, *after* the `done` event was yielded.
   A settlement `DatabaseError` lands in `except Exception` and returns a
   provider-failure terminal, **throwing away `final_response`** (**F1**).
   Non-stream path has the same hole through `usage.complete_call` (**F1**).
5. **Tool step — `run_tool_step`**: persists the assistant preamble, then the
   batch:
   - Phase A `_plan_batch`: parse/validate, `_ensure_tool_call_id`, denial
     checks per agent allow-list **and** per step surface.
   - Phase B `_start_events`: one start per named call, request order.
   - Phase C `_completion_events`: `asyncio.as_completed`, up to 8 concurrent
     (`delegate` gets its own semaphore). Completions are yielded as they
     finish; `except Exception: continue` can drop a call (**F2**); pauses get
     "completed" metrics (**F7**); timeouts are soft (**F5**).
   - Phase D `_record_batch`: provider order, `_ensure_artifact_view` →
     `_record_tool_action` (chunk + approval retirement + `tool_calls_made`),
     then `append_tool_messages`. `finally` calls `finalize_completed_tools`
     again (idempotent, correct on cancellation).
   Then one flush (result ignored, **F12**), `finish_tool_batch`: delegated tokens → pauses →
   stagnation (**F26**) → task-run/exploration observe → one nudge.
6. **`finish_answer`** — empty recovery (**F13**), repair/verification nudges,
   `finish_turn_completion`: assistant chunk → flush → `update_activity` →
   audit → consolidation task → response → learning review →
   `mark_turn_accepted` (**F1**).
7. **Terminal** — `_LoopTerminal` → `StreamEvent(type="done")` → adapter →
   `TurnEngine._translate("done")` sets `_final` → gateway finally:
   `lifecycle.close()` (join tasks → close provider → release claim, up to
   ~17 s worst case, **F20/F21**) → `flush_tail` delta → `message.complete`.
   On timeout, the timeout path emits `error` first and cannot suppress the
   late `message.complete` (**F21**).

Approval pause/resume (headless):
`_guard_tool` catches `NeedsApproval`, records `_needs_approval`, the item is
recorded as a tool call with `outcome="paused"`, `finish_tool_batch` returns
`pause_response`, the turn terminal carries `needs_approval` (and
`AgentResponse.__post_init__` also derives pauses from tool entries), the claim
is released, and the approval row stays `pending`.
On resolve, a new turn re-issues the tool; `broker.guard` →
`find_approved_unclaimed` → `claim_execution` → execute → `record_action` →
`complete_execution(completed)`. Retirement is correct; expiry is not
(**F10**), and the HTTP/SSE resume path does not settle the turn's usage
(**F11**).

---

## 3. P1 findings

### F1 — Accounting/attribution failure discards a successful, billed answer

**Severity:** P1 (correctness, silent loss)

**Where:**
- `machina/core/usage.py:328-346` — after `provider.complete(...)` succeeds,
  the settle block is wrapped in `try/except Exception: raise DatabaseError`.
- `machina/core/continuity.py:230-248` — `finish_usage` re-raises every
  settlement failure as `DatabaseError`.
- `machina/core/llm_calls.py:130-131` — `except (UsageBudgetExceededError,
  DatabaseError): raise` (no retry, no fallback).
- `machina/core/react_phases.py:262-288` (stream) and `:302-313` (non-stream) —
  the generic `except Exception` converts that `DatabaseError` into
  `terminal_for_provider_failure(...)`, i.e. `outcome="failed"`, content
  `"LLM provider error: usage accounting unavailable"`.
- `machina/core/turn_phases.py:325` `await session_manager.update_activity(...)`
  and `:345` `await mark_turn_accepted(...)` — same class in the terminal path
  (`usage.py:686-710` wraps the attribution failure in `DatabaseError`); both
  run **before** the `AgentResponse` is returned, unguarded.

**Evidence.** Stream path:

```python
# react_phases.py:247-261
async with joined_teardown(
    stream=agent._stream_llm_with_retry(...)
) as events:
    async for event in events:
        ...
        elif event.type == "done":
            final_response = event.response       # answer is in hand
            yield record_stream_usage(...)
# __aexit__ -> llm_calls.stream cleanup -> self.finish(...) -> DatabaseError
except Exception as e:                            # react_phases.py:277
    yield _LoopTerminal(await terminal_for_provider_failure(...))
```

`final_response` is never consulted on the exception path. The answer text was
already streamed to the user, the provider was already paid, and the durable
assistant chunk may already exist (`finish_turn_completion` is never reached,
but `run_tool_step` may have persisted the preamble) — yet the turn terminal is
`failed`. The same happens non-stream at `usage.py:319→346` and at
`turn_phases.py:325/345` where the answer has been flushed and displayed but
`AgentResponse` is never returned.

**Why it matters.** A transient DB blip (pool recycle, failover) after a
successful model call turns a good turn into a red error and, for `F1b`
(`mark_turn_accepted`), also drops the accepted-completion attribution for a
turn the user already saw.

**Fix.**
- Distinguish *reservation* failure (fail closed, correct) from *settlement*
  failure. Keep the response: `try: await self.finish(...) except
  DatabaseError: record_failure("usage.settle", ...)`; return `response` with
  `usage_basis="missing"` (the ledger already keeps the conservative
  reservation via `status='reserved'` + startup cleanup).
- In `run_model_step`, when `final_response is not None`, an exception from
  teardown must not become a provider terminal; log and continue.
- Wrap `update_activity`/`mark_turn_accepted` in the terminal path; a failure
  must downgrade attribution, not the answer.
- Add a regression test: provider returns, `usage_store.finish` raises →
  `AgentResponse.outcome == "completed"` and `tokens_used` still set.

---

### F2 — Phase C swallows a call; Phase D crashes on the `None` result

**Severity:** P1 (correctness: one tool error fails the whole turn; contract break)

**Where:**
- `machina/core/tool_batch.py:477-484`:
  ```python
  for coro in asyncio.as_completed(tasks):
      try:
          finished = await coro
      except DelegationAccountingError:
          raise
      except Exception:
          continue                     # item["result"] stays None
  ```
- `machina/core/tool_batch.py:592-616` (Phase D assumes `item["result"]` is a
  string; `"elapsed_ms" not in item` skips hooks, then
  `_ensure_artifact_view(item, ...)`).
- `machina/core/tool_views.py:271-283` — the fail-open handler calls
  `_blind_cap(result_str, ...)`, which at `:163-176` does
  `len(result_str)` / `result_str[:kept]` and raises again for `None`.
- `machina/core/tool_views.py:286-315` — no non-`str` guard in
  `ensure_item_artifact_view`.

**Evidence (reproduced read-only).** Driving `ToolBatchExecutor.execute_stream`
with a host whose `_run_one` raises (simulating any future wrapper error inside
`_bounded`, e.g. a tracing/context failure) produces:

```
boundary failed: tool_views.bounded_tool_view error_type=TypeError
event tool_call
EXC TypeError object of type 'NoneType' has no len()
```

The tool call is announced (`tool_call`) and then **no** `tool_result` is
emitted, no provider reply is appended, and the exception is a raw `TypeError`
from `len(None)` inside the exception handler — not the typed
`Error: …` result the batch contract promises. `run_tool_step` then takes its
`except BaseException` branch and aborts the turn, so one tool's internal bug
kills the whole turn with no transcript entry.

**Why it matters.** The module docstring (`tool_batch.py:1-16`) and
`ToolBatchHost` protocol (`:118-127`) promise "record every item" and
"fail-open". Both are violated on this path. The trigger is any exception that
escapes `_run_one`'s normal path (its post-processing tail, or `_bounded`'s
tracing enter/exit) or any non-`str` result.

**Fix.**
- Phase C: on a generic exception, set `item["result"] = f"Error: {e}"`,
  `item["_failed"] = True`, `item["elapsed_ms"] = ...` (idempotently), append to
  `completion_order`, and emit the completion event; never `continue` silently.
- `_blind_cap`: coerce `text = result_str if isinstance(result_str, str) else
  str(result_str or "")` before any `len`/slice.
- `ensure_item_artifact_view`: if `not isinstance(item.get("result"), str)`,
  normalize to an error string first.
- Test: make `_run_one` raise and assert a `tool_result` event + durable entry.

---

### F3 — Non-repair turns have no loop bound and no default turn timeout

**Severity:** P1 (runaway/hang; the audit explicitly asks for unbounded loops)

**Where:**
- `machina/core/task_run.py:629-652` — `TaskRunPolicy.stop_reason` enforces
  `max_turns` / `max_tool_calls` only under `if not self.active: return None`
  (`:646-647`), and `active = is_repair_task(user_message)` (`:453`).
- `machina/core/task_run.py:533-540` — `observe()` increments `turns` /
  `tool_calls` only when `active` (`:547`, `:553`).
- `machina/core/turn_state.py:96-116` + `machina/core/repair_gate.py:105-115`
  and `machina/core/token_budget.py:60-70` — the repair deadline and repair
  token budget are both gated on `is_repair_task(...)`.
- `machina/core/config.py:224` / `:836` — `"turn_timeout": 0` (no timeout).
- `machina/core/agent.py:182-183` — the comment states the design: "Unbounded
  tool calls: the ReAct loop runs until the model stops calling tools (or
  context/usage budgets stop the turn)." For a non-repair turn those budgets
  do not exist.

**Evidence.** The remaining bounds for e.g. "add a feature" are only:
- `_is_exploration` listing budget (only consecutive `list_files`/`ls`),
- `_RECALL_TOOLS` cap,
- `repeated_action` after 3 identical tool+args (`task_run.py:626-631`,
  tracked even when inactive),
- the request gate. In the wired path the projector drops older round groups
  (`min_recent_groups=1` protects only the newest), so a growing transcript
  does **not** by itself trip the gate; only the pinned/required units (system
  prompt, latest group, pins) must fit. `condense_history` additionally shrinks
  old tool results to 700 chars (`prompt.py:233-291`). A model that emits small,
  slightly-varying calls can therefore iterate for hours inside one window.

`delegate` is additionally exempt from the per-tool timeout in
`tool_batch.py:861-867` and, for `get_current_principal() == "headless"`, the
delegate tool itself awaits the child turn without a limit
(`machina/tools/agents.py:292-315`).

**Fix.**
- Enforce `max_turns`/`max_tool_calls` regardless of `active` (they are already
  configured via `MACHINA_TASK_RUN_MAX_TURNS`/`_MAX_TOOL_CALLS`,
  defaults 60/150). Keep the repair-specific nudge logic separate.
- Give `turn_timeout` a non-zero default (even 3600) so the transport has a
  backstop; the gateway already implements approval-aware accounting.
- Add a golden scenario: 61 tool-free model steps for a non-repair prompt must
  stop with `TASK_RUN_TURN_LIMIT_TEXT`.

---

### F4 — `await_joined` is unbounded and swallows cancellation

**Severity:** P1 (hang on cancellation-resistant work; locks the claim)

**Where:** `machina/core/background_tasks.py:206-223`:

```python
task = asyncio.ensure_future(operation)
try:
    return await asyncio.shield(task)
except asyncio.CancelledError:
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue            # unlimited
        except Exception:
            break
```

Call sites on the turn path (all of them teardown or persistence):
`react_loop.py:79` (`finish_turn` cleanup), `react_phases.py:101` (same),
`react_phases.py:375-377` (cancellation flush),
`tool_batch.py:190` (non-stream `execute`), `tool_batch.py:520-530`
(`finish_batch` gather + finalize), `llm_calls.py:111`
(`joined_teardown` around the provider stream), `tool_results.py:66` and
`:147`, `turn_phases.py:381`, `usage.py:324/337`, `orchestrator.py` indirectly.

**Evidence.** `joined_teardown` (`background_tasks.py:226-240`) always wraps
its `aclose()`/cleanup in `await_joined`; a provider generator whose
`aclose()` blocks (httpx socket teardown against a half-open connection) or a
DB write that outlives the pool has **no deadline**. Because the `while` loop
consumes every cancellation and only re-raises after the inner task finishes,
the caller cannot observe cancellation until then; if the operation never
finishes, the turn task stays alive holding the claim and renewal.
`react_loop` never reaches its `except BaseException`, so the gateway's
`request_stop` (0.1 s join) emits `turn.cleanup_pending` while the turn keeps
the claim indefinitely.

`await_joined_bounded` (`:158-203`) already exists and is used only by
shutdown/turn-engine paths; the turn path uses the unbounded variant.

**Fix.** Use `await_joined_bounded(..., timeout=..., label=...)` in
`joined_teardown` and in every persistence seam on the turn path (or give
`await_joined` an optional deadline and quarantine/observe on expiry). A
quarantined join must still be strongly referenced (the helper already does
this) so the DB/provider handle is not GC'd mid-write.

---

## 4. P2 findings — tool batch, results, artifacts

### F5 — Per-tool timeout is a soft bound; the early-return skips the masking tail

**Where:** `machina/core/tool_batch.py:861-867` (`asyncio.wait_for(execution,
timeout=run.timeout)`), `:659-661` (early return), `:676-682`
(`note_skill_read` / `mask_turn_contact` / `elapsed_ms`).

`asyncio.wait_for` cancels the inner task and then **waits for it to finish**.
A tool that catches `CancelledError` (or runs blocking work in a thread) is not
bounded by `_TOOL_TIMEOUTS`; `run_tool_step`'s batch task cannot complete, and
the outer `await_joined` (F4) then hangs. The only tools that cooperate today
are async, but `mcp_call` and `terminal` subprocess wrappers are the likely
future offenders.

Second issue on the same lines: when the inner task completed during
cancellation, `_run_one` returns at `:660-661` (`isinstance(e,
asyncio.TimeoutError) and "elapsed_ms" in item`) and therefore skips
`note_skill_read` and `mask_turn_contact`. `mask_turn_contact`
(`tool_outcomes.py:36-43`) is the only thing that keeps
`resident_contact_email`'s address out of stream events, artifacts, and
history. Today only connectors raise `CompletedOnCancellation`
(`connectors/service.py:141-234`), so the leak is latent — but the invariant is
name-based, not path-based.

**Fix.** Bound with `asyncio.wait({task}, timeout=...)`; on timeout cancel and
**do not** await the cancelled task (track it as a quarantine task). Move the
post-processing tail into a `finally` so it runs on every exit.

### F6 — Untabulated tools are stored as complete; the contract text is stale

**Where:** `machina/core/tool_views.py:95-106` returns a `bool` (`marker is
None → False`), so `complete = not upstream` at `:223` is **always** `True` or
`False`, never `None`. Yet:
- module docstring `:13-20`: "Untabulated producers are recorded as unknown
  and are never reported complete."
- inline comment `:221-223`: "Tri-state: True only when the producer is
  audited complete; unknown provenance stays None so nothing is ever silently
  complete (C07)."
- `:250` `if reducers_enabled and upstream is False:` — true for every
  unlisted tool, so reducers run and their disclosure claims an exact original.
- `machina/core/artifacts.py:182-188`: completeness "is recorded from the
  caller's audited knowledge and never inferred into a positive claim".

`_UPSTREAM_TRUNCATION_MARKERS` (`:88-92`) only covers `terminal`, `read_file`,
`learn_directory`. `search_files`, `web_research`, `web_crawl`, `opencli`,
`browser_verify` etc. are untabulated; any that truncate produce an artifact
marked complete.

**Fix.** Either return `None` for untabulated producers (restores C07; note the
comment says that previously "disabled reducers … for every unlisted tool", so
also allow a reducer path for `complete is not False` with an "unknown
completeness" disclosure), or table each producer's truncation marker and drop
the stale comment. Do not keep code and three docstrings disagreeing.

### F7 — Pauses are audited/metered as completed calls

**Where:** `machina/core/tool_batch.py:490-494` (Phase C records latency,
`tool.<name>.calls`, and `record_error` only on `Error:`), `:590-602` (Phase D
`else` branch runs `plugin_registry.dispatch("on_tool_result", …)` and
`audit_log("tool_call_complete", …)` for items whose `result` came from
`_guard_tool`'s `NeedsApproval` at `:801-826`).

`tool_outcome(item)` correctly labels the item `"paused"`
(`agent_support.py:129-144`), so the durable entry is right while the audit
event, plugin hook, and metrics say "completed". A plugin that counts
successful tool calls, or an operator reading `tool_call_complete`, sees a
human-gated action as a success.

**Fix.** Branch on `item.get("_needs_approval") or
item.get("_needs_approvals")` before the hooks: emit `tool_call_paused` and
`tool.<name>.paused`, skip `on_tool_result` (or pass a typed outcome).

### F8 — Provider tool-call ids are never de-duplicated

**Where:** `machina/core/prompt.py:98-109`:

```python
call_id = str(tool_call.get("id") or f"call-{uuid.uuid4().hex}")
tool_call["id"] = call_id
```

The docstring promises "non-empty, turn-unique". An existing id is accepted
verbatim; two calls in one assistant message with the same provider id produce
duplicate `tool_call_id`s in the assistant message and both tool replies. On
the provider side OpenAI rejects duplicate ids; on the UI side
`TurnEngine._pair_tool` (`turn_engine.py:540-553`) keys `_open_tools` by id and
overwrites, so the first completion is attributed to the wrong start.

**Fix.** Within `_plan_batch`, track seen ids and rewrite collisions
(`${id}#2`) after `_ensure_tool_call_id`; or enforce uniqueness in
`_ensure_tool_call_id` with a passed-in set. Add an adversarial test.

### F9 — `returncode` never reaches `tool_calls_made`

**Where:** `machina/core/tool_entries.py:27-29`:

```python
returncode = getattr(result_str, "returncode", None)
```

`result_str` is `item["result"]`, and `_run_one` at
`machina/core/tool_batch.py:680` does `item["result"] = str(result)`, which
converts the `str` subclass from `machina/tools/terminal.py:82-85`
(`TerminalResult` with `.returncode`/`.is_error`) into a plain `str`.
`build_tool_entry` is only called afterwards (`tool_results.py:120`), so the
branch is dead for every tool. `task_run._failed` also reads
`entry.get("returncode")` (`task_run.py:389-393`), which never exists.

**Fix.** Before `str(result)`, copy `returncode = getattr(result,
"returncode", None)` and `is_error` onto the item, and read them in
`build_tool_entry`; or keep the typed result in `item["_result_obj"]`.

### F10 — Approved-but-unclaimed approvals never expire

**Where:** `machina/permissions/store.py:972-982` — the
`find_approved_unclaimed` query has no `created_at` bound; `broker.py:303-329`
(`_guard_headless`) resumes on digest match; `config.py:502`
`"approval_timeout": 0` means the card itself never expires.

A user approves `terminal(rm -rf build)` at 10:00; the turn ends for another
reason before execution; at 16:00 a model in the same session re-emits the same
argv/cwd and it executes with no card. The digest binds the exact action, so
this is not escalation — but it is an unbounded grant in time, and the approval
is invisible in `list_pending` (status `approved`).

**Fix.** Bound resume to the live turn window (e.g.
`created_at > now() - interval '30 minutes'`, mirroring
`usage.mark_accepted`), or expire approved rows on a timer; surface
`approved` (unclaimed) rows in the approvals list so the operator can see them.

### F11 — HTTP/headless resume does not settle or attribute usage

**Where:** `machina/core/approval_resume.py:70-99` builds
`AgentResponse(content=…, tool_calls=made, needs_approval=pauses)` with default
`tokens_used=0`, `iterations=0`, and never calls
`finish_turn_completion`/`mark_turn_accepted`. `TurnEngine.pauses`
(`turn_engine.py:281-299`) works, so the pause contract is fine, but the
terminal shows 0 tokens and the accepted-completion cost metric
(`usage.summary` → `costPerAcceptedCompletionUsd`) is understated for every
resumed action.

**Fix.** Settle from the approval's recorded reservation if available, or carry
`response.usage` through the resume execution and call `mark_turn_accepted`
when the resumed action completes.

---

## 5. P2 findings — turn phases, state, context

### F12 — Final-flush failure is not disclosed

**Where:** `machina/core/turn_phases.py:322-325`:

```python
flushed = await self.agent._flush_pending_chunks(pending_chunks)
if receipt and flushed:
    receipt.persisted = True
await session_manager.update_activity(session_id)
```

`flushed` is only consumed by the resident receipt. For every non-resident
turn a failed flush (`tool_views.py:387-396` catches the exception and returns
`False`) means the final assistant message is missing from
`context_chunks`, the UI shows the answer, `outcome="completed"`, and
`mark_turn_accepted` runs (F1b). `append_assistant_content`
(`turn_phases.py:348-362`) has the same blind spot for the pre-tool preamble.
`finish_turn` then drops the retained list when the `TurnState` is collected
(`react_phases.py:96-101`), despite `tool_views.py:378-383` claiming the chunks
are "retained for a later retry".

**Fix.** If `flushed` is False: retry once, then set a typed flag on the
response (`outcome` stays but add `persisted=False` via a field/metadata) and
`audit_log("agent_answer_persist_failed", …)`. Do not claim completion
silently.

### F13 — Empty-response recovery replaces the turn's message list

**Where:** `machina/core/react_phases.py:402-421`:

```python
(recovery, recovery_messages, recovery_tokens) = await agent._continue_after_empty_tool_turn(...)
...
if response.tool_calls:
    state.messages = recovery_messages
```

`recovery_messages` (`turn_phases.py:191-210`) is a generic system message
("Continue the task after completed tool work…") plus a user message — **not**
the assembled system prompt, persona, project instructions, memory/RAG
evidence, or `required_tail`. From this point on, every subsequent model step
uses the reduced list, so the remainder of the turn runs without the agent's
identity, skills, or the user's pinned context. The docstring calls it a
"fresh continuation"; the irreversible assignment at the call site is not
documented and is not restored.

**Fix.** Apply the recovery messages only for that one request (pass them to
`run_tool_step`/`run_model_step` as an override) or re-inject the original
`state.messages[0]` system message and previous user turn after the recovery
response.

### F14 — Queued-worker acknowledgement accumulates per step

**Where:** `machina/core/model_step.py:71-87`. `queued_workers` is recomputed
from the cumulative `state.tool_calls_made` on every prepare, so once a
coordinator queues a worker the condition stays true; each iteration appends
another copy of "The worker batch is queued…" to `state.messages` and never
persists it to `pending_chunks`. The normal path ends after one extra step
(`finish_model_response` clears `tool_calls`), but the empty-recovery/denied-
tool loop can iterate and duplicate the instruction.

**Fix.** Append once (a `state` flag or `result.queued_workers` comparison) and
either persist the synthetic message or give it an explicit ephemeral role that
`condense_history` knows about.

### F15 — Request gate: serial lookups, inline tokenization

**Where:**
- `machina/core/request_gate.py:206-214` — `for handle in sorted(set(...))`
  awaits `artifact_store.lookup` serially, once per retained artifact, on
  **every** model step.
- `machina/core/request_gate.py:313` — when `request_projection_enabled` is
  off or the wired path degraded (`:416-430` returns `None`), `counter(messages)`
  runs `json.dumps` + tiktoken over the full transcript and every tool schema
  inline in the loop (`prompt.py:176-199`). The wired path deliberately
  offloads `project_request` to a thread (`:415`) but the fallback does not.
- `machina/core/request_gate.py:227-233` — `provider_messages_to_units` and
  `_artifact_handles` re-scan every tool message per step.
- **Gate bypass:** the auto-parallel planner and supervisor synthesis
  (`machina/core/orchestration/auto.py:75-110`, `:173-214`) call the provider
  directly from `prepare_turn`, before/around any `evaluate_request`. A plan
  prompt that exceeds the provider window is caught and falls back to the
  normal loop (`react_phases.py:156-163`), so this is not a hang — but it is a
  second, ungated provider path with its own cost.

**Fix.** `await asyncio.gather(*(lookup(h) for h in handles))`; run the
fallback counter in `asyncio.to_thread` (or reuse the estimate produced by the
projector); cache handle→record per turn.

### F16 — Usage reservation/settlement cost in the request hot path

**Where:**
- `machina/core/usage.py:78-90` `_estimate_tokens` does `json.dumps` +
  `get_token_count` (tiktoken) synchronously; called from `reserve` at `:433`,
  which every model call awaits on the loop.
- `machina/core/usage.py:473-491` — the budget aggregate uses
  `LEFT JOIN llm_usage ON usage.agent_id = identifier OR
  usage.ancestor_agent_ids @> ARRAY[identifier]` (and the session equivalent).
  The `OR` defeats the plain indexes; this scans `llm_usage` per scope per
  reservation whenever budgets are configured.
- `machina/core/usage.py:609-631` — `finish` does a separate
  `SELECT provider` before the `UPDATE`, i.e. 2 round trips per call; fold it
  into `UPDATE … RETURNING` / a CTE.
- `machina/core/usage.py:731-748` — `summary` runs 3 aggregate queries; called
  per delegation by `orchestrator._charged_child_tokens` (`:1000-1021`).
- `machina/core/tool_results.py:109` and `:118` — `get_token_count(result_str)`
  tokenizes the **full** result (unbounded, could be MBs) on the loop, only to
  store a payload capped at 65 536 chars (`:21`).

**Fix.** Estimate off-loop (`asyncio.to_thread`) or reuse the gate's count;
split the `OR` into two indexed queries (`agent_id = ANY($1)` and
`ancestor_agent_ids && $1`) with a GIN index; single-statement settle.

### F17 — Two writers for the dynamic tool surface

**Where:** `machina/core/tool_surface.py:48-50`:

```python
if getattr(agent, "dynamic_tools", False):
    set_dynamic_allowed_tools(agent.allowed_tools)   # runs on every _tool_defs()
    ordered = active_tool_definitions(ordered)
```

Then `machina/core/model_step.py:153-160` computes `tool_defs` **before**
`_set_dynamic_surface`, which writes the *lean* list
(`tool_projection.py:75-76`). `active_tool_definitions`
(`tool_projection.py:109-121`) never consults `_allowed_tool_names`, so the
lean surface is enforced only (a) opportunistically while `tool_load` executes
and (b) by `task_run.filter_tool_defs`, which **fails open** when nothing
matches (`task_run.py:533-540` `return selected or tool_defs`). If a registry
lacks the repair names, the full surface is advertised and executable while
`_allowed_tool_names` is lean.

**Fix.** Compute the step surface once: pass the allowed set into
`active_tool_definitions`, drop the `set_dynamic_allowed_tools` call from
`visible_tool_definitions`, and make the filter return an empty list (with an
explicit audit) instead of failing open when the lean policy is active.

### F18 — Authority ContextVar is published twice; first token dropped

**Where:** `machina/core/tool_authority.py:53-54` sets
`run.authority_token = _pav.set(merged)`. Then
`machina/core/tool_batch.py:733` calls `_pav.set(run.merged)` again after
`check_mode_cap`/`max_mode`/`terminal_backend` adjustments, overwriting the
ContextVar without capturing a new token. `tool_scope.clear_tool_scope`
(`:65-71`) resets the **second** token, restoring the first overlay rather than
the pre-tool value.

Today this is benign only because `_run_one` always runs in a per-item task
whose context is discarded. The `ToolBatchHost`/`AuthorityRun` protocol
documents `authority_token` as "the ContextVar reset token back to the caller",
so any future non-task invocation leaks the overlay.

**Fix.** Capture `token = _pav.set(...)` at the final write and reset that; or
have `_authorize_and_execute` mutate `run.merged` and re-set via a helper that
returns the token, and delete the earlier `set` in `publish_authority`.

### F19 — Duplicate `[interrupted]` marker on one cancellation

**Where:** `machina/core/turn_phases.py:383-426`. When `receipt` is `None`, the
method always writes a new marker chunk (`add_chunk`,
`chunk_type="assistant_message"`) — it is not keyed by turn or chunk id. Both
`run_tool_step`'s `except BaseException`
(`react_phases.py:375-377`) and `react_loop`'s `except BaseException`
(`react_loop.py:185-188`) call it, and `run_model_step`'s cancellation handler
calls it a third time (`react_phases.py:265-272`). With `pending_chunks`
retained after a partial flush, each call appends another marker.

**Fix.** Make the marker idempotent per turn: write it once
(`state`/`receipt` flag, or a deterministic chunk id derived from turn id) and
have the second caller skip when the marker is already durably acknowledged.

### F20 — Synchronous work on the event loop at turn end / in tools

**Where:**
- `machina/core/react_phases.py:96-101` → `machina/workspace/snapshots.py:819-833`
  `end_turn()` runs `snapshot.capture_terminal()` (`git diff --name-only`,
  `git ls-files`, `git cat-file`) and `snapshot.finish()` (per-file hashing and
  backup copies) synchronously. Snapshots are on by default
  (`config.py:496`). The same sync git capture is triggered from the terminal
  tool (`tools/terminal.py:473-478`).
- `machina/core/tool_batch.py:203-208` — non-stream `execute` prints
  `console.print` (rich) inside the batch loop.
- `machina/tools/base.py:352-356` — sync tool functions run inline (4 today:
  `skill_list`, `skill_read`, `skill_resource`, `tool_load`; `skill_read` does
  file I/O).
- `machina/core/turn_engine.py:615-670` + `gateway/server.py:2069-2116` — the
  terminal frame is emitted only after join (1.7 s) + provider close (≤5 s) +
  claim release (≤5 s) + renewal join (≤5 s); the worst-case ~17 s delay is
  invisible to a UI that has already received the streamed text.

**Fix.** `await asyncio.to_thread(end_turn, snapshot)` (keeping the
ContextVar clear on the loop side), run sync tools via `to_thread`, and emit
the terminal/`message.complete` before closing owned resources (the claim
release can follow on the deferred-close path).

### F21 — Gateway timeout emits two conflicting terminals

**Where:** `machina/gateway/server.py:2198-2216` (timeout branch writes
`error: turn timed out` then `request_stop`, which may write
`turn.cleanup_pending`) and `:2116` (`complete(...)` in the always-run
`finally`). `complete()` guards duplicates with `self._turn_finished`
(`:1801-1803`), but the timeout/error branch never records the turn there, and
the inner `_run_turn` continues in the background. When it eventually finishes
(or is cancelled by `request_stop`), its `finally` calls `complete()` and
emits a second terminal frame (`message.complete`, possibly
`cancelled=False` if the model finished in the same instant).

**Fix.** On the timeout path, mark `_turn_finished` (with a distinct
`timed_out` terminal) before returning, or have `complete()` consult a
transport-level terminal marker set by `request_stop`.

---

## 6. P2 findings — delegation, sessions, dead code

### F22 — `_delegate_capacity` slot can leak

**Where:** `machina/core/orchestrator.py:78-97`:

```python
finally:
    async with condition:          # Lock.acquire() is a cancellation point
        active[0] -= 1
        condition.notify_all()
```

A first cancellation unwinds the body and runs the finally; a second
cancellation delivered while awaiting the condition's lock skips the decrement
forever. Each leaked slot reduces `max_delegate_concurrency` for the process
until restart. (The tool's 30 s setup wait at `tools/agents.py:264` turns
starvation into a typed error rather than a hang, which contains the blast
radius.)

**Fix.** Decrement synchronously (no await) and notify with a shielded
`condition.notify_all()` inside `asyncio.shield`, or use a plain counter with a
loop-level `asyncio.Event`/semaphore whose release path cannot be cancelled.

### F23 — Redundant DB/network reads per tool and per turn

**Where:**
- `machina/core/tool_batch.py:717-721` — `resolve_execution_context` calls
  `session_manager.get_fresh(...)` (`execution_context.py:98-123`), a
  cache-bypassing `SELECT` of the full session row (including
  `state_msgpack`) for **every** tool call. 8 parallel tools → 8 reads.
- `machina/core/tool_batch.py:742-745` — `runtime_services.get_connector_service().refresh()`
  on every `mcp_call`/`mcp_list`/`mcp_describe`, including multiple calls in
  one batch.
- `machina/core/react_lifecycle.py:58-67` — a second fresh session read at
  turn start (after `context_prep.py:125` already read it from cache).
- `machina/core/orchestrator.py:356`, `:430`, `:509` — up to three
  cache-bypassing `get_fresh(parent_session_id)` reads per delegation (goal,
  full-authority session, route).
- `machina/core/request_gate.py:206-214` — serial artifact lookups (F15).

**Fix.** Resolve the execution context once per batch/turn and pass it into
`_authorize_and_execute`; refresh connectors once per batch when any connector
tool is present; reuse the turn's session snapshot for the workspace read.

### F24 — Dead code, duplicated constants, and pass-through layers

| Location | Finding |
|---|---|
| `agent.py:96` | `console = Console()` never used in the module. |
| `agent.py:131-138` | `_GrowthListener` / `_growth_listeners` duplicate the live registry in `agent_support.py:41-42`; the re-exported `add_growth_listener` writes the other list. |
| `agent.py:150` + `:72` | `MAX_PENDING_LEARNING_REVIEWS = 16` duplicates `post_turn.py:30`; only `post_turn`'s copy is enforced. |
| `agent.py:373-374` | `_tool_entry` has no production caller (`tool_results.py:46` calls `build_tool_entry` directly). |
| `agent.py:399-433` | `_append_repair_nudge` has no production caller; `turn_phases.maybe_continue_unchanged_repair` calls its own method at `:115` (see F25). |
| `agent.py:133-144` + `:310-397` | 14 one-line delegators to `tool_results`/`turn_phases`; each call traverses 2–4 identical layers (`agent._append_tool_messages` → `ToolResultRecorder.append_tool_messages` → `prompt.append_tool_messages`; `_record_tool_action` → `record_action` → `await_joined(record_action_joined)`). Documented as compat, but it hides the only place a bug can be fixed. |
| `react_phases.py:91-93`, `:202-224` | `new_turn_state` and `prepare_model_step` are pure pass-throughs to `react_lifecycle.build_turn_state` / `model_step.prepare_model_request`. |
| `react_phases.py:194-199`, `:384-385`; `react_loop.py:182-183` | `ToolResult.replanned` is written and never read (the loop continues regardless). |
| `react_terminals.py:70-82` | Stagnation persistence is selected by **prose sniffing** `"repeated identical tool action" in stop.text.lower()`, contradicting the "typed outcomes, never prose" rule in `models.AgentResponse`. A copy-edit to `TASK_RUN_REPEAT_ACTION_TEXT` silently disables durable stagnation state. |
| `tool_views.py:204-211` | `if len(result_str) <= limit: return result_str, None` is unreachable — the same check already returned at `:202-203` for every tool. |
| `tool_batch.py:72` vs `:751-758` | `_TOOL_TIMEOUTS["terminal"] = 60.0` is always overwritten by `_resolve_spec`'s terminal branch. |
| `session.py:201-214` | `update_state` is documented as test-only; no production caller. |
| `orchestrator.py:231` and `:242` | `cap_child_authority` is applied twice (build-time `tools` variable, then a manual `allowed_tools` intersection). |
| `turn_flow.py:83-91` | `audit`, `flush`, and `record_stagnation_state` sit outside the `try` that guards `check_stagnation`; a controller write failure aborts a turn whose model batch already ran. Contrast with the module's own "any failure skips the hook silently" contract at `:74-82`. |
| `react_terminals.py:104-120` | `terminal_for_budget` reports `iterations=state.iteration` while `terminal_for_stop`/`provider_failure_response` report `+1`; it also does not schedule consolidation. |

**Fix.** Delete the dead wrappers/constants, keep one growth registry, give
`TurnStop` a typed `reason_code` instead of sniffing text, and wrap the
stagnation persistence in the same guard as the fold. (Note: the
`agent.py` ceiling comments say these layers exist to keep the file under a
line ratchet — if that ratchet no longer exists, remove the indirection; if it
does, the ratchet is the thing to fix.)

### F25 — Test exercises a seam that no longer exists

**Where:** `tests/test_repair_gate.py:154-157` does
`agent._append_repair_nudge = MethodType(...)` on a `SimpleNamespace`, then
calls `maybe_continue_unchanged_repair`, which calls
`self.append_repair_nudge` (`turn_phases.py:115-122`) — not the patched
attribute. The test's `append.assert_awaited_once()` passes because the real
`TurnPhases.append_repair_nudge` did the work; it does not prove the
monkeypatched seam is used. No test asserts the `agent._append_repair_nudge`
wrapper at all.

**Fix.** Drop the stale patch (and the dead wrapper), or make the phase call
`self.agent._append_repair_nudge` if the seam is still desired.

### F26 — Stale-cache session read for the turn

**Where:** `machina/core/context_prep.py:125` uses `session_manager.get`
(60 s TTL, deepcopy) for the turn's session, then uses `session.goal`,
`session.state` (request-gate pins), `session.model/provider` (turn model), and
writes `context_window`/`context_budget` on the copy. `session.py:162-172`
documents `get` as the *display* cache and `get_fresh` as the
execution-critical read; `agent_factory`/`execution_context` follow that rule,
`_prepare_context` does not. A model/provider/goal change made by another
worker (or the same worker via a non-invalidating path) is invisible for up to
60 s. `get` also holds `asyncio.Lock` while `copy.deepcopy`-ing the whole
session (including unpacked state) on every hit — a per-turn serialization
point across all sessions (`session.py:65-73`).

**Fix.** Use `get_fresh` at turn start (one read), keep the cached copy only
for display; deepcopy outside the lock (snapshot the reference under the lock,
copy after release) or store an immutable row.

---

## 7. Verified working (read + targeted tests)

1. **Tool-call pairing and ordering.** Starts are emitted in request order
   before any execution (`tool_batch.py:408-424`); completions are yielded as
   they finish with a stable `tool_call_id` (`:495-501`); persistence and
   provider replies follow provider order (`:534-620`). Pinned by
   `tests/test_tool_batch_phases.py::test_completions_are_as_ready_but_recording_is_provider_ordered`
   (`starts == [a,b,c]`, `completions == [c,b,a]`, records `[a,b,c]`) and the
   `concurrent-tools` golden trace. ✅
2. **Denial and malformed-call handling.** Missing name, invalid JSON, static
   allow-list denial, and step-surface denial all produce typed error replies
   without executing (`tool_batch.py:281-404`); pinned by
   `tests/test_tool_batch_adversarial.py` (4 tests) and
   `test_tool_batch_phases.py::test_malformed_batch_produces_replies_but_no_events_or_records`. ✅
3. **Cancellation mid-batch.** The slow call is cancelled, the completed call is
   recorded and appended exactly once, and the batch raises `CancelledError`
   (`tool_batch.py:512-530`, `:617-620`; `tool_results.py:151-175`). Pinned by
   `test_cancellation_mid_batch_cancels_the_slow_call_and_records_completed_work`
   (final `pending == ["fast"]`, `made[1:] == ["fast"]`). ✅
4. **Approval retirement.** Claimed actions retire on record
   (`tool_results.py:76-135`), on cancellation (`tool_batch.py:868-882`), and
   via the finalize retry (`tool_results.py:151-175`); `complete_execution` is
   conditional on `status='claimed'` (`permissions/store.py:780-838`) and the
   schema accepts `claimed/completed/failed` (`db/schema.sql:858-862`). ✅
5. **Store-before-lossy-publish / artifact linking.** The view (and handle) is
   created before the durable chunk (`tool_batch.py:604-613`,
   `tool_results.py:84-100`), the handle is stored in the payload
   (`tool_results.py:99-100`), and the request gate recovers handles from the
   disclosure tail (`request_gate.py:124-143`). *Code-read only*: there is no
   direct test for `bounded_tool_view`/`ensure_item_artifact_view` and the
   golden harness stubs the tool executor. ⚠️ (see §8.12)
6. **Request gate contract.** The gate returns the caller's list on every
   non-wired path; the projector is round-atomic and validates tool-call
   pairing (`request_projection.py:433-471`, `:306-332`); both projection
   modes run in `asyncio.to_thread` (`tests/test_request_projection_threading.py`
   asserts the worker thread). Purity/round-atomicity is code-read, not
   unit-pinned. ✅/⚠️
7. **Provider retry contract.** One retry only before the first delta, never
   for 429, never after a delta; golden `retry-502` and `auth-401` cover both.
   `llm_calls.py:89-152`. ✅
8. **Delegated token accounting.** `DelegationToolResult.tokens_used` →
   `_delegated_tokens` → `build_tool_entry` → `finish_tool_batch` fold into
   `state.total_tokens` (`tool_batch.py:846-851`, `tool_entries.py:37-38`,
   `turn_flow.py:226-231`); parent-question tokens use the same path
   (`tool_scope.py:49-52`). Unknown child spend fails the turn closed
   (`orchestrator.py:994-998`). ✅
9. **Post-turn isolation.** Consolidation is single-flight per session with a
   capacity bound (`post_turn_tasks.py:49-79`), learning review is opt-in,
   process-wide capped at 16, and a done-callback always removes the task
   (`post_turn.py:125-140`). ✅
10. **Cancellation-safe persistence (contract).** Both flushes bound the write
    (10 s) and write an explicit interruption marker rather than pretending
    partial effects are complete (`turn_phases.py:364-427`); golden
    `cancellation-mid-stream` pins the marker. ✅ (duplicate-marker caveat F19)

---

## 8. Untested / needs a live run

1. **F1 settle-failure path** — no test drives `usage_store.finish` failing
   after a successful provider response. Needs a fault-injected DB (or a fake
   `usage_store`) to confirm the answer is discarded today and fixed after the
   change.
2. **F2 Phase C exception** — reproduced with a synthetic host; not covered by
   any shipped test. Needs a test that makes `_run_one`'s wrapper raise.
3. **F3 runaway bound** — no golden covers >60 non-repair steps; needs a
   scripted provider that never stops calling tools.
4. **F4 teardown hang** — needs a cancellation-resistant generator/DB stub and
   a supervisor (assert the turn task is quarantined within a bound).
5. **F5 timeout of a resistant tool** — needs a tool that catches
   `CancelledError` and sleeps; measure whether `execute_stream` returns.
6. **F10 approval TTL** — needs a DB-backed run: approve, end the turn, advance
   time (or insert an old `created_at`), re-issue the tool, confirm whether it
   executes without a card.
7. **F11 resume accounting** — SSE resume + `usage.summary` before/after, to
   confirm `tokens_used=0` and the missing `accepted` row.
8. **F21 duplicate terminals** — needs the gateway with a short
   `turn_timeout` and a provider that finishes right at the boundary; assert
   only one terminal frame is emitted.
9. **Delegated approval pause/resume across processes** — `delegate` →
   child pauses → parent terminal → resolve → `delegate(resume_session_id=…)`;
   `orchestrator.delegate:477-499` validates the resume session, but the full
   loop is not covered by a DB test here.
10. **`mcp_call` batch with >1 connector tool** — confirm the per-call
    `refresh()` cost and whether one refresh per batch is sufficient.
11. **Event-loop stall measurement** — snapshot `end_turn` on a large repo:
    measure the longest loop pause during a turn (F20).
12. **Artifact completeness honesty** — a truncating untabulated tool
    (`search_files` on a huge tree) stored as `complete=True`; verify the
    recovery disclosure claims an exact original.

---

## 9. Checks run

```
$ .venv/bin/ruff check <26 scoped files>
All checks passed!

$ .venv/bin/python -m pytest -q tests -k "react or turn_state or turn_flow or \
    tool_batch or request_gate or post_turn or llm_call or usage or continuity \
    or background_task or approval or agent_loop or golden"
113 passed, 12 skipped (DB/optional-dependency gated), 1308 deselected

$ .venv/bin/python -m pytest -q tests/test_tool_batch_phases.py \
    tests/test_tool_batch_adversarial.py tests/test_turn_state.py \
    tests/test_agent_loop_parity.py tests/test_agent_decomposition.py \
    tests/test_provider_failure_detail.py tests/test_request_projection_threading.py
44 passed

$ .venv/bin/python -m pytest -q tests/test_golden_turns.py tests/test_task_run.py
62 passed

$ .venv/bin/mypy --ignore-missing-imports --follow-imports=silent \
    machina/core/tool_batch.py machina/core/turn_flow.py \
    machina/core/react_phases.py machina/core/usage.py
usage.py:581: error: Unsupported left operand type for + ("None")
usage.py:621: error: Argument "output_tokens" ... has incompatible type "Any | None"
```

The two mypy errors are the same guard (`known` is a runtime bool, not a type
narrowing): `usage.py:581` `max(prompt + completion, total)` and `:621`
`output_tokens=completion` are only evaluated when `known` is true, and the
`isinstance` checks at `:570-580` make them safe. They are not live bugs, but
the guard is invisible to mypy — worth an explicit `cast`/local
`prompt_i: int` so a future edit cannot slip past the checker.

Inline probe used for F2 (no repo writes):

```python
class Host: ...  # minimal ToolBatchHost
ex._run_one = boom                     # raises RuntimeError
async for ev in ex.execute_stream(resp, [], [], uuid.uuid4()): ...
# -> event tool_call
# -> TypeError: object of type 'NoneType' has no len()
#    (tool_views.bounded_tool_view, inside its own except handler)
```

---

## 10. Suggested fix order

1. **F1** (keep the answer on settlement failure) and **F2** (never drop a
   call) — smallest changes, largest correctness win.
2. **F3** (global step cap) and **F4** (bounded joins) — remove the only
   unbounded paths; then F5/F19 fall out naturally.
3. **F10/F11** — approval time bound and resume accounting (security/audit).
4. **F6/F9/F7** — typed-signal honesty (completeness, returncode, pause
   outcomes), which also unblocks better tests.
5. Performance group: **F15/F16/F23/F20** (one pass over the request hot path).
6. Hygiene: **F24/F25**, then the remaining P2s.
