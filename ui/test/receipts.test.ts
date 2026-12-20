import assert from "node:assert/strict";
import { test } from "node:test";
import { stripTerminalSequences, type TUI } from "@earendil-works/pi-tui";
import {
	ChangesPage,
	type ChangesDiffState,
	type ChangesSnapshot,
	type ReceiptEvidenceState,
} from "../src/components/ChangesPage.ts";
import { ReceiptEvidenceController, type ReceiptEvidenceHost } from "../src/app/receiptEvidence.ts";
import type {
	ChangeTurnInfo,
	ReceiptExportResult,
	ReceiptGetResult,
	ReceiptVerifyResult,
} from "../src/protocol.ts";

const turnId = "a".repeat(32);

function turn(): ChangeTurnInfo {
	return {
		id: turnId,
		sessionId: "session-a",
		prompt: "Fix the parser and prove it",
		createdAt: "2026-12-20T12:00:00Z",
		provider: "testprovider",
		model: "test-model",
		status: "complete",
		stats: { files: 1, additions: 2, deletions: 1 },
		files: [{ path: "app.py", change: "modified", additions: 2, deletions: 1, binary: false }],
		review: null,
	};
}

const snapshot: ChangesSnapshot = { turns: [turn()] };
const diffFor = (_turnId: string | undefined): ChangesDiffState => ({ loading: false, files: [], truncated: false });

function fakeTui(columns = 110, rows = 32): TUI {
	return { terminal: { columns, rows }, requestRender() {} } as unknown as TUI;
}

function receiptResult(): ReceiptGetResult {
	return {
		sessionId: "session-a",
		turnId,
		status: "final",
		available: true,
		receiptHash: "b".repeat(64),
		limitsDisclosed: ["does not prove correctness"],
		receipt: { receipt_id: "wr-demo", provenance_level: "runtime_bound" },
		summary: {
			turnId,
			sessionId: "session-a",
			status: "final",
			outcome: "completed",
			provenanceLevel: "runtime_bound",
			receiptVersion: "work-receipt-v0.1",
			receiptId: "wr-demo",
			receiptHash: "b".repeat(64),
			finalizedAt: "2026-12-20T12:00:10Z",
			startedAt: "2026-12-20T12:00:00Z",
			filesCount: 1,
			coverageGaps: 0,
			checks: { total: 1, passed: 1, finalDiff: 1 },
			approvals: 0,
			usage: { requests: 1, usageBasis: "provider", costKnown: true, costUsd: 0.01 },
			disclosures: { complete: true, flags: [] },
			hasReceipt: true,
			limitsDisclosed: 3,
		},
	};
}

function verifyResult(): ReceiptVerifyResult {
	return {
		status: "review",
		passed: false,
		receipt_id: "wr-demo",
		receipt_hash: "b".repeat(64),
		provenance_level: "runtime_bound",
		effective_provenance: "runtime_bound",
		summary: { rows: 3, pass: 1, fail: 0, warn: 1, skip: 1, status: "review", passed: false },
		rows: [
			{ id: "receipt.signature", category: "signature", status: "pass", detail: "signature valid" },
			{ id: "disclosures.completeness", category: "disclosures", status: "warn", detail: "omissions disclosed" },
			{ id: "policy.cost", category: "policy", status: "skip", detail: "no cost policy" },
		],
	};
}

test("Evidence tab shows receipt summary and V/E trigger verify and export", () => {
	const loaded: ReceiptEvidenceState = { loading: false, data: receiptResult(), verify: verifyResult() };
	const opened: string[] = [];
	const verified: string[] = [];
	const exported: string[] = [];
	const page = new ChangesPage(
		fakeTui(),
		() => snapshot,
		diffFor,
		{
			onEvidence: (id) => opened.push(id),
			onVerify: (id) => verified.push(id),
			onExportReceipt: (id) => exported.push(id),
		},
		() => loaded,
	);
	page.render(110);
	assert.equal(page.handleInput("4"), true);
	assert.deepEqual(opened, [turnId]);
	const rendered = page.render(110).map(stripTerminalSequences).join("\n");
	assert.match(rendered, /4 Evidence/);
	assert.match(rendered, /Work Receipt wr-demo/);
	assert.match(rendered, /runtime_bound/);
	assert.match(rendered, /Receipt hash b{24}/);
	assert.match(rendered, /Files 1/);
	assert.match(rendered, /Checks 1\/1/);
	assert.match(rendered, /cost \$0\.01/);
	assert.match(rendered, /Disclosures: none \(complete\)/);
	assert.match(rendered, /Verification REVIEW/);
	assert.match(rendered, /WARN disclosures\.completeness/);
	assert.match(rendered, /V Verify\s+E Export bundle/);
	assert.equal(page.handleInput("v"), true);
	assert.deepEqual(verified, [turnId]);
	assert.equal(page.handleInput("e"), true);
	assert.deepEqual(exported, [turnId]);
	assert.ok(page.render(110).every(line => stripTerminalSequences(line).length <= 110));
});

