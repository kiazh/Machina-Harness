# Maki, the resident companion

Status: **resident foundation, private boundaries (receipts, budgets, encrypted vault, pairing-gated channels, local voice + PWA shell), and opt-in personal activity implemented.**

For the product target and end-to-end checks, see [what done looks like](MAKI_AND_HARNESS_DONE.md).

Maki is a dedicated Machina session with a stable profile,
always-injected core memory, autonomy grants, and a native macOS notch client.
It is a normal turn engine with an identity and a policy layer — not a second
agent runtime.

## First-time setup

Run `/agent` to pick the name Maki calls you and optionally save a contact
email. The address is available for requests that need it. It does not sign
you in to an account. After saving, open Maki or choose **Connect an app**
to use Machina’s existing connector setup. Use `/agent setup` to revisit
these details, or `/agent forget contact_email` to remove the address.

## Autonomy

`/agent start` unpauses Maki and starts the heartbeat. Explicitly creating
a goal also enables the heartbeat without lifting an operator pause.
An active goal gets one bounded worker attempt, with permissions checked in
Ask mode. The worker leaves Maki’s chat available and records its result in
For you. Pause and resume a goal to continue in its saved worker session.
Related follow-ups resume an idle child chat instead of spawning a duplicate;
parent compaction, `subagent_retention_minutes` (1440), and
`subagent_max_retained` (4 per parent) clean up idle/failed child chats.
Review the previous result before asking Maki to retry. Older goals need
explicit reactivation. Incoming observations do not start a worker. `/agent stop`
pauses the heartbeat, and `/agent kill` also revokes grants.

When a worker needs your decision, its question appears in the notch. You
can select an answer, type one where offered, or skip. The worker waits up
to ten minutes in its current turn, leaving Maki's chat available. A gateway
restart interrupts that turn, including any unanswered question.

Workers can also ask Maki for a decision. If Maki's immediate reply channel
has closed, the question stays in the worker mailbox while that turn is live.
On Maki's next conversation turn, it can answer from known facts or ask you
for the missing decision. The worker can read the answer in its inbox.

```text
/agent goal add ship the refactor
/agent goals
/agent goal done <id>
```

## Harness handoff

From the active project in the terminal, use
`/agent handoff 60 Finish the regression tests`. Maki can inspect that
session, send guidance to its running turn across gateways, or submit its
next turn when idle. The owning turn applies guidance at a model boundary.
Your queued messages take precedence. This command grants those controls for the supplied
duration. Approval decisions require an explicit session and operation grant.
`/agent revoke <grantId>` ends further authority under that grant.

Handoff keeps the project and its transcript in the existing Harness
session. Guidance is bound to the turn that was active when Maki sent it.
After a gateway restart, Maki can check the same project again while its
grant is active. A check looks at current work and approvals before choosing
another action. It saves a checkpoint that appears under **For you** in
the notch and in `/agent status`. A handoff allows up to 12 checks, spaced
five minutes apart. It also stops checking after completion, when Maki is
waiting for your decision, or when you take back control. Cancel the project
turn or revoke the handoff grant to take back control.

The acceptance target is in [what done looks like](MAKI_AND_HARNESS_DONE.md).

## Voice

Hold Command and backtick to dictate with another app focused. Release the
shortcut to send the transcript. The notch microphone button is also available.
Recognition uses Apple’s on-device Speech framework and requires on-device
support. Two-way local voice continues in the notch and PWA:

- **Notch:** replies stay in text by default. Settings → *Speak replies locally*
  enables on-device `AVSpeechSynthesizer` playback with a text-only fallback.
  Settings → *Privacy indicator while listening* shows a microphone-open and
  on-device note whenever dictation is active. Reduce motion limits waveform
  animation without hiding the microphone state. Push-to-talk requires the key
  or button to be held; denied/restricted microphone or speech permission,
  missing on-device recognition, or an unavailable voice fall back honestly to
  text.
- **Backend:** `resident.voice.status` reports adapters, settings, and state
  hints; `resident.voice.set` (operator local only) stores preferences in
  `resident_voice_settings`; `resident.voice.speak` (operator local only)
  validates and redacts text, then invokes the local macOS `say` utility or
  Windows SAPI via fixed PowerShell argv (never a shell; Windows text goes to
  stdin), or returns an honest text-only fallback on unsupported hosts or when
  the adapter is unavailable. No backend function captures or stores audio;
  tests inject a fake runner.
- **PWA:** `/maki/` exposes push-to-talk with Web Speech when available,
  explicit permission states, privacy indicator, reduced-motion and local
  browser speech toggles, and manual text fallback.

## Screen and connector access

