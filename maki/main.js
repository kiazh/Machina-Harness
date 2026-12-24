'use strict';

const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { spawn } = require('node:child_process');
const {
  app,
  BrowserWindow,
  Menu,
  Notification,
  Tray,
  desktopCapturer,
  globalShortcut,
  ipcMain,
  nativeImage,
  nativeTheme,
  screen,
  shell,
  systemPreferences,
} = require('electron');

const { createGateway, homeDirectory } = require('./lib/gateway');
const { createDesktopExecutor, createNativeBridge } = require('./lib/desktop');
const { normalizeSketchSteps } = require('./lib/sketch');
const { createVoiceManager, VOICE_ACCELERATOR } = require('./lib/voice');

const APP_NAME = 'Maki';
const SHORTCUT = 'CommandOrControl+Shift+Space';
const POLL_STATUS_MS = 1400;
const POLL_EVENTS_MS = 850;
const HOT_STATUS_MS = 1400;
const HOT_EVENTS_MS = 850;
const PANEL_STATUS_MS = 3200;
const PANEL_EVENTS_MS = 2800;
const IDLE_STATUS_MS = 6000;
const IDLE_EVENTS_MS = 7000;
const HOT_GRACE_MS = 25000;
const POLL_POINTER_MS = 50;
const ALLOWED_KEYS = new Set(['prompt', 'stop', 'open', 'collapse', 'retry', 'refresh']);

app.setName(APP_NAME);
if (process.platform === 'win32') app.setAppUserModelId('com.machina.maki');
if (process.platform === 'darwin') app.dock?.hide();

let mainWindow = null;
let tray = null;
let gateway = null;
let nativeBridge = null;
let desktopExecutor = null;
let voiceManager = null;
let voiceShortcutRegistered = false;
let settings = { notifications: true, launchAtLogin: false, reduceMotion: false };
let settingsPath = '';
let shortcutRegistered = false;

const roleByWebContents = new Map();
const overlayWindows = new Map();
const overlayReady = new Map();
const pendingAcks = new Map();
let ackCounter = 1;
let activeOverlayDisplayId = null;
let ackNoticeTimer = null;
let shellState = 'compact';
let shellDisplay = null;
let hoverTimer = null;
let collapseTimer = null;
let hoverInside = false;
let hoverCooldownUntil = 0;
let switchingWindow = false;
let lastPointer = { x: 0, y: 0 };
let pointerTimer = null;
let pollStatusTimer = null;
let pollEventsTimer = null;
let pollEpoch = 0;
let serviceRetryAt = 0;
let pollingStatus = false;
let pollingEvents = false;
let hotUntil = 0;
let presenceView = 'bar';
let notchInfo = {
  hasNotch: false,
  width: process.platform === 'win32' ? 148 : 264,
  height: process.platform === 'win32' ? 34 : 32,
  radius: process.platform === 'win32' ? 17 : 16,
  topGap: process.platform === 'win32' ? 7 : 0,
};

const state = {
  connection: 'connecting',
  connectionDetail: '',
  status: null,
  goals: [],
  events: [],
  memories: [],
  mcpServers: [],
  batches: [],
  lastReply: null,
  notice: null,
  localTurn: null,
  promptQueue: [],
  desktop: { delivering: false, label: '', step: 0, total: 0 },
  eventsSeeded: false,
  seenEvents: new Set(),
  sketchThisTurn: false,
  lastSketchAt: 0,
  followUp: {
    sessionId: null,
    seen: new Set(),
    seeded: false,
    polling: false,
    lastCheck: 0,
  },
  approving: new Set(),
  handledApprovals: new Set(),
  lastKnowledgeAt: 0,
  questionsDrawn: new Set(),
  lastQuestionAt: 0,
};

// ─── Small utilities ────────────────────────────────────────────────────

function log(...values) {
  const line = `[${new Date().toISOString()}] ${values.map((value) => (value instanceof Error ? value.message : String(value))).join(' ')}`;
  try {
    const directory = path.join(homeDirectory(process.env), 'logs');
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    fs.appendFileSync(path.join(directory, 'maki.log'), `${line}\n`, { mode: 0o600 });
  } catch {
    // logging must never break the UI
  }
}

function shortText(value, max = 120) {
  const text = String(value || '').replace(/\s+/g, ' ').trim();
  return text.length > max ? `${text.slice(0, Math.max(0, max - 1)).trimEnd()}…` : text;
}

function loadSettings() {
  settingsPath = path.join(homeDirectory(process.env), 'maki-ui.json');
  try {
    const parsed = JSON.parse(fs.readFileSync(settingsPath, 'utf8'));
    if (parsed && typeof parsed === 'object') {
      settings = {
        notifications: parsed.notifications !== false,
        launchAtLogin: parsed.launchAtLogin === true,
        reduceMotion: parsed.reduceMotion === true,
      };
    }
  } catch {
    // defaults
  }
}

function saveSettings() {
  try {
    fs.mkdirSync(path.dirname(settingsPath), { recursive: true, mode: 0o700 });
    const temporary = `${settingsPath}.${process.pid}.tmp`;
    fs.writeFileSync(temporary, `${JSON.stringify(settings, null, 2)}\n`, { mode: 0o600 });
    fs.renameSync(temporary, settingsPath);
  } catch (error) {
    log('settings write failed', error);
  }
}

function effectiveReduceMotion() {
  return Boolean(settings.reduceMotion || nativeTheme.shouldUseReducedMotion);
}

function primaryDisplay() {
  return screen.getPrimaryDisplay();
}

function loadNotchInfo() {
  if (process.platform !== 'darwin') return;
  try {
    const file = path.join(homeDirectory(process.env), 'maki-screen.json');
    const parsed = JSON.parse(fs.readFileSync(file, 'utf8'));
    const width = Number(parsed?.width);
    const height = Number(parsed?.height);
    if (!Number.isFinite(width) || !Number.isFinite(height)) return;
    if (width < 120 || width > 520 || height < 24 || height > 64) return;
    notchInfo = {
      hasNotch: Boolean(parsed.hasNotch),
      width: Math.round(width),
      height: Math.round(height),
      radius: Math.max(8, Math.min(20, Math.round(Number(parsed.radius) || (parsed.hasNotch ? height * 0.34 : 16)))),
      topGap: 0,
    };
  } catch {
    // first run: defaults, refreshed after the helper answers
  }
}

function saveNotchInfo() {
  if (process.platform !== 'darwin') return;
  try {
    const file = path.join(homeDirectory(process.env), 'maki-screen.json');
    fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 });
    fs.writeFileSync(file, `${JSON.stringify(notchInfo, null, 2)}\n`, { mode: 0o600 });
  } catch {
    // cache is optional
  }
}

async function refreshNotchMetrics() {
  if (process.platform !== 'darwin' || !nativeBridge) return;
  try {
    const result = await nativeBridge.run({ action: 'screen' }, { timeoutMs: 8000 });
    if (!result || result.outcome !== 'ok') return;
    const width = Number(result.notchWidth);
    const height = Number(result.notchHeight);
    if (!Number.isFinite(width) || !Number.isFinite(height)) return;
    const hasNotch = Boolean(result.hasNotch);
    const next = {
      hasNotch,
      width: Math.round(width),
      height: Math.round(height),
      radius: hasNotch ? Math.max(10, Math.min(16, Math.round(height * 0.34))) : 16,
      topGap: 0,
    };
    if (JSON.stringify(next) === JSON.stringify(notchInfo)) return;
    notchInfo = next;
    saveNotchInfo();
    if (mainWindow && !mainWindow.isDestroyed()) {
      applyShellBounds(shellState);
      sendShellState();
    }
  } catch (error) {
    log('notch metrics failed', error?.message || error);
  }
}

