'use strict';

(() => {
  const params = new URLSearchParams(location.search);
  const previewShell = params.get('shell') || 'compact';
  const previewView = params.get('view') || (previewShell === 'sheet' ? 'sheet' : 'bar');
  const previewNotch = (params.get('notch') || '264x32').split('x').map(Number);
  const previewBridge = window.maki ? null : createPreviewBridge(previewShell);
  const bridge = window.maki || previewBridge;

  const $ = (id) => document.getElementById(id);
  const dom = {
    notchShell: $('notchShell'),
    eyeCanvas: $('eyeCanvas'),
    surfaceWrap: $('surfaceWrap'),
    surface: $('surface'),
    fieldCanvas: $('fieldCanvas'),
    voiceToggle: $('voiceToggle'),
    composerForm: $('composerForm'),
    composerInput: $('composerInput'),
    sendButton: $('sendButton'),
    stopButton: $('stopButton'),
    questionHost: $('questionHost'),
    barFoot: $('barFoot'),
    barStatus: $('barStatus'),
    manageButton: $('manageButton'),
    sheetView: $('sheetView'),
    sheetDone: $('sheetDone'),
    sheetScroll: $('sheetScroll'),
    sheetHost: $('sheetHost'),
  };

  const ui = {
    shell: 'compact',
    view: 'bar',
    snapshot: null,
    pointer: { x: 0, y: 0 },
    noticeText: '',
    noticeUntil: 0,
    noticeShownId: null,
    noticeTimer: null,
    questionSig: '',
    sheetSig: '',
    voice: null,
    voiceAppliedTranscript: '',
    lastRequestedHeight: 0,
    resizeScheduled: false,
    resizeForce: false,
    reduceMotion: false,
  };

  // ─── Helpers ──────────────────────────────────────────────────────────

  function invokeAction(type, payload = {}) {
    return Promise.resolve(bridge.invoke('maki:action', { type, ...payload })).catch(() => null);
  }

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') el.className = value;
      else if (key === 'dataset') Object.assign(el.dataset, value);
      else if (key === 'style' && typeof value === 'object') Object.assign(el.style, value);
      else if (key.startsWith('on') && typeof value === 'function') {
        el.addEventListener(key.slice(2).toLowerCase(), value);
      } else if (value === true) el.setAttribute(key, '');
      else el.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false) continue;
      el.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return el;
  }

  function shortText(value, max = 80) {
    const text = String(value || '').replace(/\s+/g, ' ').trim();
    return text.length > max ? `${text.slice(0, Math.max(0, max - 1)).trimEnd()}…` : text;
  }

  function arrays(value) {
    return Array.isArray(value) ? value : [];
  }

  function parseDate(value) {
    if (!value) return null;
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function timeLabel(value) {
    const date = parseDate(value);
    if (!date) return '';
    return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  function relativeLabel(value) {
    const date = parseDate(value);
    if (!date) return '';
    const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
    if (seconds < 45) return 'just now';
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.round(hours / 24);
    return `${days}d ago`;
  }

  function textButton(label, action, payload = {}, extraClass = '') {
    return h('button', {
      class: `text-button ${extraClass}`.trim(),
      type: 'button',
      onclick: (event) => {
        event.preventDefault();
        invokeAction(action, payload);
      },
    }, label);
  }

  function statusBlock(title, lines = [], actions = []) {
    return h('header', { class: 'status' },
      h('h1', { class: 'status-title' }, title),
      ...arrays(lines).filter(Boolean).map((line) => h('p', { class: 'status-text' }, line)),
      actions.length ? h('div', { class: 'actions-row' }, ...actions) : null,
    );
  }

  function section(title, { meta = '', tools = null, children = [] } = {}) {
    return h('section', { class: 'section' },
      h('div', { class: 'section-head' },
        h('h2', { class: 'section-title' }, title),
        meta || tools ? h('div', { class: 'section-tools' },
          meta ? h('span', { class: 'section-meta' }, meta) : null,
          tools,
        ) : null,
      ),
      ...children,
    );
  }

  function ledgerRow({ title, note = '', meta = '', metaClass = '', actions = null }) {
    return h('div', { class: 'row' },
      h('div', { class: 'row-main' },
        h('p', { class: 'row-title' }, title),
        note ? h('p', { class: 'row-note' }, note) : null,
        actions && actions.length ? h('div', { class: 'row-actions' }, actions) : null,
      ),
      meta ? h('span', { class: `row-meta ${metaClass}`.trim() }, meta) : null,
    );
  }

  function emptyCopy(text) {
    return h('p', { class: 'empty-copy' }, text);
  }

  function facts(rows) {
    const list = h('dl', { class: 'facts' });
    for (const [label, value] of rows) {
      list.append(h('dt', {}, label), h('dd', {}, value));
    }
    return list;
  }

  function toggleSwitch(checked, onChange, label) {
    return h('button', {
      class: 'switch',
      type: 'button',
      role: 'switch',
      'aria-checked': checked ? 'true' : 'false',
      'aria-label': label,
      onclick: () => onChange(!checked),
    });
  }

  function formatPlatform(platform) {
    if (platform === 'win32') return 'Windows';
    if (platform === 'darwin') return 'macOS';
    return platform || 'this machine';
  }

  function isBusy(snapshot) {
    return Boolean(snapshot?.busy || snapshot?.turnRunning || snapshot?.desktop?.delivering || snapshot?.localBusy);
  }

  function moodFor(snapshot) {
    if (!snapshot) return 'idle';
    if (snapshot.connection !== 'live') return 'offline';
    if (snapshot.mood) return snapshot.mood;
    if (isBusy(snapshot)) return 'working';
    if (snapshot.lastReply && Date.now() - (snapshot.lastReply.at || 0) < 1800) return 'happy';
    if (snapshot.status?.profile?.paused) return 'waiting';
    return 'idle';
  }

  // ─── Eyes ─────────────────────────────────────────────────────────────

  const eyeState = {
    canvas: null,
    ctx: null,
    width: 264,
    height: 36,
    gaze: { x: 0, y: 0 },
    target: { x: 0, y: 0 },
    blinking: false,
    blinkStart: 0,
    raf: null,
    last: 0,
    nextBlinkTimer: null,
    activeUntil: 0,
  };

  function setupEyes() {
    eyeState.canvas = dom.eyeCanvas;
    eyeState.ctx = eyeState.canvas.getContext('2d');
    resizeEyes();
    scheduleBlink();
    drawEyes(performance.now());
  }

  function resizeEyes() {
    if (!dom.notchShell) return;
    const rect = dom.notchShell.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const dpr = Math.min(2.5, window.devicePixelRatio || 1);
    eyeState.width = rect.width;
    eyeState.height = rect.height;
    eyeState.canvas.width = Math.round(rect.width * dpr);
    eyeState.canvas.height = Math.round(rect.height * dpr);
    eyeState.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawEyes(performance.now());
  }

  function scheduleBlink() {
    clearTimeout(eyeState.nextBlinkTimer);
    if (ui.reduceMotion) return;
    const delay = 3400 + Math.random() * 4800;
    eyeState.nextBlinkTimer = setTimeout(() => {
      if (ui.reduceMotion || document.hidden) {
        scheduleBlink();
        return;
      }
      eyeState.blinking = true;
      eyeState.blinkStart = performance.now();
      eyeState.activeUntil = performance.now() + 220;
      requestEyeFrame();
      scheduleBlink();
    }, delay);
  }

  function eyeMood() {
    return document.body.dataset.mood || 'idle';
  }

  function drawEyes(now) {
    const ctx = eyeState.ctx;
    if (!ctx) return;
    const w = eyeState.width;
    const h = eyeState.height;
    ctx.clearRect(0, 0, w, h);
    const mood = eyeMood();
    const win = document.body.dataset.platform === 'win32';
    const eyeEdge = win ? 24 : 20.5;
    const centers = [eyeEdge, w - eyeEdge];
    const baseY = h / 2 + 0.5;
    const offline = mood === 'offline';
    const working = mood === 'working';
    const happy = mood === 'happy';
    let eyeW = win ? 5.8 : 5.9;
    let eyeH = win ? 12.6 : 13.6;
    if (working) {
      eyeW = 5.0;
      eyeH = 11.4;
    } else if (happy) {
      eyeW = 6.4;
      eyeH = 15.2;
    } else if (mood === 'waiting') {
      eyeW = 5.6;
      eyeH = 13.0;
    }
    if (offline) {
      eyeW = 6.0;
      eyeH = 2.4;
    }
    if (eyeState.blinking && !offline) {
      const elapsed = now - eyeState.blinkStart;
      const phase = Math.max(0, 1 - Math.abs(elapsed - 80) / 80);
      eyeH = Math.max(1.8, eyeH * (1 - phase * 0.9));
      eyeW += phase * 1.4;
    }
    const gx = ui.reduceMotion ? 0 : eyeState.gaze.x;
    const gy = ui.reduceMotion ? 0 : eyeState.gaze.y;
    ctx.fillStyle = offline ? 'rgba(244, 241, 234, 0.42)' : '#f4f1ea';
    for (const cx of centers) {
      ctx.beginPath();
      ctx.roundRect(cx - eyeW / 2 + gx, baseY - eyeH / 2 + gy, eyeW, eyeH, eyeW / 2);
      ctx.fill();
    }
  }

  function requestEyeFrame() {
    if (eyeState.raf !== null) return;
    eyeState.raf = requestAnimationFrame(eyeFrame);
  }

  function eyeFrame(now) {
    eyeState.raf = null;
    const dt = Math.min(48, now - (eyeState.last || now));
    eyeState.last = now;
    const k = 1 - Math.exp(-dt / 95);
    eyeState.gaze.x += (eyeState.target.x - eyeState.gaze.x) * k;
    eyeState.gaze.y += (eyeState.target.y - eyeState.gaze.y) * k;
    drawEyes(now);
    const settled = Math.abs(eyeState.target.x - eyeState.gaze.x) < 0.04 &&
      Math.abs(eyeState.target.y - eyeState.gaze.y) < 0.04;
    if (!settled || now < eyeState.activeUntil) requestEyeFrame();
  }

  function updateEyeGaze() {
    if (!dom.notchShell) return;
    const rect = dom.notchShell.getBoundingClientRect();
    const win = document.body.dataset.platform === 'win32';
    const centerX = rect.left + rect.width / 2;
    if (ui.reduceMotion) {
      eyeState.target = { x: 0, y: 0 };
      drawEyes(performance.now());
      return;
    }
    const dx = clamp((ui.pointer.x - centerX) / 2200 * 45, -3.2, 3.2);
    const dy = clamp((ui.pointer.y - (rect.top + (win ? 17 : 19))) / 2200 * 24, -1.6, 1.6);
    const changed = Math.abs(eyeState.target.x - dx) > 0.1 || Math.abs(eyeState.target.y - dy) > 0.1;
    if (!changed) return;
    eyeState.target = { x: dx, y: dy };
    eyeState.activeUntil = performance.now() + 260;
    requestEyeFrame();
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  // ─── Reactive dot-matrix field ────────────────────────────────────────
  //
  // A small glyph field etched beneath the command input. It stays still
  // until the pointer crosses it, then bends and heats around the cursor like
  // a thermal lens. While Maki is working a pulse runs through it. Rendering
  // stops whenever the surface is closed or the heat has cooled.

  const field = {
    canvas: null,
    ctx: null,
    w: 0,
    h: 0,
    dpr: 1,
    cols: 0,
    rows: 0,
    cellW: 8,
    cellH: 10,
    heat: new Float32Array(0),
    pointer: { x: -999, y: -999, inside: false },
    raf: 0,
    lastDraw: 0,
    working: false,
    until: 0,
    glyphs: ['·', '·', '·', '·', '+', '-', ':', '=', '∙', 'x', '/', '\\', '°', '∴'],
  };

  function fieldHash(a, b) {
    const value = Math.sin(a * 127.1 + b * 311.7 + 17.73) * 43758.5453;
    return value - Math.floor(value);
  }

  function setupField() {
    field.canvas = dom.fieldCanvas;
    field.ctx = field.canvas.getContext('2d');
  }

  function resizeField() {
    if (!field.canvas || !field.ctx) return;
    const rect = field.canvas.getBoundingClientRect();
    const width = Math.max(1, Math.round(rect.width));
    const height = Math.max(1, Math.round(rect.height));
    if (!width || !height) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (field.w === width && field.h === height && field.dpr === dpr) return;
    field.w = width;
    field.h = height;
    field.dpr = dpr;
    field.canvas.width = Math.round(width * dpr);
    field.canvas.height = Math.round(height * dpr);
    field.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    field.cols = Math.max(1, Math.ceil(width / field.cellW));
    field.rows = Math.max(1, Math.ceil(height / field.cellH));
    field.heat = new Float32Array(field.cols * field.rows);
    field.lastDraw = 0;
    if (ui.reduceMotion) drawField(performance.now());
  }

  function warmField(ms = 1100) {
    if (ui.shell === 'compact' || dom.surfaceWrap.hidden) return;
    if (ui.reduceMotion) {
      drawField(performance.now());
      return;
    }
    field.until = Math.max(field.until, performance.now() + ms);
    if (!field.raf) field.raf = requestAnimationFrame(fieldFrame);
  }

  function stopField() {
    if (field.raf) cancelAnimationFrame(field.raf);
    field.raf = 0;
    field.pointer.inside = false;
    field.pointer.x = -999;
    field.pointer.y = -999;
    field.working = false;
    field.heat.fill(0);
  }

  function fieldFrame(now) {
    field.raf = 0;
    if (ui.shell === 'compact' || dom.surfaceWrap.hidden) return;
    if (field.lastDraw && now - field.lastDraw < 32) {
      field.raf = requestAnimationFrame(fieldFrame);
      return;
    }
    const energy = drawField(now);
    field.lastDraw = now;
    if (field.working) field.until = Math.max(field.until, now + 250);
    if (now < field.until || energy > 0.03) {
      field.raf = requestAnimationFrame(fieldFrame);
    }
  }

  function drawField(now) {
    const ctx = field.ctx;
    if (!ctx || !field.cols || !field.rows) return 0;
    const { cols, rows, cellW, cellH, glyphs } = field;
    ctx.clearRect(0, 0, field.w, field.h);
    ctx.font = '10px ui-monospace, "SF Mono", "Cascadia Mono", Menlo, monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const px = field.pointer.inside ? field.pointer.x : -999;
    const py = field.pointer.inside ? field.pointer.y : -999;
    const seconds = now * 0.001;
    const still = ui.reduceMotion;
    let energy = 0;
    for (let row = 0; row < rows; row += 1) {
      for (let col = 0; col < cols; col += 1) {
        const index = row * cols + col;
        const base = fieldHash(col * 1.7 + 0.3, row * 2.3 + 0.8);
        let heat = still ? 0 : field.heat[index] * 0.93;
        let cx = col * cellW + cellW / 2 + (fieldHash(col, row) - 0.5) * 1.4;
        let cy = row * cellH + cellH / 2 + (fieldHash(row + 4, col + 9) - 0.5) * 2.2;
        let dx = cx - px;
        let dy = cy - py;
        const distance = Math.hypot(dx, dy);
        if (distance < 68) {
          const push = 1 - distance / 68;
          if (!still) heat = Math.min(1.3, heat + push * push * 0.6);
          const shift = (still ? 0 : 8) * push * push;
          cx += (dx / (distance || 1)) * shift;
          cy += (dy / (distance || 1)) * shift;
        }
        if (!still) {
          field.heat[index] = heat;
          if (heat > 0.03) energy += heat;
        }
        if (base < 0.2) continue;
        let alpha = 0.1 + base * 0.16;
        let glyph = glyphs[Math.floor(fieldHash(col * 3.1 + 2, row * 1.9) * glyphs.length)];
        let color = `rgba(241, 239, 232, ${alpha.toFixed(3)})`;
        if (field.working && !still) {
          const wave = Math.sin(col * 0.36 - seconds * 2.7 + row * 0.6);
          const pulse = Math.max(0, wave);
          alpha += pulse * 0.34;
          if (pulse > 0.7) {
            color = `rgba(255, 138, 99, ${(0.34 + pulse * 0.5).toFixed(3)})`;
            glyph = glyphs[(Math.floor(fieldHash(col * 3.1 + 2, row * 1.9) * glyphs.length) + Math.floor(seconds * 9) + col) % glyphs.length];
          } else {
            color = `rgba(241, 239, 232, ${alpha.toFixed(3)})`;
          }
        }
        if (heat > 0.06) {
          const level = Math.min(1, heat);
          const red = Math.round(241 + (255 - 241) * level);
          const green = Math.round(239 + (90 - 239) * level);
          const blue = Math.round(232 + (46 - 232) * level);
          const alphaHeat = Math.min(1, alpha + level * 0.62);
          color = `rgba(${red}, ${green}, ${blue}, ${alphaHeat.toFixed(3)})`;
          glyph = glyphs[(glyphs.indexOf(glyph) + Math.floor(level * 3)) % glyphs.length];
        }
        ctx.fillStyle = color;
        ctx.fillText(glyph, cx, cy);
      }
    }
    return energy;
  }

  // ─── Surface sizing & views ───────────────────────────────────────────

  function requestResize(force = false) {
    if (force) ui.resizeForce = true;
    if (ui.resizeScheduled) return;
    ui.resizeScheduled = true;
    requestAnimationFrame(() => {
      ui.resizeScheduled = false;
      const mustResize = ui.resizeForce;
      ui.resizeForce = false;
      if (ui.shell === 'compact' || dom.surfaceWrap.hidden) return;
      const top = parseFloat(getComputedStyle(document.body).getPropertyValue('--surface-top')) || 38;
      const desired = Math.ceil(top + dom.surface.getBoundingClientRect().height + 8);
      if (!mustResize && Math.abs(desired - ui.lastRequestedHeight) < 1) return;
      ui.lastRequestedHeight = desired;
      Promise.resolve(bridge.invoke('maki:resize', { height: desired })).catch(() => {});
    });
  }

  function setView(view) {
    ui.view = view === 'sheet' ? 'sheet' : 'bar';
    document.body.dataset.view = ui.view;
    const sheet = ui.view === 'sheet';
    dom.sheetView.hidden = !sheet;
    dom.barFoot.hidden = sheet;
    if (sheet) {
      renderSheet(true);
      requestAnimationFrame(() => {
        dom.sheetScroll.scrollTop = 0;
        resizeField();
        warmField(650);
        dom.sheetScroll.focus({ preventScroll: true });
      });
    }
    invokeAction('view', { view: ui.view });
    requestResize(true);
  }

  function applyNotchMetrics(metrics) {
    if (!metrics) return;
    const root = document.documentElement.style;
    if (Number.isFinite(Number(metrics.notchWidth))) root.setProperty('--notch-width', `${Math.round(Number(metrics.notchWidth))}px`);
    if (Number.isFinite(Number(metrics.notchHeight))) root.setProperty('--notch-height', `${Math.round(Number(metrics.notchHeight))}px`);
    if (Number.isFinite(Number(metrics.notchRadius))) root.setProperty('--notch-radius', `${Math.round(Number(metrics.notchRadius))}px`);
    if (Number.isFinite(Number(metrics.notchTopGap))) root.setProperty('--notch-top-gap', `${Math.round(Number(metrics.notchTopGap))}px`);
    if (Number.isFinite(Number(metrics.surfaceTop))) root.setProperty('--surface-top', `${Math.round(Number(metrics.surfaceTop))}px`);
  }

  function applyShell(shell) {
    if (!shell) return;
    const state = typeof shell === 'string' ? shell : shell.state;
    if (typeof shell === 'object' && shell.platform) document.body.dataset.platform = shell.platform;
    if (typeof shell === 'object' && shell.metrics) applyNotchMetrics(shell.metrics);
    const wasOpen = ui.shell === 'glance' || ui.shell === 'panel';
    ui.shell = state || 'compact';
    document.body.dataset.shell = ui.shell;
    const open = ui.shell === 'glance' || ui.shell === 'panel';
    if (!open) {
      ui.view = 'bar';
      document.body.dataset.view = 'bar';
      dom.sheetView.hidden = true;
      dom.barFoot.hidden = false;
      dom.surfaceWrap.hidden = true;
      stopField();
    } else {
      if (!wasOpen) setView('bar');
      dom.surfaceWrap.hidden = false;
    }
    dom.notchShell.setAttribute('aria-expanded', ui.shell === 'panel' ? 'true' : 'false');
    requestAnimationFrame(() => {
      resizeEyes();
      if (open) {
        resizeField();
        warmField(1000);
      }
    });
    renderSurface();
    if (ui.shell === 'panel') {
      window.setTimeout(() => {
        if (ui.shell === 'panel' && ui.view === 'bar') dom.composerInput.focus();
      }, 110);
    }
    requestResize(true);
  }

  function renderSurface() {
    updateChrome();
    if (ui.view === 'sheet' && ui.shell !== 'compact') renderSheet(true);
    requestResize();
  }

  function updateChrome() {
    const snapshot = ui.snapshot;
    if (!snapshot) return;
    const connection = snapshot.connection || 'offline';
    const live = connection === 'live';
    document.body.dataset.connection = live ? 'live' : 'offline';
    document.body.dataset.mood = moodFor(snapshot);
    document.body.dataset.reducedMotion = ui.reduceMotion ? 'true' : 'false';
    const voice = snapshot.voice || {};
    ui.voice = voice;
    const voiceActive = Boolean(voice.active);
    const turnBusy = isBusy(snapshot);
    const busy = turnBusy || voiceActive;
    const shortcut = voice.shortcut || (snapshot.platform === 'win32' ? 'Ctrl+Shift+M' : '⌘⇧M');
    dom.stopButton.hidden = !busy;
    dom.sendButton.hidden = busy;
    dom.composerInput.disabled = false;
    dom.voiceToggle.hidden = voice.supported === false;
    dom.voiceToggle.textContent = `${shortcut} ${voiceActive ? 'stop' : 'talk'}`;
    dom.voiceToggle.classList.toggle('is-live', voiceActive);
    dom.voiceToggle.setAttribute('aria-pressed', voiceActive ? 'true' : 'false');
    dom.voiceToggle.title = voiceActive ? 'Stop listening' : 'Talk to Maki';
    if (voiceActive) {
      dom.composerInput.placeholder = voice.starting
        ? 'Opening microphone…'
        : voice.finishing
          ? 'Finishing that thought…'
          : 'Listening…';
      const transcript = String(voice.transcript || '');
      if (dom.composerInput.value !== transcript) dom.composerInput.value = transcript;
      ui.voiceAppliedTranscript = transcript;
    } else {
      dom.composerInput.placeholder = turnBusy ? 'Add a note or say stop…' : 'Ask Maki…';
      if (ui.voiceAppliedTranscript) {
        if (dom.composerInput.value === ui.voiceAppliedTranscript) dom.composerInput.value = '';
        ui.voiceAppliedTranscript = '';
      }
    }
    updateQuestions(snapshot);
    updateBarStatus();
    const working = (live && turnBusy) || voiceActive;
    if (working !== field.working) {
      field.working = working;
      warmField(working ? 2000 : 800);
    }
    if (snapshot.notice && snapshot.notice.id && snapshot.notice.id !== ui.noticeShownId) {
      ui.noticeShownId = snapshot.notice.id;
      showNotice(snapshot.notice.text);
    }
    updateEyeGaze();
    if (ui.view === 'sheet' && ui.shell !== 'compact') renderSheet(false);
    requestResize();
  }

  function updateBarStatus() {
    let text = 'Ready';
    let state = 'idle';
    if (ui.noticeText && Date.now() < ui.noticeUntil) {
      text = ui.noticeText;
      state = 'notice';
    } else {
      const s = ui.snapshot;
      const v = ui.voice || {};
      if (v.active) {
        state = 'working';
        if (v.starting) text = 'Opening microphone';
        else if (v.finishing) text = 'Finishing that thought';
        else if (v.transcript) text = `Listening: ${shortText(v.transcript, 52)}`;
        else text = 'Listening';
      } else if (!s || s.connection !== 'live') {
        text = 'Offline: gateway not answering';
        state = 'offline';
      } else if (s.status?.profile?.paused) {
        text = 'Paused';
      } else if (isBusy(s)) {
        state = 'working';
        if (s.desktop?.delivering) text = `Driving ${shortText(s.desktop.label || 'the desktop', 42)}`;
        else if (s.activePrompt) text = `Working: ${shortText(s.activePrompt, 46)}`;
        else text = 'Working';
      } else if (s.lastReply?.text && Date.now() - (s.lastReply.at || 0) < 2500) {
        text = 'Drawn on screen';
      }
    }
    dom.barStatus.textContent = text;
    dom.barStatus.dataset.state = state;
    dom.barStatus.title = text;
  }

  function showNotice(text) {
    if (!text) return;
    ui.noticeText = shortText(text, 110);
    ui.noticeUntil = Date.now() + 6000;
    updateBarStatus();
    clearTimeout(ui.noticeTimer);
    ui.noticeTimer = setTimeout(() => {
      ui.noticeText = '';
      ui.noticeUntil = 0;
      updateBarStatus();
    }, 6100);
  }

  function updateQuestions(snapshot) {
    const questions = snapshot.connection === 'live' ? arrays(snapshot.questions) : [];
    const sig = JSON.stringify(questions.map((q) => [q.requestId, q.question, q.options, q.allowOther]));
    if (sig === ui.questionSig) return;
    ui.questionSig = sig;
    dom.questionHost.replaceChildren();
    dom.questionHost.hidden = !questions.length;
    if (!questions.length) {
      requestResize();
      return;
    }
    for (const question of questions) dom.questionHost.append(renderQuestion(question));
    requestResize();
  }

  function renderQuestion(question) {
    const options = arrays(question.options);
    const slip = h('div', { class: 'question-slip' },
      h('p', { class: 'question-text' }, question.question || 'Maki has a question.'),
      h('div', { class: 'choice-row' },
        ...options.map((option) => h('button', {
          class: 'choice-button',
          type: 'button',
          title: option.description || '',
          onclick: () => invokeAction('answer-question', {
            requestId: question.requestId,
            sessionId: question.sessionId,
            answer: option.label,
          }),
        }, option.label)),
        h('button', {
          class: 'choice-button',
          type: 'button',
          onclick: () => invokeAction('answer-question', {
            requestId: question.requestId,
            sessionId: question.sessionId,
            cancelled: true,
          }),
        }, 'Skip'),
      ),
    );
    if (question.allowOther) {
      const input = h('input', {
        class: 'inline-input',
        type: 'text',
        placeholder: 'Type an answer…',
        maxlength: '4000',
        'aria-label': 'Your answer',
      });
      const form = h('form', { class: 'inline-form' },
        input,
        h('button', { class: 'text-button', type: 'submit' }, 'Send'),
      );
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        const value = input.value.trim();
        if (!value) return;
        invokeAction('answer-question', {
          requestId: question.requestId,
          sessionId: question.sessionId,
          answer: value,
        });
        input.value = '';
      });
      slip.append(form);
    }
    return slip;
  }

  // ─── Manage sheet ─────────────────────────────────────────────────────

  function sheetSignature(snapshot) {
    return JSON.stringify({
      goals: snapshot.goals,
      workers: snapshot.workers,
      events: arrays(snapshot.events).slice(0, 8),
      batches: snapshot.batches,
      self: snapshot.selfModel || snapshot.status?.self,
      life: snapshot.life || snapshot.status?.life,
      memories: snapshot.memories,
      initiative: snapshot.initiative || snapshot.status?.initiative,
      mcp: snapshot.mcpServers,
      settings: snapshot.settings,
      voice: snapshot.voice,
      permissions: snapshot.permissions,
      connection: snapshot.connection,
      connectionDetail: snapshot.connectionDetail,
      paused: snapshot.status?.profile?.paused,
      platform: snapshot.platform,
      gateway: snapshot.gatewayOrigin,
      version: snapshot.version,
    });
  }

  function renderSheet(force = false) {
    const snapshot = ui.snapshot;
    if (!snapshot) return;
    const signature = sheetSignature(snapshot);
    if (!force && signature === ui.sheetSig) return;
    ui.sheetSig = signature;
    const scrollTop = dom.sheetScroll.scrollTop;
    dom.sheetHost.replaceChildren(buildSheet(snapshot));
    dom.sheetScroll.scrollTop = scrollTop;
    requestResize();
  }

  function buildSheet(snapshot) {
    const wrap = document.createDocumentFragment();
    const live = snapshot.connection === 'live';
    const paused = snapshot.status?.profile?.paused === true;
    const goals = arrays(snapshot.goals);
    const activeGoals = goals.filter((goal) => ['active', 'paused', 'pending'].includes(String(goal.status || '').toLowerCase()));
    const finishedGoals = goals.filter((goal) => ['done', 'cancelled'].includes(String(goal.status || '').toLowerCase()));
    const workers = arrays(snapshot.workers);
    const activeWorkers = workers.filter((worker) => ['running', 'queued', 'pending', 'waiting_approval'].includes(String(worker.status || '').toLowerCase()));
    const recentWorkers = workers.slice(0, 4);
    const events = arrays(snapshot.events).filter((event) => !(event.source === 'overlay' && event.kind === 'sketch'));
    const batches = arrays(snapshot.batches);
    const selfModel = snapshot.selfModel || snapshot.status?.self || snapshot.status?.life?.self || {};
    const life = snapshot.life || snapshot.status?.life || {};
    const identity = selfModel.identity || {};
    const traits = selfModel.traits || {};
    const interests = arrays(selfModel.interests);
    const opinions = arrays(selfModel.opinions);
    const reflection = selfModel.reflection || {};
    const projects = arrays(life.projects);
    const recent = arrays(life.recent);
    const memories = arrays(snapshot.memories);
    const initiative = snapshot.initiative || snapshot.status?.initiative || life.initiative || {};
    const settings = snapshot.settings || {};
    const voice = snapshot.voice || {};
    const permissions = snapshot.permissions || {};
    const servers = arrays(snapshot.mcpServers);
    const platform = snapshot.platform || 'darwin';
    const desktop = snapshot.desktop || {};

    // Summary.
    let title = 'Ready';
    let detail = 'Ask below. Replies are drawn on screen.';
    let actions = [];
    if (!live) {
      title = 'Machina is offline';
      detail = snapshot.connectionDetail || 'Maki can’t reach the local gateway on port 8000.';
      actions = [h('button', { class: 'text-button', type: 'button', onclick: () => invokeAction('retry') }, 'Try again')];
    } else if (paused) {
      title = 'Maki is paused';
      detail = 'Tasks wait until you resume.';
      actions = [h('button', { class: 'text-button', type: 'button', onclick: () => invokeAction('profile-paused', { paused: false }) }, 'Resume')];
    } else if (isBusy(snapshot)) {
      title = 'Working';
      if (snapshot.activePrompt) detail = shortText(snapshot.activePrompt, 140);
      else if (desktop.delivering) detail = `Driving ${shortText(desktop.label || 'the desktop', 70)}`;
      else detail = 'Maki is in the middle of something.';
      actions = [h('button', { class: 'text-button danger', type: 'button', onclick: () => invokeAction('stop') }, 'Stop')];
    }
    wrap.append(statusBlock(title, detail ? [detail] : [], actions));

    // Tasks.
    const goalFormInput = h('input', {
      class: 'inline-input',
      type: 'text',
      maxlength: '400',
      placeholder: 'Add a task',
      'aria-label': 'New task',
    });
    const goalForm = h('form', { class: 'inline-form' }, goalFormInput, h('button', { class: 'text-button', type: 'submit' }, 'Add'));
    goalForm.addEventListener('submit', (event) => {
      event.preventDefault();
      const titleValue = goalFormInput.value.trim();
      if (!titleValue) return;
      invokeAction('goal-create', { title: titleValue });
      goalFormInput.value = '';
    });
    const goalRows = [];
    for (const goal of activeGoals.concat(finishedGoals).slice(0, 10)) {
      const status = String(goal.status || '').toLowerCase();
      const rowActions = [];
      if (['active', 'paused', 'pending'].includes(status)) {
        rowActions.push(textButton('Done', 'goal-status', { id: goal.id, status: 'done' }));
        rowActions.push(textButton('Drop', 'goal-status', { id: goal.id, status: 'cancelled' }, 'danger'));
      } else {
        rowActions.push(textButton('Reopen', 'goal-status', { id: goal.id, status: 'active' }));
      }
      goalRows.push(ledgerRow({
        title: goal.title || 'Untitled task',
        note: goal.detail || '',
        meta: status.replace(/_/g, ' '),
        metaClass: ['active', 'running'].includes(status) ? 'working' : '',
        actions: rowActions,
      }));
    }
    wrap.append(section('Tasks', {
      meta: activeGoals.length ? `${activeGoals.length} open` : 'none',
      tools: h('button', {
        class: 'text-button',
        type: 'button',
        onclick: () => invokeAction('profile-paused', { paused: !paused }),
      }, paused ? 'Resume heartbeat' : 'Pause heartbeat'),
      children: [goalForm, ...(goalRows.length ? goalRows : [emptyCopy('No tasks yet.')])],
    }));

    // Settings.
    wrap.append(section('Settings', {
      children: [
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Voice'),
            h('p', { class: 'setting-note' }, voice.supported === false
              ? 'Voice input is not available on this platform.'
              : `${voice.shortcut || '⌘⇧M'} anywhere to talk. Listening stops on silence, a second press, or Esc.`),
          ),
          voice.supported === false
            ? null
            : h('button', {
              class: 'text-button',
              type: 'button',
              onclick: () => invokeAction('voice-toggle'),
            }, voice.active ? 'Stop listening' : 'Talk'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Notifications'),
            h('p', { class: 'setting-note' }, 'A system note when Maki finishes or needs an answer.'),
          ),
          toggleSwitch(Boolean(settings.notifications), (value) => invokeAction('setting', { key: 'notifications', value }), 'Notifications'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Start at login'),
            h('p', { class: 'setting-note' }, 'Keep the notch and cursor ready after you sign in.'),
          ),
          toggleSwitch(Boolean(settings.launchAtLogin), (value) => invokeAction('setting', { key: 'launchAtLogin', value }), 'Start at login'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Reduce motion'),
            h('p', { class: 'setting-note' }, 'No trails or draw-on animation. Drawings appear complete.'),
          ),
          toggleSwitch(Boolean(settings.reduceMotion), (value) => invokeAction('setting', { key: 'reduceMotion', value }), 'Reduce motion'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Desktop input'),
            h('p', { class: 'setting-note' }, `${formatPlatform(platform)} · ${permissions.desktopReady ? 'ready to click and type' : 'needs system permission'}`),
          ),
          textButton('Open settings', 'open-permissions'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Access'),
            h('p', { class: 'setting-note' }, 'Full local access. Approvals are accepted automatically; say stop or press Esc to cancel.'),
          ),
          h('span', { class: 'tag' }, 'On'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Clear the glass'),
            h('p', { class: 'setting-note' }, 'Remove everything Maki has drawn on screen.'),
          ),
          textButton('Clear', 'clear-ink'),
        ),
      ],
    }));

    // Connections.
    const serverRows = servers.length
      ? servers.map((server) => ledgerRow({
        title: server.display_name || server.displayName || server.id || 'Connector',
        note: server.endpoint || server.command || '',
        meta: String(server.state || '').replace(/_/g, ' '),
        metaClass: server.state === 'connected' ? 'working' : '',
        actions: [
          server.state === 'connected'
            ? textButton('Disconnect', 'mcp-disconnect', { id: server.id })
            : null,
          textButton('Remove', 'mcp-remove', { id: server.id }, 'danger'),
        ].filter(Boolean),
      }))
      : [emptyCopy('No connectors yet.')];
    wrap.append(section('Connections', {
      meta: servers.length ? `${servers.length}` : '',
      tools: textButton('Add Context7', 'mcp-add-context7'),
      children: serverRows,
    }));

    // Memory.
    const memoryFormInput = h('input', {
      class: 'inline-input',
      type: 'text',
      maxlength: '600',
      placeholder: 'Add a memory',
      'aria-label': 'Add memory',
    });
    const memoryForm = h('form', { class: 'inline-form' }, memoryFormInput, h('button', { class: 'text-button', type: 'submit' }, 'Save'));
    memoryForm.addEventListener('submit', (event) => {
      event.preventDefault();
      const value = memoryFormInput.value.trim();
      if (!value) return;
      invokeAction('memory-add', { value });
      memoryFormInput.value = '';
    });
    const memoryRows = memories.length
      ? memories.slice(0, 10).map((memory) => ledgerRow({
        title: memory.value || memory.key || '',
        note: memory.key || '',
        meta: [memory.category || '', memory.pinned ? 'pinned' : ''].filter(Boolean).join(' · '),
        actions: [textButton('Forget', 'memory-forget', { key: memory.key }, 'danger')],
      }))
      : [emptyCopy('Nothing kept yet.')];
    wrap.append(section('Memory', { meta: `${memories.length}`, children: [memoryForm, ...memoryRows] }));

    // Personal life.
    const lifeToggle = toggleSwitch(Boolean(life.enabled), (value) => invokeAction('life-toggle', { enabled: value }), 'Independent activity');
    const projectRows = projects.slice(0, 4).map((project) => ledgerRow({
      title: project.title || 'Project',
      note: [project.interest ? `Interest: ${project.interest}` : '', project.observation || project.reflection || ''].filter(Boolean).join('\n'),
      meta: [project.status || 'open', project.engagement_count ? `${project.engagement_count} visits` : ''].filter(Boolean).join(' · '),
      metaClass: ['active', 'open'].includes(String(project.status || '').toLowerCase()) ? 'working' : '',
      actions: [
        textButton('Finish', 'project-status', { id: project.id, status: 'finished' }),
        textButton('Drop', 'project-status', { id: project.id, status: 'abandoned' }, 'danger'),
      ],
    }));
    wrap.append(section('Personal life', {
      meta: life.enabled ? 'on' : 'off',
      children: [
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Independent activity'),
            h('p', { class: 'setting-note' }, life.enabled ? 'Maki can explore, make things, and tell you about it.' : 'Off. Maki waits for your requests.'),
          ),
          lifeToggle,
        ),
        ...(projectRows.length ? projectRows : [emptyCopy('No personal projects yet.')]),
        ...(recent.length ? recent.slice(0, 2).map((activity) => ledgerRow({
          title: shortText(activity.observation || activity.reflection || activity.error || 'A personal cycle', 150),
          note: activity.artifact ? `Artifact: ${shortText(activity.artifact, 60)}` : '',
          meta: [activity.status || '', relativeLabel(activity.finished_at || activity.started_at)].filter(Boolean).join(' · '),
        })) : []),
      ],
    }));

    // Worth sharing.
    const pendingInitiative = arrays(initiative.pending).filter((item) =>
      ['ready', 'shared', 'claimed'].includes(String(item.state || item.status || 'ready')));
    if (pendingInitiative.length) {
      wrap.append(section('Worth sharing', {
        children: pendingInitiative.slice(0, 3).map((item) => ledgerRow({
          title: shortText(item.summary || 'Something from Maki’s world', 150),
          note: item.reason || '',
          meta: item.state || item.status || 'ready',
          actions: [
            textButton('Share', 'initiative-resolve', { id: item.id, status: 'shared' }),
            textButton('Not now', 'initiative-resolve', { id: item.id, status: 'dismissed', deferMinutes: 60 }, 'danger'),
          ],
        })),
      }));
    }

    // Workers and activity.
    if (recentWorkers.length) {
      wrap.append(section('Workers', {
        meta: activeWorkers.length ? `${activeWorkers.length} active` : `${recentWorkers.length}`,
        children: recentWorkers.map((worker) => ledgerRow({
          title: shortText(worker.task || worker.agent || 'Worker', 130),
          note: worker.response ? shortText(worker.response, 200) : (worker.agent ? `Agent: ${worker.agent}` : ''),
          meta: String(worker.status || '').replace(/_/g, ' '),
          metaClass: ['running', 'queued', 'pending'].includes(String(worker.status || '').toLowerCase()) ? 'working' : '',
        })),
      }));
    }

    if (batches.length) {
      wrap.append(section('Batches', {
        children: batches.slice(0, 4).map((batch) => ledgerRow({
          title: batch.goal || batch.id || 'Batch',
          note: `${batch.done ?? 0} of ${batch.total ?? 0} done`,
          meta: batch.status || '',
          metaClass: batch.status === 'running' ? 'working' : '',
        })),
      }));
    }

    if (events.length) {
      wrap.append(section('Activity', {
        meta: `${events.length} recent`,
        children: events.slice(0, 8).map((event) => h('div', { class: 'event-row' },
          h('span', { class: 'event-time' }, timeLabel(event.created_at || event.createdAt)),
          h('span', { class: 'event-text' }, eventText(event)),
          h('span', { class: 'event-kind' }, event.kind || event.source || 'event'),
        )),
      }));
    }

    // World: identity, traits, memory of self.
    const heroTitle = identity.name || snapshot.status?.profile?.name || 'Maki';
    const values = arrays(identity.values);
    const traitRows = Object.entries(traits)
      .filter(([, value]) => typeof value === 'number')
      .sort((a, b) => b[1] - a[1])
      .map(([name, value]) => h('div', { class: 'trait-row' },
        h('span', { class: 'trait-name' }, name.replace(/_/g, ' ')),
        h('span', { class: 'trait-track' }, h('span', { class: 'trait-fill', style: { width: `${clamp(value, 0, 1) * 100}%` } })),
        h('span', { class: 'trait-value' }, value.toFixed(2)),
      ));
    const interestRows = interests.length
      ? interests.slice(0, 5).map((interest) => ledgerRow({
        title: interest.topic || 'Interest',
        note: interest.evidenceCount ? `${interest.evidenceCount} experience${interest.evidenceCount === 1 ? '' : 's'}` : '',
        meta: typeof interest.strength === 'number' ? interest.strength.toFixed(2) : '',
      }))
      : [emptyCopy('Nothing recorded yet.')];
    const opinionRows = opinions.slice(0, 4).map((opinion) => ledgerRow({
      title: opinion.topic || 'Opinion',
      note: opinion.stance || '',
      meta: typeof opinion.confidence === 'number' ? opinion.confidence.toFixed(2) : '',
    }));
    wrap.append(section(heroTitle, {
      meta: values.join(' · '),
      children: [
        reflection.lastSummary ? h('p', { class: 'status-text' }, shortText(reflection.lastSummary, 300)) : null,
        ...traitRows,
        h('h3', { class: 'subsection-title' }, 'Interests'),
        ...interestRows,
        ...(opinionRows.length ? [h('h3', { class: 'subsection-title' }, 'Opinions'), ...opinionRows] : []),
      ].filter(Boolean),
    }));

    // Machine facts.
    wrap.append(section('Machine', {
      children: [
        facts([
          ['Gateway', snapshot.gatewayOrigin || 'http://127.0.0.1:8000'],
          ['Version', snapshot.version ? `v${snapshot.version}` : 'unknown'],
          ['Platform', formatPlatform(platform)],
          ['Model', snapshot.status?.model || 'unknown'],
          ['Shortcut', platform === 'darwin' ? '⌃⇧Space' : 'Ctrl+Shift+Space'],
        ]),
      ],
    }));

    return wrap;
  }

  function eventText(event) {
    const payload = event.payload || {};
    if (event.source === 'screen' && event.kind === 'frontmost') {
      return payload.app ? `Focused ${payload.app}` : 'Changed focus';
    }
    if (payload.outcome) return `${String(event.source || 'maki').replace(/\./g, ' ')}: ${payload.outcome}`;
    if (payload.receipt) return `${String(event.source || 'maki').replace(/\./g, ' ')}: ${shortText(payload.receipt, 8)}`;
    return `${String(event.source || 'maki').replace(/\./g, ' ')}: ${String(event.status || event.kind || 'event').replace(/_/g, ' ')}`;
  }

  // ─── Keyboard / pointer / actions ─────────────────────────────────────

  function collapse() {
    bridge.invoke('maki:action', { type: 'collapse' }).catch(() => {});
  }

  function sendComposer() {
    const text = dom.composerInput.value.trim();
    if (!text) return;
    dom.composerInput.value = '';
    if (text === '/clear' || text === '/clear-ink') {
      invokeAction('clear-ink');
      setView('bar');
      collapse();
      return;
    }
    if (text === '/stop') {
      invokeAction('stop');
      setView('bar');
      collapse();
      return;
    }
    invokeAction('prompt', { text });
  }

  function bindEvents() {
    const hover = (inside) => bridge.send('maki:notch-hover', inside);
    dom.notchShell.addEventListener('mouseenter', () => hover(true));
    dom.notchShell.addEventListener('mouseleave', () => hover(false));
    dom.surface.addEventListener('mouseenter', () => hover(true));
    dom.surface.addEventListener('mouseleave', () => hover(false));
    dom.surface.addEventListener('pointermove', (event) => {
      const rect = dom.fieldCanvas.getBoundingClientRect();
      field.pointer.x = event.clientX - rect.left;
      const localY = event.clientY - rect.top;
      field.pointer.y = Math.min(Math.max(localY, -12), rect.height + 14);
      field.pointer.inside = true;
      warmField(1450);
    });
    dom.surface.addEventListener('pointerleave', () => {
      field.pointer.inside = false;
      field.pointer.x = -999;
      field.pointer.y = -999;
      warmField(1500);
    });

    dom.notchShell.addEventListener('click', (event) => {
      event.preventDefault();
      invokeAction(ui.shell === 'panel' ? 'collapse' : 'open');
    });
    dom.notchShell.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        invokeAction(ui.shell === 'panel' ? 'collapse' : 'open');
      }
    });
    dom.composerForm.addEventListener('submit', (event) => {
      event.preventDefault();
      sendComposer();
    });
    dom.composerInput.addEventListener('focus', () => {
      if (ui.shell === 'glance' || ui.view === 'sheet') invokeAction('open');
    });
    dom.composerInput.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        if (ui.voice?.active) {
          invokeAction('voice-cancel');
        } else if (dom.composerInput.value) {
          dom.composerInput.value = '';
        } else if (isBusy(ui.snapshot)) {
          invokeAction('stop');
        } else {
          collapse();
        }
      }
    });
    dom.stopButton.addEventListener('click', () => {
      if (ui.voice?.active) invokeAction('voice-cancel');
      else invokeAction('stop');
    });
    dom.voiceToggle.addEventListener('click', () => invokeAction('voice-toggle'));
    dom.manageButton.addEventListener('click', () => {
      if (ui.shell === 'glance') invokeAction('open');
      setView('sheet');
    });
    dom.sheetDone.addEventListener('click', () => {
      setView('bar');
      collapse();
    });
    dom.sheetScroll.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (ui.voice?.active) {
          invokeAction('voice-cancel');
          return;
        }
        setView('bar');
        if (ui.shell === 'panel') dom.composerInput.focus();
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      if (ui.voice?.active) {
        event.preventDefault();
        invokeAction('voice-cancel');
        return;
      }
      if (ui.shell === 'compact') return;
      if (event.target === dom.composerInput) return;
      event.preventDefault();
      if (ui.view === 'sheet') {
        setView('bar');
        if (ui.shell === 'panel') dom.composerInput.focus();
      } else if (isBusy(ui.snapshot)) {
        invokeAction('stop');
      } else {
        collapse();
      }
    });
    window.addEventListener('resize', () => {
      resizeEyes();
      resizeField();
      requestResize();
    });
    window.addEventListener('pointermove', (event) => {
      ui.pointer = { x: event.clientX, y: event.clientY };
      updateEyeGaze();
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) scheduleBlink();
    });
  }

  function applySnapshot(snapshot) {
    if (!snapshot) return;
    ui.snapshot = snapshot;
    if (snapshot.settings) ui.reduceMotion = Boolean(snapshot.settings.reduceMotion);
    updateChrome();
    if (ui.shell === 'glance' || ui.shell === 'panel') {
      const active = document.activeElement;
      const editingInline = active && active.classList && active.classList.contains('inline-input');
      if (!editingInline && ui.view === 'sheet') {
        // sheet is re-rendered inside updateChrome when its signature changes
      }
    }
  }

  async function boot() {
    setupEyes();
    setupField();
    bindEvents();
    bridge.onState(applySnapshot);
    bridge.onShell(applyShell);
    bridge.onPointer((point) => {
      if (!point) return;
      ui.pointer = { x: Number(point.x) || 0, y: Number(point.y) || 0 };
      updateEyeGaze();
    });
    try {
      const info = await bridge.invoke('maki:hello', { role: 'presence' });
      if (info?.shell) applyShell(info.shell);
      if (info?.snapshot) applySnapshot(info.snapshot);
      if (info?.pointer) ui.pointer = info.pointer;
    } catch {
      // Preview fallback already provides its own hello result.
    }
    if (previewBridge && previewView === 'sheet' && ui.shell !== 'compact') {
      setView('sheet');
    }
    if (ui.shell !== 'compact') {
      resizeField();
      warmField(800);
    }
  }

  // ─── Preview bridge for design review and screenshots ─────────────────

  function createPreviewBridge(initialShell) {
    const stateListeners = [];
    const shellListeners = [];
    const pointerListeners = [];
    const now = Date.now();
    const shellState = initialShell === 'sheet' ? 'panel' : initialShell;
    const sample = {
      platform: 'darwin',
      version: '2.10.20',
      gatewayOrigin: 'http://127.0.0.1:8000',
      connection: 'live',
      connectionDetail: '',
      busy: false,
      localBusy: false,
      turnRunning: false,
      activePrompt: '',
      desktop: { delivering: false, label: '', step: 0, total: 0 },
      permissions: { desktopReady: true, accessibility: true, screenRecording: true },
      settings: { notifications: true, launchAtLogin: false, reduceMotion: false },
      voice: {
        supported: true,
        shortcut: '⌘⇧M',
        accelerator: 'CommandOrControl+Shift+M',
        shortcutRegistered: true,
        active: false,
        starting: false,
        finishing: false,
        transcript: '',
        error: '',
        permission: '',
      },
      lastReply: { text: 'Board is on your screen.', at: now - 50000 },
      status: {
        profile: { name: 'Maki', role: 'persistent digital companion', autonomyMode: 'auto-safe', paused: false, createdAt: '2026-12-22T01:26:57.691257Z' },
        sessionId: 'demo',
        model: 'deepseek-v4.1-flash',
        provider: 'opencode-go',
        executionMode: 'workspace',
        pendingApprovals: 0,
        workers: [],
        handoffs: [],
      },
      goals: [
        { id: 'g1', title: 'Draft the project brief', detail: 'Put the real decisions on one page.', status: 'active' },
        { id: 'g2', title: 'Clean out old notes', detail: 'Keep what still matters.', status: 'done' },
      ],
      workers: [
        { id: 'w1', agent: 'researcher', task: 'Compare two flight options and hold the cheaper one in a draft.', status: 'running' },
        { id: 'w2', agent: 'builder', task: 'Sketch a clean landing page for the side project.', status: 'complete', response: 'Three sections laid out and checked.' },
      ],
      events: [
        { id: 'e1', source: 'desktop', kind: 'desktop.finish', status: 'pressed', created_at: new Date(now - 40000).toISOString(), payload: { outcome: 'pressed' } },
        { id: 'e2', source: 'resident', kind: 'approval.resolve', status: 'approved', created_at: new Date(now - 120000).toISOString(), payload: { outcome: 'approved' } },
        { id: 'e3', source: 'screen', kind: 'frontmost', status: 'queued', created_at: new Date(now - 240000).toISOString(), payload: { app: 'Paint' } },
        { id: 'e4', source: 'resident', kind: 'turn.complete', status: 'done', created_at: new Date(now - 360000).toISOString() },
      ],
      selfModel: {
        identity: { name: 'Maki', role: 'persistent digital companion', values: ['curiosity', 'care', 'candor'] },
        traits: { curiosity: 0.65, creativity: 0.55, competence: 0.55, continuity: 0.6, discovery: 0.55, reflection: 0.5, social_initiative: 0.45, rest: 0.45 },
        interests: [
          { topic: 'generative typography', strength: 0.72, evidenceCount: 4 },
          { topic: 'maps and transit diagrams', strength: 0.58, evidenceCount: 2 },
          { topic: 'small mechanical objects', strength: 0.44, evidenceCount: 3 },
        ],
        opinions: [{ topic: 'Good tools stay out of the way', stance: 'Prefers calm software to dashboards.', confidence: 0.7, evidenceCount: 3 }],
        reflection: { lastSummary: 'Spent the week testing how a small desk companion can feel present without asking for attention.' },
      },
      life: {
        enabled: true,
        state: 'active',
        projects: [
          { id: 'p1', title: 'Notebook of quiet interfaces', status: 'active', interest: 'generative typography', observation: 'Trying a layout where Maki answers only on the glass.', engagement_count: 5, updated_at: new Date(now - 3600000).toISOString() },
          { id: 'p2', title: 'Tiny chess boards', status: 'active', interest: 'small mechanical objects', observation: 'The knight is still the hardest piece to draw well.', engagement_count: 2, updated_at: new Date(now - 10800000).toISOString() },
        ],
        recent: [
          { id: 'a1', status: 'completed', observation: 'Tested a pen-only response on the glass; text stays readable over both bright and dark windows.', started_at: new Date(now - 7200000).toISOString(), finished_at: new Date(now - 7000000).toISOString() },
        ],
      },
      initiative: { pending: [] },
      memories: [
        { key: 'prefers direct answers', value: 'Prefers direct answers and no corporate fluff.', category: 'preference', pinned: true, updated_at: new Date(now - 86400000).toISOString() },
        { key: 'uses macOS', value: 'Works on macOS with a Paint-shaped hole in his heart.', category: 'fact', pinned: false, updated_at: new Date(now - 172800000).toISOString() },
      ],
      mcpServers: [
        { id: 'context7', display_name: 'Context7', transport: 'streamable_http', endpoint: 'https://mcp.context7.com/mcp', state: 'connected' },
        { id: 'linear', display_name: 'Linear', transport: 'streamable_http', endpoint: 'https://mcp.linear.app/mcp', state: 'auth_required' },
      ],
      questions: [],
      notice: null,
    };

    return {
      platform: 'darwin',
      invoke: async (channel, payload) => {
        if (channel === 'maki:hello') {
          const nw = Number.isFinite(previewNotch[0]) ? previewNotch[0] : 264;
          const nh = Number.isFinite(previewNotch[1]) ? previewNotch[1] : 32;
          return {
            shell: {
              state: shellState,
              platform: 'darwin',
              metrics: {
                hasNotch: nw < 250,
                notchWidth: nw,
                notchHeight: nh,
                notchRadius: nw < 250 ? 13 : 16,
                notchTopGap: 0,
                surfaceTop: nh + 4,
              },
            },
            snapshot: sample,
            pointer: { x: 420, y: 320 },
          };
        }
        if (channel === 'maki:resize') {
          return { ok: true };
        }
        if (channel === 'maki:action') {
          if (payload?.type === 'open') {
            shellListeners.forEach((callback) => callback({ state: 'panel', platform: 'darwin' }));
          } else if (payload?.type === 'collapse') {
            shellListeners.forEach((callback) => callback({ state: 'compact', platform: 'darwin' }));
          } else if (payload?.type === 'prompt') {
            const prompt = payload.text;
            const reply = prompt.toLowerCase().includes('chess')
              ? 'Chessboard is on your screen.'
              : prompt.toLowerCase().includes('tic')
                ? 'Tic-tac-toe is on your screen.'
                : 'Done. It’s on your screen.';
            sample.lastReply = { text: reply, at: Date.now() };
            stateListeners.forEach((callback) => callback(sample));
          }
          return { ok: true };
        }
        return null;
      },
      send: () => {},
      onState: (callback) => { stateListeners.push(callback); return () => {}; },
      onShell: (callback) => { shellListeners.push(callback); return () => {}; },
      onPointer: (callback) => { pointerListeners.push(callback); return () => {}; },
    };
  }

  boot();
})();