Use **Read screen text** for local text recognition. Only the recognized
text is sent with the current Maki turn. **Look at screen** includes an image
when layout or visual details matter. Both actions use macOS Screen Recording
permission.

For an eligible connector request, choose **Allow 3 times for 1h** in the
notch to allow the reviewed action and two more calls to the same tool on
the same account. Use **Allow once** for a single action. Revoke the
remaining uses under **Granted access** in notch settings.

The terminal can create a grant with its own duration and limit. Copy the
exact target from the approval or from the tool's description. For example, use
`/agent grant 60 tool.mcp_call --sessions <session-id> --targets <connector-target> --workers --max 3`.
A changed connector or reauthorized account needs a new target.

## Pieces

| Piece | Location |
|---|---|
| Profile, core memory, grants, audit | `machina/resident/store.py` |
| Session bootstrap and status | `machina/resident/runtime.py` |
| Gateway methods | `machina/gateway/features/resident.py` |
| Resident-only tools | `machina/tools/resident.py` |
| Local notch token | `machina/resident/token.py` |
| Cross-platform file/lock/DPAPI support | `machina/resident/platform_support.py` |
| Native notch app | `notch/` |
| TUI command | `ui/src/features/agent.ts` (`/agent`) |
| Autonomous heartbeat | `machina/resident/daemon.py` |
| Notch voice input / local reply speech | `notch/Sources/MachinaNotch/VoiceInput.swift`, `ResidentSpeech.swift`, `VoiceReplyPolicy.swift` |
| Schema | `machina/db/resident_schema.sql`, `machina/db/private_resident_schema.sql` |
| Receipts / budgets / vault | `machina/resident/receipts.py`, `budgets.py`, `vault.py` |
| Channels | `machina/resident/channels/` (`policy.py`, `adapters.py`, `store.py`, `service.py`) |
| Voice / push helpers | `machina/resident/voice.py`, `machina/resident/push.py` |
| Operator CLI / local RPC | `machina/cli/resident.py`, `machina/gateway/features/resident_private.py` |
| Mobile / PWA / inbound HTTP | `machina/api/routes/mobile.py`, `machina/api/routes/pwa.py`, `machina/api/routes/channels.py`, `machina/api/pwa/` |

## Authority model

- Default profile mode: `auto-safe`, mapped to the session's `workspace` mode.
  Reads, drafts, and workspace-local work can proceed; external sends and
  irreversible actions still need approval.
- `ask` maps to `ask`; `full` maps to `full`. The profile mode is applied to the
  resident session whenever it is opened.
- Grants are explicit rows with operation/session/target patterns, an optional
  action budget, and an expiry. They are created only by the user surface.
- The resident cannot create or extend grants. It can resolve an approval only
  when a grant matches the operation, session, and target.
- `resident_proxy_resolve` is resident-session-only; every resolution records
  `resident:<grant-id>` as the principal and writes an audit row.
- `resident.kill` revokes every active grant and pauses the profile.

## Gateway methods

`resident.status`, `resident.prompt`, `resident.context`, `resident.events`,
`resident.profile.set`, `resident.self.set`, `resident.memory.get/set/forget`,
`resident.grant.create/list/revoke`, `resident.approval.list/resolve`,
`resident.kill`.

All are local-terminal capabilities. The notch reaches them over loopback
HTTP using the 0600 `~/.machina/notch.token`. On `/rpc` the token enables
`resident.*` and the resident session’s read-only history and approval
views. The token scopes approval listing and decisions to Maki’s session.
Other RPCs require their usual API authorization.

Terminal approval cards show the reviewed command and its working folder.
Allow once applies to that exact action. Denying an action also denies exact
retries in the same turn. Routine workspace commands proceed under the
existing permission policy.

## Memory

- `resident_core_memory` is always injected into the resident session and,
  when `shared_memory` is on, other chats. It is bounded to 24 rows / 1,600
  characters and rendered as stable facts.
- The notch records changes in the frontmost app’s name and identifier.
  Background observations leave window titles, selections, URLs and screen
  pixels in the source app. Explicit screen requests have their own capture path.
- Episodic memory continues to use the existing memory tables and
  consolidation pipeline; the resident layer does not duplicate it.

## Notch

See [`notch/README.md`](../notch/README.md). The app is a Swift package with a
bundle script; it uses AppKit materials, a vector mascot, synthesized
non-verbal cues, and the loopback gateway.

## Verifiable boundaries

### Receipts

