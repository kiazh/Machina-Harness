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
    stoneLight: '#dbe2ec',
    stoneMid: '#a9b6c9',
    stoneDark: '#6d7d95',
    shadow: '#33425a',
    gold: '#ffd166',
    banner: '#e2564e',
    emerald: '#2fae8f',
    emeraldDark: '#155e5a',
    ember: '#ff8a3d',
  };
  const PAPER = '#f5f0e6';
  const TAU = Math.PI * 2;
  const BRUSH_WIDTH = { s: 3, m: 7, l: 14, xl: 26 };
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
  const previewVariant = new URLSearchParams(window.location.search).get('preview');
  let W = 1;
  let H = 1;
  let dpr = 1;
  let drag = null;
  let liveActions = 0;
  let finishedSummary = null;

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
      liveActions = 0;
      finishedSummary = null;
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
    const nextW = Math.max(1, Math.round(rect.width));
    const nextH = Math.max(1, Math.round(rect.height));
    const nextDpr = Math.min(2, window.devicePixelRatio || 1);
    const oldW = W;
    const oldH = H;
    // Preserve the painting across window/DPR resizes: snapshot it before the
    // canvas dimensions reset (which clears the bitmap), then redraw over the
    // fresh paper at the same logical scale.
    let saved = null;
    if (!previewVariant && canvas.width > 1 && canvas.height > 1 && oldW > 1 && oldH > 1) {
      saved = document.createElement('canvas');
      saved.width = canvas.width;
      saved.height = canvas.height;
      saved.getContext('2d').drawImage(canvas, 0, 0);
    }
    W = nextW;
    H = nextH;
    dpr = nextDpr;
    for (const c of [canvas, draft]) {
      c.width = Math.round(W * dpr);
      c.height = Math.round(H * dpr);
      c.style.width = `${W}px`;
      c.style.height = `${H}px`;
    }
    baseCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draftCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    fillPaper();
    if (saved) {
      baseCtx.save();
      baseCtx.setTransform(1, 0, 0, 1, 0, 0);
      baseCtx.drawImage(saved, 0, 0, saved.width, saved.height, 0, 0, oldW * dpr, oldH * dpr);
      baseCtx.restore();
    }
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
    liveActions += 1;
    if (!finishedSummary) setStatus(`Painting live · stroke ${liveActions}`);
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
    if (drag.tool === 'brush' || drag.tool === 'eraser') {
      // Finish the stroke at the pointer-up position so a coalesced final
      // mousemove can never leave a brush mark short of its endpoint.
      strokeLine(baseCtx, drag.last, point, drag.color, drag.width);
    } else if (drag.tool === 'line') {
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

    const clickElement = (selectorOrEl, pauseMs = 6) => {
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
    const strokeCanvas = (points, pauseMs = 0, precise = false) => {
      if (!points || points.length < 2) return;
      const action = { kind: 'drag', points: points.map(([x, y]) => client(x, y)), pauseMs };
      if (precise) action.precise = true;
      actions.push(action);
    };
    const reset = () => clickElement('[data-action="clear"]', 6);
    return { actions, stageRect, tool, color, size, clickCanvas, dragCanvas, oval, strokeCanvas, reset };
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

  // ─── 3D storybook castle, painted with the brush only ─────────────────

  function planCastle3D() {
    const p = makePlanBuilder();
    p.reset();
    const k = Math.min(W / 1120, H / 758);
    const ox = (W - 1120 * k) / 2;
    const oy = (H - 758 * k) / 2;
    const map = (x, y) => [ox + x * k, oy + y * k];
    const stroke = (points, pauseMs = 0, precise = false) => {
      p.strokeCanvas(points.map(([x, y]) => map(x, y)), pauseMs, precise);
    };
    const setBrush = (color, size) => {
      p.tool('brush');
      p.color(color);
      p.size(size);
    };
    const wob = (i, amp = 1.4) => Math.sin(i * 12.9898 + 4.1) * amp;
    const mix = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
    const SLIT = (x, top, height) => [x, top, height];

    function fillQuad(color, TL, TR, BR, BL, options = {}) {
      const size = options.size || 'xl';
      const gap = options.gap || (size === 'xl' ? 14.5 : 9.5);
      const cap = options.cap ?? (size === 'xl' ? 11 : 6);
      setBrush(color, size);
      const leftH = Math.hypot(BL[0] - TL[0], BL[1] - TL[1]);
      const rightH = Math.hypot(BR[0] - TR[0], BR[1] - TR[1]);
      const height = (leftH + rightH) / 2;
      const usable = Math.max(0, height - cap * 2);
      const rows = Math.max(1, Math.round(usable / gap) + 1);
      for (let i = 0; i < rows; i += 1) {
        const v = rows === 1 ? 0.5 : (cap + (usable * i) / (rows - 1)) / height;
        const a0 = mix(TL, BL, v);
        const b0 = mix(TR, BR, v);
        const length = Math.hypot(b0[0] - a0[0], b0[1] - a0[1]);
        if (length < 2) continue;
        const inset = Math.min(cap, length * 0.36);
        const ux = (b0[0] - a0[0]) / length;
        const uy = (b0[1] - a0[1]) / length;
        const a = [a0[0] + ux * inset, a0[1] + uy * inset];
        const b = [b0[0] - ux * inset, b0[1] - uy * inset];
        const offset = wob(i, options.wobble ?? 1.5);
        const mid = [(a[0] + b[0]) / 2 - uy * offset, (a[1] + b[1]) / 2 + ux * offset];
        stroke(length > 72 ? [a, mid, b] : [a, b]);
      }
    }

    function fillCylinder(colorLight, colorMid, colorDark, cx, topY, bottomY, halfW, bulge = 3.5) {
      const cap = 11;
      const span = Math.max(1, halfW * 2 - cap * 2);
      const cols = Math.max(3, Math.round(span / 13.5) + 1);
      const columns = [];
      for (let i = 0; i < cols; i += 1) {
        const t = i / (cols - 1);
        const x = cx - halfW + cap + (span * i) / (cols - 1);
        const b = ((x - cx) / halfW) * bulge;
        let kind = 'light';
        if (t >= 0.88) kind = 'dark';
        else if (t < 0.2 || t >= 0.66) kind = 'mid';
        columns.push({ kind, points: [[x, topY + cap], [x + b, (topY + bottomY) / 2], [x, bottomY - cap]] });
      }
      setBrush(colorLight, 'xl');
      for (const c of columns) if (c.kind === 'light') stroke(c.points);
      setBrush(colorMid, 'xl');
      for (const c of columns) if (c.kind === 'mid') stroke(c.points);
      setBrush(colorDark, 'xl');
      for (const c of columns) if (c.kind === 'dark') stroke(c.points);
    }

    function cone(cx, apexY, baseY, halfW, color, shadeColor) {
      const height = baseY - apexY;
      const rows = Math.max(4, Math.round((height - 12) / 14.2));
      setBrush(color, 'xl');
      for (let i = 0; i < rows; i += 1) {
        const v = (i + 0.55) / rows;
        const y = apexY + height * v;
        const hw = Math.max(2, halfW * v);
        const inset = Math.min(11, hw * 0.55);
        if (i === 0) {
          stroke([[cx, apexY + 4], [cx + 0.4, y + 3]]);
        } else {
          stroke([[cx - hw + inset, y], [cx + wob(i, 1), y - 1.1], [cx + hw - inset, y]]);
        }
      }
      // Light catches the left roof edge; the right flank drops into shade.
      setBrush('whitePiece', 's');
      const highlight = [];
      for (let i = 1; i <= rows; i += 1) {
        const v = (i - 0.1) / rows;
        if (v > 0.96) break;
        highlight.push([cx - halfW * v * 0.82, apexY + height * v]);
      }
      if (highlight.length > 1) stroke(highlight);
      setBrush(shadeColor, 'm');
      const shade = [];
      for (let i = 1; i <= rows; i += 1) {
        const v = (i - 0.05) / rows;
        shade.push([cx + halfW * v * 0.86, apexY + height * v]);
      }
      if (shade.length > 1) stroke(shade);
    }

    function merlons(centers, topY, bottomY, color, size = 'xl', cap = 11) {
      setBrush(color, size);
      for (const x of centers) {
        stroke([[x, topY + cap], [x + wob(x, 0.8), (topY + bottomY) / 2], [x, bottomY - cap]]);
      }
    }

    function sideMerlons(centers, topEdgeL, topEdgeR, height, color = 'stoneMid') {
      setBrush(color, 'l');
      for (const x of centers) {
        const t = (x - topEdgeL[0]) / (topEdgeR[0] - topEdgeL[0]);
        const base = mix(topEdgeL, topEdgeR, t);
        stroke([[x, base[1] - height + 6], [x, base[1] + 3 - 6]]);
      }
    }

    // ── Ground mound and cast shadow ──
    setBrush('stoneDark', 'xl');
    stroke([[298, 650], [430, 632], [560, 638], [690, 632], [828, 652]]);
    stroke([[316, 666], [456, 652], [612, 658], [772, 650], [812, 666]]);
    stroke([[336, 678], [480, 668], [620, 674], [760, 666], [794, 678]]);
    setBrush('stoneMid', 'xl');
    stroke([[352, 644], [470, 634], [590, 639]]);
    stroke([[640, 634], [740, 633], [806, 646]]);
    stroke([[412, 660], [550, 655], [690, 659]]);
    setBrush('shadow', 'xl');
    stroke([[292, 684], [450, 680], [610, 688], [760, 682], [842, 688]]);
    stroke([[360, 696], [520, 692], [690, 698], [790, 694]]);

    // ── Tall central tower behind the keep ──
    fillCylinder('stoneLight', 'stoneMid', 'stoneDark', 553, 214, 350, 44, 3);
    cone(553, 84, 198, 54, 'banner', 'shadow');
    merlons([523, 543, 563, 583], 176, 212, 'stoneLight', 'l', 6);

    // ── Keep: side face, front face, battlements ──
    fillQuad('stoneMid', [666, 326], [770, 288], [770, 566], [666, 604], { wobble: 1.2 });
    fillQuad('stoneDark', [742, 300], [770, 288], [770, 566], [742, 579], { size: 'xl', gap: 14, wobble: 0.7 });
    fillQuad('stoneLight', [434, 326], [666, 326], [666, 604], [434, 604], { wobble: 1.5 });
    fillQuad('stoneMid', [447, 564], [653, 564], [653, 592], [447, 592], { size: 'l', gap: 16, wobble: 0.8 });
    merlons([447, 485, 523, 561, 599, 637], 290, 330, 'stoneLight', 'xl', 11);

    // Sloping side battlements.
    sideMerlons([684, 706, 728, 750], [666, 326], [770, 288], 26, 'stoneMid');

    // ── Left front tower ──
    fillCylinder('stoneLight', 'stoneMid', 'stoneDark', 384, 330, 644, 47, 4);
    cone(384, 212, 320, 54, 'banner', 'shadow');
    merlons([352, 373, 394, 415], 298, 334, 'stoneLight', 'l', 6);

    // ── Right front tower ──
    fillCylinder('stoneLight', 'stoneMid', 'stoneDark', 704, 318, 640, 45, 4);
    cone(704, 198, 308, 52, 'banner', 'shadow');
    merlons([673, 694, 715, 736], 288, 322, 'stoneLight', 'l', 6);

    // Corbel shadows under the battlements.
    setBrush('shadow', 'm');
    stroke([[517, 218], [553, 222], [589, 218]]);
    stroke([[350, 340], [384, 344], [418, 340]]);
    stroke([[670, 328], [704, 332], [738, 328]]);

    // ── Painted stone courses ──
    setBrush('stoneMid', 'm');
    for (let r = 0; r < 8; r += 1) {
      const y = 362 + r * 29;
      const offset = (r % 2) * 21;
      for (let c = 0; c < 4; c += 1) {
        const x = 448 + offset + c * 48;
        if (x + 20 > 654) continue;
        stroke([[x, y], [x + 20, y + 0.7]]);
      }
    }
    for (const tower of [[553, 252, 26, 1], [384, 376, 30, 4], [704, 366, 28, 4]]) {
      const [cx, startY, halfSpan, rows] = tower;
      for (let r = 0; r < rows; r += 1) {
        const y = startY + r * 44;
        if (y > 610) break;
        stroke([[cx - halfSpan, y], [cx - halfSpan + 15, y + 0.5]]);
        stroke([[cx + 3, y + 2], [cx + halfSpan, y + 1.4]]);
      }
    }
    setBrush('stoneDark', 'm');
    for (let r = 0; r < 5; r += 1) {
      const v = 0.18 + r * 0.16;
      for (let c = 0; c < 3; c += 1) {
        const u = 0.14 + c * 0.27;
        const base = mix(mix([666, 326], [666, 604], v), mix([770, 288], [770, 566], v), u);
        stroke([[base[0], base[1]], [base[0] + 17, base[1] - 6]]);
      }
    }

    // ── Arched windows with warm lantern light ──
    const windows = [
      SLIT(553, 236, 44),
      SLIT(493, 426, 50),
      SLIT(613, 426, 50),
      SLIT(384, 394, 46),
      SLIT(704, 384, 44),
      SLIT(716, 402, 36),
    ];
    setBrush('shadow', 'l');
    for (const [x, top, height] of windows) stroke([[x, top + 8], [x, top + height]]);
    setBrush('ink', 'm');
    for (const [x, top, height] of windows) stroke([[x, top + 12], [x, top + height - 4]]);
    setBrush('gold', 'm');
    for (const [x, top, height] of windows) stroke([[x, top + 18], [x, top + height - 10]]);
    setBrush('whitePiece', 's');
    for (const [x, top, height] of windows) stroke([[x - 8, top + height + 3], [x + 8, top + height + 3]]);

    // ── Gatehouse arch, portcullis and warm hearth glow ──
    const gx = 553;
    const gTop = 486;
    const gSpring = 528;
    const gBase = 596;
    const gr = 41;
    setBrush('shadow', 'xl');
    for (let i = 0; i < 8; i += 1) {
      const y = gTop + 15 + ((gBase - 13 - (gTop + 15)) * i) / 7;
      const half = y < gSpring ? Math.sqrt(Math.max(0, gr * gr - (y - gSpring) * (y - gSpring))) : gr;
      const inset = Math.min(10, half * 0.5);
      stroke([[gx - half + inset, y], [gx, y + 0.8], [gx + half - inset, y]]);
    }
    setBrush('stoneDark', 'm');
    for (const dx of [-24, -12, 0, 12, 24]) {
      const archY = gSpring - Math.sqrt(Math.max(0, (gr - 6) * (gr - 6) - dx * dx));
      stroke([[gx + dx, Math.max(gTop + 9, archY + 2)], [gx + dx, gBase - 11]]);
    }
    for (const y of [gSpring + 10, gSpring + 36]) {
      stroke([[gx - gr + 8, y], [gx, y + 2], [gx + gr - 8, y]]);
    }
    setBrush('gold', 'm');
    stroke([[gx - 17, gBase - 14], [gx - 12, gBase - 28]]);
    stroke([[gx + 17, gBase - 14], [gx + 12, gBase - 28]]);
    setBrush('gold', 'l');
    stroke([[gx - 24, gBase - 8], [gx + 24, gBase - 8]]);
    const arc = [];
    for (let i = 0; i <= 9; i += 1) {
      const a = Math.PI + (Math.PI * i) / 9;
      arc.push([gx + (gr + 8) * Math.cos(a), gSpring + (gr + 8) * Math.sin(a)]);
    }
    setBrush('stoneMid', 'l');
    stroke(arc, 0, true);
    stroke([[gx - gr - 8, gSpring], [gx - gr - 8, gBase - 4]]);
    stroke([[gx + gr + 8, gSpring], [gx + gr + 8, gBase - 4]]);
    setBrush('whitePiece', 'm');
    stroke(arc.slice(0, 5), 0, true);
    setBrush('gold', 's');
    stroke([[gx, gTop - 3], [gx, gTop + 9]]);

    // ── Ink outlines to crisp the forms ──
    setBrush('ink', 'm');
    const splitLine = (pts) => { for (let i = 0; i < pts.length - 1; i += 1) stroke([pts[i], pts[i + 1]], 3); };
    // Front battlements zigzag.
    const zig = [[434, 326], [434, 290], [460, 290], [460, 326], [472, 326], [472, 290], [498, 290], [498, 326], [510, 326], [510, 290], [536, 290], [536, 326], [548, 326], [548, 290], [574, 290], [574, 326], [586, 326], [586, 290], [612, 290], [612, 326], [624, 326], [624, 290], [650, 290], [650, 326], [666, 326]];
    for (let i = 0; i < zig.length - 1; i += 1) stroke([zig[i], zig[i + 1]], 4);
    stroke([[434, 326], [434, 604]]);
    stroke([[434, 604], [666, 604]]);
    splitLine([[666, 604], [770, 566], [770, 288]]);
    // Left tower.
    splitLine([[338, 634], [333, 486], [339, 336]]);
    splitLine([[430, 636], [434, 486], [429, 336]]);
    stroke([[384, 212], [330, 320]]);
    stroke([[384, 212], [438, 320]]);
    // Right tower.
    splitLine([[660, 630], [656, 476], [661, 324]]);
    splitLine([[748, 632], [752, 476], [747, 324]]);
    stroke([[704, 198], [652, 308]]);
    stroke([[704, 198], [756, 308]]);
    // Central spire.
    stroke([[553, 84], [500, 196]]);
    stroke([[553, 84], [606, 196]]);

    // ── Flags ──
    function flag(x, apexY, poleHeight, color) {
      setBrush('ink', 'm');
      stroke([[x, apexY + 5], [x, apexY - poleHeight]]);
      setBrush(color === 'gold' ? 'whitePiece' : 'gold', 'm');
      stroke([[x, apexY - poleHeight], [x + 0.5, apexY - poleHeight + 0.4]]);
      setBrush(color, 'l');
      const top = apexY - poleHeight + 10;
      stroke([[x, top], [x + 31, top + 5]]);
      stroke([[x, top + 10], [x + 23, top + 14]]);
      stroke([[x, top + 20], [x + 12, top + 22]]);
    }
    flag(553, 84, 42, 'banner');
    flag(384, 212, 33, 'gold');
    flag(704, 198, 33, 'gold');

    return { variant: 'castle3d', stage: { left: p.stageRect.left, top: p.stageRect.top, width: W, height: H }, actions: p.actions };
  }

  // ─── Emerald dragon with storm wings and ember breath, brush only ──────

  function planDragon() {
    const p = makePlanBuilder();
    p.reset();
    const k = Math.min(W / 1120, H / 758);
    const ox = (W - 1120 * k) / 2;
    const oy = (H - 758 * k) / 2;
    const map = (x, y) => [ox + x * k, oy + y * k];
    const stroke = (points, pauseMs = 0, precise = false) => {
      p.strokeCanvas(points.map(([x, y]) => map(x, y)), pauseMs, precise);
    };
    const setBrush = (color, size) => {
      p.tool('brush');
      p.color(color);
      p.size(size);
    };

    function smooth(points, per = 3) {
      if (points.length < 3) return points.slice();
      const out = [];
      const ext = [points[0], ...points, points[points.length - 1]];
      for (let i = 1; i < ext.length - 2; i += 1) {
        const p0 = ext[i - 1];
        const p1 = ext[i];
        const p2 = ext[i + 1];
        const p3 = ext[i + 2];
        for (let j = 0; j < per; j += 1) {
          const t = j / per;
          const t2 = t * t;
          const t3 = t2 * t;
          out.push([
            0.5 * (2 * p1[0] + (-p0[0] + p2[0]) * t + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2 + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3),
            0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * t + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2 + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3),
          ]);
        }
      }
      out.push(points[points.length - 1]);
      return out;
    }

    const offset = (points, dx, dy) => points.map(([x, y]) => [x + dx, y + dy]);
    const curve = (ctrl, color, size, dx = 0, dy = 0, per = 3) => {
      setBrush(color, size);
      stroke(offset(smooth(ctrl, per), dx, dy));
    };
    const line = (points, color, size, pauseMs = 0) => {
      setBrush(color, size);
      stroke(points, pauseMs);
    };

    function scanFill(points, color, size = 'xl', gap = 15, cap = 10) {
      setBrush(color, size);
      let minY = Infinity;
      let maxY = -Infinity;
      for (const [, y] of points) {
        minY = Math.min(minY, y);
        maxY = Math.max(maxY, y);
      }
      let row = 0;
      for (let y = minY + cap * 0.7; y <= maxY - cap * 0.5; y += gap) {
        const xs = [];
        for (let i = 0; i < points.length; i += 1) {
          const a = points[i];
          const b = points[(i + 1) % points.length];
          if ((a[1] <= y && b[1] > y) || (b[1] <= y && a[1] > y)) {
            xs.push(a[0] + ((y - a[1]) / (b[1] - a[1])) * (b[0] - a[0]));
          }
        }
        xs.sort((a, b) => a - b);
        for (let i = 0; i + 1 < xs.length; i += 2) {
          const xa = xs[i];
          const xb = xs[i + 1];
          const span = xb - xa;
          if (span < 6) continue;
          const inset = Math.min(cap, span * 0.3);
          const wobble = Math.sin(row * 2.7 + i * 1.3) * 1.1;
          const mid = [(xa + xb) / 2, y + wobble];
          if (span > 2 * inset + 18) stroke([[xa + inset, y], mid, [xb - inset, y]]);
          else stroke([[xa + inset, y], [xb - inset, y]]);
        }
        row += 1;
      }
    }

    function edgeOutline(points, color, size, pauseMs = 1) {
      setBrush(color, size);
      for (let i = 0; i < points.length; i += 1) {
        stroke([points[i], points[(i + 1) % points.length]], pauseMs);
      }
    }

    // ── Far wing (behind the body) ──
    const farWing = [
      [600, 350], [550, 250], [485, 165], [452, 148], [300, 86],
      [352, 168], [276, 212], [352, 248], [315, 318], [398, 312],
      [418, 372], [560, 402],
    ];
    scanFill(farWing, 'banner', 'xl', 15, 10);
    line([[548, 372], [500, 344], [446, 330], [392, 326]], 'ink', 'l');
    line([[478, 292], [430, 286], [382, 292]], 'ink', 'm');
    line([[505, 225], [440, 168], [368, 120]], 'ember', 'm');
    // Far wing bones and edge.
    curve([[600, 350], [550, 250], [485, 165], [452, 148]], 'ink', 'l', 0, 0, 2);
    curve([[452, 148], [402, 120], [350, 100], [300, 86]], 'ink', 'm', 0, 0, 2);
    curve([[452, 148], [394, 182], [334, 202], [276, 212]], 'ink', 'm', 0, 0, 2);
    curve([[452, 148], [412, 228], [360, 286], [315, 318]], 'ink', 'm', 0, 0, 2);
    curve([[452, 148], [448, 258], [432, 330], [418, 372]], 'ink', 'm', 0, 0, 2);
    edgeOutline(farWing.slice(1), 'ink', 's', 0);

    // ── Near wing ──
    const nearWing = [
      [620, 352], [686, 252], [748, 168], [782, 146], [928, 92],
      [878, 178], [952, 208], [876, 250], [906, 318], [824, 300],
      [792, 368], [650, 398],
    ];
    scanFill(nearWing, 'banner', 'xl', 15, 10);
    // Ember glow across the upper membrane.
    line([[692, 286], [752, 230], [820, 190], [886, 158]], 'ember', 'l');
    line([[770, 276], [832, 244], [892, 224]], 'ember', 'l');
    line([[834, 296], [866, 262], [902, 252]], 'gold', 'm');
    // Shade the lower membrane.
    line([[660, 380], [724, 356], [790, 336]], 'ink', 'l');
    line([[800, 312], [840, 286], [876, 254]], 'ink', 'm');
    // Wing arm, finger bones and hooked claw.
    curve([[620, 352], [686, 252], [748, 168], [782, 146]], 'ink', 'l', 0, 0, 2);
    curve([[782, 146], [802, 124], [870, 102], [928, 92]], 'ink', 'm', 0, 0, 2);
    curve([[782, 146], [832, 158], [900, 178], [952, 208]], 'ink', 'm', 0, 0, 2);
    curve([[782, 146], [808, 204], [864, 254], [906, 318]], 'ink', 'm', 0, 0, 2);
    curve([[782, 146], [786, 240], [792, 312], [792, 368]], 'ink', 'm', 0, 0, 2);
    curve([[782, 146], [776, 128], [766, 110]], 'gold', 'm', 0, 0, 2);
    edgeOutline(nearWing.slice(1), 'ink', 's', 0);

    // ── Tail, curling up on the left ──
    curve([[470, 452], [408, 464], [346, 456], [298, 432]], 'emeraldDark', 'xl', 0, 10, 2);
    curve([[470, 452], [408, 462], [346, 456], [298, 432]], 'emerald', 'xl', 0, -2, 2);
    curve([[470, 444], [408, 452], [346, 446], [298, 424]], 'stoneLight', 's', 0, -8, 2);
    curve([[300, 432], [258, 405], [222, 362], [202, 306], [216, 266]], 'emeraldDark', 'l', 2, 6, 2);
    curve([[300, 430], [258, 402], [222, 360], [202, 306], [216, 266]], 'emerald', 'l', -1, -2, 2);
    curve([[300, 422], [258, 396], [224, 354], [206, 304]], 'stoneLight', 's', 0, -6, 2);
    curve([[216, 266], [238, 250], [262, 252], [278, 270]], 'emerald', 'm', 0, 0, 2);
    curve([[268, 258], [290, 240], [310, 244]], 'gold', 'l', 0, 0, 2);
    curve([[266, 264], [288, 274], [304, 290]], 'ember', 'l', 0, 0, 2);

    // Tail spines.
    for (const [x, y, dx, dy] of [[438, 432, 12, -24], [382, 432, 10, -26], [326, 412, 4, -26], [272, 378, -8, -24], [232, 330, -18, -16], [210, 282, -22, -8]]) {
      line([[x, y], [x + dx, y + dy]], 'gold', 'm', 0);
    }

    // ── Neck ──
    const neck = [[690, 382], [706, 344], [726, 302], [750, 268], [782, 248], [812, 244]];
    curve(neck, 'emeraldDark', 'xl', 8, 8, 3);
    curve(neck, 'emerald', 'xl', -4, -2, 3);
    curve(neck, 'emerald', 'xl', -14, -10, 3);
    curve([[692, 362], [710, 324], [732, 286], [756, 258]], 'stoneLight', 'l', 0, -6, 3);
    // Throat plates and mane spines.
    for (const [x, y, dx, dy] of [[704, 352, 16, 10], [718, 320, 16, 10], [736, 288, 16, 10], [758, 264, 14, 12], [782, 248, 12, 14]]) {
      line([[x, y], [x + dx, y + dy]], 'gold', 'l', 0);
    }
    for (const [x, y, dx, dy] of [[708, 322, -26, -4], [726, 288, -26, -8], [750, 260, -22, -14], [780, 242, -18, -18]]) {
      line([[x, y], [x + dx, y + dy]], 'gold', 'm', 0);
    }

    // ── Body ──
    const body = [[690, 378], [640, 406], [585, 428], [525, 446], [470, 454]];
    curve(body, 'emeraldDark', 'xl', 0, 30, 3);
    curve(body, 'emeraldDark', 'xl', 0, 14, 3);
    curve(body, 'emerald', 'xl', 0, -2, 3);
    curve(body, 'emerald', 'xl', 0, -18, 3);
    curve([[676, 366], [624, 388], [566, 406], [510, 420]], 'stoneLight', 'l', 0, -4, 3);
    // Golden belly plates.
    for (const [x, y] of [[650, 432], [610, 450], [568, 462], [526, 476], [486, 482]]) {
      line([[x, y], [x - 14, y + 16]], 'gold', 'l', 0);
    }
    // Dorsal spines along back and shoulders.
    for (const [x, y, dx, dy] of [[656, 388, -16, -26], [606, 406, -18, -26], [552, 420, -18, -24], [500, 432, -16, -22], [676, 400, 14, -24]]) {
      line([[x, y], [x + dx, y + dy]], 'gold', 'm', 0);
    }

    // ── Legs and claws ──
    const farHind = [[476, 470], [458, 524], [464, 570], [492, 596]];
    curve(farHind, 'emeraldDark', 'l', 4, 4, 2);
    line([[492, 596], [524, 610]], 'gold', 'm');
    line([[488, 600], [516, 620]], 'gold', 'm');
    const nearHind = [[518, 468], [514, 520], [536, 566], [566, 590]];
    curve(nearHind, 'emeraldDark', 'xl', 8, 4, 2);
    curve(nearHind, 'emerald', 'xl', -4, -2, 2);
    curve([[508, 490], [508, 530], [526, 564]], 'stoneLight', 'm', 0, 0, 2);
    line([[566, 590], [596, 604]], 'gold', 'l');
    line([[568, 600], [590, 620]], 'gold', 'l');
    line([[554, 604], [570, 624]], 'gold', 'm');
    const foreLeg = [[674, 404], [702, 446], [730, 490], [746, 524]];
    curve(foreLeg, 'emeraldDark', 'xl', 8, 4, 2);
    curve(foreLeg, 'emerald', 'xl', -4, -2, 2);
    curve([[666, 414], [692, 448], [716, 482]], 'stoneLight', 'm', 0, -4, 2);
    line([[746, 524], [780, 540]], 'gold', 'l');
    line([[750, 534], [774, 556]], 'gold', 'l');
    line([[742, 538], [758, 560]], 'gold', 'm');

    // ── Head ──
    // Open mouth interior.
    scanFill([[856, 250], [898, 256], [912, 272], [888, 284], [860, 270]], 'ink', 'm', 8, 4);
    // Lower jaw.
    curve([[836, 262], [860, 280], [888, 290], [908, 278]], 'emeraldDark', 'l', 0, 5, 2);
    curve([[836, 262], [860, 280], [888, 290], [908, 278]], 'emerald', 'l', 0, 0, 2);
    // Skull and upper snout.
    const skull = [[796, 246], [830, 236], [862, 240], [902, 252]];
    curve(skull, 'emeraldDark', 'xl', 4, 8, 3);
    curve(skull, 'emerald', 'xl', 0, 0, 3);
    curve([[806, 232], [838, 226], [872, 232], [900, 244]], 'stoneLight', 'l', 0, 0, 3);
    line([[896, 246], [900, 248]], 'ink', 's', 0);
    // Teeth.
    for (const x of [872, 884, 895]) {
      line([[x, 255], [x, 265]], 'whitePiece', 'm', 0);
    }
    line([[870, 272], [870, 262]], 'whitePiece', 'm', 0);
    line([[884, 280], [884, 268]], 'whitePiece', 'm', 0);
    // Glowing eye and brow.
    line([[824, 236], [832, 240], [838, 238]], 'gold', 'l', 0);
    line([[834, 238], [836, 240]], 'ink', 's', 0);
    line([[818, 228], [840, 232]], 'ink', 'm', 0);
    // Swept-back horns.
    curve([[818, 228], [788, 202], [756, 182], [724, 176]], 'gold', 'l', 0, 0, 3);
    curve([[806, 224], [780, 200], [754, 186], [734, 182]], 'cream', 'm', 0, 0, 3);
    curve([[800, 228], [770, 212], [744, 202]], 'gold', 'm', 0, 0, 2);
    // Cheek frill and crest spikes.
    for (const [x, y, ex, ey] of [[806, 252, -34, 10], [810, 266, -30, 24], [820, 280, -20, 28]]) {
      curve([[x, y], [x + ex / 2, y + ey / 2 - 3], [x + ex, y + ey]], 'gold', 'm', 0, 0, 2);
    }
    line([[846, 226], [852, 206]], 'ember', 'm', 0);
    line([[862, 228], [874, 212]], 'ember', 'm', 0);
    line([[878, 236], [894, 224]], 'ember', 'm', 0);

    // ── Breath of fire and embers ──
    curve([[898, 270], [940, 260], [976, 278], [1012, 268], [1048, 286], [1085, 274]], 'ember', 'xl', 0, 0, 3);
    curve([[916, 260], [948, 234], [985, 226], [1018, 204], [1048, 198]], 'ember', 'l', 0, 0, 3);
    curve([[908, 278], [950, 300], [990, 302], [1022, 324], [1052, 322]], 'ember', 'l', 0, 0, 3);
    curve([[902, 270], [942, 268], [974, 276], [1004, 270], [1034, 282]], 'gold', 'l', 0, 0, 3);
    curve([[926, 270], [954, 288], [982, 284], [1008, 296]], 'gold', 'm', 0, 0, 3);
    curve([[938, 254], [964, 242], [988, 246]], 'gold', 'm', 0, 0, 2);
    curve([[904, 270], [930, 268], [952, 266]], 'whitePiece', 'm', 0, 0, 2);
    line([[1000, 248], [1024, 254], [1042, 242]], 'ember', 'm', 0);
    line([[1004, 306], [1030, 312], [1046, 300]], 'ember', 'm', 0);
    for (const [x, y, dx, dy, c] of [[1060, 232, 5, -12, 'ember'], [1088, 296, 4, -10, 'ember'], [1046, 178, 5, -8, 'gold'], [1094, 254, 5, -8, 'gold'], [1074, 338, 4, -10, 'ember'], [978, 172, 4, -8, 'ember'], [1010, 354, 5, 8, 'gold']]) {
      line([[x, y], [x + dx, y + dy]], c, 'm', 0);
    }

    return { variant: 'dragon', stage: { left: p.stageRect.left, top: p.stageRect.top, width: W, height: H }, actions: p.actions };
  }

  window.__makiPlan = function planFor(variant) {
    if (variant === 'dragon') return JSON.stringify(planDragon());
    if (variant === 'castle3d') return JSON.stringify(planCastle3D());
    return JSON.stringify(variant === '2d' ? plan2D() : plan3D());
  };

  window.__makiDone = function markDone(actions, ms) {
    finishedSummary = `Live paint · ${actions} actions · ${(ms / 1000).toFixed(1)} s`;
    setStatus(finishedSummary);
  };

  window.addEventListener('resize', () => {
    const previous = [W, H];
    resize();
    if (previewVariant) {
      renderPreview();
    } else if (W !== previous[0] || H !== previous[1]) {
      setStatus('Canvas resized');
    }
  });

  function simulatePlan(plan) {
    const stageRect = stage.getBoundingClientRect();
    let tool = state.tool;
    let brushColor = state.color;
    let brushWidth = BRUSH_WIDTH[state.size] || 7;
    for (const action of plan.actions || []) {
      if (action.kind === 'click') {
        const el = document.elementFromPoint(action.x, action.y);
        if (!el) continue;
        if (el.dataset.action === 'clear') {
          fillPaper();
        } else if (el.dataset.tool) {
          tool = el.dataset.tool;
        } else if (el.dataset.color) {
          brushColor = COLORS[el.dataset.color] || brushColor;
        } else if (el.dataset.size) {
          brushWidth = BRUSH_WIDTH[el.dataset.size] || brushWidth;
        }
      } else if (action.kind === 'drag' && tool === 'brush') {
        baseCtx.save();
        baseCtx.strokeStyle = brushColor;
        baseCtx.lineWidth = brushWidth;
        baseCtx.lineCap = 'round';
        baseCtx.lineJoin = 'round';
        baseCtx.beginPath();
        action.points.forEach(([sx, sy], index) => {
          const x = sx - stageRect.left;
          const y = sy - stageRect.top;
          if (index === 0) baseCtx.moveTo(x, y);
          else baseCtx.lineTo(x, y);
        });
        baseCtx.stroke();
        baseCtx.restore();
      }
    }
  }

  function renderPreview() {
    try {
      const plan = JSON.parse(window.__makiPlan(previewVariant));
      simulatePlan(plan);
      setStatus(`Preview · ${plan.variant} · ${plan.actions.length} actions`);
    } catch (error) {
      setStatus(`Preview error: ${error && error.message ? error.message : error}`);
    }
  }

  resize();
  if (previewVariant) {
    renderPreview();
  } else if (bridge) {
    bridge.invoke('maki:canvas-ready', {}).catch(() => {});
  } else {
    setStatus('Preview mode');
  }
})();
