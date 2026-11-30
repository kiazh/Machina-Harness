# Live hotel depth and terminal-first evidence — 2026-11-30

This is the post-fix live check for the operator's complaint that Maki stopped
at the first search result and asked the operator whether to continue.

## Result

The resident coordinator queued worker `3d7dde40-71a8-4e1a-8741-c7d1b6b72559`
for a concrete Tokyo stay:

> Find the five cheapest real hotels in Tokyo for 2026-12-12 to 2026-12-14,
> 2 adults, 1 room. Use live booking pages, not search snippets or AI
> overviews. Open each property and report its name, room type, total price
> with taxes and fees, cancellation policy, and URL. Exclude hostels, dorm
> beds, and capsule hotels. Use the fastest reliable route (terminal/curl for
> static/API, web_browse/desktop for JavaScript).

The worker completed in **351 seconds** and returned five named hotels with
live property-page totals, cancellation terms, and URLs:

| # | Hotel | Room | Total, 2 nights (incl. taxes/fees) | Cancellation | Source |
| --- | --- | --- | --- | --- | --- |
| 1 | Vail sta Takenotsuka | Double, private bath/kitchenette | US$155 | Non-refundable on this rate; flexible rate shown | `booking.com/hotel/jp/vuerusta-zhu-nozhong.html` |
| 2 | japan house itabashi | Standard Twin, private bath/kitchen | US$160 (US$126 + US$34) | Non-refundable; free cancellation before 2026-12-07 on the higher rate | `booking.com/hotel/jp/japan-house-itabashi.html` |
| 3 | Hotel Sting | Standard King, 38 m² | US$165 | Free cancellation before 2026-12-11; pay at property | `booking.com/hotel/jp/sting.html` |
| 4 | Sleep Inn Gotanda | Double, private bath | US$166 | Non-refundable, pay online | `booking.com/hotel/jp/sleep-inn-gotanda.html` |
| 5 | Exquisite business hotel Bella | Double with private bathroom, 15 m² | US$198 | Non-refundable | `booking.com/hotel/jp/bella-toshima-city1.html` |

The worker explicitly excluded cheaper dormitory/capsule listings (11Capsules-E
JOY INN, Otemachi Kamon Hotel) and entire apartments, and reported blocked
pages (Booking.com `curl` HTTP 202 bot challenge, Expedia/Hotels.com HTTP 429,
Agoda/Trip.com client-rendered shells, Rakuten/Jalan failures) instead of
fabricating data.

## Route

- `curl` against Booking.com returned HTTP 202 bot challenge; the worker
  escalated to a bounded **headless Chromium/Playwright** step in the terminal.
- It read the Booking.com search sorted by price with the hotels-only filter,
  then opened each property page with the exact date/occupancy parameters.
- No desktop automation, no MCP, no browser UI, no sign-in, no CAPTCHA
  solving. This is the terminal-first route doing the work when the static
  fetch could not.

## Continuation gate

The result had five distinct source URLs and live totals, so the gate accepted
it without a continuation. The earlier shallow run (hostels, one URL) is the
case the new gate sends back: it names “fewer than two distinct source URLs”
and “no source URL backs the price” as the evidence gap.

## Booking boundary

No booking or payment was submitted. The worker only read public booking
pages. A separate wording check confirmed Maki now asks one short question to
lift a standing “don’t book” instruction, then says she will prepare the exact
booking and stop before payment.

## Caveats

- Some displayed totals were member/limited-time rates; each table row is the
  lowest publicly displayed 2-adult private-room total at read time.
- Tokyo accommodation tax may be collected at the property and may not be
  included in every displayed total.
- Prices and availability are live and can change.