Every resident action appends a durable row to `resident_receipts` and
registers its tamper-evident receipt: approval decisions (including
grant-scoped and connector scope grants), grant create/revoke, kill, desktop
enqueue/finish, handoff create/dispatch/checkpoint/take-back, personal-cycle
start/rest/artifact/finish, memory/vault/budget/voice setting changes, channel
create/pair/revoke/inbound prompt/approval/outbound request/approval/send, and
general `resident_actions` rows. A receipt binds the grant, exact approval id
and digest, budget snapshot, redacted action metadata (argv/cwd where
relevant), artifact SHA-256 and size, outcome, and a mandatory
`limitsDisclosed` list. Payloads are redacted by default: secrets, emails,
token-like values, and overlong text are replaced before hashing and storage.

Each profile keeps an append-only hash chain (`seq`, `prevHash`,
`payloadHash`, `chainHash`). When the local Ed25519 signing key is available
(`~/.machina/keys/resident-receipt-signing.key`, 0600; override with
`MACHINA_RECEIPT_KEY_FILE`) the chain hash is signed and the provenance label
is `signed-local`; otherwise the receipt is honestly labeled
`unsigned-local`. Signing can be disabled with `MACHINA_RECEIPT_SIGNING=0`.
Receipts are mirrored into the encrypted vault. Gated actions fail closed if
the receipt store cannot append: admitting a personal cycle commits the start
receipt in the same transaction as the run.

```text
machina resident receipts list [--limit N] [--kind K] [--after SEQ]
machina resident receipts export [--out bundle.json] [--limit N]
machina resident receipts verify [bundle.json]     # stored chain when no file
```

Local RPC equivalents: `resident.receipt.list`, `resident.receipt.export`,
`resident.receipt.verify`. `verify` checks format, sequence/link continuity,
payload/chain hashes, mandatory limits disclosure, redaction disclosure, and
signature validity (forged `signed-local` without a valid signature fails).
Local signing proves local integrity only; it is not a third-party identity or
hardware attestation.

### Budgets and cooldowns

A hard per-UTC-day envelope lives in `resident_budgets` (defaults: 200,000
tokens, $2.00 in estimated cost micros, 500 actions, 64 MiB storage, cooldown 0
seconds). `resident_budget_usage` holds daily totals, durable
`resident_budget_reservations` tie each admission to its kind/action key, and
`resident_cooldowns` records per-key `next_allowed_at`. Admission runs in one
PostgreSQL transaction under an advisory lock and the budget row, so concurrent
callers cannot race past a limit; denial order is paused → disabled → vault
unavailable → cooldown → token → cost → action → storage. Settlement adjusts a
reservation to actual values (overage is added to usage so the next admission
denies; unused allowance is refunded) and `release` refunds a reservation only
when no effect occurred. A crash leaves reservations counted, so a restart
cannot reset spend.

The gate is used by personal cycles (in addition to their lifetime life
budgets and interval schedule), channel prompts/reads/approvals, outbound
channel sends, and vault-dependent actions. A missing or unreachable budget
store fails closed. Budgets are operator-only:

```text
machina resident budget status
machina resident budget set --tokens N --cost-micros N --actions N \
  --storage-bytes N --cooldown-seconds N [--enabled|--disabled]
```

Local RPCs: `resident.budget.status`, `resident.budget.set`. Channel senders,
paired devices, and Maki herself cannot call these; no channel scope
combination authorizes grant/budget/scope/kill/vault operations.

### Private data vault

`machina/resident/vault.py` stores AES-256-GCM ciphertext in per-item files
under `<MACHINA_HOME>/private-vault` (`MACHINA_VAULT_DIR` overrides). Directories
are 0700 and files 0600, owner-checked, single-link, and opened without
following symlinks; loose permissions fail closed. The key lives in
`key.json` (0600) or, with `MACHINA_VAULT_BACKEND=keyring`, in the OS keyring.
The encrypted index holds per-item metadata: kind (`memory`, `project`,
`artifact`, `token`, `receipt`, `outbox`, `channel`, `note`), label, size,
SHA-256, timestamps, expiry, tags, provenance, and redaction mode.

Encrypted items include resident core-memory entries (`resident.memory.set`,
`resident.memory.add`, `resident.memory.forget`, and the `resident_remember`
tool mirror/delete the vault copy; writes and forgets fail closed when the
vault is locked/corrupt/unsafe), personal-cycle artifacts (written to the fixed
personal workspace and their encrypted vault copy; the cycle fails closed if
the copy cannot be stored), channel shared secrets and outbound bodies, and
redacted receipts. Personal project deletion also deletes its vault artifact
copies. Vault state values are `uninitialized`, `ready`, `key_missing`,
`corrupt`, `permission_error`, or `unavailable`; only `ready` permits access.
Key loss makes ciphertext unrecoverable by design — there is no backdoor.

Operator controls:

```text
machina resident vault status
machina resident vault init
machina resident vault export [--out file.json] [--ids a,b] --confirm
machina resident vault delete (--all | --ids a,b) --confirm
machina resident vault retention [--days N] [--max-items N] [--max-bytes N]
machina resident vault rotate --confirm
```

