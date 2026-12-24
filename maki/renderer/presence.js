'use strict';

(() => {
  const previewShell = new URLSearchParams(location.search).get('shell') || 'compact';
  const bridge = window.maki || createPreviewBridge(previewShell);

  const $ = (id) => document.getElementById(id);
  const dom = {
    notchShell: $('notchShell'),
    eyeCanvas: $('eyeCanvas'),
    glanceSlip: $('glanceSlip'),
    glanceMain: $('glanceMain'),
    glanceLine: $('glanceLine'),
    glanceSub: $('glanceSub'),
    glanceStop: $('glanceStop'),
    glanceOpen: $('glanceOpen'),
    panel: $('panel'),
    wordmark: $('wordmark'),
    liveState: $('liveState'),
    liveLabel: $('liveLabel'),
    collapseButton: $('collapseButton'),
    rail: $('rail'),
    noticeStrip: $('noticeStrip'),
    noticeText: $('noticeText'),
    pageHost: $('pageHost'),
    pageScroll: $('pageScroll'),
    composerForm: $('composerForm'),
    composerInput: $('composerInput'),
    sendButton: $('sendButton'),
    stopButton: $('stopButton'),
    composerHint: $('composerHint'),
    composerBusy: $('composerBusy'),
    toastSlip: $('toastSlip'),
  };

  const ui = {
    shell: 'compact',
    page: 'now',
    snapshot: null,
    pointer: { x: 0, y: 0 },
    noticeTimer: null,
    noticeShownId: null,
    shellInfo: null,
    hover: false,
    reduceMotion: false,
    sendingLocal: false,
    lastPageSignature: '',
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
    if (snapshot.lastReply && Date.now() - (snapshot.lastReply.at || 0) < 2200) return 'happy';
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
    blink: 0,
    blinking: false,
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
    const dpr = Math.min(3, window.devicePixelRatio || 1);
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
    const delay = 2700 + Math.random() * 4600;
    eyeState.nextBlinkTimer = setTimeout(() => {
      if (ui.reduceMotion || document.hidden) {
        scheduleBlink();
        return;
      }
      eyeState.blinking = true;
      eyeState.blinkStart = performance.now();
      eyeState.activeUntil = performance.now() + 420;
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
      const phase = Math.max(0, 1 - Math.abs(elapsed - 90) / 90);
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
    const centerY = rect.top + rect.height / 2;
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
    eyeState.activeUntil = performance.now() + 420;
    requestEyeFrame();
  }

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  // ─── Shell & glance ───────────────────────────────────────────────────

  function applyShell(shell) {
    if (!shell) return;
    ui.shell = shell.state || shell;
    ui.shellInfo = shell;
    document.body.dataset.shell = ui.shell;
    const isPanel = ui.shell === 'panel';
    const isGlance = ui.shell === 'glance';
    dom.panel.hidden = !isPanel;
    dom.glanceSlip.hidden = !isGlance;
    dom.notchShell.setAttribute('aria-expanded', isPanel ? 'true' : 'false');
    if (shell.platform) {
      document.body.dataset.platform = shell.platform;
    }
    requestAnimationFrame(() => {
      resizeEyes();
    });
    renderAll();
    if (isPanel) {
      window.setTimeout(() => {
        if (ui.shell === 'panel') dom.composerInput.focus();
      }, 160);
    }
  }

  function pageSignature(page = ui.page) {
    const s = ui.snapshot;
    if (!s) return '';
    if (page === 'work') {
      return JSON.stringify({
        goals: s.goals,
        workers: s.workers,
        handoffs: s.status?.handoffs || s.handoffs,
        batches: s.batches,
        events: s.events,
        paused: s.status?.profile?.paused,
      });
    }
    if (page === 'world') {
      return JSON.stringify({
        self: s.selfModel || s.status?.self,
        life: s.life || s.status?.life,
        memories: s.memories,
        initiative: s.initiative || s.status?.initiative,
      });
    }
    if (page === 'settings') {
      return JSON.stringify({
        settings: s.settings,
        permissions: s.permissions,
        mcp: s.mcpServers,
        version: s.version,
        platform: s.platform,
        gateway: s.gatewayOrigin,
      });
    }
    return JSON.stringify({
      connection: s.connection,
      connectionDetail: s.connectionDetail,
      busy: s.busy,
      localBusy: s.localBusy,
      turnRunning: s.turnRunning,
      activePrompt: s.activePrompt,
      desktop: s.desktop,
      lastReply: s.lastReply,
      questions: s.questions,
      permissions: s.permissions,
      status: {
        profile: s.status?.profile,
        model: s.status?.model,
        provider: s.status?.provider,
        workers: s.workers,
      },
    });
  }

  function updateGlance() {
    const snapshot = ui.snapshot;
    if (!snapshot) return;
    let line = 'Maki';
    let sub = 'Click to open';
    if (snapshot.connection !== 'live') {
      line = 'Machina is offline';
      sub = shortText(snapshot.connectionDetail || 'The local gateway is not answering.', 72);
    } else if (snapshot.status?.profile?.paused) {
      line = 'Maki is paused';
      sub = 'Open to resume';
    } else if (isBusy(snapshot)) {
      line = snapshot.desktop?.delivering ? 'Driving the desktop' : 'Working';
      sub = shortText(
        snapshot.activePrompt || snapshot.desktop?.label || 'Open for details',
        72,
      );
    } else if (snapshot.lastReply?.text && Date.now() - (snapshot.lastReply.at || 0) < 6000) {
      line = shortText(snapshot.lastReply.text, 64);
      sub = 'Drawn on screen';
    }
    dom.glanceLine.textContent = line;
    dom.glanceSub.textContent = sub;
    dom.glanceStop.hidden = !isBusy(snapshot);
  }

  function setPage(page) {
    if (!['now', 'work', 'world', 'settings'].includes(page)) return;
    ui.page = page;
    for (const tab of dom.rail.querySelectorAll('.rail-tab')) {
      tab.classList.toggle('is-active', tab.dataset.page === page);
      tab.setAttribute('aria-current', tab.dataset.page === page ? 'page' : 'false');
    }
    renderPage(true);
    dom.pageScroll.scrollTop = 0;
    if (page !== 'now') invokeAction('refresh');
  }

  function renderAll() {
    updateGlance();
    updateChrome();
    renderPage();
  }

  function updateChrome() {
    const snapshot = ui.snapshot;
    if (!snapshot) return;
    const connection = snapshot.connection || 'offline';
    const live = connection === 'live';
    document.body.dataset.connection = live ? 'live' : 'offline';
    document.body.dataset.mood = moodFor(snapshot);
    document.body.dataset.reducedMotion = ui.reduceMotion ? 'true' : 'false';
    dom.liveState.hidden = live;
    dom.liveLabel.textContent = connection === 'connecting' ? 'Connecting' : 'Offline';
    const busy = isBusy(snapshot);
    dom.stopButton.hidden = !busy;
    dom.sendButton.hidden = busy;
    dom.composerBusy.hidden = !busy;
    if (busy) {
      dom.composerBusy.textContent = snapshot.desktop?.delivering ? 'Driving the desktop' : 'Working';
      dom.composerHint.textContent = 'Esc stops';
      dom.composerInput.placeholder = 'Add a note, or say stop…';
    } else {
      dom.composerBusy.textContent = '';
      dom.composerHint.textContent = 'Enter to send';
      dom.composerInput.placeholder = 'Ask Maki…';
    }
    dom.composerInput.disabled = false;
    if (snapshot.notice && snapshot.notice.id && snapshot.notice.id !== ui.noticeShownId) {
      showNotice(snapshot.notice.text);
      ui.noticeShownId = snapshot.notice.id;
    }
    updateEyeGaze();
  }

  function showNotice(text) {
    if (!text) return;
    dom.noticeText.textContent = text;
    dom.noticeStrip.hidden = false;
    dom.toastSlip.textContent = text;
    dom.toastSlip.hidden = false;
    clearTimeout(ui.noticeTimer);
    ui.noticeTimer = setTimeout(() => {
      dom.noticeStrip.hidden = true;
      dom.toastSlip.hidden = true;
    }, 6000);
  }

  // ─── Page rendering ───────────────────────────────────────────────────

  function renderPage(force = true) {
    const snapshot = ui.snapshot;
    if (!snapshot) return;
    const signature = pageSignature(ui.page);
    if (!force && signature === ui.lastPageSignature) return;
    ui.lastPageSignature = signature;
    const host = dom.pageHost;
    host.replaceChildren();
    let content;
    switch (ui.page) {
      case 'work': content = renderWork(snapshot); break;
      case 'world': content = renderWorld(snapshot); break;
      case 'settings': content = renderSettings(snapshot); break;
      default: content = renderNow(snapshot); break;
    }
    host.append(content);
  }

  function renderQuestion(question) {
    const options = arrays(question.options);
    const slip = h('div', { class: 'question-slip' },
      h('p', { class: 'question-label' }, 'Maki asks'),
      h('p', { class: 'question-text' }, question.question || ''),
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

  function platformPrompts() {
    return [
      { label: 'Draw a chessboard on screen', prompt: 'Draw a realistic chessboard on the screen using your sketch tool.' },
      { label: 'Draw a tic-tac-toe board', prompt: 'Draw a tic-tac-toe board on the screen using your sketch tool.' },
      { label: 'Write a line on screen', prompt: 'Write “I am, unfortunately, awake.” on the screen using your sketch tool.' },
    ];
  }

  function renderNow(snapshot) {
    const wrap = document.createDocumentFragment();
    const live = snapshot.connection === 'live';
    const paused = snapshot.status?.profile?.paused === true;
    const busy = isBusy(snapshot);
    const questions = arrays(snapshot.questions);
    const workers = arrays(snapshot.workers).filter((worker) =>
      ['running', 'queued', 'pending', 'waiting_approval'].includes(String(worker.status || '').toLowerCase()));
    const desktop = snapshot.desktop || {};

    let title;
    let detail;
    let actions = [];
    if (!live) {
      title = 'Machina is offline';
      detail = snapshot.connectionDetail || 'Maki can’t reach the local gateway on port 8000.';
      actions = [h('button', { class: 'text-button', type: 'button', onclick: () => invokeAction('retry') }, 'Try again')];
    } else if (paused) {
      title = 'Maki is paused';
      detail = 'Tasks wait until you resume.';
      actions = [h('button', { class: 'text-button', type: 'button', onclick: () => invokeAction('profile-paused', { paused: false }) }, 'Resume')];
    } else if (busy) {
      title = 'Working';
      if (snapshot.activePrompt) detail = shortText(snapshot.activePrompt, 140);
      else if (desktop.delivering) {
        detail = `Driving ${shortText(desktop.label || 'the desktop', 70)}${desktop.total ? ` · step ${Math.max(1, desktop.step || 0)} of ${desktop.total}` : ''}`;
      } else detail = 'Maki is in the middle of something.';
      actions = [h('button', { class: 'text-button danger', type: 'button', onclick: () => invokeAction('stop') }, 'Stop')];
    } else {
      title = 'Nothing running';
      detail = 'Ask below, or hover the notch and press Open.';
    }
    wrap.append(statusBlock(title, detail ? [detail] : [], actions));

    for (const question of questions) {
      if (live) wrap.append(renderQuestion(question));
    }

    if (busy && live) {
      const rows = [];
      if (desktop.delivering) {
        rows.push(ledgerRow({
          title: `Driving ${shortText(desktop.label || 'the desktop', 60)}`,
          note: desktop.total ? `Step ${Math.max(1, desktop.step || 0)} of ${desktop.total}` : 'In progress',
          meta: 'running',
          metaClass: 'working',
        }));
      }
      for (const worker of workers.slice(0, 4)) {
        rows.push(ledgerRow({
          title: shortText(worker.task || worker.agent || 'Worker', 120),
          note: worker.agent ? `Agent: ${worker.agent}` : '',
          meta: String(worker.status || 'running').replace(/_/g, ' '),
          metaClass: 'working',
        }));
      }
      if (rows.length) wrap.append(section('In motion', { children: rows }));
    }

    const links = platformPrompts().map(({ label, prompt }) => h('button', {
      class: 'prompt-link',
      type: 'button',
      onclick: () => invokeAction('prompt', { text: prompt }),
    }, label));
    wrap.append(section('Try', { children: [h('div', { class: 'prompt-list' }, ...links)] }));

    const last = snapshot.lastReply;
    if (last && last.text) {
      wrap.append(section('Last on screen', {
        tools: h('div', { class: 'section-tools' },
          textButton('Redraw', 'redraw-last'),
          textButton('Clear', 'clear-ink'),
        ),
        children: [
          ledgerRow({
            title: shortText(last.text, 180),
            meta: relativeLabel(last.at ? new Date(last.at).toISOString() : ''),
          }),
        ],
      }));
    }

    return h('div', {}, wrap);
  }

  function renderWork(snapshot) {
    const wrap = document.createDocumentFragment();
    const paused = snapshot.status?.profile?.paused === true;
    const goals = arrays(snapshot.goals);
    const activeGoals = goals.filter((goal) => ['active', 'paused', 'pending'].includes(String(goal.status || '').toLowerCase()));
    const finishedGoals = goals.filter((goal) => ['done', 'cancelled'].includes(String(goal.status || '').toLowerCase()));
    const workers = arrays(snapshot.workers);
    const activeWorkers = workers.filter((worker) => ['running', 'queued', 'pending', 'waiting_approval'].includes(String(worker.status || '').toLowerCase()));
    const finishedWorkers = workers.filter((worker) => !activeWorkers.includes(worker)).slice(0, 5);
    const handoffs = arrays(snapshot.status?.handoffs || snapshot.handoffs);
    const events = arrays(snapshot.events).filter((event) => !(event.source === 'overlay' && event.kind === 'sketch'));
    const batches = arrays(snapshot.batches);

    const active = activeWorkers.length || activeGoals.length;
    const summary = active
      ? `${activeWorkers.length} worker${activeWorkers.length === 1 ? '' : 's'}, ${activeGoals.length} open task${activeGoals.length === 1 ? '' : 's'}`
      : 'Tasks Maki is tracking show up here.';
    wrap.append(statusBlock(
      paused ? 'Heartbeat paused' : (active ? 'Work in progress' : 'No active work'),
      [summary],
      [h('button', {
        class: 'text-button',
        type: 'button',
        onclick: () => invokeAction('profile-paused', { paused: !paused }),
      }, paused ? 'Resume heartbeat' : 'Pause heartbeat')],
    ));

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
      const title = goalFormInput.value.trim();
      if (!title) return;
      invokeAction('goal-create', { title });
      goalFormInput.value = '';
    });

    const goalRows = [];
    for (const goal of activeGoals.concat(finishedGoals)) {
      const status = String(goal.status || '').toLowerCase();
      const actions = [];
      if (['active', 'paused', 'pending'].includes(status)) {
        actions.push(textButton('Done', 'goal-status', { id: goal.id, status: 'done' }));
        actions.push(textButton('Drop', 'goal-status', { id: goal.id, status: 'cancelled' }, 'danger'));
      } else {
        actions.push(textButton('Reopen', 'goal-status', { id: goal.id, status: 'active' }));
      }
      goalRows.push(ledgerRow({
        title: goal.title || 'Untitled task',
        note: goal.detail || '',
        meta: status.replace(/_/g, ' '),
        metaClass: ['active', 'running'].includes(status) ? 'working' : '',
        actions,
      }));
    }
    wrap.append(section('Tasks', {
      meta: activeGoals.length ? `${activeGoals.length} open` : 'none',
      children: [goalForm, ...(goalRows.length ? goalRows : [emptyCopy('No tasks yet.')])],
    }));

    if (activeWorkers.length || finishedWorkers.length) {
      const rows = [];
      for (const worker of activeWorkers.concat(finishedWorkers)) {
        const status = String(worker.status || '').replace(/_/g, ' ');
        rows.push(ledgerRow({
          title: shortText(worker.task || worker.agent || 'Worker', 130),
          note: worker.response ? shortText(worker.response, 200) : (worker.agent ? `Agent: ${worker.agent}` : ''),
          meta: status,
          metaClass: ['running', 'queued', 'pending'].includes(String(worker.status || '').toLowerCase()) ? 'working' : '',
        }));
      }
      wrap.append(section('Workers', { meta: `${activeWorkers.length} active`, children: rows }));
    }

    if (handoffs.length) {
      wrap.append(section('Handoffs', {
        children: handoffs.map((handoff) => ledgerRow({
          title: shortText(handoff.title || handoff.goal || 'Project handoff', 100),
          note: shortText(handoff.summary || handoff.goal || '', 200),
          meta: String(handoff.status || '').replace(/_/g, ' '),
          metaClass: handoff.status === 'active' ? 'working' : '',
        })),
      }));
    }

    if (batches.length) {
      wrap.append(section('Batches', {
        children: batches.slice(0, 5).map((batch) => ledgerRow({
          title: batch.goal || batch.id || 'Batch',
          note: `${batch.done ?? 0} of ${batch.total ?? 0} done`,
          meta: batch.status || '',
          metaClass: batch.status === 'running' ? 'working' : '',
        })),
      }));
    }

    if (events.length) {
      const rows = events.slice(0, 14).map((event) => h('div', { class: 'event-row' },
        h('span', { class: 'event-time' }, timeLabel(event.created_at || event.createdAt)),
        h('span', { class: 'event-text' }, eventText(event)),
        h('span', { class: 'event-kind' }, event.kind || event.source || 'event'),
      ));
      wrap.append(section('Activity', { meta: `${events.length} recent`, children: rows }));
    }

    return h('div', {}, wrap);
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

  function renderWorld(snapshot) {
    const wrap = document.createDocumentFragment();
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

    const heroTitle = identity.name || snapshot.status?.profile?.name || 'Maki';
    const values = arrays(identity.values);
    wrap.append(statusBlock(heroTitle, [
      `${identity.role || 'persistent digital companion'}${values.length ? ` · ${values.join(', ')}` : ''}`,
      reflection.lastSummary ? shortText(reflection.lastSummary, 320) : '',
    ]));

    const traitRows = Object.entries(traits)
      .filter(([, value]) => typeof value === 'number')
      .sort((a, b) => b[1] - a[1])
      .map(([name, value]) => h('div', { class: 'trait-row' },
        h('span', { class: 'trait-name' }, name.replace(/_/g, ' ')),
        h('span', { class: 'trait-track' }, h('span', { class: 'trait-fill', style: { width: `${clamp(value, 0, 1) * 100}%` } })),
        h('span', { class: 'trait-value' }, value.toFixed(2)),
      ));
    if (traitRows.length) wrap.append(section('Traits', { children: traitRows }));

    const interestRows = interests.length
      ? interests.slice(0, 6).map((interest) => ledgerRow({
        title: interest.topic || 'Interest',
        note: interest.evidenceCount ? `${interest.evidenceCount} experience${interest.evidenceCount === 1 ? '' : 's'}` : '',
        meta: typeof interest.strength === 'number' ? interest.strength.toFixed(2) : '',
      }))
      : [emptyCopy('Nothing recorded yet.')];
    wrap.append(section('Interests', { children: interestRows }));

    if (opinions.length) {
      wrap.append(section('Opinions', {
        children: opinions.slice(0, 5).map((opinion) => ledgerRow({
          title: opinion.topic || 'Opinion',
          note: opinion.stance || '',
          meta: typeof opinion.confidence === 'number' ? opinion.confidence.toFixed(2) : '',
        })),
      }));
    }

    const lifeToggle = toggleSwitch(Boolean(life.enabled), (value) => invokeAction('life-toggle', { enabled: value }), 'Independent activity');
    const projectRows = projects.map((project) => ledgerRow({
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
        ...(recent.length ? recent.slice(0, 4).map((activity) => ledgerRow({
          title: shortText(activity.observation || activity.reflection || activity.error || 'A personal cycle', 160),
          note: activity.artifact ? `Artifact: ${shortText(activity.artifact, 60)}` : '',
          meta: [activity.status || '', relativeLabel(activity.finished_at || activity.started_at)].filter(Boolean).join(' · '),
        })) : []),
      ],
    }));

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
      ? memories.slice(0, 14).map((memory) => ledgerRow({
        title: memory.value || memory.key || '',
        note: memory.key ? memory.key : '',
        meta: [memory.category || '', memory.pinned ? 'pinned' : ''].filter(Boolean).join(' · '),
        actions: [textButton('Forget', 'memory-forget', { key: memory.key }, 'danger')],
      }))
      : [emptyCopy('Nothing kept yet.')];
    wrap.append(section('Memory', { meta: `${memories.length} kept`, children: [memoryForm, ...memoryRows] }));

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

    return h('div', {}, wrap);
  }

  function renderSettings(snapshot) {
    const wrap = document.createDocumentFragment();
    const settings = snapshot.settings || {};
    const permissions = snapshot.permissions || {};
    const servers = arrays(snapshot.mcpServers);
    const platform = snapshot.platform || 'darwin';

    wrap.append(statusBlock('Settings', [
      'Maki has full local access. Say stop or press Esc to cancel anything.',
    ]));

    wrap.append(section('Access', {
      children: [
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Full access'),
            h('p', { class: 'setting-note' }, 'Approvals are accepted automatically. Stop or a direct correction ends the current action.'),
          ),
          h('span', { class: 'tag' }, 'On'),
        ),
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Desktop input'),
            h('p', { class: 'setting-note' }, `${formatPlatform(platform)} · ${permissions.desktopReady ? 'ready to click and type' : 'needs system permission'}`),
          ),
          textButton('Open settings', 'open-permissions'),
        ),
      ],
    }));

    wrap.append(section('Presence', {
      children: [
        h('div', { class: 'setting-row' },
          h('div', { class: 'setting-text' },
            h('p', { class: 'setting-title' }, 'Notifications'),
            h('p', { class: 'setting-note' }, 'A system note when Maki finishes or needs an answer while you are elsewhere.'),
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
            h('p', { class: 'setting-title' }, 'Clear the glass'),
            h('p', { class: 'setting-note' }, 'Remove everything Maki has drawn on screen.'),
          ),
          textButton('Clear', 'clear-ink'),
        ),
      ],
    }));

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

    wrap.append(section('Machine', {
      children: [
        facts([
          ['Gateway', snapshot.gatewayOrigin || 'http://127.0.0.1:8000'],
          ['Version', snapshot.version ? `v${snapshot.version}` : 'unknown'],
          ['Platform', formatPlatform(platform)],
          ['Model', snapshot.status?.model || 'unknown'],
          ['Shortcut', platform === 'darwin' ? '⌃⇧Space' : 'Ctrl+Shift+Space'],
          ['Access', 'Administrator'],
        ]),
      ],
    }));

    return h('div', {}, wrap);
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
      return;
    }
    if (text === '/stop') {
      invokeAction('stop');
      return;
    }
    invokeAction('prompt', { text });
  }

  function handleActionClick(event) {
    const pageTab = event.target.closest('[data-page]');
    if (pageTab) {
      setPage(pageTab.dataset.page);
    }
  }

  function bindEvents() {
    dom.notchShell.addEventListener('mouseenter', () => bridge.send('maki:notch-hover', true));
    dom.notchShell.addEventListener('mouseleave', () => bridge.send('maki:notch-hover', false));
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
    dom.glanceMain.addEventListener('click', () => invokeAction('open'));
    dom.glanceOpen.addEventListener('click', () => invokeAction('open'));
    dom.glanceStop.addEventListener('click', (event) => {
      event.stopPropagation();
      invokeAction('stop');
    });
    dom.glanceSlip.addEventListener('mouseenter', () => bridge.send('maki:notch-hover', true));
    dom.glanceSlip.addEventListener('mouseleave', () => bridge.send('maki:notch-hover', false));
    dom.wordmark.addEventListener('click', () => setPage('now'));
    dom.collapseButton.addEventListener('click', collapse);
    dom.rail.addEventListener('click', handleActionClick);
    dom.composerForm.addEventListener('submit', (event) => {
      event.preventDefault();
      sendComposer();
    });
    dom.stopButton.addEventListener('click', () => invokeAction('stop'));
    dom.composerInput.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        if (dom.composerInput.value) {
          dom.composerInput.value = '';
        } else if (isBusy(ui.snapshot)) {
          invokeAction('stop');
        } else {
          collapse();
        }
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && ui.shell === 'panel' && event.target !== dom.composerInput) {
        event.preventDefault();
        if (isBusy(ui.snapshot)) invokeAction('stop');
        else collapse();
      }
    });
    window.addEventListener('resize', resizeEyes);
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
    updateGlance();
    updateChrome();
    if (ui.shell !== 'panel') return;
    const active = document.activeElement;
    const editingInline = active && active.classList && active.classList.contains('inline-input');
    if (!editingInline) renderPage(false);
  }

  async function boot() {
    setupEyes();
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
  }

  // ─── Preview bridge for design review and screenshots ─────────────────

  function createPreviewBridge(initialShell) {
    const stateListeners = [];
    const shellListeners = [];
    const pointerListeners = [];
    const now = Date.now();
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
      lastReply: { text: 'Board is on your screen.', at: now - 50000 },
      settingsNotice: null,
      status: {
        profile: { name: 'Maki', role: 'persistent digital companion', autonomyMode: 'auto-safe', paused: false, createdAt: '2026-12-22T01:26:57.691257Z' },
        sessionId: 'demo',
        model: 'deepseek-v4.1-flash',
        provider: 'opencode-go',
        executionMode: 'workspace',
        pendingApprovals: 0,
        workers: [
          { id: 'w1', agent: 'researcher', task: 'Compare two flight options and hold the cheaper one in a draft.', status: 'running' },
          { id: 'w2', agent: 'builder', task: 'Sketch a clean landing page for the side project.', status: 'complete', response: 'Three sections laid out and checked.' },
        ],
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
          return { shell: { state: initialShell, platform: 'darwin' }, snapshot: sample, pointer: { x: 420, y: 320 } };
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