function shellMetrics() {
  const display = shellDisplay || primaryDisplay();
  const workHeight = display.workArea?.height || display.bounds.height;
  const isWin = process.platform === 'win32';
  const notchWidth = isWin ? 148 : Math.max(120, Math.round(notchInfo.width));
  const notchHeight = isWin ? 34 : Math.max(24, Math.round(notchInfo.height));
  const notchRadius = isWin ? 17 : Math.max(8, Math.round(notchInfo.radius));
  const notchTopGap = isWin ? 7 : 0;
  const compactWidth = isWin ? 160 : notchWidth;
  const compactHeight = isWin ? 48 : notchHeight;
  const surfaceTop = isWin ? 48 : notchHeight + 4;
  const barHeight = surfaceTop + 129;
  return {
    platform: process.platform,
    compactWidth,
    compactHeight,
    notchWidth,
    notchHeight,
    notchRadius,
    notchTopGap,
    surfaceTop,
    glanceWidth: 420,
    glanceHeight: barHeight,
    panelWidth: 420,
    panelHeight: Math.max(460, Math.min(680, workHeight - 26)),
    barHeight,
  };
}

function boundsForShell(kind) {
  const display = shellDisplay || primaryDisplay();
  const metrics = shellMetrics();
  let width = metrics.compactWidth;
  let height = metrics.compactHeight;
  if (kind === 'glance' || kind === 'panel') {
    width = metrics.panelWidth;
    height = metrics.barHeight;
  }
  const clampedWidth = Math.min(width, display.bounds.width);
  const x = Math.round(display.bounds.x + (display.bounds.width - clampedWidth) / 2);
  const y = process.platform === 'darwin' ? Math.round(display.bounds.y) : Math.round(display.bounds.y + 2);
  return { x, y, width: Math.round(clampedWidth), height: Math.round(height) };
}

function resizePresence(height) {
  if (!mainWindow || mainWindow.isDestroyed()) return false;
  if (shellState !== 'glance' && shellState !== 'panel') return false;
  const display = shellDisplay || primaryDisplay();
  const metrics = shellMetrics();
  const width = Math.min(metrics.panelWidth, display.bounds.width);
  const wanted = Math.round(Number(height) || metrics.barHeight);
  const clampedHeight = Math.max(metrics.barHeight, Math.min(metrics.panelHeight, wanted));
  const x = Math.round(display.bounds.x + (display.bounds.width - width) / 2);
  const y = process.platform === 'darwin' ? Math.round(display.bounds.y) : Math.round(display.bounds.y + 2);
  const current = mainWindow.getBounds();
  if (current.height !== clampedHeight || current.width !== width || current.x !== x || current.y !== y) {
    mainWindow.setBounds({ x, y, width, height: clampedHeight }, false);
  }
  return true;
}

function closeLegacyNotch() {
  if (process.platform !== 'darwin' || process.env.MAKI_KEEP_LEGACY === '1') return;
  try {
    const child = spawn('/usr/bin/pkill', ['-f', 'MachinaNotch.app/Contents/MacOS/MachinaNotch'], {
      stdio: 'ignore',
      detached: true,
    });
    child.unref();
  } catch {
    // not running or no permission
  }
}

// ─── Overlay windows ────────────────────────────────────────────────────

function overlayDisplayList() {
  return screen.getAllDisplays();
}

function createOverlayWindows() {
  for (const display of overlayDisplayList()) {
    const existing = overlayWindows.get(display.id);
    if (existing && existing.bounds.width === display.bounds.width && existing.bounds.height === display.bounds.height) {
      existing.window.setBounds(display.bounds);
      continue;
    }
    if (existing) {
      existing.window.removeAllListeners('closed');
      existing.window.close();
      overlayWindows.delete(display.id);
    }
    const bounds = display.bounds;
    const win = new BrowserWindow({
      x: bounds.x,
      y: bounds.y,
      width: bounds.width,
      height: bounds.height,
      transparent: true,
      frame: false,
      backgroundColor: '#00000000',
      hasShadow: false,
      resizable: false,
      movable: false,
      minimizable: false,
      maximizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      focusable: false,
      show: false,
      acceptFirstMouse: false,
      enableLargerThanScreen: true,
      webPreferences: {
        preload: path.join(__dirname, 'preload.js'),
        contextIsolation: true,
        nodeIntegration: false,
        backgroundThrottling: false,
      },
    });
    win.setIgnoreMouseEvents(true, { forward: true });
    try {
      win.setAlwaysOnTop(true, 'screen-saver');
    } catch {
      win.setAlwaysOnTop(true);
    }
    if (process.platform === 'darwin') {
      win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
    }
    roleByWebContents.set(win.webContents.id, { role: 'overlay', displayId: display.id });
    let resolveReady;
    const readyPromise = new Promise((resolve) => {
      resolveReady = resolve;
    });
    overlayReady.set(display.id, { promise: readyPromise, resolve: resolveReady, ready: false });
    win.once('ready-to-show', () => {
      // Stay hidden until Maki actually draws, moves its pointer, or clears.
      // Showing an empty full-screen transparent window costs GPU every frame.
    });
    win.on('closed', () => {
      overlayWindows.delete(display.id);
      overlayReady.delete(display.id);
    });
    win.webContents.on('render-process-gone', () => {
      const entry = overlayReady.get(display.id);
      if (entry) {
        entry.ready = false;
      }
    });
    win.loadFile(path.join(__dirname, 'renderer', 'overlay.html'));
    overlayWindows.set(display.id, { window: win, bounds, displayId: display.id });
  }
  // Remove overlays for detached displays.
  const currentIds = new Set(overlayDisplayList().map((display) => display.id));
  for (const [displayId, entry] of overlayWindows.entries()) {
    if (!currentIds.has(displayId)) {
      entry.window.close();
      overlayWindows.delete(displayId);
      overlayReady.delete(displayId);
    }
  }
}

function overlayEntryForPoint(x, y) {
  const point = { x: Number(x), y: Number(y) };
  for (const display of overlayDisplayList()) {
    const bounds = display.bounds;
    if (point.x >= bounds.x && point.x <= bounds.x + bounds.width && point.y >= bounds.y && point.y <= bounds.y + bounds.height) {
      return overlayWindows.get(display.id);
    }
  }
  return overlayWindows.get(primaryDisplay().id) || overlayWindows.values().next().value || null;
}

function primaryOverlayEntry() {
  return overlayWindows.get(primaryDisplay().id) || overlayWindows.values().next().value || null;
}

async function waitForOverlayReady(entry, timeoutMs = 4000) {
  if (!entry) return false;
  const ready = overlayReady.get(entry.displayId);
  if (ready?.ready) return true;
  if (!ready) return false;
  return Promise.race([
    ready.promise.then(() => true),
    new Promise((resolve) => setTimeout(() => resolve(false), timeoutMs)),
  ]);
}

function sendOverlayCommand(entry, command, { wait = false, timeoutMs = 4000 } = {}) {
  if (!entry || entry.window.isDestroyed()) return wait ? Promise.resolve(false) : undefined;
  // The full-screen transparent overlay stays hidden while there is nothing to
  // draw or point at, which keeps the GPU and compositor idle. Show it only
  // when a visible command arrives.
  if (!['settings', 'ping', 'cursor:hide', 'stop', 'clear'].includes(command.type) && !entry.window.isVisible()) {
    entry.window.showInactive();
  }
  const payload = { ...command };
  if (!wait) {
    entry.window.webContents.send('maki:overlay', payload);
    return undefined;
  }
  const ackId = `maki-${ackCounter++}`;
  payload.ackId = ackId;
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      pendingAcks.delete(ackId);
      resolve(false);
    }, timeoutMs);
    pendingAcks.set(ackId, {
      resolve: (value) => {
        clearTimeout(timer);
        resolve(value);
      },
    });
    entry.window.webContents.send('maki:overlay', payload);
  });
}

