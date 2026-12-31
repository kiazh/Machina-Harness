'use strict';

(() => {
  const bridge = window.maki || {
    platform: 'darwin',
    invoke: async () => ({ display: { x: 0, y: 0, width: 1440, height: 900, scaleFactor: 1 } }),
    onOverlayCommand: () => {},
    onPointer: () => {},
  };

  const C = {
    ink: '#09090c',
    inkSoft: '#141418',
    paper: '#f4f2ee',
    paperDim: '#cbc8c3',
    clay: '#8e8b86',
    vermilion: '#f4f2ee',
    vermilionDeep: '#cbc8c3',
    alert: '#ff8b7e',
    moss: '#7fd6a3',
    woodLight: '#dedcd8',
    woodDark: '#25252a',
    frame: '#0c0c10',
    boardInk: '#0c0c10',
  };

  const SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif';
  const MONO = 'ui-monospace, "SF Mono", "Cascadia Mono", Menlo, Consolas, monospace';
  const SCRAMBLE = '#%&@+=<>/\\|_-';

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
    idleNotified: true,
  };

  const cursor = {
    x: 0,
    y: 0,
    home: { x: 0, y: 0 },
    targetX: 0,
    targetY: 0,
    prevAt: 0,
    velX: 0,
    velY: 0,
    alpha: 0,
    alphaTarget: 0,
    visible: false,
    initialized: false,
    press: 0,
    trail: [],
    lastTick: 0,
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
    cursor.home = { x: W / 2, y: state.platform === 'darwin' ? 24 : 26 };
    if (!cursor.initialized) {
      cursor.x = cursor.home.x;
      cursor.y = cursor.home.y;
      cursor.targetX = cursor.x;
      cursor.targetY = cursor.y;
    }
    draw(performance.now());
  }

  function isAnimating(now) {
    if (state.sketchActive) return true;
    if (state.ripples.length || state.particles.length) return true;
    if (cursor.visible || cursor.alpha > 0.01) return true;
    return false;
  }

  function frame(now) {
    raf = null;
    const dt = clamp((now - (lastFrame || now)) / 1000, 0, 0.05);
    lastFrame = now;
    update(now, dt);
    draw(now);
    if (isAnimating(now)) {
      schedule();
    } else if (!state.artworks.length && !cursor.visible && cursor.alpha <= 0.01 && !state.idleNotified) {
      // Nothing to show: let the main process hide the overlay window until
      // the next visible command.
      state.idleNotified = true;
      Promise.resolve(bridge.invoke('maki:overlay-idle')).catch(() => {});
    }
  }

  // ─── Maki's cursor ─────────────────────────────────────────────────────
  //
  // Maki's own pointer: it tracks the real pointer while Maki drives the
  // machine and covers the system arrow with a warm porcelain cursor that
  // glides, leans into fast motion and presses with a soft ripple.

  function cursorTrack(x, y) {
    const now = performance.now();
    if (!cursor.initialized || cursor.alpha < 0.05) {
      cursor.x = x;
      cursor.y = y;
      cursor.velX = 0;
      cursor.velY = 0;
      cursor.prevAt = now;
      cursor.trail.length = 0;
      cursor.initialized = true;
    } else {
      const dt = Math.max(0.004, (now - (cursor.prevAt || now)) / 1000);
      if (now - cursor.prevAt < 90) {
        const vx = (x - cursor.targetX) / dt;
        const vy = (y - cursor.targetY) / dt;
        if (Math.hypot(vx, vy) < 9000) {
          cursor.velX = cursor.velX * 0.45 + vx * 0.55;
          cursor.velY = cursor.velY * 0.45 + vy * 0.55;
        }
      }
      cursor.prevAt = now;
    }
    cursor.targetX = x;
    cursor.targetY = y;
    cursor.visible = true;
    cursor.alphaTarget = 1;
    cursor.alpha = Math.max(cursor.alpha, 0.04);
    cursor.lastTick = now;
    schedule();
  }

  function cursorPress(strength = 1) {
    cursor.press = Math.min(1.25, cursor.press + strength);
    schedule();
  }

  function cursorHide(immediate = false) {
    cursor.visible = false;
    cursor.alphaTarget = 0;
    if (immediate || state.reducedMotion) {
      cursor.alpha = 0;
      cursor.initialized = false;
      cursor.trail.length = 0;
    }
    schedule();
  }

  function updateCursor(now, dt) {
    if (cursor.alpha > 0 || cursor.alphaTarget > 0) {
      cursor.alpha += (cursor.alphaTarget - cursor.alpha) * (1 - Math.exp(-dt / 0.05));
      if (!cursor.visible && cursor.alpha < 0.012) {
        cursor.alpha = 0;
        cursor.initialized = false;
        cursor.trail.length = 0;
      }
    }
    if (cursor.alpha <= 0.005) return;
    const active = now - cursor.lastTick < 90;
    // Lead slightly while flying so the system arrow underneath never peeks
    // out, then settle back onto the exact target when the move finishes.
    const lead = active ? 0.011 : 0;
    const px = cursor.targetX + (cursor.velX || 0) * lead;
    const py = cursor.targetY + (cursor.velY || 0) * lead;
    const k = state.reducedMotion ? 1 : 1 - Math.exp(-dt / (active ? 0.013 : 0.028));
    cursor.x += (px - cursor.x) * k;
    cursor.y += (py - cursor.y) * k;
    if (!active) {
      cursor.velX *= Math.exp(-dt / 0.035);
      cursor.velY *= Math.exp(-dt / 0.035);
    }
    cursor.press *= Math.exp(-dt / 0.065);
    if (cursor.press < 0.002) cursor.press = 0;
    cursor.trail.push({ x: cursor.x, y: cursor.y, t: now });
    const cutoff = now - 150;
    while (cursor.trail.length && cursor.trail[0].t < cutoff) cursor.trail.shift();
    if (cursor.trail.length > 18) cursor.trail.splice(0, cursor.trail.length - 18);
  }

  function tracePointer(context, scale) {
    // A familiar pointer silhouette with softened shoulders; the tip stays at
    // (0, 0) so the hotspot matches every click coordinate.
    const p = [
      [0, 0], [0, 20.2], [5.3, 15.2], [9.0, 23.8],
      [13.1, 22.0], [9.5, 13.7], [16.3, 13.7],
    ].map(([x, y]) => [x * scale, y * scale]);
    context.beginPath();
    context.moveTo(p[0][0], p[0][1]);
    context.lineTo(p[1][0], p[1][1]);
    for (let i = 2; i < p.length - 1; i += 1) {
      const [x1, y1] = p[i];
      const [x2, y2] = p[i + 1];
      context.quadraticCurveTo(x1, y1, (x1 + x2) / 2, (y1 + y2) / 2);
    }
    const last = p[p.length - 1];
    context.lineTo(last[0], last[1]);
    context.closePath();
  }

  function drawCursor(context) {
    if (cursor.alpha <= 0.01) return;
    const speed = Math.hypot(cursor.velX || 0, cursor.velY || 0);
    const moving = !state.reducedMotion && speed > 140;
    if (moving && cursor.trail.length > 3) {
      const echoes = Math.min(4, Math.ceil(cursor.trail.length / 4));
      for (let e = echoes; e >= 1; e -= 1) {
        const index = Math.max(0, cursor.trail.length - 1 - e * 3);
        const ghost = cursor.trail[index];
        if (!ghost) continue;
        context.save();
        context.globalAlpha = cursor.alpha * 0.06 * (1 - e / (echoes + 1));
        context.translate(ghost.x, ghost.y);
        tracePointer(context, 1.1);
        context.fillStyle = C.paper;
        context.fill();
        context.restore();
      }
    }
    const pressScale = 1 - 0.16 * cursor.press + 0.035 * cursor.press * (1 - cursor.press);
    const stretch = moving ? Math.min(0.14, speed * 0.00009) : 0;
    context.save();
    context.globalAlpha = cursor.alpha;
    context.translate(cursor.x, cursor.y);
    if (moving) {
      const ux = (cursor.velX || 0) / (speed || 1);
      const uy = (cursor.velY || 0) / (speed || 1);
      context.transform(
        1 + stretch * ux * ux,
        stretch * ux * uy,
        stretch * ux * uy,
        1 + stretch * uy * uy,
        0,
        0,
      );
    }
    context.save();
    context.shadowColor = 'rgba(0, 0, 0, 0.55)';
    context.shadowBlur = 7;
    context.shadowOffsetX = 1.1;
    context.shadowOffsetY = 1.9;
    context.scale(pressScale, pressScale);
    tracePointer(context, 1.1);
    context.fillStyle = C.paper;
    context.fill();
    context.restore();
    context.scale(pressScale, pressScale);
    tracePointer(context, 1.1);
    const fill = context.createLinearGradient(0, 0, 12, 18);
    fill.addColorStop(0, '#ffffff');
    fill.addColorStop(1, '#d8d5d0');
    context.fillStyle = fill;
    context.fill();
    context.lineJoin = 'round';
    context.lineWidth = 1.7;
    context.strokeStyle = '#09090c';
    context.stroke();
    context.strokeStyle = 'rgba(255, 255, 255, 0.95)';
    context.lineWidth = 0.95;
    context.beginPath();
    context.moveTo(2.1, 12.4);
    context.lineTo(2.1, 16.8);
    context.stroke();
    context.restore();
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
    context.fillStyle = 'rgba(0, 0, 0, 0.55)';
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
      hold: options.hold ?? null,
      fade: options.fade ?? 450,
      pointAt,
      draw(context, t, opacity = 1) {
        const progress = clamp(t, 0, 1);
        const reveal = easeOutCubic(progress);
        const charsToShow = Math.ceil(totalChars * reveal);
        const alpha = clamp(opacity, 0, 1);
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
          context.globalAlpha = 0.86 * alpha;
          context.strokeStyle = C.ink;
          context.lineWidth = Math.max(4.5, layout.fontSize * 0.18);
          context.strokeText(line.text, left, y);
          context.globalAlpha = alpha;
          context.fillStyle = options.color || C.paper;
          context.fillText(line.text, left, y);
          context.restore();
          if (fraction < 0.999) {
            // One changing glyph rides the reveal edge so text resolves out of
            // machine noise instead of wiping in like a slide transition.
            const noise = SCRAMBLE[Math.floor(performance.now() / 55 + i * 3) % SCRAMBLE.length];
            context.save();
            context.globalAlpha = 0.9 * alpha;
            context.fillStyle = options.color === C.vermilion ? C.paper : C.vermilion;
            context.fillText(noise, left + line.width * fraction + layout.fontSize * 0.22, y);
            context.restore();
          }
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
    const duration = clamp(560 + size * 0.75, 760, 1350);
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
        context.strokeStyle = 'rgba(244, 242, 238, 0.22)';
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
        context.strokeStyle = 'rgba(8, 8, 12, 0.75)';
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
              const inkColor = light ? 'rgba(10, 10, 14, 0.74)' : 'rgba(244, 242, 238, 0.84)';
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
            context.strokeStyle = piece.color === 'white' ? C.boardInk : 'rgba(244, 242, 238, 0.62)';
            context.lineWidth = piece.color === 'white' ? 2.4 : 1.9;
            context.strokeText(piece.glyph, 0, 0);
            context.fillStyle = piece.color === 'white' ? '#f4f2ee' : '#1d1d25';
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

  // 3D perspective chessboard: the geometry lives in chess-art.js so the
  // overlay and the Maki Canvas window draw the exact same scene.
  function buildChess3DArtwork(step, delay = 0) {
    const art = window.MakiChessArt;
    const duration = art ? art.duration3D(step) : 1200;
    return {
      type: 'chess3d',
      delay,
      duration,
      pointAt() {
        return { x: W / 2, y: H * 0.47 };
      },
      draw(context, t) {
        if (art) art.draw3D(context, W, H, t, step);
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
        duration: clamp(320 + (rows + cols) * 36, 380, 820),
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
      if (!text) {
        // Clear instead of leaving the previous frame painted on the glass.
        state.artworks = [];
        state.sketchActive = false;
        schedule();
        return;
      }
      const fontSize = text.length > 480 ? 20 : text.length > 260 ? 23 : text.length > 120 ? 27 : 32;
      const placement = response.placement && typeof response.placement === 'object' ? response.placement : null;
      const maxWidth = clamp(Number(placement?.maxWidth) || Math.min(640, W - 200), 200, Math.max(220, Math.min(680, W - 120)));
      const anchorX = clamp(Number(placement?.anchorX) || W / 2, maxWidth / 2 + 24, W - maxWidth / 2 - 24);
      const anchorY = clamp(Number(placement?.anchorY) || H * 0.42, 64, H - 60);
      const item = createTextArtwork(text, {
        maxWidth,
        fontSize,
        weight: 600,
        font: `600 ${fontSize}px ${SANS}`,
        lineHeight: 1.3,
        align: 'center',
        anchorX,
        anchorY,
        maxHeight: Math.max(160, H - 180),
        color: response.failed ? C.alert : C.paper,
        duration: clamp(180 + text.length * 6, 240, 780),
        // Read time after the reveal, then a short fade out. Responses must
        // never sit on the glass indefinitely.
        hold: clamp(1600 + text.length * 45, 2400, 12000),
        fade: 450,
      }, 0);
      items.push(item);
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
            duration: clamp(200 + String(step.text || '').length * 7, 280, 900),
          }, cursor);
          items.push(artwork);
          cursor += artwork.duration + 110;
        } else if (op === 'chess') {
          const artwork = buildChessArtwork(step, cursor);
          items.push(artwork);
          cursor += artwork.duration + 160;
        } else if (op === 'chess3d') {
          const artwork = buildChess3DArtwork(step, cursor);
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
    schedule();
  }

  function updateArtworks(now) {
    const elapsed = now - state.sketchStart;
    state.artworks = state.artworks.filter((item) => {
      if (item.hold === null || item.hold === undefined) return true;
      const end = (item.delay || 0) + item.duration + item.hold + (item.fade || 0);
      return elapsed < end;
    });
    state.sketchActive = state.artworks.some((item) => {
      const revealEnd = (item.delay || 0) + item.duration;
      if (elapsed < revealEnd) return true;
      if (item.hold === null || item.hold === undefined) return false;
      return elapsed < revealEnd + item.hold + (item.fade || 0);
    });
  }

  function drawArtworks(context, now) {
    const elapsed = now - state.sketchStart;
    for (const item of state.artworks) {
      const start = item.delay || 0;
      if (elapsed < start) continue;
      const t = clamp((elapsed - start) / item.duration, 0, 1);
      let opacity = 1;
      if (item.hold !== null && item.hold !== undefined) {
        const fadeStart = start + item.duration + item.hold;
        if (elapsed > fadeStart) {
          const fade = Math.max(1, item.fade || 450);
          opacity = clamp(1 - (elapsed - fadeStart) / fade, 0, 1);
        }
      }
      if (opacity <= 0) continue;
      item.draw(context, t, opacity);
    }
  }

  // ─── Update & draw ────────────────────────────────────────────────────

  function update(now, dt) {
    if (state.sketchActive) updateArtworks(now);
    updateCursor(now, dt);
    state.ripples = state.ripples.filter((ripple) => now - ripple.start < ripple.duration);
    state.particles = state.particles.filter((particle) => now - particle.start < particle.duration);
  }

  function draw(now) {
    if (!ctx) return;
    ctx.clearRect(0, 0, W, H);
    drawArtworks(ctx, now);
    for (const ripple of state.ripples) {
      const t = clamp((now - ripple.start) / ripple.duration, 0, 1);
      const ease = easeOutQuint(t);
      ctx.save();
      ctx.globalAlpha = (1 - t) * 0.92;
      ctx.strokeStyle = ripple.color || '#f4f2ee';
      ctx.lineWidth = 2.6 * (1 - t) + 0.7;
      ctx.beginPath();
      ctx.arc(ripple.x, ripple.y, 6 + ease * 30, 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalAlpha = (1 - t) * 0.6;
      ctx.beginPath();
      ctx.arc(ripple.x, ripple.y, 2 + ease * 13, 0, Math.PI * 2);
      ctx.fillStyle = ripple.color || '#f4f2ee';
      ctx.fill();
      ctx.restore();
    }
    drawCursor(ctx);
  }

  // ─── Commands ─────────────────────────────────────────────────────────

  function handleCommand(command) {
    if (!command || typeof command !== 'object') return;
    const now = performance.now();
    if (command.type !== 'settings' && command.type !== 'ping') state.idleNotified = false;
    switch (command.type) {
      case 'settings':
        state.reducedMotion = Boolean(command.reducedMotion);
        if (state.reducedMotion && !cursor.visible) cursorHide(true);
        schedule();
        break;
      case 'cursor:track':
        cursorTrack(Number(command.x) || 0, Number(command.y) || 0);
        ack(command.ackId);
        break;
      case 'cursor:move':
        cursorTrack(Number(command.x) || 0, Number(command.y) || 0);
        cursorPress(0.4);
        ack(command.ackId);
        break;
      case 'cursor:click': {
        const x = Number(command.x) || 0;
        const y = Number(command.y) || 0;
        const right = command.button === 'right' || command.button === 'middle';
        state.ripples.push({
          x,
          y,
          start: now,
          duration: right ? 520 : 460,
          color: command.color || C.paper,
        });
        cursorPress(right ? 0.85 : 1);
        if (Number(command.count) > 1) {
          state.ripples.push({
            x,
            y,
            start: now + 70,
            duration: 420,
            color: command.color || C.paper,
          });
        }
        ack(command.ackId);
        schedule();
        break;
      }
      case 'cursor:hide':
        cursorHide(false);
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
        cursorHide(true);
        schedule();
        ack(command.ackId);
        break;
      case 'stop':
        state.artworks = [];
        state.sketchActive = false;
        state.ripples = [];
        state.particles = [];
        cursorHide(false);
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

  async function boot() {
    resize();
    window.addEventListener('resize', resize);
    bridge.onOverlayCommand(handleCommand);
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
