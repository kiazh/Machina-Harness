#!/usr/bin/env python3
"""Build the README showcase boards from the final real captures.

Only thin frames and short labels are added. Capture pixels are untouched:
wide widgets use contain, tall pages use a top-anchored cover crop.
"""
from __future__ import annotations

import html
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # docs/assets
SRC = ROOT
OUT = ROOT / "readme"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

BOARDS = [
    {
        "file": "showcase-maki-1",
        "index": "01 / MAKI",
        "title": "The resident surface",
        "meta": "REAL CAPTURES · macOS NOTCH",
        "height": 1190,
        "strip": {
            "label": "COMPACT / COLLAPSED",
            "src": "captures-final/compact.png",
            "height": 64,
            "meta": "264 × 32 PT",
        },
        "halves": [
            {"label": "GLANCE", "src": "captures-final/glance.png", "fit": "contain", "pos": "50% 50%"},
            {"label": "NOW", "src": "captures-final/now.png", "fit": "cover", "pos": "50% 0%"},
        ],
        "full": {"label": "TALK", "src": "readme/source/talk-board.png", "fit": "contain", "pos": "50% 50%"},
    },
    {
        "file": "showcase-maki-2",
        "index": "02 / MAKI",
        "title": "Work, world, approval",
        "meta": "REAL CAPTURES · macOS NOTCH",
        "height": 1190,
        "strip": {
            "label": "APPROVALS / PENDING 0",
            "src": "captures-final/approvals.png",
            "height": 130,
        },
        "halves": [
            {"label": "WORK", "src": "captures-final/work.png", "fit": "cover", "pos": "50% 0%"},
            {"label": "HIS WORLD", "src": "captures-final/world.png", "fit": "cover", "pos": "50% 0%"},
        ],
        "full": {"label": "PROJECT", "src": "captures-final/project.png", "fit": "cover", "pos": "50% 0%", "height": 540},
    },
    {
        "file": "showcase-harness-1",
        "index": "03 / HARNESS",
        "title": "Editor and language intelligence",
        "meta": "HISTORICAL BROWSER-UI CAPTURES",
        "height": 592,
        "halves": [
            {"label": "EDITOR", "src": "harness-workspace.png", "fit": "contain", "pos": "50% 50%"},
            {"label": "LSP · PROBLEMS", "src": "harness-lsp-problems.png", "fit": "contain", "pos": "50% 50%"},
        ],
    },
    {
        "file": "showcase-harness-2",
        "index": "04 / HARNESS",
        "title": "Review and activity",
        "meta": "ARCHIVED TUI + SYNTHETIC MCP TRAFFIC",
        "height": 592,
        "halves": [
            {"label": "REVIEW", "src": "harness-review.png", "fit": "contain", "pos": "50% 50%"},
            {"label": "ACTIVITY", "src": "harness-activity.png", "fit": "contain", "pos": "50% 50%"},
        ],
    },
]


def cell(label: str, src: str, fit: str, pos: str, width: int, height: int, index: str) -> str:
    uri = (SRC / src).resolve().as_uri()
    width_style = "100%" if width == 0 else f"{width}px"
    return f"""
      <figure class="cell" style="width:{width_style};height:{height + 30}px">
        <figcaption class="cell-head">
          <span class="cell-label">{html.escape(label)}</span>
          <span class="cell-index">{index}</span>
        </figcaption>
        <div class="frame" style="height:{height}px">
          <img src="{uri}" style="object-fit:{fit};object-position:{pos}" alt="">
        </div>
      </figure>"""


def build_html(board: dict) -> str:
    height = board["height"]
    half_h = 400 if height >= 1000 else 360
    parts = []
    if "strip" in board:
        st = board["strip"]
        uri = (SRC / st["src"]).resolve().as_uri()
        parts.append(f"""
    <div class="strip">
      <div class="cell-head"><span class="cell-label">{html.escape(st["label"])}</span><span class="cell-index">{html.escape(st.get("meta", ""))}</span></div>
      <div class="strip-stage"><div class="frame compact-frame"><img src="{uri}" width="528" height="64" style="object-fit:fill" alt=""></div></div>
    </div>""")
    for i, c in enumerate(board["halves"]):
        parts.append(cell(c["label"], c["src"], c["fit"], c["pos"], 0, half_h, chr(65 + i)))
    if "full" in board:
        f = board["full"]
        parts.append(cell(f["label"], f["src"], f["fit"], f["pos"], 0, f.get("height", 400), "C").replace(
            '<figure class="cell"', '<figure class="cell full"'
        ))

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<style>
  * {{ box-sizing: border-box; }}
  html, body {{ margin:0; padding:0; background:transparent; }}
  body {{ width:1200px; height:{height}px;
    font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    -webkit-font-smoothing:antialiased; }}
  .board {{ position:relative; width:1200px; height:{height}px;
    background:#0A0A0A; border:1px solid #2A2A2A; border-radius:24px;
    overflow:hidden; color:#F4F3EF; padding:42px 48px 34px; }}
  .head {{ display:flex; justify-content:space-between; align-items:flex-end;
    border-bottom:1px solid #2A2A2A; padding-bottom:17px; }}
  .index {{ font-family:ui-monospace, "SF Mono", SFMono-Regular, Menlo, monospace;
    font-size:14px; letter-spacing:0.20em; color:#8A8A86; }}
  .title {{ margin-top:9px; font-size:34px; line-height:1.1; font-weight:600;
    letter-spacing:-0.022em; color:#F4F3EF; }}
  .meta {{ font-family:ui-monospace, "SF Mono", SFMono-Regular, Menlo, monospace;
    font-size:12px; letter-spacing:0.14em; color:#6E6E6A; text-align:right;
    padding-bottom:4px; white-space:nowrap; }}
  .grid {{ display:grid; grid-template-columns:1fr 1fr; gap:24px 26px; margin-top:24px; }}
  .strip, .full {{ grid-column:1 / -1; }}
  .strip-stage {{ display:flex; justify-content:center; }}
  .compact-frame {{ width:528px; height:64px; border-radius:10px; }}
  .compact-frame img {{ width:528px; height:64px; display:block; }}
  .cell {{ margin:0; }}
  .cell-head {{ display:flex; justify-content:space-between; align-items:baseline;
    padding:0 2px 8px; font-family:ui-monospace, "SF Mono", SFMono-Regular, Menlo, monospace;
    font-size:18px; letter-spacing:0.14em; color:#B9B7B1; }}
  .cell-index {{ color:#4A4A47; font-size:12px; letter-spacing:0.10em; }}
  .frame {{ border:1px solid #2A2A2A; border-radius:14px; overflow:hidden;
    background:#000000; }}
  .frame img {{ display:block; width:100%; height:100%; }}
</style></head>
<body><div class="board">
  <div class="head">
    <div><div class="index">{html.escape(board["index"])}</div>
    <div class="title">{html.escape(board["title"])}</div></div>
    <div class="meta">{html.escape(board["meta"])}</div>
  </div>
  <div class="grid">{''.join(parts)}
  </div>
</div></body></html>"""


def main() -> None:
    for board in BOARDS:
        html_path = OUT / "source" / f"{board['file']}.html"
        html_path.write_text(build_html(board))
        out = OUT / f"{board['file']}.png"
        subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=1",
                f"--window-size=1200,{board['height']}",
                "--default-background-color=00000000",
                f"--screenshot={out}",
                html_path.resolve().as_uri(),
            ],
            check=True,
            capture_output=True,
        )
        print(out.relative_to(ROOT.parent), out.stat().st_size)


if __name__ == "__main__":
    main()
