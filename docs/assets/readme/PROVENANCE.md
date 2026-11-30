# README asset provenance

Every visual in `docs/assets/readme/` is either a real capture or a
deterministic composition built from real captures and vector/raster
typography. No product state was painted, and no screenshot content was
generated.

The Maki captures were taken from the installed final Machina Notch build on
2026-11-30 and are stored in `docs/assets/captures-final/`. They are captured
at the panel or widget, not edited; the boards only frame or crop them with
CSS. The harness captures
are retained historical evidence captures from `internal/docs/verification`
(2026-11-02/03) and one archived terminal capture; they are not current live
sessions. See the captions in the README for per-image fixture and demo-data
limits.

## Hero and trailer

| Asset | Kind | Source |
| --- | --- | --- |
| `hero.png`, `hero@2x.png` | Hybrid composition: typography + real capture | `docs/assets/captures-final/now.png`, composed in `source/hero.html`; layout source kept in `source/` |
| `trailer-poster.png` | Motion-graphic still + real capture | Remotion `Poster` composition; `public/captures/now.png` derived from `captures-final/now.png` |
| `trailer.gif` | Motion graphic (7 s loop), no screen recording | Remotion `Loop` composition; title/notch reveal |
| `machina-trailer.mp4` | Real captures + motion graphics | Remotion `Trailer` composition; 1920×1080, 30 fps, 45 s, H.264/AAC |

The trailer is **not** a screen recording. Captures are stills; the
architecture and state-line sequences are motion graphics. The end card says
“Real captures + motion graphics” and the README repeats that label.

The trailer has no workbench act. Only historical light-mode browser-UI/TUI
captures exist for the workbench, and they clashed with the monochrome story.
No current TUI capture was substituted, and no wallpaper, Dock, menu bar, or
other macOS setting was changed for any capture.

## Section headers

Pure SVG, 1200×140, hand-authored. No remote fonts, images, `foreignObject`,
scripts, or claims beyond the adjacent README text.

| Asset | Heading |
| --- | --- |
| `section-why.svg` | Where the work lives. |
| `section-loop.svg` | A turn is a transaction. |
| `section-workbench.svg` | Edit, diagnose, review. |
| `section-notch.svg` | A native surface, not a browser tab. |
| `section-proof.svg` | Real captures. Real limits. |

## Showcase boards

Boards are composed in `source/make_boards.py` from the captures below. Only
the thin frame, board labels, and short panel labels are added; the capture
pixels are not altered.

| Asset | Captures | Kind |
| --- | --- | --- |
| `showcase-maki-1.png` | compact, glance, now, talk | Real captures; compact shown at native 528×64 (264×32 pt); talk cropped at message boundaries |
| `showcase-maki-2.png` | work, world, approvals, project | Real captures |
| `showcase-harness-1.png` | workspace, LSP/Problems | Historical real captures |
| `showcase-harness-2.png` | review card, activity | Archived TUI + synthetic MCP capture |

## Source files

`docs/assets/readme/source/` retains the editable HTML layout for the hero and
the board generator. `docs/trailer/` is the Remotion source for the trailer,
poster, and loop.

## Excluded

The fresh `captures-final/listening.png` records a stopped dictation
(“Couldn’t dictate” / “Dictation stopped”). It is excluded from every published
asset because using it under “Listening” would claim a successful listening
state that the capture does not show. A working listening capture can replace
it later without changing the layout.

The trailer omits the historical harness captures and the workbench act for the
reason above. The README keeps the historical harness boards with their
existing labels.

The older `docs/assets/maki-*.png` captures are superseded by
`docs/assets/captures-final/` and are not referenced by the README or the
trailer. One new approvals capture initially showed the desktop/Finder rather
than the product and was replaced by the final 1360×160 approvals strip.

The published captures contain no credentials or personal names. An unused
intermediate Talk capture (`captures-final/talk-turn1.png`) mentioned a personal
name; it is not referenced by any asset, and the `talk-*.png` intermediates are
ignored by Git so they do not ship. The review card uses the documented demo
request id `demo-7f2a`; the activity capture uses synthetic MCP traffic. Raw QA
transcripts and unrelated desktop content are not included in any published
asset.