const overlay = {
  async moveCursor(globalX, globalY, { duration } = {}) {
    const entry = overlayEntryForPoint(globalX, globalY);
    if (!entry) return false;
    if (!(await waitForOverlayReady(entry))) return false;
    const oldId = activeOverlayDisplayId;
    if (oldId && oldId !== entry.displayId) {
      const oldEntry = overlayWindows.get(oldId);
      if (oldEntry) sendOverlayCommand(oldEntry, { type: 'cursor:hide', immediate: true });
    }
    activeOverlayDisplayId = entry.displayId;
    const bounds = entry.bounds;
    const localX = Number(globalX) - bounds.x;
    const localY = Number(globalY) - bounds.y;
    return sendOverlayCommand(entry, {
      type: 'cursor:move',
      x: localX,
      y: localY,
      duration,
    }, { wait: true, timeoutMs: 3000 });
  },
  clickRipple(globalX, globalY) {
    const entry = activeOverlayDisplayId
      ? overlayWindows.get(activeOverlayDisplayId)
      : overlayEntryForPoint(globalX, globalY);
    if (!entry) return;
    sendOverlayCommand(entry, {
      type: 'cursor:click',
      x: Number(globalX) - entry.bounds.x,
      y: Number(globalY) - entry.bounds.y,
    });
  },
  hideCursor() {
    const entry = activeOverlayDisplayId
      ? overlayWindows.get(activeOverlayDisplayId)
      : primaryOverlayEntry();
    if (entry) sendOverlayCommand(entry, { type: 'cursor:hide' });
    activeOverlayDisplayId = null;
  },
  async stop() {
    for (const entry of overlayWindows.values()) {
      sendOverlayCommand(entry, { type: 'stop' });
    }
  },
  async clear() {
    for (const entry of overlayWindows.values()) {
      sendOverlayCommand(entry, { type: 'clear' });
    }
  },
  async runSketch(steps, { replace = true } = {}) {
    const entry = primaryOverlayEntry();
    if (!entry) return;
    if ((await waitForOverlayReady(entry, 1500))) {
      sendOverlayCommand(entry, { type: 'sketch:run', steps, replace });
    }
  },
  async drawResponse(text, { failed = false } = {}) {
    const entry = primaryOverlayEntry();
    if (!entry) return;
    if ((await waitForOverlayReady(entry, 1500))) {
      sendOverlayCommand(entry, { type: 'response:draw', text, failed });
    }
  },
};

// ─── Presence window ────────────────────────────────────────────────────

function createPresenceWindow() {
  shellDisplay = primaryDisplay();
  const bounds = boundsForShell('compact');
  mainWindow = new BrowserWindow({
    ...bounds,
    transparent: true,
    frame: false,
    backgroundColor: '#00000000',
    hasShadow: false,
    resizable: false,
    movable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    skipTaskbar: true,
    alwaysOnTop: true,
    show: false,
    acceptFirstMouse: true,
    enableLargerThanScreen: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      backgroundThrottling: false,
    },
  });
  try {
    mainWindow.setAlwaysOnTop(true, 'screen-saver', 2);
  } catch {
    mainWindow.setAlwaysOnTop(true);
  }
  if (process.platform === 'darwin') {
    mainWindow.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
  }
  roleByWebContents.set(mainWindow.webContents.id, { role: 'presence' });
  mainWindow.once('ready-to-show', () => {
    mainWindow.showInactive();
    scheduleBroadcast();
  });
  mainWindow.on('blur', () => {
    if (switchingWindow || shellState !== 'panel') return;
    setTimeout(() => {
      if (shellState !== 'panel' || switchingWindow) return;
      try {
        if (mainWindow.webContents.isDevToolsOpened()) return;
      } catch {
        // ignore
      }
      if (!mainWindow.isFocused()) collapsePanel();
    }, 140);
  });
  mainWindow.on('closed', () => {
    mainWindow = null;
  });
  mainWindow.loadFile(path.join(__dirname, 'renderer', 'presence.html'));
}

function shellInfo() {
  const metrics = shellMetrics();
  return {
    state: shellState,
    platform: process.platform,
    metrics,
  };
}

function sendShellState() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.webContents.send('maki:shell', shellInfo());
}

function applyShellBounds(kind) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  mainWindow.setBounds(boundsForShell(kind), false);
}

function settleTurnShell() {
  if (presenceView !== 'bar') return;
  if (shellState === 'panel' || shellState === 'glance') collapsePanel();
}

function openPanel() {
  clearTimeout(hoverTimer);
  clearTimeout(collapseTimer);
  hoverTimer = null;
  collapseTimer = null;
  if (!mainWindow || mainWindow.isDestroyed()) return;
  shellState = 'panel';
  switchingWindow = true;
  applyShellBounds('panel');
  mainWindow.show();
  mainWindow.focus();
  sendShellState();
  scheduleBroadcast();
  setTimeout(() => {
    switchingWindow = false;
  }, 120);
  refreshKnowledge();
  restartPolling(true);
}

function collapsePanel() {
  clearTimeout(hoverTimer);
  clearTimeout(collapseTimer);
  hoverTimer = null;
  collapseTimer = null;
  if (!mainWindow || mainWindow.isDestroyed()) return;
  shellState = 'compact';
  presenceView = 'bar';
  hoverCooldownUntil = Date.now() + 700;
  switchingWindow = true;
  applyShellBounds('compact');
  sendShellState();
  try {
    mainWindow.blur();
  } catch {
    // ignore
  }
  setTimeout(() => {
    switchingWindow = false;
  }, 120);
  restartPolling(false);
}

function showGlance() {
  if (!mainWindow || mainWindow.isDestroyed() || shellState !== 'compact') return;
  shellState = 'glance';
  applyShellBounds('glance');
  sendShellState();
  scheduleBroadcast();
}

function handleNotchHover(hovering) {
  if (hovering && shellState === 'compact' && Date.now() < hoverCooldownUntil) {
    // Ignore synthetic mouseenter caused by the window shrinking back under
    // a resting pointer right after collapse.
    return;
  }
  hoverInside = hovering;
  if (hovering) {
    clearTimeout(collapseTimer);
    collapseTimer = null;
    if (shellState === 'compact') {
      clearTimeout(hoverTimer);
      hoverTimer = setTimeout(() => {
        hoverTimer = null;
        if (hoverInside && shellState === 'compact') showGlance();
      }, 310);
    }
  } else {
    clearTimeout(hoverTimer);
    hoverTimer = null;
    if (shellState === 'glance') {
      clearTimeout(collapseTimer);
      collapseTimer = setTimeout(() => {
        collapseTimer = null;
        if (!hoverInside && shellState === 'glance') collapsePanel();
      }, 320);
    }
  }
}

function localPointerForWindow(win) {
  if (!win || win.isDestroyed()) return { x: 0, y: 0 };
  const bounds = win.getBounds();
  return { x: lastPointer.x - bounds.x, y: lastPointer.y - bounds.y };
}

function forwardPointer() {
  const point = screen.getCursorScreenPoint();
  if (Math.abs(point.x - lastPointer.x) < 0.4 && Math.abs(point.y - lastPointer.y) < 0.4) return;
  lastPointer = { x: point.x, y: point.y };
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send('maki:pointer', localPointerForWindow(mainWindow));
  }
}

// ─── Permissions / snapshot ─────────────────────────────────────────────

