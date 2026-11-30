// Extracted status-row projections: agent, harness, shell and session rows
// keep the same visibility, ordering and bounded-detail rules after moving out
// of StatusController.
import assert from "node:assert/strict";
import { test } from "node:test";
import type { ShellJob } from "../src/activity.ts";
import type { FamilySession } from "../src/features/index.ts";
import type { SessionInfo } from "../src/protocol.ts";
import {
	type HarnessJobView,
	statusAgentRows,
	statusHarnessJobRows,
	statusSessionRows,
	statusShellRows,
} from "../src/app/statusRows.ts";
import { visibleSessionChoices } from "../src/sessionVisibility.ts";

function session(id: string, title = id): SessionInfo {
	return {
		id,
		title,
		model: "m",
		provider: "p",
		status: "active",
		lastActivity: null,
	};
}

const MAIN = session("main", "Main");
const CHILD = session("child", "Child");

const family: FamilySession[] = [
	{ session: MAIN, main: true, running: false },
	{ session: CHILD, main: false, running: true },
];

function harness(id: string, owner: string, overrides: Partial<HarnessJobView> = {}): HarnessJobView {
	return {
		id,
		owner_session_id: owner,
		session_id: owner,
		platform: "opencode",
		task: "task",
		status: "running",
		needs_input: false,
		started_at: null,
		ended_at: null,
		exit_code: null,
		command: [],
		stdout: "",
		stderr: "",
		error: "",
		progress: [],
		...overrides,
	};
}

test("agent rows keep main first and include live turns outside the family", () => {
	const agents = statusAgentRows(
		family,
		{
			activeToolLabel: (id) => id === "child" || id === "outside" ? "terminal" : undefined,
			queuedSteering: (id) => id === "main" ? ["queue"] : [],
			inFlightSessions: () => ["child", "outside"],
		},
		(id) => id === "main" ? 2 : 0,
	);

	assert.deepEqual(agents.map((row) => row.id), ["agent:main", "agent:child", "agent:outside"]);
	assert.equal(agents[0]?.label, "Main · Main");
	assert.equal(agents[0]?.detail, "m · 3 queued");
	assert.equal(agents[1]?.state, "running");
	assert.equal(agents[1]?.detail, "m · tool terminal");
	assert.equal(agents[2]?.label, "Session outside");
	assert.equal(agents[2]?.detail, "tool terminal");
});

test("harness rows hide runs outside the visible family and map needs-input", () => {
	const rows = statusHarnessJobRows(
		[
			harness("visible", CHILD.id, {
				needs_input: true,
				status: "paused",
				command: ["opencode", "run"],
				started_at: "2026-01-01T00:00:00Z",
			}),
			harness("hidden", "stranger"),
		],
		family,
		MAIN.id,
	);

	assert.deepEqual(rows.map((row) => row.id), ["harness-job:visible"]);
	assert.equal(rows[0]?.state, "needs input");
	assert.equal(rows[0]?.detail, "needs direction");
});

test("session rows pin the visible chat first and derive live state from turns", () => {
	const live = new Set([CHILD.id]);
	const rows = statusSessionRows(
		[
			{ ...CHILD, workspaceRoot: "/w/child", lastActivity: "2026-01-02T00:00:00Z" },
			{ ...MAIN, lastActivity: "2026-01-01T00:00:00Z" },
		],
		{ currentId: MAIN.id, live, defaultProject: "global" },
	);

	assert.deepEqual(rows.map((row) => row.id), ["session:main", "session:child"]);
	assert.equal(rows[0]?.state, "inactive", "a persisted active row is not a live turn");
	assert.equal(rows[1]?.state, "active");
	assert.ok(rows[1]?.logs?.includes("Project: child"));
});

test("session rows mark resident, child and archived sessions as worker-only", () => {
	const rows = statusSessionRows(
		[
			{ ...MAIN, id: "user" },
			{ ...session("maki", "Maki"), isResident: true },
			{ ...session("child-worker", "Worker"), parentSessionId: "user" },
			{ ...session("old", "Old worker"), status: "archived", parentSessionId: "user" },
		],
		{ currentId: "user", live: new Set(), defaultProject: "global" },
	);

	assert.equal(rows.find(row => row.id === "session:user")?.worker, false);
	assert.equal(rows.find(row => row.id === "session:maki")?.worker, true);
	assert.equal(rows.find(row => row.id === "session:child-worker")?.worker, true);
	assert.equal(rows.find(row => row.id === "session:old")?.worker, true);
	assert.ok(rows.find(row => row.id === "session:maki")?.logs?.includes("Kind: resident (Maki)"));
});

test("the default session picker keeps only top-level user chats", () => {
	const sessions: SessionInfo[] = [
		{ ...MAIN, id: "user" },
		{ ...session("maki", "Maki"), isResident: true },
		{ ...session("worker", "Worker"), parentSessionId: "user" },
		{ ...session("archived", "Archived"), status: "archived" },
	];

	assert.deepEqual(visibleSessionChoices(sessions).map(session => session.id), ["user"]);
	assert.deepEqual(
		visibleSessionChoices(sessions, true).map(session => session.id),
		["user", "maki", "worker", "archived"],
	);
});

test("shell rows bound output to the recent evidence window", () => {
	const job: ShellJob = {
		id: "job",
		command: "pytest",
		status: "running",
		foreground: true,
		output: Array.from({ length: 20 }, (_, index) => `line ${index + 1}`).join("\n"),
	};
	const rows = statusShellRows([{ sessionId: MAIN.id, job }], new Map([[MAIN.id, "Main"]]));

	assert.equal(rows[0]?.id, "shell:main:job");
	assert.equal(rows[0]?.detail, "Foreground shell · Main");
	assert.deepEqual(rows[0]?.preview, ["line 18", "line 19", "line 20"]);
	assert.ok(rows[0]?.logs?.includes("line 9"));
	assert.ok(!rows[0]?.logs?.includes("line 8"), "output is bounded to the last 12 lines");
});
