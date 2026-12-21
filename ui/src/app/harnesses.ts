// Live Harnesses controller: one coalesced refresh feeding Activity’s
// combined Fleet panel from interop.list (detected/tracked harnesses, run deadline),
// fleet.overview (ACP discovery + live ACP sessions) and interop.jobs
// (background harness runs across sessions), plus immediate `harness.job`
// event application. Actions reuse the existing gateway RPC contracts; the
// page asks for explicit confirmation/prompt values before calling them.

import {
	canonicalHarnessKey,
	buildHarnessRows,
	type HarnessActionHandlers,
	type HarnessActionOutcome,
	type HarnessJobView,
	type HarnessSnapshot,
} from "../harnesses.ts";
import { isFleetOverview, type FleetOverview } from "../fleet.ts";
import type { HarnessListResult, InteropActionResult } from "../protocol.ts";
import type { ScreenView } from "./contracts.ts";

export const MAX_RETAINED_HARNESS_JOBS = 64;

interface HarnessBackgroundStart {
	background: true;
	status: string;
	jobId: string;
	platform: string;
	timeout: number;
}

interface AcpConnectResult {
	session?: { id?: string; agent?: string };
	machinaSessionId?: string;
}

/** Focused host seam for the harnesses controller (implemented by App). */
export interface HarnessesControllerHost {
	request<T>(method: string, params?: Record<string, unknown>): Promise<T>;
	currentSessionId(): string | undefined;
	screen(): ScreenView;
	/** True while Activity is showing the combined Fleet tab (polling/fencing). */
	visible(): boolean;
	isExiting(): boolean;
	openFamily(sessionId: string): Promise<void>;
	closeScreen(): void;
	requestRender(): void;
}

