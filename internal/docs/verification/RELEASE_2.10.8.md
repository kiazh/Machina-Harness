# Machina 2.10.8

Package auto-update, a cleaner transparent background mode, and theme
adaptation for terminals with no theme background.

## Auto-update for package installs

`npm install -g machina-harness` (and Bun/Homebrew launcher installs) now
update the versioned runtime instead of treating `machina update` as a no-op:

- **`machina update` / `machina upgrade`** checks the published npm `latest`
  release, downloads the launcher package, verifies its registry integrity,
  reads the pinned `source.json`, downloads and SHA-256 verifies the setup
  source, provisions the new versioned runtime, and reports the new version.
- **Interactive launch** checks for a newer release before opening the
  workbench, applies it when available, and continues on the new runtime.
  Checks are skipped for non-TTY/CI runs, explicit commands, and
  `MACHINA_AUTO_UPDATE=0`.
- **`machina --version`** reports the newest ready runtime, so an older npm
  launcher reports the version it switched to.
- Failed downloads, checksum mismatches, and provisioning errors leave the
  previous runtime usable; the partial target directory is removed.
- Source-checkout auto-update (git fast-forward, pins, `--rollback`) is
  unchanged.

## Transparent background (“no background”) polish

Transparent mode now renders clean surfaces instead of rails around every
row:

- Plain bars, rails and lists use a borderless one-cell margin with no
  background SGR; the sidebar is a single divider column with plain content.
- Menus and pickers draw a complete rounded frame (including top/bottom
  rules) with correct inner width and click mapping; narrow hints stay
  padded inside the frame.
- The composer, approval dock, editor pane, file preview pane and the
  workspace divider keep complete frames without double side rules.
- Forms, OAuth progress, output viewer, quick open and explorer account for
  transparent margins and preserve text width.
- The now-playing bar also keeps consistent transparent margins.

## Themes adapted for no background

Every registered skin now re-derives its foreground roles against the
terminal's own default background instead of the skin's nominal canvas:

- The UI queries the terminal default background (OSC 11) when transparency
  is active and follows light/dark scheme reports; unknown terminals fall
  back to `COLORFGBG` or dark.
- Text, muted, dim, semantic accents, and borders are raised toward
  black/white **only as far as needed** to clear contrast floors while
  preserving each theme's hue.
- All 72+ themes pass contrast and hierarchy checks against both dark and
  light terminal backgrounds; opaque mode remains byte-identical.
- Live transparency toggles and theme previews re-resolve the adapted
  palette immediately.

## Verification

- UI: **1511 passed, 6 skipped**; typecheck, ESLint, and architecture
  ratchet clean.
- Python: installer contract **30 passed**, self-model tests **14 passed**,
  Ruff format/check clean.
- Release artifacts rebuilt reproducibly:
  - `machina-harness-2.10.8.tgz`:
    `e2747e8043a0bb1b038adedce5aaa8fba1deaf825816aa41cc8b77e9ff38db6f`
  - `machina-setup-source-2.10.8.tar.gz`:
    `e44352e18bc9f43c621cb65eab0acbde962b3e0e930c8a8d1e5241958fea6811`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions. Future 2.10.8+ installs can use `machina update` or the interactive
launch check to move to newer releases.
