# Skill map and task routing

This page audits every bundled and first-party skill by task family, body size,
and routing role. The harness playbooks own the general process. Skills are
opt-in domain references, read through `skill_read` only when the task needs
one. The pointer is capped at three names and says to read only the matching
skill.

## Per-task minimum and maximum

| Task | Primary skill | Deep reference | Avoid by default |
|---|---|---|---|
| Bug fix | `testing-qa` (168) | `ecc-python-testing` (4,357) | `ecc-tdd-workflow` (4,962) |
| Feature, Python/API | `ecc-python-patterns` (4,141) or `ecc-fastapi-patterns` (3,342) | `ecc-api-design` (3,266), `ecc-contract-first` (1,862) | process skills |
| Feature, web | `web-frontend` (1,006) | `design-taste` (555), `data-visualization` (293) | `web-search` |
| Refactor | `ecc-hexagonal-architecture` (2,301) | `ecc-coding-standards` (3,062) | process skills |
| Performance | `ecc-benchmark-optimization-loop` (477) | `ecc-latency-critical-systems` (430), `cost-optimization` (187) | broad rewrites |
| Code review | `ecc-security-review` (3,100) | `ecc-production-audit` (1,613) | `ecc-tdd-workflow` |
| Research | `research-writing` (203) | `ecc-deep-research` (1,373), `web-search` (93) | `web-frontend` |
| Docs | `docs-communication` (158) | `research-writing` (203) | deep ECC manuals |
| Deployment | `deployment-devops` (157) | `kubernetes-ops` (291), `terraform-iac` (271) | full cloud manuals |
| Security | `prompt-injection-defense` (355) | `ecc-security-review` (3,100), `supply-chain-security` (296) | offense-only skills |
| Data | `data-visualization` (293) | `postgresql-pgvector` (240), `ecc-postgres-patterns` (979) | unrelated ML manuals |
| Agents and MCP | `multi-agent` (214) | `ecc-mcp-server-patterns` (859), `ecc-mcp-dependency-review` (2,134) | process skills |

Token counts are body tokens (`cl100k_base`). The primary is the cheapest
skill that covers the task; the deep reference is read only when the primary
does not answer the question. Reading every skill for a task is a regression.

## Routing rules

- `detect_skill_need` runs before the registry scan. Ordinary turns pay
  0.005–0.04 ms and rank nothing.
- Coding tasks no longer auto-route `ecc-search-first`, `ecc-tdd-workflow`, or
  `ecc-verification-loop`. They remain available for an explicit request.
- Research tasks do not route web-build skills. Implementation tasks do not
  route research-only skills. Web-build tasks do not route `web-search`.
- `web-frontend` now matches React, Vue, Svelte, Next.js, Angular, Vite, and
  Tailwind.

## Full inventory