function message(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

function isHarnessListResult(value: unknown): value is HarnessListResult {
	if (!value || typeof value !== "object") return false;
	return Array.isArray((value as { harnesses?: unknown }).harnesses);
}

function normalizeJob(raw: unknown): HarnessJobView | undefined {
	if (!raw || typeof raw !== "object") return undefined;
	const job = raw as Partial<HarnessJobView>;
	if (typeof job.id !== "string" || !job.id) return undefined;
	return {
		id: job.id,
		owner_session_id: String(job.owner_session_id ?? ""),
		session_id: String(job.session_id ?? ""),
		platform: String(job.platform ?? ""),
		task: String(job.task ?? ""),
		status: String(job.status ?? "unknown"),
		needs_input: Boolean(job.needs_input),
		started_at: typeof job.started_at === "string" ? job.started_at : null,
		ended_at: typeof job.ended_at === "string" ? job.ended_at : null,
		exit_code: typeof job.exit_code === "number" ? job.exit_code : null,
		command: Array.isArray(job.command) ? job.command.map(String) : [],
		stdout: String(job.stdout ?? ""),
		stderr: String(job.stderr ?? ""),
		error: String(job.error ?? ""),
		progress: Array.isArray(job.progress) ? job.progress.map(String) : [],
		timeout: typeof job.timeout === "number" && Number.isFinite(job.timeout) ? job.timeout : undefined,
	};
}

function interopOutcome(result: InteropActionResult): HarnessActionOutcome {
	const detail = result.verify?.detail;
	const suffix = detail
		? ` · ${result.verify?.ok ? "verified" : "not verified"}: ${detail}`
		: "";
	return {
		ok: Boolean(result.ok),
		message: `${result.message || (result.ok ? "Done." : "Action was not completed.")}${suffix}`,
	};
}

export class HarnessesController implements HarnessActionHandlers {
	private readonly host: HarnessesControllerHost;
	private interop: HarnessListResult | undefined;
	private fleet: FleetOverview | undefined;
	private jobs = new Map<string, HarnessJobView>();
	/** Job ids updated by `harness.job` while an interop.jobs request is in flight. */
	private jobsTouchedDuringRefresh: Set<string> | undefined;
	private loading = true;
	private stale = false;
	private error = "";
	private updatedAt = "";
	private refreshing = false;
	private pendingRefresh = false;
	private disposed = false;

	constructor(host: HarnessesControllerHost) {
		this.host = host;
	}

	snapshot(): HarnessSnapshot {
		return {
			loading: this.loading,
			stale: this.stale,
			error: this.error || undefined,
			updatedAt: this.updatedAt || undefined,
			interop: this.interop,
			fleet: this.fleet,
			jobs: [...this.jobs.values()],
		};
	}

	/** Coalesced post-action refresh; only the visible Fleet tab polls. */
	requestRefresh(): void {
		if (this.disposed || this.host.isExiting()) return;
		if (!this.host.visible()) return;
		if (this.refreshing) {
			this.pendingRefresh = true;
			return;
		}
		void this.refresh();
	}

	async refresh(): Promise<void> {
		if (this.disposed || this.host.isExiting() || !this.host.visible()) return;
		if (this.refreshing) {
			this.pendingRefresh = true;
			return;
		}
		this.refreshing = true;
		this.jobsTouchedDuringRefresh = new Set<string>();
		try {
			const [interopResult, fleetResult, jobsResult] = await Promise.allSettled([
				this.host.request<HarnessListResult>("interop.list"),
				this.host.request<FleetOverview>("fleet.overview"),
				// No sessionId: show what every harness is doing across all chats.
				this.host.request<{ jobs?: HarnessJobView[] }>("interop.jobs", {}),
			]);
			if (this.disposed || this.host.isExiting() || !this.host.visible()) return;
			const errors: string[] = [];
			let succeeded = 0;

			if (interopResult.status === "fulfilled") {
				if (isHarnessListResult(interopResult.value)) {
					this.interop = interopResult.value;
					succeeded += 1;
				} else {
					errors.push("interop.list returned an invalid payload");
				}
			} else {
				errors.push(`interop.list: ${message(interopResult.reason)}`);
			}

			if (fleetResult.status === "fulfilled") {
				if (isFleetOverview(fleetResult.value)) {
					this.fleet = fleetResult.value;
					succeeded += 1;
				} else {
					errors.push("fleet.overview returned an invalid payload");
				}
			} else {
				errors.push(`fleet.overview: ${message(fleetResult.reason)}`);
			}

			if (jobsResult.status === "fulfilled") {
				const rawJobs = (jobsResult.value as { jobs?: unknown } | null)?.jobs;
				if (Array.isArray(rawJobs)) {
					this.applyServerJobs(rawJobs);
					succeeded += 1;
				} else {
					errors.push("interop.jobs returned an invalid payload");
				}
			} else {
				errors.push(`interop.jobs: ${message(jobsResult.reason)}`);
			}

			this.loading = false;
			this.error = errors.join("; ");
			this.stale = errors.length > 0;
			if (succeeded > 0) {
				this.updatedAt = new Date().toLocaleTimeString("en-US", {
					hour12: false,
					hour: "2-digit",
					minute: "2-digit",
					second: "2-digit",
				});
			}
			this.host.requestRender();
		} finally {
			this.jobsTouchedDuringRefresh = undefined;
			this.refreshing = false;
			if (
				this.pendingRefresh
				&& !this.disposed
				&& !this.host.isExiting()
				&& this.host.visible()
			) {
				this.pendingRefresh = false;
				void this.refresh();
			} else {
				this.pendingRefresh = false;
			}
		}
	}

	private applyServerJobs(rawJobs: unknown[]): void {
		const touched = this.jobsTouchedDuringRefresh;
		const next = new Map<string, HarnessJobView>();
		for (const raw of rawJobs) {
			const job = normalizeJob(raw);
			if (!job) continue;
			const local = touched?.has(job.id) ? this.jobs.get(job.id) : undefined;
			next.set(job.id, local ?? job);
		}
		if (touched) {
			for (const id of touched) {
				const local = this.jobs.get(id);
				if (local && !next.has(id)) next.set(id, local);
			}
		}
		this.jobs = next;
		this.enforceJobCap();
	}

	/** Apply a live `harness.job` event without waiting for the next poll. */
	setJob(job: HarnessJobView): void {
		if (this.disposed) return;
		const normalized = normalizeJob(job);
		if (!normalized) return;
		this.jobs.set(normalized.id, normalized);
		this.jobsTouchedDuringRefresh?.add(normalized.id);
		this.enforceJobCap();
		if (this.host.visible() && !this.host.isExiting()) this.host.requestRender();
	}

	private enforceJobCap(): void {
		if (this.jobs.size <= MAX_RETAINED_HARNESS_JOBS) return;
		for (const [id, candidate] of this.jobs) {
			if (this.jobs.size <= MAX_RETAINED_HARNESS_JOBS) break;
			if (candidate.status === "running") continue;
			this.jobs.delete(id);
		}
	}

	dispose(): void {
		this.disposed = true;
		this.pendingRefresh = false;
	}

	private labelFor(harnessKey: string): string {
		const key = canonicalHarnessKey(harnessKey);
		const row = buildHarnessRows(this.snapshot()).find((item) => item.key === key);
		return row?.label ?? harnessKey;
	}

	private async guard(
		label: string,
		action: () => Promise<HarnessActionOutcome>,
	): Promise<HarnessActionOutcome> {
		try {
			return await action();
		} catch (error) {
			return { ok: false, message: `${label} failed: ${message(error)}` };
		}
	}

	async register(harnessKey: string): Promise<HarnessActionOutcome> {
		return this.guard("Register", async () => {
			const result = await this.host.request<InteropActionResult>("interop.enable", {
				platform: harnessKey,
			});
			this.requestRefresh();
			return interopOutcome(result);
		});
	}

	async unregister(harnessKey: string): Promise<HarnessActionOutcome> {
		return this.guard("Unregister", async () => {
			const result = await this.host.request<InteropActionResult>("interop.disable", {
				platform: harnessKey,
			});
			this.requestRefresh();
			return interopOutcome(result);
		});
	}

	async runTask(harnessKey: string, prompt: string): Promise<HarnessActionOutcome> {
		return this.guard("Run task", async () => {
			const timeout = this.interop?.runTimeoutSeconds;
			if (typeof timeout !== "number" || !Number.isFinite(timeout) || timeout <= 0) {
				return {
					ok: false,
					message: "This gateway does not report its harness run deadline; refusing to start a task the UI could not wait for.",
				};
			}
			const sessionId = this.host.currentSessionId();
			if (!sessionId) {
				return {
					ok: false,
					message: "Open a chat session first; harness runs are background subagents and need a session.",
				};
			}
			const promptText = prompt.trim();
			if (!promptText) return { ok: false, message: "Empty prompt — nothing was run." };
			const started = await this.host.request<HarnessBackgroundStart>("interop.run", {
				platform: harnessKey,
				prompt: promptText,
				timeout,
				background: true,
				sessionId,
			});
			this.requestRefresh();
			return {
				ok: true,
				message: `${this.labelFor(harnessKey)} started in the background (job ${started.jobId}). Live updates appear here; the Activity tab and a completion notice keep the result.`,
			};
		});
	}

	async stopJob(sessionId: string, jobId: string): Promise<HarnessActionOutcome> {
		return this.guard("Stop job", async () => {
			const result = await this.host.request<{ job: HarnessJobView }>("interop.jobs", {
				sessionId,
				stopJobId: jobId,
			});
			if (result?.job) this.setJob(result.job);
			return {
				ok: true,
				message: result?.job?.status === "stopped" ? "Harness run stopped." : "Harness run already ended.",
			};
		});
	}

	async connectAgent(agent: string): Promise<HarnessActionOutcome> {
		return this.guard("Connect ACP", async () => {
			const params: Record<string, unknown> = { agent, permissionMode: "ask" };
			const current = this.host.currentSessionId();
			if (current) params.machinaSessionId = current;
			const result = await this.host.request<AcpConnectResult>("acp.connect", params);
			this.requestRefresh();
			return {
				ok: true,
				message: `Connected ${agent} over ACP · session ${result?.session?.id ?? "started"} (permission mode ask).`,
			};
		});
	}

	async promptAcp(sessionId: string, text: string): Promise<HarnessActionOutcome> {
		return this.guard("Prompt", async () => {
			const promptText = text.trim();
			if (!promptText) return { ok: false, message: "Empty prompt — nothing was sent." };
			const result = await this.host.request<{ queued?: boolean }>("acp.prompt.steer", {
				sessionId,
				text: promptText,
			});
			this.requestRefresh();
			return {
				ok: true,
				message: result?.queued
					? "Steer queued for the next turn boundary."
					: "Prompt started; streamed updates appear live below.",
			};
		});
	}

	async cancelAcp(sessionId: string): Promise<HarnessActionOutcome> {
		return this.guard("Cancel ACP turn", async () => {
			await this.host.request("acp.cancel", { sessionId });
			this.requestRefresh();
			return { ok: true, message: "Cancellation sent to the external agent." };
		});
	}

	async resolveApproval(
		machinaSessionId: string,
		requestId: string,
		verdict: "approved" | "denied",
	): Promise<HarnessActionOutcome> {
		return this.guard(verdict === "approved" ? "Approve" : "Deny", async () => {
			await this.host.request("acp.resolvePermission", {
				machinaSessionId,
				requestId,
				verdict,
				grant: "once",
			});
			this.requestRefresh();
			return {
				ok: true,
				message: `${verdict === "approved" ? "Approved" : "Denied"} ${requestId.slice(0, 8)} (one-shot, broker-bound).`,
			};
		});
	}

	async closeAcp(sessionId: string): Promise<HarnessActionOutcome> {
		return this.guard("Disconnect ACP", async () => {
			await this.host.request("acp.close", { sessionId });
			this.requestRefresh();
			return { ok: true, message: "ACP session disconnected and process torn down." };
		});
	}

	async openSession(sessionId: string): Promise<void> {
		if (this.disposed || this.host.isExiting()) return;
		await this.host.openFamily(sessionId);
		if (this.host.screen() !== "chat") this.host.closeScreen();
	}
}
