// `/skills` RPC adapter: the request shapes behind the SkillsMenu bindings.
//
// Interface invariants:
// - Every function is a pure request projection over the command host's
//   `request`; no menu or controller state is owned here.
// - `skillsCatalog` keeps the legacy `skills.list` browse shape and presents
//   disabled skills honestly (applicability `excluded`, reason `disabled`).
// - `skillsPreview` stays call-free: no turn, provider, tool, install or
//   approval is reachable through the route preview.
import type {
	SkillsCandidate,
	SkillsDetailsSkill,
	SkillsFilters,
	SkillsPreviewResult,
	SkillsSearchParams,
	SkillsSearchResult,
	SkillsSectionParams,
	SkillsSectionResult,
} from "../components/SkillsMenu.ts";

/** The narrow request seam the adapter needs from the command host. */
export interface SkillsRequestHost {
	request<T>(method: string, params?: Record<string, unknown>): Promise<T>;
}

/** `skills.search` binding: the pane's closed filter object goes as-is. */
export function skillsSearch(host: SkillsRequestHost, params: SkillsSearchParams): Promise<SkillsSearchResult> {
	return host.request<SkillsSearchResult>("skills.search", {
		query: params.query,
		filters: params.filters,
		limit: params.limit,
		...(params.cursor ? { cursor: params.cursor } : {}),
	});
}

/**
 * Empty-query browse for the skills menu: the full catalog (`skills.list`,
 * the legacy authorization-guarded handler) shaped like a search result so
 * opening `/skills` lists every skill immediately. Disabled skills are
 * shown honestly (applicability `excluded`, reason `disabled`) — browsing
 * intentionally surfaces them; the automatic selector never does.
 */
export async function skillsCatalog(
	host: SkillsRequestHost,
	filters: SkillsFilters = {
		task_family: "",
		capability: "",
		source: [],
		enabled: null,
		include_excluded: true,
	},
): Promise<SkillsSearchResult> {
	const { skills } = await host.request<{
		skills: Array<{ name: string; description: string; sourceType?: string; enabled?: boolean }>;
	}>("skills.list", { filters: { ...filters, source: [...filters.source] } });
	const candidates: SkillsCandidate[] = (Array.isArray(skills) ? skills : []).map((skill) => {
		const enabled = skill.enabled !== false;
		return {
			skillId: skill.name,
			name: skill.name,
			contentRevision: "",
			score: 0,
			scoreComponents: {},
			matchedPhrases: [],
			matchedCapabilities: [],
			applicability: enabled ? "applicable" : "excluded",
			reasons: enabled ? [] : ["disabled"],
			workflowStages: [],
			explanation: "catalog browse",
			sourceType: skill.sourceType ?? "",
			trust: skill.sourceType === "builtin-ecc" ? "bundled" : "local",
			enabled,
		};
	});
	return {
		query: "",
		filters: { ...filters, source: [...filters.source] },
		limit: candidates.length,
		browse: true,
		candidates,
		catalogRevision: "",
		queryDescriptorRevision: "",
		policyRevision: "",
		nextCursor: null,
		diagnostics: {},
	};
}

/** Details read: the legacy `skills.show` contract (case-insensitive id). */
export async function skillsDetails(host: SkillsRequestHost, skillId: string): Promise<SkillsDetailsSkill> {
	const { skill } = await host.request<{ skill: SkillsDetailsSkill }>("skills.show", { name: skillId });
	return skill;
}

/** Call-free route preview: no turn, provider, tool, install or approval. */
export function skillsPreview(host: SkillsRequestHost, request: string): Promise<SkillsPreviewResult> {
	return host.request<SkillsPreviewResult>("skills.preview_route", { request, context: {} });
}

/** Version-bound section read: exact passage for the shown revision (§12.2). */
export function skillsSection(host: SkillsRequestHost, params: SkillsSectionParams): Promise<SkillsSectionResult> {
	return host.request<SkillsSectionResult>("skills.section", {
		skillId: params.skillId,
		...(params.contentRevision ? { contentRevision: params.contentRevision } : {}),
		...(params.section ? { section: params.section } : {}),
		...(params.offset !== undefined ? { offset: params.offset } : {}),
		budget: params.budget ?? 800,
	});
}
