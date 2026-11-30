# Backend/agency debug pass — 2026-11-30

Scope: paid OpenCode Go `deepseek-v4.1-flash` route only. No real message,
form, payment, or booking was sent. `notch/` was not edited.

## Failures found and fixed

1. **No-MCP browser dead end.** A resident hotel worker loaded
   `web_search`/`web_extract`/`browser_verify`/`mcp_list`, found Booking.com
   rendered rates client-side, saw `browser_verify` reject the public URL, and
   stopped with "no browser tool" although OpenCLI, desktop control, and
   terminal authority were offered. The static-fetch hint and worker prompt
   only named MCP.
   - Added `web_browse`: one public JavaScript-rendered page in a fresh,
     cookie-free headless browser; read-only (no clicks, typing, sign-in,
     form submit, download, or profile reuse); public-address validation plus
     a request guard; bounded text and timeout.
   - Added `web_browse`/`opencli`/`resident_desktop_run`/terminal to the
     static-fetch notice, researcher prompt, subagent prompt, resident worker
     prompt, and `browser_verify` error.
   - Added a "one search-results page first" strategy to the resident worker
     prompt.
2. **OpenCLI status lied when installed.** `opencli_status()` returned the
   "not installed" setup block even with `opencli 2.0.3` present. It now
   returns install copy only when the binary is missing.
3. **Message recipient was path-canonicalized.** An `apple_mail_send` target
   `operator@example.test` became `<workspace>/operator@example.test`, so the
   approval target no longer matched the recipient shown for review. Email
   identities are preserved; a denied card cannot be claimed.
4. **Resident goal lost its worker after ephemeral cleanup.** The new
   ephemeral-worker delete path hit the `resident_goals.heartbeat_worker_id`
   FK (`ON DELETE SET NULL`), so `list_goals()` showed no worker. The FK was
   dropped (the id is an audit reference; `agent_messages` is the durable
   record), and resume now detects a missing saved session explicitly.
5. **Generated RPC contract drift.** Gateway methods added by the concurrent
   checkpoint were not exported; `packages/contracts/src/rpc-methods.*` were
   regenerated.
6. **Provider stream stalled for five minutes.** A DeepSeek stream emitted no
   event, then `ReadTimeout` after 300 s. OpenCode Go now has a 120 s body-read
   budget and one fresh-socket retry for a read timeout **before first output**;
   after output, timeouts still fail closed.
7. **`web_browse` timeout lost readable pages.** A 60 s navigation timeout now
   returns whatever body text exists and marks `timed_out: true`; an empty body
   reports the timeout instead of throwing away a clearly blocked page.

## Live hotel research evidence (2026-11-30, ~17:45Z)

Dates: check-in 2026-12-12, check-out 2026-12-14, 2 nights, 2 adults, 1 room,
USD. All figures are live page quotes, taxes shown by the source; prices can
change.

| Hotel | Source (live URL) | Room / rate | 2-night total incl. taxes | Cancellation |
| --- | --- | --- | --- | --- |
| Harbor Court Hotel, 165 Steuart St (350 m) | `https://reservations.harborcourthotel.com/?adult=2&adults=2&arrive=2026-12-12&chain=5173&child=0&currency=USD&depart=2026-12-14&hotel=65857&level=hotel&locale=en-US&productcurrency=USD&rooms=1` | Deluxe One King, Best Flexible Rate | **$666.18** ($484.00 room + $182.18 taxes/fees) | Modify/cancel at least 24 h before arrival, 3:00 pm local, to avoid a one-night charge |
| Harbor Court Hotel (OTA comparison) | `https://www.booking.com/hotel/us/harbor-court.html?checkin=2026-12-12&checkout=2026-12-14&group_adults=2&no_rooms=1&selected_currency=USD` | Deluxe Queen, Black Friday Deal, breakfast included | **$433** ($368 + $65 taxes) | Free cancellation before 2026-12-11; no prepayment |
| Hotel Griffon, 155 Steuart St (300 m) | `https://www.booking.com/hotel/us/griffon-san-francisco.html?checkin=2026-12-12&checkout=2026-12-14&group_adults=2&no_rooms=1&selected_currency=USD` | Standard Queen | **$533** ($454 + $79 taxes) | Free cancellation before 2026-12-09; pay at property; breakfast optional $15 |
| 1 Hotel San Francisco, 8 Mission St (200 m) | `https://www.booking.com/hotel/us/1hotelsanfrancisco.html?checkin=2026-12-12&checkout=2026-12-14&group_adults=2&no_rooms=1&selected_currency=USD` | Alcove King | **$1,146** ($974 + $172 taxes) | Cancel without fees within 24 h of booking; pay property before arrival |
| 1 Hotel San Francisco (flexible rate) | same | Alcove King, flexible | **$1,368** ($1,162 + $206 taxes) | Free cancellation before 2026-12-09 |

