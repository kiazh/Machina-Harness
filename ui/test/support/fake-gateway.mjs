// Minimal JSON-RPC worker used by gateway-restart.test.ts. Records each
// process PID and answers initialize/shutdown/echo over stdio so tests can
// prove a planned restart stops the old process before spawning a new one.
import { appendFileSync } from "node:fs";
import process from "node:process";
import { createInterface } from "node:readline";
import { setTimeout } from "node:timers";

const pidFile = process.argv[2];
if (pidFile) appendFileSync(pidFile, `${process.pid}\n`);

function write(frame) {
	process.stdout.write(`${JSON.stringify(frame)}\n`);
}

const rl = createInterface({ input: process.stdin });
rl.on("line", (line) => {
	let message;
	try {
		message = JSON.parse(line);
	} catch {
		return;
	}
	if (message.method === "initialize") {
		write({ jsonrpc: "2.0", id: message.id, result: { pid: process.pid, version: "fake" } });
	} else if (message.method === "shutdown") {
		write({ jsonrpc: "2.0", id: message.id, result: {} });
		setTimeout(() => process.exit(0), 10);
	} else if (message.method === "pid") {
		write({ jsonrpc: "2.0", id: message.id, result: process.pid });
	} else {
		write({ jsonrpc: "2.0", id: message.id, result: { echo: message.params ?? {} } });
	}
});
