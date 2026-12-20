# Remote mobile access

Machina can serve a phone or installed PWA through a narrow facade at
`/api/v1/mobile/*`. The phone can list Maki and Harness sessions, read a
transcript, start a turn, reconnect to its events, and resolve approvals.
It cannot call generic `/rpc`, read host credentials, change providers, or
use Maki's grant/kill/setup authority.

This page covers the pairing and HTTP contract. The control-plane line adds an
installable static PWA shell at `/pwa/`, allowlisted Web Push notifications
(scope `push`, VAPID keys), durable detached turns with idempotency, status,
cancel, and restart reconciliation, and team-mode session ACL checks — see
[CONTROL_PLANE.md](CONTROL_PLANE.md) for those endpoints and threat-model
details. Any HTTPS-capable client can still use the narrow endpoints directly.
Serve the app from the same origin as the API or add a deliberate CORS layer;
this slice adds no CORS headers.

## Deployment

Keep Machina bound to loopback and put a private tunnel or a TLS reverse proxy
in front of it. Never publish the API port directly.

### Tailscale

Install Tailscale on the server and the phone, then serve the loopback API on
the tailnet:

```bash
tailscale serve --bg 8000        # or the port Machina's API listens on
```

Open the printed `https://<machine>.<tailnet>.ts.net` URL from the phone.
Traffic stays on the tailnet and Tailscale supplies a certificate the phone
trusts.

### Caddy

Terminate TLS at Caddy and proxy to the loopback listener:

```caddyfile
machina.example.com {
    reverse_proxy 127.0.0.1:8000
    header {
        Strict-Transport-Security "max-age=31536000"
        X-Content-Type-Options "nosniff"
    }
}
```

Restrict the hostname with your DNS/firewall policy. A phone needs HTTPS; a
plain-HTTP origin is not acceptable for a credential that can act as you.

If Caddy (or another proxy) is on the same host, its TCP peer may be loopback.
The rate limiter does **not** trust `X-Forwarded-For` by default. Enable it
only for the addresses that actually proxy Machina:

```bash
export MACHINA_TRUSTED_PROXIES="127.0.0.1/32,::1/128"
```

Do not add public ranges. The rightmost untrusted hop becomes the client
identity; paired devices are bucketed by the token hash regardless of address.

## Pair once

Pairing has two steps. Only an authenticated operator can mint the code.

1. On the computer that runs Machina, create a one-use code. It expires after
   five minutes and can be used once:

   ```bash
   curl -sS -X POST http://127.0.0.1:8000/api/v1/devices/pairing-codes \
     -H "X-API-Key: $MACHINA_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"label":"Kiarad phone"}'
   ```

   The response contains a short `code` such as `ABCD-EFGH-JKLM` and the
   scopes that will be granted.

2. Enter that code on the phone. The exchange is the only unauthenticated
   device endpoint, exactly one time:

   ```bash
   curl -sS -X POST https://machina.example.com/api/v1/devices/pair \
     -H "Content-Type: application/json" \
     -d '{"code":"ABCD-EFGH-JKLM","label":"Kiarad phone"}'
   ```

   The response contains `token`. Store it in the phone's secure storage
   (Keychain/Keystore). The server keeps only a SHA-256 hash; a database leak
   does not yield a usable bearer token. The code is consumed before the
   token is issued, so a failed exchange requires a new code.

Pairing codes live in the API process. A restart invalidates unused codes
(paired devices survive). Multi-process deployments are not supported by this
slice; the embedded Machina gateway is single-process.

## Scopes

A device token carries a subset of:

| Scope | Allows |
| --- | --- |
| `chat` | List sessions, read history, start a detached turn on a visible session. Cannot prompt Maki (needs `resident:write`), cannot drive a `full`-mode session, and a device turn runs with `max_mode="ask"`. |
| `events` | Read replay/live SSE for a session. |
| `approve` | List pending approvals and resolve/resume them. |
| `resident:read` | Read Maki's status. |
| `resident:write` | Send Maki a prompt. |

The operator may narrow the set when minting the code. Unknown scopes are
rejected rather than ignored.

Deliberately unavailable to devices, even if a request is written by hand:

- generic `/rpc` and every gateway method behind it;
- `resident.grant*`, `resident.kill`, `resident.setup`, desktop actions;
- `host.*`, `interop.run`, `secrets.*`, `config.set`, `providers.*`;
- the operator session/approval REST routes.