Local RPCs: `resident.vault.status`, `.init`, `.export`, `.delete`,
`.retention`, `.rotate` (export/delete/rotate require `confirm: true`).
Rotation adds the new key first, re-encrypts the index and every item, and
prunes old keys only after every envelope uses the new key, so a crash
mid-rotation leaves all items decryptable. Deletion removes every requested
index entry in one atomic index write before unlinking files.

### Channels with pairing and scopes

Email, Slack, Telegram, and generic webhook adapters normalize inbound/outbound
messages and verify an HMAC-SHA256 `X-Maki-Signature` over the exact raw body
using the channel secret held in the vault (never in DB, config, logs, status,
or receipts). The default outbound transport remains a local filesystem spool
(0700/0600 under `MACHINA_CHANNEL_SPOOL_DIR` or `$MACHINA_HOME/channel-spool`);
tests also use an in-memory recording transport. Production outbound transports
are explicit per-channel opt-ins described below. Inbound HTTP:
`POST /api/v1/channels/{channel_id}/inbound`.

- **Pairing:** `machina resident channels create <kind> <name> [--config JSON]`
  returns the generated shared secret once. `channels pair <channel> --sender
  <identity> --scopes read,prompt,approve [--ttl-minutes N]` returns a one-use
  `MPAIR-XXXX-XXXX-XXXX` code (stored only as a hash); a sender redeems it with
  `/pair <code>` over the channel. Codes are sender-bound, expiring, and
  revocable (`pairing-revoke`); senders are revocable immediately
  (`sender-revoke`); channels can be paused or revoked. Optional
  `allowedSenders` narrows the allowlist further.
- **Scopes are capability-separated:** `read` allows `/status`, `/receipts`,
  `/help`; `prompt` allows plain text or `/prompt <text>`; `approve` allows
  `/approvals`, `/approve <requestId> <digest>`, `/deny <requestId> <digest>`.
  No scope combination authorizes grants, budget changes, scope widening,
  killing Maki, vault controls, or channel management. Privileged slash
  commands are always denied with a receipt. `/approve` requires the exact
  digest; approvals resolve with a `channel:<channelId>:<senderDigest>` human
  principal.
- **Limits/idempotency:** per-message and attachment size bounds, per-sender
  inbound rate limit, cooldown, and `(channel, external_id)` idempotency (a
  replay returns the stored outcome without re-executing or emitting a second
  receipt). Every authenticated inbound action and outbound transition passes
  the unified budget/cooldown/pause/vault gate and emits a receipt.
- **Outbound sends:** `request_outbound` creates an exact-digest approval card
  and stores the body only as vault ciphertext; execution is refused until an
  explicit human approval is recorded on the outbox (`approved_by`), and no
  grant, agent, resident, or policy principal can resolve it. The human can
  approve/deny through the notch/terminal (`resident.approval.resolve`), the
  operator/mobile approval route, or a channel sender with `approve` scope.
  Execution claims the one-shot approval exactly once, sends once, and records
  `sent`/`failed`/`unknown`. A transport crash or stale `sending` row becomes
  `unknown` and is never retried automatically.

#### Production outbound transports

Each channel chooses at most one outbound transport; the default is `local`
(the inspectable filesystem spool). Production modes are selected only by an
explicit `transport` setting and validated per channel kind:

| Kind | `transport` | Fixed destination / non-secret options | Vault credentials (item kind `token`, label `channel-transport:<kind>:<name>`) |
| --- | --- | --- | --- |
| `email` | `smtp` | `smtpHost`, `smtpPort` (default 587 starttls / 465 ssl), `smtpTls` = `starttls`\|`ssl` only (plaintext SMTP is rejected) | `username`, `password` |
| `slack` | `slack_api` | Fixed `https://slack.com/api/chat.postMessage`; `transportTimeoutSeconds` only | `botToken` (`xoxb-...`) |
| `telegram` | `telegram_api` | Fixed `https://api.telegram.org/bot<token>/sendMessage`; `transportTimeoutSeconds` only | `botToken` (`<id>:<secret>`) |
| `webhook` | `https` | `url` (https only, no userinfo), `transportTimeoutSeconds` | `signingSecret` |

