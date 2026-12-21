# Hosted web app

`machina web` serves the bundled browser client and the HTTP API from one
loopback port. It is the fastest way to use Machina from a laptop browser and
from a phone: desktop and mobile share one responsive web app, one turn engine,
and one scoped credential model.

The terminal workbench is unchanged. Use `machina host` when you specifically
want a persistent tmux terminal mirror over SSH/ttyd; use `machina web` for the
browser experience, sessions, approvals, and sandbox controls.

## Quick start

On the computer that runs Machina:

```bash
machina web
```

By default it:

- binds `127.0.0.1:8000` (loopback only, never a public interface);
- serves the bundled web app at `/` and the existing API under `/api/v1/*`;
- sets the default workspace to the current directory (`--workspace` overrides);
- prints a single-use pairing link for the local browser and a separate
  single-use code for a phone or another browser;
- opens the pairing link in the local browser once the server answers `/health`;
- refuses to start in `sandbox` mode unless an isolated sandbox backend is
  actually ready.

Useful options:

```bash
machina web --workspace ~/work --port 8000 --mode ask
machina web --no-open --no-pair          # print URLs only; sign in with a key
machina web --mode sandbox               # fail closed unless sandbox is ready
```

Pairing codes and links expire after five minutes and work once. The link puts
the code in the URL fragment (`/#pair=CODE`), which the browser never sends to
the server; the app exchanges it for a device token and immediately removes the
fragment with `history.replaceState`. The operator API key is never embedded in
the page, a URL, or logs.

If a Machina server is already listening on the selected port (for example a
foreground `machina serve` or a detached `machina service start`), `machina web`
does not start a second one. With `MACHINA_API_KEY` configured it mints fresh
codes through the running server's operator-authenticated pairing endpoint,
prints the link/code, and optionally opens the browser.

## Pair a phone or another browser

The server stays on loopback. Put a private tunnel or identity-aware proxy in
front of it and keep TLS at that edge:

```bash
# Tailscale (phone and host on the same tailnet)
tailscale serve --bg 8000

# Or a named Cloudflare Tunnel protected by Cloudflare Access
# (never a public quick tunnel)
cloudflared tunnel run machina-host
```

Open the printed `https://<host>.<tailnet>.ts.net` URL on the phone and enter
the pairing code printed by `machina web`, or open the URL with
`#pair=<code>` appended. A plain-HTTP origin is not acceptable for a phone
credential.

Each paired browser holds a revocable device token with only the scopes the
operator granted. `machina web` requests:

| Scope | Allows |
| --- | --- |
| `chat` | List/create/switch sessions, read history/context/artifacts, start turns, steer, cancel, change ask/sandbox mode |
| `events` | Replay and follow live turn events (SSE) |
| `approve` | List pending approvals and resolve or resume exact actions |
| `resident:read` | Read Maki's status |
| `resident:write` | Prompt and steer Maki |
| `sandbox` | Opt in to driving sessions pinned to isolated `sandbox` mode |

API-minted pairing codes still default to the original five scopes unless
`sandbox` is listed explicitly. Device tokens never open `/rpc` or operator
routes and cannot enable `full` or `workspace` mode on their own.

Revoke any browser or phone immediately:

```bash
machina api DELETE /api/v1/devices/<device-id>
```

The web app's **Settings & connections** page shows the current device label,
scopes, host workspace, model route, sandbox state, and configured MCP servers.
Signing out removes the credential from that browser; revoking the device on
the host ends access immediately, including open event streams within ~15s.

## What the web app does

- **Sessions and Maki**: one list for Maki and Harness sessions with live
  running state, pending-approval counts, execution-mode chips, and last
  activity. Create a session inline (title, mode, optional workspace subfolder)
  and switch without losing drafts or per-session stream state.
- **Streaming chat**: detached turns persist semantic events; the browser
  replays from a cursor over SSE, renders tool calls with expandable
  arguments/output, and reconciles the canonical final answer on `done`.
- **Steering and cancel**: while a turn runs the composer queues steering for
  the next safe boundary (removable before delivery); Stop asks the stream to
  end with bounded cleanup and one persisted `cancelled` terminal.
- **Approvals**: pending approvals render inline with the exact command, cwd,
  targets, capabilities, and digest. When the live `tool_call` arguments are
  known, **Approve & continue** resolves the decision and resumes the exact
  digest-bound action through the same approval store as the desktop UI.
- **Details inspector**: session/workspace facts, execution-mode switch
  (server-validated), context window usage and recent chunks, and stored
  artifact metadata. On phones it opens as a modal sheet.
