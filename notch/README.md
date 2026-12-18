# Machina Notch — Maki (macOS)

The notch is a native SwiftUI/AppKit client for the resident Machina session.
It is a satellite, not a second brain: the Python gateway owns turns, memory,
tools, approvals, and authority.

## Setup

On macOS 14 or later, `machina setup` installs Maki in your Applications
folder and verifies its connection to the local gateway. If Apple developer
tools are missing, Setup opens Apple's installation dialog and continues
after you approve it. Accessibility, Screen Recording, microphone and speech
access remain in macOS System Settings.

On a headless installation, use Setup's `--without-desktop` option.

## Development

```bash
machina serve --port 8000     # the gateway the notch talks to
./notch/bundle.sh             # builds build/MachinaNotch.app
open notch/build/MachinaNotch.app
```

The bundle script verifies the new app before replacing an existing build. It
always signs with a stable certificate, never ad hoc. `signing.sh` reuses the
sole eligible Developer ID Application or Apple Development identity when one
exists; otherwise it creates `Machina Notch Local Signing` under
`~/.machina/signing/` (key and keychain password are mode 0600, outside the
repo) and adds that keychain to the user's keychain search list. Creating the
identity needs no user interaction. The dedicated keychain may lock after
sleep; `signing.sh` unlocks it with the stored password before every lookup
and again immediately before `codesign`, so no Keychain dialog appears and the
login password is never requested.

A release process can select a specific identity with
`MACHINA_NOTCH_SIGN_IDENTITY`. Every build signed with the same certificate
keeps the same certificate-based designated requirement, so macOS keeps the
permissions the user granted. The script refuses to install a bundle whose
requirement still contains a `cdhash`.

Setup installs only `~/Applications/MachinaNotch.app`, launches it through
LaunchServices (`open`), and retires an old `notch/build/MachinaNotch.app` so
there is only one launchable path TCC can attribute permissions to.

`machina init` and the API lifespan create `~/.machina/notch.token` (0600).
The notch authenticates `/rpc` with that token. It authorizes resident
methods and the resident session’s history and approval views.

The notch is an accessory app (`LSUIElement`) and allows only one running
instance. Launching another copy hands focus to the existing one so there is
one compact shell, one approvals surface and one floating companion.

## Surface

- Collapsed: a 320 pt black shell flush with the top edge. Maki’s face and a
  live status dot sit on the left wing of the camera housing; the waveform and
  chevron sit on the right. Content shrinks or drops the label instead of
  sliding under the cutout.
- Expanded: a 520 pt surface for Now and Talk, and 650 pt for His world, Work,
  Settings and detail pages. The shell opens below the camera housing.
- Navigation: Now, Talk, His world and Work. Deep pages use a springy forward
  transition; Back and Escape reverse it and reset the scroll position.
- Settings → Permissions & approvals: live macOS status for Accessibility,
  Screen Recording, Microphone and Speech Recognition, the real prompt or the
  exact Privacy & Security pane, a Privacy & Security fallback and “Show app in
  Finder”. The same page lists pending external-send approvals and standing
  resident grants with scope, expiry and revoke.
- Ordinary task work runs under full authority. Only irreversible external
  sends (email, message or form submission) pause for a final confirmation.
- Motion is deliberate: pointer-aware eyes, blink, breathing, tilt and mood
  squish, hover lift, press squish, badge pops and springy page changes. Reduce
  Motion disables ambient loops and uses instant or short transitions. The
  always-visible compact face stays low-power (occasional blink) so idle CPU
  stays near zero.
- Audio includes quiet synthesized cues and on-device dictation. Maki replies
  in text.

## Current capabilities

- Live status and approval queue via `resident.*` over loopback.
- Chat: sends `resident.prompt` and polls `session.history` for the reply.
- Long replies begin with a preview. Open the full reply to see formatted
  headings, lists, emphasis and code.
- Click the desktop companion for a small conversation bubble. It shares the
  notch draft and conversation and can send typed or dictated messages. Hold
  Command–Backtick in any app and release it to send.
- Push-to-talk: hold Command–Backtick, then release to submit the on-device
  transcript. The microphone button also offers a Start and Stop path.
- An approved native sequence can open an app, click, type, scroll, and use
  shortcuts. It can read the target window afterward to verify visible results.
- Screen look captures one display on demand and opens Talk for the response.
  Review target prepares a press on the previous app’s focused button or
  checkbox. The notch names the target, asks for confirmation, and checks the
  focus again before performing the press.
- The notch reports the frontmost app name and identifier when they change.
  Screen pixels are captured only for an explicit request.
- Approval buttons resolve as the user. Grant-scoped proxy resolution is
  available to the resident through the `resident_proxy_resolve` tool.
- The notch starts the managed Machina service when the health check fails.
  Startup output goes to `~/.machina/run/service.log`. macOS Unified Logging
  records notch RPC timing and failure phases under `com.machina.notch`.

## Not yet wired

- Browser workflows that need independent authenticated session management or
  file uploads.
- Whisper/Parakeet model options for dictation (Apple on-device Speech is the
  current engine).
- Composio and Apple Mail/Calendar connectors.
- Notarization of release builds.

## Permissions

Accessibility enables window details, selected text, and confirmed control
presses. Screen & System Audio Recording enables screenshots. Microphone and
Speech Recognition enable dictation. macOS manages these permissions in System
Settings, and the notch reads their real status on the Permissions & approvals
page rather than keeping a local mirror.