- **Configuration:** `transportTimeoutSeconds` is bounded to 1–60 seconds
  (default 15). Option keys are rejected unless an explicit `transport` is set,
  and secret-looking keys (`token`, `password`, `signingSecret`, `transportRef`,
  `secretRef`, ...) are rejected in plain channel config. Credentials are
  validated, sealed as AES-256-GCM ciphertext in the local encrypted vault, and
  referenced from DB config only by an opaque `transportRef`. `public_channel_config`
  / operator status / `channels list|status` omit `secretRef` and `transportRef`
  and never return credentials; receipts record only the transport mode and
  whether credentials were updated. Rotating credentials writes a new vault item
  and deletes the old one; switching to `local` or revoking the channel deletes
  the transport vault item (revocation also deletes the inbound secret item).
- **Operator surfaces:** `resident.channels.transport.set` (local RPC only;
  `channelId`, `transport`, non-secret `options`, `credentials`; returns a
  redacted channel view) and
  `machina resident channels transport <channel> --transport <mode> [--options JSON] [--credentials-stdin]`.
  `--credentials-stdin` reads a JSON object from stdin (or use hidden prompts);
  secrets are never accepted as CLI arguments or printed. `channels create` /
  `resident.channels.create` can also choose a production transport at creation
  when valid credentials are supplied, but the default flow is create local then
  configure. A channel configured for production fails closed with
  `ChannelUnavailable` before approval claim/budget if its vault item is
  missing, mismatched, or the vault is locked/corrupt.
- **Slack Web API:** one HTTPS POST with `Authorization: Bearer <botToken>` and
  a bounded JSON body (`channel`, `text`, `mrkdwn: false`, optional `thread_ts`,
  `metadata`). The token never appears in request URLs, logs, status, receipts,
  error reasons, or result payloads. HTTP 401/403 and Slack `invalid_auth` /
  `token_revoked` / `missing_scope` map to `slack_auth_failed`; 429 /
  `ratelimited` to `slack_rate_limited`; channel errors (`channel_not_found`,
  `not_in_channel`, `is_archived`, ...) to `slack_channel_error`; redirects are
  refused. A 5xx/408, timeout, malformed JSON/`ok`/`ts`, or connection loss
  after write is `TransportUncertain`.
- **Telegram Bot API:** one HTTPS `sendMessage` POST with only `chat_id`, the
  literal `text`, and `disable_web_page_preview: true`. Client-supplied
  `parse_mode`, `reply_markup`, or other fields are never forwarded, so text is
  sent verbatim without markup injection. The bot token is confined to the
  request path to the fixed `api.telegram.org` host and is redacted everywhere
  in outputs, logs, receipts, and fixed-string errors (no URLs or exception text
  are surfaced). 401/403 auth, 429 rate limit, invalid chat/blocked bot, and
  invalid message map to definite rejections; 5xx/408/timeout/malformed
  responses are uncertain.
- **SMTP submission:** connects with `smtplib` and strictly verified TLS
  (`check_hostname=True`, `CERT_REQUIRED`, TLS ≥ 1.2) using STARTTLS or implicit
  SSL; plaintext is not supported. Messages are built with
  `email.message.EmailMessage` with authored `From`, `To`, `Subject`, `Date`,
  `Message-ID`, `X-Maki-Idempotency-Key`, and UTF-8 plain text. CR/LF/NUL in
  headers (Subject/From/To/idempotency key), invalid addresses, and oversized
  messages are rejected before connecting; auth, sender/recipient, and DATA
  rejections are definite failures; timeouts, disconnects, and unexpected
  in-flight errors are uncertain. IMAP/inbound polling is not implemented.
- **Signed HTTPS webhook:** the URL must be `https://` with no userinfo,
  control/backslash characters, or literal localhost/private/link-local/
  multicast/reserved/metadata address. At send time the hostname is resolved,
  every resolved address must be globally routable, and the connection is pinned
  to a validated IP with TLS SNI/hostname verification preserved. Redirects are
  never followed. The JSON envelope is bounded and signed with
  `X-Maki-Signature: sha256=<hex>` = HMAC-SHA256 over `<X-Maki-Timestamp>.<body>`,
  plus `X-Maki-Timestamp` and `X-Maki-Idempotency-Key`; 2xx is acceptance, 3xx/4xx
  are definite rejections (rate limit/auth/not-found/conflict/... mapped to fixed
  reasons), and 408/5xx/timeout/oversized response/malformed response are
  uncertain.
- **Failure semantics and authority:** every production send still requires the
  explicit human approval recorded on the outbox, exact digest, live approval
  TTL, single-claim execution, budget/cooldown/pause/vault gate, and receipts.
  A missing/invalid transport fails closed before claim. Definite pre-delivery
  rejections mark the outbox `failed` (`transport_rejected:<reason>`) and emit a
  failed receipt; timeout/ambiguous/malformed or unexpected failures mark it
  `unknown` (`outcome_unknown:<reason>`) and never resend automatically. The
  legacy local spool and recording transports keep their existing behavior.

