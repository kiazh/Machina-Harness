import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  createDesktopExecutor,
  createNativeBridge,
  parseHelperReply,
  spawnCollect,
  stepLabel,
} = require('../lib/desktop.js');

function fakeChild({ stdout = '', stderr = '', code = 0 } = {}) {
  const child = new EventEmitter();
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.kill = () => {};
  child.stdin = { end: () => {} };
  queueMicrotask(() => {
    if (stdout) child.stdout.emit('data', Buffer.from(stdout));
    if (stderr) child.stderr.emit('data', Buffer.from(stderr));
    child.emit('exit', code);
  });
  return child;
}

test('helper replies tolerate log lines before the JSON payload', () => {
  assert.deepEqual(parseHelperReply('warning\n{"outcome":"ok"}\n'), { outcome: 'ok' });
  assert.equal(parseHelperReply('not json'), null);
  assert.equal(parseHelperReply(''), null);
});

test('spawnCollect returns stdout and exit code from a child process', async () => {
  const result = await spawnCollect(process.execPath, ['-e', 'process.stdout.write("hello")'], '');
  assert.equal(result.code, 0);
  assert.equal(result.stdout, 'hello');
});

test('native bridge reports unsupported platforms as unavailable', async () => {
  const bridge = createNativeBridge({
    platform: 'linux',
    sourceRoot: '/tmp/maki-missing',
    spawnImpl: () => fakeChild(),
  });
  assert.deepEqual(await bridge.run({ action: 'move' }), {
    outcome: 'unavailable',
    detail: 'unsupported platform linux',
  });
});

test('windows helper invokes powershell with the bundled script', async () => {
  let captured = null;
  const bridge = createNativeBridge({
    platform: 'win32',
    sourceRoot: '/opt/maki',
    spawnImpl: (command, args, options) => {
      captured = { command, args, options };
      return fakeChild({ stdout: '{"outcome":"ok"}\n' });
    },
  });
  const result = await bridge.run({ action: 'type', text: 'hello' });
  assert.deepEqual(result, { outcome: 'ok' });
  assert.equal(captured.command, 'powershell.exe');
  assert.ok(captured.args.includes('-File'));
  assert.ok(captured.args.at(-1).endsWith('MakiInput.ps1'));
});

test('step labels stay human and bounded', () => {
  assert.equal(stepLabel({ action: 'open' }), 'opening the app');
  assert.equal(stepLabel({ action: 'click' }), 'clicking');
  assert.equal(stepLabel({ action: 'press' }), 'press');
});

test('desktop executor moves the visible cursor and reports each step', async () => {
  const calls = [];
  const finished = [];
  const nativeRequests = [];
  const gateway = {
    async call(method, params) {
      calls.push([method, params]);
      if (method === 'resident.desktop.claim') return { token: 'token-1' };
      if (method === 'resident.desktop.active') return { active: true };
      if (method === 'resident.desktop.finish') {
        finished.push(params);
        return { accepted: true };
      }
      return {};
    },
  };
  const overlay = {
    events: [],
    async moveCursor(x, y) { this.events.push(['move', x, y]); },
    clickRipple(x, y) { this.events.push(['ripple', x, y]); },
    hideCursor() { this.events.push(['hide']); },
  };
  const native = {
    async run(request) {
      nativeRequests.push(request);
      if (request.action === 'read') return { outcome: 'ok', observation: 'saved' };
      return { outcome: 'ok' };
    },
  };
  const executor = createDesktopExecutor({ gateway, overlay, native, logger: { warn() {} } });
  await executor.deliver({
    id: 'action-1',
    bundle: 'com.example.App',
    label: 'Demo',
    steps: [
      { action: 'move', x: 100, y: 200 },
      { action: 'click', x: 140, y: 240 },
      { action: 'type', text: 'hi' },
      { action: 'read', waitMs: 10 },
    ],
  });
  assert.deepEqual(overlay.events.slice(0, 3), [
    ['move', 100, 200],
    ['move', 140, 240],
    ['ripple', 140, 240],
  ]);
  assert.deepEqual(nativeRequests.map((request) => request.action), [
    'move', 'click', 'type', 'read'
  ]);
  assert.equal(finished.length, 1);
  assert.deepEqual(finished[0], {
    id: 'action-1',
    token: 'token-1',
    outcome: 'pressed',
    stepsDone: 4,
    observation: 'saved',
  });
  assert.ok(calls.some(([method]) => method === 'resident.desktop.active'));
  assert.deepEqual(overlay.events.at(-1), ['hide']);
});

test('desktop executor stops on a changed step and never claims twice', async () => {
  const finished = [];
  const gateway = {
    async call(method, params) {
      if (method === 'resident.desktop.claim') return { token: 't' };
      if (method === 'resident.desktop.active') return { active: true };
      if (method === 'resident.desktop.finish') {
        finished.push(params);
        return { accepted: true };
      }
      return {};
    },
  };
  const native = {
    async run(request) {
      return request.action === 'click' ? { outcome: 'changed' } : { outcome: 'ok' };
    },
  };
  const executor = createDesktopExecutor({
    gateway,
    native,
    overlay: {},
    logger: { warn() {} },
  });
  await executor.deliver({
    id: 'action-2',
    bundle: 'com.example.App',
    label: 'Demo',
    steps: [{ action: 'move', x: 1, y: 2 }, { action: 'click', x: 3, y: 4 }],
  });
  assert.equal(finished.length, 1);
  assert.equal(finished[0].outcome, 'changed');
  assert.equal(finished[0].stepsDone, 1);
});
