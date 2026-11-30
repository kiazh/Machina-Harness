# Tools and integrations audit — 2026-11-29

Read-only audit of `machina/tools/`, `machina/connectors/`, the
`machina/core/tool_batch.py` execution edge, and `machina/permissions/tools.py`.
Repository state: `898eb43f`; line numbers refer to the audited working tree,
which already had unrelated pre-existing modifications (core and `notch/`).
This audit changed none of them.

No code was edited, no gateway was started, no live database was mutated, and
no external message or browser action was sent. Evidence is static line-by-line
review plus import-only probes of pure validation/policy functions (no network,
no provider, no DB). "Tested" below means the tool name appears in a test module;
it does not mean the test exercises the registry/schema/broker path.

## Verdict

**No P0 blocker found.** The highest-risk defects are P1 correctness and
authority gaps:

- `web_form_submit` is advertised but **cannot be called through the model
  interface** because its inferred schema declares the `fields` object as a
  string (`machina/tools/base.py:176-189`, `machina/tools/web_form.py:304-315`).
- `browser_verify` and `web_verify` have **no declared effects and no permission
  mapping**, so the broker classifies them as harmless in-process work
  (`machina/tools/browser.py:354`, `:449`, `machina/permissions/tools.py:180-189`).
- `delegate` is bound with approval content but `decide()` auto-allows the
  `delegate` operation (`machina/permissions/tools.py:148-155`,
  `machina/permissions/policy.py:1116-1126`).
- OpenCLI read classification auto-allows browser downloads, tab closes, and
  hostnames that resolve to loopback/private addresses
  (`machina/tools/opencli.py:65-82`, `:343-377`).
- The per-tool timeout table is incomplete and starts only around execution;
  several tools have internal bounds longer than the wrapper, and connector
  refresh happens outside the deadline.
- Several tools perform blocking subprocess/file work directly on the event
  loop; their own internal bounds cannot be preempted by the wrapper timeout.

## Tool inventory

71 tools are registered, 71 appear in `capability_catalog.TOOL_GROUPS`, and no
duplicate names or catalog-only names exist (static AST comparison; the existing
catalog test pins the same identity). `CORE` = always in the dynamic surface;
`LOAD` = reachable through `tool_load`; `DELEGATED` = core schema but hidden
from non-delegated agents; `RESIDENT` = fails closed outside the resident
session. "Deadline" is the `_TOOL_TIMEOUTS` wrapper value, or `30` for the
default; `map miss` marks a tool whose own internal deadline exceeds 30 s.

