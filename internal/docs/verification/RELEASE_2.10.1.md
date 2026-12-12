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
    `d44fa572372acafd003fb1cd2fd08764502828703252f79b96e947eed33adfa3`
  - `machina-setup-source-2.10.1.tar.gz`:
    `81feafa07a5d03d9a948b8d122de4267b690ebc423564fc62c48240ef900f727`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
