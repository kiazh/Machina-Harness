# Machina 2.6.2

Patch release for Windows installs and the new installer experience.

## Highlights

- The Spotlight installer and uninstall flow are now on `main`:
  animated setup, provider choice, layout preview, and the reviewed
  `everything | choose | cancel` uninstall path.
- New workspaces continue to open **chat-only**; opening a file reveals the
  split editor.

## Windows fixes

- npm and Bun extract the release archive without a `.git` directory.
  `install.ps1` no longer runs unguarded `git rev-parse HEAD` under
  `$ErrorActionPreference = "Stop"`, which aborted the install on Windows.
- Dependency installation now tolerates normal `uv`/`pip` progress written to
  stderr. Exit codes are still checked explicitly, so real failures remain
  fatal.
- Verified end-to-end on `windows-latest`:
  - `install.ps1` direct install
  - npm global install
  - npm launcher first-run source download
  - Windows runtime provisioning
  - installed `machina.exe --version`
  - `machina uninstall --help`

## Install

```bash
npm install -g machina-harness
machina
```

The npm package has no lifecycle script; the first `machina` launch runs
guided Setup. Homebrew, Bun, the release tarball, and the PowerShell installer
behave the same way.

## Upgrade

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions. Replace the launcher with 2.6.2 and run `machina`.
