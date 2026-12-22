# Machina 2.10.18

Complete `/maki/` PWA redesign: a dark editorial companion built around
conversation, presence, exact approvals, and the ledger.

## What changed

- **New Maki PWA** (`machina/api/pwa/`): replaced the old cream card shell with
  a mobile-first dark pine-black interface, self-hosted Bricolage Grotesque
  variable typography, acid-lime signal accent, redrawn orbit mark and maskable
  icons, and a responsive layout with a desktop side rail and mobile bottom
  dock. Four tabs: Now, Approvals, Journal, Settings. Pairing auto-formats the
  one-time code and hides the pairing panel once paired.
- **Live presence field**: a canvas dot-matrix reacts to pointer movement and
  resident state (pairing reveal, available, working, listening, resting) and
  freezes under `prefers-reduced-motion` or the in-app Reduce motion switch.
- **Conversation**: Now loads the real Maki transcript from
  `GET /api/v1/mobile/sessions/{id}/history`, renders safe rich text
  (paragraphs, lists, bold, inline code, fenced code), echoes prompts while the
  turn runs, and polls adaptively. Device keys without `chat` scope see an
  honest fallback while still able to prompt Maki.
- **Approvals, outbound sends, ledger**: exact review cards, allow-once/deny,
  explicit confirm-then-send for approved outbound messages (approval never
  sends; unknown outcomes never retry), redacted receipt ledger, and session
  activity.
- **Settings**: voice/privacy switches (push-to-talk, reduced motion, privacy
  indicator, local reply speech), notifications/push registration, and unpair.
- **Assets and docs**: bundled Bricolage Grotesque Latin variable WOFF2 with
  OFL text and notice; manifest, service worker cache (`maki-shell-v3`), README,
  REMOTE_MOBILE, RESIDENT, TECHNICAL docs updated. Backend API contracts are
  unchanged.

## Verification

- CI run on the release commit: full `lint-and-test`, `verification`, `ui`,
  `docker`, `native-notch`, and Windows/macOS cross-platform jobs.
- Local regression on the release commit: full Python suite 2728 passed (412
  skipped); UI 1581 passed (7 skipped); disposable-PostgreSQL PWA/outbound tests
  passed; verification gate passed (Lean, conformance, Context OS evals, UI, Swift).
- Browser verification with Playwright at 320, 390, and 1440 widths: pairing,
  populated Now/Approvals/Journal/Settings, prompt send, approval resolution,
  outbound confirm/send, reduced-motion persistence, keyboard tab navigation,
  unpair, no overflow, no console errors or CSP violations.
- Release artifacts rebuilt reproducibly from the tagged commit:
  - `machina-harness-2.10.18.tgz`: `068e2b397b4aa5943b2df1bf1eb7b8554ff901561aa67f1f4596e903c6f4cc55`
  - `machina-setup-source-2.10.18.tar.gz`: `3016208c4bf43de5156aebe600e2446a5564f973eb342fbbb593808c11ff4d2d`

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

Existing installs pick up 2.10.18 through launch-time auto-update (or
`machina update`) once npm `latest` points at it. Set `MACHINA_AUTO_UPDATE=0`
to disable launch-time checks.
