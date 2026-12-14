# Machina 2.10.7

Theme polish across every skin.

## Readability and depth

The shared palette pipeline now gives every theme more headroom instead of
sitting just above WCAG AA:

- semantic role contrast floor raised from 4.5:1 to **5.0:1**
- primary text floor raised to **7.2:1**
- dim/helper text raised to at least **5.0:1**, with muted kept clearly above it
- borders strengthened (26% mix instead of 20%) for crisper panel edges
- raised surfaces deepened (13% mix instead of 10%), tool surfaces kept
  distinct from raised cards, and prompt surfaces slightly stronger
- success/error tool tints strengthened for clearer outcome bands

This applies to all 72 registered skins while preserving each theme's hue.

## Per-theme fixes

- **Descriptions:** expanded the terse legacy labels into the same
  palette/description style as the newer skins (Tokyonight, Catppuccin,
  Dracula, Gruvbox, Rosé Pine, Nord, Everforest, Matrix, Codex, Cobalt2, Ayu,
  Night Owl, One Dark, Flexoki, Monokai, GitHub, Solarized, Kanagawa,
  Palenight, OpenCode, Light, and the fallback default).
- **Accent separation:** sharpened pairs that were too close:
  - `paper` secondary → plum
  - `graphite` secondary → dusty rose
  - `codex` secondary → mauve (with matching secondary-soft fill)
  - `opencode` secondary → peach
  - `inkwell` secondary → rose
  - `kanagawa` secondary → autumn coral
- **Moonstone** keeps its custom surface/border override and its stronger
  helper-text contrast.

## Verification

- UI: **1494 passed, 6 skipped**.
- TypeScript, ESLint, architecture ratchet, and theme contrast tests: clean.
- Release artifacts rebuilt twice with identical SHA-256 values:
  - `machina-harness-2.10.7.tgz`:
    `6fead05904a872377e92f1f857275eaa906d7583f98f6101014cc64fc62e4df5`
  - `machina-setup-source-2.10.7.tar.gz`:
    `afcd076a876e452b1da64e5e30f2c563eba5620cac378b8314296d2d29e9af14`

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