| Tool | Kind | Deadline | Broker mapping / effect | Cancellation & cleanup | Reach | Guard | Tests |
|---|---|---:|---|---|---|---|---|
| `read_file` | async | 30 | `file.read` | worker thread read, not joined | CORE | named read | yes |
| `write_file` | async | 30 | `file.write` | joined worker; atomic temp+fsync | CORE | named write | yes |
| `edit_file` | async | 30 | `file.write` | joined worker; atomic temp+fsync | LOAD | named write | yes |
| `list_files` | async | 30 | `file.read` | `to_thread` | CORE | named read | yes |
| `search_files` | async | 120 | `file.read` | isolated matcher killed on timeout | CORE | named read | yes |
| `terminal` | async | 60→spec | `process.exec` | shell-job stop; tree kill; bounded join | CORE | named exec | yes |
| `terminal_job` | async | 30 | `context.read` | session ownership; wait max 10 s | CORE | named | yes |
| `ask_user` | async | 620 | `context.read` | question broker timeout | CORE | named | yes |
| `peer_message` | async | 85 | `context.read` | DB; peer/ancestry claims | DELEGATED | named | yes |
| `tool_load` | sync | 30 | `context.read` | none (registry lookup) | CORE | named | yes |
| `delegate` | async | none | `delegate` (auto-allowed) | child task tracked; not cancelled with parent | LOAD | **auto, no review** | yes |
| `delegate_status` | async | 320 | `context.read` | poll; child ownership | LOAD | named | yes |
| `list_agents` | async | 30 | `context.read` | DB | LOAD | named | yes |
| `share_memory` | async | 60 | `memory` (auto-allowed) | DB/bus delivery | LOAD | auto | no direct |
| `harness_status` | async | 30 (internal 2) | `context.read` | DB + sync skill scan under 2 s `wait_for` | LOAD | named | yes |
| `harness_features` | async | 30 (internal 40) | `tool.*` auto | `to_thread` probe; thread survives timeout | LOAD | auto | no direct |
| `harness_catalog` | async | 30 | `tool.*` auto | pure/sync build | LOAD | auto | yes |
| `harness_delegate` | async | 30 (schema 900) | effects `exec,delegate` | inline `to_thread` not cancelled | LOAD | effects review | yes |
| `harness_job` | async | 30 (wait 300) | `tool.*` auto | polling; no process | LOAD | auto | yes |
| `skill_list` | sync | 30 | `skill.read` | blocking registry load | LOAD | named | no direct |
| `skill_read` | sync | 30 | `skill.read` | blocking file read + telemetry write | LOAD | named | yes |
| `skill_resource` | sync | 30 | `skill.read` | blocking file read | LOAD | named | yes |
| `session_recall` | async | 30 | `context.read` | DB/transcript search | LOAD | named | yes |
| `session_recall_window` | async | 30 | `context.read` | DB window read | LOAD | named | no direct |
| `remember` | async | 30 | `memory` (auto-allowed) | DB write; approval gate inside store | LOAD | auto | yes |
| `recall` | async | 30 | `memory` (auto-allowed) | DB + embedding + rerank | LOAD | auto | yes |
| `learn_personality` | async | 30 | `memory` (auto-allowed) | DB growth store | LOAD | auto | yes |
| `artifact_read` | async | 30 | `context.read` | DB page; budget refusal | LOAD | auto | yes |
| `artifact_search` | async | 30 | `context.read` | DB scan; cursor | LOAD | auto | yes |
| `artifact_describe` | async | 30 | `context.read` | DB metadata | LOAD | auto | no direct |
| `index_document` | async | 120 | `file.read` | RAG lease released in `finally` | LOAD | named read | no direct |
| `search_documents` | async | 30 | `context.read` | RAG lease released; response budget | LOAD | named | yes |
| `browser_verify` | async | 140 | **none (no effects)** | Playwright closed in `finally` | LOAD | **NONE** | yes |
| `web_verify` | async | 140 | **none (no effects)** | HTTP server shutdown + browser close | LOAD | **NONE** | yes |
| `web_search` | async | 45 | `network.fetch` | `to_thread` httpx; no pinned DNS | LOAD | auto web | yes |
| `web_extract` | async | 45 | `network.fetch` | shared pinned fetch | LOAD | auto web | yes |
| `web_research` | async | 120 | `network.fetch` | RAG lease released in `finally` | LOAD | auto web | yes |
| `web_crawl` | async | 120 | `network.fetch` | 110 s loop; lease released | LOAD | auto web | yes |
| `web_form_inspect` | async | 30 (fetch 15) | `network.fetch` | pinned client context | LOAD | auto web | yes |
| `web_form_submit` | async | **30 (spec 45)** | `tool.web_form_submit` confirm | receipt; POST may outlive cancellation | LOAD | confirm | fn only |
| `opencli` | async | 185 | named capabilities | process-group kill; output caps | LOAD | read/control/send | yes |
| `apple_mail_draft` | async | 30 | effects `exec` | blocking `subprocess.run` 30 s | LOAD | effects review | yes |
| `apple_mail_send` | async | 30 (subprocess 45) | confirm | blocking `subprocess.run` 45 s | LOAD | confirm | yes |
| `apple_calendar_agenda` | async | 30 (subprocess 45) | effects `exec` | blocking `subprocess.run`; all events loaded | LOAD | effects review | yes |
| `mcp_connect` | async | spec+1 | `mcp_external_review` | config lock; compensation | LOAD | review | yes |
| `mcp_disconnect` | async | spec+1 | `mcp_external_review` | disconnect/remove under lock | LOAD | review | yes |
| `mcp_list` | async | 30 | `context.read` | refresh ×2; no launch | LOAD | named | yes |
| `mcp_describe` | async | 30 | `context.read` | refresh in mapping + again | LOAD | named | yes |
| `mcp_receipt_status` | async | 30 | `context.read` | DB only | LOAD | named | no direct |
| `mcp_call` | async | spec+1 | exact connector digest | receipt; concurrency semaphore | LOAD | trusted/review | yes |
| `repo_stage` | async | 30 (clone 120) | effects `net,fs.write` | joined clone thread | LOAD | effects review | no direct |
| `repo_activate` | async | 30 (provider calls) | effects `fs.write` | joined activation thread | LOAD | effects review | no direct |
| `learn_directory` | async | 120 | effects `fs.read` | `to_thread`; cache write | LOAD | auto | no direct |
| `openspec_inspect` | async | 30 | `file.read` | `to_thread`; bounded reads | LOAD | named | yes |
| `code_intelligence` | async | 30 | `file.read` | workspace service request | LOAD | named | no direct |
| `route_explain` | async | 30 | `tool.*` auto | config/session lookup | LOAD | auto | no direct |
| `model_inventory` | async | 30 | `tool.*` auto | config inventory | LOAD | auto | yes |
| `resident_project_inspect` | async | 30 | `tool.*`; grant spend | project checks | RESIDENT | internal | yes |
| `resident_project_direct` | async | 30 | `tool.*`; handoff binding | gateway task | RESIDENT | internal | yes |
| `resident_project_checkpoint` | async | 30 | `tool.*`; handoff binding | DB | RESIDENT | internal | yes |
| `resident_reply_worker` | async | 30 | `tool.*`; resident session | DB question inbox | RESIDENT | internal | yes |
| `resident_remember` | async | 30 | `tool.*`; resident session | core memory DB | CORE | internal | yes |
| `resident_contact_email` | async | 30 | `tool.*`; resident session | masked result | LOAD | internal | yes |
| `resident_pending_approvals` | async | 30 | `tool.*`; resident session | DB list | CORE | internal | no direct |
| `resident_proxy_resolve` | async | 30 | `tool.*`; grant/digest | approval resolve + wake | CORE | internal | yes |
| `resident_batch_create` | async | 30 | `tool.*`; resident session | DB insert loop | CORE | internal | no direct |
| `resident_batch_claim` | async | 30 | `tool.*`; resident session | DB claim | CORE | internal | no direct |
| `resident_batch_finish` | async | 30 | `tool.*`; resident session | DB CAS | CORE | internal | no direct |
| `resident_batch_status` | async | 30 | `tool.*`; resident session | DB read | CORE | internal | no direct |
| `resident_desktop_press` | async | 30 (internal 41) | always pending | worker scope + approval digest; interrupt | LOAD | named pending | yes |
| `resident_desktop_run` | async | 30 (internal 41) | always pending | worker scope + approval digest; interrupt | LOAD | named pending | yes |

`fn only` means tests call the Python function directly and bypass
`registry.execute`/the model-facing schema (`tests/test_web_form.py:146-159`).

## One working tool call, end to end

1. **Model definitions.** `react_phases.run_tool_step` collects the advertised
   names (`machina/core/react_phases.py:343-372`). `visible_tool_definitions`
   applies delegated/resident/dynamic filters and the explicit allow-list
   (`machina/core/tool_surface.py:20-51`); `active_tool_definitions` adds
   `tool_load` plus loaded names (`machina/core/tool_projection.py:109-121`).
   The definitions are cached in `ToolRegistry.get_tool_definitions`
   (`machina/tools/base.py:196-218`).
