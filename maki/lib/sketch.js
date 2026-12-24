'use strict';

// Models often rebuild a board from raw line calls even when told to use the
// board ops. Recognise evenly spaced square grids and hand them to the designed
// board renderers instead.
function evenlySpaced(values, tolerance = 0.03) {
  if (values.length < 2) return true;
  const span = values[values.length - 1] - values[0];
  if (span <= 0) return false;
  const step = span / (values.length - 1);
  for (let i = 1; i < values.length; i += 1) {
    if (Math.abs(values[i] - values[i - 1] - step) > Math.max(tolerance, step * 0.3)) return false;
  }
  return true;
}

function boardFromRawLines(steps) {
  if (!steps.length || !steps.every((step) => step.op === 'line')) return null;
  const vertical = [];
  const horizontal = [];
  for (const step of steps) {
    const x1 = Number(step.x1);
    const y1 = Number(step.y1);
    const x2 = Number(step.x2);
    const y2 = Number(step.y2);
    if (![x1, y1, x2, y2].every(Number.isFinite)) return null;
    const dx = Math.abs(x2 - x1);
    const dy = Math.abs(y2 - y1);
    if (dy > dx * 2 && Math.abs(x1 - x2) < 0.02) {
      vertical.push({ x: (x1 + x2) / 2, lo: Math.min(y1, y2), hi: Math.max(y1, y2) });
    } else if (dx > dy * 2 && Math.abs(y1 - y2) < 0.02) {
      horizontal.push({ y: (y1 + y2) / 2, lo: Math.min(x1, x2), hi: Math.max(x1, x2) });
    } else {
      return null;
    }
  }
  if (vertical.length !== horizontal.length) return null;
  const count = vertical.length;
  if (count !== 2 && count !== 9) return null;
  vertical.sort((a, b) => a.x - b.x);
  horizontal.sort((a, b) => a.y - b.y);
  const xs = vertical.map((line) => line.x);
  const ys = horizontal.map((line) => line.y);
  if (!evenlySpaced(xs) || !evenlySpaced(ys)) return null;
  const vLo = Math.min(...vertical.map((line) => line.lo));
  const vHi = Math.max(...vertical.map((line) => line.hi));
  const hLo = Math.min(...horizontal.map((line) => line.lo));
  const hHi = Math.max(...horizontal.map((line) => line.hi));
  if (vHi - vLo < 0.05 || hHi - hLo < 0.05) return null;
  if (hLo > xs[0] + 0.03 || hHi < xs[xs.length - 1] - 0.03) return null;
  if (vLo > ys[0] + 0.03 || vHi < ys[ys.length - 1] - 0.03) return null;
  const x = Math.min(0.82, Math.max(0.18, (xs[0] + xs[xs.length - 1]) / 2));
  const y = Math.min(0.82, Math.max(0.18, (ys[0] + ys[ys.length - 1]) / 2));
  if (count === 2) return { op: 'tictactoe', x, y, size: 0.46 };
  return { op: 'chess', x, y, size: 0.62 };
}

function normalizeSketchSteps(steps) {
  if (!Array.isArray(steps) || !steps.length) return [];
  const clean = steps
    .slice(0, 48)
    .filter((step) => step && typeof step === 'object' && typeof step.op === 'string');
  if (clean.length === 1 && clean[0].op === 'grid') {
    const grid = clean[0];
    const rows = Math.round(Number(grid.rows ?? 2));
    const cols = Math.round(Number(grid.cols ?? 2));
    const x = Math.min(0.82, Math.max(0.18, Number(grid.x ?? 0.2) + Number(grid.w ?? 0.6) / 2));
    const y = Math.min(0.82, Math.max(0.18, Number(grid.y ?? 0.2) + Number(grid.h ?? 0.6) / 2));
    if (rows === 8 && cols === 8) return [{ op: 'chess', x, y, size: 0.62 }];
  }
  const board = boardFromRawLines(clean);
  return board ? [board] : clean;
}

module.exports = { boardFromRawLines, evenlySpaced, normalizeSketchSteps };
