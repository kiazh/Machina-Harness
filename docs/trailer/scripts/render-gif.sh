#!/usr/bin/env bash
set -euo pipefail

# Build the README loop GIF from the rendered Loop PNG sequence.
# Usage: bash scripts/render-gif.sh (from docs/trailer)
cd "$(dirname "$0")/.."

ffmpeg -v error -y -framerate 30 -i out/loop/element-%03d.png \
  -vf "scale=1200:675:flags=lanczos,palettegen=max_colors=128:stats_mode=diff" \
  out/palette.png

ffmpeg -v error -y -framerate 30 -i out/loop/element-%03d.png -i out/palette.png \
  -lavfi "scale=1200:675:flags=lanczos [x]; [x][1:v] paletteuse=dither=none:diff_mode=rectangle" \
  -loop 0 out/trailer.gif

cp out/trailer.gif ../assets/readme/trailer.gif
ls -lh out/trailer.gif ../assets/readme/trailer.gif
