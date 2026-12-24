'use strict';

const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

function spawnCollect(command, args, input, { timeoutMs = 30000, spawnImpl = spawn } = {}) {
  return new Promise((resolve, reject) => {
    let child;
    try {
      child = spawnImpl(command, args, {
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      });
    } catch (error) {
      reject(error);
      return;
    }
    let stdout = '';
    let stderr = '';
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      try {
        child.kill('SIGKILL');
      } catch {
        // already gone
      }
      reject(new Error('native helper timed out'));
    }, timeoutMs);
    child.stdout.on('data', (chunk) => {
      stdout += chunk.toString('utf8');
    });
    child.stderr.on('data', (chunk) => {
      stderr += chunk.toString('utf8');
    });
    child.once('error', (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(error);
    });
    child.once('exit', (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve({ code: code ?? 1, stdout, stderr });
    });
    try {
      child.stdin.end(input ?? '');
    } catch {
      // process may have exited early
    }
  });
}

function parseHelperReply(stdout) {
  const lines = String(stdout || '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    if (!lines[i].startsWith('{')) continue;
    try {
      const parsed = JSON.parse(lines[i]);
      if (parsed && typeof parsed === 'object') return parsed;
    } catch {
      // keep looking
    }
  }
  return null;
}

function createNativeBridge({ platform = process.platform, sourceRoot, helperDir, spawnImpl = spawn, logger = console } = {}) {
  const root = sourceRoot || path.resolve(__dirname, '..');
  const state = { ready: null, command: null, args: [] };
  const windowsScript = path.join(root, 'native', 'windows', 'MakiInput.ps1');
  const windowsArgs = (serverMode) => [
    '-NoProfile',
    '-NonInteractive',
    '-ExecutionPolicy',
    'Bypass',
    '-File',
    windowsScript,
    ...(serverMode ? ['-Server'] : []),
  ];
  let winServer = null;
  let winQueue = Promise.resolve();

  async function ensureMacHelper() {
    if (state.command) return;
    const source = path.join(root, 'native', 'macos', 'MakiInput.swift');
    const directory = helperDir || path.join(process.env.MACHINA_HOME || path.join(require('node:os').homedir(), '.machina'), 'maki-bin');
    const target = path.join(directory, 'MakiInput');
    try {
      fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    } catch {
      // existing directory may still be usable
    }
    let rebuild = true;
    try {
      const sourceStat = fs.statSync(source);
      const targetStat = fs.statSync(target);
      rebuild = targetStat.mtimeMs < sourceStat.mtimeMs || targetStat.size < 1000;
    } catch {
      rebuild = true;
    }
    if (rebuild) {
      const result = await spawnCollect('/usr/bin/swiftc', ['-O', '-swift-version', '5', source, '-o', target], '', {
        timeoutMs: 120000,
        spawnImpl,
      });
      if (result.code !== 0) {
        throw new Error(`swiftc failed: ${String(result.stderr || result.stdout).slice(-300)}`);
      }
    }
    state.command = target;
    state.args = [];
  }

  async function ensureWindowsHelper() {
    if (state.command) return;
    state.command = 'powershell.exe';
    state.args = windowsArgs(false);
  }

  // Windows pays a large startup and Add-Type cost on every PowerShell launch,
  // so one long-lived helper handles each action over stdin/stdout. If it fails
  // to start or dies, the request falls back to a one-shot invocation.
  function startWindowsServer() {
    if (winServer && !winServer.dead) return winServer;
    let child;
    try {
      child = spawnImpl('powershell.exe', windowsArgs(true), {
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      });
    } catch (error) {
      logger.warn?.(`[maki] windows helper failed to start: ${error.message}`);
      return null;
    }
    const entry = { child, buffer: '', pending: null, dead: false, stderr: '' };
    const settle = (callback, value) => {
      const pending = entry.pending;
      if (!pending) return;
      entry.pending = null;
      clearTimeout(pending.timer);
      callback(pending, value);
    };
    const fail = (error) => {
      if (entry.dead) return;
      entry.dead = true;
      if (winServer === entry) winServer = null;
      try {
        child.kill();
      } catch {
        // already gone
      }
      settle((pending, reason) => pending.reject(reason), error);
    };
    if (child.stdout && typeof child.stdout.on === 'function') {
      child.stdout.on('data', (chunk) => {
        entry.buffer += chunk.toString('utf8');
        let newline;
        while ((newline = entry.buffer.indexOf('\n')) >= 0) {
          const line = entry.buffer.slice(0, newline).trim();
          entry.buffer = entry.buffer.slice(newline + 1);
          if (!line.startsWith('{')) continue;
          try {
            const parsed = JSON.parse(line);
            settle((pending, value) => pending.resolve(value), parsed);
          } catch {
            // keep reading until a valid JSON reply arrives
          }
        }
      });
    }
    if (child.stderr && typeof child.stderr.on === 'function') {
      child.stderr.on('data', (chunk) => {
        entry.stderr = `${entry.stderr}${chunk.toString('utf8')}`.slice(-400);
      });
    }
    if (typeof child.once === 'function') {
      child.once('error', (error) => fail(error));
      child.once('exit', (code) => {
        const suffix = entry.stderr ? `: ${entry.stderr.trim()}` : '';
        fail(new Error(`windows helper exited ${code ?? 1}${suffix}`));
      });
    }
    winServer = entry;
    return entry;
  }

  function requestWindowsServer(entry, request, timeoutMs) {
    return new Promise((resolve, reject) => {
      if (entry.dead || entry.pending) {
        reject(new Error('windows helper unavailable'));
        return;
      }
      const timer = setTimeout(() => {
        if (!entry.pending) return;
        entry.pending = null;
        entry.dead = true;
        if (winServer === entry) winServer = null;
        try {
          entry.child.kill();
        } catch {
          // already gone
        }
        reject(new Error('native helper timed out'));
      }, timeoutMs);
      entry.pending = { resolve, reject, timer };
      try {
        entry.child.stdin.write(`${JSON.stringify(request)}\n`);
      } catch (error) {
        entry.pending = null;
        clearTimeout(timer);
        entry.dead = true;
        if (winServer === entry) winServer = null;
        reject(error);
      }
    });
  }

  async function runWindows(request, timeoutMs) {
    const task = async () => {
      const entry = startWindowsServer();
      if (entry) {
        try {
          return await requestWindowsServer(entry, request, timeoutMs);
        } catch (error) {
          logger.warn?.(`[maki] windows helper restarted: ${error.message}`);
        }
      }
      const result = await spawnCollect('powershell.exe', windowsArgs(false), JSON.stringify(request), {
        timeoutMs,
        spawnImpl,
      });
      const parsed = parseHelperReply(result.stdout);
      if (parsed) return parsed;
      return {
        outcome: 'unavailable',
        detail: String(result.stderr || result.stdout || `helper exit ${result.code}`).slice(-240),
      };
    };
    const next = winQueue.then(task, task);
    winQueue = next.catch(() => {});
    return next;
  }

  function stop() {
    const entry = winServer;
    winServer = null;
    if (!entry) return;
    entry.dead = true;
    try {
      entry.child.kill();
    } catch {
      // already gone
    }
    if (entry.pending) {
      const pending = entry.pending;
      entry.pending = null;
      clearTimeout(pending.timer);
      pending.reject(new Error('helper stopped'));
    }
  }

  async function ensureReady() {
    if (!state.ready) {
      state.ready = (async () => {
        if (platform === 'darwin') await ensureMacHelper();
        else if (platform === 'win32') await ensureWindowsHelper();
        else state.command = null;
      })().catch((error) => {
        state.ready = null;
        logger.warn?.(`[maki] native input helper unavailable: ${error.message}`);
        throw error;
      });
    }
    return state.ready;
  }

  async function run(request, { timeoutMs = 30000 } = {}) {
    try {
      await ensureReady();
    } catch (error) {
      return { outcome: 'unavailable', detail: error.message };
    }
    if (!state.command) return { outcome: 'unavailable', detail: `unsupported platform ${platform}` };
    if (platform === 'win32') {
      try {
        return await runWindows(request, timeoutMs);
      } catch (error) {
        return { outcome: 'unknown', detail: error.message };
      }
    }
    try {
      const result = await spawnCollect(state.command, state.args, JSON.stringify(request), {
        timeoutMs,
        spawnImpl,
      });
      const parsed = parseHelperReply(result.stdout);
      if (parsed) return parsed;
      return {
        outcome: 'unavailable',
        detail: String(result.stderr || result.stdout || `helper exit ${result.code}`).slice(-240),
      };
    } catch (error) {
      return { outcome: 'unknown', detail: error.message };
    }
  }

  return { ensureReady, run, stop, platform };
}

const ALLOWED_STEP_OUTCOMES = new Set(['ok', 'pressed', 'changed', 'permission', 'screen-permission', 'unavailable', 'unknown']);

function normalizeOutcome(value, fallback = 'unknown') {
  const outcome = String(value || '').trim();
  return ALLOWED_STEP_OUTCOMES.has(outcome) ? outcome : fallback;
}

function createDesktopExecutor({ gateway, overlay, native, logger = console, pollMs = 500, onState } = {}) {
  const state = {
    delivering: false,
    cancelling: false,
    timer: null,
    stopped: true,
    action: null,
    step: 0,
    total: 0,
    label: '',
  };

  function publish() {
    if (typeof onState !== 'function') return;
    try {
      onState({
        delivering: state.delivering,
        label: state.label,
        step: state.step,
        total: state.total,
      });
    } catch {
      // UI listeners must never break delivery
    }
  }

  async function finish(actionId, token, outcome, stepsDone, observation) {
    const params = { id: actionId, token, outcome };
    if (stepsDone !== undefined && stepsDone !== null) params.stepsDone = stepsDone;
    if (observation) params.observation = String(observation).slice(0, 3000);
    try {
      const receipt = await gateway.call('resident.desktop.finish', params);
      if (!receipt?.accepted) logger.warn?.('[maki] desktop receipt was not accepted');
    } catch (error) {
      logger.warn?.(`[maki] desktop finish failed: ${error.message}`);
    }
  }

  async function deliverSingle(action, token) {
    const result = await native.run({
      action: 'press_control',
      bundle: action.bundle,
      label: action.label,
    });
    const outcome = normalizeOutcome(result?.outcome, 'unavailable');
    const mapped = outcome === 'ok' ? 'pressed' : outcome;
    await finish(action.id, token, mapped, null, null);
  }

  async function deliverSequence(action, token, steps) {
    let stepsDone = 0;
    let observation = null;
    let outcome = 'pressed';
    for (let index = 0; index < steps.length; index += 1) {
      if (state.cancelling) {
        outcome = 'changed';
        break;
      }
      let active = false;
      try {
        const check = await gateway.call('resident.desktop.active', { id: action.id, token });
        active = Boolean(check?.active);
      } catch {
        active = false;
      }
      if (!active) {
        outcome = 'changed';
        break;
      }
      const step = steps[index];
      state.step = index + 1;
      state.label = stepLabel(step);
      publish();

      if (step.action === 'move' || step.action === 'click') {
        const x = Number(step.x);
        const y = Number(step.y);
        if (overlay?.moveCursor) {
          await overlay.moveCursor(x, y, { duration: clamp(180, 560, Math.hypot(x, y) * 0.25) }).catch(() => {});
        }
        if (step.action === 'click' && overlay?.clickRipple) {
          overlay.clickRipple(x, y);
        }
      }

      const request = { ...step, bundle: action.bundle };
      const result = await native.run(request, { timeoutMs: 12000 });
      const stepOutcome = normalizeOutcome(result?.outcome, 'unknown');
      if (stepOutcome === 'ok' || stepOutcome === 'pressed') {
        stepsDone += 1;
        if (step.action === 'read' && typeof result?.observation === 'string') {
          observation = result.observation;
        }
        if (index < steps.length - 1) await sleep(55);
      } else {
        outcome = stepOutcome === 'unknown' ? 'unknown' : stepOutcome;
        break;
      }
    }
    await finish(action.id, token, outcome, stepsDone, observation);
    return outcome;
  }

  async function deliver(action) {
    if (!action || state.delivering) return;
    state.delivering = true;
    state.cancelling = false;
    state.action = action;
    state.step = 0;
    state.total = Array.isArray(action.steps) ? action.steps.length : 0;
    state.label = Array.isArray(action.steps) && action.steps[0] ? stepLabel(action.steps[0]) : (action.label || 'the desktop');
    publish();
    let token = null;
    try {
      const claimed = await gateway.call('resident.desktop.claim', { id: action.id });
      token = claimed?.token || null;
      if (!token) return;
      if (Array.isArray(action.steps)) {
        await deliverSequence(action, token, action.steps);
      } else {
        await deliverSingle(action, token);
      }
    } catch (error) {
      logger.warn?.(`[maki] desktop action failed: ${error.message}`);
      if (token) await finish(action.id, token, 'unknown', 0, null);
    } finally {
      state.delivering = false;
      state.cancelling = false;
      state.action = null;
      state.step = 0;
      state.total = 0;
      state.label = '';
      publish();
      if (overlay?.hideCursor) overlay.hideCursor();
    }
  }

  async function tick() {
    if (state.stopped || state.delivering) return;
    try {
      const pending = await gateway.call('resident.desktop.pending', {});
      const actions = Array.isArray(pending?.actions) ? pending.actions : [];
      if (actions.length) await deliver(actions[0]);
    } catch {
      // offline or no turn; retry on the next poll
    }
  }

  function start() {
    if (!state.stopped) return;
    state.stopped = false;
    const loop = async () => {
      if (state.stopped) return;
      await tick();
      if (!state.stopped) state.timer = setTimeout(loop, pollMs);
    };
    loop();
  }

  function stop() {
    state.stopped = true;
    if (state.timer) clearTimeout(state.timer);
    state.timer = null;
  }

  function cancel() {
    state.cancelling = true;
    if (overlay?.stop) overlay.stop();
  }

  return { start, stop, tick, deliver, cancel, state };
}

function stepLabel(step) {
  switch (step?.action) {
    case 'open': return 'opening the app';
    case 'navigate': return 'opening the link';
    case 'key': return `pressing ${step.key || 'a key'}`;
    case 'type': return 'typing';
    case 'click': return 'clicking';
    case 'move': return 'moving the pointer';
    case 'scroll': return 'scrolling';
    case 'read': return 'reading the window';
    default: return String(step?.action || 'acting');
  }
}

function clamp(minimum, maximum, value) {
  return Math.max(minimum, Math.min(maximum, Number.isFinite(value) ? value : minimum));
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

module.exports = {
  createDesktopExecutor,
  createNativeBridge,
  parseHelperReply,
  spawnCollect,
  stepLabel,
};
