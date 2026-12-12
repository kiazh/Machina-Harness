# Machina 2.10.1

Stronger modal backdrop.

## Dimmed background

2.10.0 dimmed the page behind a dialog with the ANSI faint attribute. Apple
Terminal and some other terminals barely render that attribute, so the
background still looked fully lit.

2.10.1 darkens the actual foreground and background colors of the base frame
while a dialog is open:

- Ink is blended toward black; panel fills recede harder than text.
- The effect survives nested ANSI resets and works in truecolor and 256-color
  modes.
- The menu overlay itself stays undimmed and keeps its raised surface.
- Applies to every dialog: MCP, skills, shortcuts, themes, sessions, agents,
  approvals, and forms.

The larger, centered, padded menu geometry from 2.10.0 is unchanged.

## Verification

- UI: **1492 passed, 6 skipped**.
- TypeScript, ESLint, and the architecture ratchet: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.1.tgz`:
    `d6f16b93a924ab3966be73b48f66c2694aa1a7acdc3c09fb8e596b2a9a228355`
  - `machina-setup-source-2.10.1.tar.gz`:
    `c8a85888b221e99156332fedb5b904f35e065c5dc3df1c9d5d705e317d0aa893`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
