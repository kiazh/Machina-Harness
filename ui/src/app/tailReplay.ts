// Hidden-session tail replay: re-enter buffered blocks with their live identity.
//
// Interface invariants:
// - Historical blocks go through the resume path (`replay`); ACTIVE blocks
//   (streaming text, a running tool) re-enter through the live event path with
//   their turn/tool identity, so the completion events that follow reconcile
//   them instead of duplicating text or stranding a "running…" tool.
// - This module only reads a tail; it never mutates the buffer or emits RPCs.
import type { SessionInfo } from "../protocol.ts";
import { tailEntries, type TailBlock } from "../tail.ts";
import type { SessionTranscript } from "./contracts.ts";

/** The transcript operations a tail replay needs. */
export interface TailReplayHost {
	readonly transcript: SessionTranscript;
}

/**
 * Replay a consumed hidden-session tail in rendered order. Historical
 * blocks re-enter through the resume path; ACTIVE blocks (streaming text,
 * a running tool) re-enter through the live event path carrying their
 * turn/tool identity, so the completion events that follow reconcile them
 * — instead of a historical copy duplicating the text and a "running…"
 * notice stranding a tool whose completion can no longer find its card
 * (review round 3, F12).
 */
export function replayTail(host: TailReplayHost, session: SessionInfo, tail: TailBlock[]): void {
	for (const block of tail) {
		if (block.kind === "assistant" && !block.completed) {
			host.transcript.apply({
				protocolVersion: 2,
				sessionId: session.id,
				turnId: block.turnId,
				type: "message.delta",
				text: block.text,
			});
		} else if (block.kind === "tool" && !block.settled) {
			host.transcript.apply({
				protocolVersion: 2,
				sessionId: session.id,
				turnId: block.turnId,
				type: "tool.start",
				id: block.id,
				name: block.name,
				args: {},
			});
		} else {
			host.transcript.replay(tailEntries([block]));
		}
	}
}
