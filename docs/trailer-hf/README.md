# Machina promotion

One HyperFrames project, four deliverables:

| Composition | Size | Length | File |
| --- | --- | --- | --- |
| `main` (`index.html`) | 1920×1080 | 60 s | `out/machina-60.mp4` |
| `vertical` (`compositions/vertical.html`) | 1080×1920 | 42 s | `out/machina-vertical.mp4` |
| `poster` (`compositions/poster.html`) | 1200×720 | still | `out/poster-frames/frame_000001.png` |
| `gif` (`compositions/gif.html`) | 1200×900 | 7 s | `out/trailer-loop.mp4` → `out/trailer.gif` |

The final copies live in `docs/assets/readme/`:
`machina-trailer.mp4`, `machina-vertical.mp4`, `trailer-poster.png`,
`trailer.gif`.

## Render

```bash
cd docs/trailer-hf

# 60 s 1920×1080
npx hyperframes render --quality delivery --workers=2 -o out/machina-60.mp4

# 42 s 1080×1920
npx hyperframes render -c compositions/vertical.html --quality delivery --workers=2 -o out/machina-vertical.mp4

# 1200×720 poster (30 PNG frames; frame 1 is the still)
npx hyperframes render -c compositions/poster.html --format png-sequence --workers=1 -o out/poster-frames

# 7 s loop source, then the README GIF
npx hyperframes render -c compositions/gif.html --quality delivery --workers=1 -o out/trailer-loop.mp4
ffmpeg -y -i out/trailer-loop.mp4 \
  -vf "scale=1200:675:flags=lanczos,palettegen=max_colors=192:stats_mode=diff" /tmp/gif-pal.png
ffmpeg -y -i out/trailer-loop.mp4 -i /tmp/gif-pal.png \
  -lavfi "scale=1200:675:flags=lanczos [x]; [x][1:v] paletteuse=dither=none:diff_mode=rectangle" \
  -loop 0 out/trailer.gif
```

Checks:

```bash
npx hyperframes check --json     # main composition
npx hyperframes snapshot --at 2.5,7,11,15,19,23,26,30,34,40,45,50,55
```

## Storyboard

| Time | Act | Content |
| --- | --- | --- |
| 0–5 s | Hook | “Agent tools are usually a chat window.” / “This is a workbench.” |
| 5–18 s | Real TUI | Full uncropped 1600×960 workbench and 29-shortcut overlay. “Editor. LSP. Problems. Sessions.” / “One engine.” |
| 18–28 s | Agent surface | Real awake Maki Now, Talk, Work. “The agent is part of the workbench.” / “Same engine. Native notch.” |
| 28–38 s | Capability proof | The five live Tokyo hotel results, totals, and Booking.com paths from `docs/qa/evidence-2026-11-30/hotel-depth-live.md`. “It actually does the work.” |
| 38–48 s | Durable state | Session → context projection → model/tools/approval → PostgreSQL; memory/RSI and delegation/ledger. “PostgreSQL owns the work. The model sees a bounded projection.” |
| 48–60 s | End card | Machina, self-hosted, install command, repo URL. |

The vertical is the same story at 42 s with legible TUI close-ups (tabs/
session, a few editor lines, status), a typographic card for the real key map,
larger captions, and the same real evidence. It is not a cropped version of
the landscape film.

## Real evidence

- **TUI:** `docs/assets/tui/tui-editor.png` and `tui-shortcuts.png` from the
  local build on 2026-11-30, plus the archived terminal review card for the
  README board. The terminal window chrome is cropped out.
- **Maki:** awake Now with the Pinegrove Spotify cover and Google Calendar
  connect card (`docs/qa/evidence-2026-11-30/awake-now.png`), awake compact,
  Talk, Work, approvals, project.
- **Tokyo hotels:** five named properties, live two-night totals, and five
  Booking.com property URLs, one worker turn, 351 seconds, read 2026-11-30.
  The film shows the real names, room types, totals, and source paths; the
  footnote says prices are live and may change. No booking was submitted.
- **Architecture:** generated motion graphics. The model/tool/approval/state
  diagram is a diagram, not a screenshot.

## Outputs

| File | Bytes | Probe |
| --- | ---: | --- |
| `docs/assets/readme/machina-trailer.mp4` | 4,803,803 | H.264/AAC, 1920×1080, 30 fps, 60.000 s, 1800 frames, yuv420p |
| `docs/assets/readme/machina-vertical.mp4` | 3,536,262 | H.264/AAC, 1080×1920, 30 fps, 42.000 s, 1260 frames, yuv420p |
| `docs/assets/readme/trailer-poster.png` | 362,734 | 1200×720 |
| `docs/assets/readme/trailer.gif` | 3,457,871 | 1200×900, 30 fps, 7.000 s, 210 frames |

## Assets and fonts

- `assets/tui-*.png` — cropped real TUI stills. The vertical uses
  `tui-vertical-tabs.png`, `tui-vertical-code.png`, and
  `tui-vertical-status.png` for the legible close-ups.
- `assets/awake-now.png`, `assets/awake-compact.png` — awake/live Maki.
- `assets/maki-talk-conversation.png`, `maki-work-crop.png` — real notch
  captures used in the agent surface (conversation crop excludes the header
  and chat avatar column).
- `assets/ambient.m4a` — synthesized 60 s ambient bed, no third-party music.
- HyperFrames bundled Inter / IBM Plex Mono; no remote font files.

No wallpaper, Dock, menu bar, or other macOS setting was changed for any
capture. No voiceover was added (no ElevenLabs key); the film is
caption-driven with a quiet generated bed.

## Skills / guidance

- HyperFrames (`npx hyperframes`, 0.10.2) for the full HTML/GSAP composition
  and render.
- `promo-video-skill` for the Demo First / Problem Stack narrative, 2–4 s
  scenes, captions, and end card.
- `emilkowalski/skills` for ease-out entries, short travel, one lead element,
  no bounce/glow, and performance-minded motion.
- The visual system follows the repository's README direction: black, warm
  white, hairline rules, mono metadata, no gradients or glows.
