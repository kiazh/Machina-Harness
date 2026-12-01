import assert from "node:assert/strict";
import { test } from "node:test";
import type { StatusHost } from "../src/app/contracts.ts";
import { MAX_RETAINED_HARNESS_JOBS, StatusController, type HarnessJobView } from "../src/app/status.ts";

const run: HarnessJobView = {
	id: "abcdef012345",
	owner_session_id: "owner",
	session_id: "worker",
	platform: "opencode",
	task: "Write the fixture artifact",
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
};

function activity(next: "open" | "stop" | undefined, changedSession = false) {
	const requests: Array<{ method: string; params: unknown }> = [];
	const opened: string[] = [];
	const messages: string[] = [];
	let sessionId = "current";
	let menus = 0;
	const controller = new StatusController({
		current: () => ({ id: sessionId }),
		screen: () => "chat",
		isExiting: () => false,
		pickCentered: async (_title: string, items: Array<{ value: string }>) => {
			menus++;
			if (changedSession) sessionId = "different";
			assert.deepEqual(items.map(({ value }) => value), ["open", "stop"]);
			return items.find(({ value }) => value === next);
		},
		request: async (method: string, params: unknown) => {
			requests.push({ method, params });
			return { job: { ...run, status: "stopped" } };
		},
		print: (text: string) => { messages.push(text); },
		openFamily: async (id: string) => { opened.push(id); },
		tui: { requestRender: () => {} },
	} as unknown as StatusHost);
	controller.setHarnessJob(run);
	return { controller, requests, opened, messages, menus: () => menus };
}

test("Activity stops the selected Harness run and keeps its conversation accessible", async () => {
	const { controller, requests, opened, messages, menus } = activity("stop");
	await controller.openHarnessJob(run.id);
	assert.deepEqual(requests, [{
		method: "interop.jobs", params: { sessionId: run.owner_session_id, stopJobId: run.id },
	}]);
	assert.deepEqual(opened, []);
	assert.deepEqual(messages, ["Harness run stopped."]);

	await controller.openHarnessJob(run.id);
	assert.deepEqual(opened, [run.session_id]);
	assert.equal(menus(), 1);
});

test("retained harness jobs are bounded and evict finished runs before working ones", async () => {
	const { controller, opened, menus } = activity(undefined);
	const finished = (index: number): HarnessJobView => ({
		...run,
		id: `job-${index}`,
		status: "stopped",
	});
	const overflow = MAX_RETAINED_HARNESS_JOBS + 20;
	for (let index = 0; index < overflow; index++) controller.setHarnessJob(finished(index));
	// The oldest finished run is gone: opening it cannot reach a conversation.
	await controller.openHarnessJob("job-0");
	assert.deepEqual(opened, []);
	// The newest finished run is still retained.
	await controller.openHarnessJob(`job-${overflow - 1}`);
	assert.deepEqual(opened, [run.session_id]);
	// The original running job outlived the finished-run overflow.
	await controller.openHarnessJob(run.id);
	assert.deepEqual(opened, [run.session_id]);
	assert.equal(menus(), 1, "a working run still offers its stop/open menu");
});

test("opening, dismissing, or leaving the run menu sends no stop request", async () => {
	for (const [choice, switched] of [["open", false], [undefined, false], ["stop", true]] as const) {
		const { controller, requests, opened } = activity(choice, switched);
		await controller.openHarnessJob(run.id);
		assert.deepEqual(requests, []);
		assert.deepEqual(opened, choice === "open" ? [run.session_id] : []);
	}
});
