'use strict';

(() => {
  const params = new URLSearchParams(location.search);
  const previewShell = params.get('shell') || 'compact';
  const previewView = params.get('view') || '';
  const previewThread = params.get('thread') || '';
  const previewNotch = (params.get('notch') || '264x32').split('x').map(Number);
  const previewBridge = window.maki ? null : createPreviewBridge(previewShell);
  const bridge = window.maki || previewBridge;

  const $ = (id) => document.getElementById(id);
  const dom = {
    notchShell: $('notchShell'),
    eyeCanvas: $('eyeCanvas'),
    backdrop: $('backdropCanvas'),
    surfaceWrap: $('surfaceWrap'),
    glanceView: $('glanceView'),
    glanceForm: $('glanceForm'),
    glanceInput: $('glanceInput'),
    glanceSend: $('glanceSend'),
    glanceReply: $('glanceReply'),
    glanceStatus: $('glanceStatus'),
    glanceVoice: $('glanceVoice'),
    glanceOpen: $('glanceOpen'),
    glanceTask: $('glanceTask'),
    glanceTaskTitle: $('glanceTaskTitle'),
    glanceQuestions: $('glanceQuestions'),
    workspaceView: $('workspaceView'),
    railStatus: $('railStatus'),
    railStatusText: $('railStatusText'),
    railToggle: $('railToggle'),
    newChatButton: $('newChatButton'),
    railScroll: $('railScroll'),
    homeRowHost: $('homeRowHost'),
    taskCount: $('taskCount'),
    filterChatsButton: $('filterChatsButton'),
    selectModeButton: $('selectModeButton'),
    newFolderButton: $('newFolderButton'),
    railFilter: $('railFilter'),
    railFilterInput: $('railFilterInput'),
    railFilterClear: $('railFilterClear'),
    bulkBar: $('bulkBar'),
    taskList: $('taskList'),
    voiceButton: $('voiceButton'),
    voiceLabel: $('voiceLabel'),
    voiceShortcut: $('voiceShortcut'),
    controlButton: $('controlButton'),
    mainPane: $('mainPane'),
    chatCrumb: $('chatCrumb'),
    chatTitle: $('chatTitle'),
    chatSubtitle: $('chatSubtitle'),
    chatModelButton: $('chatModelButton'),
    chatModelText: $('chatModelText'),
    chatStatusChip: $('chatStatusChip'),
    stopButton: $('stopButton'),
    messageScroll: $('messageScroll'),
    transcript: $('transcript'),
    questionHost: $('questionHost'),
    composerForm: $('composerForm'),
    composerInput: $('composerInput'),
    voiceToggle: $('voiceToggle'),
    sendButton: $('sendButton'),
    composerStop: $('composerStop'),
    composerHint: $('composerHint'),
    composerStatus: $('composerStatus'),
    controlView: $('controlView'),
    controlTitle: $('controlTitle'),
    controlBack: $('controlBack'),
    controlTabs: $('controlTabs'),
    controlScroll: $('controlScroll'),
    controlHost: $('controlHost'),
  };

  const ui = {
    shell: 'compact',
    snapshot: null,
    controlOpen: false,
    controlTab: 'general',
    selectedThreadId: null,
    pendingThreadSelection: null,
    sidebarAction: null,
    collapsedFolders: loadCollapsedFolders(),
    selectMode: false,
    selectedThreads: new Set(),
    selectionAnchor: null,
    chatFilter: '',
    filterOpen: false,
    drag: null,
    justDraggedAt: 0,
    pointer: { x: 0, y: 0 },
    noticeText: '',
    noticeUntil: 0,
    noticeTimer: null,
    noticeShownId: null,
    questionSig: '',
    voice: null,
    voiceApplied: '',
    reduceMotion: false,
    sidebarSig: '',
    headerSig: '',
    transcriptSig: '',
    transcriptMsgsSig: '',
    transcriptLiveSig: '',
    transcriptThreadId: '',
    headerTitle: '',
    statusKey: '',
    voiceButtonsKey: '',
    composerStateKey: '',
    stopStateKey: '',
    controlSig: '',
    controlTabsSig: '',
    resizeScheduled: false,
    resizeForce: false,
    lastRequestedHeight: 0,
    forceScroll: false,
    pendingFocus: false,
    pendingInputText: '',
    glanceTaskId: '',
    glanceTaskKey: '',
    glanceAskAt: 0,
    glanceAskPending: false,
    glanceReply: null,
    glanceReplyKey: '',
    expanded: false,
    closeTimer: 0,
  };

  // ─── Helpers ──────────────────────────────────────────────────────────

  function invokeAction(type, payload = {}) {
    return Promise.resolve(bridge.invoke('maki:action', { type, ...payload })).catch(() => null);
  }

  function setText(el, text) {
    if (el && el.textContent !== text) el.textContent = text;
  }

  function setHidden(el, hidden) {
    if (el && el.hidden !== Boolean(hidden)) el.hidden = Boolean(hidden);
  }

  function setAttr(el, name, value) {
    if (!el) return;
    const next = String(value);
    if (el.getAttribute(name) !== next) el.setAttribute(name, next);
  }

  function setClass(el, name, on) {
    if (el && el.classList.contains(name) !== Boolean(on)) el.classList.toggle(name, Boolean(on));
  }

  function setBodyData(key, value) {
    const next = String(value ?? '');
    if ((document.body.dataset[key] ?? '') !== next) document.body.dataset[key] = next;
  }

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (key === 'class') el.className = value;
      else if (key === 'dataset') Object.assign(el.dataset, value);
      else if (key === 'style' && typeof value === 'object') Object.assign(el.style, value);
      else if (key === 'html') el.innerHTML = value;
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

  const ICONS = {
    spinner: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="5.4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-dasharray="22 12" stroke-linecap="round"/></svg>',
    check: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.2 8.4l3.1 3.1 6.5-6.9" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    alert: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2.6l5.8 10.2H2.2L8 2.6z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M8 6.4v3.1M8 11.3v.2" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    clock: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="5.5" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 4.9V8l2.1 1.3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>',
    dash: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 8h8" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>',
    bolt: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8.9 1.8 3.5 9.1h3.7l-.9 5.1L11.9 7H8.2l.7-5.2z" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/></svg>',
    chevron: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3.2 10.8 8 6 12.8" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    folder: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.8 4.3c0-.7.5-1.2 1.2-1.2h3l1.3 1.4h5.7c.7 0 1.2.5 1.2 1.2v6.2c0 .7-.5 1.2-1.2 1.2H3c-.7 0-1.2-.5-1.2-1.2V4.3z" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>',
    trash: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.8 4.2h10.4M6.2 4.2V2.9h3.6v1.3M4.2 4.2l.6 8.1c0 .6.5 1 1.1 1h4.2c.6 0 1-.4 1.1-1l.6-8.1M6.6 6.8v4M9.4 6.8v4" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    pencil: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10.4 2.9 13.1 5.6 6.2 12.5 2.9 13.1 3.5 9.8 10.4 2.9zM9.3 4 12 6.7" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    select: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2.4" y="2.4" width="11.2" height="11.2" rx="2.6" fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M5.2 8.1 7.1 10l3.7-4" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  };

  const WORKER_LABEL = {
    queued: 'Queued',
    pending: 'Queued',
    running: 'Working',
    waiting_approval: 'Needs approval',
    complete: 'Done',
    error: 'Failed',
    cancelled: 'Stopped',
    interrupted: 'Interrupted',
  };

  const THREAD_LABEL = {
    working: 'Working',
    waiting: 'Needs you',
    done: 'Done',
    failed: 'Failed',
    interrupted: 'Interrupted',
  };

  function statusGlyphKey(status) {
    switch (status) {
      case 'working':
      case 'queued':
      case 'pending':
      case 'running':
        return 'spinner';
      case 'waiting':
      case 'waiting_approval':
        return 'clock';
      case 'done':
      case 'complete':
        return 'check';
      case 'failed':
      case 'error':
        return 'alert';
      default:
        return 'dash';
    }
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
    if (days < 7) return `${days}d ago`;
    return date.toLocaleDateString([], { month: 'short', day: 'numeric' });
  }

  function dayLabel(value) {
    const date = parseDate(value);
    if (!date) return '';
    const today = new Date();
    const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
    const sameDay = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
    if (sameDay(date, today)) return 'Today';
    if (sameDay(date, yesterday)) return 'Yesterday';
    const opts = { month: 'short', day: 'numeric' };
    if (date.getFullYear() !== today.getFullYear()) opts.year = 'numeric';
    return date.toLocaleDateString([], opts);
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
    if (isBusy(snapshot) || snapshot.voice?.active) return 'working';
    if (snapshot.activeTask && ['working', 'waiting'].includes(snapshot.activeTask.status)) return 'working';
    const activeWorkers = arrays(snapshot.workers).filter((w) => ['running', 'queued', 'pending', 'waiting_approval'].includes(String(w.status || '')));
    if (activeWorkers.length) return 'working';
    if (snapshot.lastReply && Date.now() - (snapshot.lastReply.at || 0) < 1800) return 'happy';
    if (snapshot.status?.profile?.paused) return 'waiting';
    return 'idle';
  }

  // ─── Safe rich text ───────────────────────────────────────────────────

  function appendInline(parent, text) {
    const pattern = /(\*\*[^*]+\*\*|`[^`]+`|https?:\/\/[^\s<>"')]+)/g;
    let last = 0;
    let match;
    while ((match = pattern.exec(text))) {
      if (match.index > last) parent.append(document.createTextNode(text.slice(last, match.index)));
      const token = match[0];
      if (token.startsWith('**')) {
        const strong = document.createElement('strong');
        strong.textContent = token.slice(2, -2);
        parent.append(strong);
      } else if (token.startsWith('`')) {
        const code = document.createElement('code');
        code.textContent = token.slice(1, -1);
        parent.append(code);
      } else {
        const link = document.createElement('a');
        link.href = token;
        link.rel = 'noreferrer';
        link.textContent = token;
        link.addEventListener('click', (event) => event.preventDefault());
        parent.append(link);
      }
      last = match.index + token.length;
    }
    if (last < text.length) parent.append(document.createTextNode(text.slice(last)));
  }

  function richText(text) {
    const frag = document.createDocumentFragment();
    const blocks = String(text || '').replace(/\r\n/g, '\n').split(/\n{2,}/);
    for (const block of blocks) {
      const trimmed = block.trim();
      if (!trimmed) continue;
      const lines = trimmed.split('\n');
      const listPattern = /^\s*([-*•]|\d+[.)])\s+/;
      const isList = lines.every((line) => listPattern.test(line));
      if (isList) {
        const ordered = lines.every((line) => /^\s*\d+[.)]\s+/.test(line));
        const list = document.createElement(ordered ? 'ol' : 'ul');
        for (const line of lines) {
          const item = document.createElement('li');
          appendInline(item, line.replace(listPattern, ''));
          list.append(item);
        }
        frag.append(list);
      } else {
        const p = document.createElement('p');
        lines.forEach((line, index) => {
          if (index) p.append(document.createElement('br'));
          appendInline(p, line);
        });
        frag.append(p);
      }
    }
    if (!frag.childNodes.length) {
      const p = document.createElement('p');
      p.textContent = String(text || '');
      frag.append(p);
    }
    return frag;
  }

  // ─── Eyes ─────────────────────────────────────────────────────────────

  const eyeState = {
    canvas: null,
    ctx: null,
    width: 156,
    height: 32,
    hasNotch: false,
    earWidth: 0,
    gaze: { x: 0, y: 0 },
    target: { x: 0, y: 0 },
    raf: null,
    last: 0,
    activeUntil: 0,
  };

  function setupEyes() {
    eyeState.canvas = dom.eyeCanvas;
    eyeState.ctx = eyeState.canvas.getContext('2d');
    resizeEyes();
    drawEyes(performance.now());
  }

  function resizeEyes() {
    if (!dom.notchShell) return;
    const rect = dom.notchShell.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    eyeState.rect = { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
    const dpr = Math.min(2.5, window.devicePixelRatio || 1);
    eyeState.width = rect.width;
    eyeState.height = rect.height;
    eyeState.canvas.width = Math.round(rect.width * dpr);
    eyeState.canvas.height = Math.round(rect.height * dpr);
    eyeState.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawEyes(performance.now());
  }

  function drawEyes(now) {
    const ctx = eyeState.ctx;
    if (!ctx) return;
    const w = eyeState.width;
    const h = eyeState.height;
    ctx.clearRect(0, 0, w, h);
    const mood = document.body.dataset.mood || 'idle';
    const win = document.body.dataset.platform === 'win32';
    const notched = !win && eyeState.hasNotch && eyeState.earWidth >= 20;
    // On notched Macs, center each eye squarely inside its own left/right black
    // wing OUTSIDE the physical Apple camera cutout so the eyes visibly wrap
    // around the notch instead of sitting behind it.
    const eyeEdge = notched
      ? eyeState.earWidth * 0.5
      : (win ? 24 : 28);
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
      eyeH = 2.8;
    }
    const maxGx = notched ? Math.min(2.8, Math.max(1.5, eyeState.earWidth * 0.16)) : 3.2;
    const gx = ui.reduceMotion ? 0 : clamp(eyeState.gaze.x, -maxGx, maxGx);
    const gy = ui.reduceMotion ? 0 : eyeState.gaze.y;
    ctx.fillStyle = offline ? 'rgba(247, 243, 232, 0.4)' : '#f7f3e8';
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
    const dt = Math.min(32, Math.max(1, now - (eyeState.last || now)));
    eyeState.last = now;
    // Critically damped 120Hz-ready exponential smoothing (~62ms time constant).
    const k = 1 - Math.exp(-dt / 62);
    const dx = eyeState.target.x - eyeState.gaze.x;
    const dy = eyeState.target.y - eyeState.gaze.y;
    eyeState.gaze.x += dx * k;
    eyeState.gaze.y += dy * k;
    drawEyes(now);
    const settled = Math.abs(dx) < 0.025 && Math.abs(dy) < 0.025;
    if (!settled || now < eyeState.activeUntil) requestEyeFrame();
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  let eyeGazeRaf = 0;

  function scheduleEyeGaze() {
    if (eyeGazeRaf) return;
    eyeGazeRaf = requestAnimationFrame(() => {
      eyeGazeRaf = 0;
      updateEyeGaze();
    });
  }

  function updateEyeGaze() {
    if (!dom.notchShell) return;
    const rect = eyeState.rect || dom.notchShell.getBoundingClientRect();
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

  // ─── Quiet contour backdrop ───────────────────────────────────────────
  //
  // A static, monochrome topographic field drawn once per size: marching
  // squares over value noise and a few soft hills, in white at very low
  // opacity. No stars, washes, color arcs, or pointer tracking.

  const backdrop = {
    canvas: null,
    ctx: null,
    w: 0,
    h: 0,
    dpr: 1,
  };

  function hash2(ix, iy, seed) {
    let value = Math.imul(ix | 0, 374761393) + Math.imul(iy | 0, 668265263) + Math.imul(seed | 0, 1274126177);
    value = Math.imul(value ^ (value >>> 13), 1274126177);
    value ^= value >>> 16;
    return (value >>> 0) / 4294967295;
  }

  function smoothstep(t) {
    return t * t * (3 - 2 * t);
  }

  function valueNoise(x, y, seed) {
    const ix = Math.floor(x);
    const iy = Math.floor(y);
    const fx = smoothstep(x - ix);
    const fy = smoothstep(y - iy);
    const a = hash2(ix, iy, seed);
    const b = hash2(ix + 1, iy, seed);
    const c = hash2(ix, iy + 1, seed);
    const d = hash2(ix + 1, iy + 1, seed);
    return a + (b - a) * fx + (c - a) * fy + (a - b - c + d) * fx * fy;
  }

  function terrain(px, py) {
    const noise =
      valueNoise(px * 2.4 + 1.3, py * 2.4 + 0.7, 17) * 0.55 +
      valueNoise(px * 5.2 + 4.2, py * 5.2 + 2.8, 31) * 0.3 +
      valueNoise(px * 11 + 7.7, py * 11 + 1.1, 53) * 0.15;
    const hill = (cx, cy, sx, sy, amp) => {
      const dx = (px - cx) / sx;
      const dy = (py - cy) / sy;
      return amp * Math.exp(-(dx * dx + dy * dy) * 0.5);
    };
    return (
      noise * 0.45 +
      hill(0.78, 0.18, 0.2, 0.22, 0.62) +
      hill(0.18, 0.82, 0.22, 0.2, 0.46) +
      hill(0.5, 0.5, 0.12, 0.16, 0.22)
    );
  }

  function drawBackdrop() {
    const ctx = backdrop.ctx;
    const w = backdrop.w;
    const h = backdrop.h;
    if (!ctx || !w || !h) return;
    ctx.clearRect(0, 0, w, h);
    const step = 6;
    const cols = Math.ceil(w / step) + 2;
    const rows = Math.ceil(h / step) + 2;
    const vals = new Float32Array(cols * rows);
    let lo = Infinity;
    let hi = -Infinity;
    for (let j = 0; j < rows; j += 1) {
      for (let i = 0; i < cols; i += 1) {
        const value = terrain((i * step) / h, (j * step) / h);
        vals[j * cols + i] = value;
        if (value < lo) lo = value;
        if (value > hi) hi = value;
      }
    }
    const span = hi - lo || 1;
    for (let k = 0; k < vals.length; k += 1) vals[k] = (vals[k] - lo) / span;
    const levelCount = 18;
    const levels = [];
    for (let k = 1; k < levelCount; k += 1) {
      levels.push({ level: k / levelCount, major: k % 4 === 0, segs: [] });
    }
    for (let j = 0; j < rows - 1; j += 1) {
      const y0 = j * step;
      const y1 = y0 + step;
      for (let i = 0; i < cols - 1; i += 1) {
        const x0 = i * step;
        const x1 = x0 + step;
        const v00 = vals[j * cols + i];
        const v10 = vals[j * cols + i + 1];
        const v11 = vals[(j + 1) * cols + i + 1];
        const v01 = vals[(j + 1) * cols + i];
        const cmin = Math.min(v00, v10, v11, v01);
        const cmax = Math.max(v00, v10, v11, v01);
        for (const lv of levels) {
          const level = lv.level;
          if (level <= cmin || level >= cmax) continue;
          const pts = [];
          if ((v00 < level) !== (v10 < level)) {
            const t = (level - v00) / (v10 - v00);
            pts.push(x0 + t * step, y0);
          }
          if ((v10 < level) !== (v11 < level)) {
            const t = (level - v10) / (v11 - v10);
            pts.push(x1, y0 + t * step);
          }
          if ((v11 < level) !== (v01 < level)) {
            const t = (level - v11) / (v01 - v11);
            pts.push(x1 - t * step, y1);
          }
          if ((v01 < level) !== (v00 < level)) {
            const t = (level - v01) / (v00 - v01);
            pts.push(x0, y1 - t * step);
          }
          if (pts.length === 4) {
            lv.segs.push(pts[0], pts[1], pts[2], pts[3]);
          } else if (pts.length === 8) {
            const mx = (x0 + x1) / 2;
            const my = (y0 + y1) / 2;
            lv.segs.push(pts[0], pts[1], mx, my, mx, my, pts[2], pts[3]);
            lv.segs.push(pts[4], pts[5], mx, my, mx, my, pts[6], pts[7]);
          }
        }
      }
    }
    ctx.lineCap = 'round';
    for (const lv of levels) {
      if (!lv.segs.length) continue;
      ctx.beginPath();
      for (let s = 0; s < lv.segs.length; s += 4) {
        ctx.moveTo(lv.segs[s], lv.segs[s + 1]);
        ctx.lineTo(lv.segs[s + 2], lv.segs[s + 3]);
      }
      ctx.strokeStyle = `rgba(244, 242, 238, ${lv.major ? 0.065 : 0.03})`;
      ctx.lineWidth = lv.major ? 0.85 : 0.65;
      ctx.stroke();
    }
  }

  function setupBackdrop() {
    backdrop.canvas = dom.backdrop;
    if (!backdrop.canvas) return;
    backdrop.ctx = backdrop.canvas.getContext('2d');
    resizeBackdrop();
  }

  function resizeBackdrop() {
    const canvas = backdrop.canvas;
    if (!canvas || ui.shell !== 'panel' || ui.controlOpen) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const width = Math.round(rect.width);
    const height = Math.round(rect.height);
    if (backdrop.w === width && backdrop.h === height && backdrop.dpr === dpr) return;
    backdrop.w = width;
    backdrop.h = height;
    backdrop.dpr = dpr;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    backdrop.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawBackdrop();
  }

  // ─── Surface sizing & shell ───────────────────────────────────────────

  function visibleSurface() {
    if (ui.shell === 'glance') return dom.glanceView;
    if (ui.shell === 'panel') return dom.workspaceView;
    return null;
  }

  function requestResize(force = false) {
    if (force) ui.resizeForce = true;
    if (ui.resizeScheduled) return;
    ui.resizeScheduled = true;
    requestAnimationFrame(() => {
      ui.resizeScheduled = false;
      const mustResize = ui.resizeForce;
      ui.resizeForce = false;
      if (ui.shell === 'compact' || dom.surfaceWrap.hidden) return;
      const surface = visibleSurface();
      if (!surface || surface.hidden) return;
      const desired = Math.ceil(surface.getBoundingClientRect().bottom + 8);
      if (!mustResize && Math.abs(desired - ui.lastRequestedHeight) < 1) return;
      ui.lastRequestedHeight = desired;
      Promise.resolve(bridge.invoke('maki:resize', { height: desired })).catch(() => {});
    });
  }

  function applyNotchMetrics(metrics) {
    if (!metrics) return;
    const root = document.documentElement.style;
    if (Number.isFinite(Number(metrics.notchWidth))) root.setProperty('--notch-width', `${Math.round(Number(metrics.notchWidth))}px`);
    if (Number.isFinite(Number(metrics.hardwareNotchWidth))) root.setProperty('--notch-hw-width', `${Math.round(Number(metrics.hardwareNotchWidth))}px`);
    if (Number.isFinite(Number(metrics.earWidth))) root.setProperty('--notch-ear', `${Math.round(Number(metrics.earWidth))}px`);
    if (Number.isFinite(Number(metrics.notchHeight))) root.setProperty('--notch-height', `${Math.round(Number(metrics.notchHeight))}px`);
    if (Number.isFinite(Number(metrics.notchRadius))) root.setProperty('--notch-radius', `${Math.round(Number(metrics.notchRadius))}px`);
    if (Number.isFinite(Number(metrics.notchTopGap))) root.setProperty('--notch-top-gap', `${Math.round(Number(metrics.notchTopGap))}px`);
    if (Number.isFinite(Number(metrics.surfaceTop))) root.setProperty('--surface-top', `${Math.round(Number(metrics.surfaceTop))}px`);
    eyeState.hasNotch = Boolean(metrics.hasNotch);
    eyeState.earWidth = eyeState.hasNotch ? Math.max(24, Number(metrics.earWidth) || 36) : 0;
    document.body.dataset.hasNotch = eyeState.hasNotch ? 'true' : 'false';
  }

  function applyShell(shell) {
    if (!shell) return;
    const state = typeof shell === 'string' ? shell : shell.state;
    if (typeof shell === 'object' && shell.platform) document.body.dataset.platform = shell.platform;
    if (typeof shell === 'object' && shell.metrics) applyNotchMetrics(shell.metrics);
    const wasOpen = ui.shell === 'glance' || ui.shell === 'panel';
    ui.shell = state || 'compact';
    const open = ui.shell === 'glance' || ui.shell === 'panel';
    if (!open) {
      clearTimeout(ui.closeTimer);
      ui.controlOpen = false;
      ui.glanceAskAt = 0;
      ui.glanceAskPending = false;
      ui.glanceReply = null;
      ui.glanceReplyKey = '';
      setHidden(dom.glanceReply, true);
      document.body.dataset.view = 'bar';
      dom.notchShell.setAttribute('aria-expanded', 'false');
      if (wasOpen && !dom.surfaceWrap.hidden) {
        // Slide the same surface back up into the notch. Keep the previous
        // shell attribute until the animation finishes so the glance/panel
        // geometry never jumps to full size mid-close.
        dom.surfaceWrap.classList.add('is-closing');
        ui.closeTimer = setTimeout(() => {
          dom.surfaceWrap.hidden = true;
          dom.surfaceWrap.classList.remove('is-closing');
          dom.glanceView.hidden = true;
          dom.workspaceView.hidden = true;
          document.body.dataset.shell = 'compact';
          requestAnimationFrame(resizeEyes);
        }, 155);
        return;
      }
      dom.surfaceWrap.hidden = true;
      dom.glanceView.hidden = true;
      dom.workspaceView.hidden = true;
      document.body.dataset.shell = 'compact';
      updateAll(true);
      requestAnimationFrame(resizeEyes);
      requestResize(true);
      return;
    }
    clearTimeout(ui.closeTimer);
    clearTimeout(ui.backdropTimer);
    dom.surfaceWrap.classList.remove('is-closing');
    document.body.dataset.shell = ui.shell;
    if (!wasOpen) ui.lastRequestedHeight = 0;
    dom.surfaceWrap.hidden = false;
    dom.glanceView.hidden = ui.shell !== 'glance';
    dom.workspaceView.hidden = ui.shell !== 'panel';
    if (ui.shell === 'glance') {
      document.body.dataset.view = 'bar';
      renderGlance();
      if (ui.pendingInputText) {
        dom.glanceInput.value = ui.pendingInputText;
        ui.pendingInputText = '';
      }
    } else {
      invokeAction('view', { view: ui.controlOpen ? 'control' : 'workspace' });
      syncWorkspaceVisibility();
      if (ui.pendingInputText) {
        dom.composerInput.value = ui.pendingInputText;
        ui.pendingInputText = '';
        autosizeComposer();
      }
      renderWorkspace(true);
      if (!ui.controlOpen) requestAnimationFrame(() => { if (ui.shell === 'panel' && !ui.controlOpen) focusComposer(); });
    }
    dom.notchShell.setAttribute('aria-expanded', ui.shell === 'panel' ? 'true' : 'false');
    requestAnimationFrame(() => {
      resizeEyes();
    });
    // Defer heavy marching-squares contour backdrop rasterization until AFTER
    // the 220ms open animation finishes so frames 0..220ms stay locked at 120 FPS.
    if (ui.shell === 'panel' && !ui.controlOpen) {
      ui.backdropTimer = setTimeout(() => {
        if (ui.shell === 'panel' && !ui.controlOpen) resizeBackdrop();
      }, 235);
    }
    updateAll(true);
    requestResize(true);
  }

  function syncWorkspaceVisibility() {
    const control = ui.controlOpen;
    dom.mainPane.hidden = control;
    dom.controlView.hidden = !control;
    dom.controlButton.setAttribute('aria-pressed', control ? 'true' : 'false');
    if (!control && ui.shell === 'panel') {
      requestAnimationFrame(() => resizeBackdrop());
    }
  }

  function collapse() {
    bridge.invoke('maki:action', { type: 'collapse' }).catch(() => {});
  }

  function openPanel() {
    invokeAction('open');
  }

  function focusComposer() {
    if (ui.shell !== 'panel' || ui.controlOpen) return;
    try {
      dom.composerInput.focus({ preventScroll: true });
      const length = dom.composerInput.value.length;
      dom.composerInput.setSelectionRange(length, length);
    } catch {
      // focus can race the window show
    }
  }

  function autosizeComposer() {
    const input = dom.composerInput;
    input.style.height = 'auto';
    const scroll = input.scrollHeight;
    const next = Math.min(112, Math.max(24, scroll));
    const nextHeight = `${next}px`;
    if (input.style.height !== nextHeight) input.style.height = nextHeight;
    const overflow = scroll > 112 ? 'auto' : 'hidden';
    if (input.style.overflowY !== overflow) input.style.overflowY = overflow;
  }

  // ─── Chrome, voice & status ───────────────────────────────────────────

  let noticeTick = 0;

  function statusStateText(snapshot) {
    if (ui.noticeText && Date.now() < ui.noticeUntil) return { text: ui.noticeText, state: 'notice' };
    const voice = snapshot?.voice || {};
    if (voice.active) {
      if (voice.starting) return { text: 'Mic warming up…', state: 'working' };
      if (voice.finishing) return { text: 'Wrapping voice…', state: 'working' };
      if (voice.transcript) return { text: `Hearing: ${shortText(voice.transcript, 46)}`, state: 'working' };
      if (isBusy(snapshot)) return { text: 'Voice live · speak to steer', state: 'working' };
      return { text: 'Voice live · just talk', state: 'working' };
    }
    if (!snapshot || snapshot.connection !== 'live') return { text: 'Offline: gateway not answering', state: 'offline' };
    if (snapshot.status?.profile?.paused) return { text: 'Paused', state: 'idle' };
    const desktop = snapshot.desktop || {};
    if (desktop.delivering) {
      const step = desktop.total ? ` · ${desktop.step}/${desktop.total}` : '';
      return { text: `Driving ${shortText(desktop.label || 'the desktop', 40)}${step}`, state: 'working' };
    }
    if (isBusy(snapshot)) {
      if (snapshot.activePrompt) return { text: `Working: ${shortText(snapshot.activePrompt, 44)}`, state: 'working' };
      return { text: 'Working', state: 'working' };
    }
    const task = activeTaskThread();
    if (task) {
      return task.status === 'waiting'
        ? { text: 'Needs you', state: 'working' }
        : { text: 'Working', state: 'working' };
    }
    if (snapshot.lastReply?.text && Date.now() - (snapshot.lastReply.at || 0) < 2500) {
      return { text: 'Done on screen', state: 'idle' };
    }
    return { text: 'Ready', state: 'idle' };
  }

  function showNotice(text) {
    if (!text) return;
    ui.noticeText = shortText(text, 110);
    ui.noticeUntil = Date.now() + 6000;
    clearTimeout(ui.noticeTimer);
    ui.noticeTimer = setTimeout(() => {
      ui.noticeText = '';
      ui.noticeUntil = 0;
      updateStatusTexts();
    }, 6100);
    updateStatusTexts();
  }

  function updateStatusTexts() {
    const s = ui.snapshot;
    if (!s) return;
    const { text, state } = statusStateText(s);
    const key = `${text}|${state}`;
    if (ui.statusKey === key) return;
    ui.statusKey = key;
    for (const el of [dom.glanceStatus, dom.composerStatus]) {
      if (!el) continue;
      setText(el, text);
      if (el.dataset.state !== state) el.dataset.state = state;
      if (el.title !== text) el.title = text;
    }
  }

  function updateBody() {
    const s = ui.snapshot;
    if (!s) return;
    const live = s.connection === 'live';
    setBodyData('connection', live ? 'live' : 'offline');
    setBodyData('mood', moodFor(s));
    setBodyData('reducedMotion', ui.reduceMotion ? 'true' : 'false');
    setBodyData('platform', s.platform || document.body.dataset.platform || 'darwin');
    setBodyData('unread', (s.threadUnread || 0) > 0 ? 'true' : 'false');
    // Rail status mark
    let pillState = 'live';
    let pillText = 'Ready';
    if (!live) {
      pillState = 'offline';
      pillText = 'Offline';
    } else if (s.status?.profile?.paused) {
      pillState = 'paused';
      pillText = 'Paused';
    } else if (isBusy(s) || (s.threadActive || 0) > 0 || s.voice?.active) {
      pillState = 'working';
      pillText = 'Working';
    }
    if (dom.railStatus.dataset.state !== pillState) dom.railStatus.dataset.state = pillState;
    setText(dom.railStatusText, pillText);
  }

  function syncVoiceButtons() {
    const s = ui.snapshot;
    if (!s) return;
    const voice = s.voice || {};
    ui.voice = voice;
    const supported = voice.supported !== false;
    const active = Boolean(voice.active);
    const shortcut = voice.shortcut || (s.platform === 'win32' ? 'Ctrl+Shift+M' : '⌘⇧M');
    const key = `${supported ? 1 : 0}|${active ? 1 : 0}|${shortcut}`;
    if (ui.voiceButtonsKey === key) return;
    ui.voiceButtonsKey = key;
    setHidden(dom.glanceVoice, !supported);
    setText(dom.glanceVoice, `${shortcut} ${active ? 'voice live · end' : 'talk'}`);
    setClass(dom.glanceVoice, 'is-live', active);
    setAttr(dom.glanceVoice, 'aria-pressed', active ? 'true' : 'false');
    const voiceTitle = active ? 'End live voice mode' : 'Start live voice mode';
    if (dom.glanceVoice.title !== voiceTitle) dom.glanceVoice.title = voiceTitle;

    setHidden(dom.voiceButton, false);
    if (dom.voiceButton.disabled === supported) dom.voiceButton.disabled = !supported;
    setClass(dom.voiceButton, 'is-live', active);
    setAttr(dom.voiceButton, 'aria-pressed', active ? 'true' : 'false');
    setText(dom.voiceLabel, supported ? (active ? 'End voice' : 'Talk') : 'Voice unavailable');
    setText(dom.voiceShortcut, shortcut);

    setHidden(dom.voiceToggle, !supported);
    setClass(dom.voiceToggle, 'is-live', active);
    setAttr(dom.voiceToggle, 'aria-pressed', active ? 'true' : 'false');
    if (dom.voiceToggle.title !== voiceTitle) dom.voiceToggle.title = voiceTitle;
    setAttr(dom.voiceToggle, 'aria-label', voiceTitle);
    if (dom.voiceToggle.disabled === supported) dom.voiceToggle.disabled = !supported;
  }

  function syncVoiceTranscript() {
    const voice = ui.voice || {};
    const active = Boolean(voice.active);
    const composerVisible = ui.shell === 'panel' && !ui.controlOpen;
    const target = composerVisible ? dom.composerInput : dom.glanceInput;
    if (active) {
      const transcript = String(voice.transcript || '');
      if (target && target.value !== transcript) {
        target.value = transcript;
        if (composerVisible) autosizeComposer();
      }
      ui.voiceApplied = transcript;
    } else if (ui.voiceApplied) {
      for (const el of [dom.composerInput, dom.glanceInput]) {
        if (el.value === ui.voiceApplied) {
          el.value = '';
          if (el === dom.composerInput) {
            autosizeComposer();
            updateComposerState();
          }
        }
      }
      ui.voiceApplied = '';
    }
  }

  // ─── Glance ───────────────────────────────────────────────────────────

  function updateGlanceTask() {
    const s = ui.snapshot;
    if (!s) return;
    const active = s.activeTask && ['working', 'waiting', 'failed'].includes(s.activeTask.status) ? s.activeTask : null;
    const unread = s.threadUnread || 0;
    let mode = 'hidden';
    let id = '';
    let status = '';
    let label = '';
    let title = '';
    if (active) {
      mode = 'active';
      id = active.id;
      status = active.status;
      label = active.status === 'waiting' ? 'Needs you' : active.status === 'failed' ? 'Needs a look' : 'Working';
      title = active.title || 'Task';
    } else if (unread > 0) {
      mode = 'unread';
      status = 'done';
      label = 'History';
      title = `${unread} finished task${unread === 1 ? '' : 's'} waiting`;
    } else if (s.activeTask) {
      mode = 'past';
      id = s.activeTask.id;
      status = s.activeTask.status;
      label = THREAD_LABEL[s.activeTask.status] || 'Task';
      title = s.activeTask.title || 'Task';
    }
    const key = `${mode}|${id}|${status}|${label}|${title}`;
    if (ui.glanceTaskKey === key) return;
    ui.glanceTaskKey = key;
    ui.glanceTaskId = mode === 'active' || mode === 'past' ? id : '';
    setHidden(dom.glanceTask, mode === 'hidden');
    if (mode === 'hidden') return;
    if (dom.glanceTask.dataset.id !== id) dom.glanceTask.dataset.id = id;
    if (dom.glanceTask.dataset.status !== status) dom.glanceTask.dataset.status = status;
    setText(dom.glanceTask.querySelector('.glance-task-label'), label);
    setText(dom.glanceTaskTitle, title);
  }

  function renderGlanceReply() {
    const el = dom.glanceReply;
    if (!el) return;
    const s = ui.snapshot || {};
    const voice = s.voice || {};
    const reply = s.lastReply;
    const voiceSentAt = Number(voice.lastSentAt || 0);
    if (voice.active && voiceSentAt > ui.glanceAskAt) {
      ui.glanceAskAt = voiceSentAt;
      ui.glanceAskPending = true;
    }
    if (ui.glanceAskPending) {
      if (reply && String(reply.text || '').trim() && Number(reply.at || 0) >= ui.glanceAskAt) {
        ui.glanceReply = {
          at: Number(reply.at || 0),
          text: String(reply.text || '').trim(),
          failed: Boolean(reply.failed),
        };
        ui.glanceAskPending = false;
      }
    }
    let text = '';
    let state = '';
    let failed = false;
    if (ui.glanceReply) {
      text = ui.glanceReply.text;
      failed = Boolean(ui.glanceReply.failed);
    } else if (ui.glanceAskPending) {
      text = 'On it…';
      state = 'working';
    }
    const key = `${state}|${failed}|${text}`;
    if (ui.glanceReplyKey === key) return;
    ui.glanceReplyKey = key;
    setHidden(el, !text);
    if (!text) return;
    setText(el, text);
    setAttr(el, 'data-state', state);
    if (failed) setAttr(el, 'data-failed', 'true');
    else el.removeAttribute('data-failed');
  }

  function renderGlance() {
    const s = ui.snapshot;
    if (!s) return;
    syncVoiceTranscript();
    updateStatusTexts();
    renderGlanceReply();
    updateGlanceTask();
    const voice = s.voice || {};
    if (!voice.active) {
      dom.glanceInput.disabled = false;
    }
  }

  async function sendFromGlance() {
    const text = dom.glanceInput.value.trim();
    ui.pendingFocus = false;
    if (!text) {
      if (ui.shell === 'glance') {
        try {
          dom.glanceInput.focus({ preventScroll: true });
        } catch {
          // focus can race a window activation
        }
        invokeAction('focus');
      }
      return;
    }
    dom.glanceInput.value = '';
    // Keep the quick ask in the glance card: show a working row, then the
    // reply inline instead of pulling the full workspace open.
    ui.glanceAskAt = Date.now();
    ui.glanceAskPending = true;
    ui.glanceReply = null;
    ui.glanceReplyKey = '';
    ui.selectedThreadId = null;
    ui.pendingThreadSelection = { id: null, at: Date.now() };
    ui.transcriptSig = '';
    ui.forceScroll = true;
    renderGlanceReply();
    requestResize(true);
    await invokeAction('thread-home');
    await invokeAction('prompt', { text });
    if (ui.shell === 'glance') {
      try {
        dom.glanceInput.focus({ preventScroll: true });
      } catch {
        // focus can race a window activation
      }
    }
  }

  // ─── Questions ────────────────────────────────────────────────────────

  function updateQuestions() {
    const s = ui.snapshot;
    const questions = s && s.connection === 'live' ? arrays(s.questions) : [];
    const sig = JSON.stringify(questions.map((q) => [q.requestId, q.question, q.options, q.allowOther]));
    if (sig === ui.questionSig) return;
    ui.questionSig = sig;
    dom.questionHost.replaceChildren();
    dom.glanceQuestions.replaceChildren();
    dom.questionHost.hidden = !questions.length;
    dom.glanceQuestions.hidden = !questions.length;
    for (const question of questions) {
      dom.questionHost.append(renderQuestion(question));
      dom.glanceQuestions.append(renderQuestion(question, true));
    }
    requestResize();
  }

  function renderQuestion(question, compact = false) {
    const options = arrays(question.options);
    const slip = h('div', { class: `question-slip${compact ? ' is-compact' : ''}` },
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
      const form = h('form', { class: 'inline-form' }, input,
        h('button', { class: 'text-button', type: 'submit' }, 'Send'));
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

  // ─── Workspace: sidebar ───────────────────────────────────────────────

  function currentThread() {
    const s = ui.snapshot;
    if (!s) return null;
    if (ui.selectedThreadId) {
      const open = s.openThread;
      if (open && open.id === ui.selectedThreadId) return open;
      const meta = arrays(s.threads).find((thread) => thread.id === ui.selectedThreadId);
      return meta ? { ...meta, messages: null, loading: true } : null;
    }
    const home = s.homeThread;
    if (home && home.kind === 'resident') return home;
    if (s.residentThread) return { ...s.residentThread, messages: null, loading: true };
    return null;
  }

  function activeTaskThread() {
    const thread = currentThread();
    if (!thread || thread.loading || thread.kind === 'resident') return null;
    const active = (thread.activeWorkers || 0) > 0 || thread.status === 'working' || thread.status === 'waiting';
    return active ? thread : null;
  }

  function taskStatus(thread) {
    const status = String(thread.status || 'working');
    if (['working', 'queued', 'pending'].includes(status)) return 'working';
    if (['waiting', 'waiting_approval'].includes(status)) return 'waiting';
    if (['done', 'complete'].includes(status)) return 'done';
    if (['failed', 'error'].includes(status)) return 'failed';
    if (status === 'interrupted' || status === 'cancelled') return 'interrupted';
    return 'working';
  }

  function compactTime(value) {
    return relativeLabel(value).replace(/ ago$/, '').replace(/^just now$/, 'now');
  }

  const SIDEBAR_STORE_KEY = 'maki.sidebar.collapsedFolders.v1';

  function loadCollapsedFolders() {
    try {
      const raw = JSON.parse(localStorage.getItem('maki.sidebar.collapsedFolders.v1') || '[]');
      return new Set(Array.isArray(raw) ? raw.filter((value) => typeof value === 'string') : []);
    } catch {
      return new Set();
    }
  }

  function saveCollapsedFolders() {
    try {
      localStorage.setItem(SIDEBAR_STORE_KEY, JSON.stringify([...ui.collapsedFolders]));
    } catch {
      // Storage can be unavailable; collapse state is only cosmetic.
    }
  }

  function sidebarActionKey(action) {
    if (!action) return null;
    return [action.type, action.threadId || '', action.folderId || '', (action.threadIds || []).join(',')];
  }

  function pruneSidebarAction(s) {
    const threads = arrays(s.threads);
    const folders = arrays(s.folders);
    const threadIdSet = new Set(threads.map((thread) => thread.id));
    for (const id of [...ui.selectedThreads]) {
      if (!threadIdSet.has(id)) ui.selectedThreads.delete(id);
    }
    if (ui.selectionAnchor && !threadIdSet.has(ui.selectionAnchor)) ui.selectionAnchor = null;
    const action = ui.sidebarAction;
    if (!action) return;
    if (action.threadId && !threadIdSet.has(action.threadId)) ui.sidebarAction = null;
    if (action.folderId && !folders.some((folder) => folder.id === action.folderId)) ui.sidebarAction = null;
    if (action.threadIds) {
      action.threadIds = action.threadIds.filter((id) => threadIdSet.has(id));
      if (!action.threadIds.length && action.type !== 'create-folder') ui.sidebarAction = null;
    }
  }

  function toggleSidebarAction(action) {
    const current = ui.sidebarAction;
    const same = current
      && current.type === action.type
      && current.threadId === action.threadId
      && current.folderId === action.folderId
      && (current.threadIds || []).join(',') === (action.threadIds || []).join(',');
    ui.sidebarAction = same ? null : action;
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function closeSidebarAction() {
    if (!ui.sidebarAction) return;
    ui.sidebarAction = null;
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function toggleFolder(folderId) {
    if (ui.collapsedFolders.has(folderId)) ui.collapsedFolders.delete(folderId);
    else ui.collapsedFolders.add(folderId);
    saveCollapsedFolders();
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function clearThreadSelection(exitSelectMode = false) {
    const had = ui.selectedThreads.size > 0 || (exitSelectMode && ui.selectMode);
    ui.selectedThreads.clear();
    ui.selectionAnchor = null;
    if (exitSelectMode) ui.selectMode = false;
    if (ui.sidebarAction && ['bulk-move', 'bulk-delete'].includes(ui.sidebarAction.type)) {
      ui.sidebarAction = null;
    }
    if (had) {
      ui.sidebarSig = '';
      renderSidebar(true);
    }
  }

  function toggleSelectMode() {
    ui.selectMode = !ui.selectMode;
    if (!ui.selectMode) {
      ui.selectedThreads.clear();
      ui.selectionAnchor = null;
      if (ui.sidebarAction && ['bulk-move', 'bulk-delete'].includes(ui.sidebarAction.type)) {
        ui.sidebarAction = null;
      }
    }
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function filteredThreads(s) {
    const threads = arrays(s?.threads);
    const query = ui.chatFilter.trim().toLowerCase();
    if (!query) return threads;
    return threads.filter((thread) => {
      const hay = `${thread.title || ''} ${thread.preview || ''} ${thread.prompt || ''}`.toLowerCase();
      return hay.includes(query);
    });
  }

  function visibleThreadOrder(s) {
    const threads = filteredThreads(s);
    const folders = arrays(s?.folders);
    const folderIds = new Set(folders.map((folder) => folder.id));
    const byFolder = new Map(folders.map((folder) => [folder.id, []]));
    const loose = [];
    for (const thread of threads) {
      if (thread.folderId && folderIds.has(thread.folderId)) byFolder.get(thread.folderId).push(thread);
      else loose.push(thread);
    }
    const order = [];
    const filterActive = Boolean(ui.chatFilter.trim());
    for (const folder of folders) {
      if (!filterActive && ui.collapsedFolders.has(folder.id)) continue;
      for (const thread of byFolder.get(folder.id) || []) order.push(thread.id);
    }
    for (const thread of loose) order.push(thread.id);
    return order;
  }

  function toggleThreadSelected(threadId, { range = false } = {}) {
    if (!threadId) return;
    if (range && ui.selectionAnchor && ui.snapshot) {
      const order = visibleThreadOrder(ui.snapshot);
      const from = order.indexOf(ui.selectionAnchor);
      const to = order.indexOf(threadId);
      if (from !== -1 && to !== -1) {
        const [start, end] = from < to ? [from, to] : [to, from];
        for (let idx = start; idx <= end; idx += 1) ui.selectedThreads.add(order[idx]);
      } else {
        ui.selectedThreads.add(threadId);
      }
    } else if (ui.selectedThreads.has(threadId)) {
      ui.selectedThreads.delete(threadId);
    } else {
      ui.selectedThreads.add(threadId);
    }
    ui.selectionAnchor = threadId;
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function selectFolderThreads(folderId) {
    const threads = filteredThreads(ui.snapshot).filter((thread) => thread.folderId === folderId);
    if (!threads.length) return;
    const allAlready = threads.every((thread) => ui.selectedThreads.has(thread.id));
    if (allAlready) {
      for (const thread of threads) ui.selectedThreads.delete(thread.id);
    } else {
      for (const thread of threads) ui.selectedThreads.add(thread.id);
      ui.selectionAnchor = threads[0].id;
    }
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function selectAllVisibleThreads() {
    const order = visibleThreadOrder(ui.snapshot);
    for (const id of order) ui.selectedThreads.add(id);
    if (order.length) ui.selectionAnchor = order[0];
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function sidebarSignature(s) {
    return JSON.stringify({
      threads: arrays(s.threads).map((t) => [t.id, t.title, t.status, t.unread, t.updatedAt, t.workerCount, t.activeWorkers, t.preview, t.folderId || '']),
      folders: arrays(s.folders).map((f) => [f.id, f.name, f.position]),
      resident: s.residentThread ? [s.residentThread.unread, s.residentThread.updatedAt, s.residentThread.preview] : null,
      selected: ui.selectedThreadId,
      control: ui.controlOpen,
      unread: s.threadUnread,
      homePreview: latestHomePreview(s),
      action: sidebarActionKey(ui.sidebarAction),
      collapsed: [...ui.collapsedFolders].sort(),
      selectMode: ui.selectMode,
      checked: [...ui.selectedThreads].sort(),
      filter: ui.chatFilter,
      filterOpen: ui.filterOpen,
      dragKind: ui.drag?.active ? ui.drag.kind : '',
    });
  }

  function latestHomePreview(s) {
    const home = s.homeThread;
    if (home && arrays(home.messages).length) {
      const last = home.messages[home.messages.length - 1];
      return shortText(last.content || '', 90);
    }
    return s.residentThread?.preview || '';
  }

  function sideForm(placeholder, initialValue, submitLabel, onSubmit) {
    const input = h('input', { class: 'side-input', type: 'text', maxlength: '60', placeholder });
    input.value = initialValue || '';
    const form = h('form', {
      class: 'side-form',
      onsubmit: (event) => {
        event.preventDefault();
        const value = input.value.trim();
        if (!value) {
          input.focus();
          return;
        }
        onSubmit(value);
      },
    }, input, h('button', { class: 'side-btn', type: 'submit' }, submitLabel));
    return { form, input };
  }

  function submitThreadsMove(threadIds, folderId) {
    const ids = [...new Set(arrays(threadIds).filter(Boolean))];
    if (!ids.length) return;
    const targetFolder = folderId || '';
    if (ui.snapshot) {
      const threads = arrays(ui.snapshot.threads);
      const idSet = new Set(ids);
      const matched = threads.filter((thread) => idSet.has(thread.id));
      if (matched.length && matched.every((thread) => (thread.folderId || '') === targetFolder)) {
        for (const id of ids) ui.selectedThreads.delete(id);
        if (!ui.selectedThreads.size) ui.selectionAnchor = null;
        ui.sidebarAction = null;
        ui.sidebarSig = '';
        renderSidebar(true);
        return;
      }
    }
    if (targetFolder) {
      ui.collapsedFolders.delete(targetFolder);
      saveCollapsedFolders();
    }
    // Optimistic UI update so dragging/moving feels instantaneous.
    if (ui.snapshot) {
      const idSet = new Set(ids);
      for (const thread of arrays(ui.snapshot.threads)) {
        if (idSet.has(thread.id)) thread.folderId = targetFolder;
      }
      if (ui.snapshot.openThread && idSet.has(ui.snapshot.openThread.id)) {
        ui.snapshot.openThread.folderId = targetFolder;
      }
    }
    for (const id of ids) ui.selectedThreads.delete(id);
    if (!ui.selectedThreads.size) ui.selectionAnchor = null;
    ui.sidebarAction = null;
    ui.sidebarSig = '';
    renderSidebar(true);
    if (ids.length === 1) {
      invokeAction('thread-move', { threadId: ids[0], folderId: targetFolder || null });
    } else {
      invokeAction('thread-move', { threadIds: ids, folderId: targetFolder || null });
    }
  }

  function submitThreadMove(threadId, folderId) {
    submitThreadsMove([threadId], folderId);
  }

  function submitThreadsDelete(threadIds) {
    const ids = [...new Set(arrays(threadIds).filter(Boolean))];
    if (!ids.length) return;
    let deletedOpen = false;
    if (ui.snapshot) {
      const idSet = new Set(ids);
      ui.snapshot.threads = arrays(ui.snapshot.threads).filter((thread) => !idSet.has(thread.id));
      if (ui.selectedThreadId && idSet.has(ui.selectedThreadId)) {
        deletedOpen = true;
        ui.selectedThreadId = null;
        ui.snapshot.openThread = null;
        ui.pendingThreadSelection = { id: null, at: Date.now() };
        ui.transcriptSig = '';
      }
    }
    for (const id of ids) ui.selectedThreads.delete(id);
    if (!ui.selectedThreads.size) ui.selectionAnchor = null;
    ui.sidebarAction = null;
    ui.sidebarSig = '';
    renderSidebar(true);
    if (deletedOpen) renderWorkspace(true);
    if (ids.length === 1) {
      invokeAction('thread-delete', { threadId: ids[0] });
    } else {
      invokeAction('thread-delete', { threadIds: ids });
    }
  }

  function submitThreadDelete(threadId) {
    submitThreadsDelete([threadId]);
  }

  function submitFolderCreate(name, threadIds = []) {
    const ids = Array.isArray(threadIds)
      ? [...new Set(threadIds.filter(Boolean))]
      : (threadIds ? [threadIds] : []);
    for (const id of ids) ui.selectedThreads.delete(id);
    if (!ui.selectedThreads.size) ui.selectionAnchor = null;
    ui.sidebarAction = null;
    ui.sidebarSig = '';
    renderSidebar(true);
    const payload = { name };
    if (ids.length > 1) payload.threadIds = ids;
    else if (ids.length === 1) payload.threadId = ids[0];
    invokeAction('folder-create', payload);
  }

  function submitFolderDelete(folderId) {
    if (ui.snapshot) {
      ui.snapshot.folders = arrays(ui.snapshot.folders).filter((f) => f.id !== folderId);
      for (const thread of arrays(ui.snapshot.threads)) {
        if (thread.folderId === folderId) thread.folderId = '';
      }
    }
    ui.sidebarAction = null;
    ui.sidebarSig = '';
    renderSidebar(true);
    invokeAction('folder-delete', { folderId });
  }

  function submitFolderRename(folderId, name) {
    if (ui.snapshot) {
      const folder = arrays(ui.snapshot.folders).find((f) => f.id === folderId);
      if (folder) folder.name = name;
    }
    ui.sidebarAction = null;
    ui.sidebarSig = '';
    renderSidebar(true);
    invokeAction('folder-rename', { folderId, name });
  }

  function submitFolderReorder(folderIds) {
    const ids = [...new Set(arrays(folderIds).filter(Boolean))];
    if (!ids.length) return;
    if (ui.snapshot) {
      const byId = new Map(arrays(ui.snapshot.folders).map((f) => [f.id, f]));
      const ordered = [];
      for (const id of ids) {
        if (byId.has(id)) ordered.push(byId.get(id));
      }
      for (const folder of arrays(ui.snapshot.folders)) {
        if (!ordered.includes(folder)) ordered.push(folder);
      }
      ordered.forEach((folder, idx) => { folder.position = idx; });
      ui.snapshot.folders = ordered;
    }
    ui.sidebarSig = '';
    renderSidebar(true);
    invokeAction('folder-reorder', { folderIds: ids });
  }

  // ─── Pointer drag-and-drop (chats, multi-select stacks & folder reorder) ─

  function clearDragVisuals() {
    for (const el of document.querySelectorAll('.is-drop-target, .is-drop-before, .is-drop-after, .is-dragging')) {
      el.classList.remove('is-drop-target', 'is-drop-before', 'is-drop-after', 'is-dragging');
    }
  }

  function cancelDrag() {
    const drag = ui.drag;
    if (!drag) return;
    clearTimeout(drag.hoverExpandTimer);
    if (drag.ghost) drag.ghost.remove();
    document.body.classList.remove('is-dragging-threads', 'is-dragging-folder');
    clearDragVisuals();
    ui.drag = null;
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function startThreadDrag(event, thread) {
    if (event.button !== 0) return;
    if (event.target && typeof event.target.closest === 'function' && event.target.closest('.row-tool, .task-check, input, .side-panel')) return;
    const ids = ui.selectedThreads.has(thread.id) && ui.selectedThreads.size > 1
      ? [...ui.selectedThreads]
      : [thread.id];
    ui.drag = {
      kind: 'threads',
      ids,
      label: ids.length > 1 ? `${ids.length} chats` : shortText(thread.title || 'Chat', 28),
      startX: event.clientX,
      startY: event.clientY,
      active: false,
      ghost: null,
      target: null,
      hoverExpandTimer: 0,
      hoverExpandId: '',
    };
  }

  function startFolderDrag(event, folder) {
    if (event.button !== 0) return;
    if (event.target && typeof event.target.closest === 'function' && event.target.closest('.row-tool, input, .folder-rename-form')) return;
    ui.drag = {
      kind: 'folder',
      folderId: folder.id,
      label: shortText(folder.name || 'Folder', 26),
      startX: event.clientX,
      startY: event.clientY,
      active: false,
      ghost: null,
      target: null,
      hoverExpandTimer: 0,
      hoverExpandId: '',
    };
  }

  function activateDrag(drag, x, y) {
    drag.active = true;
    ui.sidebarAction = null;
    const ghost = h('div', {
      class: `drag-ghost${drag.kind === 'threads' && drag.ids.length > 1 ? ' is-multi' : ''}`,
    },
      drag.kind === 'threads' && drag.ids.length > 1
        ? h('span', { class: 'drag-ghost-count' }, String(drag.ids.length))
        : (drag.kind === 'folder' ? h('span', { html: ICONS.folder }) : null),
      h('span', {}, drag.label),
    );
    ghost.style.transform = `translate3d(${Math.round(x + 14)}px, ${Math.round(y + 12)}px, 0)`;
    document.body.append(ghost);
    drag.ghost = ghost;
    document.body.classList.add(drag.kind === 'threads' ? 'is-dragging-threads' : 'is-dragging-folder');
    ui.sidebarSig = '';
    renderSidebar(true);
    markDraggedNodes(drag);
  }

  function markDraggedNodes(drag) {
    if (!drag || !drag.active) return;
    if (drag.kind === 'threads') {
      const idSet = new Set(drag.ids);
      for (const node of dom.taskList.querySelectorAll('.task-item')) {
        if (idSet.has(node.dataset.id)) node.classList.add('is-dragging');
      }
    } else if (drag.kind === 'folder') {
      const node = dom.taskList.querySelector(`.folder-block[data-folder-id="${CSS.escape(drag.folderId)}"]`);
      if (node) node.classList.add('is-dragging');
    }
  }

  function updateDragTarget(drag, x, y) {
    clearDragVisuals();
    markDraggedNodes(drag);
    drag.target = null;
    const hits = document.elementsFromPoint(x, y);
    if (drag.kind === 'threads') {
      const newFolderZone = hits.find((el) => el.dataset && el.dataset.dropNewFolder === 'true');
      if (newFolderZone) {
        newFolderZone.classList.add('is-drop-target');
        drag.target = { kind: 'new-folder' };
        clearTimeout(drag.hoverExpandTimer);
        drag.hoverExpandId = '';
        return;
      }
      const folderBlock = hits.find((el) => el.classList && el.classList.contains('folder-block'));
      if (folderBlock && folderBlock.dataset.folderId) {
        const fid = folderBlock.dataset.folderId;
        folderBlock.classList.add('is-drop-target');
        drag.target = { kind: 'folder', folderId: fid };
        if (ui.collapsedFolders.has(fid)) {
          if (drag.hoverExpandId !== fid) {
            clearTimeout(drag.hoverExpandTimer);
            drag.hoverExpandId = fid;
            drag.hoverExpandTimer = setTimeout(() => {
              if (!ui.drag || !ui.drag.active) return;
              ui.collapsedFolders.delete(fid);
              saveCollapsedFolders();
              ui.sidebarSig = '';
              renderSidebar(true);
              markDraggedNodes(ui.drag);
              const expanded = dom.taskList.querySelector(`.folder-block[data-folder-id="${CSS.escape(fid)}"]`);
              if (expanded) expanded.classList.add('is-drop-target');
            }, 450);
          }
        } else {
          clearTimeout(drag.hoverExpandTimer);
          drag.hoverExpandId = '';
        }
        return;
      }
      clearTimeout(drag.hoverExpandTimer);
      drag.hoverExpandId = '';
      const unsortedZone = hits.find((el) => el.dataset && el.dataset.dropUnsorted === 'true');
      if (unsortedZone) {
        unsortedZone.classList.add('is-drop-target');
        drag.target = { kind: 'unsorted' };
      }
      return;
    }
    if (drag.kind === 'folder') {
      const targetBlock = hits.find(
        (el) => el.classList && el.classList.contains('folder-block') && el.dataset.folderId && el.dataset.folderId !== drag.folderId,
      );
      if (targetBlock) {
        const rect = targetBlock.getBoundingClientRect();
        const pos = y < rect.top + rect.height / 2 ? 'before' : 'after';
        targetBlock.classList.add(pos === 'before' ? 'is-drop-before' : 'is-drop-after');
        drag.target = { kind: 'reorder', targetFolderId: targetBlock.dataset.folderId, position: pos };
      }
    }
  }

  function finishDrag(drag) {
    clearTimeout(drag.hoverExpandTimer);
    if (drag.ghost) drag.ghost.remove();
    document.body.classList.remove('is-dragging-threads', 'is-dragging-folder');
    clearDragVisuals();
    const target = drag.target;
    const wasActive = drag.active;
    ui.drag = null;
    if (!wasActive) return;
    ui.justDraggedAt = Date.now();
    if (drag.kind === 'threads' && target) {
      if (target.kind === 'folder') {
        submitThreadsMove(drag.ids, target.folderId);
        return;
      }
      if (target.kind === 'unsorted') {
        submitThreadsMove(drag.ids, '');
        return;
      }
      if (target.kind === 'new-folder') {
        ui.sidebarAction = { type: 'create-folder', threadIds: [...drag.ids] };
        ui.sidebarSig = '';
        renderSidebar(true);
        return;
      }
    }
    if (drag.kind === 'folder' && target && target.kind === 'reorder') {
      const current = arrays(ui.snapshot?.folders).map((f) => f.id);
      const next = current.filter((id) => id !== drag.folderId);
      const idx = next.indexOf(target.targetFolderId);
      if (idx !== -1) {
        next.splice(target.position === 'after' ? idx + 1 : idx, 0, drag.folderId);
        const changed = next.length === current.length && next.some((id, i) => id !== current[i]);
        if (changed) {
          submitFolderReorder(next);
          return;
        }
      }
    }
    ui.sidebarSig = '';
    renderSidebar(true);
  }

  function buildMovePanel(threadIds, currentFolderId = '') {
    const ids = Array.isArray(threadIds) ? threadIds : [threadIds];
    const folders = arrays(ui.snapshot?.folders);
    const label = ids.length > 1 ? `Move ${ids.length} chats to` : 'Move to folder';
    const options = [
      h('button', {
        class: `side-option${ids.length === 1 && !currentFolderId ? ' is-current' : ''}`,
        type: 'button',
        onclick: () => submitThreadsMove(ids, ''),
      },
        h('span', { class: 'side-option-label' }, 'Unsorted (no folder)'),
        ids.length === 1 && !currentFolderId ? h('span', { class: 'side-option-mark' }, '✓') : null,
      ),
      ...folders.map((folder) => h('button', {
        class: `side-option${ids.length === 1 && currentFolderId === folder.id ? ' is-current' : ''}`,
        type: 'button',
        onclick: () => submitThreadsMove(ids, folder.id),
      },
        h('span', { class: 'side-option-label' }, folder.name || 'Folder'),
        ids.length === 1 && currentFolderId === folder.id ? h('span', { class: 'side-option-mark' }, '✓') : null,
      )),
    ];
    const { form } = sideForm(
      ids.length > 1 ? `New folder with ${ids.length} chats…` : 'New folder…',
      '',
      'Create',
      (name) => submitFolderCreate(name, ids),
    );
    return h('div', { class: 'side-panel' },
      h('p', { class: 'side-panel-title' }, label),
      h('div', { class: 'side-options' }, options),
      form,
      h('button', { class: 'side-cancel', type: 'button', onclick: closeSidebarAction }, 'Cancel'),
    );
  }

  function buildDeleteThreadPanel(threadIds) {
    const ids = Array.isArray(threadIds) ? threadIds : [threadIds];
    const count = ids.length;
    return h('div', { class: 'side-panel' },
      h('p', { class: 'side-panel-title' }, count > 1 ? `Delete ${count} chats?` : 'Delete this chat?'),
      h('p', { class: 'side-panel-note' }, count > 1
        ? `Removes all ${count} selected chats from Maki’s history. This can’t be undone.`
        : 'Removes it from the sidebar and Maki’s history. This can’t be undone.'),
      h('div', { class: 'side-panel-actions' },
        h('button', { class: 'side-btn is-danger', type: 'button', onclick: () => submitThreadsDelete(ids) }, count > 1 ? `Delete ${count}` : 'Delete'),
        h('button', { class: 'side-btn', type: 'button', onclick: closeSidebarAction }, 'Cancel'),
      ),
    );
  }

  function buildTaskRow(thread) {
    const active = !ui.controlOpen && ui.selectedThreadId === thread.id;
    const checked = ui.selectedThreads.has(thread.id);
    const showCheck = ui.selectMode || ui.selectedThreads.size > 0;
    const status = taskStatus(thread);
    const idle = !['working', 'waiting'].includes(status);
    const time = compactTime(thread.updatedAt || thread.lastMessageAt);
    const meta = [THREAD_LABEL[thread.status] || thread.status || 'Task'];
    if (thread.workerCount) meta.push(`${thread.workerCount} ${thread.workerCount === 1 ? 'worker' : 'workers'}`);
    const action = ui.sidebarAction;
    const itemAction = action && action.threadId === thread.id ? action.type : '';
    const checkBtn = showCheck
      ? h('span', {
        class: 'task-check',
        role: 'checkbox',
        'aria-checked': checked ? 'true' : 'false',
        'aria-label': `Select ${thread.title || 'chat'}`,
        onclick: (event) => {
          event.preventDefault();
          event.stopPropagation();
          toggleThreadSelected(thread.id, { range: event.shiftKey });
        },
        html: ICONS.check,
      })
      : null;
    const row = h('button', {
      class: `task-row${active ? ' is-active' : ''}${idle ? ' is-idle' : ''}`,
      type: 'button',
      'aria-current': active ? 'true' : 'false',
      dataset: { id: thread.id, status },
      title: `${thread.title || 'Untitled task'} · drag to organize · ⌘/Shift-click to multi-select`,
      onpointerdown: (event) => startThreadDrag(event, thread),
      onclick: (event) => {
        if (Date.now() - ui.justDraggedAt < 180) return;
        if (event.shiftKey) {
          event.preventDefault();
          toggleThreadSelected(thread.id, { range: true });
          return;
        }
        if (event.metaKey || event.ctrlKey || ui.selectMode) {
          event.preventDefault();
          toggleThreadSelected(thread.id);
          return;
        }
        if (ui.selectedThreads.size > 0) clearThreadSelection(false);
        openThread(thread.id);
      },
    },
      checkBtn,
      h('span', { class: 'task-dot', dataset: { status }, 'aria-hidden': 'true' }),
      h('span', { class: 'task-text' },
        h('span', { class: 'task-title' }, thread.title || 'Untitled task'),
        h('span', { class: 'task-meta' }, meta.join(' · ')),
      ),
      h('span', { class: 'task-side' },
        time ? h('span', { class: 'task-time' }, time) : null,
        thread.unread ? h('span', { class: 'task-unread', 'aria-label': 'Unread' }) : null,
      ),
    );
    const tools = h('div', { class: 'task-tools' },
      h('button', {
        class: `row-tool${checked ? ' is-on' : ''}`,
        type: 'button',
        title: checked ? 'Deselect chat' : 'Select chat',
        'aria-label': `Select ${thread.title || 'chat'}`,
        onclick: (event) => {
          event.preventDefault();
          event.stopPropagation();
          toggleThreadSelected(thread.id, { range: event.shiftKey });
        },
        html: ICONS.select,
      }),
      h('button', {
        class: `row-tool${itemAction === 'move-thread' ? ' is-on' : ''}`,
        type: 'button',
        title: 'Move to folder',
        'aria-label': `Move ${thread.title || 'chat'} to folder`,
        onclick: (event) => {
          event.preventDefault();
          event.stopPropagation();
          toggleSidebarAction({ type: 'move-thread', threadId: thread.id });
        },
        html: ICONS.folder,
      }),
      h('button', {
        class: `row-tool is-danger${itemAction === 'confirm-delete-thread' ? ' is-on' : ''}`,
        type: 'button',
        title: 'Delete chat',
        'aria-label': `Delete ${thread.title || 'chat'}`,
        onclick: (event) => {
          event.preventDefault();
          event.stopPropagation();
          toggleSidebarAction({ type: 'confirm-delete-thread', threadId: thread.id });
        },
        html: ICONS.trash,
      }),
    );
    const item = h('div', {
      class: `task-item${itemAction ? ' is-action' : ''}${checked ? ' is-selected' : ''}`,
      dataset: { id: thread.id },
    }, row, tools);
    if (itemAction === 'move-thread') item.append(buildMovePanel([thread.id], thread.folderId));
    else if (itemAction === 'confirm-delete-thread') item.append(buildDeleteThreadPanel([thread.id]));
    return item;
  }

  function buildFolderBlock(folder, children) {
    const action = ui.sidebarAction;
    const filterActive = Boolean(ui.chatFilter.trim());
    const collapsed = !filterActive && ui.collapsedFolders.has(folder.id);
    const renaming = action && action.type === 'rename-folder' && action.folderId === folder.id;
    const confirming = action && action.type === 'confirm-delete-folder' && action.folderId === folder.id;
    let head;
    if (renaming) {
      let input;
      const form = h('form', {
        class: 'folder-rename-form',
        onsubmit: (event) => {
          event.preventDefault();
          const value = input.value.trim();
          if (!value) {
            input.focus();
            return;
          }
          submitFolderRename(folder.id, value);
        },
      });
      input = h('input', { class: 'side-input', type: 'text', maxlength: '60', placeholder: 'Folder name', 'data-autofocus': 'true' });
      input.value = folder.name || '';
      form.append(input, h('button', { class: 'side-btn', type: 'submit' }, 'Save'));
      head = h('div', { class: 'folder-row' },
        h('span', { class: 'folder-chevron', 'aria-hidden': 'true', html: ICONS.chevron }),
        form,
      );
    } else {
      const allSelected = children.length > 0 && children.every((c) => ui.selectedThreads.has(c.id));
      head = h('div', { class: 'folder-row' },
        h('button', {
          class: `folder-toggle${collapsed ? ' is-collapsed' : ''}`,
          type: 'button',
          'aria-expanded': collapsed ? 'false' : 'true',
          title: `${folder.name || 'Folder'} · click to expand, double-click to rename, drag to reorder`,
          onpointerdown: (event) => startFolderDrag(event, folder),
          onclick: () => {
            if (Date.now() - ui.justDraggedAt < 180) return;
            toggleFolder(folder.id);
          },
          ondblclick: (event) => {
            event.preventDefault();
            event.stopPropagation();
            toggleSidebarAction({ type: 'rename-folder', folderId: folder.id });
          },
        },
          h('span', { class: 'folder-chevron', 'aria-hidden': 'true', html: ICONS.chevron }),
          h('span', { class: 'folder-name' }, folder.name || 'Folder'),
          h('span', { class: 'folder-count' }, String(children.length)),
        ),
        h('div', { class: 'folder-tools' },
          children.length
            ? h('button', {
              class: `row-tool${allSelected ? ' is-on' : ''}`,
              type: 'button',
              title: allSelected ? 'Deselect chats in folder' : 'Select all chats in folder',
              'aria-label': `Select chats in ${folder.name || 'folder'}`,
              onclick: (event) => {
                event.preventDefault();
                event.stopPropagation();
                selectFolderThreads(folder.id);
              },
              html: ICONS.select,
            })
            : null,
          h('button', {
            class: 'row-tool',
            type: 'button',
            title: 'Rename folder',
            'aria-label': `Rename folder ${folder.name || ''}`.trim(),
            onclick: (event) => {
              event.preventDefault();
              event.stopPropagation();
              toggleSidebarAction({ type: 'rename-folder', folderId: folder.id });
            },
            html: ICONS.pencil,
          }),
          h('button', {
            class: `row-tool is-danger${confirming ? ' is-on' : ''}`,
            type: 'button',
            title: 'Delete folder',
            'aria-label': `Delete folder ${folder.name || ''}`.trim(),
            onclick: (event) => {
              event.preventDefault();
              event.stopPropagation();
              toggleSidebarAction({ type: 'confirm-delete-folder', folderId: folder.id });
            },
            html: ICONS.trash,
          }),
        ),
      );
    }
    const block = h('div', {
      class: `folder-block${confirming ? ' is-action' : ''}`,
      dataset: { folderId: folder.id, dropFolder: folder.id },
    }, head);
    if (confirming) {
      block.append(h('div', { class: 'side-panel' },
        h('p', { class: 'side-panel-title' }, 'Delete this folder?'),
        h('p', { class: 'side-panel-note' }, 'Chats inside stay in history and move to Unsorted.'),
        h('div', { class: 'side-panel-actions' },
          h('button', { class: 'side-btn is-danger', type: 'button', onclick: () => submitFolderDelete(folder.id) }, 'Delete folder'),
          h('button', { class: 'side-btn', type: 'button', onclick: closeSidebarAction }, 'Cancel'),
        ),
      ));
    }
    if (!collapsed) {
      block.append(h('div', { class: 'folder-children' },
        children.length ? children.map((thread) => buildTaskRow(thread)) : h('p', { class: 'folder-empty' }, 'Drop chats here'),
      ));
    }
    return block;
  }

  function renderBulkBar(visibleCount) {
    const selected = [...ui.selectedThreads];
    if (!selected.length) {
      setHidden(dom.bulkBar, true);
      dom.bulkBar.replaceChildren();
      return;
    }
    setHidden(dom.bulkBar, false);
    const allChecked = visibleCount > 0 && selected.length >= visibleCount;
    dom.bulkBar.replaceChildren(
      h('div', { class: 'bulk-bar-top' },
        h('span', { class: 'bulk-count' }, `${selected.length} selected`),
        h('div', { class: 'bulk-links' },
          h('button', {
            class: 'bulk-link',
            type: 'button',
            onclick: () => (allChecked ? clearThreadSelection(false) : selectAllVisibleThreads()),
          }, allChecked ? 'None' : 'All'),
          h('button', {
            class: 'bulk-link',
            type: 'button',
            onclick: () => clearThreadSelection(true),
          }, 'Done'),
        ),
      ),
      h('div', { class: 'bulk-actions' },
        h('button', {
          class: 'bulk-btn',
          type: 'button',
          onclick: (event) => {
            event.stopPropagation();
            toggleSidebarAction({ type: 'bulk-move', threadIds: selected });
          },
        }, 'Move'),
        h('button', {
          class: 'bulk-btn',
          type: 'button',
          onclick: (event) => {
            event.stopPropagation();
            toggleSidebarAction({ type: 'create-folder', threadIds: selected });
          },
        }, 'New folder'),
        h('button', {
          class: 'bulk-btn is-danger',
          type: 'button',
          onclick: (event) => {
            event.stopPropagation();
            toggleSidebarAction({ type: 'bulk-delete', threadIds: selected });
          },
        }, 'Delete'),
      ),
    );
  }

  function renderSidebar(force = false) {
    const s = ui.snapshot;
    if (!s) return;
    pruneSidebarAction(s);
    const sig = sidebarSignature(s);
    if (!force && sig === ui.sidebarSig) return;
    ui.sidebarSig = sig;
    const scrollTop = dom.railScroll.scrollTop;
    const allThreads = arrays(s.threads);
    const threads = filteredThreads(s);
    const folders = arrays(s.folders);
    const folderIds = new Set(folders.map((folder) => folder.id));
    const byFolder = new Map(folders.map((folder) => [folder.id, []]));
    const loose = [];
    for (const thread of threads) {
      if (thread.folderId && folderIds.has(thread.folderId)) byFolder.get(thread.folderId).push(thread);
      else loose.push(thread);
    }
    const homeActive = !ui.controlOpen && !ui.selectedThreadId;
    const preview = latestHomePreview(s);
    const homeUnread = Boolean(s.residentThread?.unread);

    const homeRow = h('button', {
      class: `chat-row chat-row-home${homeActive ? ' is-active' : ''}`,
      type: 'button',
      'aria-current': homeActive ? 'true' : 'false',
      onclick: () => startNewChat(),
    },
      h('span', { class: 'chat-avatar orb orb--sm', 'aria-hidden': 'true' }, h('i'), h('i')),
      h('span', { class: 'chat-row-text' },
        h('span', { class: 'chat-row-title' }, 'Maki'),
        h('span', { class: 'chat-row-preview' }, preview ? shortText(preview, 64) : 'Talk with Maki'),
      ),
      homeUnread ? h('span', { class: 'chat-row-unread', 'aria-label': 'Unread' }) : null,
    );
    dom.homeRowHost.replaceChildren(homeRow);

    dom.taskCount.textContent = ui.chatFilter.trim()
      ? `${threads.length}/${allThreads.length}`
      : String(allThreads.length);
    setAttr(dom.selectModeButton, 'aria-pressed', ui.selectMode || ui.selectedThreads.size > 0 ? 'true' : 'false');
    setAttr(dom.filterChatsButton, 'aria-pressed', ui.filterOpen || Boolean(ui.chatFilter.trim()) ? 'true' : 'false');
    setHidden(dom.railFilter, !ui.filterOpen);
    setHidden(dom.railFilterClear, !ui.chatFilter);
    renderBulkBar(threads.length);

    const nodes = [];
    const action = ui.sidebarAction;
    if (ui.drag?.active && ui.drag.kind === 'threads') {
      nodes.push(h('div', { class: 'drop-new-folder', dataset: { dropNewFolder: 'true' } },
        ui.drag.ids.length > 1 ? `+ Drop to group ${ui.drag.ids.length} chats in a new folder` : '+ Drop here to create a new folder',
      ));
    }
    if (action && action.type === 'create-folder') {
      const targetIds = arrays(action.threadIds);
      let input;
      const form = h('form', {
        class: 'side-form',
        onsubmit: (event) => {
          event.preventDefault();
          const value = input.value.trim();
          if (!value) {
            input.focus();
            return;
          }
          submitFolderCreate(value, targetIds);
        },
      });
      input = h('input', { class: 'side-input', type: 'text', maxlength: '60', placeholder: 'Folder name', 'data-autofocus': 'true' });
      form.append(input, h('button', { class: 'side-btn', type: 'submit' }, 'Create'));
      nodes.push(h('div', { class: 'side-panel is-top' },
        h('p', { class: 'side-panel-title' }, targetIds.length ? `New folder (${targetIds.length} ${targetIds.length === 1 ? 'chat' : 'chats'})` : 'New folder'),
        form,
        h('button', { class: 'side-cancel', type: 'button', onclick: closeSidebarAction }, 'Cancel'),
      ));
    } else if (action && action.type === 'bulk-move') {
      nodes.push(buildMovePanel(action.threadIds));
    } else if (action && action.type === 'bulk-delete') {
      nodes.push(buildDeleteThreadPanel(action.threadIds));
    }

    const filterActive = Boolean(ui.chatFilter.trim());
    for (const folder of folders) {
      const folderThreads = byFolder.get(folder.id) || [];
      if (filterActive && !folderThreads.length) continue;
      nodes.push(buildFolderBlock(folder, folderThreads));
    }

    const showUnsortedDrop = Boolean(ui.drag?.active && ui.drag.kind === 'threads' && folders.length);
    if (loose.length || showUnsortedDrop) {
      const unsortedChildren = [];
      if (folders.length) {
        unsortedChildren.push(h('div', { class: 'rail-sublabel' }, showUnsortedDrop && !loose.length ? 'Drop here for Unsorted' : 'Unsorted'));
      }
      for (const thread of loose) unsortedChildren.push(buildTaskRow(thread));
      nodes.push(h('div', { class: 'unsorted-zone', dataset: { dropUnsorted: 'true' } }, ...unsortedChildren));
    }

    if (!nodes.length) {
      nodes.push(h('p', { class: 'rail-empty' }, ui.chatFilter.trim()
        ? 'No chats match that filter.'
        : 'No tasks yet. Ask Maki for something and it will appear here in history.'));
    }
    // Snapshot updates can arrive while an inline rename/create input is
    // focused. Keep the typed value and caret instead of wiping the field.
    const previousInput = dom.taskList.querySelector('input.side-input');
    const savedInput = previousInput
      ? {
          value: previousInput.value,
          start: previousInput.selectionStart,
          end: previousInput.selectionEnd,
          focused: document.activeElement === previousInput,
        }
      : null;
    dom.taskList.replaceChildren(...nodes);
    dom.railScroll.scrollTop = scrollTop;
    if (savedInput) {
      const nextInput = dom.taskList.querySelector('input.side-input');
      if (nextInput) {
        nextInput.value = savedInput.value;
        if (savedInput.focused) {
          requestAnimationFrame(() => {
            nextInput.focus({ preventScroll: true });
            try {
              if (typeof savedInput.start === 'number') {
                nextInput.setSelectionRange(savedInput.start, savedInput.end);
              }
            } catch {
              // selection can race a non-text input
            }
          });
        }
      }
    } else if (action && (action.type === 'create-folder' || action.type === 'rename-folder')) {
      const input = dom.taskList.querySelector('[data-autofocus="true"]');
      if (input) {
        requestAnimationFrame(() => {
          input.focus({ preventScroll: true });
          if (typeof input.select === 'function') input.select();
        });
      }
    }
  }

  // ─── Workspace: header, transcript, composer ──────────────────────────

  function openThread(threadId) {
    if (!threadId) return;
    if (ui.controlOpen) {
      ui.controlOpen = false;
      invokeAction('view', { view: 'workspace' });
    }
    ui.selectedThreadId = threadId;
    ui.pendingThreadSelection = { id: threadId, at: Date.now() };
    ui.sidebarAction = null;
    ui.forceScroll = true;
    ui.transcriptSig = '';
    ui.sidebarSig = '';
    const thread = arrays(ui.snapshot?.threads).find((t) => t.id === threadId);
    if (thread && thread.unread) {
      thread.unread = false;
      const unread = ui.snapshot.threadUnread || 0;
      ui.snapshot.threadUnread = Math.max(0, unread - 1);
      if (ui.snapshot.activeTask && ui.snapshot.activeTask.id === threadId) ui.snapshot.activeTask = { ...ui.snapshot.activeTask, unread: false };
    }
    syncWorkspaceVisibility();
    renderWorkspace(true);
    invokeAction('thread-open', { threadId });
    requestResize();
  }

  function startNewChat() {
    if (ui.shell !== 'panel') {
      ui.pendingFocus = true;
      invokeAction('open');
    }
    if (ui.controlOpen) {
      ui.controlOpen = false;
      invokeAction('view', { view: 'workspace' });
    } else if (ui.shell === 'panel') {
      invokeAction('view', { view: 'workspace' });
    }
    ui.selectedThreadId = null;
    ui.pendingThreadSelection = { id: null, at: Date.now() };
    ui.sidebarAction = null;
    ui.forceScroll = true;
    ui.transcriptSig = '';
    ui.sidebarSig = '';
    invokeAction('thread-home');
    syncWorkspaceVisibility();
    renderWorkspace(true);
    requestResize();
    requestAnimationFrame(() => focusComposer());
  }

  function headerInfo(s, thread) {
    const live = s.connection === 'live';
    const busy = isBusy(s);
    const desktop = s.desktop || {};
    const voice = s.voice || {};
    if (!live) {
      return { title: thread?.kind === 'resident' ? 'Maki' : (thread?.title || 'Maki'), chip: 'Offline', status: 'offline', sub: 'Can’t reach the local gateway' };
    }
    if (thread && thread.kind !== 'resident') {
      const status = thread.status || 'working';
      const chip = THREAD_LABEL[status] || status;
      const agents = arrays(thread.agents).join(', ');
      let sub = '';
      if (status === 'working') {
        if (desktop.delivering) sub = `Driving ${shortText(desktop.label || 'the desktop', 40)}`;
        else if ((thread.activeWorkers || 0) > 1) sub = `${thread.activeWorkers} workers on it`;
        else if (thread.activeWorkers === 1) sub = 'A worker is on it';
        else sub = 'Maki is working on this';
      } else if (status === 'waiting') {
        sub = 'Waiting for your approval';
      } else if (status === 'done') {
        sub = `Finished ${relativeLabel(thread.updatedAt || thread.lastMessageAt)}`.trim();
      } else if (status === 'failed') {
        sub = `Hit a problem ${relativeLabel(thread.updatedAt)}`.trim();
      } else {
        sub = 'Stopped before Maki finished';
      }
      if (agents && status !== 'working') sub += ` · ${agents}`;
      return { title: thread.title || 'Task', chip, status, sub };
    }
    if (voice.active) {
      return { title: 'Maki', chip: 'Listening', status: 'working', sub: shortText(voice.transcript || 'Listening…', 70) };
    }
    if (s.status?.profile?.paused) {
      return { title: 'Maki', chip: 'Paused', status: 'waiting', sub: 'Tasks wait until you resume' };
    }
    if (busy) {
      let sub = 'Working';
      if (desktop.delivering) sub = `Driving ${shortText(desktop.label || 'the desktop', 44)}`;
      else if (s.activePrompt) sub = `Working on “${shortText(s.activePrompt, 56)}”`;
      return { title: 'Maki', chip: 'Working', status: 'working', sub };
    }
    return { title: 'Maki', chip: 'Ready', status: 'idle', sub: 'Ask for anything' };
  }

  function setHeaderTitle(title) {
    const words = String(title || '').trim().split(/\s+/).filter(Boolean);
    const frag = document.createDocumentFragment();
    if (words.length > 1) {
      const strong = document.createElement('span');
      strong.className = 'tt-strong';
      strong.textContent = words.slice(0, -1).join(' ');
      const dim = document.createElement('span');
      dim.className = 'tt-dim';
      dim.textContent = words[words.length - 1];
      frag.append(strong, ' ', dim);
    } else {
      const strong = document.createElement('span');
      strong.className = 'tt-strong';
      strong.textContent = words.join(' ') || 'Maki';
      frag.append(strong);
    }
    dom.chatTitle.replaceChildren(frag);
    dom.chatTitle.title = title || '';
  }

  function renderHeader(s, thread) {
    const info = headerInfo(s, thread);
    const welcome = Boolean(thread && thread.kind === 'resident' && !thread.loading && !arrays(thread.messages).length);
    const title = welcome ? 'What should we do?' : info.title;
    if (ui.headerTitle !== title) {
      ui.headerTitle = title;
      setHeaderTitle(title);
    }
    setText(dom.chatCrumb, (!thread || thread.kind === 'resident') ? 'Chat' : 'Task');
    setText(dom.chatSubtitle, welcome && info.status === 'idle' ? 'Ask for anything' : (info.sub || ''));
    if (dom.chatModelText) {
      const activeModel = String(s.status?.model || '').trim();
      const shortModel = activeModel.includes('/') ? activeModel.split('/').pop() : activeModel;
      setText(dom.chatModelText, shortModel ? shortText(shortModel, 26) : 'Model');
      if (dom.chatModelButton) {
        const provider = s.status?.provider ? `${s.status.provider} · ` : '';
        dom.chatModelButton.title = activeModel ? `${provider}${activeModel} — click to switch` : 'Switch model';
      }
    }
    setText(dom.chatStatusChip, info.chip);
    if (dom.chatStatusChip.dataset.status !== info.status) dom.chatStatusChip.dataset.status = info.status;
    updateStopButtons();
  }

  function buildWelcome() {
    const suggestions = ['What’s on my screen?', 'Clean up my tabs', 'Look something up for me'];
    return h('div', { class: 'welcome' },
      h('div', { class: 'welcome-hero', 'aria-hidden': 'true' },
        h('span', { class: 'welcome-face orb orb--lg' }, h('i'), h('i')),
        h('span', { class: 'welcome-orbit' }, h('b', { class: 'welcome-moon' })),
      ),
      h('p', { class: 'welcome-copy' }, 'Say it or type it — Maki handles it live and keeps every task in its own chat.'),
      h('div', { class: 'welcome-chips' },
        ...suggestions.map((text) => h('button', {
          class: 'chip-button',
          type: 'button',
          onclick: () => {
            dom.composerInput.value = '';
            autosizeComposer();
            invokeAction('prompt', { text });
          },
        }, text)),
      ),
    );
  }

  function makiAvatar() {
    return h('span', { class: 'maki-avatar orb orb--sm', 'aria-hidden': 'true' }, h('i'), h('i'));
  }

  function buildMessage(msg) {
    if (msg.role === 'user') {
      return h('div', { class: 'msg msg-user' },
        h('div', { class: 'msg-bubble' }, msg.content || ''),
        h('span', { class: 'msg-meta' }, timeLabel(msg.createdAt)),
      );
    }
    if (msg.role === 'assistant') {
      const failed = msg.status === 'failed' || msg.metadata?.failed === true;
      const body = h('div', { class: 'msg-body' },
        msg.kind === 'update' ? h('span', { class: 'msg-tag' }, 'Update') : null,
        h('div', { class: 'msg-text' }, richText(msg.content || '')),
        h('div', { class: 'msg-foot' },
          h('span', { class: 'msg-meta' }, timeLabel(msg.createdAt)),
          failed ? h('span', { class: 'msg-meta' }, '· stopped') : null,
        ),
      );
      return h('div', { class: `msg msg-maki${failed ? ' msg-failed' : ''}` }, makiAvatar(), body);
    }
    return h('div', { class: 'msg msg-system' }, msg.content || '');
  }

  function workerCardNode(card, liveWorkers) {
    const live = liveWorkers.find((w) => (w.id && w.id === card.taskId) || (w.sessionId && card.workerId && w.sessionId === card.workerId));
    let rawStatus = '';
    if (live) rawStatus = String(live.status || '');
    else if (card.resultStatus) rawStatus = String(card.resultStatus);
    else rawStatus = 'running';
    if (rawStatus === 'complete') rawStatus = 'complete';
    const chipLabel = WORKER_LABEL[rawStatus] || rawStatus || 'Working';
    const cardStatus = rawStatus === 'complete' || rawStatus === 'done' ? 'complete' : rawStatus === 'pending' ? 'queued' : rawStatus;
    const hasResult = Boolean(card.result);
    const finished = ['complete', 'error', 'cancelled', 'interrupted', 'failed'].includes(rawStatus);
    const node = h('article', { class: 'work-card', dataset: { status: cardStatus } },
      h('span', { class: 'work-glyph', html: ICONS[statusGlyphKey(cardStatus)] }),
      h('div', { class: 'work-body' },
        h('div', { class: 'work-head' },
          h('span', { class: 'work-agent' }, card.agent || 'worker'),
          h('span', { class: 'work-chip' }, chipLabel),
          h('span', { class: 'work-time' }, timeLabel(card.finishedAt || card.startedAt || card.createdAt)),
        ),
        card.task ? h('p', { class: 'work-task' }, card.task) : null,
        hasResult ? h('p', { class: 'work-result' }, card.result) : (finished ? h('p', { class: 'work-result is-empty' }, 'Finished without a written result.') : null),
      ),
    );
    return node;
  }

  function liveInfo(snapshot, thread) {
    if (!thread) return null;
    const isHome = thread.kind === 'resident';
    const busy = isBusy(snapshot);
    const status = thread.status || '';
    const liveStatus = status === 'working' || status === 'waiting';
    if (isHome && !busy && !snapshot.status?.turnRunning) return null;
    if (!isHome && !liveStatus && !(busy && ui.selectedThreadId === thread.id)) return null;
    const desktop = snapshot.desktop || {};
    let text;
    if (status === 'waiting') text = 'Waiting for your approval to continue.';
    else if (desktop.delivering) {
      const step = desktop.total ? ` · step ${desktop.step} of ${desktop.total}` : '';
      text = `Maki is driving ${shortText(desktop.label || 'the desktop', 42)}${step}`;
    } else if (isHome && snapshot.activePrompt) text = `Maki is working on “${shortText(snapshot.activePrompt, 54)}”`;
    else if (!isHome && (thread.activeWorkers || 0) > 0) text = `${thread.activeWorkers} worker${thread.activeWorkers === 1 ? '' : 's'} on it…`;
    else text = isHome ? 'Maki is thinking…' : 'Maki is working on this…';
    const canStop = thread.kind === 'task'
      && (status === 'working' || status === 'waiting' || (thread.activeWorkers || 0) > 0);
    return h('div', { class: 'live-row', role: 'status' },
      h('span', { class: 'live-bars', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')),
      h('span', { class: 'live-text' }, text),
      canStop ? h('button', {
        class: 'live-stop',
        type: 'button',
        title: 'Stop the worker',
        onclick: (event) => {
          event.preventDefault();
          invokeAction('thread-stop', { threadId: thread.id });
        },
      }, 'Stop') : null,
    );
  }

  function transcriptMessagesSig(s, thread) {
    if (!thread) return 'none';
    const msgs = thread.messages;
    const listPart = Array.isArray(msgs)
      ? { count: msgs.length, last: msgs.length ? `${msgs[msgs.length - 1].id}:${msgs[msgs.length - 1].updatedAt || ''}:${msgs[msgs.length - 1].status || ''}` : '' }
      : { loading: true };
    const liveWorkers = arrays(s.workers).map((w) => [w.id, w.sessionId, w.status]);
    return JSON.stringify({
      id: thread.id,
      kind: thread.kind,
      title: thread.title,
      messages: listPart,
      workers: liveWorkers,
      loading: Boolean(thread.loading),
    });
  }

  function transcriptLiveSig(s, thread) {
    if (!thread) return 'none';
    const desktop = s.desktop || {};
    return JSON.stringify({
      id: thread.id,
      status: thread.status,
      activeWorkers: thread.activeWorkers,
      busy: isBusy(s) || s.status?.turnRunning || false,
      desktop: [desktop.delivering, desktop.label, desktop.step, desktop.total],
      voice: Boolean(s.voice?.active),
      activePrompt: s.activePrompt || '',
    });
  }

  function renderTranscript(s, force = false) {
    const thread = currentThread();
    const threadId = thread?.id || 'none';
    const msgsSig = transcriptMessagesSig(s, thread);
    const liveSig = transcriptLiveSig(s, thread);
    const threadChanged = ui.transcriptThreadId !== threadId;
    const rebuild = force || threadChanged || msgsSig !== ui.transcriptMsgsSig;
    const liveChanged = liveSig !== ui.transcriptLiveSig;
    if (!rebuild && !liveChanged) return;
    ui.transcriptMsgsSig = msgsSig;
    ui.transcriptLiveSig = liveSig;
    ui.transcriptThreadId = threadId;
    const scroller = dom.messageScroll;
    const nearBottom = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 90;
    const previousTop = scroller.scrollTop;
    if (rebuild) {
      const frag = document.createDocumentFragment();
      if (!thread) {
        frag.append(h('p', { class: 'transcript-loading' }, 'Connecting to Maki…'));
      } else if (thread.loading) {
        frag.append(h('p', { class: 'transcript-loading' }, 'Opening chat…'));
      } else {
        const messages = arrays(thread.messages);
        if (!messages.length && thread.kind === 'resident') {
          frag.append(buildWelcome());
        } else {
          const liveWorkers = arrays(s.workers);
          const items = [];
          const cards = new Map();
          for (const msg of messages) {
            if (msg.kind === 'worker_started' || msg.kind === 'worker_result') {
              const key = msg.metadata?.taskId || msg.metadata?.workerId || msg.id;
              let card = cards.get(key);
              if (!card) {
                card = {
                  taskId: key,
                  workerId: msg.metadata?.workerId || '',
                  agent: msg.metadata?.agent || 'worker',
                  task: '',
                  result: '',
                  resultStatus: '',
                  createdAt: msg.createdAt,
                  startedAt: '',
                  finishedAt: '',
                };
                cards.set(key, card);
                items.push({ type: 'worker', card });
              }
              if (msg.kind === 'worker_started') {
                card.task = msg.content || '';
                card.startedAt = msg.createdAt;
                card.agent = msg.metadata?.agent || card.agent;
              } else {
                card.result = msg.content || '';
                card.resultStatus = msg.status || '';
                card.finishedAt = msg.createdAt;
                card.agent = msg.metadata?.agent || card.agent;
              }
            } else {
              items.push({ type: 'message', msg });
            }
          }
          let lastDay = '';
          let firstDay = '';
          const showDays = items.length > 3;
          for (const item of items) {
            const stamp = item.type === 'message'
              ? item.msg.createdAt
              : (item.card.finishedAt || item.card.startedAt || item.card.createdAt);
            const day = dayLabel(stamp);
            if (showDays && day) {
              if (!firstDay) firstDay = day;
              if (day !== lastDay && (lastDay || day !== firstDay)) {
                frag.append(h('div', { class: 'day-divider' }, day));
                lastDay = day;
              } else if (!lastDay) {
                lastDay = day;
              }
            }
            if (item.type === 'message') frag.append(buildMessage(item.msg));
            else frag.append(workerCardNode(item.card, liveWorkers));
          }
        }
      }
      dom.transcript.replaceChildren(frag);
    }
    // The live row is kept separate so status ticks update one small node
    // instead of rebuilding the whole transcript while Maki works.
    for (const node of dom.transcript.querySelectorAll('.live-row')) node.remove();
    const live = liveInfo(s, thread);
    if (live) dom.transcript.append(live);
    const shouldStick = ui.forceScroll || threadChanged || nearBottom;
    ui.forceScroll = false;
    requestAnimationFrame(() => {
      if (shouldStick) scroller.scrollTop = scroller.scrollHeight;
      else if (rebuild) scroller.scrollTop = previousTop;
    });
  }

  function updateComposerState() {
    const s = ui.snapshot;
    if (!s) return;
    const voice = s.voice || {};
    const voiceActive = Boolean(voice.active);
    const thread = currentThread();
    const isTask = Boolean(thread && thread.kind !== 'resident');
    const task = activeTaskThread();
    const busyModel = isBusy(s);
    const busy = busyModel || voiceActive;
    const key = `${voiceActive ? 1 : 0}|${voice.starting ? 1 : 0}|${voice.finishing ? 1 : 0}|${busyModel ? 1 : 0}|${isTask ? 1 : 0}|${task ? task.status : ''}`;
    if (ui.composerStateKey === key) return;
    ui.composerStateKey = key;
    const hideSend = voiceActive || (busyModel && !task);
    setHidden(dom.sendButton, hideSend);
    setHidden(dom.composerStop, !(busy || task));
    if (dom.composerInput.disabled) dom.composerInput.disabled = false;
    let placeholder;
    if (voiceActive) {
      placeholder = voice.starting
        ? 'Mic warming up…'
        : voice.finishing
          ? 'Wrapping voice…'
          : (busyModel || task)
            ? 'Voice live — talk anytime to steer…'
            : 'Voice live — just talk, pause to send…';
    } else if (task) {
      placeholder = task.status === 'waiting' ? 'Reply or steer the worker…' : 'Steer the worker…';
    } else if (busyModel) {
      placeholder = 'Jump in to steer, or hit Stop…';
    } else {
      placeholder = isTask ? 'Reply in this task…' : 'Say whatever…';
    }
    if (dom.composerInput.placeholder !== placeholder) dom.composerInput.placeholder = placeholder;
    let hint;
    if (voiceActive) hint = (busyModel || task) ? 'Voice live · speak anytime to steer · Esc exits' : 'Voice live · pauses send automatically · Esc exits';
    else if (task) hint = 'Enter steers the worker · Stop stops it';
    else if (busyModel) hint = 'Enter steers Maki live · Esc stops';
    else if (isTask) hint = 'Reply to continue this task · Enter sends';
    else hint = 'Enter sends · Shift+Enter new line';
    setText(dom.composerHint, hint);
  }

  function updateComposer() {
    const s = ui.snapshot;
    if (!s) return;
    updateComposerState();
    syncVoiceTranscript();
    updateStatusTexts();
  }

  function renderWorkspace(force = false) {
    const s = ui.snapshot;
    if (!s || ui.shell !== 'panel') return;
    renderSidebar(force);
    if (ui.controlOpen) {
      syncWorkspaceVisibility();
      renderControl(force);
      return;
    }
    syncWorkspaceVisibility();
    const thread = currentThread();
    renderHeader(s, thread);
    renderTranscript(s, force);
    updateComposer();
    updateQuestions();
  }

  function updateStopButtons() {
    const s = ui.snapshot;
    if (!s) return;
    const voiceActive = Boolean(s.voice?.active);
    const busy = isBusy(s) || voiceActive;
    const task = activeTaskThread();
    const stopping = busy || Boolean(task);
    const hideSend = voiceActive || (isBusy(s) && !task);
    const key = `${stopping ? 1 : 0}|${hideSend ? 1 : 0}`;
    if (ui.stopStateKey === key) return;
    ui.stopStateKey = key;
    setHidden(dom.stopButton, !stopping);
    setHidden(dom.composerStop, !stopping);
    setHidden(dom.sendButton, hideSend);
  }

  // ─── Control view ─────────────────────────────────────────────────────

  const TABS = [
    { id: 'general', label: 'General' },
    { id: 'work', label: 'Work' },
    { id: 'connect', label: 'Connect' },
    { id: 'memory', label: 'Memory' },
    { id: 'maki', label: 'Maki' },
  ];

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

  function panel(title, { meta = '', tools = null, children = [] } = {}) {
    return h('section', { class: 'panel' },
      h('div', { class: 'panel-head' },
        h('h2', { class: 'panel-title' }, title),
        meta || tools ? h('div', { class: 'panel-tools' },
          meta ? h('span', { class: 'panel-meta' }, meta) : null,
          tools,
        ) : null,
      ),
      ...children.flat(),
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

  function eventText(event) {
    const payload = event.payload || {};
    if (event.source === 'screen' && event.kind === 'frontmost') {
      return payload.app ? `Focused ${payload.app}` : 'Changed focus';
    }
    if (payload.outcome) return `${String(event.source || 'maki').replace(/\./g, ' ')}: ${payload.outcome}`;
    if (payload.receipt) return `${String(event.source || 'maki').replace(/\./g, ' ')}: ${shortText(payload.receipt, 8)}`;
    return `${String(event.source || 'maki').replace(/\./g, ' ')}: ${String(event.status || event.kind || 'event').replace(/_/g, ' ')}`;
  }

  function controlTabData(tab, s) {
    const base = {
      connection: s.connection,
      connectionDetail: s.connectionDetail,
      paused: s.status?.profile?.paused,
      autonomyMode: s.status?.profile?.autonomyMode || s.settings?.autonomyMode,
      busy: isBusy(s),
      voice: s.voice,
      settings: s.settings,
      permissions: s.permissions,
      grants: s.grants || s.status?.grants,
      approvalCards: s.approvalCards || s.status?.approvalCards,
      platform: s.platform,
      gateway: s.gatewayOrigin,
      version: s.version,
      provider: s.status?.provider,
      model: s.status?.model,
      providers: s.providers,
      models: s.models,
      modelsProvider: s.modelsProvider,
      modelsError: s.modelsError,
      desktop: s.desktop,
      activePrompt: s.activePrompt,
    };
    if (tab === 'general') return JSON.stringify(base);
    if (tab === 'work') {
      return JSON.stringify({
        ...base,
        goals: s.goals,
        workers: s.workers,
        batches: s.batches,
        events: s.events,
      });
    }
    if (tab === 'connect') return JSON.stringify({ servers: s.mcpServers, catalog: s.mcpCatalog });
    if (tab === 'memory') {
      return JSON.stringify({
        memories: s.memories,
        life: s.life,
        initiative: s.initiative,
        selfModel: s.selfModel,
      });
    }
    const selfModel = s.selfModel || s.status?.self || s.status?.life?.self || {};
    return JSON.stringify({
      selfModel,
      lifeName: s.life?.name || s.status?.profile?.name,
      profile: s.status?.profile,
    });
  }

  function renderControlTabs() {
    const sig = TABS.map((t) => `${t.id}:${t.id === ui.controlTab}`).join('|');
    if (sig === ui.controlTabsSig) return;
    ui.controlTabsSig = sig;
    dom.controlTabs.replaceChildren(...TABS.map((tab) => h('button', {
      class: 'tab',
      type: 'button',
      role: 'tab',
      id: `control-tab-${tab.id}`,
      'aria-selected': tab.id === ui.controlTab ? 'true' : 'false',
      tabindex: tab.id === ui.controlTab ? '0' : '-1',
      onclick: () => setControlTab(tab.id),
      onkeydown: (event) => {
        if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
        event.preventDefault();
        const index = TABS.findIndex((item) => item.id === ui.controlTab);
        const next = (index + (event.key === 'ArrowRight' ? 1 : -1) + TABS.length) % TABS.length;
        setControlTab(TABS[next].id);
        const target = dom.controlTabs.querySelector(`#control-tab-${TABS[next].id}`);
        if (target) target.focus();
      },
    }, tab.label)));
  }

  function setControlTab(tabId) {
    ui.controlTab = tabId;
    ui.controlSig = '';
    renderControl(true);
    dom.controlScroll.scrollTop = 0;
    dom.controlTabs.scrollLeft = 0;
  }

  function buildStatusBlock(s) {
    const live = s.connection === 'live';
    const paused = s.status?.profile?.paused === true;
    const desktop = s.desktop || {};
    let title = 'Ready';
    let detail = 'Ask for anything. Each task keeps its own chat';
    let actions = [];
    if (!live) {
      title = 'Machina is offline';
      detail = s.connectionDetail || 'Maki can’t reach the local gateway on port 8000.';
      actions = [textButton('Try again', 'retry')];
    } else if (paused) {
      title = 'Maki is paused';
      detail = 'Tasks wait until you resume.';
      actions = [textButton('Resume', 'profile-paused', { paused: false })];
    } else if (isBusy(s)) {
      title = 'Working';
      if (desktop.delivering) detail = `Driving ${shortText(desktop.label || 'the desktop', 70)}`;
      else if (s.activePrompt) detail = shortText(s.activePrompt, 140);
      else detail = 'Maki is in the middle of something.';
      actions = [textButton('Stop', 'stop', {}, 'danger')];
    }
    return h('section', { class: 'panel status-block' },
      h('h1', { class: 'status-title' }, title),
      h('p', { class: 'status-text' }, detail),
      actions.length ? h('div', { class: 'actions-row' }, ...actions) : null,
    );
  }

  function permPill(label, tone = 'muted') {
    return h('span', { class: `perm-pill perm-pill--${tone}` },
      h('span', { class: 'perm-dot', 'aria-hidden': 'true' }),
      label,
    );
  }

  function buildPermissionsPanel(s) {
    const platform = s.platform || 'darwin';
    const perms = s.permissions || {};
    const needsReset = perms.needsReset || {};
    const mode = String(s.status?.profile?.autonomyMode || s.settings?.autonomyMode || 'auto-safe').toLowerCase();
    const grants = arrays(s.grants || s.status?.grants);
    const approvals = arrays(s.approvalCards || s.status?.approvalCards);

    const accOk = perms.accessibility === true;
    const screenOk = perms.screenRecording === true;
    const micStatus = String(perms.microphone || 'notDetermined');
    const speechStatus = String(perms.speech || 'notDetermined');
    const micOk = micStatus === 'authorized';
    const speechOk = speechStatus === 'authorized';
    const micDenied = micStatus === 'denied' || micStatus === 'restricted';
    const speechDenied = speechStatus === 'denied' || speechStatus === 'restricted';

    const missingCount = (accOk ? 0 : 1) + (screenOk ? 0 : 1) + (micDenied ? 1 : 0) + (speechDenied ? 1 : 0);
    const summaryLabel = missingCount === 0
      ? (micOk && speechOk ? 'All granted' : 'Desktop ready')
      : `${missingCount} needed`;

    const modeNote = mode === 'full'
      ? 'Full local access — drives apps & runs local work without prompting. External sends still confirm. Remembered across restarts.'
      : mode === 'ask'
        ? 'Ask first — confirms desktop input, edits outside your project, and risky actions. Remembered across restarts.'
        : 'Auto-safe — drives local apps & routine files automatically; asks before risky or external actions. Remembered across restarts.';

    const modeOptions = [
      { id: 'ask', label: 'Ask' },
      { id: 'auto-safe', label: 'Auto-safe' },
      { id: 'full', label: 'Full' },
    ];

    const permRow = ({ title, note, statusLabel, tone, pane, showOpen, openLabel = 'Open', extraAction = null }) => h('div', { class: 'setting-row perm-row' },
      h('div', { class: 'setting-text' },
        h('p', { class: 'setting-title' }, title),
        h('p', { class: 'setting-note' }, note),
      ),
      h('div', { class: 'perm-controls' },
        permPill(statusLabel, tone),
        extraAction,
        showOpen ? textButton(openLabel, 'open-permissions', { pane }) : null,
      ),
    );

    const children = [
      h('div', { class: 'setting-row perm-mode-row' },
        h('div', { class: 'setting-text' },
          h('p', { class: 'setting-title' }, 'Access level'),
          h('p', { class: 'setting-note' }, modeNote),
        ),
        h('div', { class: 'segmented', role: 'radiogroup', 'aria-label': 'Maki access level' },
          ...modeOptions.map((opt) => h('button', {
            class: 'seg-btn',
            type: 'button',
            role: 'radio',
            'aria-checked': mode === opt.id ? 'true' : 'false',
            onclick: () => invokeAction('autonomy-mode', { mode: opt.id }),
          }, opt.label)),
        ),
      ),
      h('p', { class: 'subsection-title' }, platform === 'win32' ? 'Windows permissions' : 'macOS permissions'),
      permRow({
        title: 'Accessibility',
        note: accOk
          ? 'Click, type, and drive desktop apps'
          : needsReset.accessibility
            ? 'macOS reset this — toggle Maki off & back on, then hit Re-check'
            : 'Required for Maki to click, type, and drive apps',
        statusLabel: accOk ? 'Granted' : (needsReset.accessibility ? 'Re-enable' : 'Needs access'),
        tone: accOk ? 'good' : 'warn',
        pane: 'accessibility',
        showOpen: !accOk,
      }),
      permRow({
        title: 'Screen Recording',
        note: screenOk
          ? 'Read screen content & inspect windows'
          : 'Already toggled ON in System Settings? Toggle Maki off & back on (for updated build), then click Relaunch.',
        statusLabel: screenOk ? 'Granted' : (needsReset.screenRecording ? 'Re-enable' : 'Needs access'),
        tone: screenOk ? 'good' : 'warn',
        pane: 'screen',
        showOpen: !screenOk,
        extraAction: !screenOk && platform === 'darwin' ? textButton('Relaunch', 'relaunch-app') : null,
      }),
      permRow({
        title: 'Microphone',
        note: micOk
          ? 'Hands-free voice mode ready'
          : micDenied
            ? 'Allow Microphone for Maki Voice in System Settings'
            : 'Click Allow to prompt once for hands-free voice mode',
        statusLabel: micOk ? 'Granted' : (micDenied ? 'Denied' : 'Not requested'),
        tone: micOk ? 'good' : (micDenied ? 'bad' : 'muted'),
        pane: 'microphone',
        openLabel: micDenied ? 'Open' : 'Allow',
        showOpen: !micOk,
      }),
      permRow({
        title: platform === 'win32' ? 'Speech engine' : 'Speech Recognition',
        note: speechOk
          ? 'On-device speech-to-text active'
          : speechDenied
            ? 'Allow Speech Recognition for Maki Voice in System Settings'
            : speechStatus === 'unavailable'
              ? 'Install a Windows speech language pack in Settings'
              : 'On-device transcription; click Allow to enable once',
        statusLabel: speechOk ? 'Granted' : (speechDenied ? 'Denied' : (speechStatus === 'unavailable' ? 'Unavailable' : 'Not requested')),
        tone: speechOk ? 'good' : (speechDenied ? 'bad' : (speechStatus === 'unavailable' ? 'warn' : 'muted')),
        pane: 'speech',
        openLabel: speechDenied ? 'Open' : 'Allow',
        showOpen: !speechOk,
      }),
    ];

    if (approvals.length) {
      children.push(h('p', { class: 'subsection-title' }, `Waiting for approval (${approvals.length})`));
      for (const card of approvals.slice(0, 6)) {
        const reqId = card.request_id || card.requestId || '';
        const sessId = card.session_id || card.sessionId || s.status?.sessionId || '';
        children.push(ledgerRow({
          title: card.operation || 'Action approval',
          note: shortText(card.target || card.display || '', 140),
          meta: 'pending',
          metaClass: 'working',
          actions: reqId && sessId ? [
            textButton('Allow', 'approval-resolve', { requestId: reqId, sessionId: sessId, verdict: 'approved' }),
            textButton('Deny', 'approval-resolve', { requestId: reqId, sessionId: sessId, verdict: 'denied' }, 'danger'),
          ] : [],
        }));
      }
    }

    children.push(h('p', { class: 'subsection-title' }, grants.length ? `Remembered grants (${grants.length})` : 'Remembered grants'));
    if (grants.length) {
      for (const grant of grants.slice(0, 8)) {
        const ops = arrays(grant.scope?.operations).join(', ') || 'scoped grant';
        const targets = arrays(grant.scope?.targets);
        const budget = grant.maxActions != null ? `${grant.actionsUsed ?? 0}/${grant.maxActions} uses` : 'standing';
        const expiry = grant.expiresAt ? `until ${timeLabel(grant.expiresAt)}` : 'no expiry';
        children.push(ledgerRow({
          title: shortText(ops, 80),
          note: [targets.length ? targets.join(', ') : '', grant.reason || '', `${budget} · ${expiry}`].filter(Boolean).join(' · '),
          actions: grant.id ? [textButton('Revoke', 'grant-revoke', { id: grant.id }, 'danger')] : [],
        }));
      }
    } else {
      children.push(emptyCopy('Standing access comes from your Access level above. Scoped grants appear here when created.'));
    }

    return panel('Permissions & Access', {
      meta: summaryLabel,
      tools: textButton('Re-check', 'recheck-permissions'),
      children,
    });
  }

  function buildModelPanel(s) {
    const activeProvider = String(s.status?.provider || '').trim();
    const activeModel = String(s.status?.model || '').trim();
    const providers = arrays(s.providers);
    const modelsProvider = String(s.modelsProvider || activeProvider || providers[0]?.name || '').trim();
    const models = arrays(s.models);
    const modelsError = String(s.modelsError || '').trim();

    const providerNames = providers.map((p) => String(p.name || '')).filter(Boolean);
    if (modelsProvider && !providerNames.includes(modelsProvider)) providerNames.unshift(modelsProvider);
    if (activeProvider && !providerNames.includes(activeProvider)) providerNames.unshift(activeProvider);

    const providerSelect = h('select', {
      class: 'select-control',
      'aria-label': 'Provider',
      onchange: () => {
        const chosen = providerSelect.value;
        if (chosen) invokeAction('models-fetch', { provider: chosen, refresh: false });
      },
    }, ...providerNames.map((name) => {
      const entry = providers.find((p) => p.name === name);
      const label = entry?.kind === 'named' ? `${name} (custom)` : name;
      return h('option', { value: name, selected: name === modelsProvider }, label);
    }));
    providerSelect.value = modelsProvider;

    const modelChoices = [];
    const seen = new Set();
    const pushModel = (id, label) => {
      const key = String(id || '').trim();
      if (!key || seen.has(key)) return;
      seen.add(key);
      modelChoices.push({ id: key, label: label || key });
    };
    if (activeModel && (!modelsProvider || modelsProvider === activeProvider)) {
      pushModel(activeModel, `${activeModel} (current)`);
    }
    for (const item of models) {
      const id = typeof item === 'string' ? item : (item.id || item.name || item.model || '');
      const name = typeof item === 'object' && item.name && item.name !== id ? `${item.name} (${id})` : id;
      pushModel(id, name);
    }

    const modelSelect = h('select', {
      class: 'select-control',
      'aria-label': 'Model',
      onchange: () => {
        const chosenModel = modelSelect.value;
        const chosenProvider = providerSelect.value;
        if (chosenModel) {
          invokeAction('model-set', {
            provider: chosenProvider,
            model: chosenModel,
            saveDefault: Boolean(saveDefaultCheck.checked),
          });
        }
      },
    }, ...(modelChoices.length
      ? modelChoices.map((m) => h('option', { value: m.id, selected: m.id === activeModel }, m.label))
      : [h('option', { value: '' }, modelsError ? 'Enter model below…' : 'Loading models…')]));
    if (activeModel && seen.has(activeModel)) modelSelect.value = activeModel;

    const saveDefaultCheck = h('input', { type: 'checkbox' });
    const customInput = h('input', {
      class: 'inline-input',
      type: 'text',
      maxlength: '200',
      placeholder: 'Or type any model ID (e.g. claude-sonnet-4-6, gpt-5.4)…',
      'aria-label': 'Custom model ID',
    });
    const customForm = h('form', {
      class: 'inline-form',
      onsubmit: (event) => {
        event.preventDefault();
        const value = customInput.value.trim();
        if (!value) return;
        invokeAction('model-set', {
          provider: providerSelect.value || activeProvider,
          model: value,
          saveDefault: Boolean(saveDefaultCheck.checked),
        });
        customInput.value = '';
      },
    }, customInput, h('button', { class: 'text-button', type: 'submit' }, 'Use'));

    return panel('Model', {
      meta: activeProvider ? `${activeProvider} · ${shortText(activeModel || 'default', 28)}` : (activeModel || 'default'),
      tools: h('div', { class: 'panel-tools' },
        textButton('Refresh', 'models-fetch', { provider: modelsProvider || activeProvider, refresh: true }),
        textButton('Follow default', 'model-set', { inherit: true }),
      ),
      children: [
        h('p', { class: 'setting-note' }, 'Applies to Maki and every worker Maki spawns. Uses Machina’s configured providers and auth.'),
        h('div', { class: 'model-grid' },
          h('label', { class: 'field-stack' },
            h('span', { class: 'field-label' }, 'Provider'),
            providerSelect,
          ),
          h('label', { class: 'field-stack' },
            h('span', { class: 'field-label' }, 'Model'),
            modelSelect,
          ),
        ),
        customForm,
        h('div', { class: 'model-actions' },
          h('label', { class: 'check-label' }, saveDefaultCheck, 'Also save as Machina default'),
          modelsError ? h('span', { class: 'setting-note' }, shortText(modelsError, 80)) : null,
        ),
      ],
    });
  }

  function buildGeneralTab(s) {
    const settings = s.settings || {};
    const voice = s.voice || {};
    const platform = s.platform || 'darwin';
    const nodes = [buildStatusBlock(s), buildModelPanel(s), buildPermissionsPanel(s)];
    nodes.push(panel('Settings', {
      children: [
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Voice'),
            h('p', { class: 'setting-note' }, voice.supported === false
              ? 'Voice input is not available on this platform.'
              : `${voice.shortcut || '⌘⇧M'} anywhere to start live voice. Pause to send, keep talking to steer, Esc to exit.`),
          ),
          voice.supported === false ? null : h('button', {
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
            h('p', { class: 'setting-note' }, 'Keep Maki ready in the notch after you sign in.'),
          ),
          toggleSwitch(Boolean(settings.launchAtLogin), (value) => invokeAction('setting', { key: 'launchAtLogin', value }), 'Start at login'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Reduce motion'),
            h('p', { class: 'setting-note' }, 'Calm screen and cursor motion.'),
          ),
          toggleSwitch(Boolean(settings.reduceMotion), (value) => invokeAction('setting', { key: 'reduceMotion', value }), 'Reduce motion'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Clear the glass'),
            h('p', { class: 'setting-note' }, 'Remove everything Maki has drawn on screen.'),
          ),
          textButton('Clear ink', 'clear-ink'),
        ),
      ],
    }));
    nodes.push(panel('Machine', {
      children: [
        facts([
          ['Gateway', s.gatewayOrigin || 'http://127.0.0.1:8000'],
          ['Version', s.version ? `v${s.version}` : 'unknown'],
          ['Platform', formatPlatform(platform)],
          ['Model', s.status?.model || 'unknown'],
          ['Shortcut', platform === 'darwin' ? '⌃⇧Space' : 'Ctrl+Shift+Space'],
        ]),
      ],
    }));
    return nodes;
  }

  function buildWorkTab(s) {
    const paused = s.status?.profile?.paused === true;
    const goals = arrays(s.goals);
    const activeGoals = goals.filter((goal) => ['active', 'paused', 'pending'].includes(String(goal.status || '').toLowerCase()));
    const finishedGoals = goals.filter((goal) => ['done', 'cancelled'].includes(String(goal.status || '').toLowerCase()));
    const workers = arrays(s.workers);
    const activeWorkers = workers.filter((worker) => ['running', 'queued', 'pending', 'waiting_approval'].includes(String(worker.status || '').toLowerCase()));
    const events = arrays(s.events).filter((event) => !(event.source === 'overlay' && event.kind === 'sketch'));
    const batches = arrays(s.batches);
    const nodes = [];

    const goalInput = h('input', {
      class: 'inline-input',
      type: 'text',
      maxlength: '400',
      placeholder: 'Add a standing goal',
      'aria-label': 'New goal',
      'data-focus-id': 'goal-input',
    });
    const goalForm = h('form', { class: 'inline-form' }, goalInput,
      h('button', { class: 'text-button', type: 'submit' }, 'Add'));
    goalForm.addEventListener('submit', (event) => {
      event.preventDefault();
      const titleValue = goalInput.value.trim();
      if (!titleValue) return;
      invokeAction('goal-create', { title: titleValue });
      goalInput.value = '';
    });
    const goalRows = [];
    for (const goal of activeGoals.concat(finishedGoals).slice(0, 12)) {
      const status = String(goal.status || '').toLowerCase();
      const rowActions = [];
      if (['active', 'paused', 'pending'].includes(status)) {
        rowActions.push(textButton('Done', 'goal-status', { id: goal.id, status: 'done' }));
        rowActions.push(textButton('Drop', 'goal-status', { id: goal.id, status: 'cancelled' }, 'danger'));
      } else {
        rowActions.push(textButton('Reopen', 'goal-status', { id: goal.id, status: 'active' }));
      }
      goalRows.push(ledgerRow({
        title: goal.title || 'Untitled goal',
        note: goal.detail || '',
        meta: status.replace(/_/g, ' '),
        metaClass: ['active', 'running'].includes(status) ? 'working' : '',
        actions: rowActions,
      }));
    }
    nodes.push(panel('Goals', {
      meta: activeGoals.length ? `${activeGoals.length} open` : 'none',
      tools: h('button', {
        class: 'text-button',
        type: 'button',
        onclick: () => invokeAction('profile-paused', { paused: !paused }),
      }, paused ? 'Resume heartbeat' : 'Pause heartbeat'),
      children: [goalForm, ...(goalRows.length ? goalRows : [emptyCopy('No standing goals yet.')])],
    }));

    nodes.push(panel('Workers', {
      meta: activeWorkers.length ? `${activeWorkers.length} active` : `${workers.length}`,
      children: workers.length
        ? workers.slice(0, 8).map((worker) => ledgerRow({
          title: shortText(worker.task || worker.agent || 'Worker', 130),
          note: worker.response ? shortText(worker.response, 220) : (worker.agent ? `Agent: ${worker.agent}` : ''),
          meta: String(worker.status || '').replace(/_/g, ' '),
          metaClass: ['running', 'queued', 'pending'].includes(String(worker.status || '').toLowerCase()) ? 'working' : '',
        }))
        : [emptyCopy('No workers yet. Delegated tasks show up here and in their own chat.')],
    }));

    if (batches.length) {
      nodes.push(panel('Batches', {
        children: batches.slice(0, 4).map((batch) => ledgerRow({
          title: batch.goal || batch.id || 'Batch',
          note: `${batch.done ?? 0} of ${batch.total ?? 0} done`,
          meta: batch.status || '',
          metaClass: batch.status === 'running' ? 'working' : '',
        })),
      }));
    }

    nodes.push(panel('Activity', {
      meta: events.length ? `${events.length} recent` : '',
      children: events.length
        ? events.slice(0, 8).map((event) => h('div', { class: 'event-row' },
          h('span', { class: 'event-time' }, timeLabel(event.created_at || event.createdAt)),
          h('span', { class: 'event-text' }, eventText(event)),
          h('span', { class: 'event-kind' }, event.kind || event.source || 'event'),
        ))
        : [emptyCopy('Nothing has happened yet.')],
    }));
    return nodes;
  }

  function buildConnectTab(s) {
    const servers = arrays(s.mcpServers);
    const catalog = arrays(s.mcpCatalog);
    const configuredIds = new Set(servers.map((srv) => String(srv.id || '')));

    const serverRows = servers.length
      ? servers.map((server) => {
        const state = String(server.state || 'disconnected').toLowerCase();
        const toolCount = Number(server.tool_count ?? server.toolCount ?? 0);
        const isConnected = state === 'connected';
        const needsAuth = state === 'auth_required';
        const metaText = isConnected && toolCount > 0
          ? `connected · ${toolCount} tools`
          : state.replace(/_/g, ' ');
        const actions = [];
        if (needsAuth) {
          actions.push(textButton('Sign in', 'mcp-oauth', { id: server.id }));
        } else if (isConnected) {
          actions.push(textButton('Disconnect', 'mcp-disconnect', { id: server.id }));
        } else {
          actions.push(textButton('Connect', 'mcp-connect', { id: server.id }));
        }
        actions.push(textButton('Remove', 'mcp-remove', { id: server.id }, 'danger'));
        const detail = [
          server.endpoint || server.command || '',
          server.last_error ? shortText(server.last_error, 110) : '',
        ].filter(Boolean).join(' · ');
        return ledgerRow({
          title: server.display_name || server.displayName || server.id || 'Connector',
          note: detail,
          meta: metaText,
          metaClass: isConnected ? 'working' : '',
          actions,
        });
      })
      : [emptyCopy('No Machina MCP servers configured yet. Add one below or from the starter catalog.')];

    const urlInput = h('input', {
      class: 'inline-input',
      type: 'url',
      maxlength: '500',
      placeholder: 'Paste an MCP server URL (https://…/mcp)',
      'aria-label': 'MCP server URL',
    });
    const urlForm = h('form', {
      class: 'inline-form',
      onsubmit: (event) => {
        event.preventDefault();
        const endpoint = urlInput.value.trim();
        if (!endpoint) return;
        invokeAction('mcp-add-url', { endpoint });
        urlInput.value = '';
      },
    }, urlInput, h('button', { class: 'text-button', type: 'submit' }, 'Add & connect'));

    const starters = catalog.filter((entry) => {
      if (!entry || !entry.id || configuredIds.has(String(entry.id))) return false;
      const st = String(entry.setup?.type || entry.setup_type || entry.setupType || 'none');
      return st === 'none' || st === 'oauth' || entry.id === 'context7';
    });
    const nodes = [
      panel('Machina MCP servers', {
        meta: servers.length ? `${servers.filter((srv) => srv.state === 'connected').length}/${servers.length} connected` : 'shared',
        tools: textButton('Refresh', 'refresh'),
        children: [
          h('p', { class: 'setting-note' }, 'Shared with Machina — servers connected here or in the terminal work for both Maki and your workers.'),
          urlForm,
          ...serverRows,
        ],
      }),
    ];

    if (starters.length) {
      nodes.push(panel('Starter catalog', {
        meta: `${starters.length} one-click`,
        children: starters.slice(0, 12).map((entry) => {
          const st = String(entry.setup?.type || entry.setup_type || entry.setupType || 'none');
          return ledgerRow({
            title: entry.displayName || entry.display_name || entry.id,
            note: entry.description || entry.config?.endpoint || '',
            meta: st === 'oauth' ? 'OAuth sign-in' : 'ready',
            actions: [textButton(st === 'oauth' ? 'Connect' : 'Add', 'mcp-add-catalog', { id: entry.id })],
          });
        }),
      }));
    } else if (!configuredIds.has('context7')) {
      nodes.push(panel('Quick add', {
        children: [
          ledgerRow({
            title: 'Context7',
            note: 'Current library and framework documentation over MCP.',
            actions: [textButton('Add Context7', 'mcp-add-context7')],
          }),
        ],
      }));
    }
    return nodes;
  }

  function buildMemoryTab(s) {
    const memories = arrays(s.memories);
    const life = s.life || {};
    const selfModel = s.selfModel || s.status?.self || s.status?.life?.self || {};
    const initiative = s.initiative || s.status?.initiative || life.initiative || {};
    const projects = arrays(life.projects);
    const recent = arrays(life.recent);
    const nodes = [];

    const memoryInput = h('input', {
      class: 'inline-input',
      type: 'text',
      maxlength: '600',
      placeholder: 'Add a memory',
      'aria-label': 'Add memory',
      'data-focus-id': 'memory-input',
    });
    const memoryForm = h('form', { class: 'inline-form' }, memoryInput,
      h('button', { class: 'text-button', type: 'submit' }, 'Save'));
    memoryForm.addEventListener('submit', (event) => {
      event.preventDefault();
      const value = memoryInput.value.trim();
      if (!value) return;
      invokeAction('memory-add', { value });
      memoryInput.value = '';
    });
    const memoryRows = memories.length
      ? memories.slice(0, 12).map((memory) => ledgerRow({
        title: memory.value || memory.key || '',
        note: memory.key || '',
        meta: [memory.category || '', memory.pinned ? 'pinned' : ''].filter(Boolean).join(' · '),
        actions: [textButton('Forget', 'memory-forget', { key: memory.key }, 'danger')],
      }))
      : [emptyCopy('Nothing kept yet.')];
    nodes.push(panel('Memory', { meta: `${memories.length}`, children: [memoryForm, ...memoryRows] }));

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
    nodes.push(panel('Personal life', {
      meta: life.enabled ? 'on' : 'off',
      children: [
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Independent activity'),
            h('p', { class: 'setting-note' }, life.enabled ? 'Maki can explore, make things, and tell you about it.' : 'Off. Maki waits for your requests.'),
          ),
          toggleSwitch(Boolean(life.enabled), (value) => invokeAction('life-toggle', { enabled: value }), 'Independent activity'),
        ),
        ...(projectRows.length ? projectRows : [emptyCopy('No personal projects yet.')]),
        ...(recent.length ? recent.slice(0, 2).map((activity) => ledgerRow({
          title: shortText(activity.observation || activity.reflection || activity.error || 'A personal cycle', 150),
          note: activity.artifact ? `Artifact: ${shortText(activity.artifact, 60)}` : '',
          meta: [activity.status || '', relativeLabel(activity.finished_at || activity.started_at)].filter(Boolean).join(' · '),
        })) : []),
      ],
    }));

    const pendingInitiative = arrays(initiative.pending).filter((item) =>
      ['ready', 'shared', 'claimed'].includes(String(item.state || item.status || 'ready')));
    if (pendingInitiative.length) {
      nodes.push(panel('Worth sharing', {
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
    return nodes;
  }

  function buildMakiTab(s) {
    const selfModel = s.selfModel || s.status?.self || s.status?.life?.self || {};
    const identity = selfModel.identity || {};
    const traits = selfModel.traits || {};
    const interests = arrays(selfModel.interests);
    const opinions = arrays(selfModel.opinions);
    const reflection = selfModel.reflection || {};
    const values = arrays(identity.values);
    const heroTitle = identity.name || s.status?.profile?.name || 'Maki';
    const traitRows = Object.entries(traits)
      .filter(([, value]) => typeof value === 'number')
      .sort((a, b) => b[1] - a[1])
      .map(([name, value], index) => h('div', { class: 'trait-row', dataset: { tone: String(index % 5) } },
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
    return [
      panel(heroTitle, {
        meta: values.join(' · '),
        children: [
          reflection.lastSummary ? h('p', { class: 'status-text' }, shortText(reflection.lastSummary, 320)) : null,
          ...traitRows,
          h('h3', { class: 'subsection-title' }, 'Interests'),
          ...interestRows,
          ...(opinionRows.length ? [h('h3', { class: 'subsection-title' }, 'Opinions'), ...opinionRows] : []),
        ].filter(Boolean),
      }),
    ];
  }

  function renderControl(force = false) {
    const s = ui.snapshot;
    if (!s || !ui.controlOpen) return;
    renderControlTabs();
    const active = TABS.find((tab) => tab.id === ui.controlTab) || TABS[0];
    dom.controlTitle.textContent = active.label;
    dom.controlTabs.setAttribute('aria-label', 'Control sections');
    const sig = `${ui.controlTab}|${s.connection}|${controlTabData(ui.controlTab, s)}`;
    if (!force && sig === ui.controlSig) return;
    ui.controlSig = sig;
    const activeEl = document.activeElement;
    const focusId = activeEl && activeEl.dataset ? activeEl.dataset.focusId : '';
    const selection = focusId && typeof activeEl.selectionStart === 'number'
      ? [activeEl.selectionStart, activeEl.selectionEnd]
      : null;
    const inputValue = focusId && activeEl && typeof activeEl.value === 'string'
      && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA')
      ? activeEl.value
      : null;
    let nodes;
    switch (ui.controlTab) {
      case 'work': nodes = buildWorkTab(s); break;
      case 'connect': nodes = buildConnectTab(s); break;
      case 'memory': nodes = buildMemoryTab(s); break;
      case 'maki': nodes = buildMakiTab(s); break;
      default: nodes = buildGeneralTab(s);
    }
    dom.controlHost.replaceChildren(...nodes);
    if (focusId) {
      const next = dom.controlHost.querySelector(`[data-focus-id="${focusId}"]`);
      if (next) {
        if (inputValue !== null && 'value' in next) next.value = inputValue;
        next.focus({ preventScroll: true });
        if (selection && typeof next.setSelectionRange === 'function') {
          try { next.setSelectionRange(selection[0], selection[1]); } catch { /* noop */ }
        }
      }
    }
  }

  function openControl() {
    if (ui.shell !== 'panel') return;
    ui.controlOpen = true;
    ui.controlSig = '';
    invokeAction('view', { view: 'control' });
    syncWorkspaceVisibility();
    renderWorkspace(true);
    requestResize();
    requestAnimationFrame(() => {
      const selected = dom.controlTabs.querySelector('[aria-selected="true"]');
      if (selected) selected.focus({ preventScroll: true });
    });
  }

  function closeControl() {
    if (!ui.controlOpen) return;
    ui.controlOpen = false;
    ui.sidebarSig = '';
    invokeAction('view', { view: 'workspace' });
    syncWorkspaceVisibility();
    renderWorkspace(true);
    requestResize();
    requestAnimationFrame(() => focusComposer());
  }

  // ─── Global update ────────────────────────────────────────────────────

  function updateAll(force = false) {
    const s = ui.snapshot;
    if (!s) return;
    updateBody();
    syncVoiceButtons();
    updateQuestions();
    updateStatusTexts();
    syncVoiceTranscript();
    if (s.notice && s.notice.id && s.notice.id !== ui.noticeShownId) {
      ui.noticeShownId = s.notice.id;
      showNotice(s.notice.text);
    }
    if (ui.shell === 'glance') {
      renderGlance();
    } else if (ui.shell === 'panel') {
      renderWorkspace(force);
    }
    updateEyeGaze();
    requestResize();
  }

  function applySnapshot(snapshot) {
    if (!snapshot) return;
    ui.snapshot = snapshot;
    if (snapshot.settings || 'reduceMotion' in snapshot) {
      const reduced = Boolean(snapshot.reduceMotion ?? snapshot.settings?.reduceMotion);
      if (reduced !== ui.reduceMotion) {
        ui.reduceMotion = reduced;
        // Both animated surfaces must repaint immediately with the new mode.
        drawEyes(performance.now());
        if (ui.shell === 'panel' && !ui.controlOpen) {
          drawBackdrop();
        }
      }
    }
    if ('selectedThreadId' in snapshot) {
      const selected = snapshot.selectedThreadId || null;
      const pending = ui.pendingThreadSelection;
      if (pending && (selected === pending.id || Date.now() - pending.at > 2000)) {
        ui.pendingThreadSelection = null;
      }
      // Do not let an older snapshot undo the chat the user just clicked.
      if (!ui.pendingThreadSelection && selected !== ui.selectedThreadId) {
        ui.selectedThreadId = selected;
        ui.transcriptSig = '';
        ui.forceScroll = true;
      }
    }
    updateAll(false);
  }

  // ─── Events ───────────────────────────────────────────────────────────

  function sendComposer() {
    const text = dom.composerInput.value.trim();
    if (!text) return;
    dom.composerInput.value = '';
    autosizeComposer();
    if (text === '/clear' || text === '/clear-ink') {
      invokeAction('clear-ink');
      return;
    }
    if (text === '/stop') {
      invokeAction('stop');
      return;
    }
    ui.forceScroll = true;
    updateComposerState();
    invokeAction('prompt', { text });
    focusComposer();
  }

  function bindEvents() {
    const hover = (inside) => bridge.send('maki:notch-hover', inside);
    dom.notchShell.addEventListener('mouseenter', () => hover(true));
    dom.notchShell.addEventListener('mouseleave', () => hover(false));
    dom.workspaceView.addEventListener('mouseenter', () => hover(true));
    dom.workspaceView.addEventListener('mouseleave', () => hover(false));
    dom.glanceView.addEventListener('mouseenter', () => hover(true));
    dom.glanceView.addEventListener('mouseleave', () => hover(false));

    dom.notchShell.addEventListener('click', (event) => {
      event.preventDefault();
      if (ui.shell === 'panel') collapse();
      else if (ui.shell === 'glance') openPanel();
      else openPanel();
    });
    dom.notchShell.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        if (ui.shell === 'panel') collapse();
        else openPanel();
      }
    });

    // Glance
    dom.glanceForm.addEventListener('submit', (event) => {
      event.preventDefault();
      sendFromGlance();
    });
    dom.glanceInput.addEventListener('pointerdown', () => {
      if (ui.shell === 'glance') invokeAction('focus');
    });
    dom.glanceInput.addEventListener('focus', () => {
      if (ui.shell === 'glance') invokeAction('focus');
    });
    dom.glanceInput.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        dom.glanceInput.value = '';
        collapse();
      }
    });
    dom.glanceOpen.addEventListener('click', () => {
      ui.pendingFocus = true;
      invokeAction('open');
    });
    dom.glanceVoice.addEventListener('click', () => invokeAction('voice-toggle'));
    dom.glanceTask.addEventListener('click', async () => {
      const id = dom.glanceTask.dataset.id;
      if (id) {
        ui.selectedThreadId = id;
        ui.transcriptSig = '';
        ui.forceScroll = true;
        ui.pendingFocus = false;
        await invokeAction('thread-open', { threadId: id });
        await invokeAction('open');
      } else {
        ui.pendingFocus = false;
        await invokeAction('open');
      }
    });

    // Sidebar
    dom.newChatButton.addEventListener('click', () => startNewChat());
    dom.newFolderButton.addEventListener('click', (event) => {
      event.stopPropagation();
      toggleSidebarAction({
        type: 'create-folder',
        threadIds: ui.selectedThreads.size ? [...ui.selectedThreads] : [],
      });
    });
    if (dom.selectModeButton) {
      dom.selectModeButton.addEventListener('click', (event) => {
        event.stopPropagation();
        toggleSelectMode();
      });
    }
    if (dom.filterChatsButton) {
      dom.filterChatsButton.addEventListener('click', (event) => {
        event.stopPropagation();
        ui.filterOpen = !ui.filterOpen;
        if (!ui.filterOpen) {
          ui.chatFilter = '';
          if (dom.railFilterInput) dom.railFilterInput.value = '';
        }
        ui.sidebarSig = '';
        renderSidebar(true);
        if (ui.filterOpen && dom.railFilterInput) {
          requestAnimationFrame(() => dom.railFilterInput.focus({ preventScroll: true }));
        }
      });
    }
    if (dom.railFilterInput) {
      dom.railFilterInput.addEventListener('input', () => {
        ui.chatFilter = dom.railFilterInput.value;
        ui.sidebarSig = '';
        renderSidebar(true);
      });
      dom.railFilterInput.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          ui.chatFilter = '';
          ui.filterOpen = false;
          dom.railFilterInput.value = '';
          ui.sidebarSig = '';
          renderSidebar(true);
        }
      });
    }
    if (dom.railFilterClear) {
      dom.railFilterClear.addEventListener('click', () => {
        ui.chatFilter = '';
        if (dom.railFilterInput) {
          dom.railFilterInput.value = '';
          dom.railFilterInput.focus({ preventScroll: true });
        }
        ui.sidebarSig = '';
        renderSidebar(true);
      });
    }
    document.addEventListener('pointerdown', (event) => {
      if (!ui.sidebarAction) return;
      const target = event.target;
      if (target && typeof target.closest === 'function' && target.closest('.side-panel, .folder-rename-form, .row-tool, .bulk-bar, #newFolderButton')) return;
      closeSidebarAction();
    });
    window.addEventListener('pointermove', (event) => {
      const drag = ui.drag;
      if (!drag) return;
      if (!drag.active) {
        const dist = Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY);
        if (dist < 6) return;
        activateDrag(drag, event.clientX, event.clientY);
      }
      if (drag.ghost) {
        drag.ghost.style.transform = `translate3d(${Math.round(event.clientX + 14)}px, ${Math.round(event.clientY + 12)}px, 0)`;
      }
      updateDragTarget(drag, event.clientX, event.clientY);
    });
    window.addEventListener('pointerup', () => {
      if (ui.drag) finishDrag(ui.drag);
    });
    window.addEventListener('pointercancel', () => {
      if (ui.drag) cancelDrag();
    });
    dom.railToggle.addEventListener('click', () => collapse());
    dom.controlButton.addEventListener('click', () => {
      if (ui.controlOpen) closeControl();
      else openControl();
    });
    dom.voiceButton.addEventListener('click', () => invokeAction('voice-toggle'));
    dom.controlBack.addEventListener('click', () => closeControl());
    if (dom.chatModelButton) {
      dom.chatModelButton.addEventListener('click', () => {
        ui.controlTab = 'general';
        openControl();
      });
    }

    // Composer
    dom.composerForm.addEventListener('submit', (event) => {
      event.preventDefault();
      sendComposer();
    });
    dom.composerInput.addEventListener('input', () => {
      autosizeComposer();
      updateComposerState();
    });
    dom.composerInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendComposer();
      }
    });
    dom.voiceToggle.addEventListener('click', () => invokeAction('voice-toggle'));
    dom.stopButton.addEventListener('click', () => {
      if (ui.snapshot?.voice?.active) invokeAction('voice-cancel');
      else invokeAction('stop');
    });
    dom.composerStop.addEventListener('click', () => {
      if (ui.snapshot?.voice?.active) invokeAction('voice-cancel');
      else invokeAction('stop');
    });
    dom.messageScroll.addEventListener('scroll', () => {
      ui.forceScroll = false;
    }, { passive: true });

    // Keyboard shortcuts
    document.addEventListener('keydown', (event) => {
      const mod = event.metaKey || event.ctrlKey;
      if (mod && !event.shiftKey && event.key.toLowerCase() === 'n' && ui.shell === 'panel') {
        event.preventDefault();
        startNewChat();
        return;
      }
      if (mod && !event.shiftKey && event.key.toLowerCase() === 'a' && ui.shell === 'panel' && (ui.selectMode || ui.selectedThreads.size > 0)) {
        const tag = document.activeElement?.tagName;
        if (tag !== 'INPUT' && tag !== 'TEXTAREA') {
          event.preventDefault();
          selectAllVisibleThreads();
          return;
        }
      }
      if (event.key !== 'Escape') return;
      if (ui.drag) {
        event.preventDefault();
        cancelDrag();
        return;
      }
      if (ui.sidebarAction) {
        event.preventDefault();
        closeSidebarAction();
        return;
      }
      if (ui.selectedThreads.size > 0 || ui.selectMode) {
        event.preventDefault();
        clearThreadSelection(true);
        return;
      }
      if (ui.snapshot?.voice?.active) {
        event.preventDefault();
        invokeAction('voice-cancel');
        return;
      }
      if (ui.shell === 'compact') return;
      if (ui.shell === 'glance') {
        event.preventDefault();
        collapse();
        return;
      }
      if (ui.controlOpen) {
        event.preventDefault();
        closeControl();
        return;
      }
      if (document.activeElement === dom.composerInput && dom.composerInput.value) {
        event.preventDefault();
        dom.composerInput.value = '';
        autosizeComposer();
        updateComposerState();
        return;
      }
      event.preventDefault();
      if (isBusy(ui.snapshot) || activeTaskThread()) invokeAction('stop');
      else collapse();
    });

    window.addEventListener('resize', () => {
      resizeEyes();
      resizeBackdrop();
      requestResize(true);
    });
    window.addEventListener('pointermove', (event) => {
      ui.pointer = { x: event.clientX, y: event.clientY };
      if (!ui.reduceMotion) scheduleEyeGaze();
    }, { passive: true });
  }

  // ─── Boot ─────────────────────────────────────────────────────────────

  async function boot() {
    setupEyes();
    setupBackdrop();
    bindEvents();
    bridge.onState(applySnapshot);
    bridge.onShell(applyShell);
    bridge.onPointer((point) => {
      if (!point) return;
      ui.pointer = { x: Number(point.x) || 0, y: Number(point.y) || 0 };
      if (!ui.reduceMotion) scheduleEyeGaze();
    });
    try {
      const info = await bridge.invoke('maki:hello', { role: 'presence' });
      if (info?.shell) applyShell(info.shell);
      if (info?.snapshot) applySnapshot(info.snapshot);
      if (info?.pointer) ui.pointer = info.pointer;
    } catch {
      // Preview fallback provides its own hello result.
    }
    if (previewBridge) {
      if (previewView === 'control') {
        ui.controlOpen = true;
        ui.controlTab = params.get('tab') || 'general';
      }
      applyShell(previewBridge.initialShell());
      if (ui.controlOpen) {
        syncWorkspaceVisibility();
        renderWorkspace(true);
      }
    }
  }

  // ─── Preview bridge for design review and screenshots ─────────────────

  function createPreviewBridge(initialShell) {
    const stateListeners = [];
    const shellListeners = [];
    const now = Date.now();
    const iso = (msAgo) => new Date(now - msAgo).toISOString();
    const shellState = initialShell === 'panel' || initialShell === 'sheet'
      ? 'panel'
      : initialShell === 'glance'
        ? 'glance'
        : 'compact';
    const minimalShell = shellState === 'compact';

    const taskOneMessages = [
      { id: 'm1', role: 'user', kind: 'prompt', content: 'Look for hotels in Tokyo for March 12–14. Quiet, walkable, under $300 a night.', status: '', metadata: { turnId: 'turn-1' }, createdAt: iso(6 * 60 * 1000) },
      { id: 'm2', role: 'assistant', kind: 'reply', content: 'On it. I’m checking small, quiet stays near the river and will bring back a short list with walk times and prices.', status: 'complete', metadata: { turnId: 'turn-1' }, createdAt: iso(5.6 * 60 * 1000) },
      { id: 'm3', role: 'worker', kind: 'worker_started', content: 'Search boutique hotels in Tokyo for 12–14 March, quiet streets, walkable, under $300/night', status: 'running', metadata: { agent: 'researcher', workerId: 'ws-1', taskId: 'task-w1' }, createdAt: iso(5.4 * 60 * 1000) },
      { id: 'm4', role: 'worker', kind: 'worker_started', content: 'Cross-check neighborhood noise levels and walk times to stations', status: 'running', metadata: { agent: 'scout', workerId: 'ws-2', taskId: 'task-w2' }, createdAt: iso(5.2 * 60 * 1000) },
      { id: 'm5', role: 'worker', kind: 'worker_result', content: 'Yanaka and Kiyosumi-Shirakawa are the quietest picks within budget. Walk times to the nearest station are all under 8 minutes.', status: 'complete', metadata: { agent: 'scout', workerId: 'ws-2', taskId: 'task-w2' }, createdAt: iso(2 * 60 * 1000) },
    ];
    const taskTwoMessages = [
      { id: 't2m1', role: 'user', kind: 'prompt', content: 'Compare two flights to Lisbon in April and hold the cheaper one in a draft.', status: '', metadata: {}, createdAt: iso(46 * 60 * 1000) },
      { id: 't2m2', role: 'worker', kind: 'worker_started', content: 'Compare TAP and United options for April 8–16', status: 'running', metadata: { agent: 'researcher', workerId: 'ws-3', taskId: 'task-w3' }, createdAt: iso(45 * 60 * 1000) },
      { id: 't2m3', role: 'worker', kind: 'worker_result', content: 'TAP is €180 cheaper with one stop. Opening the airline hold page needs your approval.', status: 'waiting_approval', metadata: { agent: 'researcher', workerId: 'ws-3', taskId: 'task-w3' }, createdAt: iso(42 * 60 * 1000) },
    ];
    const taskThreeMessages = [
      { id: 't3m1', role: 'user', kind: 'prompt', content: 'Draft the project brief from my notes.', status: '', metadata: {}, createdAt: iso(26 * 60 * 60 * 1000) },
      { id: 't3m2', role: 'worker', kind: 'worker_started', content: 'Pull the decisions out of my notes and shape a one-page brief', status: 'running', metadata: { agent: 'builder', workerId: 'ws-4', taskId: 'task-w4' }, createdAt: iso(26 * 60 * 60 * 1000) },
      { id: 't3m3', role: 'worker', kind: 'worker_result', content: 'Three sections laid out and checked against the notes. Saved to draft.md.', status: 'complete', metadata: { agent: 'builder', workerId: 'ws-4', taskId: 'task-w4' }, createdAt: iso(25.5 * 60 * 60 * 1000) },
      { id: 't3m4', role: 'assistant', kind: 'update', content: 'The brief is drafted: goals, fixed decisions, and open questions, each on its own line. I saved it as `draft.md` and checked every decision against your notes.', status: 'complete', metadata: {}, createdAt: iso(25.4 * 60 * 60 * 1000) },
    ];

    const folders = [
      { id: 'folder-travel', name: 'Travel planning', position: 0, createdAt: iso(2 * 24 * 60 * 60 * 1000), updatedAt: iso(60 * 60 * 1000) },
    ];
    const threads = [
      { id: 'task-1', folderId: 'folder-travel', kind: 'task', title: 'Look for hotels in Tokyo', prompt: 'Look for hotels in Tokyo for March 12–14. Quiet, walkable, under $300 a night.', status: 'working', unread: true, createdAt: iso(6 * 60 * 1000), updatedAt: iso(2 * 60 * 1000), originTurnId: 'turn-1', workerCount: 2, activeWorkers: 1, agents: ['researcher', 'scout'], preview: 'Yanaka and Kiyosumi-Shirakawa are the quietest picks within budget.', lastRole: 'worker', lastMessageAt: iso(2 * 60 * 1000) },
      { id: 'task-2', folderId: 'folder-travel', kind: 'task', title: 'Compare flights to Lisbon', prompt: 'Compare two flights to Lisbon in April and hold the cheaper one in a draft.', status: 'waiting', unread: true, createdAt: iso(46 * 60 * 1000), updatedAt: iso(42 * 60 * 1000), originTurnId: 'turn-2', workerCount: 1, activeWorkers: 1, agents: ['researcher'], preview: 'Opening the airline hold page needs your approval.', lastRole: 'worker', lastMessageAt: iso(42 * 60 * 1000) },
      { id: 'task-3', folderId: '', kind: 'task', title: 'Draft the project brief', prompt: 'Draft the project brief from my notes.', status: 'done', unread: false, createdAt: iso(26 * 60 * 60 * 1000), updatedAt: iso(25.4 * 60 * 60 * 1000), originTurnId: 'turn-3', workerCount: 1, activeWorkers: 0, agents: ['builder'], preview: 'The brief is drafted: goals, fixed decisions, and open questions.', lastRole: 'assistant', lastMessageAt: iso(25.4 * 60 * 60 * 1000) },
      { id: 'task-4', folderId: '', kind: 'task', title: 'Clean out old notes', prompt: 'Clean out my old notes and keep what still matters.', status: 'failed', unread: false, createdAt: iso(3 * 24 * 60 * 60 * 1000), updatedAt: iso(2.9 * 24 * 60 * 60 * 1000), originTurnId: 'turn-4', workerCount: 1, activeWorkers: 0, agents: ['researcher'], preview: 'The notes folder was locked by another app.', lastRole: 'assistant', lastMessageAt: iso(2.9 * 24 * 60 * 60 * 1000) },
    ];
    const messagesByThread = {
      'task-1': { ...threads[0], messages: taskOneMessages },
      'task-2': { ...threads[1], messages: taskTwoMessages },
      'task-3': { ...threads[2], messages: taskThreeMessages },
      'task-4': { ...threads[3], messages: [
        { id: 't4m1', role: 'user', kind: 'prompt', content: 'Clean out my old notes and keep what still matters.', status: '', metadata: {}, createdAt: iso(3 * 24 * 60 * 60 * 1000) },
        { id: 't4m2', role: 'assistant', kind: 'reply', content: 'The notes folder was locked by another app, so I left everything untouched. Close it and ask again.', status: 'failed', metadata: { failed: true }, createdAt: iso(2.9 * 24 * 60 * 60 * 1000) },
      ] },
    };
    const residentThread = { id: 'home-1', kind: 'resident', title: 'Maki', prompt: '', status: 'done', unread: false, createdAt: iso(4 * 60 * 60 * 1000), updatedAt: iso(3 * 60 * 1000), originTurnId: '', workerCount: 0, activeWorkers: 0, agents: [], preview: 'I’m on it. I’ll check quiet hotels near the river and report back.', lastRole: 'assistant', lastMessageAt: iso(3 * 60 * 1000) };
    const homeThread = {
      ...residentThread,
      messages: [
        { id: 'h1', role: 'user', kind: 'prompt', content: 'What have you been up to?', status: '', metadata: {}, createdAt: iso(30 * 60 * 1000) },
        { id: 'h2', role: 'assistant', kind: 'message', content: 'I sketched a tiny interface for the notebook project and took a walk through the transit diagrams I saved last week. Nothing needed your attention until you asked.', status: 'complete', metadata: {}, createdAt: iso(29.8 * 60 * 1000) },
        { id: 'h3', role: 'user', kind: 'prompt', content: 'Look for hotels in Tokyo for March 12–14. Quiet, walkable, under $300 a night.', status: '', metadata: {}, createdAt: iso(6 * 60 * 1000) },
        { id: 'h4', role: 'assistant', kind: 'message', content: 'On it. I’ve started a task chat for this so you can follow the workers and come back to it later.', status: 'complete', metadata: {}, createdAt: iso(5.8 * 60 * 1000) },
      ],
    };

    let selectedThreadId = null;
    let previewShellState = shellState;

    const sample = {
      platform: 'darwin',
      version: '2.10.29',
      gatewayOrigin: 'http://127.0.0.1:8000',
      connection: 'live',
      connectionDetail: '',
      busy: false,
      localBusy: false,
      turnRunning: false,
      activePrompt: '',
      desktop: { delivering: false, label: '', step: 0, total: 0 },
      permissions: {
        desktopReady: true,
        accessibility: true,
        screenRecording: true,
        microphone: 'authorized',
        speech: 'authorized',
        microphoneReady: true,
        speechReady: true,
        allReady: true,
        remembered: { accessibility: true, screenRecording: true, microphone: true, speech: true },
        needsReset: { accessibility: false, screenRecording: false, microphone: false, speech: false },
      },
      settings: { notifications: true, launchAtLogin: false, reduceMotion: false, autonomyMode: 'auto-safe' },
      grants: [],
      approvalCards: [],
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
        turnRunning: false,
      },
      goals: [
        { id: 'g1', title: 'Draft the project brief', detail: 'Put the real decisions on one page.', status: 'active' },
        { id: 'g2', title: 'Clean out old notes', detail: 'Keep what still matters.', status: 'done' },
      ],
      workers: [
        { id: 'task-w1', sessionId: 'ws-1', agent: 'researcher', task: 'Search boutique hotels in Tokyo for 12–14 March', status: 'running', response: '' },
        { id: 'task-w2', sessionId: 'ws-2', agent: 'scout', task: 'Cross-check neighborhood noise levels and walk times to stations', status: 'complete', response: 'Yanaka and Kiyosumi-Shirakawa are the quietest picks within budget.' },
        { id: 'task-w3', sessionId: 'ws-3', agent: 'researcher', task: 'Compare TAP and United options for April 8–16', status: 'waiting_approval', response: 'TAP is €180 cheaper with one stop.' },
      ],
      events: [
        { id: 'e1', source: 'desktop', kind: 'desktop.finish', status: 'pressed', created_at: iso(40000), payload: { outcome: 'pressed' } },
        { id: 'e2', source: 'resident', kind: 'approval.resolve', status: 'approved', created_at: iso(120000), payload: { outcome: 'approved' } },
        { id: 'e3', source: 'screen', kind: 'frontmost', status: 'queued', created_at: iso(240000), payload: { app: 'Preview' } },
        { id: 'e4', source: 'resident', kind: 'turn.complete', status: 'done', created_at: iso(360000) },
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
          { id: 'p1', title: 'Notebook of quiet interfaces', status: 'active', interest: 'generative typography', observation: 'Trying a layout where Maki answers only on the glass.', engagement_count: 5, updated_at: iso(3600000) },
          { id: 'p2', title: 'Tiny chess boards', status: 'active', interest: 'small mechanical objects', observation: 'The knight is still the hardest piece to draw well.', engagement_count: 2, updated_at: iso(10800000) },
        ],
        recent: [
          { id: 'a1', status: 'completed', observation: 'Tested a pen-only response on the glass; text stays readable over both bright and dark windows.', started_at: iso(7200000), finished_at: iso(7000000) },
        ],
      },
      initiative: { pending: [] },
      memories: [
        { key: 'prefers direct answers', value: 'Prefers direct answers and no corporate fluff.', category: 'preference', pinned: true, updated_at: iso(86400000) },
        { key: 'uses macOS', value: 'Works on macOS with a Paint-shaped hole in his heart.', category: 'fact', pinned: false, updated_at: iso(172800000) },
      ],
      mcpServers: [
        { id: 'context7', display_name: 'Context7', transport: 'streamable_http', endpoint: 'https://mcp.context7.com/mcp', state: 'connected', tool_count: 2 },
        { id: 'linear', display_name: 'Linear', transport: 'streamable_http', endpoint: 'https://mcp.linear.app/mcp', state: 'auth_required', tool_count: 0 },
      ],
      mcpCatalog: [
        { id: 'deepwiki', displayName: 'DeepWiki', description: 'Search and read public repository documentation', setup: { type: 'none' } },
        { id: 'notion', displayName: 'Notion', description: 'Pages, databases, and workspace search', setup: { type: 'oauth' } },
      ],
      providers: [
        { name: 'opencode-go', kind: 'builtin', selected: true },
        { name: 'anthropic', kind: 'builtin', selected: false },
        { name: 'openai', kind: 'builtin', selected: false },
        { name: 'openrouter', kind: 'builtin', selected: false },
      ],
      models: [
        { id: 'deepseek-v4.1-flash', name: 'DeepSeek v4.1 Flash' },
        { id: 'claude-sonnet-4-6', name: 'Claude Sonnet 4.6' },
        { id: 'gpt-5.4', name: 'GPT-5.4' },
      ],
      modelsProvider: 'opencode-go',
      modelsError: '',
      questions: [],
      notice: null,
      threads: threads.map((t) => ({ ...t })),
      folders: folders.map((f) => ({ ...f })),
      residentThread: { ...residentThread },
      selectedThreadId: null,
      homeThread: { ...homeThread, messages: homeThread.messages.map((m) => ({ ...m })) },
      openThread: null,
      activeTask: { ...threads[0] },
      threadUnread: 2,
      threadActive: 2,
    };

    function publish() {
      const active = sample.threads.find((t) => ['working', 'waiting'].includes(t.status)) || null;
      sample.activeTask = active ? { ...active } : null;
      sample.threadUnread = sample.threads.filter((t) => t.unread).length;
      sample.threadActive = sample.threads.filter((t) => ['working', 'waiting'].includes(t.status)).length;
      sample.residentThread = { ...residentThread };
      sample.selectedThreadId = selectedThreadId;
      if (selectedThreadId && messagesByThread[selectedThreadId]) {
        sample.openThread = { ...messagesByThread[selectedThreadId] };
      } else {
        sample.openThread = null;
      }
      for (const callback of stateListeners) callback(sample);
    }

    const preview = {
      platform: 'darwin',
      initialShell: () => shellState,
      invoke: async (channel, payload) => {
        const p = payload || {};
        if (channel === 'maki:hello') {
          const nw = Number.isFinite(previewNotch[0]) ? previewNotch[0] : 264;
          const nh = Number.isFinite(previewNotch[1]) ? previewNotch[1] : 32;
          if (shellState === 'panel' && previewThread && messagesByThread[previewThread]) {
            selectedThreadId = previewThread;
            messagesByThread[selectedThreadId].unread = false;
            const row = threads.find((t) => t.id === selectedThreadId);
            if (row) row.unread = false;
            const sampleRow = sample.threads.find((t) => t.id === selectedThreadId);
            if (sampleRow) sampleRow.unread = false;
          }
          publish();
          return {
            shell: {
              state: shellState,
              platform: 'darwin',
              metrics: {
                hasNotch: true,
                hardwareNotchWidth: 196,
                earWidth: 36,
                notchWidth: 268,
                notchHeight: 37,
                notchRadius: 13,
                notchTopGap: 0,
                surfaceTop: 0,
                panelWidth: 780,
                glanceWidth: 460,
              },
            },
            snapshot: sample,
            pointer: { x: 420, y: 320 },
          };
        }
        if (channel === 'maki:resize') return { ok: true };
        if (channel === 'maki:action') {
          if (p.type === 'open') {
            previewShellState = 'panel';
            shellListeners.forEach((callback) => callback({ state: 'panel', platform: 'darwin', metrics: { surfaceTop: (Number.isFinite(previewNotch[1]) ? previewNotch[1] : 32) + 4, panelWidth: 780, glanceWidth: 460 } }));
          } else if (p.type === 'collapse') {
            previewShellState = 'compact';
            shellListeners.forEach((callback) => callback({ state: 'compact', platform: 'darwin' }));
          } else if (p.type === 'focus') {
            // Real shell focuses the presence window without changing state.
          } else if (p.type === 'thread-open') {
            selectedThreadId = p.threadId || null;
            if (messagesByThread[selectedThreadId]) messagesByThread[selectedThreadId].unread = false;
            const row = sample.threads.find((t) => t.id === selectedThreadId);
            if (row) row.unread = false;
            publish();
          } else if (p.type === 'thread-home') {
            selectedThreadId = null;
            residentThread.unread = false;
            publish();
          } else if (p.type === 'thread-stop') {
            const id = String(p.threadId || selectedThreadId || '');
            const row = sample.threads.find((t) => t.id === id);
            if (row) {
              row.status = 'done';
              row.activeWorkers = 0;
            }
            if (messagesByThread[id]) {
              messagesByThread[id].status = 'done';
              messagesByThread[id].activeWorkers = 0;
            }
            publish();
          } else if (p.type === 'thread-steer') {
            const id = String(p.threadId || selectedThreadId || '');
            const target = messagesByThread[id];
            const text = String(p.text || '').trim();
            if (target && text) {
              target.messages.push({ id: `s-${Date.now()}`, role: 'user', kind: 'steering', content: text, status: '', metadata: { steering: true }, createdAt: new Date().toISOString() });
              target.updatedAt = new Date().toISOString();
              messagesByThread[id] = { ...target, messages: target.messages };
              publish();
            }
          } else if (p.type === 'thread-delete') {
            const ids = new Set(Array.isArray(p.threadIds) ? p.threadIds.map(String) : (p.threadId ? [String(p.threadId)] : []));
            sample.threads = sample.threads.filter((t) => !ids.has(t.id));
            for (const id of ids) delete messagesByThread[id];
            if (selectedThreadId && ids.has(selectedThreadId)) selectedThreadId = null;
            publish();
          } else if (p.type === 'thread-move') {
            const ids = new Set(Array.isArray(p.threadIds) ? p.threadIds.map(String) : (p.threadId ? [String(p.threadId)] : []));
            const folderId = p.folderId && sample.folders.some((f) => f.id === p.folderId) ? String(p.folderId) : '';
            for (const row of sample.threads) {
              if (ids.has(row.id)) row.folderId = folderId;
            }
            for (const id of ids) {
              if (messagesByThread[id]) messagesByThread[id].folderId = folderId;
            }
            publish();
          } else if (p.type === 'folder-create') {
            const name = String(p.name || '').trim() || 'New folder';
            const folder = { id: `folder-${Date.now()}`, name, position: sample.folders.length, createdAt: new Date().toISOString(), updatedAt: new Date().toISOString() };
            sample.folders.push(folder);
            const ids = new Set(Array.isArray(p.threadIds) ? p.threadIds.map(String) : (p.threadId ? [String(p.threadId)] : []));
            for (const row of sample.threads) {
              if (ids.has(row.id)) row.folderId = folder.id;
            }
            for (const id of ids) {
              if (messagesByThread[id]) messagesByThread[id].folderId = folder.id;
            }
            publish();
          } else if (p.type === 'folder-reorder') {
            const ids = Array.isArray(p.folderIds) ? p.folderIds.map(String) : [];
            const byId = new Map(sample.folders.map((f) => [f.id, f]));
            const ordered = [];
            for (const id of ids) if (byId.has(id)) ordered.push(byId.get(id));
            for (const f of sample.folders) if (!ordered.includes(f)) ordered.push(f);
            ordered.forEach((f, idx) => { f.position = idx; });
            sample.folders = ordered;
            publish();
          } else if (p.type === 'folder-rename') {
            const folder = sample.folders.find((f) => f.id === p.folderId);
            if (folder) folder.name = String(p.name || '').trim() || folder.name;
            publish();
          } else if (p.type === 'folder-delete') {
            const id = String(p.folderId || '');
            sample.folders = sample.folders.filter((f) => f.id !== id);
            for (const row of sample.threads) if (row.folderId === id) row.folderId = '';
            for (const row of Object.values(messagesByThread)) if (row.folderId === id) row.folderId = '';
            publish();
          } else if (p.type === 'prompt') {
            const text = String(p.text || '').trim();
            if (text) {
              const target = selectedThreadId && messagesByThread[selectedThreadId]
                ? messagesByThread[selectedThreadId]
                : homeThread;
              target.messages.push({ id: `u-${Date.now()}`, role: 'user', kind: 'prompt', content: text, status: '', metadata: {}, createdAt: new Date().toISOString() });
              if (target !== homeThread) target.updatedAt = new Date().toISOString();
              if (selectedThreadId && messagesByThread[selectedThreadId]) {
                messagesByThread[selectedThreadId] = { ...target, messages: target.messages };
              }
              if (previewShellState === 'glance') {
                sample.lastReply = { text: `On it — ${text}`, at: Date.now(), failed: false };
              }
              publish();
            }
          } else if (p.type === 'setting') {
            if (p.key in sample.settings) sample.settings[p.key] = Boolean(p.value);
            publish();
          } else if (p.type === 'autonomy-mode') {
            const next = String(p.mode || '');
            if (['ask', 'auto-safe', 'full'].includes(next)) {
              sample.settings.autonomyMode = next;
              sample.status.profile.autonomyMode = next;
              sample.status.executionMode = next === 'full' ? 'full' : next === 'auto-safe' ? 'workspace' : 'ask';
              publish();
            }
          } else if (p.type === 'recheck-permissions') {
            sample.notice = { id: `perm-${Date.now()}`, text: 'Permissions verified and remembered.', at: Date.now() };
            publish();
          } else if (p.type === 'grant-revoke') {
            sample.grants = sample.grants.filter((g) => g.id !== p.id);
            publish();
          } else if (p.type === 'model-set') {
            if (p.provider) sample.status.provider = String(p.provider);
            if (p.model) sample.status.model = String(p.model);
            publish();
          } else if (p.type === 'models-fetch') {
            if (p.provider) sample.modelsProvider = String(p.provider);
            publish();
          } else if (p.type === 'mcp-connect') {
            const srv = sample.mcpServers.find((s) => s.id === p.id);
            if (srv) srv.state = 'connected';
            publish();
          } else if (p.type === 'mcp-disconnect') {
            const srv = sample.mcpServers.find((s) => s.id === p.id);
            if (srv) srv.state = 'disconnected';
            publish();
          } else if (p.type === 'mcp-remove') {
            sample.mcpServers = sample.mcpServers.filter((s) => s.id !== p.id);
            publish();
          } else if (p.type === 'goal-status') {
            const goal = sample.goals.find((g) => g.id === p.id);
            if (goal) goal.status = p.status;
            publish();
          } else if (p.type === 'goal-create') {
            sample.goals.unshift({ id: `g-${Date.now()}`, title: String(p.title || 'Goal'), detail: '', status: 'active' });
            publish();
          } else if (p.type === 'profile-paused') {
            sample.status.profile.paused = Boolean(p.paused);
            publish();
          }
          return { ok: true };
        }
        return null;
      },
      send: () => {},
      onState: (callback) => { stateListeners.push(callback); return () => {}; },
      onShell: (callback) => { shellListeners.push(callback); return () => {}; },
      onPointer: () => () => {},
    };
    return preview;
  }

  boot();
})();
