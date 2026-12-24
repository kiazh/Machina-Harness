'use strict';

(() => {
  const bridge = window.maki || {
    platform: 'darwin',
    invoke: async () => ({ display: { x: 0, y: 0, width: 1440, height: 900, scaleFactor: 1 } }),
    onOverlayCommand: () => {},
    onPointer: () => {},
  };

  const C = {
    ink: '#0b0d11',
    inkSoft: '#171b22',
    paper: '#f5f2eb',
    paperDim: '#c9c4b9',
    clay: '#9aa3b2',
    vermilion: '#ff6b45',
    vermilionDeep: '#d9512e',
    moss: '#9fb7a0',
    woodLight: '#d9d6cf',
    woodDark: '#2a303b',
    frame: '#0c0f15',
    boardInk: '#080a0e',
  };

  const SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif';
  const MONO = 'ui-monospace, "SF Mono", "Cascadia Mono", Menlo, Consolas, monospace';

  const state = {
    platform: bridge.platform || 'darwin',
    display: { x: 0, y: 0, width: 1440, height: 900, scaleFactor: 2 },
    reducedMotion: false,
    pointer: { x: 0, y: 0 },
    artworks: [],
    sketchActive: false,
    sketchStart: 0,
    sketchEnd: 0,
    ripples: [],
    particles: [],
    dragging: false,
    mood: 'rest',
    activeText: '',
  };

  const orb = {
    x: 0,
    y: 0,
    vx: 0,
    vy: 0,
    alpha: 0,
    alphaTarget: 0,
    radius: 16,
    visible: false,
    move: null,
    mode: 'pointer',
    lookX: 0,
    lookY: 0,
    blink: 0,
    nextBlink: 2600,
    lastTick: 0,
    trail: [],
    squash: 0,
    home: { x: 0, y: 0 },
  };

  let canvas;
  let ctx;
  let W = 0;
  let H = 0;
  let dpr = 1;
  let raf = null;
  let lastFrame = 0;

  function clamp(value, minimum, maximum) {
    return Math.min(maximum, Math.max(minimum, value));
  }

  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  function easeInOutCubic(t) {
    const x = clamp(t, 0, 1);
    return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2;
  }

  function easeOutCubic(t) {
    return 1 - Math.pow(1 - clamp(t, 0, 1), 3);
  }

  function easeOutQuint(t) {
    return 1 - Math.pow(1 - clamp(t, 0, 1), 5);
  }

  function ack(ackId, extra = {}) {
    if (!ackId) return;
    Promise.resolve(bridge.invoke('maki:overlay-ack', { id: ackId, ...extra })).catch(() => {});
  }

  function schedule(delay = 0) {
    if (raf !== null) return;
    if (delay > 0) {
      raf = requestAnimationFrame((now) => {
        raf = null;
        frame(now);
      });
    } else {
      raf = requestAnimationFrame(frame);
    }
  }

  function resize() {
    canvas = document.getElementById('stage');
    ctx = canvas.getContext('2d');
    W = window.innerWidth || state.display.width;
    H = window.innerHeight || state.display.height;
    dpr = Math.min(3, window.devicePixelRatio || 1);
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(H * dpr);
    canvas.style.width = `${W}px`;
    canvas.style.height = `${H}px`;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    orb.home = { x: W / 2, y: state.platform === 'darwin' ? 24 : 26 };
    if (!orb.visible) {
      orb.x = orb.home.x;
      orb.y = orb.home.y;
    }
    draw(performance.now());
  }

  function isAnimating(now) {
    if (orb.visible || orb.alpha > 0.01 || orb.alphaTarget > 0) return true;
    if (orb.move || state.sketchActive) return true;
    if (state.ripples.length || state.particles.length) return true;
    if (orb.trail.length) return true;
    return false;
  }

  function frame(now) {
    raf = null;
    const dt = clamp((now - (lastFrame || now)) / 1000, 0, 0.05);
    lastFrame = now;
    update(now, dt);
    draw(now);
    if (isAnimating(now)) schedule();
  }

  // ─── Orb ───────────────────────────────────────────────────────────────

  function showOrb(x, y, alpha = 1) {
    if (!orb.visible) {
      const start = orb.alpha > 0.05 ? { x: orb.x, y: orb.y } : orb.home;
      orb.x = start.x;
      orb.y = start.y;
    }
    orb.visible = true;
    orb.alphaTarget = alpha;
    orb.alpha = Math.max(orb.alpha, 0.02);
    if (typeof x === 'number' && typeof y === 'number') {
      orb.x = x;
      orb.y = y;
    }
    schedule();
  }

  function beginMove(cmd) {
    const targetX = Number(cmd.x) || 0;
    const targetY = Number(cmd.y) || 0;
    const startX = orb.visible && orb.alpha > 0.05 ? orb.x : orb.home.x;
    const startY = orb.visible && orb.alpha > 0.05 ? orb.y : orb.home.y;
    const distance = Math.hypot(targetX - startX, targetY - startY);
    const defaultDuration = clamp(distance * 0.7, 200, 680);
    const duration = state.reducedMotion ? 0 : Number.isFinite(cmd.duration) ? Math.max(0, cmd.duration) : defaultDuration;
    let arc = Number(cmd.arc);
    if (!Number.isFinite(arc)) {
      const sign = Math.sin((startX + targetX) * 0.013 + (startY + targetY) * 0.007) >= 0 ? 1 : -1;
      arc = distance > 130 ? Math.min(46, distance * 0.075) * sign : 0;
    }
    showOrb(startX, startY, 1);
    orb.x = startX;
    orb.y = startY;
    orb.move = {
      sx: startX,
      sy: startY,
      tx: targetX,
      ty: targetY,
      start: performance.now(),
      duration,
      arc,
      ackId: cmd.ackId,
    };
    if (duration === 0) {
      finishMove();
    }
    schedule();
  }

  function finishMove() {
    const move = orb.move;
    if (!move) return;
    orb.move = null;
    orb.x = move.tx;
    orb.y = move.ty;
    orb.squash = 0.32;
    ack(move.ackId);
    schedule();
  }

  function hideOrb(immediate = false) {
    orb.visible = false;
    orb.move = null;
    orb.alphaTarget = 0;
    if (immediate || state.reducedMotion) orb.alpha = 0;
    schedule();
  }

  function handleMove(move, now) {
    const elapsed = now - move.start;
    const t = move.duration <= 0 ? 1 : clamp(elapsed / move.duration, 0, 1);
    const eased = easeInOutCubic(t);
    const dx = move.tx - move.sx;
    const dy = move.ty - move.sy;
    const length = Math.hypot(dx, dy) || 1;
    const normalX = -dy / length;
    const normalY = dx / length;
    const arcOffset = move.arc * Math.sin(Math.PI * eased);
    const nx = move.sx + dx * eased + normalX * arcOffset;
    const ny = move.sy + dy * eased + normalY * arcOffset;
    orb.vx = (nx - orb.x) / 0.016;
    orb.vy = (ny - orb.y) / 0.016;
    orb.x = nx;
    orb.y = ny;
    if (t >= 1) finishMove();
  }

  function drawOrb(ctx, now) {
    if (orb.alpha <= 0.01) return;
    const pointerDx = state.pointer.x - orb.x;
    const pointerDy = state.pointer.y - orb.y;
    const pointerDistance = Math.hypot(pointerDx, pointerDy) || 1;
    const gazeStrength = clamp(pointerDistance / 260, 0, 1) * 0.25;
    const targetLookX = (pointerDx / pointerDistance) * gazeStrength;
    const targetLookY = (pointerDy / pointerDistance) * gazeStrength;
    orb.lookX += (targetLookX - orb.lookX) * 0.18;
    orb.lookY += (targetLookY - orb.lookY) * 0.18;

    // Blink rhythm.
    const nowMs = now || performance.now();
    if (nowMs > orb.nextBlink) {
      orb.blink = 1;
      orb.nextBlink = nowMs + 2600 + Math.random() * 3600;
    }
    if (orb.blink > 0) orb.blink = Math.max(0, orb.blink - 0.12);

    // Trail.
    for (const point of orb.trail) point.life = (point.life || 0) + 0.035;
    orb.trail = orb.trail.filter((point) => point.life < 1).slice(-24);
    const moving = Boolean(orb.move) || Boolean(state.sketchActive && nowMs >= state.sketchStart && nowMs <= state.sketchEnd);
    if (moving) {
      const last = orb.trail[orb.trail.length - 1];
      if (!last || Math.hypot(last.x - orb.x, last.y - orb.y) > 3) {
        orb.trail.push({ x: orb.x, y: orb.y, life: 0 });
      }
    }
    if (orb.trail.length > 1) {
      ctx.save();
      ctx.lineCap = 'round';
      for (let i = 1; i < orb.trail.length; i += 1) {
        const a = orb.trail[i - 1];
        const b = orb.trail[i];
        const age = clamp(1 - (b.life || 0), 0, 1);
        ctx.strokeStyle = `rgba(242, 107, 67, ${0.28 * age})`;
        ctx.lineWidth = 1.8 * age;
        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
      }
      for (const point of orb.trail) {
        const age = clamp(1 - (point.life || 0), 0, 1);
        if (age < 0.15) continue;
        ctx.fillStyle = `rgba(242, 107, 67, ${0.34 * age})`;
        ctx.beginPath();
        ctx.arc(point.x, point.y, 1.2 + age * 1.6, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    const radius = orb.radius;
    const speed = Math.hypot(orb.vx, orb.vy);
    orb.vx *= 0.92;
    orb.vy *= 0.92;
    const stretch = clamp(speed / 2200, 0, 0.16);
    const squish = orb.squash;
    orb.squash *= 0.82;
    const sx = 1 + stretch - squish * 0.35;
    const sy = 1 - stretch * 0.55 + squish * 0.3;

    ctx.save();
    ctx.globalAlpha = orb.alpha;
    ctx.translate(orb.x, orb.y);
    ctx.scale(sx, sy);

    // Lift shadow.
    ctx.save();
    ctx.fillStyle = 'rgba(13, 10, 8, 0.34)';
    ctx.filter = 'blur(8px)';
    ctx.beginPath();
    ctx.ellipse(0, radius * 0.72, radius * 0.95, radius * 0.42, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    // Porcelain disc.
    ctx.beginPath();
    ctx.arc(0, 0, radius, 0, Math.PI * 2);
    ctx.fillStyle = C.paper;
    ctx.fill();
    ctx.lineWidth = 1.1;
    ctx.strokeStyle = 'rgba(23, 18, 15, 0.55)';
    ctx.stroke();

    // The tiniest rim light to keep it from feeling flat on bright windows.
    const rim = ctx.createLinearGradient(-radius, -radius, radius, radius);
    rim.addColorStop(0, 'rgba(255, 250, 238, 0.55)');
    rim.addColorStop(0.55, 'rgba(244, 235, 221, 0)');
    rim.addColorStop(1, 'rgba(23, 18, 15, 0.12)');
    ctx.beginPath();
    ctx.arc(0, 0, radius - 0.8, 0, Math.PI * 2);
    ctx.fillStyle = rim;
    ctx.fill();

    // Two capsule eyes, exactly the old porcelain face.
    const blinkScale = orb.blink > 0.55 ? 0.24 : orb.blink > 0.25 ? 0.58 : 1;
    const eyeWidth = radius * 0.20;
    const eyeHeight = radius * 0.48 * blinkScale;
    const eyeSpread = radius * 0.31;
    const eyeY = -radius * 0.03 + orb.lookY * radius * 1.1;
    ctx.fillStyle = '#14110f';
    for (const side of [-1, 1]) {
      const ex = side * eyeSpread + orb.lookX * radius * 0.9;
      ctx.beginPath();
      const r = eyeWidth / 2;
      ctx.roundRect(ex - eyeWidth / 2, eyeY - eyeHeight / 2, eyeWidth, eyeHeight, r);
      ctx.fill();
    }

    // When drawing, the orb becomes a nib.
    if (orb.mode === 'pen') {
      ctx.beginPath();
      ctx.moveTo(-radius * 0.18, radius * 0.62);
      ctx.lineTo(radius * 0.22, radius * 0.62);
      ctx.lineTo(radius * 0.08, radius * 1.18);
      ctx.closePath();
      ctx.fillStyle = C.vermilion;
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = C.ink;
      ctx.stroke();
    }
    ctx.restore();
  }

  // ─── Ink artwork builders ─────────────────────────────────────────────

  function pointFromNormalized(x, y) {
    return { x: clamp(x, -0.1, 1.1) * W, y: clamp(y, -0.1, 1.1) * H };
  }

  function polylineLength(points) {
    let total = 0;
    for (let i = 1; i < points.length; i += 1) {
      total += Math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y);
    }
    return total;
  }

  // Resample a hard geometric path into a slightly breathing centerline. The
  // wobble fades to zero at both ends so corners still meet cleanly, while long
  // straight lines get a quiet hand-drawn bow instead of looking ruled.
  function organicPolyline(points, seed = 0) {
    if (!points || points.length < 2) return [];
    const dense = [];
    for (let i = 1; i < points.length; i += 1) {
      const a = points[i - 1];
      const b = points[i];
      const length = Math.hypot(b.x - a.x, b.y - a.y);
      if (length < 0.01) continue;
      const steps = Math.max(1, Math.ceil(length / 9));
      for (let s = 0; s < steps; s += 1) {
        const t = s / steps;
        dense.push({ x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t });
      }
    }
    dense.push({ ...points[points.length - 1] });
    if (dense.length < 2) return dense;
    const cumulative = [0];
    for (let i = 1; i < dense.length; i += 1) {
      cumulative.push(cumulative[i - 1] + Math.hypot(dense[i].x - dense[i - 1].x, dense[i].y - dense[i - 1].y));
    }
    const total = cumulative[cumulative.length - 1] || 1;
    const wobble = clamp(total * 0.0045, 0.5, 2.6);
    return dense.map((point, index) => {
      const u = cumulative[index] / total;
      const prev = dense[Math.max(0, index - 1)];
      const next = dense[Math.min(dense.length - 1, index + 1)];
      const tx = next.x - prev.x;
      const ty = next.y - prev.y;
      const tl = Math.hypot(tx, ty) || 1;
      const nx = -ty / tl;
      const ny = tx / tl;
      const envelope = Math.sin(Math.PI * clamp(u, 0, 1));
      const wave =
        Math.sin(u * Math.PI * 3.1 + seed * 1.7) * 0.62 +
        Math.sin(u * Math.PI * 8.3 + seed * 0.73) * 0.38;
      const offset = wave * wobble * envelope;
      return { x: point.x + nx * offset, y: point.y + ny * offset };
    });
  }

  function visibleSlice(path, maxLength) {
    if (!path.length || maxLength <= 0) return [];
    const out = [path[0]];
    let travelled = 0;
    for (let i = 1; i < path.length; i += 1) {
      const seg = Math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y);
      if (travelled + seg <= maxLength) {
        out.push(path[i]);
        travelled += seg;
        continue;
      }
      const u = seg <= 0 ? 0 : clamp((maxLength - travelled) / seg, 0, 1);
      if (u > 0.001) {
        out.push({
          x: lerp(path[i - 1].x, path[i].x, u),
          y: lerp(path[i - 1].y, path[i].y, u),
        });
      }
      break;
    }
    return out;
  }

  // Draw the visible part of a stroke as a calligraphic ribbon whose weight
  // swells through the middle and thins at the ends, with a soft dark edge so it
  // stays legible on white windows.
  function fillBrushStroke(context, points, progressLength, totalLength, width, color) {
    const slice = visibleSlice(points, progressLength);
    if (slice.length < 2) return;
    const left = [];
    const right = [];
    let travelled = 0;
    for (let i = 0; i < slice.length; i += 1) {
      if (i > 0) {
        travelled += Math.hypot(slice[i].x - slice[i - 1].x, slice[i].y - slice[i - 1].y);
      }
      const prev = slice[Math.max(0, i - 1)];
      const next = slice[Math.min(slice.length - 1, i + 1)];
      const tx = next.x - prev.x;
      const ty = next.y - prev.y;
      const tl = Math.hypot(tx, ty) || 1;
      const nx = -ty / tl;
      const ny = tx / tl;
      const u = clamp(travelled / Math.max(1, totalLength), 0, 1);
      const swell = 0.62 + 0.38 * Math.sin(Math.PI * u);
      const pressure = 0.92 + 0.08 * Math.sin(travelled * 0.05 + width * 2.1);
      const half = Math.max(1.15, (width * swell * pressure) / 2);
      left.push({ x: slice[i].x + nx * half, y: slice[i].y + ny * half });
      right.push({ x: slice[i].x - nx * half, y: slice[i].y - ny * half });
    }
    const trace = () => {
      context.beginPath();
      context.moveTo(left[0].x, left[0].y);
      for (let i = 1; i < left.length; i += 1) context.lineTo(left[i].x, left[i].y);
      for (let i = right.length - 1; i >= 0; i -= 1) context.lineTo(right[i].x, right[i].y);
      context.closePath();
    };
    context.save();
    context.fillStyle = 'rgba(5, 7, 10, 0.55)';
    context.translate(1.4, 2.2);
    trace();
    context.fill();
    context.restore();
    context.fillStyle = color;
    trace();
    context.fill();
    const cap = Math.max(1.15, width * 0.31);
    context.beginPath();
    context.arc(slice[0].x, slice[0].y, cap, 0, Math.PI * 2);
    context.fill();
    const tail = slice[slice.length - 1];
    context.beginPath();
    context.arc(tail.x, tail.y, cap, 0, Math.PI * 2);
    context.fill();
  }

  function createInkArtwork(paths, { color = C.paper, width = 4.8, duration, delay = 0, closed = false } = {}) {
    const cleaned = paths
      .map((path, index) => organicPolyline(path, index + 1.37 + paths.length * 0.41))
      .filter((path) => path.length >= 2);
    const lengths = cleaned.map((path) => Math.max(1, polylineLength(path)));
    const totalLength = lengths.reduce((sum, value) => sum + value, 0);
    const dur = duration || clamp(totalLength * 1.1, 320, 1700);
    function pointAt(t) {
      let remaining = clamp(t, 0, 1) * totalLength;
      for (let p = 0; p < cleaned.length; p += 1) {
        if (remaining <= lengths[p] || p === cleaned.length - 1) {
          const path = cleaned[p];
          let local = clamp(remaining / lengths[p], 0, 1) * lengths[p];
          for (let i = 1; i < path.length; i += 1) {
            const seg = Math.hypot(path[i].x - path[i - 1].x, path[i].y - path[i - 1].y);
            if (local <= seg || i === path.length - 1) {
              const u = seg <= 0 ? 0 : clamp(local / seg, 0, 1);
              return {
                x: lerp(path[i - 1].x, path[i].x, u),
                y: lerp(path[i - 1].y, path[i].y, u),
              };
            }
            local -= seg;
          }
        }
        remaining -= lengths[p];
      }
      return cleaned[0][0];
    }
    return {
      type: 'ink',
      paths: cleaned,
      lengths,
      totalLength,
      color,
      width,
      duration: dur,
      delay,
      closed,
      pointAt,
      draw(context, t) {
        const progress = clamp(t, 0, 1);
        let remaining = progress * totalLength;
        context.save();
        for (let p = 0; p < cleaned.length; p += 1) {
          if (remaining <= 0) break;
          const visible = Math.min(remaining, lengths[p]);
          fillBrushStroke(context, cleaned[p], visible, lengths[p], width, color);
          remaining -= lengths[p];
        }
        context.restore();
      },
    };
  }

  function estimateTextLayout(text, options = {}) {
    const {
      maxWidth = Math.min(680, W - 160),
      fontSize = 26,
      weight = 600,
      lineHeight = 1.28,
      align = 'center',
      font = `${weight} ${fontSize}px ${SANS}`,
      anchorX = W / 2,
      anchorY = H * 0.4,
      maxHeight = H * 0.62,
    } = options;
    ctx.save();
    ctx.font = font;
    const paragraphs = String(text || '').replace(/\r\n/g, '\n').split('\n');
    const lines = [];
    for (const paragraph of paragraphs) {
      if (!paragraph.trim()) {
        lines.push('');
        continue;
      }
      const words = paragraph.split(/\s+/);
      let current = '';
      for (const word of words) {
        const candidate = current ? `${current} ${word}` : word;
        if (ctx.measureText(candidate).width <= maxWidth || !current) {
          current = candidate;
        } else {
          lines.push(current);
          current = word;
        }
      }
      if (current) lines.push(current);
    }
    ctx.restore();
    const lineH = fontSize * lineHeight;
    const maxLines = Math.max(1, Math.floor(maxHeight / lineH));
    let clipped = false;
    let visible = lines;
    if (visible.length > maxLines) {
      visible = lines.slice(0, maxLines);
      clipped = true;
      const last = visible[visible.length - 1];
      visible[visible.length - 1] = `${last.replace(/\s+\S*$/, '')}...`;
    }
    const totalHeight = visible.length * lineH;
    const top = anchorY - totalHeight / 2 + lineH / 2;
    const measured = visible.map((line) => {
      ctx.save();
      ctx.font = font;
      const width = ctx.measureText(line).width;
      ctx.restore();
      return { text: line, width };
    });
    return { visible, measured, lineH, top, fontSize, font, align, anchorX, maxWidth, clipped, totalHeight };
  }

  function createTextArtwork(text, options = {}, delay = 0) {
    const layout = estimateTextLayout(text, options);
    const duration = options.duration || clamp(420 + text.length * 12, 620, 2600);
    const totalChars = Math.max(1, layout.visible.join('').length);
    function pointAt(t) {
      const lines = layout.measured;
      if (!lines.length) return { x: layout.anchorX, y: layout.top };
      const idx = Math.min(lines.length - 1, Math.floor(clamp(t, 0, 1) * lines.length));
      const line = lines[idx];
      const lineT = clamp(t * lines.length - idx, 0, 1);
      const left = layout.align === 'center'
        ? layout.anchorX - line.width / 2
        : layout.align === 'right'
          ? layout.anchorX - line.width
          : layout.anchorX;
      return {
        x: left + line.width * lineT,
        y: layout.top + idx * layout.lineH + layout.fontSize * 0.35,
      };
    }
    return {
      type: 'text',
      text,
      layout,
      duration,
      delay,
      pointAt,
      draw(context, t) {
        const progress = clamp(t, 0, 1);
        const reveal = easeOutCubic(progress);
        const charsToShow = Math.ceil(totalChars * reveal);
        let consumed = 0;
        context.save();
        context.textBaseline = 'middle';
        context.lineJoin = 'round';
        context.font = layout.font;
        for (let i = 0; i < layout.measured.length; i += 1) {
          const line = layout.measured[i];
          const remaining = Math.max(0, charsToShow - consumed);
          if (remaining <= 0) break;
          consumed += line.text.length;
          const fraction = clamp(remaining / Math.max(1, line.text.length), 0, 1);
          const left = layout.align === 'center'
            ? layout.anchorX - line.width / 2
            : layout.align === 'right'
              ? layout.anchorX - line.width
              : layout.anchorX;
          const y = layout.top + i * layout.lineH;
          context.save();
          context.beginPath();
          context.rect(left - 6, y - layout.fontSize, Math.max(0, (line.width + 12) * fraction), layout.fontSize * 2.2);
          context.clip();
          context.globalAlpha = 0.86;
          context.strokeStyle = C.ink;
          context.lineWidth = Math.max(4.5, layout.fontSize * 0.18);
          context.strokeText(line.text, left, y);
          context.globalAlpha = 1;
          context.fillStyle = options.color || C.paper;
          context.fillText(line.text, left, y);
          context.restore();
        }
        context.restore();
      },
    };
  }

  function buildChessArtwork(step, delay) {
    const centerX = clamp(Number(step.x ?? 0.5), 0, 1) * W;
    const centerY = clamp(Number(step.y ?? 0.5), 0, 1) * H;
    const minDim = Math.min(W, H);
    const size = clamp(Number(step.size ?? 0.55), 0.2, 0.82) * minDim;
    const margin = size * 0.052;
    const board = size - margin * 2;
    const cell = board / 8;
    const left = centerX - size / 2 + margin;
    const top = centerY - size / 2 + margin;
    const flip = Boolean(step.flip);
    const showPieces = step.showPieces !== false;
    const showCoords = step.coords !== false;
    const duration = clamp(950 + size * 1.1, 1300, 2300);
    const pieces = [];
    const ranks = ['♜', '♞', '♝', '♛', '♚', '♝', '♞', '♜'];
    const whiteRanks = ['♖', '♘', '♗', '♕', '♔', '♗', '♘', '♖'];
    for (let file = 0; file < 8; file += 1) {
      pieces.push({ glyph: `${ranks[file]}\uFE0E`, color: 'black', file, rank: 0 });
      pieces.push({ glyph: `${ranks[file]}\uFE0E`, color: 'black', file, rank: 1, pawn: true });
      pieces.push({ glyph: `${whiteRanks[file]}\uFE0E`, color: 'white', file, rank: 6, pawn: true });
      pieces.push({ glyph: `${whiteRanks[file]}\uFE0E`, color: 'white', file, rank: 7 });
    }
    // Replace back-rank glyphs with pawns on pawn ranks.
    for (const piece of pieces) {
      if (piece.pawn) piece.glyph = `${piece.color === 'black' ? '♟' : '♙'}\uFE0E`;
    }
    function squarePoint(file, rank) {
      const f = flip ? 7 - file : file;
      const r = flip ? 7 - rank : rank;
      return { x: left + f * cell, y: top + r * cell };
    }
    function pointAt(t) {
      const perimeter = 2 * (size + size) * clamp(t, 0, 1);
      const edge = size;
      if (perimeter < edge) return { x: centerX - size / 2 + perimeter, y: centerY - size / 2 };
      if (perimeter < edge * 2) return { x: centerX + size / 2, y: centerY - size / 2 + (perimeter - edge) };
      if (perimeter < edge * 3) return { x: centerX + size / 2 - (perimeter - edge * 2), y: centerY + size / 2 };
      return { x: centerX - size / 2, y: centerY + size / 2 - (perimeter - edge * 3) };
    }
    return {
      type: 'chess',
      duration,
      delay,
      pointAt,
      draw(context, t) {
        const progress = clamp(t, 0, 1);
        const appear = easeOutCubic(clamp(progress / 0.24, 0, 1));
        context.save();
        context.globalAlpha = appear;
        // Soft shadow behind a solid, unadorned frame.
        context.save();
        context.shadowColor = 'rgba(0, 0, 0, 0.5)';
        context.shadowBlur = 28;
        context.shadowOffsetY = 14;
        context.fillStyle = C.frame;
        roundRect(context, centerX - size / 2, centerY - size / 2, size, size, size * 0.035);
        context.fill();
        context.restore();
        context.save();
        context.lineWidth = 1;
        context.strokeStyle = 'rgba(255, 255, 255, 0.16)';
        roundRect(context, centerX - size / 2 + 0.5, centerY - size / 2 + 0.5, size - 1, size - 1, size * 0.032);
        context.stroke();
        context.restore();

        // Squares: bone and slate, opaque enough to read over any window.
        const fillProgress = clamp(progress / 0.42, 0, 1);
        const squaresToShow = Math.ceil(64 * fillProgress);
        let shown = 0;
        for (let rank = 0; rank < 8; rank += 1) {
          for (let file = 0; file < 8; file += 1) {
            const p = squarePoint(file, rank);
            if (shown < squaresToShow) {
              context.fillStyle = (file + rank) % 2 === 0 ? C.woodLight : C.woodDark;
              context.fillRect(p.x, p.y, cell + 0.5, cell + 0.5);
            }
            shown += 1;
          }
        }
        context.globalAlpha = appear;

        // Grid lines.
        const linesProgress = clamp((progress - 0.12) / 0.42, 0, 1);
        const lineCount = 18;
        const lineIndex = Math.floor(linesProgress * lineCount);
        context.save();
        context.lineCap = 'round';
        for (let i = 0; i <= 8; i += 1) {
          const idxV = i * 2;
          const idxH = i * 2 + 1;
          if (idxV <= lineIndex) {
            const x = left + i * cell;
            context.beginPath();
            context.moveTo(x, top);
            context.lineTo(x, top + board);
            context.strokeStyle = C.boardInk;
            context.lineWidth = i === 0 || i === 8 ? 2.6 : 1.2;
            context.globalAlpha = 0.34 * appear;
            context.stroke();
          }
          if (idxH <= lineIndex) {
            const y = top + i * cell;
            context.beginPath();
            context.moveTo(left, y);
            context.lineTo(left + board, y);
            context.strokeStyle = C.boardInk;
            context.lineWidth = i === 0 || i === 8 ? 2.6 : 1.2;
            context.globalAlpha = 0.34 * appear;
            context.stroke();
          }
        }
        context.restore();

        // Frame.
        context.save();
        context.lineWidth = 1.6;
        context.strokeStyle = 'rgba(8, 10, 14, 0.7)';
        context.strokeRect(left, top, board, board);
        context.restore();

        // Coordinates sit inside the edge squares, the way a real tournament board prints them.
        if (showCoords) {
          const coordsProgress = clamp((progress - 0.52) / 0.28, 0, 1);
          context.save();
          context.globalAlpha = appear * coordsProgress;
          context.font = `600 ${Math.max(9, cell * 0.2)}px ${SANS}`;
          context.textBaseline = 'middle';
          context.textAlign = 'center';
          for (let dr = 0; dr < 8; dr += 1) {
            for (let dc = 0; dc < 8; dc += 1) {
              const light = (dr + dc) % 2 === 0;
              const inkColor = light ? 'rgba(11, 13, 17, 0.7)' : 'rgba(244, 241, 234, 0.78)';
              context.fillStyle = inkColor;
              const cellLeft = left + dc * cell;
              const cellTop = top + dr * cell;
              if (dr === 7) {
                const fileChar = 'abcdefgh'[flip ? 7 - dc : dc];
                context.fillText(fileChar, cellLeft + cell - cell * 0.2, cellTop + cell - cell * 0.18);
              }
              if (dc === 0) {
                const rankChar = String(flip ? dr + 1 : 8 - dr);
                context.fillText(rankChar, cellLeft + cell * 0.2, cellTop + cell * 0.2);
              }
            }
          }
          context.restore();
        }

        // Pieces.
        if (showPieces) {
          const pieceProgress = clamp((progress - 0.44) / 0.5, 0, 1);
          const shownPieces = Math.floor(pieceProgress * pieces.length);
          context.save();
          context.textAlign = 'center';
          context.textBaseline = 'middle';
          context.font = `500 ${cell * 0.78}px "Times New Roman", "Apple Symbols", "Segoe UI Symbol", serif`;
          for (let i = 0; i < shownPieces; i += 1) {
            const piece = pieces[i];
            const p = squarePoint(piece.file, piece.rank);
            const cx = p.x + cell / 2;
            const cy = p.y + cell / 2 + cell * 0.04;
            const localT = clamp(pieceProgress * pieces.length - i, 0, 1);
            const pop = easeOutCubic(localT);
            context.save();
            context.translate(cx, cy);
            context.scale(0.82 + pop * 0.18, 0.82 + pop * 0.18);
            context.globalAlpha = appear * pop;
            context.lineJoin = 'round';
            context.strokeStyle = piece.color === 'white' ? C.boardInk : 'rgba(244, 241, 234, 0.55)';
            context.lineWidth = piece.color === 'white' ? 2.4 : 1.9;
            context.strokeText(piece.glyph, 0, 0);
            context.fillStyle = piece.color === 'white' ? '#f7f5ef' : '#12151b';
            context.fillText(piece.glyph, 0, 0);
            context.restore();
          }
          context.restore();
        }

        // Quiet caption under the board.
        if (progress > 0.82) {
          const captionT = clamp((progress - 0.82) / 0.18, 0, 1);
          context.save();
          context.globalAlpha = captionT * appear * 0.95;
          context.fillStyle = C.vermilion;
          context.beginPath();
          context.arc(left + 4, top + board + margin * 0.62, 2.6, 0, Math.PI * 2);
          context.fill();
          context.fillStyle = C.paper;
          context.font = `600 ${Math.max(10, cell * 0.23)}px ${SANS}`;
          context.textBaseline = 'middle';
          context.fillText('White to move', left + 16, top + board + margin * 0.62);
          context.restore();
        }
        context.restore();
      },
    };
  }

  function buildTicTacToeArtwork(step, delay) {
    const centerX = clamp(Number(step.x ?? 0.5), 0, 1) * W;
    const centerY = clamp(Number(step.y ?? 0.5), 0, 1) * H;
    const minDim = Math.min(W, H);
    const size = clamp(Number(step.size ?? 0.38), 0.16, 0.72) * minDim;
    const cell = size / 3;
    const left = centerX - size / 2;
    const top = centerY - size / 2;
    const marks = Array.isArray(step.marks) ? step.marks : Array(9).fill('');
    const lines = [];
    for (let i = 1; i <= 2; i += 1) {
      lines.push([{ x: left + (size * i) / 3, y: top }, { x: left + (size * i) / 3, y: top + size }]);
      lines.push([{ x: left, y: top + (size * i) / 3 }, { x: left + size, y: top + (size * i) / 3 }]);
    }
    const grid = createInkArtwork(lines, { color: C.paper, width: 6.2, delay, duration: 820 });
    const gridSpan = grid.duration;
    const markArtworks = [];
    let cursor = delay + gridSpan + 60;
    marks.forEach((mark, index) => {
      const value = String(mark || '').trim().toUpperCase();
      if (!['X', 'O'].includes(value)) return;
      const col = index % 3;
      const row = Math.floor(index / 3);
      const x0 = left + col * cell;
      const y0 = top + row * cell;
      const pad = cell * 0.17;
      let artwork;
      if (value === 'X') {
        artwork = createInkArtwork([
          [{ x: x0 + pad, y: y0 + pad }, { x: x0 + cell - pad, y: y0 + cell - pad }],
          [{ x: x0 + cell - pad, y: y0 + pad }, { x: x0 + pad, y: y0 + cell - pad }],
        ], { color: C.vermilion, width: 8.4, delay: cursor, duration: 460 });
      } else {
        artwork = createInkArtwork([circlePoints(x0 + cell / 2, y0 + cell / 2, cell / 2 - pad)], {
          color: C.paper,
          width: 7.6,
          delay: cursor,
          duration: 520,
        });
      }
      markArtworks.push(artwork);
      cursor += artwork.duration + 60;
    });
    const duration = Math.max(gridSpan, cursor - delay);
    const gridSample = grid.pointAt;
    return {
      type: 'group',
      duration,
      delay,
      pointAt(t) {
        const elapsed = t * duration;
        if (elapsed <= gridSpan) return gridSample(clamp(elapsed / gridSpan, 0, 1));
        for (const mark of markArtworks) {
          const local = elapsed - (mark.delay - delay);
          if (local >= 0 && local <= mark.duration) return mark.pointAt(local / mark.duration);
        }
        return markArtworks.length ? markArtworks[markArtworks.length - 1].pointAt(1) : gridSample(1);
      },
      draw(context, t) {
        const elapsed = t * duration;
        grid.draw(context, clamp(elapsed / grid.duration, 0, 1));
        for (const mark of markArtworks) {
          const local = elapsed - (mark.delay - delay);
          if (local > 0) mark.draw(context, clamp(local / mark.duration, 0, 1));
        }
      },
    };
  }

  function circlePoints(cx, cy, radius, segments = 36) {
    const points = [];
    for (let i = 0; i <= segments; i += 1) {
      const angle = (i / segments) * Math.PI * 2 - Math.PI / 2;
      points.push({ x: cx + Math.cos(angle) * radius, y: cy + Math.sin(angle) * radius });
    }
    points.push({ ...points[0] });
    return points;
  }

  function roundRect(context, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    context.beginPath();
    context.moveTo(x + radius, y);
    context.arcTo(x + w, y, x + w, y + h, radius);
    context.arcTo(x + w, y + h, x, y + h, radius);
    context.arcTo(x, y + h, x, y, radius);
    context.arcTo(x, y, x + w, y, radius);
    context.closePath();
  }

  function inkWidth(value, base = 4.8) {
    if (value === undefined || value === null) return base;
    const n = Number(value);
    if (!Number.isFinite(n)) return base;
    return clamp(2.2 + n * 0.9, 3.2, 9.5);
  }

  function appendInkStep(artworks, step, delay) {
    const color = step.color === 'vermilion' ? C.vermilion : step.color === 'ink' ? C.ink : C.paper;
    const width = inkWidth(step.width);
    if (step.op === 'line') {
      const a = pointFromNormalized(Number(step.x1 ?? 0), Number(step.y1 ?? 0));
      const b = pointFromNormalized(Number(step.x2 ?? 1), Number(step.y2 ?? 0));
      const artwork = createInkArtwork([[a, b]], {
        color,
        width,
        delay,
        duration: clamp(Math.hypot(b.x - a.x, b.y - a.y) * 1.35, 320, 900),
      });
      artworks.push(artwork);
      return artwork.duration + 80;
    }
    if (step.op === 'path') {
      const points = (step.points || []).map(([x, y]) => pointFromNormalized(Number(x), Number(y)));
      const artwork = createInkArtwork([points], {
        color,
        width,
        delay,
        duration: clamp(polylineLength(points) * 1.25, 380, 1400),
      });
      artworks.push(artwork);
      return artwork.duration + 80;
    }
    if (step.op === 'rect') {
      const a = pointFromNormalized(Number(step.x ?? 0.2), Number(step.y ?? 0.2));
      const b = pointFromNormalized(Number(step.x ?? 0) + Number(step.w ?? 0.2), Number(step.y ?? 0) + Number(step.h ?? 0.2));
      const artwork = createInkArtwork([
        [{ x: a.x, y: a.y }, { x: b.x, y: a.y }, { x: b.x, y: b.y }, { x: a.x, y: b.y }, { x: a.x, y: a.y }],
      ], { color, width, delay, duration: 860 });
      artworks.push(artwork);
      return artwork.duration + 80;
    }
    if (step.op === 'circle') {
      const center = pointFromNormalized(Number(step.x ?? 0.5), Number(step.y ?? 0.5));
      const radius = Number(step.r ?? 0.15) * Math.min(W, H);
      const artwork = createInkArtwork([circlePoints(center.x, center.y, radius)], {
        color,
        width,
        delay,
        duration: 780,
      });
      artworks.push(artwork);
      return artwork.duration + 80;
    }
    if (step.op === 'grid') {
      const x = Number(step.x ?? 0.2) * W;
      const y = Number(step.y ?? 0.2) * H;
      const w = Number(step.w ?? 0.6) * W;
      const h = Number(step.h ?? 0.6) * H;
      const rows = clamp(Math.round(Number(step.rows ?? 2)), 1, 12);
      const cols = clamp(Math.round(Number(step.cols ?? 2)), 1, 12);
      const paths = [];
      for (let c = 0; c <= cols; c += 1) paths.push([{ x: x + (w * c) / cols, y }, { x: x + (w * c) / cols, y: y + h }]);
      for (let r = 0; r <= rows; r += 1) paths.push([{ x, y: y + (h * r) / rows }, { x: x + w, y: y + (h * r) / rows }]);
      const artwork = createInkArtwork(paths, {
        color,
        width,
        delay,
        duration: clamp(560 + (rows + cols) * 70, 640, 1500),
      });
      artworks.push(artwork);
      return artwork.duration + 80;
    }
    return 0;
  }

  function buildArtworks(steps, { clear = true, response = null } = {}) {
    if (clear) {
      state.artworks = [];
      state.ripples = [];
      state.particles = [];
      state.sketchActive = false;
    }
    const now = performance.now();
    const start = now;
    const items = [];
    if (response) {
      const text = String(response.text || '').trim();
      if (!text) return;
      const fontSize = text.length > 480 ? 20 : text.length > 260 ? 23 : text.length > 120 ? 27 : 32;
      const item = createTextArtwork(text, {
        maxWidth: Math.min(640, W - 200),
        fontSize,
        weight: 600,
        font: `600 ${fontSize}px ${SANS}`,
        lineHeight: 1.3,
        align: 'center',
        anchorX: W / 2,
        anchorY: H * 0.42,
        maxHeight: H * 0.56,
        color: response.failed ? C.vermilion : C.paper,
      }, 140);
      items.push(item);
      const underlineY = item.layout.top + item.layout.totalHeight + 24;
      const width = Math.min(item.layout.maxWidth * 0.34, Math.max(120, item.layout.measured[0]?.width * 0.4 || 180));
      items.push(createInkArtwork([
        [{ x: W / 2 - width, y: underlineY }, { x: W / 2 - width * 0.2, y: underlineY + 2 }, { x: W / 2 + width * 0.25, y: underlineY - 1 }, { x: W / 2 + width, y: underlineY + 1 }],
      ], { color: C.vermilion, width: 3.4, delay: 560, duration: 460 }));
    } else {
      let cursor = 0;
      for (const step of steps || []) {
        if (!step || typeof step !== 'object') continue;
        const op = step.op;
        if (op === 'clear') continue;
        if (op === 'text') {
          const sizeMap = { sm: 18, md: 22, lg: 28, xl: 36 };
          const fontSize = sizeMap[step.size] || 22;
          const align = ['left', 'center', 'right'].includes(step.align) ? step.align : 'center';
          const anchorX = clamp(Number(step.x ?? (align === 'left' ? 0.14 : align === 'right' ? 0.86 : 0.5)), 0.05, 0.95) * W;
          const anchorY = clamp(Number(step.y ?? 0.35), 0.05, 0.9) * H;
          const artwork = createTextArtwork(String(step.text || ''), {
            fontSize,
            align,
            anchorX,
            anchorY,
            weight: step.style === 'mono' ? 500 : 600,
            font: step.style === 'mono'
              ? `500 ${fontSize}px ${MONO}`
              : `600 ${fontSize}px ${SANS}`,
            maxWidth: Math.min(680, W - 180),
            color: step.tone === 'accent' ? C.vermilion : step.tone === 'ink' ? C.ink : C.paper,
            duration: clamp(420 + String(step.text || '').length * 16, 620, 2400),
          }, cursor);
          items.push(artwork);
          cursor += artwork.duration + 110;
        } else if (op === 'chess') {
          const artwork = buildChessArtwork(step, cursor);
          items.push(artwork);
          cursor += artwork.duration + 160;
        } else if (op === 'tictactoe') {
          const artwork = buildTicTacToeArtwork(step, cursor);
          items.push(artwork);
          cursor += artwork.duration + 150;
        } else {
          const delta = appendInkStep(items, step, cursor);
          cursor += delta + 120;
        }
      }
    }
    state.artworks = items;
    state.sketchActive = items.length > 0;
    state.sketchStart = start;
    state.sketchEnd = start + items.reduce((max, item) => Math.max(max, (item.delay || 0) + item.duration), 0);
    orb.mode = items.length ? 'pen' : 'pointer';
    const first = items[0];
    if (first) {
      const startPoint = first.pointAt(0);
      showOrb(startPoint.x, startPoint.y, 1);
    }
    schedule();
  }

  function updateArtworks(now) {
    if (!state.sketchActive) return;
    const elapsed = now - state.sketchStart;
    let active = null;
    for (const item of state.artworks) {
      const start = item.delay || 0;
      if (elapsed >= start && elapsed <= start + item.duration) {
        active = item;
        break;
      }
    }
    if (active) {
      const localT = clamp((elapsed - (active.delay || 0)) / active.duration, 0, 1);
      const point = active.pointAt(localT);
      orb.x = point.x;
      orb.y = point.y;
      orb.visible = true;
      orb.alpha = 1;
      orb.alphaTarget = 1;
    } else if (elapsed > state.sketchEnd) {
      if (orb.alphaTarget > 0) orb.alphaTarget = 0;
      if (orb.alpha <= 0.02) {
        orb.visible = false;
        state.sketchActive = false;
        orb.mode = 'pointer';
      }
    } else if (elapsed < 0) {
      // Waiting for the first stroke delay.
      orb.visible = true;
      orb.alphaTarget = 1;
    }
  }

  function drawArtworks(context, now) {
    const elapsed = now - state.sketchStart;
    for (const item of state.artworks) {
      const start = item.delay || 0;
      if (elapsed < start) continue;
      const t = clamp((elapsed - start) / item.duration, 0, 1);
      item.draw(context, t);
    }
  }

  // ─── Update & draw ────────────────────────────────────────────────────

  function update(now, dt) {
    if (orb.move) {
      handleMove(orb.move, now);
    } else if (state.sketchActive) {
      updateArtworks(now);
    } else if (!orb.visible && orb.move === null) {
      orb.x = orb.home.x;
      orb.y = orb.home.y;
    }
    const fadeSpeed = state.reducedMotion ? 1 : 10;
    orb.alpha += (orb.alphaTarget - orb.alpha) * Math.min(1, dt * fadeSpeed);
    if (orb.alpha < 0.01 && orb.alphaTarget === 0) {
      orb.alpha = 0;
      orb.visible = false;
      orb.trail = [];
      if (orb.mode !== 'pointer') orb.mode = 'pointer';
    }
    state.ripples = state.ripples.filter((ripple) => now - ripple.start < ripple.duration);
    state.particles = state.particles.filter((particle) => now - particle.start < particle.duration);
    if (orb.visible && !state.artworks.length && !orb.move) orb.squash *= 0.86;
  }

  function draw(now) {
    if (!ctx) return;
    ctx.clearRect(0, 0, W, H);
    drawArtworks(ctx, now);
    for (const ripple of state.ripples) {
      const t = clamp((now - ripple.start) / ripple.duration, 0, 1);
      const ease = easeOutQuint(t);
      ctx.save();
      ctx.globalAlpha = (1 - t) * 0.8;
      ctx.strokeStyle = ripple.color || C.vermilion;
      ctx.lineWidth = 2.2 * (1 - t) + 0.6;
      ctx.beginPath();
      ctx.arc(ripple.x, ripple.y, 6 + ease * 26, 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalAlpha = (1 - t) * 0.45;
      ctx.beginPath();
      ctx.arc(ripple.x, ripple.y, 2 + ease * 12, 0, Math.PI * 2);
      ctx.fillStyle = ripple.color || C.vermilion;
      ctx.fill();
      ctx.restore();
    }
    drawOrb(ctx, now);
  }

  // ─── Commands ─────────────────────────────────────────────────────────

  function handleCommand(command) {
    if (!command || typeof command !== 'object') return;
    const now = performance.now();
    switch (command.type) {
      case 'settings':
        state.reducedMotion = Boolean(command.reducedMotion);
        schedule();
        break;
      case 'cursor:move':
        beginMove(command);
        break;
      case 'cursor:click': {
        const x = Number(command.x) || 0;
        const y = Number(command.y) || 0;
        if (Number.isFinite(command.moveDuration) && command.moveDuration >= 0) {
          beginMove({ x, y, duration: command.moveDuration, ackId: command.ackId });
        } else {
          showOrb(x, y, 1);
          orb.x = x;
          orb.y = y;
          orb.squash = 0.5;
          ack(command.ackId);
        }
        state.ripples.push({ x, y, start: now, duration: 460, color: command.color || C.vermilion });
        schedule();
        break;
      }
      case 'cursor:hide':
        hideOrb(Boolean(command.immediate));
        break;
      case 'cursor:mood':
        state.mood = command.mood || 'rest';
        break;
      case 'sketch:run':
        buildArtworks(command.steps || [], { clear: command.replace !== false });
        ack(command.ackId);
        break;
      case 'response:draw':
        buildArtworks([], { clear: true, response: command });
        ack(command.ackId);
        break;
      case 'clear':
        state.artworks = [];
        state.sketchActive = false;
        state.ripples = [];
        state.particles = [];
        hideOrb(true);
        schedule();
        ack(command.ackId);
        break;
      case 'stop':
        state.artworks = [];
        state.sketchActive = false;
        state.ripples = [];
        state.particles = [];
        orb.move = null;
        orb.mode = 'pointer';
        hideOrb(false);
        schedule();
        ack(command.ackId);
        break;
      case 'ping':
        ack(command.ackId);
        break;
      default:
        break;
    }
  }

  function handlePointer(point) {
    if (!point) return;
    state.pointer.x = Number(point.x) || 0;
    state.pointer.y = Number(point.y) || 0;
    if (orb.visible) schedule();
  }

  async function boot() {
    resize();
    window.addEventListener('resize', resize);
    bridge.onOverlayCommand(handleCommand);
    bridge.onPointer(handlePointer);
    try {
      const info = await bridge.invoke('maki:hello', { role: 'overlay' });
      if (info?.display) {
        state.display = { ...state.display, ...info.display };
        state.platform = info.platform || state.platform;
        state.reducedMotion = Boolean(info.reducedMotion);
        resize();
      }
    } catch {
      resize();
    }
    schedule();
  }

  boot();
})();
