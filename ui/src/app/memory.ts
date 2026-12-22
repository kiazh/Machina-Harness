// `/memory` manager controller: one full-screen page over memory.* and
// growth.* RPCs. Mutations reload immediately from durable storage; no
// session restart is needed for the next turn to retrieve the edited state.

import type { Component, SelectItem, TUI } from "@earendil-works/pi-tui";
import { MemoryPage, type LearnedNoteView, type MemoryPageData, type MemoryStatsView, type MemoryTab } from "../components/MemoryPage.ts";
import type { AskTextOptions, NoticeKind } from "../features/types.ts";
import type { MemoryInfo, PendingMemoryInfo } from "../protocol.ts";

interface GrowthGetResult {
	growth?: { notes?: Record<string, string> };
	rsi?: { enabled?: boolean; revision?: number };
}

interface MemoryStatsResult {
	approval?: Record<string, number>;
	total?: number;
}

const CATEGORIES = ["preference", "decision", "fact", "event", "transient"] as const;
const IMPORTANCE_CHOICES: Array<[number, string]> = [
	[0.3, "Low"],
	[0.5, "Normal"],
	[0.7, "High"],
	[0.9, "Very high"],
	[1, "Pinned (max)"],
];

function errorMessage(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

export interface MemoryControllerHost {
	tui: Pick<TUI, "terminal" | "requestRender">;
	request<T>(method: string, params?: Record<string, unknown>): Promise<T>;
	openDialog<T>(create: (close: (value?: T) => void) => Component): Promise<T | undefined>;
	askText(options: AskTextOptions): Promise<string | undefined>;
	pickCentered(title: string, items: SelectItem[]): Promise<SelectItem | undefined>;
	currentSessionId(): string | undefined;
	print(text: string, kind?: NoticeKind): void;
}

function notesFrom(notes: Record<string, string> | undefined): LearnedNoteView[] {
	return Object.entries(notes ?? {}).map(([key, content]) => {
		const cut = key.indexOf(":");
		const kind = cut > 0 ? key.slice(0, cut) : "note";
		const name = cut > 0 ? key.slice(cut + 1) : key;
		return { key, kind, name, content };
	});
}

export class MemoryController {
	private readonly host: MemoryControllerHost;
	private page: MemoryPage | undefined;
	private tab: MemoryTab = "memories";
	private memories: MemoryInfo[] = [];
	private total = 0;
	private learned: LearnedNoteView[] = [];
	private pending: PendingMemoryInfo[] = [];
	private query = "";
	private category: string | undefined;
	private stats: MemoryStatsView = { pending: 0, approved: 0, rejected: 0, total: 0 };
	private rsi: { enabled: boolean; revision: number } | undefined;
	private loading = false;
	private error = "";
	private notice = "";
	private sequence = 0;

	constructor(host: MemoryControllerHost) {
		this.host = host;
	}

	open(): void {
		if (this.page) {
			void this.load();
			return;
		}
		let page!: MemoryPage;
		void this.host.openDialog<void>((close) => {
			page = new MemoryPage(this.host.tui, {
				onClose: () => {
					this.page = undefined;
					close();
				},
				onTab: (tab) => {
					this.tab = tab;
					this.notice = "";
					this.error = "";
					this.loading = false;
					void this.load();
				},
				onRefresh: () => void this.load(),
				onPrimary: () => void this.primary(),
				onAdd: () => void this.add(),
				onEdit: () => void this.edit(),
				onDelete: () => void this.remove(),
				onSearch: () => void this.search(),
				onCategory: () => void this.cycleCategory(),
				onClearSearch: () => {
					this.query = "";
					this.category = undefined;
					void this.load();
				},
			});
			this.page = page;
			this.push();
			void this.load();
			return page;
		});
	}

	private push(extra: Partial<MemoryPageData> = {}): void {
		this.page?.update({
			tab: this.tab,
			memories: this.memories,
			total: this.total,
			learned: this.learned,
			pending: this.pending,
			query: this.query,
			category: this.category,
			loading: this.loading,
			error: this.error,
			notice: this.notice,
			stats: this.stats,
			rsi: this.rsi,
			...extra,
		});
	}

	private async load(): Promise<void> {
		if (!this.page || this.loading) return;
		const seq = ++this.sequence;
		this.loading = true;
		this.error = "";
		this.push();
		const sessionId = this.host.currentSessionId();
		try {
			const growthPromise = sessionId
				? this.host.request<GrowthGetResult>("growth.get", { sessionId }).catch(() => undefined)
				: Promise.resolve(undefined);
			const statsPromise = this.host
				.request<MemoryStatsResult>("memory.stats")
				.catch(() => undefined);
			if (this.tab === "memories") {
				const active = this.query.trim()
					? this.host
						.request<{ results?: MemoryInfo[] }>("memory.search", {
							sessionId,
							query: this.query.trim(),
							category: this.category,
							limit: 50,
						})
						.then((result) => ({
							memories: result.results ?? [],
							total: result.results?.length ?? 0,
						}))
					: this.host
						.request<{ memories?: MemoryInfo[]; total?: number }>("memory.list", {
							sessionId,
							category: this.category,
							limit: 500,
						})
						.then((result) => ({
							memories: result.memories ?? [],
							total: result.total ?? result.memories?.length ?? 0,
						}));
				const [activeResult, statsResult, growthResult] = await Promise.all([
					active,
					statsPromise,
					growthPromise,
				]);
				if (seq !== this.sequence || !this.page) return;
				this.memories = activeResult.memories;
				this.total = activeResult.total;
				this.mergeMeta(statsResult, growthResult);
			} else if (this.tab === "pending") {
				const [pendingResult, statsResult, growthResult] = await Promise.all([
					this.host.request<{ pending?: PendingMemoryInfo[] }>("memory.pending", { limit: 500 }),
					statsPromise,
					growthPromise,
				]);
				if (seq !== this.sequence || !this.page) return;
				this.pending = pendingResult.pending ?? [];
				this.mergeMeta(statsResult, growthResult);
			} else {
				const [growthResult, statsResult] = await Promise.all([growthPromise, statsPromise]);
				if (seq !== this.sequence || !this.page) return;
				this.learned = notesFrom(growthResult?.growth?.notes);
				this.mergeMeta(statsResult, growthResult);
			}
		} catch (error) {
			if (seq !== this.sequence || !this.page) return;
			this.error = errorMessage(error);
		} finally {
			if (seq === this.sequence) {
				this.loading = false;
				this.push();
			}
		}
	}

	private mergeMeta(statsResult: MemoryStatsResult | undefined, growthResult: GrowthGetResult | undefined): void {
		if (statsResult) {
			const approval = statsResult.approval ?? {};
			this.stats = {
				pending: approval.pending ?? 0,
				approved: approval.approved ?? 0,
				rejected: approval.rejected ?? 0,
				total: statsResult.total ?? 0,
			};
		}
		if (growthResult) {
			if (this.tab !== "learned") this.learned = notesFrom(growthResult.growth?.notes);
			if (growthResult.rsi) {
				this.rsi = {
					enabled: Boolean(growthResult.rsi.enabled),
					revision: Number(growthResult.rsi.revision ?? 0),
				};
			}
		}
	}

	private requireSession(): string | undefined {
		return this.host.currentSessionId();
	}

	private async reloadWithNotice(notice: string): Promise<void> {
		this.notice = notice;
		this.loading = false;
		await this.load();
	}

	private async primary(): Promise<void> {
		const page = this.page;
		if (!page) return;
		if (this.tab === "memories") {
			const memory = page.selectedMemory();
			if (!memory) return;
			const action = await this.host.pickCentered(`Memory ${memory.id.slice(0, 8)}`, [
				{ value: "edit", label: "Edit content", description: "Rewrite this memory; re-embedded immediately" },
				{ value: "category", label: "Change category", description: `Current: ${memory.category}` },
				{ value: "importance", label: "Change importance", description: `Current: ${memory.importance.toFixed(2)}` },
				{ value: "delete", label: "Forget memory", description: "Remove from recall" },
			]);
			if (!action) return;
			if (action.value === "edit") await this.editContent(memory);
			else if (action.value === "category") await this.changeCategory(memory);
			else if (action.value === "importance") await this.changeImportance(memory);
			else if (action.value === "delete") await this.forgetMemory(memory);
			return;
		}
		if (this.tab === "learned") {
			const note = page.selectedLearned();
			if (!note) return;
			const action = await this.host.pickCentered(`Note ${note.key}`, [
				{ value: "edit", label: "Edit note", description: "Update the always-in-context note" },
				{ value: "delete", label: "Forget note", description: "Remove this learned note" },
			]);
			if (!action) return;
			if (action.value === "edit") await this.editNote(note);
			else if (action.value === "delete") await this.forgetNote(note);
			return;
		}
		const pending = page.selectedPending();
		if (!pending) return;
		const action = await this.host.pickCentered(`Pending memory ${pending.id.slice(0, 8)}`, [
			{ value: "approve", label: "Approve", description: "Store and make recallable immediately" },
			{ value: "reject", label: "Reject", description: "Discard this pending memory" },
		]);
		if (!action) return;
		if (action.value === "approve") await this.decidePending(pending, true);
		else if (action.value === "reject") await this.decidePending(pending, false);
	}

	private async edit(): Promise<void> {
		const page = this.page;
		if (!page) return;
		if (this.tab === "memories") {
			const memory = page.selectedMemory();
			if (memory) await this.editContent(memory);
			return;
		}
		if (this.tab === "learned") {
			const note = page.selectedLearned();
			if (note) await this.editNote(note);
			return;
		}
		await this.primary();
	}

	private async remove(): Promise<void> {
		const page = this.page;
		if (!page) return;
		if (this.tab === "memories") {
			const memory = page.selectedMemory();
			if (memory) await this.forgetMemory(memory);
			return;
		}
		if (this.tab === "learned") {
			const note = page.selectedLearned();
			if (note) await this.forgetNote(note);
			return;
		}
		const pending = page.selectedPending();
		if (pending) await this.decidePending(pending, false);
	}

	private async editContent(memory: MemoryInfo): Promise<void> {
		const value = await this.host.askText({
			title: "Edit memory",
			description: "Secrets are redacted; saving re-embeds and reindexes for future turns.",
			initial: memory.content,
			maxLength: 5000,
		});
		if (value === undefined) return;
		const content = value.trim();
		if (!content) {
			this.host.print("Memory content cannot be empty.", "error");
			return;
		}
		try {
			await this.host.request("memory.update", {
				sessionId: this.requireSession(),
				id: memory.id,
				content,
			});
			await this.reloadWithNotice("Memory updated.");
		} catch (error) {
			this.host.print(`Could not update memory: ${errorMessage(error)}`, "error");
		}
	}

	private async changeCategory(memory: MemoryInfo): Promise<void> {
		const picked = await this.host.pickCentered("Memory category", CATEGORIES.map((category) => ({
			value: category,
			label: category,
			description: category === memory.category ? "Current category" : "",
		})));
		if (!picked) return;
		try {
			await this.host.request("memory.update", {
				sessionId: this.requireSession(),
				id: memory.id,
				category: picked.value,
			});
			await this.reloadWithNotice(`Category set to ${picked.value}.`);
		} catch (error) {
			this.host.print(`Could not update category: ${errorMessage(error)}`, "error");
		}
	}

	private async changeImportance(memory: MemoryInfo): Promise<void> {
		const picked = await this.host.pickCentered("Memory importance", IMPORTANCE_CHOICES.map(([value, label]) => ({
			value: String(value),
			label: `${value.toFixed(2)} · ${label}`,
			description: Math.abs(memory.importance - value) < 0.06 ? "Current importance" : "",
		})));
		if (!picked) return;
		try {
			await this.host.request("memory.update", {
				sessionId: this.requireSession(),
				id: memory.id,
				importance: Number(picked.value),
			});
			await this.reloadWithNotice("Importance updated.");
		} catch (error) {
			this.host.print(`Could not update importance: ${errorMessage(error)}`, "error");
		}
	}

	private async forgetMemory(memory: MemoryInfo): Promise<void> {
		const confirm = await this.host.pickCentered("Forget this memory?", [
			{ value: "no", label: "Cancel" },
			{ value: "yes", label: "Forget memory" },
		]);
		if (confirm?.value !== "yes") return;
		try {
			await this.host.request("memory.forget", { sessionId: this.requireSession(), id: memory.id });
			await this.reloadWithNotice("Memory forgotten.");
		} catch (error) {
			this.host.print(`Could not forget memory: ${errorMessage(error)}`, "error");
		}
	}

	private async decidePending(pending: PendingMemoryInfo, approve: boolean): Promise<void> {
		const confirm = await this.host.pickCentered(
			approve ? "Approve this memory?" : "Reject this memory?",
			[
				{ value: "no", label: "Cancel" },
				{ value: "yes", label: approve ? "Approve" : "Reject" },
			],
		);
		if (confirm?.value !== "yes") return;
		try {
			await this.host.request(approve ? "memory.approve" : "memory.reject", { id: pending.id });
			await this.reloadWithNotice(approve ? "Memory approved and stored." : "Memory rejected.");
		} catch (error) {
			this.host.print(`Could not review memory: ${errorMessage(error)}`, "error");
		}
	}

	private async add(): Promise<void> {
		if (this.tab === "pending") return;
		if (this.tab === "learned") {
			await this.addNote();
			return;
		}
		const value = await this.host.askText({
			title: "Remember something",
			description: "Stored durably. Prefix with preference:, decision:, fact:, event:, or transient:.",
			placeholder: "decision: deploy from main only",
			maxLength: 5000,
		});
		if (value === undefined) return;
		let content = value.trim();
		if (!content) {
			this.host.print("Memory content cannot be empty.", "error");
			return;
		}
		let category = "fact";
		const match = /^(\w+):\s*(.+)$/s.exec(content);
		if (match && (CATEGORIES as readonly string[]).includes(match[1]!.toLowerCase())) {
			category = match[1]!.toLowerCase();
			content = match[2]!.trim();
		}
		try {
			const response = await this.host.request<{ status?: string; pending?: PendingMemoryInfo; memory?: MemoryInfo }>("memory.add", {
				content,
				category,
				sessionId: this.requireSession(),
			});
			await this.reloadWithNotice(response.status === "pending" ? "Saved to pending approval." : "Memory added.");
		} catch (error) {
			this.host.print(`Could not add memory: ${errorMessage(error)}`, "error");
		}
	}

	private async addNote(): Promise<void> {
		const sessionId = this.requireSession();
		if (!sessionId) {
			this.host.print("Open a chat session first to edit learned notes.", "warning");
			return;
		}
		const kind = await this.host.pickCentered("What kind of note?", [
			{ value: "preference", label: "Preference", description: "An evidenced user preference" },
			{ value: "style", label: "Style", description: "A requested conversational style" },
			{ value: "lesson", label: "Lesson", description: "A verified correction or repeated-failure lesson" },
		]);
		if (!kind) return;
		const name = await this.host.askText({
			title: "Name this note",
			description: "Reuse the name to correct it later.",
			example: "verbosity",
			maxLength: 64,
		});
		if (name === undefined) return;
		const content = await this.host.askText({
			title: "What should be learned?",
			description: "Short, durable, no secrets or transient task details.",
			maxLength: 500,
		});
		if (content === undefined) return;
		if (!name.trim() || !content.trim()) {
			this.host.print("Name and note content are required.", "error");
			return;
		}
		try {
			await this.host.request("growth.teach", {
				sessionId,
				kind: kind.value,
				key: name.trim(),
				content: content.trim(),
			});
			await this.reloadWithNotice("Learned note saved.");
		} catch (error) {
			this.host.print(`Could not save note: ${errorMessage(error)}`, "error");
		}
	}

	private async editNote(note: LearnedNoteView): Promise<void> {
		const sessionId = this.requireSession();
		if (!sessionId) {
			this.host.print("Open a chat session first to edit learned notes.", "warning");
			return;
		}
		const value = await this.host.askText({
			title: `Edit ${note.kind}:${note.name}`,
			description: "Updated note is used in the next turn; no restart needed.",
			initial: note.content,
			maxLength: 500,
		});
		if (value === undefined) return;
		const content = value.trim();
		if (!content) {
			this.host.print("Note content cannot be empty.", "error");
			return;
		}
		try {
			await this.host.request("growth.teach", {
				sessionId,
				kind: note.kind,
				key: note.name,
				content,
			});
			await this.reloadWithNotice("Learned note updated.");
		} catch (error) {
			this.host.print(`Could not update note: ${errorMessage(error)}`, "error");
		}
	}

	private async forgetNote(note: LearnedNoteView): Promise<void> {
		const sessionId = this.requireSession();
		if (!sessionId) return;
		const confirm = await this.host.pickCentered(`Forget ${note.key}?`, [
			{ value: "no", label: "Cancel" },
			{ value: "yes", label: "Forget note" },
		]);
		if (confirm?.value !== "yes") return;
		try {
			await this.host.request("growth.forget", { sessionId, key: note.key });
			await this.reloadWithNotice("Learned note removed.");
		} catch (error) {
			this.host.print(`Could not remove note: ${errorMessage(error)}`, "error");
		}
	}

	private async search(): Promise<void> {
		if (this.tab !== "memories") return;
		const answer = await this.host.askText({
			title: "Search memory",
			description: "Find durable facts, preferences, and decisions.",
			initial: this.query,
			placeholder: "deployment target",
			maxLength: 500,
		});
		if (answer === undefined) return;
		this.query = answer.trim();
		await this.reloadWithNotice(this.query ? `Searching "${this.query}".` : "");
	}

	private async cycleCategory(): Promise<void> {
		if (this.tab !== "memories") return;
		const picked = await this.host.pickCentered("Filter by category", [
			{ value: "", label: "All categories", description: "No category filter" },
			...CATEGORIES.map((category) => ({ value: category, label: category })),
		]);
		if (!picked) return;
		this.category = picked.value || undefined;
		await this.reloadWithNotice("");
	}
}
