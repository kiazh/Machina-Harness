# Machina harness tour (Remotion)

The primary video: a 90-second, 1920×1080, 30 fps tour of the harness. Mono
palette only; no pine/purple/green. No install command, repo URL, or CTA.

## Compositions

| ID | Size | Length | Purpose |
| --- | --- | --- | --- |
| `HarnessTour` | 1920×1080 | 90 s / 2700 frames | Full harness tour |
| `ReadmeLoop` | 1200×675 | 9 s / 270 frames | README hero loop |
| `ReadmePoster` | 1200×675 | still | README hero / tour poster |

## Set up and render

```bash
cd docs/remotion
npm install
npx remotion skills add

npx remotion render HarnessTour out/machina-harness-tour.mp4 --crf=21
npx remotion still ReadmePoster out/readme-hero.png
npx remotion render ReadmeLoop out/readme-hero.mp4 --crf=20
ffmpeg -y -i out/readme-hero.mp4 \
  -vf "fps=20,scale=1200:675:flags=lanczos,palettegen=max_colors=128:stats_mode=diff" /tmp/hero-pal.png
ffmpeg -y -i out/readme-hero.mp4 -i /tmp/hero-pal.png \
  -lavfi "fps=20,scale=1200:675:flags=lanczos [x]; [x][1:v] paletteuse=dither=none:diff_mode=rectangle" \
  -loop 0 out/readme-hero.gif
```

Final copies live in `docs/assets/readme/`: `machina-harness-tour.mp4`,
`readme-hero.gif`, `readme-hero.mp4`, `readme-hero.png`,
`harness-tour-poster.png`.

## Storyboard

| Time | Chapter |
| --- | --- |
| 0–6 s | Machina / “A durable agent harness.” / state line |
| 6–22 s | Terminal workbench: tabs, editor lines, Changes/review, real key map, sessions/status |
| 22–38 s | Agent runtime: session → context projection → tools → approval → PostgreSQL; memory/RSI, delegation ledger/team mesh |
| 38–54 s | Maki agent surface: awake Now, Talk, Work, His world, approvals, voice |
| 54–70 s | Real work: five Tokyo hotels, terminal-first route, three-worker delegation report |
| 70–82 s | One system: TUI ↔ engine ↔ PostgreSQL ↔ notch/mobile/hosted; Problems/review/OpenSpec |
| 82–90 s | Recap: “One harness. Every surface.” / product layer strip; no CTA |

## Outputs

| File | Bytes | Probe |
| --- | ---: | --- |
| `docs/assets/readme/machina-harness-tour.mp4` | 4,875,959 | H.264/AAC, 1920×1080, 30 fps, 90.005 s, 2700 frames |
| `docs/assets/readme/readme-hero.gif` | 771,485 | 1200×675, 9 s, 20 fps, 180 frames |
| `docs/assets/readme/readme-hero.mp4` | 107,175 | 1200×674, 9 s, 30 fps |
| `docs/assets/readme/readme-hero.png` | 83,541 | 1200×675 |
| `docs/assets/readme/harness-tour-poster.png` | 83,541 | 1200×675 |

## Assets

- `public/captures/tui-mono.png` — full real mono TUI (title bar/username cropped; desaturated to mono tokens).
- `tui-tabs-mono.png`, `tui-code-mono.png`, `tui-status-mono.png` — real close-ups. The tabs capture had a personal now-playing line; it was removed before publication.
- `review-mono.png` — archived terminal review card, grayscale.
- `maki-awake-now.png`, `maki-talk.png`, `maki-work-crop.png`, `maki-world.png`, `maki-approvals.png`, `maki-awake-compact.png` — real Maki captures, grayscale.
- `public/audio/ambient.m4a` — synthesized 90 s ambient bed; no voiceover, no third-party music.
- `public/fonts/` — Inter and IBM Plex Mono (SIL OFL), loaded locally by Remotion.

The TUI syntax sub-theme carried residual hue in the terminal capture, so the
published TUI crops are desaturated to the mono palette. Glyphs and layout are
unchanged. No wallpaper or system setting was changed.

## Skills

Remotion Agent Skills, installed with `npx remotion skills add`:
`remotion-best-practices`, `remotion-markup`, `remotion-render`,
`remotion-create`, `remotion-docs`, `remotion-studio`.
<https://www.remotion.dev/docs/agents/skills>
