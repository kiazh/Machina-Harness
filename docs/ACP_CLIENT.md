# ACP client orchestration

`machina/acp_client.py` lets Machina drive external Agent Client Protocol (ACP)
agents as a *client*. The existing `machina/acp_bridge.py` exposes Machina
itself as an ACP server to editors and is unchanged. Control-plane overview:
[`CONTROL_PLANE.md`](CONTROL_PLANE.md).

## Agent discovery and configuration

- Configured agents come from `acp_agents` config as a list of objects with a
  unique lowercase slug `name` and an argv `command` (max 32 agents). Optional
  metadata (vendor/description) is display-only.
- `acp.discover` returns configured agents plus safe discovery of known local
  adapters (e.g. OpenCode/Codex/Hermes-style ACP adapters) using PATH lookups;
  nothing is executed during discovery.
- `acp.connect` accepts `{agent, cwd?, machinaSessionId?, permissionMode?,
  permissionTimeout?}`. Names must resolve to a licensed/known discovery entry;
  unknown names or missing executables return explicit RPC errors. Over RPC
  `permissionMode` is restricted to `ask` (default) or `deny`; there is no
  auto-allow mode.

## Session lifecycle and streaming

`ExternalAcpSession` starts the agent with the ACP SDK's
`spawn_agent_process` using the validated argv and a scrubbed environment: no
Machina API keys, provider secrets, trigger secrets, or unrelated host
variables are forwarded. The session:

1. negotiates `initialize` with a timeout and records protocol/agent info;
2. creates one ACP session (`new_session`) in the resolved cwd and stores the
   ACP session id;
3. exposes background prompt execution (`start_prompt`), awaiting prompts
   (`prompt`/`prompt_stream`), streaming text/thought/tool/plan/usage/notice
   updates into a bounded **drop-oldest** queue (default capped; dropped count
   is reported honestly in stats and history), and a bounded history tail;
4. supports `steer`: while a prompt is running, `acp.prompt.steer` queues a
   follow-up message applied at the next turn boundary (reported as `queued:
   true`); otherwise it starts a new prompt;
5. supports cancellation: `acp.cancel` calls ACP `session/cancel` and waits a
   bounded grace period (then cancels the local task). Timeouts and failures
   produce terminal `stopReason` values (`cancelled`, `failed`, `refusal`,
   `timed_out`) with a bounded error message;
6. tears down deterministically on `acp.close`/shutdown: active prompts are
   cancelled, stdin closed, process terminated, then killed after the teardown
   timeout.

`AcpClientManager` bounds live sessions, tracks prompt tasks per
`(manager session, ACP session)`, and exposes `list_sessions` / `status`
snapshots (session info, prompt state, history tail, pending approvals, stats).
`acp.sessions`, `acp.session.get`, `acp.prompt.start`, `acp.prompt.steer`,
`acp.cancel`, `acp.close` are the gateway methods; the Activity Fleet panel
uses the same manager.

## Permission bridge and approvals

External agents run under their own authority, but mutating/executing
permission requests (`session/request_permission`) are bridged into Machina's
durable permission broker before any answer is sent:

- The bridge resolves the owning Machina session and turn id
  (`acp:<manager_session_id>`), seeds an approval turn context, and creates a
  durable `permission_approvals` row with
  `operation="acp.external.request"`, tool/target/cwd/argv, and a digest over
  the exact proposed action. Read-only requests may be auto-allowed by the
  bridge's ask policy; mutating/executing requests always wait for an explicit
  decision in `ask` mode (and are denied in `deny` mode).
- Pending approvals are visible in the normal approvals list and in
  `acp.session.get` (`pendingApprovals`, with `requestId`, `sessionId`,
  `turnId`, `operation`, `target`, `cwd`, `argv`, `digest`, `status`).
- `acp.resolvePermission({machinaSessionId, requestId, verdict: "approved" |
  "denied", grant: "once"})` resolves the broker approval first; only when the
  approval is approved/denied and bound to the ACP turn does the bridge answer
  the ACP request (`allow_once` or `reject_once`). The mapping is one-shot;
  denied requests are never retried automatically. Errors/unknown requests
  fail closed.
- Streamed history entries carry `untrusted: true`; the UI renders them as
  external content.

## Activity Fleet integration

`fleet.overview` includes configured/discovered agents (found/connected) and
live ACP session rows (state, process alive/pid, cwd/branch/worktree match,
permission mode, stats, prompt state, pending approval count, bounded
history tail/preview). The Activity Fleet panel (`/fleet`, shortcut `0`)
supports inline-confirmed connect, prompt/steer, cancel, approve/deny exact
action, and disconnect; it never auto-approves and never displays tokens or
secrets.

## Testing with the fixture agent

`tests/fixtures/fake_acp_agent.py` implements a deterministic ACP stdio agent
used by `tests/test_acp_client.py` and `tests/test_fleet_rpc.py`. It exercises
real connect, permission approval/denial, streaming updates, slow prompts with
steer/cancel, error paths, and teardown through the gateway RPC surface.
`tests/test_fleet_rpc.py` also verifies `fleet.overview` lists the live fixture
session and degrades honestly when the database-backed sources are offline.