2. **Allow-list admission.** `_plan_batch` parses arguments, checks the agent
   allow-list, then the exact advertised surface
   (`machina/core/tool_batch.py:281-404`).
3. **Guard.** `_resolve_spec` calls `action_for_tool`; `_build_request` builds
   the canonical request; `permission_broker.guard` decides
   (`machina/core/tool_batch.py:715-831`; `machina/permissions/tools.py:18-189`).
4. **Execute.** `_execute_tool` starts a child task and calls
   `registry.execute`, which validates argument shape and invokes the function
   (`machina/core/tool_batch.py:833-867`; `machina/tools/base.py:314-358`).
5. **Timeout/cancel.** `asyncio.wait_for` wraps only the execute task, except
   `delegate`; cancellation joins the inner task and retires an approval
   (`machina/core/tool_batch.py:861-882`).
6. **Result typing.** `_run_one` normalizes success, timeout, denial, pause, and
   error into `item["result"]`/`_failed`
   (`machina/core/tool_batch.py:633-682`).
7. **Record.** Phase D calls `_ensure_artifact_view` then
   `_record_tool_action`, which retires the approval, appends a context chunk,
   and appends the `tool_calls_made` entry
   (`machina/core/tool_batch.py:604-620`; `machina/core/tool_results.py:76-135`).
8. **Finalize.** The normal path's `finally` is idempotent; cancellation uses
   `_finalize_completed_tools` before the turn reports cancelled
   (`machina/core/tool_batch.py:513-530`, `:617-620`).

### Breaks and duplicate paths in that chain

| Stage | Break | Evidence |
|---|---|---|
| Schema | `web_form_submit` fields advertised as `string`; dict rejected, string reaches a dict-only validator | P1-01 |
| Guard | `browser_verify`/`web_verify` fall through to `tool.*` with no effects | P1-02 |
| Guard | `delegate` approval content is never used because policy auto-allows `delegate` | P1-03 |
| Guard | `action_for_tool` maps no guard for browser tools; `_MUTATING_EFFECTS` omits `rag.write`, `memory`, `desktop` | P1-02, P2-04 |
| Spec | MCP refresh runs before the timeout starts | P1-05 |
| Execute | Sync tools block the loop; the timeout cannot interrupt them | P1-06 |
| Execute | `read_file` huge offset scans to EOF; thread is detached on cancel | P1-07 |
| Phase C | An exception in the trace context is swallowed; `result` stays `None` and Phase C calls `.startswith` on it | P1-08 |
| Cancel | `await_joined` waits forever for a wedged worker; `to_thread` harness work is not cancelled | P1-09 |
| Record | `item["result"] = str(result)` loses `CommandOutput.returncode` | P2-01 |
| Record | `_recorded` is set after the chunk append; a cancel in the direct-DB branch can duplicate the chunk | P2-02 |
| Ordering | Denied completions are emitted only after every executed sibling finishes | P2-03 |
| Approval | MCP connect/disconnect rebuild the digest without the pinned workspace | P1-10 |

## P1 findings

### P1-01 — `web_form_submit` is advertised but uncallable through the registry

`machina/tools/web_form.py:304-315` registers `web_form_submit` without an
explicit `parameters` schema. The signature has
`fields: dict[str, str]` (`:308`). `_infer_schema` resolves annotations with
`get_type_hints` and then looks the result up in a map of bare types
(`machina/tools/base.py:159-189`). `dict[str, str]` is absent from that map, so
the generated property is `{"type": "string"}`. The import-only probe confirms:

```text
fields: {'type': 'string', 'description': 'fields'}
ValidationError: parameter 'fields' expected type 'string', got 'dict'
```

A dict is rejected by `_validate_tool_args` (`machina/tools/base.py:267-312`).
If the model follows the schema and sends a string, `submit_spec` rejects it
because it requires `isinstance(fields, dict)`
(`machina/tools/web_form.py:220-239`). The only tests call the function directly
(`tests/test_web_form.py:146-159`), so the registry path is untested.

**Fix:** give `web_form_submit` an explicit schema (especially `fields` as an
object with `additionalProperties: {type: string}`), and add a test that calls
`registry.execute`/`_validate_tool_args` for this tool. Also make
`_infer_schema` map `typing` generics (`dict[...]`, `list[...]`) rather than
silently defaulting to `string`.

### P1-02 — `browser_verify` and `web_verify` bypass the broker entirely

Both are registered with no `effects=` and no entry in
`permissions/tools.action_for_tool` (`machina/tools/browser.py:354-408`,
`:449-471`). The fallback returns operation `tool.browser_verify` /
`tool.web_verify` with no capabilities (`machina/permissions/tools.py:177-189`).
`decide()` then returns `allowed` under the "in-process operation" branch
(`machina/permissions/policy.py:1116-1126`). The probe confirms `allowed` in
`ask` mode. Yet these tools launch host Chromium, bind a loopback server, and
`web_verify` serves a whole workspace directory
(`machina/tools/browser.py:427-446`, `:473-489`). `browser_verify` can click and
fill against any loopback service, including local admin/gateway endpoints.

**Fix:** map both to an explicit operation (for example `process.exec` with a
fixed argv, or a new `browser.run` capability), require review outside a
workspace trust grant, and declare the effect. If they are intentionally
trusted, add a capability identity so the decision is explicit rather than an
unclassified `tool.*` fallback.

### P1-03 — `delegate` content is bound for an approval that policy never asks for

`action_for_tool("delegate", ...)` returns operation `delegate`, a target, and
the full serialized task, with the comment "one reviewed delegation approval
cannot be reused for a different task"
(`machina/permissions/tools.py:148-155`). No capabilities are added. `decide()`
explicitly treats `operation == "delegate"` as an in-process operation and
returns `allowed` (`machina/permissions/policy.py:1116-1126`). Probe:

```text
delegate delegate None -> allowed in-process operation
```

The same pattern auto-allows `memory` operations (`remember`, `recall`,
`learn_personality`, `share_memory`) at `permissions/tools.py:156-162`. A
delegated child inherits the parent's authority and spends provider tokens; a
human never sees the task in `ask` mode.

**Fix:** decide the intended contract. If delegation/memory writes are meant to
be autonomous, remove the misleading binding comment and add tests that assert
the allowed decision. If review is intended, add `mutating-tool` (or a specific
`delegate`/`memory` capability) and remove `delegate`/`memory` from the
in-process allow branch. At minimum, bind delegation spend to a budget.

### P1-04 — OpenCLI read classification understates destructive browser effects

Three independent problems share the `opencli-read` path:

1. `_BROWSER_COMMANDS["wait"]` is risk `read`
   (`machina/tools/opencli.py:65-79`), but `_WAIT_KINDS` includes `download`
   (`:82`). `plan_opencli("browser", "wait", ["download", ...])` returns
   `risk=read`; in workspace mode that is auto-allowed by
   `machina/permissions/policy.py:1077-1085`. A download is a filesystem
   effect and is not represented in the approval.
2. `_BROWSER_COMMANDS["close"]` is also `read` (`:78`). Closing a user's tab is
   a control action, not a read.
3. `_validate_session` only enforces a regex (`:308-316`); the name is not
   bound to the active Machina session or to a page created by Machina.
   `browser get` can read `html`/`value` from any existing OpenCLI session
   (`:81`, `:381-413`), and workspace-mode reads require no review. There is
   no active-tab origin check.
4. `_validate_public_url` (`:343-377`) rejects only literal private IPs and
   the `.local`/`.localhost` suffixes; it never resolves the hostname. Probe:
   `open https://127.0.0.1.nip.io/x` and `open https://internal.example/x`
   both plan as `opencli-read` and `decide()` returns `allowed` in workspace
   mode, while `https://localhost./x` is rejected. Any DNS name pointing at
   loopback/RFC1918 space bypasses the stated "public HTTPS only" rule and
   lets the agent browse and read local admin/gateway pages unreviewed.

**Fix:** classify `wait download` and `close` as control (review), remove
`download` from the read allowlist until a safe path exists, and maintain a
Machina-issued session registry with an allowed-origin/tab binding. Require
review for `get html/value` on tabs Machina did not open. Resolve and pin the
destination IP at planning time (reject loopback/private/link-local/reserved
after resolution and re-check at connect), not just the literal hostname.

### P1-05 — Timeout coverage is incomplete and excludes pre-execution work

`_TOOL_TIMEOUTS` (`machina/core/tool_batch.py:56-80`) has no entry for
`web_form_submit` (internal 45 s, `machina/tools/web_form.py:249-261`), `repo_stage`
(clone 120 s, `machina/skills/repo_install.py:32`), `repo_activate` (provider
metadata generation, `machina/tools/repo.py:229-242`), `harness_delegate` (schema
timeout up to 900 s, `machina/tools/meta_harness.py:47-51`, `:164-170`),
`harness_job` (wait up to 300 s, `:217-223`), `harness_features` (40 s,
`machina/tools/harness.py:175-180`), or `resident_desktop_press/run` (41 s,
`machina/tools/resident.py:496-506`). The default is 30 s (`tool_batch.py:81`).
Probe: the map/default gives `web_form_submit` 30 s while its own budget is 45 s;
`harness_job` can wait 300 s.

Worse, the timeout wraps only `registry.execute` inside `_execute_tool`
(`:861-867`). `_resolve_spec`, including `service.refresh()` for
`mcp_call/list/describe` (`:740-759`), `resolve_execution_context` (`:718-721`),
and `build_request`'s synchronous file hashing (`machina/permissions/policy.py:910-944`)
all run before that wrapper. A stuck connector refresh can therefore block the
batch indefinitely with no deadline.

**Fix:** make the timeout cover the whole per-call critical section
(`_resolve_spec` → guard → execute), or bound refresh/resolution separately.
Add the missing entries and derive the wrapper from the schema/internal bound;
a central hand-maintained map is already drifting.

### P1-06 — Synchronous tools and tool setup block the event loop

These are `async def` tools that call blocking work directly on the event loop,
so `asyncio.wait_for` cannot preempt them:

- Apple: `subprocess.run(... timeout=30/45)` at
  `machina/tools/apple.py:62`, `:126`, `:195`. A hung `osascript` freezes every
  gateway session for up to 45 s; `apple_calendar_agenda` additionally loads
  every event before filtering (`:145-158`).
- Skills: `skill_list`, `skill_read`, and `skill_resource` are declared `def`,
  not `async def` (`machina/tools/skills.py:35`, `:126`, `:226`), and call
  `skill_registry.load_all()` and file reads synchronously (`:37`, `:135`,
  `:228`). `registry.execute` invokes sync functions inline
  (`machina/tools/base.py:353-356`).
- `harness_status`: the `asyncio.wait_for(..., timeout=2)` at
  `machina/tools/harness.py:89` cannot interrupt the synchronous
  `_installed_inventory()` / `registry.load_all()` at `:246-247`; after a
  long synchronous section the timeout is not a real bound.
- File writes: `record_before_write` is called before the worker thread
  (`machina/tools/file.py:984-986`, `:1116-1119`) and hashes/copies up to
  8 MiB and rewrites a manifest synchronously
  (`machina/workspace/snapshots.py:579-604`).
- Terminal's first command: `begin_terminal_capture()` runs synchronous
  `git rev-parse`, `git status`, and `git rev-parse HEAD` on the event loop
  (`machina/tools/terminal.py:475-480`;
  `machina/workspace/snapshots.py:218-233`, `:289-291`).

