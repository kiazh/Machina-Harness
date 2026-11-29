# Maki, the resident companion

Status: **resident foundation and opt-in personal activity implemented.**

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
Recognition uses Apple’s on-device Speech framework. Maki replies in text.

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
| Native notch app | `notch/` |
| TUI command | `ui/src/features/agent.ts` (`/agent`) |
| Autonomous heartbeat | `machina/resident/daemon.py` |
| Notch voice input | `notch/Sources/MachinaNotch/VoiceInput.swift` |
| Schema | `machina/db/resident_schema.sql` |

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
