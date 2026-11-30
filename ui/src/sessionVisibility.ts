// Session-list visibility for the Harness surface.
//
// Maki's resident chat, delegated workers and archived leftovers are not
// top-level user sessions. They stay reachable for debugging through the
// Activity "workers" toggle (and the pickers' --all flag), but the default
// view is clean user conversations only.
import type { SessionInfo } from "./protocol.ts";

/** True for resident, delegated-child, or archived sessions. */
export function isWorkerSession(session: SessionInfo): boolean {
	return Boolean(session.isResident) || Boolean(session.parentSessionId) || session.status === "archived";
}

/** Apply the default clean view unless the caller explicitly shows workers. */
export function visibleSessionChoices(sessions: SessionInfo[], showWorkers = false): SessionInfo[] {
	return showWorkers ? sessions : sessions.filter((session) => !isWorkerSession(session));
}