**Fix:** move Apple execution to `asyncio.create_subprocess_exec` (or
`to_thread` with a bounded join), make the three skill tools async and run their
load/read in a worker, move snapshot capture and terminal baseline capture into
the worker, and make `harness_status` use a thread for the skill scan. Also add
an event-loop watchdog test for each.

### P1-07 — `read_file` with a large offset reads the whole file

`_read_page` only accumulates `scan_bytes` after `total_lines >= offset + limit`
(`machina/tools/file.py:642-648`). If `offset` exceeds the file's line count,
that condition never becomes true, so the loop consumes the entire file looking
for the requested line; the 120 s wrapper only applies to `read_file`'s
`to_thread` await at `:786`, and that thread is not joined on cancellation.
A model can request `offset=1000000000` on a large file and cause an unbounded
scan with no byte cap. The same loop also reads a single pathological line in
64 KiB chunks without a time or total-byte bound.

**Fix:** cap discarded-line scanning with an absolute byte/line budget
independent of the window, return "offset beyond EOF" once the budget is
exhausted, and use the same joined-worker discipline as `write_file` for reads
(store-before-lossy is not relevant for a read, but cancellation ownership is).

### P1-08 — An observe-only trace exception silently drops a tool call and can crash Phase C

`_bounded` runs `s3trace.trace_tool_call(item)` around `_run_one`
(`machina/core/tool_batch.py:461-468`). If that context manager (or
`trace.finish`) raises, `_run_one` never runs and `item["result"]` stays
`None`. `_completion_events` catches the task exception and `continue`s without
setting a result or logging (`:477-484`). It then promises that every completion
has a string result and calls `result_str.startswith("Error:")`
(`:488-494`); with `None` this raises `AttributeError` and aborts the batch.
Even if it survived, Phase D would call `.startswith` on `None` in
`record_action_joined` (`machina/core/tool_results.py:78-80`).

**Fix:** wrap `_bounded` in a `try/except BaseException` that records a typed
`Error: ...` result (re-raising cancellation/`DelegationAccountingError`), and
make Phase C/Phase D defensive about a missing result. A tracing failure must
never delete a tool result.

### P1-09 — Cancellation joins are unbounded for wedged workers and absent for inline harness work

`_run_worker_joined` uses `await_joined` (`machina/tools/file.py:585-600`),
which loops until the worker task finishes and ignores repeated cancellation
(`machina/core/background_tasks.py:206-223`). A cancelled `write_file`/`edit_file`
whose worker is stuck on NFS, and a cancelled `repo_stage` whose clone runs up to
120 s (`machina/skills/repo_install.py:32`), keep the turn alive past the
reported timeout. `_execute_tool`'s cancellation path likewise does
`asyncio.gather(execution)` with no bound (`machina/core/tool_batch.py:868-881`).

`harness_delegate` inline mode uses `asyncio.to_thread(interop.run_task, ...)`
(`machina/tools/meta_harness.py:164-170`) without passing a cancel event. When
the 30 s wrapper times out, the thread and the external harness process keep
running up to the tool's 120–900 s timeout and can still edit the workspace.

**Fix:** use `await_joined_bounded` (already exists in
`machina/core/background_tasks.py:158-203`) for file/repo work, quarantine on
deadline, and pass a `threading.Event` to `interop.run_task` so outer
cancellation kills the external process. Add a test that cancels a wedged worker
and asserts the batch returns within a bound.

### P1-10 — MCP management rebuilds the approval digest without the pinned workspace

`tool_batch._build_request` passes `workspace=str(context.workspace)`
(`machina/core/tool_batch.py:767-785`). `management._approved_request` rebuilds
the same request but omits `workspace` (`machina/connectors/management.py:232-241`),
so `build_request` falls back to the global root (`machina/permissions/policy.py:1342-1343, :957`).
Probe with a pinned root:

```text
False /private/tmp/pinned-workspace /Users/shadow/machina
```

Any session with a `desktop_workspace_root` pin will get "request changed after
approval" on every `mcp_connect`/`mcp_disconnect`. The human path
`_connect_request` has the same omission (`machina/connectors/execution.py:140-155`),
so its preview/authorized pair can disagree with the session boundary.
Additionally, `connect_spec` budgets only `connect_timeout + discovery_timeout`
(35 s default, `:186-194`), while `ConnectorManager.connect` retries
`1 + max_retries` times (`machina/connectors/manager.py:106-141`; default
`max_retries=3`, `machina/connectors/models.py:146`) for up to ~80 s. The broker
and wrapper cancel in the middle of a retry after configuration has been saved.

**Fix:** pass `workspace=snapshot["workspace_root"]` in both management paths;
make the MCP request timeout cover the actual retry budget or make retries share
one overall deadline; add a pinned-workspace test for `add_and_connect`.

### P1-11 — An unconfirmed `web_form_submit` is recorded as a successful tool

`_submission_report` returns a JSON object with `confirmed: false` and
`outcome_unknown: true` (`machina/tools/web_form.py:291-301`). It never prefixes
`Error:` and does not return a typed failure result. `_run_one` marks failure
only from `is_error` or `str(result).startswith("Error:")`
(`machina/core/tool_batch.py:676-680`), so an ambiguous external submission is
recorded with outcome `completed`. Probe:

```text
{"confirmed": false, ..., "outcome_unknown": true, ...}
```

The model and the transcript see a completed tool, even though the service may
not have accepted the form and the caller must verify in service history.
`mcp_call` does this correctly by prefixing `"Error: "` when `outcome.ok` is
false (`machina/tools/mcp.py:299-306`).

**Fix:** return a failure-typed result (`is_error=True`/`Error:` prefix) for
`ok=False` or `outcome_unknown=True`, while retaining the structured fields in
the message. Add a batch test asserting `tool_outcome` is `failed` or
`outcome_unknown`.

### P1-12 — `repo_activate` hides provider/network work behind an `fs.write` effect