Most flexible for a stay-date decision: Harbor Court's direct flexible rate
(24 h before arrival) or the Booking.com Harbor Court rate (free cancellation
before 2026-12-11). 1 Hotel's cheaper rate only allows a 24-hour
post-booking cancellation window, not a stay-date window.

The resident worker independently reached the Harbor Court cart quote
($484.00 + $182.18 = $666.18) through `web_browse`/CDP and did not submit the
booking form. It was cancelled after exceeding the time budget while checking
more hotels.

## Speed: "open Chrome and search YouTube"

Live resident prompt, target known, paid DeepSeek route:

- submit → coordinator queued worker: **6.14 s**
- submit → desktop action queued (`resident.desktop.queued`): **5.69 s**
- submit → notch claimed the action: **8.87 s**
- submit → desktop sequence finished (`resident.desktop.finished`): **11.02 s**
- worker final report: 18.18 s

Breakdown: coordinator LLM ~3.6 s, worker LLM ~2.1 s, notch status-poll wait
~3.2 s (the notch refreshes `/rpc` status every 5 s), desktop execution ~2.1 s.
The desktop action itself is 5.35 s. The 10-second target is missed by ~1 s on
the old notch build; the dominant fixed cost is the 5 s status poll, which is
UI-owned. The action was real: Chrome navigated to
`https://www.youtube.com/results?search_query=lofi+hip+hop` and the receipt
showed that URL in the address bar. The desktop `read` still returns only
Chrome chrome/tab-strip text, not the YouTube results body; that is a notch
AX-read limitation, not a machina gateway failure.

## Messaging approval path

- `apple_mail_send` under a live full grant still produced a pending card; the
  card's `target` was `operator@example.test` and its display carried the exact
  subject and body. Denial left the card denied and unclaimable.
- `opencli` `browser click` (send capability) produced a pending card with
  `site=browser`, `command=click`, `args=["button#send"]`,
  `session=qa-send-review`. It was denied on the live gateway; no click ran and
  the denied card could not be resumed (`409 approval.unavailable`).
- Connector receipt tests prove an uncertain send is recorded once and a
  replay returns the same receipt without a second call
  (`tests/test_connector_action_receipts.py`).

## Restart / reconnect

- Graceful gateway restart preserved session history and the follow-up turn
  returned `RECONNECTED`; no duplicate assistant message.
- A hard `kill -9` mid-turn leaves the turn claim until its 360 s lease
  expires; after the lease, a follow-up turn proceeds and the old read-only
  tool call is not replayed as an external effect. This is the documented
  crash-expiry path; a shorter lease or process-incarnation reaper would make
  recovery faster.
- The isolated gateway restarted six times during this pass; PostgreSQL
  reconnected and `/health` returned `ok` each time.

## Tests

- Full local suite with disposable PostgreSQL:
  **1580 passed, 9 skipped in 228.22 s**.
- Focused capability/agency suites: 65 passed, 14 skipped.
- Approval/message/connector suites: 27 passed.
- Provider transport retry: 28 passed.
- `tools/contracts/export_contracts.py --check` equivalent: green after
  regeneration.

## Blocked / not verified

- Notch AX `read` does not expose Chrome page-body text (UI-owned; a new notch
  build appeared at 12:31 but the running process was still the 11:29 build
  during this pass).
- The notch status poll is 5 s; the sub-10-second target needs a faster/pushed
  desktop claim from the UI build.
- OpenCLI's Browser Bridge extension is installed in name only: `opencli
  doctor` reports `extensionConnected: false`. The OpenCLI fallback therefore
  fails at execution; `web_browse` and the desktop path remain.
- No real messaging connector account was used; the messaging tests are
  draft/denial-only by design.
