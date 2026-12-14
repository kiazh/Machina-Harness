// A quiet colophon closes every turn: one accent glyph, elapsed time, tools
// and tokens. No box and no second rule; the transcript already has rhythm.
import { truncateToWidth, type Component } from "@earendil-works/pi-tui";
import { BLOCK_GAP } from "../design/tokens.ts";
import { transcriptInset } from "../design/spacing.ts";
import { theme } from "../theme.ts";

export interface TurnSummaryInfo {
	elapsedMs: number;
	tools: number;
	tokens: number;
	/** Provider-reported generated tokens; absent on legacy/unknown streams. */
	completionTokens?: number;
	cancelled: boolean;
}

function compactCount(tokens: number): string {
	if (tokens < 1000) return `${tokens}`;
	if (tokens < 10_000) return `${(tokens / 1000).toFixed(1)}k`;
	return `${Math.round(tokens / 1000)}k`;
}

function compactTokens(tokens: number): string {
	return `${compactCount(tokens)} tokens`;
}

function compactRate(tokensPerSecond: number): string {
	if (tokensPerSecond >= 1000) {
		return `${(tokensPerSecond / 1000).toFixed(1).replace(/\.0$/, "")}k tok/s`;
	}
	return `${Math.round(tokensPerSecond)} tok/s`;
}

function elapsed(ms: number): string {
	if (ms < 1000) return `${Math.max(0, Math.round(ms))}ms`;
	if (ms < 60_000) return `${(ms / 1000).toFixed(0)}s`;
	const minutes = Math.floor(ms / 60_000);
	const seconds = Math.round((ms % 60_000) / 1000);
	return `${minutes}m ${seconds}s`;
}

export class TurnSummary implements Component {
	private readonly info: TurnSummaryInfo;

	constructor(info: TurnSummaryInfo) {
		this.info = info;
	}

	render(width: number): string[] {
		const total = Math.max(0, width);
		const pad = " ".repeat(transcriptInset(total));
		const parts: string[] = [];
		if (this.info.elapsedMs > 0) parts.push(elapsed(this.info.elapsedMs));
		if (this.info.tools > 0) parts.push(`${this.info.tools} tool${this.info.tools === 1 ? "" : "s"}`);
		if (this.info.tokens > 0) {
			parts.push(compactTokens(this.info.tokens));
			const completion = Math.max(0, this.info.completionTokens ?? 0);
			if (completion > 0) parts.push(`${compactCount(completion)} out`);
			if (this.info.elapsedMs >= 250) {
				const rateTokens = completion > 0 ? completion : this.info.tokens;
				parts.push(compactRate(rateTokens / (this.info.elapsedMs / 1000)));
			}
		}
		if (!parts.length) return [];
		const glyph = this.info.cancelled ? theme.warning("⊘") : theme.accent("✻");
		const verb = this.info.cancelled ? "stopped after" : "done in";
		return [
			...BLOCK_GAP,
			truncateToWidth(`${pad}${glyph} ${theme.muted(`${verb} ${parts.join(" · ")}`)}`, total),
		];
	}

	invalidate(): void {}
}
