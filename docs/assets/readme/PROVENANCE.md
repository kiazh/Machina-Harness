# README asset provenance

Every visual in `docs/assets/readme/` is either a real capture or a
deterministic HyperFrames composition built from real captures and motion
typography. No product state was painted.

The **terminal TUI is the product**. The Maki notch is the agent surface over
the same engine. There is no browser or desktop app; the old light browser-UI
evidence was not the app and has been removed.

## Captures

| Capture | Kind | Source |
| --- | --- | --- |
| TUI editor / chat / tabs / status | Real local TUI, 2026-11-30 | `docs/assets/tui/tui-editor.png` |
| TUI shortcut overlay | Real local TUI, 2026-11-30 | `docs/assets/tui/tui-shortcuts.png` |
| TUI Changes empty state | Real local TUI, 2026-11-30 | `docs/assets/tui/tui-changes-empty.png` |
| Awake Now with live widgets | Real final notch build, 2026-11-30 | `docs/qa/evidence-2026-11-30/awake-now.png` |
| Awake compact notch | Real final notch build, 2026-11-30 | `docs/qa/evidence-2026-11-30/awake-compact.png` |
| Talk / Work / His world / approvals / project | Real final notch build, 2026-11-30 | `docs/assets/captures-final/` |

The TUI captures were cropped only to remove the macOS terminal window chrome
(title bar / traffic lights). The Maki captures are used at the panel or
widget; the boards frame or crop them with CSS. No wallpaper, Dock, menu bar,
or other macOS setting was changed for any capture.

## Hero

| Asset | Content |
| --- | --- |
| `hero.png`, `hero@2x.png` | 1200×720 composition: full 1600×960 TUI as the main proof, awake-now inset as the agent surface, and typography over a 92%-opaque card. Layout source: `source/hero.html`. |

## Showcase boards

| Asset | Captures |
| --- | --- |
| `showcase-tui-1.png` | Full uncropped 1600×960 TUI overview, tabs/session strip, status strip |
| `showcase-tui-2.png` | Real TUI shortcut overlay and archived terminal review card (demo data `demo-7f2a`) |
| `showcase-maki-1.png` | Awake compact, live widgets (Spotify + Google Calendar), awake Now, Talk |
| `showcase-maki-2.png` | Work, His world, approvals (0 pending), project detail |

Boards are composed in `source/make_tui_boards.py` and
`source/make_boards.py`. Only thin frames and labels are added.

## Section headers

Pure SVG, 1200×140, hand-authored. No remote fonts, images,
`foreignObject`, or scripts.

| Asset | Heading |
| --- | --- |
| `section-why.svg` | Where the work lives. |
| `section-loop.svg` | A turn is a transaction. |
| `section-workbench.svg` | The terminal workbench. |
| `section-notch.svg` | The agent surface. |
| `section-proof.svg` | Real captures. Real limits. |

## Trailer, poster, GIF

| Asset | Content |
| --- | --- |
| `machina-trailer.mp4` | 60 s, 1920×1080, 30 fps, H.264/AAC. Real TUI + Maki stills, motion captions, real hotel evidence, architecture motion. |
| `machina-vertical.mp4` | 42 s, 1080×1920, H.264/AAC. Same story and composition system, vertical layout with close-up TUI crops and larger captions. |
| `trailer-poster.png` | 1200×720 poster/thumbnail from the HyperFrames `poster` composition. |
| `trailer.gif` | 7 s, 1200×900, 192-color-safe loop from the HyperFrames `gif` composition. |

The film is **not** a screen recording. The TUI and Maki captures are real
stills; pan/zoom, captions, the hotel evidence table, and the state diagram
are motion graphics. The end card says “Real captures + motion graphics”.

The capability proof in the film is from
`docs/qa/evidence-2026-11-30/hotel-depth-live.md`: five named Tokyo hotels,
live two-night totals, and five Booking.com property URLs, read by one worker
turn in 351 seconds on 2026-11-30. The film shows the five hotel names, room
types, totals, and source paths; it does not invent availability. The evidence
footnote says prices are live and can change.

The ambient bed is synthesized locally with ffmpeg (low sine partials plus
filtered pink noise). No copyrighted music and no voiceover.

## Source

`docs/trailer-hf/` is the single HyperFrames project. It contains the 60 s
`main` composition, the 42 s `vertical` composition, the `poster` still, and
the 7 s `gif` loop. `docs/trailer-hf/README.md` has the render commands.

## Removed

- The old light browser-UI harness boards and captures were removed; they were
  not the app.
- The old Remotion trailer project was removed; HyperFrames is the only
  trailer pipeline.
- The pre-widget Now and compact captures with the sleeping/closed-eye mascot
  were removed. The published Now and compact captures are the awake versions.

The published captures contain no credentials or personal names. The TUI
window title (which contains the local account name) was cropped out. The
hotel evidence includes public property URLs only; no booking or payment was
submitted.