Device requests to operator routes and `/rpc` receive `403`; an invalid or
revoked token receives `401`.

## Endpoints

All paths are under the API origin and require
`Authorization: Bearer <device-token>`.

| Method and path | Scope | Purpose |
| --- | --- | --- |
| `GET /api/v1/mobile/sessions` | `chat` | Recent sessions plus Maki. |
| `GET /api/v1/mobile/sessions/{id}/history` | `chat` | Transcript snapshot and event cursor. |
| `POST /api/v1/mobile/sessions/{id}/turns` | `chat` | Start a detached turn; returns `202 {turnId, cursor}`. |
| `GET /api/v1/mobile/sessions/{id}/events?after=<seq>` | `events` | SSE replay, then live events and heartbeats. |
| `GET /api/v1/mobile/approvals?sessionId=<id>` | `approve` | Pending approvals (omit `sessionId` for recent sessions). |
| `POST /api/v1/mobile/approvals/{requestId}/resolve` | `approve` | Approve/deny with exact session binding. |
| `POST /api/v1/mobile/approvals/{requestId}/resume` | `approve` | Continue one approved exact action. |
| `GET /api/v1/mobile/resident/status` | `resident:read` | Maki's availability. |
| `POST /api/v1/mobile/resident/prompt` | `resident:write` | Send Maki a turn. |

### Turns are detached

`POST /turns` starts the same turn lifecycle as the foreground prompt stream,
but consumes it in a tracked background task. The HTTP response does not wait
for the model: a dropped phone connection does not cancel the turn. The
lifecycle still owns the claim, approval pauses, cancellation, and cleanup.

The response's `cursor` is the newest persisted event sequence. Open
`/events?after=<cursor>` (or pass `after=0` to replay from the beginning) to
watch the turn. Event ids are monotonic per session; reconnect with the last
`id` you saw, or send `Last-Event-ID`.

```text
id: 42
data: {"sessionId":"...","seq":42,"turnId":"a1b2c3d4e5f6","type":"text","payload":{"type":"text","content":"..."},"createdAt":"..."}
```

`follow=false` returns the replay and closes, which is useful for tests and
for clients that only need catch-up. The default keeps the connection open
with `: heartbeat` comments every 15 seconds.

A device may hold two concurrent event streams by default
(`MACHINA_MOBILE_MAX_STREAMS`).

### Approvals keep their exact semantics

The mobile resolve route calls the same decision helper as
`POST /api/v1/approvals/{request_id}/resolve`:

- the caller must name the approval's bound `sessionId`;
- the verdict must be `approved`, `denied`, `cancelled`, or `expired`;
- `grant=session` records the exact reviewed capability set, never the bare
  operation;
- a second decision is `409`, not a silent overwrite;
- approval proposals are redacted at the store boundary.

After an approval, a phone continues the exact reviewed action through
`/mobile/approvals/{requestId}/resume` with the same arguments it reviewed.
The continuation revalidates the digest, tool availability, and connector
state, and asks for a fresh approval if anything changed. Mobile never gets a
shorter path to execution.

## Revocation

List devices:

```bash
curl -sS http://127.0.0.1:8000/api/v1/devices -H "X-API-Key: $MACHINA_API_KEY"
```

Revoke one immediately:

```bash
curl -sS -X DELETE http://127.0.0.1:8000/api/v1/devices/<device-id> \
  -H "X-API-Key: $MACHINA_API_KEY"
```

Revoked tokens fail the next request with `401`. An already-open event stream
is closed within about 15 seconds when the server rechecks device liveness.
Their stored transcript and approval authority are not retained on the device
by Machina; the client should delete the token on sign-out. Rotating a phone means pairing a new
device and revoking the old one.

## Threat model

This slice assumes:

- the API is reachable only over a private network or a TLS reverse proxy you
  control;
- the device is the operator's; a stolen unlocked phone has the same chat and
  approval authority until the device is revoked;
- the server host is trusted and not shared with untrusted users;
- transport security is the tunnel/proxy's job (Machina does not add TLS).

What the design protects against:

- **Database read leak:** only token hashes and public prefixes are stored.
- **Token guessing:** 256 bits of generated secret, prefix-indexed lookup,
  constant-time hash comparison, `401` for revoked/unknown/mismatched tokens.
- **Privilege escalation by request crafting:** device tokens are rejected on
  operator REST and `/rpc`; only the mobile routes accept them, and each route
  requires a scope. Host/provider/secret/resident-grant APIs stay unreachable.