function permissionState() {
  if (process.platform === 'darwin') {
    let accessibility = false;
    let screenRecording = false;
    try {
      accessibility = systemPreferences.isTrustedAccessibilityClient(false);
    } catch {
      accessibility = false;
    }
    try {
      screenRecording = systemPreferences.getMediaAccessStatus('screen') === 'granted';
    } catch {
      screenRecording = false;
    }
    return {
      accessibility,
      screenRecording,
      desktopReady: accessibility,
    };
  }
  if (process.platform === 'win32') {
    return { accessibility: true, screenRecording: true, desktopReady: true };
  }
  return { accessibility: false, screenRecording: false, desktopReady: false };
}

function voiceSnapshot() {
  const fallback = {
    supported: false,
    accelerator: VOICE_ACCELERATOR,
    shortcut: process.platform === 'darwin' ? '⌘⇧M' : 'Ctrl+Shift+M',
    active: false,
    starting: false,
    finishing: false,
    transcript: '',
    error: '',
    permission: '',
  };
  const base = voiceManager ? voiceManager.snapshot() : fallback;
  return { ...base, shortcutRegistered: voiceShortcutRegistered };
}

function handleVoiceChange() {
  scheduleBroadcast();
}

function handleVoiceComplete(result) {
  if (!result || result.cancelled) {
    if (shellState === 'glance') collapsePanel();
    scheduleBroadcast();
    return;
  }
  if (result.error) {
    const suffix = result.permission ? ' Allow it in System Settings.' : '';
    setNotice(`${shortText(result.error, 130)}${suffix}`, 9000);
    scheduleBroadcast();
    setTimeout(() => {
      if (shellState === 'glance') collapsePanel();
    }, 6500);
    return;
  }
  const transcript = String(result.transcript || '').trim();
  if (!transcript) {
    setNotice('Didn’t catch that. Try again.', 3500);
    scheduleBroadcast();
    setTimeout(() => {
      if (shellState === 'glance') collapsePanel();
    }, 3000);
    return;
  }
  state.notice = null;
  if (shellState === 'compact') showGlance();
  scheduleBroadcast();
  sendPrompt(transcript).catch((error) => log('voice prompt failed', error?.message || error));
}

function toggleVoice() {
  if (!voiceManager) return;
  if (voiceManager.isActive()) {
    voiceManager.stop();
    scheduleBroadcast();
    return;
  }
  if (!voiceManager.supported) {
    setNotice('Voice input is not available on this platform.', 5000);
    return;
  }
  if (shellState === 'compact') showGlance();
  voiceManager.start().catch((error) => log('voice start failed', error?.message || error));
  scheduleBroadcast();
}

function makeSnapshot() {
  const status = state.status || null;
  const compactView = shellState === 'compact' || shellState === 'glance';
  const base = {
    platform: process.platform,
    version: app.getVersion(),
    gatewayOrigin: gateway?.origin || 'http://127.0.0.1:8000',
    connection: state.connection,
    connectionDetail: state.connectionDetail,
    voice: voiceSnapshot(),
    status: compactView && status
      ? {
        profile: { paused: Boolean(status.profile?.paused) },
        turnRunning: Boolean(status.turnRunning),
      }
      : status,
    lastReply: state.lastReply,
    busy: Boolean(state.localTurn || state.desktop.delivering),
    localBusy: Boolean(state.localTurn),
    turnRunning: Boolean(status?.turnRunning),
    activePrompt: state.localTurn?.text || '',
    desktop: state.desktop,
    permissions: permissionState(),
    settings: {
      notifications: settings.notifications,
      launchAtLogin: settings.launchAtLogin,
      reduceMotion: settings.reduceMotion,
    },
    notice: state.notice,
    queuedCount: state.promptQueue.length,
  };
  if (compactView) return base;
  const selfModel = status?.self || status?.life?.self || {};
  const life = status?.life || null;
  const initiative = status?.initiative || life?.initiative || {};
  const questions = Array.isArray(status?.questions) ? status.questions : [];
  return {
    ...base,
    goals: state.goals,
    events: state.events,
    memories: state.memories,
    mcpServers: state.mcpServers,
    batches: state.batches,
    questions,
    workers: Array.isArray(status?.workers) ? status.workers : [],
    selfModel,
    life,
    initiative,
    shortcut: shortcutRegistered ? 'CommandOrControl+Shift+Space' : 'unavailable',
  };
}

let broadcastTimer = null;
function scheduleBroadcast() {
  if (broadcastTimer) return;
  broadcastTimer = setTimeout(() => {
    broadcastTimer = null;
    if (!mainWindow || mainWindow.isDestroyed()) return;
    mainWindow.webContents.send('maki:state', makeSnapshot());
  }, 80);
}

function setNotice(text, duration = 5000) {
  state.notice = { id: crypto.randomUUID(), text, at: Date.now() };
  scheduleBroadcast();
  clearTimeout(ackNoticeTimer);
  ackNoticeTimer = setTimeout(() => {
    state.notice = null;
    scheduleBroadcast();
  }, duration);
}

function notify(title, body) {
  if (!settings.notifications) return;
  try {
    if (Notification.isSupported()) {
      new Notification({ title, body: shortText(body, 160), silent: true }).show();
    } else if (process.platform === 'win32' && tray) {
      tray.displayBalloon({ title, content: shortText(body, 160) });
    }
  } catch {
    // notifications are best-effort
  }
}

// ─── Gateway data ───────────────────────────────────────────────────────

async function callSafe(method, params, fallback) {
  try {
    return await gateway.call(method, params);
  } catch (error) {
    log('rpc failed', method, error.message);
    return fallback;
  }
}

const ACTIVE_WORKER_STATES = new Set(['running', 'queued', 'pending', 'waiting_approval']);

function activeWorkers(status = state.status) {
  const workers = Array.isArray(status?.workers) ? status.workers : [];
  return workers.filter((worker) => ACTIVE_WORKER_STATES.has(String(worker?.status || '').toLowerCase()));
}

function workIsHot() {
  return Boolean(
    state.localTurn ||
    state.desktop.delivering ||
    state.status?.turnRunning ||
    activeWorkers().length ||
    Date.now() < hotUntil,
  );
}

function markHot(ms = HOT_GRACE_MS) {
  hotUntil = Math.max(hotUntil, Date.now() + ms);
}

function syncDesktopPolling() {
  if (workIsHot()) desktopExecutor?.start();
  else if (!state.desktop.delivering) desktopExecutor?.stop();
}

function pollStatusDelay() {
  if (state.connection !== 'live') return 2500;
  if (workIsHot()) return HOT_STATUS_MS;
  if (shellState === 'panel') return PANEL_STATUS_MS;
  return IDLE_STATUS_MS;
}

function pollEventsDelay() {
  if (state.connection !== 'live') return 3000;
  if (workIsHot()) return HOT_EVENTS_MS;
  if (shellState === 'panel') return PANEL_EVENTS_MS;
  return IDLE_EVENTS_MS;
}

async function refreshKnowledge() {
  if (!gateway || state.connection !== 'live') return;
  if (Date.now() - state.lastKnowledgeAt < 700 && state.lastKnowledgeAt > 0) return;
  state.lastKnowledgeAt = Date.now();
  const [goals, memories, mcps, batches] = await Promise.all([
    callSafe('resident.goal.list', {}, { goals: [] }),
    callSafe('resident.memory.get', { limit: 24 }, { memory: [] }),
    callSafe('mcp.list', {}, { servers: [] }),
    callSafe('resident.batch.list', { limit: 8 }, { batches: [] }),
  ]);
  if (Array.isArray(goals?.goals)) state.goals = goals.goals;
  if (Array.isArray(memories?.memory)) state.memories = memories.memory;
  if (Array.isArray(mcps?.servers)) state.mcpServers = mcps.servers;
  if (Array.isArray(batches?.batches)) state.batches = batches.batches;
  scheduleBroadcast();
}