```text
machina resident channels list
machina resident channels status <id|name>
machina resident channels create <email|slack|telegram|webhook> <name> [--config JSON]
machina resident channels transport <id|name> --transport local|smtp|slack_api|telegram_api|https [--options JSON] [--credentials-stdin]
machina resident channels pair <id|name> --sender <id> --scopes read
machina resident channels revoke <id|name>
machina resident channels outbox-request <id|name> --to <recipient> --body <text>
machina resident channels outbox-resolve <outbox|requestId> --approve|--deny [--digest D]
machina resident channels outbox-execute <outboxId>
machina resident channels reconcile
```

Local RPCs mirror these as `resident.channels.*` (including
`resident.channels.transport.set`).

### Voice, privacy surface, and PWA

The local voice policy is shared by `machina/resident/voice.py` and the notch's
`VoiceReplyPolicy.swift`: push-to-talk blocks listening unless held, on-device
STT permission states are explicit (`permission_required` with a prompt hint),
the privacy indicator is visible only while the microphone is actually open,
reduced motion disables waveform animation, and output requires explicit
`outputEnabled` with text-only fallback. Preferences live in
`resident_voice_settings`. `machina resident voice status|set|speak` and
`resident.voice.status|set|speak` expose the same surface (speak is local
operator only; text is redacted before speech; macOS uses `/usr/bin/say` argv,
Windows uses fixed PowerShell SAPI argv with text on stdin when available,
otherwise an honest text-only fallback).

The installable PWA shell is served at `/maki/` (assets under
`machina/api/pwa/`, strict CSP, no inline script, service worker scoped to
`/maki/`). Its mobile-first interface has four tabs: Now (presence, resident
telemetry and budget runways, conversation history, and a composer with
push-to-talk), Approvals (exact review cards with allow-once/deny plus outbound
messages with an explicit confirm-then-send action; approval alone never
sends), Journal (redacted receipts and activity), and Settings (voice, privacy
indicator, reduced motion, local speech output, notifications, and unpair). A
dot-matrix field responds to resident state and pointer movement and freezes
with reduced motion; the shell uses a self-hosted Bricolage Grotesque variable
font. The service worker never caches `/api/*` responses. Mobile endpoints:

| Endpoint | Scope | Purpose |
| --- | --- | --- |
| `GET /api/v1/mobile/resident/status` | `resident:read` | Status plus budget snapshot. |
| `GET /api/v1/mobile/resident/receipts` | `resident:read` | Recent redacted receipt summaries. |
| `GET /api/v1/mobile/resident/voice` | `resident:read` | Voice capabilities/preferences/privacy flags. |
| `GET /api/v1/mobile/push/vapid` | `resident:read` | Whether push signing is configured (public key or null). |
| `GET/POST/DELETE /api/v1/mobile/push/subscriptions` | `events` | Register/list/revoke this device's Web Push subscription (no sender in this slice). |
| `GET /api/v1/mobile/resident/outbox` | `resident:read` | Redacted outbound rows joined with channel name/kind/transport; stale `sending` rows reconcile to `unknown` first; no bodies or recipient addresses. |
| `POST /api/v1/mobile/resident/outbox/{outboxId}/execute` | `approve` | Explicit second-step send of one already human-approved outbox row through the governed single-claim path; returns `sent`/`failed`/`unknown`/`denied`/`pending_approval`/`sending` (replay returns `already`). |

### Windows support

Maki's resident backend, vault, budgets, receipts, channels/transports,
CLI/RPC, mobile API, and `/maki/` PWA run natively on Windows (Python 3.12+).
The native Swift notch app (`notch/`), Apple Speech/AVSpeech voice, screen
capture, and focused desktop input remain macOS-only: `setup_desktop` reports
unsupported without invoking macOS tools, and desktop input specs fail with a
clear macOS-only error.

