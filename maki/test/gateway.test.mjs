import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const {
  GatewayError,
  createGateway,
  isLoopbackHost,
  readNotchToken,
  validateBaseURL,
} = require('../lib/gateway.js');

test('gateway only accepts loopback endpoints', () => {
  assert.equal(isLoopbackHost('127.0.0.1'), true);
  assert.equal(isLoopbackHost('localhost'), true);
  assert.equal(isLoopbackHost('::1'), true);
  assert.equal(isLoopbackHost('example.com'), false);
  assert.equal(validateBaseURL('http://127.0.0.1:8000/'), 'http://127.0.0.1:8000');
  assert.equal(validateBaseURL('http://localhost:9000'), 'http://localhost:9000');
  assert.throws(() => validateBaseURL('http://192.168.1.2:8000'), GatewayError);
  assert.throws(() => validateBaseURL('not a url'), GatewayError);
});

test('gateway reads an explicit notch token or the home token file', () => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'maki-gateway-'));
  const tokenFile = path.join(directory, 'notch.token');
  fs.writeFileSync(tokenFile, '  local-token-value\n');
  assert.equal(readNotchToken({ MACHINA_HOME: directory }), 'local-token-value');
  assert.equal(readNotchToken({ MACHINA_NOTCH_TOKEN: ' direct ' }), 'direct');
  assert.equal(readNotchToken({ MACHINA_NOTCH_TOKEN_FILE: tokenFile }), 'local-token-value');
  fs.rmSync(directory, { recursive: true, force: true });
});

test('gateway call sends the notch header and decodes results', async () => {
  const calls = [];
  const gateway = createGateway({
    env: { MACHINA_NOTCH_TOKEN: 'secret-token' },
    baseURL: 'http://127.0.0.1:8000',
    fetchImpl: async (url, options) => {
      calls.push({ url, options });
      return new Response(JSON.stringify({ result: { ok: true } }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    },
  });
  const result = await gateway.call('resident.status', { includeApprovals: true });
  assert.deepEqual(result, { ok: true });
  assert.equal(calls[0].url, 'http://127.0.0.1:8000/rpc');
  assert.equal(calls[0].options.headers['X-Machina-Notch'], 'secret-token');
  assert.deepEqual(JSON.parse(calls[0].options.body).params, { includeApprovals: true });
});

test('gateway surfaces busy and auth errors cleanly', async () => {
  const busy = createGateway({
    env: { MACHINA_NOTCH_TOKEN: 't' },
    baseURL: 'http://127.0.0.1:8000',
    fetchImpl: async () => new Response(JSON.stringify({ error: { message: 'busy now' } }), { status: 409 }),
  });
  await assert.rejects(
    () => busy.call('resident.prompt', {}),
    (error) => error instanceof GatewayError && error.kind === 'busy' && error.status === 409,
  );
  const denied = createGateway({
    env: { MACHINA_NOTCH_TOKEN: 't' },
    baseURL: 'http://127.0.0.1:8000',
    fetchImpl: async () => new Response('{}', { status: 403 }),
  });
  await assert.rejects(
    () => denied.call('resident.status', {}),
    (error) => error instanceof GatewayError && error.kind === 'auth' && error.status === 403,
  );
});
