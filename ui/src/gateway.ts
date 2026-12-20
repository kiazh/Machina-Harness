// JSON-RPC client for the Python gateway (`python -m machina.gateway`).
//
// JsonRpcChannel is transport-agnostic (feed it lines, give it a writer) so it
// can be unit tested; GatewayClient wires it to a child process over stdio.

import { type ChildProcess, spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { type GatewayEvent, RpcError } from "./protocol.ts";
import { isWorkspaceEvent, type WorkspaceEvent } from "./workspace/protocol.ts";
import { describeError, uiLog } from "./debug.ts";

const log = uiLog.scope("gateway");

type Pending = {
	resolve: (value: unknown) => void;
	reject: (reason: Error) => void;
	timer?: NodeJS.Timeout;
};

export class JsonRpcChannel {
	onEvent?: (event: GatewayEvent) => void;
	/** Workspace notifications (plan §19): a separate family, never turn events. */
	onWorkspaceEvent?: (event: WorkspaceEvent) => void;
	private readonly send: (line: string) => void;
	private readonly pending = new Map<number, Pending>();
	private nextId = 1;
	private closedError: Error | undefined;

	constructor(send: (line: string) => void) {
		this.send = send;
	}

	request<T>(method: string, params: Record<string, unknown> = {}, timeoutMs = 30_000): Promise<T> {
		if (this.closedError) return Promise.reject(this.closedError);
		const id = this.nextId++;
		return new Promise<T>((resolve, reject) => {
			const timer = timeoutMs > 0 ? setTimeout(() => {
				this.pending.delete(id);
				reject(new Error(`gateway did not answer ${method} within ${timeoutMs} ms`));
			}, timeoutMs) : undefined;
			this.pending.set(id, { resolve: (v) => resolve(v as T), reject, timer });
			try {
				this.send(`${JSON.stringify({ jsonrpc: "2.0", id, method, params })}\n`);
			} catch (error) {
				if (timer) clearTimeout(timer);
				this.pending.delete(id);
				reject(error instanceof Error ? error : new Error(String(error)));
			}
		});
	}

	/** Handle one line received from the gateway. Unparseable lines are ignored. */
	handleLine(line: string): void {
		let frame: unknown;
		try {
			frame = JSON.parse(line);
		} catch {
			log.trace("frame.unparseable", { length: line.length });
			return;
		}
		if (typeof frame !== "object" || frame === null) return;
		const message = frame as {
			id?: unknown;
			method?: unknown;
			params?: unknown;
			result?: unknown;
			error?: { code?: unknown; message?: unknown };
		};

		if (message.method === "event") {
			if (message.params && typeof message.params === "object") {
				// Workspace notifications carry no session/turn identity and are
				// routed to their own observer so they can never enter turn
				// bookkeeping with fabricated IDs (plan §19).
				if (isWorkspaceEvent(message.params as { type?: string })) {
					this.onWorkspaceEvent?.(message.params as WorkspaceEvent);
				} else {
					this.onEvent?.(message.params as GatewayEvent);
				}
			}
			return;
		}
		if (typeof message.id !== "number") return;
		const pending = this.pending.get(message.id);
		if (!pending) return;
		this.pending.delete(message.id);
		if (pending.timer) clearTimeout(pending.timer);
		if (message.error) {
			const code = typeof message.error.code === "number" ? message.error.code : -32603;
			pending.reject(new RpcError(code, String(message.error.message ?? "unknown gateway error")));
		} else {
			pending.resolve(message.result);
		}
	}

	/** Reject every in-flight and future request with *error*. */
	close(error: Error): void {
		this.closedError = error;
		for (const { reject, timer } of this.pending.values()) {
			if (timer) clearTimeout(timer);
			reject(error);
		}
		this.pending.clear();
	}
}

export interface GatewayClientOptions {
	/** Python interpreter with Machina installed. */
	python: string;
	cwd?: string;
	env?: NodeJS.ProcessEnv;
	/** Auth token for the gateway (read from MACHINA_GATEWAY_TOKEN by default). */
	token?: string;
	/** Gateway argv override (tests use a tiny JSON-RPC worker script). */
	args?: string[];
}

const STDERR_TAIL_LINES = 40;

export class GatewayClient {
	onEvent?: (event: GatewayEvent) => void;
	/** Workspace notifications (plan §19). */
	onWorkspaceEvent?: (event: WorkspaceEvent) => void;
	/** Called once if the gateway process exits on its own. */
	onExit?: (code: number | null, stderrTail: string[]) => void;
	/**
	 * Called after onExit for an unexpected death. The process supervisor uses
	 * this to relaunch the UI with backoff; App keeps its in-place offline
	 * state for the same exit, so either path is safe.
	 */
	onUnexpectedExit?: (code: number | null, stderrTail: string[]) => void;

	private readonly options: GatewayClientOptions;
	private proc: ChildProcess | undefined;
	private channel: JsonRpcChannel | undefined;
	private readonly stderrTail: string[] = [];
	private stopping = false;
	private stopPromise: Promise<void> | undefined;
	private restartPromise: Promise<void> | undefined;
	private stdoutInterface: ReturnType<typeof createInterface> | undefined;
	private stderrInterface: ReturnType<typeof createInterface> | undefined;

	constructor(options: GatewayClientOptions) {
		this.options = options;
	}

	/** Current gateway child PID (undefined when not running). */
	get pid(): number | undefined {
		return this.proc?.pid;
	}

	start(): void {
		// main.ts starts the gateway before importing the UI to overlap boot;
		// App.start calls this again. A second spawn would orphan the first
		// Python process (and its DB/gateway resources), so start is idempotent.
		if (this.proc) return;
		this.stopping = false;
		this.stopPromise = undefined;
		this.stderrTail.length = 0;
		this.spawnProcess();
	}

	private spawnProcess(): void {
		log.debug("spawn", { python: this.options.python, cwd: this.options.cwd ?? process.cwd() });
		const args = this.options.args ?? ["-m", "machina.gateway"];
		const proc = spawn(this.options.python, args, {
			cwd: this.options.cwd ?? process.cwd(),
			env: { ...process.env, ...this.options.env, PYTHONUNBUFFERED: "1", PYTHONIOENCODING: "utf-8" },
			stdio: ["pipe", "pipe", "pipe"],
			windowsHide: true,
		});
		this.proc = proc;

		const channel = new JsonRpcChannel((line) => {
			if (this.proc !== proc || !proc.stdin || proc.stdin.destroyed) throw new Error("gateway is not running");
			proc.stdin.write(line);
		});
		channel.onEvent = (event) => {
			if (this.proc === proc) this.onEvent?.(event);
		};
		channel.onWorkspaceEvent = (event) => {
			if (this.proc === proc) this.onWorkspaceEvent?.(event);
		};
		this.channel = channel;

		this.stdoutInterface = createInterface({ input: proc.stdout! });
		this.stdoutInterface.on("line", (line) => {
			if (this.proc === proc) channel.handleLine(line);
		});
		this.stderrInterface = createInterface({ input: proc.stderr! });
		this.stderrInterface.on("line", (line) => {
			log.debug("stderr", { line });
			if (this.proc !== proc) return;
			this.stderrTail.push(line);
			if (this.stderrTail.length > STDERR_TAIL_LINES) this.stderrTail.shift();
		});
		proc.stdin?.on("error", () => {}); // EPIPE when the gateway dies; surfaced via 'exit'

		proc.on("error", (error) => {
			if (this.proc !== proc) return;
			log.error("spawn.failed", { error: describeError(error) });
			channel.close(new Error(`could not start the gateway (${this.options.python}): ${error.message}`));
			if (!this.stopping) {
				this.onExit?.(null, this.stderr());
				this.onUnexpectedExit?.(null, this.stderr());
			}
		});
		proc.on("exit", (code) => {
			if (this.proc !== proc) return; // replaced by a planned restart
			log.warn("exit", { code, stopping: this.stopping, tail: this.stderr().slice(-5) });
			channel.close(new Error(`gateway exited (code ${code})`));
			if (!this.stopping) {
				this.onExit?.(code, this.stderr());
				this.onUnexpectedExit?.(code, this.stderr());
			}
		});
	}

	request<T>(method: string, params: Record<string, unknown> = {}, timeoutMs?: number): Promise<T> {
		if (!this.channel) return Promise.reject(new Error("gateway not started"));
		// The gateway rejects every method except `initialize` unless the caller
		// presents the auth token, so attach it to each request when configured.
		const token = this.options.token ?? process.env.MACHINA_GATEWAY_TOKEN;
		const withToken = token ? { ...params, token } : params;
		return this.channel.request<T>(method, withToken, timeoutMs);
	}

	stderr(): string[] {
		return [...this.stderrTail];
	}

	/** Repeated callers observe the same confirmed shutdown outcome. */
	stop(): Promise<void> {
		this.stopPromise ??= (async () => {
			if (this.restartPromise) {
				try { await this.restartPromise; }
				catch { /* failed restart leaves a stopped/broken proc for stop below */ }
			}
			await this.stopProcess(3_000);
		})();
		return this.stopPromise;
	}

	/**
	 * Restart the Python gateway in place. Single-flight: concurrent callers
	 * share one confirmed stop -> fresh spawn sequence, and the old process is
	 * awaited to exit before the replacement starts (no duplicates/orphans).
	 * The planned stop never fires onExit/onUnexpectedExit, so the UI stays open.
	 */
	restart(): Promise<void> {
		this.restartPromise ??= (async () => {
			log.info("restart", { previousPid: this.proc?.pid ?? null });
			await this.stopProcess(12_000);
			this.channel = undefined;
			this.start();
			log.info("restart.spawned", { pid: this.pid ?? null });
		})().finally(() => {
			this.restartPromise = undefined;
		});
		return this.restartPromise;
	}

	private async stopProcess(gracefulWaitMs: number): Promise<void> {
		const proc = this.proc;
		if (!proc) return;
		this.stopping = true;
		// Failed spawns have no PID and emit "error" without "exit".
		if (proc.pid === undefined) {
			this.proc = undefined;
			this.stdoutInterface?.close();
			this.stderrInterface?.close();
			this.channel?.close(new Error("gateway stopped"));
			return;
		}
		log.debug("stop", { pid: proc.pid });
		let hasExited = proc.exitCode !== null || proc.signalCode !== null;
		const exited = new Promise<void>((resolve) => {
			if (hasExited) resolve();
			else proc.once("exit", () => { hasExited = true; resolve(); });
		});
		const waitForExit = async (milliseconds: number): Promise<boolean> => {
			if (hasExited) return true;
			let timer: NodeJS.Timeout | undefined;
			try {
				return await Promise.race([
					exited.then(() => true),
					new Promise<false>((resolve) => { timer = setTimeout(() => resolve(false), milliseconds); }),
				]);
			} finally {
				if (timer) clearTimeout(timer);
			}
		};
		try {
			if (!hasExited) {
				try { await this.request("shutdown", {}, 2_000); }
				catch { /* unresponsive: escalate below */ }
				proc.stdin?.end();
				if (!(await waitForExit(gracefulWaitMs))) {
					proc.kill("SIGTERM");
					if (!(await waitForExit(3_000))) {
						proc.kill("SIGKILL");
						if (!(await waitForExit(3_000))) throw new Error("gateway termination could not be confirmed");
					}
				}
			}
			this.proc = undefined;
		} finally {
			this.stdoutInterface?.close();
			this.stderrInterface?.close();
			this.channel?.close(new Error("gateway stopped"));
		}
	}
}