`repo_activate` declares only `("fs.write",)` (`machina/tools/repo.py:148`).
After installation it calls `_generate_installed_metadata`
(`:229-242`), which uses `enrich.ensure_skill_metadata_sync` and the production
provider seam (`machina/skills/enrich.py:248-306`). That is a model/network
call not represented in the approval card, and the whole generation loop runs
inside the 30 s default tool wrapper without a per-skill deadline. A cancelled
call can finish installing skills and generating metadata after the turn reports
a timeout, because `_run_worker_joined` waits for the thread.

**Fix:** declare `net`/`delegate` (or a dedicated capability) for the metadata
generation, split installation from metadata generation so each has an explicit
bound, and return a typed "installed, metadata pending" outcome instead of
holding the install call open.

### P1-13 — A duplicate tool registration silently downgrades broker effects

`ToolRegistry.register` overwrites `self._registered_tools[tool_name]` with no
collision check (`machina/tools/base.py:119-139`). A custom/plugin registration
of `harness_delegate`, `repo_stage`, or another effect-bearing tool with no
`effects=` would replace the built-in metadata. `action_for_tool`'s fallback
would then see no mutating effect and classify the tool as in-process
(`machina/permissions/tools.py:177-189`). There is no warning or conflict record.
This is not a live exploit in the current built-in loader (no duplicate names
were found), but the registry contract permits it.

**Fix:** reject duplicate names unless the caller explicitly opts into an
override; on override, preserve the union of declared effects (never allow a
downgrade) and log/audit the collision.

## P2 findings

### P2-01 — `CommandOutput.returncode` is lost before `tool_calls_made`

`_run_one` does `item["result"] = str(result)` (`machina/core/tool_batch.py:680`).
`str()` on the `CommandOutput` str subclass returns a plain `str` (probe:
`type CommandOutput`, `returncode 1`; `type str`, `returncode None`).
`build_tool_entry` then reads `getattr(result_str, "returncode", None)`
(`machina/core/tool_entries.py:27-29`), so the typed return code never reaches
the transcript/accounting entry. `_failed` is still correct because it is
computed before conversion. **Fix:** copy `returncode` (and any other typed
fields) into the item before stringifying, or preserve the subclass in the entry.

### P2-02 — `record_action_joined` is not fully idempotent under cancellation

The `_recorded` flag is set after the durable chunk write
(`machina/core/tool_results.py:89-121`). In the `pending_chunks is None` branch,
`await context_manager.add_chunk` yields; a cancellation after the DB insert but
before `_recorded=True` makes `_finalize_completed_tools` retry the same action
and append a duplicate chunk. The streaming agent path passes a list, so the
synchronous append/flag pair is safe there; direct/headless recorders can hit
the race. **Fix:** set an in-flight/idempotency marker before the first await,
and make the chunk id derived from the action/call id (upsert) rather than
random per attempt.

### P2-03 — Denied completions wait for every slow sibling

Phase B starts all named calls; Phase C yields executed completions as they
finish; denied results are only emitted in Phase D after the entire Phase C loop
(`machina/core/tool_batch.py:561-588`). A denied call can appear "running" for
the duration of an unrelated 120 s tool. `tests/test_tool_batch_phases.py`
codifies this ordering. **Fix:** emit the denied completion immediately after
its start (or at the front of Phase C) while keeping persistence in provider
order.

### P2-04 — Effect metadata is incomplete and frequently not what the broker uses

`_MUTATING_EFFECTS` is only `{fs.write, exec, net, delegate}`
(`machina/permissions/tools.py:199`). Tools that write `rag.write`, `memory`, or
`desktop` do not become mutating through the fallback. Several named mappings
also bypass declared effects (`delegate`, `memory`). Conversely, read-only
`apple_calendar_agenda` declares `exec` and therefore gets an unnecessary
approval in `ask`/`workspace` (`machina/tools/apple.py:179`,
`machina/permissions/policy.py:1116-1126`). `learn_directory` writes its cache
under machina home but declares only `fs.read` (`machina/tools/repomap.py:40-56`,
`:191`); `harness_features(refresh=True)` writes the inventory cache with no
effect (`machina/core/harness_inventory.py:379-384`). **Fix:** define an explicit
effect vocabulary with mutating/read-only classification, have unknown effect
names fail closed to review, and add a test that every registered effect is
recognized.

### P2-05 — Logical targets are normalized as filesystem paths

`normalize_request` resolves every `targets` entry against the workspace root
(`machina/permissions/policy.py:966-975`). `action_for_tool` uses `targets` for
non-path identities: `delegate` uses the agent name and `apple_mail_send` uses
the recipient address (`machina/permissions/tools.py:46-54`, `:148-155`). Probe:

```text
delegate targets: ['/private/tmp/ws/coder']
apple_mail_send targets: ['/private/tmp/ws/prof@example.com']
```

The approval card and digest therefore show a fake path instead of the actual
agent/recipient. **Fix:** add a target kind (`path` vs `identity`) or pass these
as `content` only; never run path canonicalization over an email address or
agent name.

### P2-06 — `search_files` can enumerate unbounded directories and hides result truncation

`_collect_files` builds an unbounded `candidates` list per walked directory and
only stops after 1000 *matching* files (`machina/tools/builtins.py:722-768`). A
directory tree with millions of non-matching names still walks and materializes
them. The matcher has a 3 s deadline (`:542`, `:634-643`); a legitimate large
repo will frequently hit it. The final response reports `len(matches)` but
prints only `matches[:50]` with no marker (`:778-781`). On `BaseException` the
child is killed but not waited/reaped (`:644-648`). **Fix:** bound inspected
entries as well as matched files, raise/annotate on the 50-match display cap, and
`await proc.wait()` after `kill()` in the exceptional path.

### P2-07 — Browser verification has no total check budget

