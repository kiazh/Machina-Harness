#!/usr/bin/env python3
from __future__ import annotations
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # docs/assets
OUT = ROOT / "readme"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def uri(p: str) -> str:
    return (ROOT / p).resolve().as_uri()


TUI = f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{box-sizing:border-box}} html,body{{margin:0;width:1200px;height:600px;background:transparent}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}}
.board{{width:1200px;height:600px;background:#101010;border:1px solid #2a2a2a;border-radius:20px;padding:0;color:#e8e8e8;overflow:hidden}}
.frame{{border:1px solid #2a2a2a;border-radius:12px;overflow:hidden;background:#0a0a0a}}
.mono{{font-family:ui-monospace,"SF Mono",Menlo,monospace}}
</style></head><body><div class="board">
<div class="frame" style="position:absolute;left:46px;top:30px;width:1108px;height:32px"><img src="{uri('readme/source/tui-tabs-mono.png')}" style="width:100%;height:100%;object-fit:contain" /></div>
<div class="frame" style="position:absolute;left:46px;top:120px;width:640px;height:310px"><img src="{uri('readme/source/tui-code-mono.png')}" style="width:100%;height:100%;object-fit:cover" /></div>
<div style="position:absolute;left:720px;top:120px;width:434px">
  <div class="mono" style="font-size:12px;letter-spacing:.18em;color:#a0a0a0">MONO TUI · EDITOR</div>
  <div style="margin-top:18px;font-size:44px;line-height:1.04;font-weight:600;letter-spacing:-.035em">Editor. LSP.<br/>Problems.<br/>Sessions.</div>
  <div class="mono" style="margin-top:16px;font-size:14px;line-height:1.6;color:#808080">real capture · internal/evals/ragas_gate.py<br/>mono skin · no syntax hue</div>
  <div class="mono" style="margin-top:34px;font-size:15px;color:#c0c0c0">deepseek-v4.1-flash · main · ask · ready</div>
  <div class="mono" style="margin-top:8px;font-size:12px;color:#808080">226 columns · one session</div>
</div>
<div class="frame" style="position:absolute;left:46px;top:460px;width:1108px;height:44px"><img src="{uri('readme/source/tui-status-mono.png')}" style="width:100%;height:100%;object-fit:cover;object-position:0% 50%" /></div>
<div class="mono" style="position:absolute;left:46px;top:520px;font-size:11px;letter-spacing:.16em;color:#808080">TABS · CODE · STATUS · REAL MONO CAPTURE</div>
</div></body></html>"""

MAKI = f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{box-sizing:border-box}} html,body{{margin:0;width:1200px;height:600px;background:transparent}}
body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;-webkit-font-smoothing:antialiased}}
.board{{width:1200px;height:600px;background:#101010;border:1px solid #2a2a2a;border-radius:20px;padding:0;color:#e8e8e8;overflow:hidden}}
.frame{{border:1px solid #2a2a2a;border-radius:16px;overflow:hidden;background:#0a0a0a}}
.mono{{font-family:ui-monospace,"SF Mono",Menlo,monospace}}
</style></head><body><div class="board">
<div class="mono" style="position:absolute;left:44px;top:12px;font-size:11px;letter-spacing:.16em;color:#a0a0a0">MAKI · AWAKE NOW</div>
<div class="frame" style="position:absolute;left:40px;top:36px;width:520px;height:410px"><img src="{uri('readme/source/maki-now-square-mono.png')}" style="width:100%;height:100%;object-fit:cover;object-position:0% 0%" /></div>
<div class="mono" style="position:absolute;left:604px;top:12px;font-size:11px;letter-spacing:.16em;color:#a0a0a0">LIVE WIDGETS · SPOTIFY + GOOGLE CALENDAR</div>
<div class="frame" style="position:absolute;left:600px;top:36px;width:560px;height:366px"><img src="{uri('readme/source/awake-widgets.png')}" style="width:100%;height:100%;object-fit:cover;object-position:0% 0%" /></div>
<div style="position:absolute;left:604px;top:432px;width:556px">
  <div style="font-size:30px;line-height:1.08;font-weight:600;letter-spacing:-.03em">Same engine.<br/>Ambient surface.</div>
  <div class="mono" style="margin-top:14px;font-size:13px;color:#a0a0a0">Now · Talk · Work · His world · Approvals</div>
  <div class="mono" style="margin-top:8px;font-size:12px;color:#808080">awake · real capture · grayscale<br/>amber only for permission + listening</div>
</div>
<div class="mono" style="position:absolute;left:44px;top:474px;font-size:11px;letter-spacing:.16em;color:#808080">AWAKE NOW · NOTHING NEEDS YOU</div>
<div class="mono" style="position:absolute;left:44px;top:496px;font-size:12px;color:#a0a0a0">48 days old · Pinegrove · 0:22 / 3:12</div>
</div></body></html>"""

for name, html in [("tui-closeup", TUI), ("maki-closeup", MAKI)]:
    p = OUT / "source" / f"{name}.html"
    p.write_text(html)
    out = OUT / f"{name}.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=1", "--window-size=1200,600",
                    "--default-background-color=00000000", f"--screenshot={out}", p.resolve().as_uri()],
                   check=True, capture_output=True)
    print(out, out.stat().st_size)
