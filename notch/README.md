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
The notch authenticates `/rpc` with that token. It authorizes resident
methods and the resident session’s history and approval views.

The notch is an accessory app (`LSUIElement`): it has no Dock icon, lives in
the menu bar, and launches at login when enabled from its menu.

## Surface

- Collapsed: circular mascot over the notch, approval badge.
- Expanded: chat, waiting approvals, resident mode/memory count, mute/pause.
- Mascot states: idle, blink, thinking, processing, surprised, happy, waiting,
  sleeping. Vector-drawn with a silver radial face, inner rim, specular
  highlight, and a soft shadow.
- Audio includes sound cues and on-device dictation. Maki replies in text.
- Accessibility: reduced motion disables the blink/orbit animation.

## Current capabilities

- Live status and approval queue via `resident.*` over loopback.
- Chat: sends `resident.prompt` and polls `session.history` for the reply.
- Long replies begin with a preview. Open the full reply to see formatted
  headings, lists, emphasis and code.
- Click the desktop companion for a small conversation bubble. It shares
  the notch draft and conversation, and can send typed or dictated messages.
  Hold Command–Backtick in any app and release it to send. Maki can show the
  desktop bubble without taking keyboard focus.
  The menu bar’s Desktop companion setting turns it off. With Reduce Motion
  enabled, Maki stays at its perch.
- Push-to-talk: hold Command–Backtick, then release
  to submit the on-device transcript. The microphone button also offers a
  Start and Stop path.
- An approved native sequence can open an app, click, type, scroll, and use
  shortcuts. It can read the target window afterward to verify visible results.
- Screen look captures one display on demand and opens Talk for the response.
  Review target prepares a press on the previous app’s focused button or
  checkbox. The notch names the target, asks for confirmation, and checks the
  focus again before performing the press.
- The notch reports the frontmost app name and identifier when they change.
  Screen pixels are captured on an explicit request.
  Screen Recording and Accessibility have separate permission controls in
  notch settings. Each Allow button requests permission through macOS.
  If the app is missing from the system list, Show Machina Notch in Finder
  locates the running app bundle so it can be added.
- Approval buttons resolve as the user. Grant-scoped proxy resolution is
  available to the resident through the `resident_proxy_resolve` tool.
- The notch starts the managed Machina service when the health check fails.
  Startup output goes to `~/.machina/run/service.log`. macOS Unified Logging
  records notch RPC timing and failure phases under `com.machina.notch`.

## Not yet wired

- Browser workflows that need independent authenticated session management or file uploads.
- Whisper/Parakeet model option for dictation (Apple on-device Speech is the
  current engine).
- Composio and Apple Mail/Calendar connectors.
- Batch dashboard and RSI review surfaces.
- Notarization of release builds.

## Permissions

Accessibility enables window details, selected text, and confirmed control
presses. Screen & System Audio Recording enables screenshots. Microphone
and Speech Recognition enable dictation. macOS manages these permissions
in System Settings.