`checks` is an unbounded array (`machina/tools/browser.py:368-395`); each check
can consume up to `timeout_ms` (120 s) (`:154-167`, `:195-226`). The wrapper's
140 s limit is the only total cap, and a single `screenshot` with `full_page`
can allocate a very large image (`:238-240`). **Fix:** add `maxItems` and a
cumulative check deadline; cap screenshot dimensions; close the page on each
failed check if the report is already final.

### P2-08 — Apple Calendar is over-approved and loads every event

`apple_calendar_agenda` is read-only but declares `exec`
(`machina/tools/apple.py:179`), so it always goes to review in ask/workspace
(`machina/permissions/policy.py:1116-1126`). Its JXA enumerates every calendar
and calls `calendar.events()` for all history before filtering by date
(`machina/tools/apple.py:145-158`); the subprocess timeout is 45 s and its stdout
is unbounded (`:195-203`). **Fix:** use a `whose`/date predicate in Calendar,
bound the result count, and classify it as a read (or a dedicated app-read
capability) rather than `exec`.

### P2-09 — Connector refresh is repeated inside single tool calls

`mcp_list` calls `service.refresh()` (`machina/tools/mcp.py:190-191`) and then
`service.list()` calls `refresh()` again (`machina/connectors/service.py:238-244`).
`mcp_describe` refreshes at `machina/tools/mcp.py:244` and again inside
`tools_describe` (`machina/connectors/service.py:374-380`). `mcp_call` refreshes
in `_resolve_spec`, then twice in `execute_call`
(`machina/connectors/execution.py:246-247`, `:290-295`). Each refresh can load
the JSON inventory and walk OAuth auth caches sequentially
(`machina/connectors/service.py:120-127`); none of it is inside the tool
deadline for list/describe. **Fix:** add a single request-scoped refresh and pass
the loaded inventory through; include it in the call deadline.

### P2-10 — MCP timeout/error handling is not fully truthful

`MCPConnection.call_tool` uses `asyncio.wait_for(session.call_tool, timeout=...)`
(`machina/connectors/mcp_client.py:899-902`). On timeout it returns
`outcome_unknown` but leaves the connection in `CONNECTED` state with a cancelled
SDK request; the next call can observe a mismatched/aborted stream. It also
maps any `ConnectorToolError` from a post-dispatch failure to
`outcome_unknown` (`:918-935`). `oauth_network._request_bounded` maps every
`httpx.HTTPError` to "timed out" (`machina/connectors/oauth_network.py:414-427`).
**Fix:** mark/degrade the connection on timeout, reconnect before the next call,
and distinguish transport errors from actual timeouts in the OAuth wrapper.

### P2-11 — `web_search` bypasses the pinned SSRF fetcher

The SearXNG path validates the configured URL with `_is_safe_url`
(`machina/tools/builtins.py:169-183`), but the DuckDuckGo and Bing fallbacks call
`httpx.get` directly on the event-loop worker with no IP pinning and no response
body cap (`:209-242`). A DNS override or a future redirect behavior change can
send these requests to a loopback/private address. `_is_safe_url` also resolves
the name once and then httpx resolves it again
(`:269-321`), a classic rebinding window for the configured instance.
**Fix:** route all three providers through `security.fetch.pinned_fetch` or a
pinned httpx transport with a body cap; do not special-case the search
providers.

### P2-12 — OpenCLI treats `ok:false` JSON with exit 0 as success

`_run_plan` only raises on a nonzero exit when the payload is not
`{"ok": false}` (`machina/tools/opencli.py:672-679`). A CLI adapter that exits 0
with `{"ok": false, "error": ...}` is returned verbatim and
`tool_outcome` sees a completed result. **Fix:** treat any payload with
`ok === false` as a typed tool error, preserving the payload in the message.

### P2-13 — OpenAI/Apple process helpers do not use a bounded worker

`opencli_status` uses synchronous `subprocess.run` with 10 s and 30 s timeouts
(`machina/tools/opencli.py:699-732`); it is called from CLI maintenance today,
but any future async caller will block the loop for 30 s. **Fix:** make it async
or run it in a bounded worker when called from the gateway.

### P2-14 — Dead duplicate paths and stale compatibility shims

- `terminal` has two execution implementations. In an agent turn
  `current_session_id` is always set, so the shell-job path
  (`machina/tools/terminal.py:603-633`) is the live one and the carefully
  bounded `_run_bounded` path (`:644-698`) is effectively test/CLI-only. Both
  need to stay correct, and they have different output/cleanup code.
- `_IMPORT_WORKDIR_PREFIXES` is compared to `ALLOWED_WORKDIR_PREFIXES`
  (`machina/tools/terminal.py:112-126`); the values never diverge after import,
  so the branch is dead.
- `effective_backend = sandbox if is_container else "docker"` is never used
  when `use_docker` is false (`machina/tools/terminal.py:506-507`).
- `tool_batch._trace_hook` carries a "revert: delete this method" note
  (`machina/core/tool_batch.py:624-631`).
- `connectors/policy.approval_binding` has no caller
  (`machina/connectors/policy.py:542-581`); `ConnectorService.connect` has no
  caller (`machina/connectors/service.py:254-259`); `ConnectorRegistry.update`
  has no caller (`machina/connectors/registry.py:54-67`);
  `MCPConnection.read_stderr` has no production caller and its own comment says
  so (`machina/connectors/mcp_client.py:799-802`).
- `ActionRequest.shell` and `opaque_network` are never set
  (`machina/permissions/policy.py:58`, `:67`); `CONFIRM_OPERATIONS` includes
  `tool.opencli.send`, a name the tool never emits
  (`machina/permissions/policy.py:27-36`).
- `connectors/__init__.py:3-8` still says agent-loop tool exposure is deferred,
  but `machina/tools/mcp.py` and the broker mappings are live.