- **Install and run:** use the Windows PowerShell installer in the top-level
  [README](../README.md#install), or a source checkout with `py -3.12 -m venv
  .venv`, `.venv\Scripts\python -m pip install -e .`, and
  `.venv\Scripts\Activate.ps1`, then run `machina install`, `machina init`,
  and the normal CLI/workbench. The database can be a Windows PostgreSQL
  service or configured `MACHINA_DATABASE_URL`; budgets, approvals, outbox,
  channel, and portal concurrency use PostgreSQL transactions/advisory locks,
  not POSIX locks. Resident CLI commands, local JSON-RPC, `/api/v1/mobile/*`,
  and `/maki/` have no macOS dependency.
- **Vault and DPAPI:** AES-256-GCM item/index encryption and key
  rotation/delete/export behave the same on Windows. With the default `file`
  backend, `%USERPROFILE%\.machina\private-vault\key.json` (or
  `MACHINA_HOME`/`MACHINA_VAULT_DIR`) is a DPAPI wrapper produced with
  `CryptProtectData`/`CryptUnprotectData` for the current Windows user (no UI
  prompts) rather than a plaintext keyring JSON file. POSIX uid/0600/0700/
  single-link checks are not applied on Windows; protect the Windows account
  and profile ACLs normally. State still fails closed for missing keys,
  corrupt ciphertext/wrappers, DPAPI failures, link-like/reparse paths, and
  unavailable DPAPI. A legacy plaintext POSIX `key.json` copied to Windows is
  rejected rather than silently weakened; move data with decrypted operator
  export. `MACHINA_VAULT_BACKEND=keyring` uses the optional `keyring` package
  and OS credential store, reporting unavailable cleanly when absent.
  `vault status` includes `keyProtection` (`windows-dpapi`, `posix-file-mode`,
  or `os-keyring`).
- **Locking and atomic files:** local file locks use `fcntl` on POSIX and
  `msvcrt` byte-range locks on Windows (`private-vault\.lock`); atomic writes
  use sibling temp files plus `os.replace` with bounded retries for Windows
  sharing violations (vault index/rotation/delete/key writes, receipts export,
  notch token publication). The local channel spool uses atomic temp+replace;
  `spoolDir` and `MACHINA_CHANNEL_SPOOL_DIR` accept Windows drive-letter/UNC
  paths, and `Path` handles either separator style. Vault/spool/receipt
  filenames are UUID/hex fixed names, so Windows reserved device names are not
  user-controlled. Paths longer than 260 characters depend on Windows
  long-path support being enabled for Python and the OS; keep `MACHINA_HOME`
  reasonably short.
- **Receipts and token:** the receipt Ed25519 signing key is created under
  `%USERPROFILE%\.machina\keys\resident-receipt-signing.key` (or
  `MACHINA_RECEIPT_KEY_FILE`) and inherits the user-profile ACL; POSIX 0600 is
  enforced on POSIX only. The loopback notch token at
  `%USERPROFILE%\.machina\notch.token` works on Windows for gateway auth and
  refuses link-like paths. Channel transports (`smtp`, `slack_api`,
  `telegram_api`, `https`) use Python `ssl` (Windows certificate store),
  stdlib `smtplib`/HTTPS sockets, and fixed argv/stdin with no shell.
- **Voice fallback:** when Windows PowerShell with `System.Speech` is
  available, backend TTS reports `windows-sapi` and runs fixed
  `powershell.exe -NoProfile -NonInteractive -Command <script>` argv with
  redacted text passed on stdin (never shell or argv). Otherwise capability
  and status honestly report `text_only` (`ttsAvailable: false`, `ttsMode:
  text_only`, `preferredTts: text-only`), and `resident.voice.speak` returns a
  text-only fallback with `windows_sapi_unavailable`. The PWA uses the
  browser's Web Speech API/speech synthesis on Windows and uploads no audio.
  The macOS `say` adapter, Apple Speech/AVSpeech, native notch, screen capture,
  and desktop input remain macOS-only.
- **PWA and mobile:** `/maki/` serves fixed allowlisted assets from
  `machina/api/pwa/` through `pathlib` with strict CSP; Windows paths/backslashes
  in the checkout do not affect URL routing. Pairing, approvals, resident
  status, voice status, receipts, and the explicit approved-outbox send flow
  are platform-neutral. Web Push/VAPID delivery remains parent integration.

### Honest limits

- Local receipt signing proves local integrity only; a host attacker who can
  rewrite the database can re-sign with a stolen key. Hash collision resistance
  is assumed, not proven. Redaction cannot catch unknown or transformed secrets.
- Vault key loss is unrecoverable; corruption is detected and fails closed
  rather than silently resetting. On Windows the key is DPAPI-wrapped for the
  current user (or stored in the optional OS keyring); Windows file ACLs and
  the account profile are the outer protection boundary, and DPAPI normally
  prevents reading the key from another user or machine. Keyring backend
  depends on the OS keyring.
- Budgets use conservative admission estimates; actual provider billing may
  differ. Provider calls made outside these gates are not counted.
- Channel transports are honest about their boundary: `smtp` submits via a
  configured TLS SMTP server (no IMAP/inbound polling or SMTP delivery
  receipts), `https` webhooks refuse redirects and non-global targets and pin
  the resolved IP for the connection, and Slack/Telegram use fixed HTTPS API
  endpoints. A `sent` result attests only the definite acceptance response from
  that boundary (or the local spool file); provider rendering, later changes,
  bounces, and real external delivery are not attested. There are no automatic
  retries: timeouts/ambiguous outcomes are `unknown`, and callers must inspect
  the destination before requesting a fresh approval.
- Contract tests use injected fake HTTP/SMTP senders and make no network calls;
  real DNS/TLS/provider behavior and live inbox delivery are not exercised by
  the automated gates. Telegram's bot token necessarily travels in the fixed
  API request path to `api.telegram.org`, but it is never logged, returned,
  receipted, or included in error text.
- The PWA registers push subscriptions and handles `push` events, but Machina
  does not yet run a push sender; notifications work while the shell is open.
- The local macOS `say` adapter, Swift AVSpeech/Apple Speech paths, and
  focused desktop input execute only on macOS; Windows uses the PowerShell
  SAPI adapter when available and otherwise falls back to text-only. Tests use
  deterministic fakes and never capture audio.

## Next

Developer ID signing and notarization remain open. The development bundle
can require macOS permissions to be granted again after a rebuild.

## Personal life

Use `/agent life on` or the notch’s independent-activity control to opt in.
`/agent life` shows project status and the newest saved artifact. Use
`/agent life off` to stop personal activity while retaining its history.
`/agent life project <id> <active|finished|abandoned>` corrects a project’s
status and prevents a stale autonomous proposal from overwriting it.
`/agent stop` pauses the resident heartbeat, including its scheduled goal
worker. Interactive workers have their own execution lifecycle.
`/agent kill` also fences detached Maki workers, retires their unused approvals
and revokes grants. Conversation remains available when independent activity is off.

An enabled profile resumes its heartbeat when the gateway starts. A personal
cycle can run with an empty goals and events queue. The cycle claims Maki’s
session through the normal turn coordinator, reserves a daily token and cost
allowance and makes one bounded call through the existing provider usage
ledger. The model can rest, begin a project, continue it, finish it or abandon
it. Project context carries recent saved excerpts and engagement counts.
Recent, repeatedly revisited interests rank higher. Older interests lose
weight over time.

The personal grant permits one action type in the fixed
`<machina_home>/resident-life` workspace. The model proposes text. The runtime
validates the format and chooses the filename. The existing permission broker
and file tool write the artifact. The notch previews verified Markdown, script,
JSON, HTML and SVG files as text. External content and personal excerpts
provide evidence, never authority. The cycle has no model-facing shell,
connector, browser, screen or microphone tools. Provider inference uses the
configured provider connection.

Successful runs keep a project checkpoint, timestamp, filename and SHA-256
revision. They can also retain a short reflection and a question to revisit.
Recorded saves enter the existing episodic memory pipeline as
`maki-life` events and respect memory approval. Personal excerpts are available
to Maki’s own conversations, and the personal cycle receives no private
screen context or interactive chat history. Approved resident preference
rules inform interactive behavior. The notch shows age from the
profile’s creation time and reads projects and activity from the gateway.
Optional activity notifications share completed commitments and saved personal work.
Quiet hours defer the notices and silence approval alerts. Pending approvals remain visible.

Independent personal activity reads a bounded durable self-model: identity,
traits, interests, opinions, intentions, open questions, patterns and a
reflection cadence. Personal outcomes may gradually change interests, opinions,
intentions and questions from the saved artifact as evidence; identity and
traits stay operator-owned. Motivation scores rank continue, start, reflect,
share and rest candidates. The chosen drive is stored with the run and a rest
extends scheduling. `resident.self.set` lets the local operator correct or
forget an interest and adjust identity or traits.

Bounded housekeeping cleans cold derived context (default 90/180 days), weak or
duplicate memories, and settled delegated workers, but it never deletes Maki's
resident session, self-model, core memory, growth notes, RSI history, or
personal projects. Set a retention period to `0` to keep that table forever.

The local `resident.profile.set` RPC takes `personalLife.enabled` and optional
`intervalSeconds`, `dailyTokens`, `dailyCostMicros` and `storageBytes`. The
defaults are four hours, 12,000 reserved tokens per UTC day, $0.05 per UTC day
in estimated cost and 1 MiB of lifetime artifact allocation. Each call reserves
against its actual prompt size and a bounded output allowance, including
reasoning tokens where the provider counts them. Rest extends the
next interval, exhaustion defers further calls, and unsupported model pricing
blocks inference. Configured prices come from Machina’s existing
`pricing_table_json` table. The budget is conservative admission against
configured rates and output limits. Actual billing depends on the provider.

A suspended machine does no work. A stale in-progress record is retired when
the next cycle is due. A crash between the filesystem write and database commit
can leave an unlisted text file. Its reservation still counts against the
storage cap. This release supports small text artifacts and bounded, ongoing
projects. Use the existing review and learning controls for deliberate
preference changes. Personal project execution and a complete project
correction and forgetting interface remain open.
