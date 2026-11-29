// Extracted `/skills` RPC adapter: request shapes and the catalog browse
// projection stay identical to the former CommandController private methods.
import assert from "node:assert/strict";
import { test } from "node:test";
import {
	skillsCatalog,
	skillsSearch,
	skillsSection,
	type SkillsRequestHost,
} from "../src/app/commandsSkills.ts";

function host(responses: Record<string, unknown>): {
	host: SkillsRequestHost;
	calls: Array<{ method: string; params?: Record<string, unknown> }>;
} {
	const calls: Array<{ method: string; params?: Record<string, unknown> }> = [];
	return {
		host: {
			async request<T>(method: string, params?: Record<string, unknown>): Promise<T> {
				calls.push({ method, params });
				return responses[method] as T;
			},
		},
		calls,
	};
}

const filters = {
	task_family: "",
	capability: "",
	source: ["local"],
	enabled: null,
	include_excluded: true,
};

test("skills search forwards the closed filter object and only an explicit cursor", async () => {
	const { host: requestHost, calls } = host({ "skills.search": { candidates: [] } });
	await skillsSearch(requestHost, { query: "test", filters, limit: 20 });
	await skillsSearch(requestHost, { query: "test", filters, limit: 20, cursor: "next" });

	assert.deepEqual(calls[0]?.params, { query: "test", filters, limit: 20 });
	assert.deepEqual(calls[1]?.params, { query: "test", filters, limit: 20, cursor: "next" });
});

test("catalog browse surfaces disabled skills honestly and keeps the filter snapshot", async () => {
	const { host: requestHost, calls } = host({
		"skills.list": {
			skills: [
				{ name: "enabled", description: "on", sourceType: "builtin-ecc", enabled: true },
				{ name: "disabled", description: "off", sourceType: "local", enabled: false },
			],
		},
	});
	const result = await skillsCatalog(requestHost, filters);

	assert.deepEqual(calls[0], {
		method: "skills.list",
		params: { filters: { ...filters, source: ["local"] } },
	});
	assert.deepEqual(result.candidates.map((candidate) => candidate.applicability), ["applicable", "excluded"]);
	assert.deepEqual(result.candidates[1]?.reasons, ["disabled"]);
	assert.equal(result.candidates[0]?.trust, "bundled");
	assert.equal(result.candidates[1]?.trust, "local");
	assert.equal(result.query, "");
	assert.equal(result.browse, true);
});

test("section reads default to the 800-token budget and omit absent fields", async () => {
	const { host: requestHost, calls } = host({ "skills.section": { skillId: "s" } });
	await skillsSection(requestHost, { skillId: "s" });
	await skillsSection(requestHost, { skillId: "s", contentRevision: "r", section: "Usage", offset: 4, budget: 10 });

	assert.deepEqual(calls[0]?.params, { skillId: "s", budget: 800 });
	assert.deepEqual(calls[1]?.params, {
		skillId: "s",
		contentRevision: "r",
		section: "Usage",
		offset: 4,
		budget: 10,
	});
});
