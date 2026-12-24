'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');

class GatewayError extends Error {
  constructor(message, { status = 0, kind = 'rpc' } = {}) {
    super(message);
    this.name = 'GatewayError';
    this.status = status;
    this.kind = kind;
  }
}

function homeDirectory(env = process.env) {
  const configured = String(env.MACHINA_HOME || '').trim();
  return path.resolve(configured || path.join(os.homedir(), '.machina'));
}

function notchTokenPath(env = process.env) {
  const override = String(env.MACHINA_NOTCH_TOKEN_FILE || '').trim();
  if (override) return path.resolve(override);
  return path.join(homeDirectory(env), 'notch.token');
}

function readNotchToken(env = process.env) {
  const direct = String(env.MACHINA_NOTCH_TOKEN || '').trim();
  if (direct) return direct;
  try {
    return fs.readFileSync(notchTokenPath(env), 'utf8').trim() || null;
  } catch {
    return null;
  }
}

function isLoopbackHost(hostname) {
  const value = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '');
  return value === '127.0.0.1' || value === 'localhost' || value === '::1';
}

function validateBaseURL(raw) {
  let url;
  try {
    url = new URL(String(raw || 'http://127.0.0.1:8000'));
  } catch {
    throw new GatewayError('Gateway URL is invalid', { kind: 'config' });
  }
  if (!['http:', 'https:'].includes(url.protocol) || !isLoopbackHost(url.hostname)) {
    throw new GatewayError('Maki only talks to a loopback Machina gateway', { kind: 'config' });
  }
  return url.origin;
}

function createGateway({ env = process.env, fetchImpl = globalThis.fetch, baseURL } = {}) {
  const origin = validateBaseURL(baseURL || env.MACHINA_GATEWAY_URL || 'http://127.0.0.1:8000');
  const timeoutMs = 15000;

  async function request(route, options = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), options.timeoutMs || timeoutMs);
    try {
      return await fetchImpl(`${origin}${route}`, { ...options, signal: controller.signal });
    } catch (error) {
      throw new GatewayError(
        error && error.name === 'AbortError' ? 'The gateway took too long to answer.' : 'Machina is not answering.',
        { kind: 'network' },
      );
    } finally {
      clearTimeout(timer);
    }
  }

  async function health() {
    const response = await request('/health', { method: 'GET', timeoutMs: 2500 });
    if (!response.ok) throw new GatewayError(`Gateway HTTP ${response.status}`, { status: response.status, kind: 'http' });
    return response.json();
  }

  async function call(method, params = {}) {
    const notch = readNotchToken(env);
    const key = String(env.MACHINA_API_KEY || '').trim();
    if (!notch && !key) throw new GatewayError('No local Machina token is available.', { kind: 'auth' });
    const headers = { 'Content-Type': 'application/json' };
    if (notch) headers['X-Machina-Notch'] = notch;
    else headers.Authorization = `Bearer ${key}`;
    const response = await request('/rpc', {
      method: 'POST',
      headers,
      body: JSON.stringify({ method, params }),
    });
    let envelope = null;
    try {
      envelope = await response.json();
    } catch {
      envelope = null;
    }
    if (response.status === 409) {
      throw new GatewayError(envelope?.error?.message || 'Maki is busy.', { status: 409, kind: 'busy' });
    }
    if (response.status === 401 || response.status === 403) {
      throw new GatewayError('The local token was refused.', { status: response.status, kind: 'auth' });
    }
    if (!response.ok) {
      const detail = envelope?.detail || envelope?.error?.message || `Gateway HTTP ${response.status}`;
      throw new GatewayError(String(detail), { status: response.status, kind: 'http' });
    }
    if (envelope?.error) {
      throw new GatewayError(envelope.error.message || 'RPC failed', { kind: 'rpc' });
    }
    if (!Object.prototype.hasOwnProperty.call(envelope || {}, 'result')) {
      throw new GatewayError('Gateway returned an invalid response.', { kind: 'rpc' });
    }
    return envelope.result;
  }

  function findMachinaBinary() {
    const configured = String(env.MACHINA_BIN || '').trim();
    if (configured && fs.existsSync(configured)) return configured;
    const names = process.platform === 'win32' ? ['machina.cmd', 'machina.exe', 'machina'] : ['machina'];
    for (const folder of String(env.PATH || '').split(path.delimiter)) {
      if (!folder) continue;
      for (const name of names) {
        const candidate = path.join(folder, name);
        try {
          if (fs.statSync(candidate).isFile()) return candidate;
        } catch {
          // keep looking
        }
      }
    }
    return null;
  }

  function ensureService() {
    const binary = findMachinaBinary();
    if (!binary) return false;
    try {
      const child = spawn(binary, ['service', 'start', '--port', '8000'], {
        env: { ...process.env, ...env },
        detached: true,
        stdio: 'ignore',
        shell: process.platform === 'win32' && /\.cmd$/i.test(binary),
        windowsHide: true,
      });
      child.unref();
      return true;
    } catch {
      return false;
    }
  }

  return { origin, health, call, ensureService, findMachinaBinary };
}

module.exports = {
  GatewayError,
  createGateway,
  homeDirectory,
  isLoopbackHost,
  notchTokenPath,
  readNotchToken,
  validateBaseURL,
};