- **Settings**: read-only connection/device scopes, sandbox readiness and
  reason, workspace, model route, and MCP server states. Provider secrets and
  MCP header/env maps never cross this page.
- **Reconnect and errors**: selected-session stream status, offline banner,
  reconnect on `online`/tab focus using the persisted cursor, and explicit
  loading, empty, error, and retry states.
- **Themes and install**: light/dark/system themes persisted locally, reduced
  motion support, 44px touch targets on coarse pointers, safe-area insets, web
  app manifest and icons (installable PWA shell; no offline cache of
  conversations).
- **Accessibility**: semantic landmarks, labeled forms and icon buttons, focus
  management for the mobile drawer and inspector, visible focus rings, and
  text + icon meaning alongside color.

## Multi-session behavior and backpressure

- One session owns at most one live turn claim; starting a turn on a busy
  session returns `409`.
- Event streams are capped per device (`MACHINA_MOBILE_MAX_STREAMS`, default
  two). The client keeps at most two SSE streams open: the selected session
  first, then the most recently active live sessions. Switching sessions closes
  idle background streams and replays from each session's last cursor when
  needed.
- Every persisted event is deduplicated by monotonic per-session `seq`; the
  history snapshot cursor and replay are read from one repeatable-read
  snapshot.
- Streams close within ~15s after device revocation; rate limiting buckets
  paired devices by token hash across network changes.

## Full sandbox sessions

`sandbox` is an explicit per-session execution mode and is enforced on the
server, not just toggled in the UI:

1. **Readiness**: the host must configure an isolated terminal backend and have
   it reachable. The default `terminal_sandbox=disabled` is *not* a sandbox.
   Set one of:

   ```bash
   export MACHINA_TERMINAL_SANDBOX=docker   # or gvisor, kata, firecracker
   export MACHINA_TERMINAL_IMAGE=machina-tool-sandbox:latest
   # or a WASM guest with wasmtime on PATH:
   # export MACHINA_TERMINAL_SANDBOX=wasm
   # export MACHINA_TERMINAL_WASM_MODULE=/path/to/module.wasm
   ```

   Container backends require a reachable Docker daemon; `gvisor`, `kata`,
   and `firecracker` select their configured OCI runtime. Readiness is
   reported by `GET /api/v1/mobile/meta` as `sandbox: {ready, state, backend,
   reason, isolation}`.
2. **Creation and mode switch**: creating a `sandbox` session or switching a
   session to `sandbox` re-checks readiness. If no isolated backend is ready
   the request fails with `409 sandbox.unavailable` and a reason, and no
   session is left in a misleading mode. Paired devices also need the `sandbox`
   scope; devices may only choose `ask` or `sandbox`, and cannot change a
   `full` session. Maki's mode stays host-managed.
3. **Turn admission**: every turn in a `sandbox` session re-checks readiness
   and refuses with `409 sandbox.unavailable` if isolation became unavailable.
   Nothing silently falls back to host execution. Device turns in sandbox
   sessions run with parent authority `{"max_mode": "sandbox",
   "terminal_backend": "sandbox"}`.
4. **Execution**: the terminal tool forces the container/WASM backend whenever
   the session mode is `sandbox`; container commands run with `--network none`,
   read-only root, dropped capabilities, `no-new-privileges`, pid/memory/CPU
   limits, and only the session's workspace bind-mounted at `/workspace`.
   Unsupported or unreachable backends fail closed at execution time too.
5. **Per-session workspace**: a hosted session can pin a workspace subfolder.
   The server accepts only a folder that resolves inside the configured host
   workspace root (no `..`, no symlink escape, no missing folder; devices may
   only name relative folders). The resolution is stored as the session's
   workspace pin and is what the sandbox mount uses.

Honest boundary: file read/write tools and non-terminal tools follow the
existing Machina policy; `sandbox` specifically constrains terminal execution
to the isolated backend and denies host stdio MCP through the existing
connector policy. Operators who need stronger host isolation should run
Machina itself as a dedicated user or inside a container/VM.

When an operator changes a session to `sandbox` through the runtime `mode.set`
RPC, the same readiness check applies (fail closed for degraded or
non-isolated backends).

## Browser APIs used by the web app

All under `/api/v1/mobile/*` (Bearer device token or operator key):