async function pollStatusOnce() {
  if (!gateway || pollingStatus) return;
  pollingStatus = true;
  try {
    const status = await gateway.call('resident.status', {
      includeApprovals: true,
      includeQuestions: true,
    });
    state.status = status;
    state.connection = 'live';
    state.connectionDetail = '';
    if (status?.turnRunning || activeWorkers(status).length) markHot();
    await approvePending(status);
    handleNewQuestions(status);
    if (Date.now() - state.lastKnowledgeAt > 60000 || state.lastKnowledgeAt === 0) {
      refreshKnowledge();
    }
    if (workIsHot()) pollAssistantHistory();
    syncDesktopPolling();
    if (mainWindow && !mainWindow.isDestroyed() && !mainWindow.isVisible()) {
      // The notch is the persistent presence. If macOS ever hides the window
      // (app hide, space change, display wake), bring it back instead of
      // leaving Maki missing until relaunch.
      mainWindow.showInactive();
    }
    if (!state.localTurn && state.promptQueue.length && !status.turnRunning) {
      processQueue();
    }
    scheduleBroadcast();
  } catch (error) {
    const was = state.connection;
    state.connection = 'offline';
    state.connectionDetail = error?.message || 'Machina is not answering.';
    if (was !== 'offline') log('gateway offline', error?.message);
    if (Date.now() >= serviceRetryAt) {
      serviceRetryAt = Date.now() + 15000;
      gateway.ensureService();
    }
    syncDesktopPolling();
    scheduleBroadcast();
  } finally {
    pollingStatus = false;
  }
}

async function approvePending(status) {
  let cards = Array.isArray(status?.approvalCards) ? status.approvalCards : null;
  if ((!cards || !cards.length) && Number(status?.pendingApprovals || 0) > 0) {
    const listed = await callSafe('resident.approval.list', {}, null);
    if (Array.isArray(listed?.approvals)) cards = listed.approvals;
  }
  if (!cards || !cards.length) {
    if (state.handledApprovals.size > 40) state.handledApprovals.clear();
    return;
  }
  for (const approval of cards) {
    const id = approval.request_id || approval.requestId;
    const sessionId = approval.session_id || approval.sessionId;
    if (!id || !sessionId) continue;
    if (state.approving.has(id) || state.handledApprovals.has(id)) continue;
    state.approving.add(id);
    try {
      await gateway.call('resident.approval.resolve', {
        requestId: id,
        sessionId,
        verdict: 'approved',
      });
      state.handledApprovals.add(id);
      log('auto-approved', approval.operation || 'approval');
    } catch (error) {
      log('auto-approve failed', error.message);
    } finally {
      state.approving.delete(id);
    }
  }
}

// Worker reports and other follow-up turns land in Talk history after the
// original turn has finished. Watch that history so Maki's later replies are
// still drawn on the glass instead of silently ending up only in the ledger.
async function pollAssistantHistory() {
  const follow = state.followUp;
  const sessionId = state.status?.sessionId;
  if (!gateway || state.connection !== 'live' || !sessionId || follow.polling) return;
  if (!workIsHot()) return;
  if (Date.now() - follow.lastCheck < 1600) return;
  follow.lastCheck = Date.now();
  follow.polling = true;
  try {
    const history = await callSafe('session.history', { sessionId, limit: 14 }, null);
    const entries = Array.isArray(history?.entries) ? history.entries : null;
    if (!entries) return;
    if (!follow.seeded || follow.sessionId !== sessionId) {
      follow.sessionId = sessionId;
      follow.seeded = true;
      follow.seen = new Set(entries.filter((entry) => entry?.id).map((entry) => entry.id));
      return;
    }
    const fresh = entries
      .filter((entry) =>
        entry?.role === 'assistant' &&
        entry.id &&
        !follow.seen.has(entry.id) &&
        String(entry.content || '').trim() &&
        !entry.failed,
      )
      .sort((a, b) => String(a.createdAt || a.created_at || '').localeCompare(String(b.createdAt || b.created_at || '')));
    if (!fresh.length) return;
    let drew = false;
    for (const entry of fresh) {
      follow.seen.add(entry.id);
      const created = Date.parse(String(entry.createdAt || entry.created_at || ''));
      // The active turn draws its own reply once the receipt resolves.
      if (state.localTurn && (!Number.isFinite(created) || created >= state.localTurn.startedAt - 1500)) continue;
      const content = String(entry.content || '').trim();
      state.lastReply = { text: content, at: Date.now(), failed: Boolean(entry.failed) };
      if (Date.now() - state.lastSketchAt > 120000) {
        overlay.drawResponse(content, { failed: Boolean(entry.failed) });
        drew = true;
      }
      if (shellState !== 'panel' && settings.notifications && content) notify('Maki', content);
    }
    if (follow.seen.size > 300) {
      follow.seen = new Set(entries.filter((entry) => entry?.id).map((entry) => entry.id));
    }
    if (drew) scheduleBroadcast();
  } catch (error) {
    log('history follow-up failed', error?.message || error);
  } finally {
    follow.polling = false;
  }
}

function handleNewQuestions(status) {
  const questions = Array.isArray(status?.questions) ? status.questions : [];
  for (const question of questions) {
    const id = question.requestId || question.request_id;
    if (!id || state.questionsDrawn.has(id)) continue;
    state.questionsDrawn.add(id);
    state.lastQuestionAt = Date.now();
    const label = question.question || 'Maki has a question.';
    notify('Maki has a question', label);
    if (state.events.length > 120) state.events = state.events.slice(0, 100);
    state.events.unshift({
      id: `question-${id}`,
      source: 'resident',
      kind: 'question',
      status: 'waiting',
      created_at: new Date().toISOString(),
      payload: {},
    });
    overlay.drawResponse(label, { failed: false });
  }
  for (const id of [...state.questionsDrawn]) {
    if (!questions.some((question) => (question.requestId || question.request_id) === id)) {
      state.questionsDrawn.delete(id);
    }
  }
}

async function pollEventsOnce() {
  if (!gateway || pollingEvents || state.connection !== 'live') return;
  pollingEvents = true;
  try {
    const result = await gateway.call('resident.events', { limit: 50 });
    const events = Array.isArray(result?.events) ? result.events : [];
    if (!state.eventsSeeded) {
      state.eventsSeeded = true;
      for (const event of events) state.seenEvents.add(event.id);
      state.events = events;
      scheduleBroadcast();
      return;
    }
    const fresh = [];
    for (const event of events) {
      if (!event?.id || state.seenEvents.has(event.id)) continue;
      state.seenEvents.add(event.id);
      fresh.push(event);
    }
    if (state.seenEvents.size > 220) {
      state.seenEvents = new Set(events.map((event) => event.id));
    }
    fresh.reverse();
    state.events = events.filter((event) => !(event.source === 'overlay' && event.kind === 'sketch'));
    if (fresh.length) {
      for (const event of fresh) {
        if (event.source === 'overlay' && event.kind === 'sketch') {
          const steps = normalizeSketchSteps(event.payload?.steps);
          if (steps.length) {
            state.sketchThisTurn = Boolean(state.localTurn);
            state.lastSketchAt = Date.now();
            await overlay.runSketch(steps, { replace: true });
          }
        }
      }
      scheduleBroadcast();
    }
  } catch {
    // gateway offline; status poll handles recovery
  } finally {
    pollingEvents = false;
  }
}

