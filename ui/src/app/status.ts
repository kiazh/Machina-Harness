// Activity/status controller: the live status snapshot, its background
// refresh, Activity inspection, the command-strip activity count, and the
// shell screen stack (Activity is the left tab of that strip).
//
// Interface invariants:
// - The shell screen still lives in App; this controller reads and writes it
//   through StatusHost, so there is exactly one view state.
// - refresh() keeps the original 3s screen timer cadence, the in-flight guard,
//   the 15s slow-source window, and the bounded lists (24 jobs/tools, 40
//   sessions, 20 progress lines).
// - inspectActivity() keeps the same queue-version fence and the same dialog
//   choices; it never sends a fix or resolves an approval.
// - dispose() is the teardown both exit and gateway-loss call: timer first,
//   then both pages.
import { truncateToWidth } from "@earendil-works/pi-tui";
import { activityEmptyGuidance, type ShellJob, type SteeringItem } from "../activity.ts";
import type { NavSnapshot, NavView } from "../components/NavBar.ts";
import { OutputViewer, type OutputRecord } from "../components/OutputViewer.ts";
import type { StatusRow, StatusSnapshot } from "../components/StatusPage.ts";
import { sanitizeDisplay } from "../design/text.ts";
import type { InteropStatusResult, MCPServerView, SessionListResult } from "../protocol.ts";
import type { ScreenView, StatusHost } from "./contracts.ts";
import {
	type HarnessJobView,
	type RsiProposalView,
	type RsiRevisionView,
	statusAgentRows,
	statusHarnessJobRows,
	statusRsiProposalRows,
	statusRsiVersionRows,
	statusSessionRows,
	statusShellRows,
	statusToolRows,
} from "./statusRows.ts";

export type { HarnessJobView } from "./statusRows.ts";

/**
 * Retained harness-job rows. The gateway only reports jobs for the visible
 * session, but a long-lived Activity tab sees a new run every few minutes;
 * finished runs must not accumulate for the life of the process.
 */
export const MAX_RETAINED_HARNESS_JOBS = 64;

export class StatusController {
	private readonly host: StatusHost;
	private refreshing = false;
	private harnesses: StatusRow[] = [];
	private readonly harnessJobs = new Map<string, HarnessJobView>();
	private mcp: StatusRow[] = [];
	private sessions: StatusRow[] = [];
	private rsiProposals: RsiProposalView[] = [];
	private rsiRevisions: RsiRevisionView[] = [];
	private rsiCurrentRevision: number | undefined;
	private defaultPending = false;
	private slowRefreshAt = 0;
	private updatedAt = "";
	private error = "";
	private timer: ReturnType<typeof setInterval> | undefined;

	constructor(host: StatusHost) {
		this.host = host;
	}

	/** Open the full-page live status tab (also `/activity`). */
	openStatus(): void {
		this.openScreen("status");
	}

	/** Open Activity directly on the RSI proposals (or Versions) section. */
	openRsi(section: "rsi" | "versions" = "rsi"): void {
		this.openScreen("status");
		this.host.statusPage().setFilter(section);
		void this.refresh();
	}

	/**
	 * Open the per-prompt Changes screen. Changes always belong to the open
	 * chat: with no chat there is nothing to review, and browsing another
	 * chat's work from here would misattribute it.
	 */
	openChanges(): void {
		this.openScreen("changes");
	}

	/** Command-strip click: switch screens without changing the app's key map. */
	selectNav(view: NavView): void {
		if (this.host.quickOpenActive()) return;
		// A visible dialog owns the screen; one hidden by the dock does not.
		if (this.host.hasVisibleDialog()) return;
		if (view === "chat") {
			if (this.host.screen() !== "chat") this.closeScreen();
			if (this.host.turnSession.approvalDialogCount()) this.host.showApprovalDock();
			else this.host.focusChat();
			return;
		}
		if (view === "activity") {
			this.openStatus();
			return;
		}
		this.openChanges();
	}

	private navActivityCount(): number {
		const runningJobs = this.host.activity.runningJobCount();
		const agents = this.host.familyRows().filter(row => !row.main && row.running).length;
		return runningJobs + agents + this.host.activity.queuedCount();
	}

