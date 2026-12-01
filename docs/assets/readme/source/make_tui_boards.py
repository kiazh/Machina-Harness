#!/usr/bin/env python3
"""Build the README TUI showcase boards from the real terminal capture."""
from __future__ import annotations

import html
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # docs/assets
OUT = ROOT / "readme"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def frame(src: str, label: str, width: int, height: int, fit: str = "cover", index: str = "") -> str:
    uri = (ROOT / src).resolve().as_uri()
    return f"""
      <figure class="cell">
        <figcaption class="cell-head"><span>{html.escape(label)}</span><span class="idx">{index}</span></figcaption>
        <div class="frame" style="height:{height}px;width:{width}px">
          <img src="{uri}" style="object-fit:{fit};object-position:50% 0%" alt="">
        </div>
      </figure>"""


BOARDS = [
    {
        "file": "showcase-tui-1",
        "index": "01 / TUI",
        "title": "The terminal workbench",
        "meta": "REAL TUI · LOCAL BUILD · 2026-11-30",
        "height": 1190,
        "body": (
            frame("readme/source/tui-tabs.png", "TABS / SESSION", 1108, 111, "contain", "A")
            + frame("readme/source/tui-main.png", "FULL TUI / 1600 × 960", 1108, 665, "contain", "B")
            + frame("readme/source/tui-footer.png", "STATUS STRIP", 1108, 122, "contain", "C")
        ),
    },
    {
        "file": "showcase-tui-2",
        "index": "02 / TUI",
        "title": "Shortcuts and review",
        "meta": "REAL TUI + ARCHIVED TERMINAL CAPTURE",
        "height": 960,
        "body": (
            frame("readme/source/tui-shortcuts-clean.png", "SHORTCUTS / 29", 1108, 228, "contain", "A")
            + frame("readme/source/review-archived.png", "REVIEW / ARCHIVED TUI · DEMO DATA", 1108, 413, "contain", "B")
        ),
    },
]


def build(board: dict) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
  * {{ box-sizing:border-box; }}
  html,body {{ margin:0;padding:0;background:transparent; }}
  body {{ width:1200px;height:{board["height"]}px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased; }}
  .board {{ width:1200px;height:{board["height"]}px;background:#0a0a0a;border:1px solid #2a2a2a;border-radius:24px;padding:42px 48px 34px;color:#f4f3ef;overflow:hidden; }}
  .head {{ display:flex;justify-content:space-between;align-items:flex-end;border-bottom:1px solid #2a2a2a;padding-bottom:17px;margin-bottom:24px; }}
  .index {{ font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:14px;letter-spacing:.2em;color:#8a8a86; }}
  .title {{ margin-top:9px;font-size:34px;line-height:1.1;font-weight:600;letter-spacing:-.022em; }}
  .meta {{ font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:12px;letter-spacing:.14em;color:#6e6e6a;text-align:right;padding-bottom:4px;white-space:nowrap; }}
  .cell {{ margin:0 0 24px; }}
  .cell:last-child {{ margin-bottom:0; }}
  .cell-head {{ display:flex;justify-content:space-between;padding:0 2px 8px;font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:18px;letter-spacing:.14em;color:#b9b7b1; }}
  .idx {{ color:#4a4a47;font-size:12px; }}
  .row {{ display:flex;gap:28px; }}
  .frame {{ border:1px solid #2a2a2a;border-radius:14px;overflow:hidden;background:#000; }}
  .frame img {{ display:block;width:100%;height:100%; }}
</style></head><body><div class="board">
  <div class="head"><div><div class="index">{html.escape(board["index"])}</div><div class="title">{html.escape(board["title"])}</div></div><div class="meta">{html.escape(board["meta"])}</div></div>
  {board["body"]}
</div></body></html>"""


def main() -> None:
    for b in BOARDS:
        p = OUT / "source" / f"{b['file']}.html"
        p.write_text(build(b))
        out = OUT / f"{b['file']}.png"
        subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=1",
                f"--window-size=1200,{b['height']}",
                "--default-background-color=00000000",
                f"--screenshot={out}",
                p.resolve().as_uri(),
            ],
            check=True,
            capture_output=True,
        )
        print(out.relative_to(ROOT.parent), out.stat().st_size)


if __name__ == "__main__":
    main()