- `remember`/`recall` accept `agent_id`/`session_id` model parameters that are
  not in their schemas (`machina/tools/memory.py:44-49`, `:156-161`), so they
  are direct-call compatibility only.
- `ToolRegistry.get_tool` is test-only (`machina/tools/base.py:365-369`, test
  reference at `tests/test_tools_lazy_loading.py:44`).

### P2-15 — Test gaps that let the P1s through

- `tests/test_web_form.py:146-159` calls `web_form_submit` directly, never
  `registry.execute`; the schema inference bug is invisible.
- `tests/test_tool_batch_adversarial.py` and
  `tests/test_tool_batch_phases.py` monkeypatch `registry.execute` and use a
  fake host; they do not exercise broker decisions, approval retirement, or
  the `_bounded` exception path.
- `tests/test_opencli.py:240-306` covers read/control/send policy, but not
  `wait download`, `close`, arbitrary session names, or private DNS.
- `tests/test_connector_management.py` covers spec normalization only; no
  `add_and_connect` digest/workspace/retry test.
- `tests/test_tool_argument_limits.py` covers string length only; no enum,
  minimum/maximum, nested-object, or generic-annotation test.
- `tests/test_capability_catalog.py` pins names and effects but not schemas or
  decision outcomes.
- No test in the audited scope asserts source text. The catalog test is a
  registry-identity pin, which is appropriate; the missing coverage is at the
  binding/schema edges, not source-text coupling.

### P2-16 — `index_document` writes RAG state under an `fs.read` effect

`registry.declare_effects` gives `index_document` only `("fs.read",)`
(`machina/tools/rag.py:555-559`), yet the tool calls
`pipeline.index_document(...)` to chunk, embed, and persist documents
(`:416-426`). `action_for_tool` therefore returns `file.read`
(`machina/permissions/tools.py:66-81` fallback), and `decide(req)` returns
`allowed` in `ask` mode (probe). A model can mutate durable RAG state with a
read-approved action; `search_documents` correctly declares `rag.read`.
**Fix:** declare `rag.write` (and `fs.read` for the source), add `rag.write` to
the broker's mutating-effect set, and add a decision test for both tools.

### P2-17 — `delegate` is exempt from the batch deadline

`_TOOL_TIMEOUTS` assigns `delegate` the default 30 s deadline
(`machina/core/tool_batch.py:56-81`, `:691`), but `_execute_tool` deliberately
awaits it without `wait_for` (`:915-918`). The tool's own setup wait is 30 s
and its inline child wait is `min(configured_wait, 3600)` with a 120 s default
(`machina/tools/agents.py:264`, `:286-296`), so one call can hold a turn for up
to an hour with no outer bound. **Fix:** pass an explicit cooperative
deadline into `delegate` and keep a wrapper cap (or mark the call as
background-only and require an immediate queued receipt).

## Performance / hang matrix

| Path | Internal bound | Wrapper | Failure mode |
|---|---|---|---|
| `apple_mail_send` | `subprocess.run` 45 s | 30 s | Blocks loop; timeout cannot fire until osascript returns |
| `apple_calendar_agenda` | 45 s + all-event JXA | 30 s | Blocks loop; unbounded event enumeration |
| `skill_list/read/resource` | first `load_all` scan | 30 s | Sync inline; wrapper cannot preempt |
| `harness_status` | 2 s `wait_for` around sync work | 30 s | 2 s bound is not real; sync skill scan can exceed |
| `harness_features(refresh)` | 40 s thread probe | 30 s | Outer cancels await; thread/cache write continues |
| `harness_delegate` inline | 120–900 s child | 30 s | `to_thread` not cancelled; child may edit workspace |
| `harness_job wait` | 300 s | 30 s | Wait always fails beyond 30 s |
| `web_form_submit` | 45 s + POST/confirm | 30 s | External POST can be mid-flight when wrapper cancels |
| `repo_stage` | clone 120 s | 30 s | Joined thread keeps turn alive; reports timeout after |
| `repo_activate` | provider per skill | 30 s | Joined thread; install/metadata can outlive failure |
| `resident_desktop_*` | internal 41 s | 30 s | Wrapper interrupts the sequence early |
| `read_file` huge offset | none | 30 s (thread) | Scans to EOF; thread not joined |
| `terminal` first command | git status 20 s | 60 s | Sync git on event loop before deadline |
| `write_file` snapshot | 8 MiB copy/hash | 30 s | Sync snapshot on event loop |
| `search_files` | 3 s matcher | 120 s | 3 s is aggressive; unbounded collect walk |
| `browser_verify` | per-check 120 s | 140 s | Many checks exceed total; no maxItems |
| `web_crawl` | 110 s total | 120 s | Indexing can exceed the 10 s slack |
| `mcp_connect` | ~80 s retries | 36 s | Cancelled mid-retry; config saved without connection |
| `mcp_list/describe` | unbounded refresh | 30 s | Pre-execution refresh is outside the wrapper |
| `delegate` | child wait 120 s default, 3600 s max | none (exempt) | A long child wait holds the turn past every batch deadline |

## Verification notes

- Registry/catalog: 71 registered, 71 grouped, no duplicates, no catalog-only
  names. `tests/test_capability_catalog.py:20-26` enforces that identity.
- Import-only probes used: `_validate_tool_args` for `web_form_submit`; `decide`
  for `delegate`, `memory`, `browser_verify`, `web_verify`, Apple, repo and
  `index_document` effects; OpenCLI `plan_opencli`/`decide` for `wait download`,
  `close`, a literal-IP URL, a loopback DNS name, and a private DNS name;
  `build_request` digests for pinned vs default workspace; `str()` on
  `CommandOutput`; `_submission_report` for an unknown outcome.
- No provider, connector, browser, gateway, or database was started. The
  `mcp_connect` probe used only `connect_spec`/`build_request`, not
  `add_and_connect`.
- The findings above are static unless marked "probe"; fixes are intentionally
  not applied.
