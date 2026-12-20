// Per-turn Work Receipt evidence controller for the Changes screen.
//
// Owns receipt.get / receipt.verify / receipt.export state keyed by snapshot
// (turn) id. Every async response is fenced by the visible session id, so a
// late response from a previous chat can never publish into the current one.
import type { TUI } from "@earendil-works/pi-tui";
import type { ReceiptEvidenceState } from "../components/ChangesPage.ts";
import { describeError } from "../debug.ts";
import type { NoticeKind } from "../features/index.ts";
import type { ReceiptExportResult, ReceiptGetResult, ReceiptVerifyResult } from "../protocol.ts";
import type { LogSink } from "./contracts.ts";

export interface ReceiptEvidenceHost {
	readonly tui: TUI;
	readonly log: LogSink;
	request<T>(method: string, params?: Record<string, unknown>): Promise<T>;
	current(): { id: string } | undefined;
	print(text: string, kind?: NoticeKind): void;
}

const MAX_CACHED_RECEIPTS = 256;

export class ReceiptEvidenceController {
	private readonly host: ReceiptEvidenceHost;
	private readonly receipts = new Map<string, ReceiptEvidenceState>();

	constructor(host: ReceiptEvidenceHost) {
		this.host = host;
	}

	evidenceState(turnId: string | undefined): ReceiptEvidenceState {
		if (!turnId) return { loading: false };
		return this.receipts.get(turnId) ?? { loading: false };
	}

	clear(): void {
		this.receipts.clear();
	}

	private store(turnId: string, state: ReceiptEvidenceState): boolean {
		if (!this.receipts.has(turnId) && this.receipts.size >= MAX_CACHED_RECEIPTS) {
			const oldest = this.receipts.keys().next().value;
			if (oldest !== undefined) this.receipts.delete(oldest);
		}
		this.receipts.set(turnId, state);
		return true;
	}

	/** Load the finalized receipt summary for one snapshot's turn. */
	async ensureReceipt(turnId: string, force = false): Promise<void> {
		const sessionId = this.host.current()?.id;
		if (!sessionId) return;
		const existing = this.receipts.get(turnId);
		if (!force && existing && (existing.data || existing.loading)) return;
		const pending: ReceiptEvidenceState = { ...(existing ?? {}), loading: true, error: undefined };
		this.store(turnId, pending);
		this.host.tui.requestRender();
		try {
			const result = await this.host.request<ReceiptGetResult>("receipt.get", { sessionId, snapshotId: turnId });
			if (this.host.current()?.id !== sessionId || this.receipts.get(turnId) !== pending) return;
			this.store(turnId, { ...pending, loading: false, data: result, error: undefined });
			this.host.log.debug("receipt.get", { turn: turnId, status: result.status, available: Boolean(result.available) });
		} catch (error) {
			if (this.host.current()?.id !== sessionId || this.receipts.get(turnId) !== pending) return;
			this.store(turnId, { ...pending, loading: false, error: message(error) });
			this.host.log.warn("receipt.get.failed", { turn: turnId, error: describeError(error) });
		}
		this.host.tui.requestRender();
	}

	/** Run deterministic verification rows for a turn's finalized receipt. */
	async verifyReceipt(turnId: string): Promise<void> {
		const sessionId = this.host.current()?.id;
		if (!sessionId) return;
		const current = this.receipts.get(turnId) ?? { loading: false };
		const pending: ReceiptEvidenceState = { ...current, verifying: true, verifyError: undefined };
		this.store(turnId, pending);
		this.host.tui.requestRender();
		try {
			const result = await this.host.request<ReceiptVerifyResult>("receipt.verify", { sessionId, snapshotId: turnId });
			if (this.host.current()?.id !== sessionId || this.receipts.get(turnId) !== pending) return;
			this.store(turnId, { ...pending, verifying: false, verify: result, verifyError: undefined });
			this.host.log.info("receipt.verify", { turn: turnId, status: result.status, rows: result.summary?.rows ?? 0 });
		} catch (error) {
			if (this.host.current()?.id !== sessionId || this.receipts.get(turnId) !== pending) return;
			this.store(turnId, { ...pending, verifying: false, verifyError: message(error) });
			this.host.log.warn("receipt.verify.failed", { turn: turnId, error: describeError(error) });
		}
		this.host.tui.requestRender();
	}

	/** Export a signed local bundle and report its path in the chat notice. */
	async exportReceipt(turnId: string): Promise<void> {
		const sessionId = this.host.current()?.id;
		if (!sessionId) return;
		const current = this.receipts.get(turnId) ?? { loading: false };
		const pending: ReceiptEvidenceState = { ...current, exporting: true, exportError: undefined };
		this.store(turnId, pending);
		this.host.tui.requestRender();
		try {
			const result = await this.host.request<ReceiptExportResult>("receipt.export", { sessionId, snapshotId: turnId });
			if (this.host.current()?.id !== sessionId || this.receipts.get(turnId) !== pending) return;
			this.store(turnId, { ...pending, exporting: false, exported: result, exportError: undefined });
			this.host.print(
				`Exported Work Receipt ${result.receiptId} to ${result.outDir} (${result.files.length} files, ${result.bytes} bytes).`,
				"guidance",
			);
		} catch (error) {
			if (this.host.current()?.id !== sessionId || this.receipts.get(turnId) !== pending) return;
			this.store(turnId, { ...pending, exporting: false, exportError: message(error) });
			this.host.log.warn("receipt.export.failed", { turn: turnId, error: describeError(error) });
		}
		this.host.tui.requestRender();
	}
}

function message(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}
