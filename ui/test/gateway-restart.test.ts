// Planned in-place gateway restart: one confirmed stop -> one fresh spawn,
// no duplicate/orphan process, and no unexpected-exit callbacks.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { GatewayClient } from "../src/gateway.ts";

const worker = new URL("./support/fake-gateway.mjs", import.meta.url).pathname;

function alive(pid: number): boolean {
	try {
		process.kill(pid, 0);
		return true;
	} catch {
		return false;
	}
}

async function waitDead(pid: number): Promise<void> {
	const deadline = Date.now() + 2_000;
	while (alive(pid) && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 20));
	assert.equal(alive(pid), false, `old gateway pid ${pid} must be gone`);
}

test("restart stops the old gateway before spawning exactly one replacement", { timeout: 20_000 }, async () => {
	const dir = await mkdtemp(join(tmpdir(), "machina-gateway-restart-"));
	const pidFile = join(dir, "pids.txt");
	let exits = 0;
	let unexpected = 0;
	const client = new GatewayClient({
		python: process.execPath,
		args: [worker, pidFile],
		cwd: dir,
		token: `restart-${randomUUID()}`,
	});
	client.onExit = () => { exits += 1; };
	client.onUnexpectedExit = () => { unexpected += 1; };
	try {
		client.start();
		const first = await client.request<{ pid: number }>("initialize", {}, 5_000);
		assert.equal(first.pid, client.pid);

		const restart = client.restart();
		assert.equal(client.restart(), restart, "concurrent restart callers share one single-flight operation");
		await restart;
		const second = await client.request<{ pid: number }>("initialize", {}, 5_000);
		assert.notEqual(second.pid, first.pid, "replacement gateway is a fresh process");
		assert.equal(second.pid, client.pid);
		await waitDead(first.pid);
		assert.deepEqual(await client.request("pid"), second.pid);
		assert.equal(exits, 0, "planned restart must not fire onExit");
		assert.equal(unexpected, 0, "planned restart must not fire onUnexpectedExit");

		const pids = (await readFile(pidFile, "utf8")).trim().split("\n").map(Number);
		assert.equal(pids.length, 2, "exactly two gateway processes were ever spawned");
		assert.deepEqual(new Set(pids).size, 2);
	} finally {
		await client.stop().catch(() => {});
		await rm(dir, { recursive: true, force: true });
	}
});

test("stop after a restart retires the replacement without extra spawns", { timeout: 20_000 }, async () => {
	const dir = await mkdtemp(join(tmpdir(), "machina-gateway-restart-stop-"));
	const pidFile = join(dir, "pids.txt");
	const client = new GatewayClient({
		python: process.execPath,
		args: [worker, pidFile],
		cwd: dir,
		token: `restart-${randomUUID()}`,
	});
	try {
		client.start();
		const first = await client.request<{ pid: number }>("initialize", {}, 5_000);
		await client.restart();
		const second = await client.request<{ pid: number }>("initialize", {}, 5_000);
		await client.stop();
		await waitDead(first.pid);
		await waitDead(second.pid);
		const pids = (await readFile(pidFile, "utf8")).trim().split("\n").map(Number);
		assert.equal(pids.length, 2);
	} finally {
		await client.stop().catch(() => {});
		await rm(dir, { recursive: true, force: true });
	}
});
