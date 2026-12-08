# README asset provenance

The **terminal TUI is the product** on this branch. Maki is the agent surface
over the same engine on a separate branch. This branch has no browser or
desktop app; the old light browser-UI evidence has been removed.

## Captures

| Capture | Kind | Source |
| --- | --- | --- |
| Mono TUI, editor/chat/tabs/status | Real local TUI, 2026-11-30 | `docs/assets/tui/tui-editor.png`, captured with the mono skin; title bar and username cropped; desaturated to the house mono palette |
| Maki awake Now + live widgets | Real final notch build, 2026-11-30 | `docs/qa/evidence-2026-11-30/awake-now.png` |
| Maki Talk / Work / His world / approvals | Real final notch build, 2026-11-30 | `docs/assets/captures-final/` |

The TUI editor's syntax sub-theme still carried residual hue in the captured
terminal, so the published TUI crops are desaturated to the mono tokens
(`#e8e8e8 / #a0a0a0 / #808080 / #ffffff / #c0c0c0`). No glyphs, layout, labels,
or values were changed. The tabs capture carried a now-playing line (a personal
Spotify track); that line was removed before publication. Maki captures are
grayscale; amber is reserved for permission and listening states. No wallpaper,
Dock, menu bar, or other macOS setting was changed for any capture.

## README visual layer

| Asset | Content |
| --- | --- |
| `readme-hero.gif` | 9 s, 1200×675, 771 KB loop. Title, promise, state line from session → turn → context → model/tools → approval → PostgreSQL, memory/RSI + delegation branches, and a small real TUI + notch inset. |
| `readme-hero.mp4` | 9 s MP4 of the same loop. |
| `readme-hero.png` | 1200×675 static poster fallback/social. |
| `tui-closeup.png` | 1200×600: real mono TUI tabs, 6–8 editor lines, and the status strip. |
| `maki-closeup.png` | 1200×600: awake Now with the Pinegrove Spotify cover, For you, and the Google Calendar card. |

`readme-hero.*` is a Remotion composition (`ReadmeLoop` / `ReadmePoster`). The
close-ups are composed in `source/make_closeups.py` from the real captures; only
thin frames and typographic labels are added.

## 90-second harness tour

| Asset | Content |
| --- | --- |
| `machina-harness-tour.mp4` | 90 s, 1920×1080, 30 fps, H.264/AAC. Real mono TUI/Maki captures plus generated runtime diagrams. |
| `harness-tour-poster.png` | 1200×675 poster from the Remotion `ReadmePoster` composition. |

The film is **not** a screen recording. UI is real stills; the runtime,
delegation, route, and layer diagrams are motion graphics. The five Tokyo hotel
rows are from `docs/qa/evidence-2026-11-30/hotel-depth-live.md` (one worker turn,
351 s, five live property pages, read 2026-11-30); no booking was submitted.
The film ends on “One harness. Every surface.” with no install command, repo URL,
or CTA.

Source: `docs/remotion/` (`HarnessTour`, `ReadmeLoop`, `ReadmePoster`).
`docs/trailer-hf/` is the earlier HyperFrames promo, kept for social/archive but
no longer the primary video.

## Section headers

Pure SVG, 1200×140. No remote fonts, images, `foreignObject`, or scripts.

| Asset | Heading |
| --- | --- |
| `section-why.svg` | Where the work lives. |
| `section-loop.svg` | A turn is an owned operation. |
| `section-workbench.svg` | The terminal workbench. |
| `section-notch.svg` | The agent surface. |
| `section-proof.svg` | Real captures. Real limits. |

## Removed

- The old light browser-UI harness boards and captures (not the app).
- The dense 226-column TUI boards and four-panel Maki boards.
- The pre-widget sleeping/closed-eye Maki captures.
- The old Remotion trailer project; the new source is `docs/remotion/`.

The published captures contain no credentials, usernames, or personal names.
The TUI title bar was cropped before publication. The hotel evidence includes
public property URLs only.