- **Approval replay or mismatch:** session binding, exact digest validation,
  one-shot decisions, and the same durable store as desktop approvals.
- **Turn theft by disconnect:** turns run detached from the HTTP request, so
  closing the app neither cancels nor completes them.
- **Cross-session event reads:** every event and cursor query is keyed by the
  session id, and the session must exist.
- **Replay flooding:** reads are paged (1,000 events), replay per connection is
  bounded (5,000), streams are capped per device, and the HTTP limiter is keyed
  by device token hash.
- **Spoofed client addresses:** `X-Forwarded-For` is ignored unless the TCP
  peer is explicitly trusted.

What it does **not** protect against:

- a compromised server, a malicious operator with the API key, or an attacker
  who can read the phone's secure storage;
- approval decisions made by someone holding an unlocked paired phone;
- a public deployment without TLS or an access proxy;
- malware on the phone reading the SSE stream or transcript.

## Limitations and deferred work

- **PWA/push additions.** `/pwa/` ships a CSP-strict static shell and service
  worker (cache limited to `/pwa/`, no embedded keys, only the narrow mobile
  facade API). Web Push uses allowlisted payloads (never transcript/prompt
  content) and VAPID credentials from env; when VAPID is unconfigured, test
  delivery stays pending and nothing is sent.
- **Detached turns are durable.** Turns persist in `detached_turns` with
  idempotency, cancellation, status/list endpoints, and a background runner.
  Startup reconciliation marks dead/expired running rows `interrupted`, appends
  one aborted terminal, cancels bound approvals, and keeps queued rows so they
  execute after restart. There is no mid-turn restart-resume: an interrupted
  turn ends honestly and a new turn can be submitted.
- **Event retention is bounded** to 5,000 rows per session (pruned in
  increments). Replay is a reconnect convenience, not an audit log; durable
  audit events remain authoritative.
- **Pairing codes are process-local** with a five-minute TTL and a 16-code
  cap. Multi-worker pairing needs a shared table.
- **Push is Web Push only.** There is no ntfy/APNs/FCM sender; Web Push uses
  RFC 8291 `aes128gcm` + VAPID ES256 and allowlisted payloads carrying only ids
  and event kind, never message content.
- **One session event stream per turn family.** Events are stored per session,
  not per turn; clients filter on `turnId`.
- **Replay covers mobile-started detached turns.** Foreground `/prompt` and
  Maki's autonomous gateway turns keep their existing wire-only behavior and do
  not append replay rows in this slice. Adding them needs a bounded write
  policy for high-rate token deltas.
- **Detached turns persist each semantic event, batched.** `turn.started`,
  tool, approval, and terminal events are one row each; consecutive `text`
  deltas are coalesced into a bounded batch (16 events / 2048 chars / ~150 ms)
  written as one row, flushed before any non-text event and before terminal,
  so a long answer is not one DB transaction per token. `done.content` is the
  canonical full answer. A persistence failure is never silent: a durable
  `turn.event_gap` row is written on recovery, a failed append is logged, and
  a missing terminal is appended as an `aborted` terminal by startup
  reconciliation. Retention is bounded per session.
- **Exactly one terminal.** Every persisted stream ends with one `done` event
  carrying `status: completed|failed|cancelled|aborted`, persisted once on
  normal, error, timeout, ownership-loss, cleanup-pending, cancellation, and
  restart paths. `error`/`turn.ownership_lost`/`turn.cleanup_pending` are
  additional frames, not replacements for terminal.
- **Reconnect cursor.** `after=<seq>` plus a standard SSE `Last-Event-ID`
  header resolves to `max(after, Last-Event-ID)`; a malformed header is `400`.
  `GET /history` returns transcript + cursor from one repeatable-read snapshot.
- **Device authority is narrower than session authority.** A paired device
  driving a turn is intersected with session/agent authority and capped at
  `max_mode="ask"`; full-mode sessions reject device turns with `403`.
  Approval resume revalidates one digest-bound exact action.
- **No mobile turn cancel or steering.** A busy session returns `409`; the
  phone can wait, watch the event stream, or resolve a pending approval. The
  desktop surface keeps cancel/steer authority.
- **No device-level self-revocation or token rotation UI.** Revocation is an
  operator action for now.
- **The mobile facade does not expose job, memory, document, provider, or
  host management.** That is deliberate.
