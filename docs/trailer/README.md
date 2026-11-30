# Machina trailer

A 45-second, 1920×1080, 30 fps Remotion composition that pairs real product
captures with a small amount of architecture motion. It is **not** a screen
recording: the captures are stills, and the state diagrams are motion graphics.

## Requirements

- Node 18 or newer
- The local captures listed below, already present in `public/captures/`
- The two open-source fonts in `public/fonts/` (Inter and IBM Plex Mono, SIL OFL; see `public/fonts/NOTICE.md`)

## Install and preview

```bash
cd docs/trailer
npm install
npx remotion studio
```

Open the `Trailer` composition in Studio. The `Poster` still and `Loop`
composition are in the same project.

## Render

```bash
cd docs/trailer

# 45-second trailer, H.264 + AAC
npx remotion render Trailer out/machina-trailer.mp4 --crf=21

# 1200×630 poster still
npx remotion still Poster out/trailer-poster.png

# 7-second loop source frames, then the GitHub-safe GIF
npx remotion render Loop out/loop --sequence --image-format=png
bash scripts/render-gif.sh
```

`scripts/render-gif.sh` builds `out/trailer.gif` at 1200×675 from the rendered
Loop frames with a 128-colour palette, no dither, and rectangle diffing. The
checked-in GIF is copied to `docs/assets/readme/trailer.gif`.

## Compositions

| ID | Size | Length | Purpose |
| --- | --- | --- | --- |
| `Trailer` | 1920×1080 | 1350 frames / 45 s | Main trailer |
| `Poster` | 1200×630 | still | README trailer poster |
| `Loop` | 1200×675 | 210 frames / 7 s | Silent title/notch loop for GIF |

## Storyboard and timing

| Time | Act | Content |
| --- | --- | --- |
| 0–5 s | Premise | “The model is the stateless part.” A state line draws into session → turn → context → store. |
| 5–12 s | Surface | Real compact, glance, Now, and Talk captures. “Native notch. Same engine.” “Hold ⌘\`. Speak. Release.” |
| 12–20 s | Continuity | Approvals strip, Work, His world. “Work survives the window.” “Projects, memory, a self-model.” |
| 20–36 s | State | Session → context projection → tool batch/approval → PostgreSQL, then delegation, ledger, team mesh. “PostgreSQL owns the work.” / “The model sees a bounded projection.” |
| 36–45 s | End card | Machina, the install command, and the repository URL. |

Every claim in the trailer is present in the repository README. The Maki act
uses captures from the installed final notch build. The fresh
`captures-final/listening.png` records a stopped dictation (“Couldn’t
dictate”), so it is **not** presented as a listening success; the surface act
uses compact → glance → Now → Talk instead.

The workbench act was removed: the only workbench captures in the repository
are historical light-mode browser-UI/TUI evidence with synthetic fixtures, and
they clashed with the monochrome story. The README still shows them as
labelled historical evidence. No current TUI was faked or substituted, and no wallpaper, Dock, menu bar, or
other macOS setting was changed for any capture. See
`docs/assets/readme/PROVENANCE.md` for the per-asset source list.

## Audio

`public/audio/ambient.m4a` is a synthesized 45-second ambient bed generated
locally with ffmpeg (low sine partials plus filtered pink noise, faded in and
out). It is not a recording and contains no third-party music. Its measured
level is roughly −31 dB mean / −22 dB peak; adjust `volume` in
`src/Trailer.tsx` if a different level is wanted.

Regenerate the bed:

```bash
ffmpeg -y \
  -f lavfi -i "sine=frequency=55:duration=45:sample_rate=48000" \
  -f lavfi -i "sine=frequency=82.5:duration=45:sample_rate=48000" \
  -f lavfi -i "sine=frequency=110:duration=45:sample_rate=48000" \
  -f lavfi -i "anoisesrc=duration=45:color=pink:amplitude=0.03:sample_rate=48000" \
  -filter_complex "[0:a]volume=0.12,tremolo=f=0.1:d=0.5[a0];[1:a]volume=0.06,tremolo=f=0.1:d=0.4[a1];[2:a]volume=0.025[a2];[3:a]lowpass=f=420,volume=0.10[a3];[a0][a1][a2][a3]amix=inputs=4:duration=longest:normalize=0,afade=t=in:st=0:d=4,afade=t=out:st=41:d=4,volume=3.1" \
  -c:a aac -b:a 160k public/audio/ambient.m4a
```

## Assets

- `public/captures/` — real Maki captures from `docs/assets/captures-final/`.
  The widgets are used as captured; tall pages are top-cropped by the
  composition, not edited. Historical harness captures are not used in the
  trailer.
- `public/fonts/` — Inter 400/500/600/700 and IBM Plex Mono 400/500, both SIL
  OFL; see `public/fonts/NOTICE.md`. The system stack is kept as the first
  fallback in the source.
- `public/audio/ambient.m4a` — synthesized locally, no third-party content.
- `out/` — generated renders, not checked in.

## Skills used

- Remotion Agent Skills, installed with `npx remotion skills add`:
  `remotion-best-practices`, `remotion-create`, `remotion-markup`,
  `remotion-render`, `remotion-docs`, `remotion-studio`.
  <https://www.remotion.dev/docs/agents/skills>
- `beautify-github-readme` for the palette, type scale, 1200-unit SVG
  grammar, 900-px acceptance width, motion restraint, and honest provenance:
  <https://github.com/oil-oil/beautify-github-readme>
