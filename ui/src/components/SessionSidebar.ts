// Right-hand context rail for chat-only mode. Deliberately plain: one canvas
// background, section labels, and status dots. No borders, no fills, no
// per-row rules; the transcript owns the colour, this rail owns the facts.

import { truncateToWidth, visibleWidth, type Component } from "@earendil-works/pi-tui";
import { sanitizeLabelText } from "../design/text.ts";
import type { StatusRow } from "./StatusPage.ts";
import { isOpaqueBackground, surfaceLine, theme } from "../theme.ts";

export interface SidebarFamilyRow {
	title: string;
	running: boolean;
	main?: boolean;
}

export interface SessionSidebarSnapshot {
	title: string;
	model: string;
	mode: string;
	branch: string;
	contextTokens: number;
	contextPercent: number | null;
	family: SidebarFamilyRow[];
	mcp: StatusRow[];
	queued: number;
	approvals: number;
}

function compactTokens(value: number): string {
	if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
	if (value >= 1_000) return `${(value / 1_000).toFixed(1).replace(/\.0$/, "")}K`;
	return String(value);
}

function connected(state: string | undefined): "ok" | "warn" | "off" {
	const value = (state ?? "").toLowerCase();
	if (/(connected|ready|running|ok|active|live)/.test(value)) return "ok";
	if (/(error|failed|denied|disconnected|offline)/.test(value)) return "warn";
	return "off";
}

function between(left: string, right: string, width: number): string {
	const room = Math.max(0, width - visibleWidth(right) - 1);
	const first = truncateToWidth(left, room, "…");
	const gap = Math.max(1, width - visibleWidth(first) - visibleWidth(right));
	return `${first}${" ".repeat(gap)}${right}`;
}

export class SessionSidebar implements Component {
	private readonly snapshot: () => SessionSidebarSnapshot;
	private rows = 0;

	constructor(snapshot: () => SessionSidebarSnapshot) {
		this.snapshot = snapshot;
	}

	/** The shell tells the rail how many rows to paint so its surface fills the column. */
	setRows(rows: number): void {
		this.rows = Math.max(0, Math.floor(rows));
	}

	render(width: number): string[] {
		const total = Math.max(0, width);
		if (total < 8) return [];
		const transparent = !isOpaqueBackground();
		const inner = Math.max(1, total - (transparent ? 3 : 2));
		const row = (text: string): string => transparent
			? `${theme.border("│")}${surfaceLine(truncateToWidth(text, inner, "…"), total - 1, true)}`
			: surfaceLine(truncateToWidth(`  ${text}`, total, "…"), total, true);
		const section = (label: string): string => row(theme.dim(label));
		const snap = this.snapshot();
		// The command bar already carries the session title. Start one row
		// below it and let Context lead, so "Buddy" is not printed twice.
		// One unfilled row keeps the rail from touching the command bar; on a
		// transparent canvas it still carries the single divider column so the
		// rule spans the rail's full height.
		const out: string[] = [transparent ? row("") : ""];

		const tokens = compactTokens(snap.contextTokens);
		const percent = snap.contextPercent === null ? "—" : `${Math.round(snap.contextPercent)}%`;
		out.push(section("Context"));
		out.push(row(theme.text(`${tokens} tokens`)));
		out.push(row(theme.muted(`${percent} used`)));
		out.push(row(""));

		const family = snap.family.filter((member) => !member.main);
		if (family.length > 0) {
			const running = family.filter((member) => member.running).length;
			out.push(section("Subagents"));
			out.push(row(theme.muted(`${running} running · ${family.length} total`)));
			for (const member of family.slice(0, 6)) {
				const dot = member.running ? theme.success("●") : theme.dim("○");
				const name = sanitizeLabelText(member.title || "worker");
				const status = member.running ? theme.muted("running") : theme.dim("idle");
				out.push(row(between(`${dot} ${theme.text(name)}`, status, inner)));
			}
			if (family.length > 6) out.push(row(theme.dim(`+${family.length - 6} more`)));
			out.push(row(""));
		}

		out.push(row(`${theme.dim("▾")} ${theme.dim("MCP")}`));
		if (snap.mcp.length === 0) {
			out.push(row(theme.dim("none")));
		} else {
			for (const server of snap.mcp.slice(0, 6)) {
				const state = connected(server.state);
				const dot = state === "ok" ? theme.success("●") : state === "warn" ? theme.warning("●") : theme.dim("○");
				const label = sanitizeLabelText(server.label || server.id || "mcp");
				const detail = sanitizeLabelText(server.state || "unknown");
				const left = `${dot} ${theme.text(label)}`;
				out.push(row(between(left, theme.dim(detail), inner)));
			}
			if (snap.mcp.length > 6) out.push(row(theme.dim(`+${snap.mcp.length - 6} more`)));
		}
		out.push(row(""));

		const queue = snap.queued > 0 ? ` · ${snap.queued} queued` : "";
		const approval = snap.approvals > 0 ? ` · ${snap.approvals} approvals` : "";
		out.push(row(theme.muted(`${sanitizeLabelText(snap.model || "model")} · ${snap.mode}${queue}${approval}`)));
		if (snap.branch) out.push(row(theme.dim(sanitizeLabelText(snap.branch))));
		if (this.rows > 0) {
			while (out.length < this.rows) out.push(row(""));
			if (out.length > this.rows) out.length = this.rows;
		}
		return out;
	}

	invalidate(): void {}
}
