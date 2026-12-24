import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { EventEmitter } from 'node:events';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { createVoiceManager, VOICE_ACCELERATOR } = require('../lib/voice.js');

function fakeBuild(command, args) {
  if (command.includes('swiftc')) {
    const binary = args[args.length - 1];
    fs.mkdirSync(path.dirname(binary), { recursive: true });
    fs.writeFileSync(binary, 'x'.repeat(20_000));
  }
  return Promise.resolve({ code: 0, stdout: '', stderr: '' });
}

function fakeOpen({ autoDone = false, transcript = 'hello maki' } = {}) {
  const captured = {};
  const spawnImpl = (command, args) => {
    if (command === '/usr/bin/open') {
      captured.command = command;
      captured.args = args;
      const out = args[args.indexOf('--out') + 1];
      const stop = args[args.indexOf('--stop') + 1];
      captured.out = out;
      captured.stop = stop;
      fs.mkdirSync(path.dirname(out), { recursive: true });
      fs.writeFileSync(out, JSON.stringify({ state: 'listening', transcript: '' }));
      if (autoDone) {
        setTimeout(() => {
          fs.writeFileSync(out, JSON.stringify({ state: 'done', transcript }));
        }, 80);
      }
    }
    const child = new EventEmitter();
    child.killed = false;
    child.kill = () => { child.killed = true; };
    return child;
  };
  return { captured, spawnImpl };
}

test('voice manager reports unsupported platforms without spawning', async () => {
  const results = [];
  const manager = createVoiceManager({
    platform: 'linux',
    sourceRoot: '/tmp/none',
    env: { MACHINA_HOME: os.tmpdir() },
    onComplete: (result) => results.push(result),
  });
  assert.equal(manager.supported, false);
  assert.equal(manager.accelerator, VOICE_ACCELERATOR);
  await manager.start();
  assert.equal(results.length, 1);
  assert.equal(results[0].error, 'Voice input is not available on this platform.');
});

test('macOS voice session streams transcript and completes on final result', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'maki-voice-'));
  const { captured, spawnImpl } = fakeOpen({ autoDone: true, transcript: 'draw a fox' });
  const states = [];
  let resolveDone;
  const done = new Promise((resolve) => { resolveDone = resolve; });
  const manager = createVoiceManager({
    platform: 'darwin',
    sourceRoot: '/opt/maki',
    env: { MACHINA_HOME: home },
    build: fakeBuild,
    spawnImpl,
    onChange: (state) => states.push(state),
    onComplete: (result) => resolveDone(result),
  });
  await manager.start();
  const result = await done;
  assert.equal(captured.command, '/usr/bin/open');
  assert.ok(captured.args.some((arg) => arg.endsWith('MakiVoice.app')));
  assert.ok(captured.args.includes('--out'));
  assert.equal(result.transcript, 'draw a fox');
  assert.equal(result.error, '');
  assert.equal(manager.isActive(), false);
  assert.ok(states.some((state) => state.active && state.starting));
  assert.ok(states.some((state) => state.transcript === 'draw a fox' || state.active));
  const plist = fs.readFileSync(path.join(home, 'maki-bin', 'MakiVoice.app', 'Contents', 'Info.plist'), 'utf8');
  assert.match(plist, /NSMicrophoneUsageDescription/);
  assert.match(plist, /NSSpeechRecognitionUsageDescription/);
  fs.rmSync(home, { recursive: true, force: true });
});

test('stopping a live macOS voice session writes the stop flag and finishes on done', async () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'maki-voice-'));
  const { captured, spawnImpl } = fakeOpen({ autoDone: false });
  let resolveDone;
  const done = new Promise((resolve) => { resolveDone = resolve; });
  const manager = createVoiceManager({
    platform: 'darwin',
    sourceRoot: '/opt/maki',
    env: { MACHINA_HOME: home },
    build: fakeBuild,
    spawnImpl,
    onComplete: (result) => resolveDone(result),
  });
  await manager.start();
  for (let i = 0; i < 40 && !captured.out; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  assert.ok(captured.stop, 'helper launch carries a stop flag path');
  const stopped = manager.stop();
  assert.equal(stopped.finishing, true);
  assert.equal(fs.existsSync(captured.stop), true);
  fs.writeFileSync(captured.out, JSON.stringify({ state: 'done', transcript: 'stopped early' }));
  const result = await done;
  assert.equal(result.transcript, 'stopped early');
  assert.equal(manager.isActive(), false);
  fs.rmSync(home, { recursive: true, force: true });
});
