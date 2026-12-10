// One intermediate reasoning/commentary block. Collapsed by default, like
// OpenCode's Thought row; expanding shows the assistant prose beneath it.
import { truncateToWidth, type Component, type TuiMouseEvent } from "@earendil-works/pi-tui";
import { AssistantTurn } from "./AssistantTurn.ts";

export class ThoughtTurn implements Component {
	private readonly turn: AssistantTurn;
	private collapsed: boolean;

	constructor(turn: AssistantTurn, collapsed = false) {
		this.turn = turn;
		this.collapsed = collapsed;
	}

	render(width: number): string[] {
		// The label is deliberately canonical. A per-thought timer would make
		// the row (and the rail beside it) shift between otherwise identical
		// frames depending on when the block closed.
		const header = truncateToWidth(
			`${this.collapsed ? "+" : "-"} Thought`,
			Math.max(0, width),
		);
		if (this.collapsed) return [header];
		return [header, ...this.turn.render(width)];
	}

	handleMouse(event: TuiMouseEvent): { handled: boolean; render: boolean } | undefined {
		if (event.type !== "click" || event.button !== "left") return undefined;
		if (event.y === 0) {
			this.collapsed = !this.collapsed;
			return { handled: true, render: true };
		}
		if (this.collapsed) return undefined;
		return this.turn.handleMouse?.({ ...event, y: event.y - 1 });
	}

	refreshSkin(): void {
		this.turn.refreshSkin();
	}

	invalidate(): void {
		this.turn.invalidate();
	}
}