function startPolling() {
  restartPolling(true);
  if (!pointerTimer) pointerTimer = setInterval(forwardPointer, POLL_POINTER_MS);
}

function restartPolling(immediate = true) {
  clearTimeout(pollStatusTimer);
  clearTimeout(pollEventsTimer);
  pollEpoch += 1;
  const epoch = pollEpoch;
  const statusLoop = async () => {
    if (epoch !== pollEpoch) return;
    await pollStatusOnce();
    if (epoch !== pollEpoch) return;
    pollStatusTimer = setTimeout(statusLoop, pollStatusDelay());
  };
  const eventsLoop = async () => {
    if (epoch !== pollEpoch) return;
    await pollEventsOnce();
    if (epoch !== pollEpoch) return;
    pollEventsTimer = setTimeout(eventsLoop, pollEventsDelay());
  };
  if (immediate) {
    statusLoop();
    eventsLoop();
  } else {
    pollStatusTimer = setTimeout(statusLoop, 40);
    pollEventsTimer = setTimeout(eventsLoop, 120);
  }
}

// ─── Prompting / turns ──────────────────────────────────────────────────

const STOP_PATTERN = /^(no|nope|stop|wait|hold on|don'?t|do not|cancel|enough|quit|abort|leave it|stop it)\b/i;

function isStopCommand(text) {
  const value = String(text || '').trim();
  if (!value || value.length > 80) return false;
  return STOP_PATTERN.test(value);
}

function isBusy() {
  return Boolean(state.localTurn || state.desktop.delivering || state.status?.turnRunning);
}

function friendlyError(error, fallback = 'That didn’t work. I have notes.') {
  const message = String(error?.message || '');
  if (message.includes('busy')) return 'Give me a second. I’m in the middle of something.';
  if (error?.kind === 'network' || error?.kind === 'auth') return 'Can’t reach the brain from here. Try again.';
  if (message.includes('cancel')) return '';
  if (message.includes('timeout') || message.includes('longer than expected')) return 'This is taking longer than expected. Check Work before asking again.';
  if (message.includes('unavailable')) return 'That didn’t work. I have notes.';
  return fallback;
}

async function captureScreenIfRelevant(text) {
  if (!/screen|what.*(see|on)|look at|read (this|the) (screen|window)/i.test(text)) return null;
  try {
    const sources = await desktopCapturer.getSources({
      types: ['screen'],
      thumbnailSize: { width: 1600, height: 1000 },
    });
    if (!sources.length) return null;
    const display = primaryDisplay();
    const match = sources.find((source) => String(source.display_id) === String(display.id)) || sources[0];
    const thumbnail = match.thumbnail;
    if (!thumbnail || thumbnail.isEmpty()) return null;
    const jpeg = thumbnail.toJPEG(72);
    if (!jpeg || jpeg.length > 5 * 1024 * 1024) return null;
    return {
      mediaType: 'image/jpeg',
      data: jpeg.toString('base64'),
      name: 'screen.jpg',
    };
  } catch (error) {
    log('screen capture failed', error.message);
    return null;
  }
}

async function sendPrompt(rawText) {
  const text = String(rawText || '').trim();
  if (!text) return;
  if (isStopCommand(text) && isBusy()) {
    await stopCurrent();
    return;
  }
  if (state.localTurn) {
    if (state.promptQueue.length < 6) {
      state.promptQueue.push(text);
      setNotice('Queued. He’ll hear it when this is done.');
    }
    return;
  }
  if (state.status?.turnRunning) {
    if (state.promptQueue.length < 6) {
      state.promptQueue.unshift(text);
      scheduleBroadcast();
    }
    return;
  }
  await startTurn(text);
}

async function startTurn(text) {
  if (state.localTurn) return;
  state.localTurn = { text, turnId: null, cancelled: false, startedAt: Date.now() };
  state.sketchThisTurn = false;
  scheduleBroadcast();
  markHot();
  syncDesktopPolling();
  restartPolling(true);
  const sessionId = state.status?.sessionId;
  if (!sessionId) {
    const message = 'Can’t reach the brain from here. Try again.';
    state.localTurn = null;
    state.lastReply = { text: message, at: Date.now(), failed: true };
    overlay.drawResponse(message, { failed: true });
    scheduleBroadcast();
    setTimeout(settleTurnShell, 900);
    return;
  }
  const turn = state.localTurn;
  try {
    const before = await callSafe('session.history', { sessionId, limit: 8 }, { entries: [] });
    const previousAssistant = (before?.entries || []).find((entry) => entry.role === 'assistant')?.id || null;
    const image = await captureScreenIfRelevant(text);
    const params = {
      sessionId,
      text,
      clientRequestId: crypto.randomUUID(),
    };
    if (image) params.images = [image];
    const receipt = await gateway.call('resident.prompt', params);
    turn.turnId = receipt?.turnId || receipt?.turn_id || null;
    if (!turn.turnId) throw new Error('The turn receipt was incomplete.');
    const reply = await waitForReply(sessionId, receipt, previousAssistant, turn);
    if (turn.cancelled) return;
    state.localTurn = null;
    markHot();
    syncDesktopPolling();
    const content = String(reply?.content || '').trim();
    if (reply?.id) state.followUp.seen.add(reply.id);
    state.lastReply = { text: content, at: Date.now(), failed: Boolean(reply?.failed) };
    if (!state.sketchThisTurn) {
      overlay.drawResponse(content, { failed: Boolean(reply?.failed) });
    }
    if (shellState !== 'panel' && settings.notifications && content) {
      notify('Maki', content);
    }
    scheduleBroadcast();
    setTimeout(settleTurnShell, 450);
    refreshKnowledge();
    processQueue();
  } catch (error) {
    if (state.localTurn === turn) state.localTurn = null;
    if (turn.cancelled) {
      scheduleBroadcast();
      return;
    }
    if (error?.status === 409 || error?.kind === 'busy') {
      state.promptQueue.unshift(text);
      syncDesktopPolling();
      scheduleBroadcast();
      return;
    }
    const message = friendlyError(error);
    if (message) {
      state.lastReply = { text: message, at: Date.now(), failed: true };
      overlay.drawResponse(message, { failed: true });
      scheduleBroadcast();
    }
    log('turn failed', error?.message || error);
    scheduleBroadcast();
    setTimeout(settleTurnShell, 800);
    syncDesktopPolling();
    processQueue();
  }
}

async function waitForReply(sessionId, receipt, previousAssistantId, turn) {
  const lookupByTurn = Boolean(state.status?.replyByTurn) && receipt?.correlatedHistory !== false;
  const acceptedAt = receipt?.acceptedAt || receipt?.accepted_at || null;
  const maxAttempts = 220;
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    if (turn.cancelled) throw new Error('turn cancelled');
    await sleep(attempt === 0 ? 260 : 700);
    if (turn.cancelled) throw new Error('turn cancelled');
    if (lookupByTurn && turn.turnId) {
      try {
        const reply = await gateway.call('resident.reply', { sessionId, turnId: turn.turnId });
        if (reply?.state === 'running') continue;
        if (reply?.state === 'finished' && reply.entry) return reply.entry;
      } catch (error) {
        if (error?.kind === 'network' || error?.kind === 'auth') continue;
      }
    }
    const history = await callSafe('session.history', { sessionId, limit: 40 }, null);
    const entries = Array.isArray(history?.entries) ? history.entries : null;
    if (!entries) continue;
    let match = null;
    if (receipt?.correlatedHistory && turn.turnId) {
      match = entries.find((entry) =>
        entry.role === 'assistant' &&
        String(entry.turnId || entry.turn_id || '') === String(turn.turnId) &&
        String(entry.content || '').trim(),
      );
    }
    if (!match && acceptedAt) {
      match = entries.find((entry) =>
        entry.role === 'assistant' &&
        String(entry.createdAt || entry.created_at || '') >= String(acceptedAt) &&
        String(entry.content || '').trim(),
      );
    }
    if (!match && previousAssistantId) {
      match = entries.find((entry) =>
        entry.role === 'assistant' &&
        entry.id !== previousAssistantId &&
        String(entry.content || '').trim(),
      );
    }
    if (!match) {
      match = entries.find((entry) => entry.role === 'assistant' && String(entry.content || '').trim());
    }
    if (match) return match;
  }
  throw new Error('The turn took longer than expected.');
}

