# Machina Notch — Maki (macOS)

The notch is a native SwiftUI/AppKit client for the resident Machina session.
It is a satellite, not a second brain: the Python gateway owns turns, memory,
tools, approvals, and authority.

## Setup

On macOS 14 or later, `machina setup` installs Maki in your Applications
folder and verifies its connection to the local gateway. If Apple developer
tools are missing, Setup opens Apple's installation dialog and continues
after you approve it. Screen Recording, Accessibility, microphone and speech
access remain in macOS System Settings.

On a headless installation, use Setup's `--without-desktop` option.

## Development

```bash
machina serve --port 8000     # the gateway the notch talks to
./notch/bundle.sh             # builds build/MachinaNotch.app
open notch/build/MachinaNotch.app
```

The bundle script verifies the new app before replacing an existing build. It
uses the sole eligible Developer ID Application or Apple Development identity
in the keychain when available. A release process can select a specific
identity with `MACHINA_NOTCH_SIGN_IDENTITY`. Builds signed with the same
designated requirement can retain macOS permissions across updates. Ad hoc
builds can require fresh consent when their signature changes.


`machina init` and the API lifespan create `~/.machina/notch.token` (0600).
The notch authenticates `/rpc` with that token; the token enables
`resident.*` only and never host credentials or harness execution.

The notch is an accessory app (`LSUIElement`): it has no Dock icon, lives in
the menu bar, and launches at login when enabled from its menu.

## Surface

- Collapsed: circular mascot over the notch, approval badge.
- Expanded: chat, waiting approvals, resident mode/memory count, mute/pause.
- Mascot states: idle, blink, thinking, processing, surprised, happy, waiting,
  sleeping. Vector-drawn with a silver radial face, inner rim, specular
  highlight, and a soft shadow.
- Sounds: synthesized chirp, happy trill, alert, boop, sleep/wake. No voice,
  no microphone, no wake word.
- Accessibility: reduced motion disables the blink/orbit animation.

## Current capabilities

- An approved native sequence can open an app, click, type, scroll, use
  shortcuts, and read the target window afterward to verify visible results.

- Live status and approval queue via `resident.*` over loopback.
- Chat: sends `resident.prompt` and polls `session.history` for the reply.
- Push-to-talk: hold the microphone button, speak, release; on-device Apple
  Speech transcribes into the composer and sends the turn. Handy-inspired
  interaction; no wake word and no continuous microphone.
- Frontmost app/window/selection context is sent every 10s when
  Accessibility permission is granted (`resident.context`).
- Approval buttons resolve as the user. Grant-scoped proxy resolution is
  available to the resident through the `resident_proxy_resolve` tool.
- Manual gateway start: the app tries `machina serve` when the health check
  fails.

## Not yet wired

- Accessibility-driven control (click/type) and Playwright browser tasks.
- Whisper/Parakeet model option for dictation (Apple on-device Speech is the
  current engine).
- Composio and Apple Mail/Calendar connectors.
- Batch dashboard and RSI review surfaces.
- Notarization of release builds.

## Permissions

The notch records changes in the frontmost app’s name and identifier. Screen
pixels are captured on an explicit request and require Screen Recording. Native
input uses Accessibility. Manage both permissions in System Settings.