test("Evidence tab states are honest for loading, missing, verifying and exported states", () => {
	const base = receiptResult();
	let state: ReceiptEvidenceState = { loading: true };
	const page = new ChangesPage(
		fakeTui(),
		() => snapshot,
		diffFor,
		{},
		() => state,
	);
	page.render(110);
	page.handleInput("4");
	let rendered = page.render(110).map(stripTerminalSequences).join("\n");
	assert.match(rendered, /Loading Work Receipt evidence/);

	state = { loading: false, data: { ...base, available: false, summary: null } };
	rendered = page.render(110).map(stripTerminalSequences).join("\n");
	assert.match(rendered, /No Work Receipt has been finalized/);

	state = {
		loading: false,
		data: base,
		verifying: true,
		exported: {
			outDir: "/tmp/bundle",
			receiptId: "wr-demo",
			receiptHash: "b".repeat(64),
			files: ["receipt.json", "receipt.html"],
			bytes: 2048,
			signatureLabels: [{ label: "unsigned-local", identity: "untrusted-local-identity" }],
			sessionId: "session-a",
			turnId,
		} as ReceiptExportResult,
	};
	rendered = page.render(110).map(stripTerminalSequences).join("\n");
	assert.match(rendered, /Verifying receipt rows/);
	assert.match(rendered, /Exported bundle: \/tmp\/bundle \(2 files, 2048 bytes\)/);

	state = {
		loading: false,
		data: { ...base, summary: { ...base.summary!, coverageGaps: 1, disclosures: { complete: false, flags: ["coverage_gaps"] } } },
		error: "database offline",
		verifyError: "bundle missing",
	};
	rendered = page.render(110).map(stripTerminalSequences).join("\n");
	assert.match(rendered, /Could not read receipt evidence: database offline/);
	assert.match(rendered, /gaps 1/);
	assert.match(rendered, /Disclosures: coverage_gaps/);
	assert.match(rendered, /Verify failed: bundle missing/);
});

test("ReceiptEvidenceController calls receipt.get/verify/export with snapshotId and reports export path", async () => {
	const calls: Array<{ method: string; params: Record<string, unknown> }> = [];
	const printed: string[] = [];
	const host = {
		tui: fakeTui(),
		log: { debug() {}, info() {}, warn() {}, error() {}, trace() {}, enabled: false },
		request: async <T>(method: string, params: Record<string, unknown> = {}) => {
			calls.push({ method, params });
			if (method === "receipt.get") return receiptResult() as T;
			if (method === "receipt.verify") return verifyResult() as T;
			if (method === "receipt.export") {
				return {
					outDir: "/tmp/exported",
					receiptId: "wr-demo",
					receiptHash: "b".repeat(64),
					files: ["receipt.json"],
					bytes: 100,
					signatureLabels: [],
					sessionId: "session-a",
					turnId,
				} as T;
			}
			throw new Error(`unexpected ${method}`);
		},
		current: () => ({ id: "session-a" }),
		print: (text: string) => { printed.push(text); },
	} as unknown as ReceiptEvidenceHost;
	const controller = new ReceiptEvidenceController(host);
	await controller.ensureReceipt(turnId);
	assert.deepEqual(calls[0], { method: "receipt.get", params: { sessionId: "session-a", snapshotId: turnId } });
	assert.equal(controller.evidenceState(turnId).data?.summary?.receiptId, "wr-demo");
	// Cached evidence is not refetched unless forced.
	await controller.ensureReceipt(turnId);
	assert.equal(calls.filter(call => call.method === "receipt.get").length, 1);
	await controller.verifyReceipt(turnId);
	assert.deepEqual(calls[1], { method: "receipt.verify", params: { sessionId: "session-a", snapshotId: turnId } });
	assert.equal(controller.evidenceState(turnId).verify?.status, "review");
	await controller.exportReceipt(turnId);
	assert.deepEqual(calls[2], { method: "receipt.export", params: { sessionId: "session-a", snapshotId: turnId } });
	assert.equal(controller.evidenceState(turnId).exported?.outDir, "/tmp/exported");
	assert.match(printed.join("\n"), /Exported Work Receipt wr-demo to \/tmp\/exported/);
});