	navSnapshot(): NavSnapshot {
		const project = (this.host.footer.cwd || "")
			.replace(/[\\/]+$/, "")
			.split(/[\\/]/)
			.pop() ?? "";
		const screen = this.host.screen();
		return {
			view: screen === "status" ? "activity" : screen,
			title: this.host.current()?.title ?? "",
			project,
			branch: this.host.footer.branch,
			model: this.host.footer.model,
			status: this.host.footer.status,
			activityCount: this.navActivityCount(),
			changeCount: this.host.changesCount(),
		};
	}

	snapshot(): StatusSnapshot {
		const family = this.host.familyRows();
		const titles = new Map(family.map((row) => [row.session.id, row.session.title || row.session.id]));
		const current = this.host.current();
		if (current && !titles.has(current.id)) titles.set(current.id, current.title || current.id);
		const agents = statusAgentRows(
			family,
			this.host.turnSession,
			(sessionId) => this.host.activity.queue(sessionId).length,
		);
		const shells = statusShellRows(this.host.activity.allJobs(), titles);
		const tools = statusToolRows(this.host.activity.allTools(24), titles);
		const queued = this.host.activity.queuedCount() + family.reduce(
			(total, row) => total + this.host.turnSession.queuedSteering(row.session.id).length,
			0,
		);
		return {
			agents,
			sessions: this.sessions,
			harnesses: [...this.harnesses, ...statusHarnessJobRows(this.harnessJobs.values(), family, current?.id)],
			shells,
			tools,
			mcp: this.mcp,
			rsi: statusRsiProposalRows(this.rsiProposals),
			versions: statusRsiVersionRows(this.rsiRevisions, this.rsiCurrentRevision),
			queued,
			approvals: this.host.turnSession.approvalDialogCount(),
			updatedAt: this.updatedAt,
			error: this.error,
		};
	}

	/** The small slice the chat rail renders each frame. */
	sidebarState(): { mcp: StatusRow[]; queued: number; approvals: number } {
		return {
			mcp: this.mcp,
			queued: this.host.activity.queuedCount(),
			approvals: this.host.turnSession.approvalDialogCount(),
		};
	}

	/** Slow data for the chat rail; never steals the status page's refresh. */
	async refreshSidebar(): Promise<void> {
		if (this.host.screen() !== "chat" || this.refreshing) return;
		await this.refresh(true);
	}

