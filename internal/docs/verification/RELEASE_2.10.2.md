# Machina 2.10.2

Modal backdrop fix for the layout-driven frame.

## What was wrong

2.10.1 darkened the base frame by wrapping the shell's `render` method. The
terminal UI uses the layout-node path for the base tree, so that wrapper was
never called: the menu opened, but the page stayed fully lit.

## Fix

The dim now lives in the theme palette itself:

- While a dialog is open, every base theme color resolves toward black (ink
  ~34%, fills ~22%), so the whole layout-driven frame recedes.
- Dialog components render inside `withBackdropUndimmed`, so menus, forms,
  approval cards, and pickers stay at full contrast.
- The scrim is removed when the last dialog closes.
- Works in truecolor and 256-color terminals.

Verified at the screen level: the nav bar moved from RGB `232,228,218` to
`79,78,74`, while the menu rendered unchanged.

## Verification

- UI: **1493 passed, 6 skipped**.
- TypeScript, ESLint, and the architecture ratchet: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.2.tgz`:
    `dac43c38796d933da691796dc89e6838ef78b918eeece952ab7c1a5902b04de5`
  - `machina-setup-source-2.10.2.tar.gz`:
    `4c2b1e5f6f05ff80534c87248560d914e04c6d8b76f1dae69cd954b895ee7633`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