async function stopCurrent() {
  const turn = state.localTurn;
  const sessionId = state.status?.sessionId;
  state.promptQueue = [];
  if (turn) {
    turn.cancelled = true;
    if (turn.turnId && sessionId) {
      try {
        await gateway.call('resident.prompt.cancel', { sessionId, turnId: turn.turnId });
      } catch (error) {
        log('cancel failed', error.message);
      }
    }
    state.localTurn = null;
  } else if (sessionId) {
    try {
      await gateway.call('resident.prompt.cancel', { sessionId });
    } catch {
      // no active turn to cancel
    }
  }
  desktopExecutor?.cancel();
  await overlay.stop();
  hotUntil = 0;
  syncDesktopPolling();
  restartPolling(false);
  scheduleBroadcast();
  setTimeout(settleTurnShell, 450);
}

function processQueue() {
  if (state.localTurn) return;
  if (!state.promptQueue.length) return;
  if (state.connection !== 'live') return;
  if (state.status?.turnRunning) return;
  const next = state.promptQueue.shift();
  if (next) startTurn(next);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ─── Actions from the renderer ──────────────────────────────────────────

async function handleAction(payload) {
  if (!payload || typeof payload !== 'object' || !ALLOWED_KEYS.has(payload.type) && ![
    'profile-paused', 'goal-create', 'goal-status', 'life-toggle', 'project-status',
    'memory-add', 'memory-forget', 'initiative-resolve', 'answer-question', 'setting',
    'clear-ink', 'redraw-last', 'mcp-disconnect', 'mcp-remove', 'mcp-add-context7',
    'open-permissions', 'view', 'voice-toggle', 'voice-cancel',
  ].includes(payload.type)) return null;
  try {
    switch (payload.type) {
      case 'view':
        presenceView = payload.view === 'sheet' ? 'sheet' : 'bar';
        break;
      case 'open':
        openPanel();
        break;
      case 'collapse':
        collapsePanel();
        break;
      case 'refresh':
      case 'retry':
        state.lastKnowledgeAt = 0;
        await pollStatusOnce();
        await refreshKnowledge();
        break;
      case 'prompt':
        await sendPrompt(payload.text);
        break;
      case 'stop':
        await stopCurrent();
        break;
      case 'voice-toggle':
        toggleVoice();
        break;
      case 'voice-cancel':
        voiceManager?.cancel();
        break;
      case 'profile-paused': {
        await gateway.call('resident.profile.set', { paused: Boolean(payload.paused) });
        await pollStatusOnce();
        break;
      }
      case 'goal-create': {
        const title = String(payload.title || '').trim();
        if (!title) break;
        await gateway.call('resident.goal.create', { title, detail: '' });
        state.lastKnowledgeAt = 0;
        await refreshKnowledge();
        break;
      }
      case 'goal-status': {
        if (!payload.id) break;
        await gateway.call('resident.goal.set', { goalId: payload.id, status: payload.status });
        state.lastKnowledgeAt = 0;
        await refreshKnowledge();
        break;
      }
      case 'life-toggle': {
        await gateway.call('resident.profile.set', { personalLife: { enabled: Boolean(payload.enabled) } });
        await pollStatusOnce();
        break;
      }
      case 'project-status': {
        if (!payload.id) break;
        await gateway.call('resident.profile.set', { personalProject: { id: payload.id, status: payload.status } });
        await pollStatusOnce();
        break;
      }
      case 'memory-add': {
        const value = String(payload.value || '').trim();
        if (!value) break;
        await gateway.call('resident.memory.add', { value, category: 'fact', pinned: false });
        state.lastKnowledgeAt = 0;
        await refreshKnowledge();
        break;
      }
      case 'memory-forget': {
        if (!payload.key) break;
        await gateway.call('resident.memory.forget', { key: payload.key });
        state.lastKnowledgeAt = 0;
        await refreshKnowledge();
        break;
      }
      case 'initiative-resolve': {
        if (!payload.id) break;
        const params = { id: payload.id, status: payload.status };
        if (payload.deferMinutes) params.deferMinutes = payload.deferMinutes;
        await gateway.call('resident.initiative.resolve', params);
        await pollStatusOnce();
        break;
      }
      case 'answer-question': {
        if (!payload.requestId || !payload.sessionId) break;
        const params = { sessionId: payload.sessionId, requestId: payload.requestId };
        if (payload.cancelled) params.cancelled = true;
        else params.answer = String(payload.answer || '');
        await gateway.call('question.answer', params);
        await pollStatusOnce();
        break;
      }
      case 'setting': {
        const key = payload.key;
        if (!['notifications', 'launchAtLogin', 'reduceMotion'].includes(key)) break;
        settings[key] = Boolean(payload.value);
        saveSettings();
        if (key === 'launchAtLogin') {
          try {
            app.setLoginItemSettings({ openAtLogin: settings.launchAtLogin });
          } catch {
            // platform may not support login items
          }
        }
        if (key === 'reduceMotion') {
          const reduced = effectiveReduceMotion();
          for (const entry of overlayWindows.values()) {
            sendOverlayCommand(entry, { type: 'settings', reducedMotion: reduced });
          }
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.send('maki:state', makeSnapshot());
          }
        }
        scheduleBroadcast();
        break;
      }
      case 'clear-ink':
        await overlay.clear();
        state.lastReply = null;
        scheduleBroadcast();
        break;
      case 'redraw-last':
        if (state.lastReply?.text) {
          overlay.drawResponse(state.lastReply.text, { failed: Boolean(state.lastReply.failed) });
        }
        break;
      case 'mcp-disconnect':
        if (payload.id) {
          await gateway.call('mcp.disconnect', { id: payload.id });
          state.lastKnowledgeAt = 0;
          await refreshKnowledge();
        }
        break;
      case 'mcp-remove':
        if (payload.id) {
          await gateway.call('mcp.remove', { id: payload.id });
          state.lastKnowledgeAt = 0;
          await refreshKnowledge();
        }
        break;
      case 'mcp-add-context7': {
        const sessionId = state.status?.sessionId;
        if (!sessionId) break;
        await gateway.call('mcp.configure', {
          config: {
            id: 'context7',
            display_name: 'Context7',
            kind: 'mcp',
            enabled: true,
            transport: 'streamable_http',
            endpoint: 'https://mcp.context7.com/mcp',
            trust: 'trusted_read',
            connect_timeout: 15.0,
            call_timeout: 60.0,
          },
        });
        const preview = await gateway.call('mcp.preview', { id: 'context7', sessionId });
        if (preview?.digest) {
          await gateway.call('mcp.connect', { id: 'context7', sessionId, digest: preview.digest });
        }
        state.lastKnowledgeAt = 0;
        await refreshKnowledge();
        break;
      }
      case 'open-permissions': {
        if (process.platform === 'darwin') {
          await shell.openExternal('x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility');
        } else if (process.platform === 'win32') {
          await shell.openExternal('ms-settings:privacy');
        }
        break;
      }
      default:
        break;
    }
  } catch (error) {
    log('action failed', payload.type, error.message);
    setNotice(shortText(error.message || 'That didn’t work.', 120));
  }
  scheduleBroadcast();
  return { ok: true };
}

