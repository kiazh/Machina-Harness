# Machina 2.10.3

Lighter modal scrim.

## What changed

2.10.2 made the background recede correctly, but the blend was too heavy:
ink dropped to 34% brightness and fills to 22%, which read as a near-blackout.

2.10.3 keeps the same palette-level mechanism and raises the floor:

- ink at ~58% brightness
- fills at ~50% brightness
- menus and forms still render with the undimmed palette
- the last dialog close restores full brightness

The background now recedes without becoming unreadable. This is still a
terminal contrast scrim, not a pixel blur.

## Verification

- UI: **1493 passed, 6 skipped**.
- TypeScript, ESLint, and the architecture ratchet: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.3.tgz`:
    `2313e8ff6b4d79963f60883406071b5bd97517587f387e35d6121e6567b2e384`
  - `machina-setup-source-2.10.3.tar.gz`:
    `39a0335fd00b27bab774ab8f49a447cdbdab45a3d46821042aee994e71d919f0`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