| Skill | Tokens | Task families | Role | Recommendation |
|---|---:|---|---|---|
| `ecc-coding-standards` | 3062 | - | deep reference | read only after the primary is insufficient |
| `ecc-security-review` | 3100 | - | deep reference | read only after the primary is insufficient |
| `ecc-api-design` | 3266 | - | deep reference | read only after the primary is insufficient |
| `ecc-intent-driven-development` | 3316 | - | deep reference | read only after the primary is insufficient |
| `ecc-fastapi-patterns` | 3342 | - | deep reference | read only after the primary is insufficient |
| `ecc-git-workflow` | 3822 | - | deep reference | read only after the primary is insufficient |
| `ecc-prompt-optimizer` | 3934 | - | deep reference | read only after the primary is insufficient |
| `ecc-python-patterns` | 4141 | - | deep reference | read only after the primary is insufficient |
| `ecc-python-testing` | 4357 | - | deep reference | read only after the primary is insufficient |
| `web-search` | 93 | research | primary | default for its task family |
| `yaml-agent-config` | 110 | backend-api,refactoring | primary | default for its task family |
| `embedding-finetuning` | 143 | research,data-analysis | primary | default for its task family |
| `alembic-migrations` | 151 | backend-api,maintenance | primary | default for its task family |
| `prompt-engineering` | 154 | research | primary | default for its task family |
| `deployment-devops` | 157 | deployment,maintenance | primary | default for its task family |
| `docs-communication` | 158 | documentation | primary | default for its task family |
| `context-runtime` | 165 | backend-api,maintenance | primary | default for its task family |
| `heartbeat-system` | 166 | backend-api,maintenance | primary | default for its task family |
| `testing-qa` | 168 | testing | primary | default for its task family |
| `cli-tui` | 187 | web-build | primary | default for its task family |
| `cost-optimization` | 187 | maintenance,backend-api | primary | default for its task family |
| `skills-system` | 188 | maintenance,documentation | primary | default for its task family |
| `security-sandboxing` | 192 | security-review,backend-api | primary | default for its task family |
| `langgraph` | 198 | backend-api,maintenance | primary | default for its task family |
| `llm-provider` | 202 | backend-api,maintenance | primary | default for its task family |
| `research-writing` | 203 | research,documentation | primary | default for its task family |
| `multi-agent` | 214 | backend-api,maintenance | primary | default for its task family |
| `postgresql-pgvector` | 240 | backend-api,maintenance | primary | default for its task family |
| `rag-pipeline` | 252 | backend-api,data-analysis | primary | default for its task family |
| `grpc-services` | 266 | backend-api | primary | default for its task family |
| `terraform-iac` | 271 | deployment,maintenance | primary | default for its task family |
| `feature-flags` | 274 | deployment,backend-api | primary | default for its task family |
| `memory-management` | 275 | backend-api,maintenance | primary | default for its task family |
| `chaos-engineering` | 283 | testing,maintenance | primary | default for its task family |
| `kubernetes-ops` | 291 | deployment,debugging,maintenance | primary | default for its task family |
| `data-visualization` | 293 | data-analysis | primary | default for its task family |
| `supply-chain-security` | 296 | security-review,deployment | primary | default for its task family |
| `redis-caching` | 299 | backend-api,maintenance | primary | default for its task family |
| `background-jobs` | 309 | backend-api,deployment | primary | default for its task family |
| `incident-response` | 312 | debugging,maintenance | primary | default for its task family |
| `rate-limiting` | 315 | backend-api | primary | default for its task family |
| `observability-otel` | 320 | debugging,maintenance | primary | default for its task family |
| `prompt-injection-defense` | 355 | security-review | primary | default for its task family |
| `ecc-latency-critical-systems` | 430 | - | primary | default for its task family |
| `ecc-benchmark-optimization-loop` | 477 | - | primary | default for its task family |
| `ecc-api-connector-builder` | 544 | - | primary | default for its task family |
| `design-taste` | 555 | design-extraction,design-review | primary | default for its task family |
| `persistent-service` | 680 | deployment,backend-api | primary | default for its task family |
| `fast-anything` | 818 | performance-tuning,native-build | primary | default for its task family |
| `ecc-mcp-server-patterns` | 859 | - | primary | default for its task family |
| `ecc-postgres-patterns` | 979 | - | primary | default for its task family |
| `web-frontend` | 1006 | web-build,frontend-review | primary | default for its task family |
| `ecc-documentation-lookup` | 1089 | - | primary | default for its task family |
| `ecc-agent-introspection-debugging` | 1102 | - | primary | default for its task family |
| `ecc-verification-loop` | 669 | - | process | explicit only; playbook owns this loop |
| `ecc-search-first` | 1687 | - | process | explicit only; playbook owns this loop |
| `ecc-tdd-workflow` | 4962 | - | process | explicit only; playbook owns this loop |
| `ecc-agent-harness-construction` | 443 | - | quarantined | rewrite or remove: scanner blocks it |
| `ecc-cost-aware-llm-pipeline` | 1463 | - | quarantined | rewrite or remove: scanner blocks it |
| `ecc-agent-architecture-audit` | 2354 | - | quarantined | rewrite or remove: scanner blocks it |
| `ecc-error-handling` | 2590 | - | quarantined | rewrite or remove: scanner blocks it |
| `ecc-docker-patterns` | 3545 | - | quarantined | rewrite or remove: scanner blocks it |
| `ecc-content-hash-cache-pattern` | 1235 | - | reference | deep reference for its family |
| `ecc-deep-research` | 1373 | - | reference | deep reference for its family |
| `ecc-growth-log` | 1466 | - | reference | deep reference for its family |
| `ecc-iterative-retrieval` | 1507 | - | reference | deep reference for its family |
| `ecc-regex-vs-llm-structured-text` | 1554 | - | reference | deep reference for its family |
| `ecc-architecture-decision-records` | 1588 | - | reference | deep reference for its family |
| `ecc-production-audit` | 1613 | - | reference | deep reference for its family |
| `model-extraction-relu` | 1689 | security-offense,machine-learning | reference | deep reference for its family |
| `ecc-contract-first` | 1862 | - | reference | deep reference for its family |
| `ecc-inherit-legacy-style` | 1872 | - | reference | deep reference for its family |
| `ecc-repo-scan` | 1883 | - | reference | deep reference for its family |
| `ecc-codebase-onboarding` | 1907 | - | reference | deep reference for its family |
| `ecc-agent-security-hardening` | 1990 | - | reference | deep reference for its family |
| `ecc-eval-harness` | 2012 | - | reference | deep reference for its family |
| `ecc-prompt-caching-strategy` | 2047 | - | reference | deep reference for its family |
| `ecc-mcp-dependency-review` | 2134 | - | reference | deep reference for its family |
| `caffe-from-source` | 2230 | machine-learning,native-build | reference | deep reference for its family |
| `ecc-hexagonal-architecture` | 2301 | - | reference | deep reference for its family |
| `ecc-database-migrations` | 2699 | - | reference | deep reference for its family |
| `ecc-deployment-patterns` | 2809 | - | reference | deep reference for its family |

Total: **82 skills**, **104,050 body tokens**.

## Quarantined by the injection scanner

- `ecc-agent-architecture-audit` (2354 tokens): Skill content contains potential prompt injection pattern (matched: system\s+prompt...)
- `ecc-agent-harness-construction` (443 tokens): Skill content contains potential prompt injection pattern (matched: system\s+prompt...)
- `ecc-cost-aware-llm-pipeline` (1463 tokens): Skill content contains potential prompt injection pattern (matched: system\s+prompt...)
- `ecc-docker-patterns` (3545 tokens): Skill content contains potential prompt injection pattern (matched: exfiltrat\w*...)
- `ecc-error-handling` (2590 tokens): Skill content contains potential prompt injection pattern (matched: developer\s+message...)

These skills are currently unreachable through search. They stay as vendored data until rewritten or removed from the curated bundle.