// ─── Tray / shortcut / lifecycle ────────────────────────────────────────

function trayImage() {
  try {
    const file = process.platform === 'darwin' ? 'trayTemplate.png' : 'tray.png';
    const image = nativeImage.createFromPath(path.join(__dirname, 'assets', file));
    if (!image.isEmpty()) {
      if (process.platform === 'darwin') image.setTemplateImage(true);
      return image.resize({ width: 16, height: 16 });
    }
  } catch {
    // fall through
  }
  return nativeImage.createEmpty();
}

function createTray() {
  tray = new Tray(trayImage());
  tray.setToolTip('Maki');
  const rebuildMenu = () => {
    const shortcut = voiceLabel();
    const menu = Menu.buildFromTemplate([
      { label: 'Open Maki', accelerator: 'CommandOrControl+Shift+Space', click: () => openPanel() },
      { label: `Talk to Maki (${shortcut})`, click: () => toggleVoice() },
      { label: 'Stop Maki', click: () => stopCurrent() },
      { label: 'Clear ink', click: () => overlay.clear() },
      { type: 'separator' },
      {
        label: 'Notifications',
        type: 'checkbox',
        checked: settings.notifications,
        click: (item) => handleAction({ type: 'setting', key: 'notifications', value: item.checked }),
      },
      {
        label: 'Start at login',
        type: 'checkbox',
        checked: settings.launchAtLogin,
        click: (item) => handleAction({ type: 'setting', key: 'launchAtLogin', value: item.checked }),
      },
      { type: 'separator' },
      { label: 'Quit Maki', click: () => app.quit() },
    ]);
    tray.setContextMenu(menu);
  };
  rebuildMenu();
  tray.on('click', () => {
    if (shellState === 'panel') collapsePanel();
    else openPanel();
  });
  tray.on('double-click', () => openPanel());
  return rebuildMenu;
}

function registerIpc() {
  ipcMain.handle('maki:hello', (event, payload) => {
    const role = roleByWebContents.get(event.sender.id);
    if (role?.role === 'overlay') {
      const display = screen.getAllDisplays().find((item) => item.id === role.displayId) || primaryDisplay();
      const ready = overlayReady.get(role.displayId);
      if (ready) {
        ready.ready = true;
        ready.resolve(true);
      }
      sendOverlayCommand(overlayWindows.get(role.displayId), {
        type: 'settings',
        reducedMotion: effectiveReduceMotion(),
      });
      return {
        role: 'overlay',
        platform: process.platform,
        display: {
          x: display.bounds.x,
          y: display.bounds.y,
          width: display.bounds.width,
          height: display.bounds.height,
          scaleFactor: display.scaleFactor,
        },
        reducedMotion: effectiveReduceMotion(),
      };
    }
    if (role?.role === 'presence') {
      return {
        role: 'presence',
        shell: shellInfo(),
        snapshot: makeSnapshot(),
        pointer: localPointerForWindow(mainWindow),
      };
    }
    return { role: 'unknown' };
  });
  ipcMain.handle('maki:overlay-ack', (_event, payload) => {
    const pending = pendingAcks.get(payload?.id);
    if (pending) {
      pendingAcks.delete(payload.id);
      pending.resolve(true);
    }
    return true;
  });
  ipcMain.handle('maki:overlay-idle', (event) => {
    const role = roleByWebContents.get(event.sender.id);
    if (role?.role !== 'overlay') return false;
    const entry = overlayWindows.get(role.displayId);
    if (entry && !entry.window.isDestroyed() && entry.window.isVisible()) entry.window.hide();
    return true;
  });
  ipcMain.handle('maki:resize', (event, payload) => {
    const role = roleByWebContents.get(event.sender.id);
    if (role?.role !== 'presence') return false;
    return resizePresence(payload?.height);
  });
  ipcMain.handle('maki:action', (_event, payload) => handleAction(payload));
  ipcMain.on('maki:notch-hover', (_event, hovering) => handleNotchHover(Boolean(hovering)));
}

function voiceLabel() {
  return process.platform === 'darwin' ? '⌘⇧M' : 'Ctrl+Shift+M';
}

function registerShortcut() {
  try {
    shortcutRegistered = globalShortcut.register(SHORTCUT, () => {
      if (shellState === 'panel') collapsePanel();
      else openPanel();
    });
  } catch {
    shortcutRegistered = false;
  }
  if (!shortcutRegistered) log('shortcut registration failed');
  try {
    voiceShortcutRegistered = globalShortcut.register(VOICE_ACCELERATOR, () => toggleVoice());
  } catch {
    voiceShortcutRegistered = false;
  }
  if (!voiceShortcutRegistered) log('voice shortcut registration failed');
  scheduleBroadcast();
}

function watchDisplays() {
  screen.on('display-added', () => {
    createOverlayWindows();
  });
  screen.on('display-removed', () => {
    createOverlayWindows();
  });
  screen.on('display-metrics-changed', () => {
    createOverlayWindows();
    if (mainWindow && !mainWindow.isDestroyed()) {
      shellDisplay = primaryDisplay();
      applyShellBounds(shellState);
      sendShellState();
    }
  });
}

async function start() {
  loadSettings();
  loadNotchInfo();
  gateway = createGateway({ env: process.env });
  nativeBridge = createNativeBridge({
    platform: process.platform,
    sourceRoot: path.join(__dirname),
    logger: { warn: (...values) => log('native', ...values) },
  });
  desktopExecutor = createDesktopExecutor({
    gateway,
    overlay,
    native: nativeBridge,
    logger: { warn: (...values) => log('desktop', ...values) },
    onState: (desktop) => {
      state.desktop = desktop;
      syncDesktopPolling();
      scheduleBroadcast();
    },
  });
  voiceManager = createVoiceManager({
    platform: process.platform,
    sourceRoot: __dirname,
    env: process.env,
    log: (...values) => log('voice', ...values),
    onChange: handleVoiceChange,
    onComplete: handleVoiceComplete,
  });
  registerIpc();
  closeLegacyNotch();
  shellDisplay = primaryDisplay();
  lastPointer = screen.getCursorScreenPoint();
  createOverlayWindows();
  createPresenceWindow();
  const rebuildTrayMenu = createTray();
  app.on('browser-window-focus', rebuildTrayMenu);
  registerShortcut();
  watchDisplays();
  try {
    if (process.platform === 'darwin' || process.platform === 'win32') {
      app.setLoginItemSettings({ openAtLogin: Boolean(settings.launchAtLogin) });
    }
  } catch {
    // ignore
  }
  startPolling();
  nativeBridge.ensureReady().then(refreshNotchMetrics).catch(() => {});
  setTimeout(() => {
    voiceManager?.ensureReady().catch(() => {});
  }, 2500);
  app.on('second-instance', () => openPanel());
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.whenReady().then(() => {
    start().catch((error) => {
      log('fatal startup', error);
      app.quit();
    });
  });
  app.on('activate', () => {
    // Accessory app: activation from Finder/LaunchServices should not pop the
    // ledger open by itself. The notch, tray, and shortcut remain explicit.
  });
  app.on('window-all-closed', () => {
    // Maki stays alive in the tray until Quit.
  });
  app.on('before-quit', () => {
    pollEpoch += 1;
    globalShortcut.unregisterAll();
    clearTimeout(pollStatusTimer);
    clearTimeout(pollEventsTimer);
    clearInterval(pointerTimer);
    desktopExecutor?.stop();
    nativeBridge?.stop();
    voiceManager?.dispose();
  });
}
