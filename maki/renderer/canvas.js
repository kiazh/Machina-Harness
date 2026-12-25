'use strict';

// Maki Paint: a real paint surface with a tool palette, colors, brush sizes
// and a canvas. The drawing jobs click these controls and drag/fill on the
// canvas with the system cursor. No stamp, text or image tool exists.
(() => {
  const bridge = window.maki || null;
  const stage = document.getElementById('stage');
  const canvas = document.getElementById('canvas');
  const draft = document.getElementById('draft');
  const statusEl = document.getElementById('status');
  const baseCtx = canvas.getContext('2d', { willReadFrequently: true });
  const draftCtx = draft.getContext('2d');

  const COLORS = {
    ink: '#1b120b',
    walnutFrame: '#5a3a20',
    walnutSide: '#37210f',
    cream: '#f2e0c4',
    darkSquare: '#a9764f',
    whitePiece: '#f7f3ea',
    blackPiece: '#1d2740',
  };
  const PAPER = '#f5f0e6';
  const TAU = Math.PI * 2;
  const BRUSH_WIDTH = { s: 3, m: 6, l: 11, xl: 18 };
  const TILE_HEIGHT_FACTOR = { s: 0.68, m: 0.88, l: 1.10, xl: 1.32 };

  // Every chess piece below is built from overlapping painted ovals.
  // [u, v, width, height] where u is horizontal (-0.5..0.5) and v is height
  // above the piece's base, both in multiples of the piece height.
  const PIECE_SHAPES = {
    p: [[0, 0.07, 0.58, 0.16], [0, 0.32, 0.34, 0.44], [0, 0.56, 0.40, 0.10], [0, 0.76, 0.34, 0.34]],
    r: [[0, 0.07, 0.62, 0.16], [0, 0.36, 0.40, 0.52], [0, 0.63, 0.50, 0.10], [-0.20, 0.84, 0.13, 0.22], [0, 0.86, 0.13, 0.24], [0.20, 0.84, 0.13, 0.22]],
    n: [[0, 0.07, 0.62, 0.16], [-0.05, 0.38, 0.42, 0.48], [0.04, 0.68, 0.46, 0.34], [0.20, 0.58, 0.30, 0.20], [-0.06, 0.88, 0.12, 0.24]],
    b: [[0, 0.07, 0.62, 0.16], [0, 0.36, 0.40, 0.52], [0, 0.60, 0.36, 0.09], [0, 0.77, 0.34, 0.34], [0, 0.98, 0.12, 0.12]],
    q: [[0, 0.07, 0.66, 0.16], [0, 0.34, 0.42, 0.48], [0, 0.57, 0.44, 0.09], [0, 0.69, 0.58, 0.11], [-0.26, 0.83, 0.12, 0.17], [-0.13, 0.85, 0.12, 0.18], [0, 0.86, 0.12, 0.19], [0.13, 0.85, 0.12, 0.18], [0.26, 0.83, 0.12, 0.17]],
    k: [[0, 0.07, 0.66, 0.16], [0, 0.33, 0.42, 0.46], [0, 0.56, 0.44, 0.09], [0, 0.67, 0.54, 0.10], [0, 0.81, 0.34, 0.22], [0, 0.99, 0.10, 0.28], [0, 0.97, 0.26, 0.08]],
  };
  const PIECE_EYE = [0.11, 0.74, 0.055, 0.075];

  const state = { tool: 'ellipse', color: COLORS.darkSquare, colorId: 'darkSquare', size: 'm' };
  let W = 1;
  let H = 1;
  let dpr = 1;
  let drag = null;

  const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
  const round1 = (value) => Math.round(value * 10) / 10;
  const easeOutCubic = (t) => 1 - Math.pow(1 - clamp(t, 0, 1), 3);

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function activeGroup(selector, attribute, value) {
    for (const el of document.querySelectorAll(selector)) {
      el.classList.toggle('active', el.getAttribute(attribute) === value);
    }
  }

  function selectTool(tool) {
    if (!['brush', 'line', 'rect', 'ellipse', 'bucket', 'eraser'].includes(tool)) return;
    state.tool = tool;
    activeGroup('[data-tool]', 'data-tool', tool);
  }

  function selectColor(id) {
    if (!COLORS[id]) return;
    state.colorId = id;
    state.color = COLORS[id];
    activeGroup('[data-color]', 'data-color', id);
  }

  function selectSize(size) {
    if (!BRUSH_WIDTH[size]) return;
    state.size = size;
    activeGroup('[data-size]', 'data-size', size);
  }

  for (const el of document.querySelectorAll('[data-tool]')) {
    el.addEventListener('click', () => selectTool(el.dataset.tool));
  }
  for (const el of document.querySelectorAll('[data-color]')) {
    el.addEventListener('click', () => selectColor(el.dataset.color));
  }
  for (const el of document.querySelectorAll('[data-size]')) {
    el.addEventListener('click', () => selectSize(el.dataset.size));
  }
  for (const el of document.querySelectorAll('[data-action="clear"]')) {
    el.addEventListener('click', () => {
      fillPaper();
      setStatus('Paper clear');
    });
  }

  function fillPaper() {
    baseCtx.save();
    baseCtx.setTransform(1, 0, 0, 1, 0, 0);
    baseCtx.fillStyle = PAPER;
    baseCtx.fillRect(0, 0, canvas.width, canvas.height);
    baseCtx.restore();
    draftCtx.save();
    draftCtx.setTransform(1, 0, 0, 1, 0, 0);
    draftCtx.clearRect(0, 0, draft.width, draft.height);
    draftCtx.restore();
  }

  function resize() {
    const rect = stage.getBoundingClientRect();
    W = Math.max(1, Math.round(rect.width));
    H = Math.max(1, Math.round(rect.height));
    dpr = Math.min(2, window.devicePixelRatio || 1);
    for (const c of [canvas, draft]) {
      c.width = Math.round(W * dpr);
      c.height = Math.round(H * dpr);
      c.style.width = `${W}px`;
      c.style.height = `${H}px`;
    }
    baseCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draftCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    fillPaper();
  }

  function localPoint(event) {
    const rect = stage.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  function hexToRgb(hex) {
    return [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16)];
  }

  function bucketFill(x, y, color) {
    const px = Math.round(x * dpr);
    const py = Math.round(y * dpr);
    const w = canvas.width;
    const h = canvas.height;
    if (px < 0 || py < 0 || px >= w || py >= h) return;
    const image = baseCtx.getImageData(0, 0, w, h);
    const data = image.data;
    const seed = py * w + px;
    const si = seed * 4;
    const tr = data[si];
    const tg = data[si + 1];
    const tb = data[si + 2];
    const ta = data[si + 3];
    const [fr, fg, fb] = hexToRgb(color);
    if (Math.abs(tr - fr) < 4 && Math.abs(tg - fg) < 4 && Math.abs(tb - fb) < 4 && ta === 255) return;
    const tolerance = 26;
    const matches = (index) => {
      const o = index * 4;
      return Math.abs(data[o] - tr) <= tolerance
        && Math.abs(data[o + 1] - tg) <= tolerance
        && Math.abs(data[o + 2] - tb) <= tolerance
        && Math.abs(data[o + 3] - ta) <= tolerance;
    };
    const stack = [px, py];
    let painted = 0;
    while (stack.length) {
      const sy = stack.pop();
      let sx = stack.pop();
      const row = sy * w;
      while (sx > 0 && matches(row + sx - 1)) sx -= 1;
      const left = sx;
      let x0 = sx;
      while (x0 < w && matches(row + x0)) {
        const o = (row + x0) * 4;
        data[o] = fr;
        data[o + 1] = fg;
        data[o + 2] = fb;
        data[o + 3] = 255;
        painted += 1;
        if (painted > 1200000) return;
        x0 += 1;
      }
      const right = x0 - 1;
      for (const ny of [sy - 1, sy + 1]) {
        if (ny < 0 || ny >= h) continue;
        let nx = left;
        const nrow = ny * w;
        while (nx <= right) {
          if (matches(nrow + nx)) {
            const start = nx;
            while (nx <= right && matches(nrow + nx)) nx += 1;
            stack.push(start, ny);
          } else {
            nx += 1;
          }
        }
      }
    }
    baseCtx.save();
    baseCtx.setTransform(1, 0, 0, 1, 0, 0);
    baseCtx.putImageData(image, 0, 0);
    baseCtx.restore();
  }

  function shapePath(ctx, shape, a, b) {
    if (shape === 'ellipse') {
      const cx = (a.x + b.x) / 2;
      const cy = (a.y + b.y) / 2;
      ctx.beginPath();
      ctx.ellipse(cx, cy, Math.abs(b.x - a.x) / 2, Math.abs(b.y - a.y) / 2, 0, 0, TAU);
    } else {
      ctx.beginPath();
      ctx.rect(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y));
    }
  }

  function drawShape(ctx, shape, a, b, color, withOutline = true) {
    ctx.save();
    shapePath(ctx, shape, a, b);
    ctx.fillStyle = color;
    ctx.fill();
    if (withOutline && (color === COLORS.whitePiece || color === COLORS.blackPiece)) {
      ctx.strokeStyle = color === COLORS.whitePiece ? 'rgba(21,30,48,0.95)' : 'rgba(226,236,255,0.55)';
      ctx.lineWidth = color === COLORS.whitePiece ? 1.9 : 1.5;
      ctx.lineJoin = 'round';
      ctx.stroke();
    }
    ctx.restore();
  }

  function strokeLine(ctx, a, b, color, width = 3) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
    ctx.restore();
  }

  function startDrag(point, event) {
    if (event.button !== 0) return;
    event.preventDefault();
    if (state.tool === 'bucket') {
      bucketFill(point.x, point.y, state.color);
      return;
    }
    const brushWidth = BRUSH_WIDTH[state.size] || 6;
    drag = {
      tool: state.tool,
      color: state.tool === 'eraser' ? PAPER : state.color,
      width: state.tool === 'eraser' ? brushWidth * 2.2 : brushWidth,
      start: point,
      last: point,
    };
    if (drag.tool === 'brush' || drag.tool === 'eraser') {
      strokeLine(baseCtx, point, { x: point.x + 0.01, y: point.y + 0.01 }, drag.color, drag.width);
    }
  }

  function moveDrag(point) {
    if (!drag) return;
    if (drag.tool === 'brush' || drag.tool === 'eraser') {
      strokeLine(baseCtx, drag.last, point, drag.color, drag.width);
      drag.last = point;
      return;
    }
    draftCtx.clearRect(0, 0, W, H);
    if (drag.tool === 'line') {
      strokeLine(draftCtx, drag.start, point, drag.color, 4);
    } else if (drag.tool === 'rect' || drag.tool === 'ellipse') {
      drawShape(draftCtx, drag.tool, drag.start, point, drag.color, false);
    }
    drag.last = point;
  }

  function finishDrag(point) {
    if (!drag) return;
    if (drag.tool === 'line') {
      strokeLine(baseCtx, drag.start, point, drag.color, 4);
    } else if (drag.tool === 'rect' || drag.tool === 'ellipse') {
      drawShape(baseCtx, drag.tool, drag.start, point, drag.color, true);
    }
    draftCtx.clearRect(0, 0, W, H);
    drag = null;
  }

  stage.addEventListener('mousedown', (event) => startDrag(localPoint(event), event));
  window.addEventListener('mousemove', (event) => {
    if (!drag) return;
    moveDrag(localPoint(event));
  });
  window.addEventListener('mouseup', (event) => {
    if (!drag) return;
    finishDrag(localPoint(event));
  });

  // ─── Live paint plans (window-client coordinates; Rust adds the origin) ──

  function pieceHeight(sizeKey) {
    const base = clamp(H * 0.09, 42, 72);
    return base * (TILE_HEIGHT_FACTOR[sizeKey] || TILE_HEIGHT_FACTOR.m);
  }

  function makePlanBuilder() {
    const stageRect = stage.getBoundingClientRect();
    const actions = [];
    let curTool = null;
    let curColor = null;
    let curSize = null;

    const clickElement = (selectorOrEl, pauseMs = 5) => {
      const el = typeof selectorOrEl === 'string' ? document.querySelector(selectorOrEl) : selectorOrEl;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      actions.push({
        kind: 'click',
        x: round1(rect.left + rect.width / 2),
        y: round1(rect.top + rect.height / 2),
        pauseMs,
      });
    };
    const tool = (name) => {
      if (curTool === name) return;
      clickElement(`[data-tool="${name}"]`);
      curTool = name;
    };
    const color = (id) => {
      if (curColor === id) return;
      clickElement(`[data-color="${id}"]`);
      curColor = id;
    };
    const size = (id) => {
      if (curSize === id) return;
      clickElement(`[data-size="${id}"]`);
      curSize = id;
    };
    const client = (x, y) => [round1(stageRect.left + x), round1(stageRect.top + y)];
    const clickCanvas = (x, y, pauseMs = 3) => {
      const [sx, sy] = client(x, y);
      actions.push({ kind: 'click', x: sx, y: sy, pauseMs });
    };
    const dragCanvas = (a, b, pauseMs = 2) => {
      const [ax, ay] = client(a.x, a.y);
      const [bx, by] = client(b.x, b.y);
      actions.push({ kind: 'drag', points: [[ax, ay], [bx, by]], pauseMs });
    };
    const oval = (baseX, baseY, height, u, v, w, h) => {
      const cx = baseX + u * height;
      const cy = baseY - v * height;
      dragCanvas(
        { x: cx - (w * height) / 2, y: cy - (h * height) / 2 },
        { x: cx + (w * height) / 2, y: cy + (h * height) / 2 },
        1,
      );
    };
    const reset = () => clickElement('[data-action="clear"]', 4);
    return { actions, stageRect, tool, color, size, clickCanvas, dragCanvas, oval, reset };
  }

  function pieceList() {
    const back = ['r', 'n', 'b', 'q', 'k', 'b', 'n', 'r'];
    const pieces = [];
    for (let file = 0; file < 8; file += 1) {
      pieces.push({ color: 'b', type: back[file], file, row: 0, x: file - 3.5, z: -3.5 });
      pieces.push({ color: 'b', type: 'p', file, row: 1, x: file - 3.5, z: -2.5 });
      pieces.push({ color: 'w', type: 'p', file, row: 6, x: file - 3.5, z: 2.5 });
      pieces.push({ color: 'w', type: back[file], file, row: 7, x: file - 3.5, z: 3.5 });
    }
    pieces.sort((a, b) => a.z - b.z || a.x - b.x);
    return pieces;
  }

  function emitPiece(p, baseX, baseY, height, type, eyeColor) {
    for (const shape of PIECE_SHAPES[type]) {
      p.oval(baseX, baseY, height, shape[0], shape[1], shape[2], shape[3]);
    }
    if (type === 'n' && eyeColor) {
      p.oval(baseX, baseY, height, PIECE_EYE[0], PIECE_EYE[1], PIECE_EYE[2], PIECE_EYE[3]);
    }
  }

  function plan2D() {
    const p = makePlanBuilder();
    p.reset();
    const Wc = W;
    const Hc = H;
    const SQ = clamp(Math.min(Wc * 0.68, Hc * 0.74), 260, 760);
    const cell = SQ / 8;
    const frame = SQ * 0.06;
    const outer = SQ + frame * 2;
    const cx = Wc / 2;
    const cy = Hc * 0.47;
    const left = cx - SQ / 2;
    const top = cy - SQ / 2;
    const outerLeft = left - frame;
    const outerTop = top - frame;

    p.tool('rect');
    p.color('walnutFrame');
    p.dragCanvas({ x: outerLeft, y: outerTop }, { x: outerLeft + outer, y: outerTop + outer }, 5);
    p.color('cream');
    p.dragCanvas({ x: left, y: top }, { x: left + SQ, y: top + SQ }, 4);
    p.tool('line');
    p.color('ink');
    for (let i = 0; i <= 8; i += 1) {
      p.dragCanvas({ x: round1(left + i * cell), y: round1(top) }, { x: round1(left + i * cell), y: round1(top + SQ) }, 1);
      p.dragCanvas({ x: round1(left), y: round1(top + i * cell) }, { x: round1(left + SQ), y: round1(top + i * cell) }, 1);
    }
    p.tool('bucket');
    p.color('darkSquare');
    for (let row = 0; row < 8; row += 1) {
      for (let col = 0; col < 8; col += 1) {
        if ((row + col) % 2 === 1) p.clickCanvas(left + (col + 0.5) * cell, top + (row + 0.5) * cell, 2);
      }
    }

    p.tool('ellipse');
    p.size('s');
    p.color('blackPiece');
    for (const pc of pieceList()) {
      if (pc.color !== 'b') continue;
      const h = pieceHeight(pc.type === 'p' ? 's' : 'm');
      emitPiece(p, left + (pc.file + 0.5) * cell, top + (pc.row + 0.5) * cell + h * 0.44, h, pc.type, null);
    }
    p.tool('ellipse');
    p.color('whitePiece');
    for (const pc of pieceList()) {
      if (pc.color !== 'w') continue;
      const sizeKey = pc.row === 7 ? 'm' : 's';
      p.size(sizeKey);
      const h = pieceHeight(sizeKey);
      emitPiece(p, left + (pc.file + 0.5) * cell, top + (pc.row + 0.5) * cell + h * 0.44, h, pc.type, null);
    }
    // White eyes on the black knights and dark eyes on the white knights.
    p.color('whitePiece');
    for (const pc of pieceList()) {
      if (pc.color === 'b' && pc.type === 'n') {
        const h = pieceHeight('m');
        p.oval(left + (pc.file + 0.5) * cell, top + (pc.row + 0.5) * cell + h * 0.44, h, PIECE_EYE[0], PIECE_EYE[1], PIECE_EYE[2], PIECE_EYE[3]);
      }
    }
    p.color('ink');
    for (const pc of pieceList()) {
      if (pc.color === 'w' && pc.type === 'n') {
        const h = pieceHeight('m');
        p.oval(left + (pc.file + 0.5) * cell, top + (pc.row + 0.5) * cell + h * 0.44, h, PIECE_EYE[0], PIECE_EYE[1], PIECE_EYE[2], PIECE_EYE[3]);
      }
    }
    return { variant: '2d', stage: { left: p.stageRect.left, top: p.stageRect.top, width: Wc, height: Hc }, actions: p.actions };
  }

  function plan3D() {
    const p = makePlanBuilder();
    p.reset();
    const Wc = W;
    const Hc = H;
    const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const norm = (a) => {
      const length = Math.hypot(a[0], a[1], a[2]) || 1;
      return [a[0] / length, a[1] / length, a[2] / length];
    };
    const eye = [0, 8.5, 11.5];
    const fw = norm(sub([0, 0, 0], eye));
    const rt = norm(cross(fw, [0, 1, 0]));
    const up = cross(rt, fw);
    const cx = Wc / 2;
    const cy = Hc * 0.47;
    const raw = (point, focal) => {
      const pc = sub(point, eye);
      const depth = dot(pc, fw);
      return { x: cx + focal * dot(pc, rt) / depth, y: cy - focal * dot(pc, up) / depth, d: depth };
    };
    const a0 = raw([-4.38, 0, 4.38], 1);
    const b0 = raw([4.38, 0, 4.38], 1);
    const targetWidth = clamp(Math.min(Wc * 0.58, Hc * 0.86), 420, 1040);
    const focal = targetWidth / Math.abs(b0.x - a0.x);
    const project = (point) => raw(point, focal);
    const FR = 4.38;
    const TH = 0.62;
    const SQ = 4.0;
    const R = round1;

    const outline = (points, pauseMs = 1) => {
      p.tool('line');
      p.color('ink');
      for (let i = 0; i < points.length; i += 1) {
        const a = points[i];
        const b = points[(i + 1) % points.length];
        p.dragCanvas({ x: R(a.x), y: R(a.y) }, { x: R(b.x), y: R(b.y) }, pauseMs);
      }
    };
    const fillAt = (point, colorId, pauseMs = 4) => {
      p.tool('bucket');
      p.color(colorId);
      p.clickCanvas(R(point.x), R(point.y), pauseMs);
    };
    const avg = (pts) => ({
      x: pts.reduce((sum, q) => sum + q.x, 0) / pts.length,
      y: pts.reduce((sum, q) => sum + q.y, 0) / pts.length,
    });

    const A = project([-FR, 0, -FR]);
    const B = project([FR, 0, -FR]);
    const C = project([FR, 0, FR]);
    const D = project([-FR, 0, FR]);
    const Cb = project([FR, -TH, FR]);
    const Db = project([-FR, -TH, FR]);
    const Ab = project([-FR, -TH, -FR]);

    outline([A, B, C, D]);
    fillAt(avg([A, B, C, D]), 'walnutFrame');
    outline([D, C, Cb, Db]);
    fillAt(avg([D, C, Cb, Db]), 'walnutSide');
    outline([A, D, Db, Ab]);
    fillAt(avg([A, D, Db, Ab]), 'walnutSide');

    const IL = project([-SQ, 0.012, -SQ]);
    const IR = project([SQ, 0.012, -SQ]);
    const JR = project([SQ, 0.012, SQ]);
    const JL = project([-SQ, 0.012, SQ]);
    outline([IL, IR, JR, JL]);
    fillAt(avg([IL, IR, JR, JL]), 'cream', 6);

    p.tool('line');
    p.color('ink');
    for (let i = -3; i <= 3; i += 1) {
      const v0 = project([i, 0.02, -SQ]);
      const v1 = project([i, 0.02, SQ]);
      p.dragCanvas({ x: R(v0.x), y: R(v0.y) }, { x: R(v1.x), y: R(v1.y) }, 1);
      const h0 = project([-SQ, 0.02, i]);
      const h1 = project([SQ, 0.02, i]);
      p.dragCanvas({ x: R(h0.x), y: R(h0.y) }, { x: R(h1.x), y: R(h1.y) }, 1);
    }

    p.tool('bucket');
    p.color('darkSquare');
    for (let row = 0; row < 8; row += 1) {
      for (let file = 0; file < 8; file += 1) {
        if ((row + file) % 2 === 1) {
          const c = project([file - 3.5, 0.02, row - 3.5]);
          p.clickCanvas(R(c.x), R(c.y), 2);
        }
      }
    }

    // Pieces: painted ovals only. Sizes follow depth: far rows S, near back rank L.
    p.tool('ellipse');
    p.color('blackPiece');
    p.size('s');
    for (const pc of pieceList()) {
      if (pc.color !== 'b') continue;
      const h = pieceHeight('s');
      emitPiece(p, project([pc.x, 0, pc.z]).x, project([pc.x, 0, pc.z]).y + 1, h, pc.type, null);
    }
    p.color('whitePiece');
    p.size('s');
    for (const pc of pieceList()) {
      if (pc.color !== 'w') continue;
      const key = pc.row === 7 ? 'l' : 's';
      if (pc.row === 6 && pc.file === 0) p.size('s');
      if (pc.row === 7 && pc.file === 0) p.size('l');
      const h = pieceHeight(key);
      const basePoint = project([pc.x, 0, pc.z]);
      emitPiece(p, basePoint.x, basePoint.y + 1, h, pc.type, null);
    }
    // Eyes: white dots on black knights, ink dots on white knights.
    for (const pc of pieceList()) {
      if (pc.type !== 'n') continue;
      const basePoint = project([pc.x, 0, pc.z]);
      const h = pieceHeight(pc.color === 'b' ? 's' : 'l');
      p.color(pc.color === 'b' ? 'whitePiece' : 'ink');
      p.oval(basePoint.x, basePoint.y + 1, h, PIECE_EYE[0], PIECE_EYE[1], PIECE_EYE[2], PIECE_EYE[3]);
    }
    return { variant: '3d', stage: { left: p.stageRect.left, top: p.stageRect.top, width: Wc, height: Hc }, actions: p.actions };
  }

  window.__makiPlan = function planFor(variant) {
    return JSON.stringify(variant === '2d' ? plan2D() : plan3D());
  };

  window.__makiDone = function markDone(actions, ms) {
    setStatus(`Live paint · ${actions} actions · ${(ms / 1000).toFixed(1)} s`);
  };

  window.addEventListener('resize', () => {
    const previous = [W, H];
    resize();
    if (W !== previous[0] || H !== previous[1]) setStatus('Canvas resized');
  });

  resize();
  if (bridge) {
    bridge.invoke('maki:canvas-ready', {}).catch(() => {});
  } else {
    setStatus('Preview mode');
  }
})();