| Method and path | Scope | Purpose |
| --- | --- | --- |
| `GET /meta` | `chat` | Version, principal/device, allowed modes, sandbox readiness, workspace, model route, safe MCP states |
| `GET /sessions` | `chat` | Sessions + Maki with `running`, `activeTurnId`, `pendingApprovals`, `lastEventSeq`, `queuedSteering` |
| `POST /sessions` | `chat` | Create a session (`title`, `executionMode`, `workspace`) with mode/workspace checks |
| `PATCH /sessions/{id}` | `chat` | Rename a session while idle |
| `POST /sessions/{id}/mode` | `chat` | Switch execution mode with sandbox readiness and scope checks |
| `GET /sessions/{id}/history` | `chat` | Snapshot transcript + cursor + activity |
| `POST /sessions/{id}/turns` | `chat` | Start a detached turn (`202 {turnId, cursor}`) |
| `POST /sessions/{id}/cancel` | `chat` | Stop the active turn; bounded cleanup + persisted `cancelled` terminal |
| `POST /sessions/{id}/steer` | `chat` | Queue steering for the active turn (`resident:write` for Maki) |
| `GET /sessions/{id}/steering` | `chat` | Queue snapshot for the active/retained turn |
| `DELETE /sessions/{id}/steering/{itemId}` | `chat` | Withdraw a queued steering item before delivery |
| `GET /sessions/{id}/events?after=<seq>` | `events` | SSE replay + live events, `Last-Event-ID` aware |
| `GET /sessions/{id}/context` | `chat` | Redacted context chunks, token usage, budget, goal |
| `GET /sessions/{id}/artifacts` | `chat` | Session-scoped artifact metadata (never content) |
| `GET /approvals` | `approve` | Pending approvals (one session or recent set) |
| `POST /approvals/{requestId}/resolve` | `approve` | Exact ownership/verdict/grant decision |
| `POST /approvals/{requestId}/resume` | `approve` | Continue one approved exact action as a detached turn |
| `GET /resident/status` | `resident:read` | Maki availability |
| `POST /resident/prompt` | `resident:write` | Send Maki a turn |

See [REMOTE_MOBILE.md](REMOTE_MOBILE.md) for the underlying contract and threat
model and [packages/contracts/src/mobile.ts](../packages/contracts/src/mobile.ts)
for TypeScript types.

## Security summary

- The web command binds loopback only. Reach it through SSH forwarding,
  Tailscale Serve, or a named Cloudflare Tunnel with Access; never publish the
  port publicly.
- Shell assets carry a strict CSP (`default-src 'self'`; no inline scripts or
  styles), `nosniff`, `no-referrer`, restrictive `Permissions-Policy`, and
  `no-store` on every API response.
- Only static non-secret assets are served unauthenticated at `/`; every
  conversation, approval, context, and action stays behind the authenticated
  mobile facade. Device tokens remain rejected on operator routes and `/rpc`.
- Pairing codes are short-lived, single-use, process-local, and consumed before
  a hashed device token is issued. Operator keys pasted into the web app stay
  in that tab's `sessionStorage` only.
- Mobile approvals keep exact session/turn binding, digest revalidation, and
  one-shot claim semantics; a stale approval cannot be silently reused.
- Sandbox activation and turn admission fail closed; no silent host downgrade.

## Development

The frontend source lives in `web/` (Vite + TypeScript, no runtime framework)
and builds into the shipped Python package at `machina/web/static`:

```bash
npm --prefix web ci
npm --prefix web run check     # typecheck + Vitest + ESLint + production build
npm --prefix web run dev       # Vite dev server proxying /api to :8000
```

Backend tests for this surface:

```bash
pytest -q tests/test_web_hosting.py tests/test_remote_mobile.py tests/test_cli_host.py
```

`tests/test_web_hosting.py` covers sandbox policy fail-closed behavior,
confined workspace pins, pairing/static shell CSP, multi-session activity,
real SSE steering/cancel delivery, and the `machina web` command. The Vitest
suite (`web/test/`) covers SSE parsing/reconnect, event reduction, safe
markdown rendering, DOM flows (pairing, switching, drafts, steering, cancel,
approvals, mode switching, settings, 401 recovery), stream caps, and compact
drawer/inspector accessibility.

## Limits and follow-ups

- Detached turns are in-process; a server restart loses the live turn task and
  startup reconciliation writes an interrupted terminal. Durable restart-resume
  is not implemented here.
- Pairing codes are process-local (single-worker embedded server).
- No push notifications; an approval waits until the browser reconnects or
  polls.
- The web app does not expose provider/secret/MCP configuration, host setup, or
  a file editor; those remain on the host terminal/desktop surfaces.
- Sandbox isolation depends on the configured external backend (Docker/OCI
  runtime or wasmtime). Docker must be installed and running for container
  backends; this repository does not start Docker for you.
- Replay retention is bounded (5,000 events per session) and is a reconnect
  convenience, not an audit log.
