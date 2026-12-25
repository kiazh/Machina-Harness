'use strict';

// Shared vector drawing routines for Maki's chess boards. Everything is drawn
// with canvas paths, gradients and glyphs: no bitmap is ever pasted.
(() => {
  const clamp = (value, minimum, maximum) => Math.min(maximum, Math.max(minimum, value));
  const lerp = (a, b, t) => a + (b - a) * t;
  const easeOutCubic = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3);
  const TAU = Math.PI * 2;

  const SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif';
  const SERIF = '"Times New Roman", "Apple Symbols", "Segoe UI Symbol", serif';
  const INK = '#070c16';
  const PAPER = '#eef4ff';
  const SIGNAL = '#c8ff3a';

  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
  const norm = (a) => {
    const length = Math.hypot(a[0], a[1], a[2]) || 1;
    return [a[0] / length, a[1] / length, a[2] / length];
  };
  const hex = (value) => [parseInt(value.slice(1, 3), 16), parseInt(value.slice(3, 5), 16), parseInt(value.slice(5, 7), 16)];
  const mix = (a, b, t) => `rgb(${Math.round(lerp(a[0], b[0], t))},${Math.round(lerp(a[1], b[1], t))},${Math.round(lerp(a[2], b[2], t))})`;
  const LIGHT_A = hex('#f3e2c6');
  const LIGHT_B = hex('#d8ba8b');
  const DARK_A = hex('#ab7852');
  const DARK_B = hex('#7e5435');

  const GLYPH = {
    white: { k: '♔', q: '♕', r: '♖', b: '♗', n: '♘', p: '♙' },
    black: { k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟' },
  };
  const HEIGHT_3D = { p: 0.82, r: 1.02, n: 1.06, b: 1.10, q: 1.20, k: 1.28 };
  const HEIGHT_2D = { p: 0.76, r: 0.90, n: 0.94, b: 0.96, q: 1.02, k: 1.08 };

  function makePieces() {
    const back = ['r', 'n', 'b', 'q', 'k', 'b', 'n', 'r'];
    const pieces = [];
    for (let file = 0; file < 8; file += 1) {
      const x = file - 3.5;
      pieces.push({ type: back[file], color: 'black', file, row: 0, x, z: -3.5 });
      pieces.push({ type: 'p', color: 'black', file, row: 1, x, z: -2.5 });
      pieces.push({ type: 'p', color: 'white', file, row: 6, x, z: 2.5 });
      pieces.push({ type: back[file], color: 'white', file, row: 7, x, z: 3.5 });
    }
    pieces.sort((a, b) => a.z - b.z || a.x - b.x);
    return pieces;
  }

  function quad(ctx, points) {
    ctx.beginPath();
    ctx.moveTo(points[0].x, points[0].y);
    for (let i = 1; i < points.length; i += 1) ctx.lineTo(points[i].x, points[i].y);
    ctx.closePath();
  }

  function roundRect(ctx, x, y, width, height, radius) {
    const r = Math.min(radius, width / 2, height / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + width, y, x + width, y + height, r);
    ctx.arcTo(x + width, y + height, x, y + height, r);
    ctx.arcTo(x, y + height, x, y, r);
    ctx.arcTo(x, y, x + width, y, r);
    ctx.closePath();
  }

  function ellipse(ctx, x, y, rx, ry) {
    ctx.beginPath();
    ctx.ellipse(x, y, Math.max(0.1, rx), Math.max(0.1, ry), 0, 0, TAU);
  }

  function drawCaption(ctx, W, H, x, y, alpha) {
    if (alpha <= 0) return;
    const width = 156;
    const height = 34;
    const left = x - width / 2;
    const top = y - height / 2;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.fillStyle = 'rgba(7,12,22,0.9)';
    roundRect(ctx, left, top, width, height, 17);
    ctx.fill();
    ctx.strokeStyle = 'rgba(238,244,255,0.18)';
    ctx.lineWidth = 1;
    roundRect(ctx, left, top, width, height, 17);
    ctx.stroke();
    ctx.fillStyle = SIGNAL;
    ctx.beginPath();
    ctx.arc(left + 21, top + height / 2, 3.2, 0, TAU);
    ctx.fill();
    ctx.fillStyle = PAPER;
    ctx.font = `600 14px ${SANS}`;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText('White to move', left + 33, top + height / 2 + 0.5);
    ctx.restore();
  }

  // ─── 3D perspective board ──────────────────────────────────────────────

  function build3DScene(W, H) {
    const eye = [0, 8.5, 11.5];
    const target = [0, 0, 0];
    const fw = norm(sub(target, eye));
    const rt = norm(cross(fw, [0, 1, 0]));
    const up = cross(rt, fw);
    const cx = W / 2;
    const cy = H * 0.47;
    const raw = (point, focal) => {
      const pc = sub(point, eye);
      const depth = dot(pc, fw);
      return { x: cx + focal * dot(pc, rt) / depth, y: cy - focal * dot(pc, up) / depth, d: depth };
    };
    const a = raw([-4.38, 0, 4.38], 1);
    const b = raw([4.38, 0, 4.38], 1);
    const widthTarget = clamp(Math.min(W * 0.58, H * 0.86), 460, 1040);
    const focal = widthTarget / Math.abs(b.x - a.x);
    return {
      project: (point) => raw(point, focal),
      focal,
      cx,
      cy,
      FR: 4.38,
      TH: 0.62,
      pieces: makePieces(),
      widthTarget,
    };
  }

  /** Draw the perspective wooden board + carved pieces. `t` is 0..1 progress. */
  function draw3D(ctx, W, H, t, options = {}) {
    const progress = clamp(t, 0, 1);
    if (!W || !H) return;
    const scene = build3DScene(W, H);
    const { project, focal, cx, FR, TH, pieces, widthTarget } = scene;
    const appear = easeOutCubic(clamp(progress / 0.22, 0, 1));
    const lift = (1 - appear) * 24;

    // Ground shadow under the whole slab.
    const shadowCenter = project([0, -TH - 0.05, 0.25]);
    const shadowRadius = widthTarget * 0.64;
    ctx.save();
    ctx.translate(shadowCenter.x, shadowCenter.y + 18 + lift * 0.4);
    ctx.scale(1, 0.34);
    const shadowGradient = ctx.createRadialGradient(0, 0, shadowRadius * 0.18, 0, 0, shadowRadius);
    shadowGradient.addColorStop(0, 'rgba(8,10,18,0.34)');
    shadowGradient.addColorStop(0.55, 'rgba(8,10,18,0.18)');
    shadowGradient.addColorStop(1, 'rgba(8,10,18,0)');
    ctx.fillStyle = shadowGradient;
    ctx.globalAlpha = appear;
    ctx.beginPath();
    ctx.arc(0, 0, shadowRadius, 0, TAU);
    ctx.fill();
    ctx.restore();

    ctx.save();
    ctx.translate(0, lift);
    ctx.globalAlpha = appear;

    // Slab side walls.
    const flT = project([-FR, 0, FR]);
    const frT = project([FR, 0, FR]);
    const flB = project([-FR, -TH, FR]);
    const frB = project([FR, -TH, FR]);
    const blT = project([-FR, 0, -FR]);
    const brT = project([FR, 0, -FR]);
    let gradient = ctx.createLinearGradient(flT.x, flT.y, flB.x, flB.y);
    gradient.addColorStop(0, '#5a3a21');
    gradient.addColorStop(0.18, '#3f2715');
    gradient.addColorStop(1, '#21130a');
    ctx.fillStyle = gradient;
    quad(ctx, [blT, flT, flB, project([-FR, -TH, -FR])]);
    ctx.fill();
    gradient = ctx.createLinearGradient(frT.x, frT.y, frB.x, frB.y);
    gradient.addColorStop(0, '#4a2e19');
    gradient.addColorStop(0.2, '#2f1c0f');
    gradient.addColorStop(1, '#180d06');
    ctx.fillStyle = gradient;
    quad(ctx, [frT, brT, project([FR, -TH, -FR]), frB]);
    ctx.fill();
    gradient = ctx.createLinearGradient(flT.x, flT.y, flT.x, flB.y);
    gradient.addColorStop(0, '#6b4527');
    gradient.addColorStop(0.1, '#4c2e19');
    gradient.addColorStop(0.62, '#2d190c');
    gradient.addColorStop(1, '#1a0d06');
    ctx.fillStyle = gradient;
    quad(ctx, [flT, frT, frB, flB]);
    ctx.fill();
    ctx.save();
    ctx.strokeStyle = 'rgba(255,220,170,0.32)';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.moveTo(flT.x, flT.y + 5.5);
    ctx.lineTo(frT.x, frT.y + 5.5);
    ctx.stroke();
    ctx.strokeStyle = 'rgba(0,0,0,0.38)';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(flB.x + 4, flB.y - 6);
    ctx.lineTo(frB.x - 4, frB.y - 6);
    ctx.stroke();
    ctx.restore();

    // Top frame.
    const topOuter = [[-FR, 0, -FR], [FR, 0, -FR], [FR, 0, FR], [-FR, 0, FR]].map(project);
    gradient = ctx.createLinearGradient(topOuter[0].x, topOuter[0].y, topOuter[2].x, topOuter[2].y);
    gradient.addColorStop(0, '#7a5331');
    gradient.addColorStop(0.45, '#55351e');
    gradient.addColorStop(1, '#33200f');
    ctx.fillStyle = gradient;
    quad(ctx, topOuter);
    ctx.fill();
    gradient = ctx.createLinearGradient(flT.x, flT.y, frT.x, frT.y);
    gradient.addColorStop(0, 'rgba(255,228,185,0.20)');
    gradient.addColorStop(0.5, 'rgba(255,228,185,0.03)');
    gradient.addColorStop(1, 'rgba(0,0,0,0.10)');
    ctx.fillStyle = gradient;
    quad(ctx, topOuter);
    ctx.fill();
    const trim = [[-4.22, 0.005, -4.22], [4.22, 0.005, -4.22], [4.22, 0.005, 4.22], [-4.22, 0.005, 4.22]].map(project);
    ctx.strokeStyle = 'rgba(236,201,148,0.55)';
    ctx.lineWidth = 1.4;
    quad(ctx, trim);
    ctx.stroke();

    // Shaded squares.
    const SQ = 4.0;
    for (let row = 0; row < 8; row += 1) {
      const z0 = -SQ + row;
      const z1 = z0 + 1;
      for (let file = 0; file < 8; file += 1) {
        const x0 = -SQ + file;
        const x1 = x0 + 1;
        const light = (file + row) % 2 === 0;
        const wave = clamp((progress - 0.03 - ((file + row) / 14) * 0.11) / 0.2, 0, 1);
        const alpha = easeOutCubic(wave);
        if (alpha <= 0) continue;
        const c0 = project([x0, 0.01, z0]);
        const c1 = project([x1, 0.01, z0]);
        const c2 = project([x1, 0.01, z1]);
        const c3 = project([x0, 0.01, z1]);
        const depthT = (z0 + SQ) / 8;
        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.fillStyle = light
          ? mix(LIGHT_B, LIGHT_A, 0.35 + depthT * 0.6)
          : mix(DARK_B, DARK_A, 0.25 + depthT * 0.55);
        quad(ctx, [c0, c1, c2, c3]);
        ctx.fill();
        const sheen = ctx.createLinearGradient(c0.x, c0.y, c3.x, c3.y);
        sheen.addColorStop(0, light ? 'rgba(255,250,238,0.24)' : 'rgba(255,235,205,0.13)');
        sheen.addColorStop(0.55, 'rgba(255,255,255,0)');
        sheen.addColorStop(1, light ? 'rgba(80,48,22,0.10)' : 'rgba(20,10,4,0.18)');
        ctx.fillStyle = sheen;
        quad(ctx, [c0, c1, c2, c3]);
        ctx.fill();
        ctx.strokeStyle = 'rgba(30,17,9,0.26)';
        ctx.lineWidth = 1;
        quad(ctx, [c0, c1, c2, c3]);
        ctx.stroke();
        ctx.restore();
      }
    }
    const inner = [[-SQ, 0.012, -SQ], [SQ, 0.012, -SQ], [SQ, 0.012, SQ], [-SQ, 0.012, SQ]].map(project);
    ctx.strokeStyle = 'rgba(18,10,5,0.55)';
    ctx.lineWidth = 2.2;
    quad(ctx, inner);
    ctx.stroke();
    ctx.strokeStyle = 'rgba(255,234,200,0.2)';
    ctx.lineWidth = 1;
    quad(ctx, [[-4.035, 0.012, -4.035], [4.035, 0.012, -4.035], [4.035, 0.012, 4.035], [-4.035, 0.012, 4.035]].map(project));
    ctx.stroke();

    // Engraved frame coordinates.
    const unitMid = focal / project([0, 0, 0]).d;
    const coordSize = clamp(unitMid * 0.155, 9, 16);
    ctx.save();
    ctx.font = `600 ${coordSize}px ${SANS}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = 'rgba(249,230,200,0.82)';
    for (let file = 0; file < 8; file += 1) {
      const point = project([file - 3.5, 0.014, 4.185]);
      ctx.fillText('abcdefgh'[file], point.x, point.y);
    }
    for (let row = 0; row < 8; row += 1) {
      const point = project([-4.185, 0.014, -4 + row + 0.5]);
      ctx.fillText(String(8 - row), point.x, point.y);
    }
    ctx.restore();

    // Carved pieces, far to near.
    const pieceStart = 0.25;
    const pieceGap = 0.0115;
    const pieceDuration = 0.24;
    for (let index = 0; index < pieces.length; index += 1) {
      const piece = pieces[index];
      const pp = clamp((progress - (pieceStart + index * pieceGap)) / pieceDuration, 0, 1);
      if (pp <= 0) continue;
      const alpha = clamp(pp * 3.4, 0, 1);
      const drop = (1 - easeOutCubic(pp)) * 0.5;
      const base = project([piece.x, 0, piece.z]);
      const pos = project([piece.x, drop, piece.z]);
      const unit = focal / base.d;
      const fontSize = unit * HEIGHT_3D[piece.type];
      const gx = pos.x;
      const gy = pos.y + fontSize * 0.045;
      const isWhite = piece.color === 'white';

      const land = easeOutCubic(clamp((pp - 0.25) / 0.75, 0, 1));
      ctx.save();
      ctx.translate(base.x + unit * 0.13, base.y + unit * 0.035);
      ctx.scale(1, 0.42);
      const sr = unit * 0.43;
      const shadow = ctx.createRadialGradient(0, 0, sr * 0.15, 0, 0, sr);
      shadow.addColorStop(0, `rgba(6,8,15,${0.5 * land * alpha})`);
      shadow.addColorStop(0.6, `rgba(6,8,15,${0.24 * land * alpha})`);
      shadow.addColorStop(1, 'rgba(6,8,15,0)');
      ctx.fillStyle = shadow;
      ctx.beginPath();
      ctx.arc(0, 0, sr, 0, TAU);
      ctx.fill();
      ctx.restore();

      // Turned base disc.
      const rx = unit * 0.31;
      const ry = unit * 0.125;
      ctx.save();
      ctx.globalAlpha *= alpha;
      const bx = pos.x;
      const by = pos.y + fontSize * 0.005;
      const disc = ctx.createLinearGradient(bx, by - ry, bx, by + ry);
      if (isWhite) {
        disc.addColorStop(0, '#fbf8ef');
        disc.addColorStop(0.45, '#d8cfbb');
        disc.addColorStop(1, '#8d8069');
      } else {
        disc.addColorStop(0, '#4b5977');
        disc.addColorStop(0.5, '#1e2739');
        disc.addColorStop(1, '#090d16');
      }
      ctx.fillStyle = disc;
      ellipse(ctx, bx, by, rx, ry);
      ctx.fill();
      ctx.strokeStyle = isWhite ? 'rgba(24,35,58,0.85)' : 'rgba(226,235,255,0.42)';
      ctx.lineWidth = Math.max(1, unit * 0.022);
      ellipse(ctx, bx, by, rx, ry);
      ctx.stroke();
      ctx.restore();

      // Carved glyph.
      ctx.save();
      ctx.globalAlpha *= alpha;
      ctx.font = `500 ${fontSize}px ${SERIF}`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'alphabetic';
      ctx.lineJoin = 'round';
      const glyph = GLYPH[piece.color][piece.type] + '\uFE0E';
      const fill = ctx.createLinearGradient(gx, gy - fontSize * 0.86, gx, gy + fontSize * 0.06);
      if (isWhite) {
        fill.addColorStop(0, '#ffffff');
        fill.addColorStop(0.42, '#eef3fc');
        fill.addColorStop(0.8, '#bfcbdf');
        fill.addColorStop(1, '#93a0b8');
        ctx.strokeStyle = 'rgba(19,29,49,0.96)';
        ctx.lineWidth = Math.max(1.6, unit * 0.045);
        ctx.strokeText(glyph, gx, gy);
        ctx.fillStyle = fill;
        ctx.fillText(glyph, gx, gy);
      } else {
        fill.addColorStop(0, '#5d729b');
        fill.addColorStop(0.34, '#2a3857');
        fill.addColorStop(0.82, '#0f1729');
        fill.addColorStop(1, '#070b14');
        ctx.strokeStyle = 'rgba(232,240,255,0.66)';
        ctx.lineWidth = Math.max(1.4, unit * 0.036);
        ctx.strokeText(glyph, gx, gy);
        ctx.fillStyle = fill;
        ctx.fillText(glyph, gx, gy);
      }
      ctx.restore();
    }
    ctx.restore();

    const caption = easeOutCubic(clamp((progress - 0.84) / 0.14, 0, 1));
    const frontBottom = project([0, -TH, FR]);
    drawCaption(ctx, W, H, cx, Math.min(H - 28, frontBottom.y + 56), caption);
  }

  // ─── 2D top-down board ─────────────────────────────────────────────────

  function draw2D(ctx, W, H, t, options = {}) {
    const progress = clamp(t, 0, 1);
    if (!W || !H) return;
    const SQ = clamp(Math.min(W * 0.68, H * 0.7), 300, 760);
    const frame = SQ * 0.058;
    const cell = SQ / 8;
    const cx = W / 2;
    const cy = H * 0.465;
    const left = cx - SQ / 2;
    const top = cy - SQ / 2;
    const outerLeft = left - frame;
    const outerTop = top - frame;
    const outerSize = SQ + frame * 2;
    const appear = easeOutCubic(clamp(progress / 0.2, 0, 1));
    const lift = (1 - appear) * 14;

    ctx.save();
    ctx.translate(0, lift);
    ctx.globalAlpha = appear;

    // Soft board shadow.
    ctx.save();
    ctx.shadowColor = 'rgba(12,10,8,0.32)';
    ctx.shadowBlur = 32;
    ctx.shadowOffsetY = 16;
    roundRect(ctx, outerLeft, outerTop, outerSize, outerSize, frame * 0.55);
    ctx.fillStyle = '#3a2414';
    ctx.fill();
    ctx.restore();

    // Wooden frame.
    let gradient = ctx.createLinearGradient(outerLeft, outerTop, outerLeft + outerSize, outerTop + outerSize);
    gradient.addColorStop(0, '#7a5331');
    gradient.addColorStop(0.5, '#4f311b');
    gradient.addColorStop(1, '#2f1c0f');
    roundRect(ctx, outerLeft, outerTop, outerSize, outerSize, frame * 0.55);
    ctx.fillStyle = gradient;
    ctx.fill();
    ctx.strokeStyle = 'rgba(255,226,180,0.28)';
    ctx.lineWidth = 1.4;
    roundRect(ctx, outerLeft + 4, outerTop + 4, outerSize - 8, outerSize - 8, frame * 0.42);
    ctx.stroke();
    ctx.strokeStyle = 'rgba(12,7,3,0.6)';
    ctx.lineWidth = 2;
    ctx.strokeRect(left - 3, top - 3, SQ + 6, SQ + 6);

    // Shaded squares, painting in a diagonal wave.
    for (let row = 0; row < 8; row += 1) {
      for (let file = 0; file < 8; file += 1) {
        const wave = clamp((progress - 0.04 - ((row + file) / 14) * 0.22) / 0.2, 0, 1);
        const alpha = easeOutCubic(wave);
        if (alpha <= 0) continue;
        const light = (row + file) % 2 === 0;
        const x = left + file * cell;
        const y = top + row * cell;
        const depthT = row / 7;
        ctx.save();
        ctx.globalAlpha *= alpha;
        const fill = ctx.createLinearGradient(x, y, x + cell, y + cell);
        if (light) {
          fill.addColorStop(0, mix(LIGHT_B, LIGHT_A, 0.65 + depthT * 0.25));
          fill.addColorStop(1, mix(LIGHT_B, LIGHT_A, 0.28 + depthT * 0.2));
        } else {
          fill.addColorStop(0, mix(DARK_B, DARK_A, 0.45 + depthT * 0.15));
          fill.addColorStop(1, mix(DARK_B, DARK_A, 0.18 + depthT * 0.12));
        }
        ctx.fillStyle = fill;
        ctx.fillRect(x, y, cell + 0.5, cell + 0.5);
        ctx.strokeStyle = 'rgba(30,17,9,0.26)';
        ctx.lineWidth = 1;
        ctx.strokeRect(x + 0.5, y + 0.5, cell - 1, cell - 1);
        ctx.restore();
      }
    }

    // Coordinates on the frame.
    const coordSize = clamp(frame * 0.42, 10, 16);
    ctx.save();
    ctx.font = `700 ${coordSize}px Georgia, "Times New Roman", serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = 'rgba(249,230,200,0.86)';
    for (let file = 0; file < 8; file += 1) {
      ctx.fillText('abcdefgh'[file], left + cell * (file + 0.5), top + SQ + frame * 0.52);
    }
    for (let row = 0; row < 8; row += 1) {
      ctx.fillText(String(8 - row), left - frame * 0.52, top + cell * (row + 0.5));
    }
    ctx.restore();

    // Pieces seen from above: soft shadow, turned disc, carved glyph.
    const pieces = makePieces().slice().sort((a, b) => a.row - b.row || a.x - b.x);
    const pieceStart = 0.24;
    const pieceGap = 0.0115;
    const pieceDuration = 0.24;
    for (let index = 0; index < pieces.length; index += 1) {
      const piece = pieces[index];
      const pp = clamp((progress - (pieceStart + index * pieceGap)) / pieceDuration, 0, 1);
      if (pp <= 0) continue;
      const alpha = clamp(pp * 3.4, 0, 1);
      const scale = 0.72 + 0.28 * easeOutCubic(pp);
      const px = left + (piece.x + 4) * cell;
      const py = top + (piece.z + 4) * cell;
      const isWhite = piece.color === 'white';
      const fontSize = cell * HEIGHT_2D[piece.type];

      // Contact shadow.
      ctx.save();
      ctx.globalAlpha *= alpha;
      const shadow = ctx.createRadialGradient(px + cell * 0.08, py + cell * 0.1, cell * 0.05, px + cell * 0.08, py + cell * 0.1, cell * 0.42);
      shadow.addColorStop(0, 'rgba(8,8,14,0.36)');
      shadow.addColorStop(0.6, 'rgba(8,8,14,0.16)');
      shadow.addColorStop(1, 'rgba(8,8,14,0)');
      ctx.fillStyle = shadow;
      ctx.beginPath();
      ctx.arc(px + cell * 0.08, py + cell * 0.1, cell * 0.44, 0, TAU);
      ctx.fill();

      // Turned base disc.
      const rx = cell * 0.31 * scale;
      const ry = cell * 0.28 * scale;
      const disc = ctx.createLinearGradient(px, py - ry, px, py + ry);
      if (isWhite) {
        disc.addColorStop(0, '#fbf8ef');
        disc.addColorStop(0.5, '#d8cfbb');
        disc.addColorStop(1, '#8d8069');
      } else {
        disc.addColorStop(0, '#4b5977');
        disc.addColorStop(0.5, '#1e2739');
        disc.addColorStop(1, '#090d16');
      }
      ctx.fillStyle = disc;
      ellipse(ctx, px, py + cell * 0.18 * scale, rx, ry * 0.55);
      ctx.fill();
      ctx.strokeStyle = isWhite ? 'rgba(24,35,58,0.75)' : 'rgba(226,235,255,0.36)';
      ctx.lineWidth = Math.max(1, cell * 0.018);
      ellipse(ctx, px, py + cell * 0.18 * scale, rx, ry * 0.55);
      ctx.stroke();
      ctx.restore();

      // Glyph.
      ctx.save();
      ctx.globalAlpha *= alpha;
      ctx.translate(px, py + cell * 0.015);
      ctx.scale(scale, scale);
      ctx.font = `500 ${fontSize}px ${SERIF}`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.lineJoin = 'round';
      const glyph = GLYPH[piece.color][piece.type] + '\uFE0E';
      const fill = ctx.createLinearGradient(0, -fontSize * 0.5, 0, fontSize * 0.5);
      if (isWhite) {
        fill.addColorStop(0, '#ffffff');
        fill.addColorStop(0.45, '#eef3fc');
        fill.addColorStop(0.82, '#c3cee1');
        fill.addColorStop(1, '#98a5bc');
        ctx.strokeStyle = 'rgba(19,29,49,0.96)';
        ctx.lineWidth = Math.max(1.8, cell * 0.042);
        ctx.strokeText(glyph, 0, 0);
        ctx.fillStyle = fill;
        ctx.fillText(glyph, 0, 0);
      } else {
        fill.addColorStop(0, '#5d729b');
        fill.addColorStop(0.36, '#2a3857');
        fill.addColorStop(0.82, '#0f1729');
        fill.addColorStop(1, '#070b14');
        ctx.strokeStyle = 'rgba(232,240,255,0.62)';
        ctx.lineWidth = Math.max(1.5, cell * 0.032);
        ctx.strokeText(glyph, 0, 0);
        ctx.fillStyle = fill;
        ctx.fillText(glyph, 0, 0);
      }
      ctx.restore();
    }
    ctx.restore();

    const caption = easeOutCubic(clamp((progress - 0.84) / 0.14, 0, 1));
    drawCaption(ctx, W, H, cx, Math.min(H - 26, outerTop + outerSize + 42), caption);
  }

  window.MakiChessArt = {
    draw3D,
    draw2D,
    duration3D(options = {}) {
      const sizeNorm = clamp(Number(options.size ?? 0.56), 0.3, 0.82);
      return clamp(800 + sizeNorm * 420, 880, 1300);
    },
    duration2D() {
      return 950;
    },
  };
})();