	async refresh(allowChat = false): Promise<void> {
		const screen = this.host.screen();
		if ((screen !== "status" && !(allowChat && screen === "chat")) || this.refreshing) return;
		this.refreshing = true;
		const sessionId = this.host.current()?.id;
		const slow = Date.now() - this.slowRefreshAt >= 15_000;
		if (slow) this.slowRefreshAt = Date.now();
		try {
			const [interop, mcp, jobs, harnessJobs, steering, sessionsResult, rsi] = await Promise.allSettled([
				slow ? this.host.request<InteropStatusResult>("interop.status") : Promise.resolve(null),
				slow ? this.host.request<{ servers?: MCPServerView[] }>("mcp.list") : Promise.resolve(null),
				sessionId
					? this.host.request<{ jobs?: ShellJob[] }>("shell.jobs", { sessionId })
					: Promise.resolve({ jobs: [] }),
				sessionId
					? this.host.request<{ jobs?: HarnessJobView[] }>("interop.jobs", { sessionId })
					: Promise.resolve({ jobs: [] }),
				sessionId
					? this.host.request<{ items?: SteeringItem[] }>("prompt.steering", { sessionId })
					: Promise.resolve({ items: [] }),
				// Fetch a wider window so hidden worker/archived rows cannot
				// crowd user chats out of the visible 40-row projection.
				slow ? this.host.request<SessionListResult>("session.list", { limit: 200 }) : Promise.resolve(null),
				// RSI proposals/versions are agent-level, so they load even
				// before a session is open; keep them on the slow cadence.
				slow && sessionId
					? this.host.request<{
						proposals?: RsiProposalView[];
						rsi?: { revision?: number; history?: RsiRevisionView[] };
					}>("growth.proposals", { sessionId })
					: Promise.resolve(null),
			]);
			if (this.host.screen() !== "status" && !(allowChat && this.host.screen() === "chat")) return;
			if (sessionId) {
				if (jobs.status === "fulfilled") {
					for (const job of jobs.value.jobs ?? []) this.host.activity.setJob(sessionId, job);
				}
				if (steering.status === "fulfilled") {
					this.host.activity.setQueue(sessionId, steering.value.items ?? []);
				}
				if (harnessJobs.status === "fulfilled") {
					for (const job of harnessJobs.value.jobs ?? []) this.setHarnessJob(job);
				}
			}
			if (sessionsResult.status === "fulfilled" && sessionsResult.value) {
				const live = new Set(this.host.turnSession.inFlightSessions());
				const currentId = this.host.current()?.id;
				const defaultProject = (this.host.footer.cwd || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "global";
				this.sessions = statusSessionRows(sessionsResult.value.sessions ?? [], {
					currentId,
					live,
					defaultProject,
				});
				// The first refresh starts before session.list returns, so the
				// queue summary (or a stale session list) can be selected for one
				// frame. Once the real session list arrives after opening the tab,
				// move the default selection to the current chat.
				if (this.defaultPending && this.host.screen() === "status") {
					// One attempt only: a failed or empty list must not move the
					// user's selection 15s later on the next retry.
					this.defaultPending = false;
					if (sessionsResult.status === "fulfilled" && this.sessions.length) {
						this.host.statusPage().selectDefault();
					}
				}
			}
			if (interop.status === "fulfilled" && interop.value) {
				this.harnesses = (interop.value.platforms ?? []).map((row) => ({
					id: `harness:${row.platform}`,
					label: row.label || row.platform,
					detail: [row.version, row.scope, row.notes?.[0]].filter(Boolean).join(" · "),
					state: row.running ? "running" : row.installed ? "installed" : "not installed",
					logs: [
						`Platform: ${row.platform}`,
						`Installed: ${row.installed ? "yes" : "no"}`,
						`Running: ${row.running ? "yes" : "no"}`,
						`Version: ${row.version || "unknown"}`,
						`Scope: ${row.scope || "none"}`,
						...(row.notes?.length ? ["", "Notes:", ...row.notes] : []),
					],
				}));
			}
			if (mcp.status === "fulfilled" && mcp.value) {
				this.mcp = (mcp.value.servers ?? []).map((server) => ({
					id: `mcp:${server.id}`,
					label: server.display_name || server.id,
					detail: [server.transport, server.server_version, server.error].filter(Boolean).join(" · "),
					state: server.error ? "error" : server.state,
					logs: [
						`ID: ${server.id}`,
						`Transport: ${server.transport}`,
						`State: ${server.state}`,
						`Server: ${server.server_name || "unknown"}${server.server_version ? ` ${server.server_version}` : ""}`,
						`Protocol: ${server.protocol_version || "unknown"}`,
						...(server.error ? [`Error: ${server.error}`] : []),
					],
				}));
			}
			if (rsi.status === "fulfilled" && rsi.value) {
				this.rsiProposals = rsi.value.proposals ?? [];
				this.rsiRevisions = rsi.value.rsi?.history ?? [];
				this.rsiCurrentRevision = rsi.value.rsi?.revision;
			}
			const failures = [interop, mcp].filter((result) => result.status === "rejected").length;			this.error = failures ? `Live status refresh incomplete (${failures} source${failures === 1 ? "" : "s"} unavailable).` : "";
			this.host.log.debug("status.refresh", {
				sessions: this.sessions.length,
				harnesses: this.harnesses.length,
				mcp: this.mcp.length,
				failures,
			});
			this.updatedAt = new Date().toLocaleTimeString("en-US", {
				hour12: false,
				hour: "2-digit",
				minute: "2-digit",
				second: "2-digit",
			});
		} finally {
			this.refreshing = false;
			this.host.tui.requestRender();
		}
	}

	openScreen(screen: Exclude<ScreenView, "chat">): void {
		if (this.host.isExiting()) return;
		this.host.log.info("screen.open", { screen, session: this.host.current()?.id ?? null, current: this.host.screen() });
		if (this.host.screen() === screen) {
			if (screen === "status") void this.refresh();
			else this.host.refreshChanges();
			this.host.tui.requestRender();
			return;
		}
		this.clearScreenTimer();
		this.disposeActivePage();
		this.host.setScreen(screen);
		const page = screen === "status" ? this.host.statusPage() : this.host.changesPage();
		this.host.setShellPage(page);
		this.host.tui.setFocus(page);
		this.host.footer.keyHint = "";
		if (screen === "status") {
			this.defaultPending = true;
			this.updatedAt = "";
			this.error = "";
			this.slowRefreshAt = 0;
			this.host.refreshFamily();
			void this.refresh();
		} else {
			this.host.setChangesError("");
			this.host.syncChangesSelection();
			this.host.ensureChangesDiff();
			this.host.refreshChanges();
		}
		this.timer = setInterval(() => {
			if (this.host.screen() === "status") void this.refresh();
			else if (this.host.screen() === "changes") this.host.refreshChanges();
		}, 3_000);
		this.host.tui.requestRender();
	}

	closeScreen(): void {
		if (this.host.screen() === "chat") return;
		const previous = this.host.screen();
		this.host.log.info("screen.close", { screen: previous });
		this.host.setScreen("chat");
		this.clearScreenTimer();
		if (previous === "status") this.host.statusPage().dispose();
		else this.host.changesPage().dispose();
		this.host.setShellPage(undefined);
		this.host.footer.keyHint = "";
		// A pending decision takes focus back on return; otherwise the composer.
		if (this.host.turnSession.approvalDialogCount()) this.host.showApprovalDock();
		else this.host.focusChat();
	}

	private clearScreenTimer(): void {
		if (this.timer !== undefined) {
			clearInterval(this.timer);
			this.timer = undefined;
		}
	}

	private disposeActivePage(): void {
		if (this.host.screen() === "status") this.host.statusPage().dispose();
		else if (this.host.screen() === "changes") this.host.changesPage().dispose();
	}

	/** App teardown: retire the refresh timer and both retained pages. */
	dispose(): void {
		this.clearScreenTimer();
		this.host.statusPage().dispose();
		this.host.changesPage().dispose();
	}

	async inspectActivity(): Promise<void> {
		const session = this.host.current();
		if (!session) {
			this.host.print(activityEmptyGuidance(false), "guidance");
			return;
		}
		const queueVersion = this.host.activity.queueVersion(session.id);
		try {
			const [queued, jobs] = await Promise.all([
				this.host.request<{ items: SteeringItem[] }>("prompt.steering", { sessionId: session.id }).catch(() => ({ items: this.host.activity.queue(session.id) })),
				this.host.request<{ jobs: ShellJob[] }>("shell.jobs", { sessionId: session.id }).catch(() => ({ jobs: this.host.activity.listJobs(session.id) })),
			]);
			if (this.host.activity.queueVersion(session.id) === queueVersion) this.host.activity.setQueue(session.id, queued.items);
			for (const job of jobs.jobs) this.host.activity.setJob(session.id, job);
			if (this.host.current()?.id !== session.id) return;
			const items = [
				...queued.items.map((item) => ({ label: `${item.retained ? "Retained" : "Queued"} · ${truncateToWidth(sanitizeDisplay(item.text), 80, "…")}`, value: `q:${item.id}` })),
				...jobs.jobs.map((job) => ({ label: `${job.status} · ${truncateToWidth(sanitizeDisplay(job.command), 75, "…")}`, value: `j:${job.id}` })),
				...this.host.familyRows().filter((row) => !row.main).map((row) => ({ label: `Agent ${row.running ? "working" : "idle"} · ${row.session.title}`, value: `a:${row.session.id}` })),
			];
			if (this.host.turnSession.queuedSteering(session.id).length > 0) items.unshift({ label: "Retry retained steering", value: "retry" });
			if (!items.length) { this.host.print(activityEmptyGuidance(true), "guidance"); return; }
			const selected = await this.host.pickCentered("Activity", items);
			if (!selected || this.host.current()?.id !== session.id) return;
			if (selected.value === "retry") { this.host.turnSession.setInterrupted(session.id, false); await this.host.flushSteering(session.id, true); return; }
			if (selected.value.startsWith("a:")) { await this.host.openFamily(selected.value.slice(2)); return; }
			if (selected.value.startsWith("q:")) {
				const item = queued.items.find((value) => value.id === selected.value.slice(2));
				if (!item) return;
				const choice = await this.host.pickCentered("Queued steering", [
					{ label: "Edit", value: "edit" }, { label: "Remove", value: "remove" },
					...(!this.host.turnSession.isInFlight(session.id) ? [{ label: "Send queued prompts now", value: "send" }] : []),
				]);
				if (choice?.value === "send") { this.host.turnSession.setInterrupted(session.id, false); await this.host.flushSteering(session.id, true); return; }
				if (choice?.value === "edit") {
					const text = await this.host.askText({ title: "Edit queued steering", initial: item.text, maxLength: 20_000 });
					if (!text) return;
					await this.host.request("prompt.steering", { sessionId: session.id, replace: item.id, text });
				} else if (choice?.value === "remove") await this.host.request("prompt.steering", { sessionId: session.id, remove: item.id });
				const queueVersion = this.host.activity.queueVersion(session.id);
				const updated = await this.host.request<{ items: SteeringItem[] }>("prompt.steering", { sessionId: session.id });
				if (this.host.activity.queueVersion(session.id) === queueVersion) this.host.activity.setQueue(session.id, updated.items);
			} else {
				const id = selected.value.slice(2);
				const job = jobs.jobs.find((value) => value.id === id);
				const choice = await this.host.pickCentered("Command", [
					...(job?.foreground && job.status === "running" ? [{ label: "Background", value: "background", description: "Release the agent; original deadline remains" }] : []),
					{ label: "View live output", value: "view" },
					...(job?.status === "running" ? [{ label: "Stop command", value: "stop" }] : []),
				]);
				if (choice?.value === "background") await this.host.commandAction(session.id, id, "background");
				else if (choice?.value === "stop") {
					const result = await this.host.request<{ job: ShellJob }>("shell.jobs", { sessionId: session.id, jobId: id, stop: true });
					this.host.activity.setJob(session.id, result.job);
				} else if (choice?.value === "view") await this.inspectShellJob(session.id, id);
			}
		} catch (error) { this.host.print(`Could not load activity: ${message(error)}`, "error"); }
		finally { this.host.tui.requestRender(); }
	}

	async inspectShellJob(sessionId: string, id: string): Promise<void> {
		const initial = await this.host.request<{ job: ShellJob }>("shell.jobs", { sessionId, jobId: id });
		const record = (job: ShellJob): OutputRecord => ({ sessionId, toolId: id, name: `${job.status} · ${job.command}`, text: job.output ?? "", byteLength: Buffer.byteLength(job.output ?? ""), backendTruncated: job.truncated ?? false, locallyTruncated: false });
		let viewer: OutputViewer | undefined;
		let active = true, pending = false;
		const timer = setInterval(() => {
			if (!active || pending) return;
			pending = true;
			void this.host.request<{ job: ShellJob }>("shell.jobs", { sessionId, jobId: id }).then(({ job }) => {
				if (!active) return;
				viewer?.setRecord(record(job));
				this.host.activity.setJob(sessionId, job);
				if (job.status !== "running") clearInterval(timer);
				this.host.tui.requestRender();
			}).catch(() => { clearInterval(timer); }).finally(() => { pending = false; });
		}, 750);
		try { await this.host.openDialog<void>((close) => viewer = new OutputViewer(record(initial.job), { tui: this.host.tui, onClose: () => close() })); }
		finally { active = false; clearInterval(timer); }
	}

	/** Route a `harness.job` frame into the retained rows. */
	setHarnessJob(job: HarnessJobView): void {
		this.harnessJobs.set(job.id, job);
		this.enforceHarnessJobCap();
	}

	private enforceHarnessJobCap(): void {
		// Keep first-seen order (Map#set on an existing key preserves it), so
		// eviction walks oldest-first. A bulk refresh must not reorder the map
		// into response order and start dropping the newest finished runs.
		if (this.harnessJobs.size <= MAX_RETAINED_HARNESS_JOBS) return;
		for (const [id, candidate] of this.harnessJobs) {
			if (this.harnessJobs.size <= MAX_RETAINED_HARNESS_JOBS) break;
			if (candidate.status === "running") continue;
			this.harnessJobs.delete(id);
		}
	}

	/** Inspect a run from Activity or stop its process while it is still working. */
	/** Accept (schedule) or decline a self-improvement proposal from the panel. */
	async decideProposal(proposalId: string): Promise<void> {
		const session = this.host.current();
		if (!session) return;
		const proposal = this.rsiProposals.find((item) => item.id === proposalId);
		// Only pending proposals are actionable; others are history.
		if (!proposal || proposal.status !== "pending") {
			this.host.print("This proposal has already been decided.", "info");
			return;
		}
		const choice = await this.host.pickCentered(
			truncateToWidth(sanitizeDisplay(proposal.title), 60, "…"),
			[
				{ value: "accept", label: "Accept", description: "Apply on next launch via a subagent" },
				{ value: "decline", label: "Decline", description: "Discard this proposal" },
			],
		);
		if (!choice || this.host.current()?.id !== session.id) return;
		try {
			if (choice.value === "accept") {
				await this.host.request("growth.proposalAccept", { sessionId: session.id, proposalId });
				this.host.print("Proposal accepted. It applies on the next launch.", "info");
			} else {
				await this.host.request("growth.proposalDecline", { sessionId: session.id, proposalId });
				this.host.print("Proposal declined.", "info");
			}
			await this.refresh();
		} catch (error) {
			this.host.print(`Could not update the proposal: ${message(error)}`, "error");
		} finally {
			this.host.tui.requestRender();
		}
	}

	/** Roll the RSI policy/notes back to a retained revision. */
	async rollbackRevision(revision: number): Promise<void> {
		const session = this.host.current();
		if (!session || !Number.isInteger(revision)) return;
		if (revision === this.rsiCurrentRevision) {
			this.host.print("That is already the current revision.", "info");
			return;
		}
		const choice = await this.host.pickCentered(`Roll back to revision ${revision}?`, [
			{ value: "yes", label: "Roll back", description: "Restore this revision's notes and policy" },
			{ value: "no", label: "Cancel" },
		]);
		if (choice?.value !== "yes" || this.host.current()?.id !== session.id) return;
		try {
			const result = await this.host.request<{ restored?: boolean }>("growth.rollback", {
				sessionId: session.id,
				revision,
			});
			this.host.print(result.restored ? `Rolled back to revision ${revision}.` : "Revision not found.", result.restored ? "info" : "error");
			await this.refresh();
		} catch (error) {
			this.host.print(`Could not roll back: ${message(error)}`, "error");
		} finally {
			this.host.tui.requestRender();
		}
	}

	async openHarnessJob(jobId: string): Promise<void> {
		const job = this.harnessJobs.get(jobId);
		if (!job) return;
		const source = this.host.current()?.id;
		if (job.status === "running") {
			const choice = await this.host.pickCentered("Harness run", [
				{ value: "open", label: "Open conversation", description: "See the task and its output" },
				{ value: "stop", label: "Stop run", description: "End this background process" },
			]);
			if (!choice || this.host.current()?.id !== source || this.host.isExiting()) return;
			if (choice.value === "stop") {
				try {
					const result = await this.host.request<{ job: HarnessJobView }>("interop.jobs", {
						sessionId: job.owner_session_id,
						stopJobId: job.id,
					});
					this.setHarnessJob(result.job);
					this.host.print(result.job.status === "stopped" ? "Harness run stopped." : "Harness run already ended.", "info");
				} catch (error) {
					this.host.print(`Could not stop this Harness run. ${sanitizeDisplay(message(error))}`, "error");
				} finally {
					this.host.tui.requestRender();
				}
				return;
			}
		}
		await this.host.openFamily(job.session_id);
		if (this.host.screen() !== "chat") this.closeScreen();
	}
}

function message(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}
