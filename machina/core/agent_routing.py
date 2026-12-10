"""Deterministic routing metadata for the built-in specialist roster.

The router is token-free: it maps a task to canonical families and a small,
curated set of trigger phrases, then ranks agents by overlap. It never calls a
model and never guesses beyond the declared metadata. Agents without an entry
remain selectable explicitly and through ``list_agents`` keyword search.

Families use the shared ``machina.skills.search`` vocabulary. Triggers are
lowercase phrases; single words match whole tokens, multi-word phrases match
their literal sequence. Weights default to 6 and are capped in aggregate so
one verbose task cannot dominate every specialist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["AgentRoute", "AGENT_ROUTES", "CORE_ROUTER_AGENTS", "score_agent"]


@dataclass(frozen=True)
class AgentRoute:
    families: frozenset[str]
    triggers: tuple[str, ...] = ()


def _route(families: str = "", triggers: tuple[str, ...] = ()) -> AgentRoute:
    return AgentRoute(frozenset(families.split()), triggers)


#: Core roles are declared on the AgentDefs themselves; the tie-break prefers
#: them only when a specialist has no stronger family/trigger signal.
CORE_ROUTER_AGENTS = frozenset({"harness", "researcher", "spec-planner", "coder"})

#: Curated specialty routing. Families make a specialist eligible for a task
#: family; triggers distinguish a review from a build, a RAG pipeline from a
#: generic database task, and so on.
AGENT_ROUTES: dict[str, AgentRoute] = {
    "a11y-architect": _route(
        "implementing reviewing",
        (
            "accessibility",
            "a11y",
            "wcag",
            "screen reader",
            "inclusive design",
            "keyboard navigation",
            "color contrast",
            "accessible",
        ),
    ),
    "agent-evaluator": _route(
        "reviewing",
        ("agent output", "quality rubric", "scorecard", "agent evaluation", "self-evaluation"),
    ),
    "architect": _route(
        "planning",
        (
            "architecture",
            "system design",
            "scalability",
            "technical decision",
            "adr",
            "architectural",
        ),
    ),
    "bengali-reviewer": _route(
        "reviewing documenting",
        ("bengali", "bangla", "unicode normalization", "script-aware"),
    ),
    "build-error-resolver": _route(
        "debugging implementing native-build",
        (
            "build fails",
            "build failed",
            "build error",
            "type error",
            "type errors",
            "compilation error",
            "compile error",
            "typescript error",
        ),
    ),
    "chief-of-staff": _route(
        "",
        (
            "email",
            "slack",
            "line messenger",
            "messenger",
            "inbox",
            "triage messages",
            "draft replies",
        ),
    ),
    "code-architect": _route(
        "planning",
        (
            "feature architecture",
            "implementation blueprint",
            "data flow",
            "interfaces",
            "build order",
        ),
    ),
    "code-explorer": _route(
        "researching",
        (
            "trace execution",
            "execution path",
            "map architecture",
            "explore the codebase",
            "how does",
            "dependency map",
        ),
    ),
    "code-reviewer": _route(
        "reviewing",
        (
            "code review",
            "review the code",
            "review my changes",
            "review this diff",
            "quality review",
            "review code",
        ),
    ),
    "code-simplifier": _route(
        "implementing",
        ("simplify", "simpler", "readability", "clean up code", "cleanup code", "maintainability"),
    ),
    "comment-analyzer": _route(
        "reviewing documenting",
        ("code comments", "comment rot", "docstring", "comments"),
    ),
    "commit-reviewer": _route(
        "implementing reviewing",
        ("commit message", "staged diff", "conventional commit", "review staged"),
    ),
    "conversation-analyzer": _route(
        "researching",
        (
            "conversation transcript",
            "analyze conversation",
            "conversation",
            "hookify",
            "behaviors worth preventing",
        ),
    ),
    "cpp-build-resolver": _route(
        "debugging implementing native-build",
        ("c++ build", "cpp build", "cmake", "linker error", "template error"),
    ),
    "cpp-reviewer": _route("reviewing", ("c++", "cpp", "memory safety", "raii")),
    "csharp-reviewer": _route("reviewing", ("c#", "csharp", ".net", "nullable reference")),
    "dart-build-resolver": _route(
        "debugging implementing native-build",
        ("dart analyze", "flutter build", "pub dependency", "build_runner"),
    ),
    "database-reviewer": _route(
        "implementing reviewing optimizing",
        (
            "sql",
            "postgres",
            "postgresql",
            "migration",
            "schema design",
            "query optimization",
            "database performance",
            "supabase",
        ),
    ),
    "django-build-resolver": _route(
        "debugging implementing native-build",
        ("django error", "django setup", "migration conflict", "collectstatic", "django startup"),
    ),
    "django-reviewer": _route(
        "implementing reviewing",
        ("django", "drf", "django orm", "django migration"),
    ),
    "doc-updater": _route(
        "documenting",
        (
            "update docs",
            "update documentation",
            "documentation",
            "docs",
            "readme",
            "changelog",
            "codemap",
            "guides",
        ),
    ),
    "docs-lookup": _route(
        "documenting researching",
        (
            "library docs",
            "api docs",
            "docs",
            "how to use",
            "context7",
            "documentation lookup",
            "framework docs",
            "latest docs",
        ),
    ),
    "e2e-runner": _route(
        "testing",
        ("e2e", "end-to-end", "playwright", "test journey", "flaky test", "browser test"),
    ),
    "fastapi-reviewer": _route(
        "reviewing", ("fastapi", "pydantic", "dependency injection", "openapi")
    ),
    "flutter-reviewer": _route("reviewing", ("flutter", "dart widget", "state management")),
    "fsharp-reviewer": _route("reviewing", ("f#", "fsharp", "computation expression")),
    "gan-evaluator": _route(
        "testing reviewing",
        ("gan evaluator", "score the live app", "playwright rubric", "evaluate the build"),
    ),
    "gan-generator": _route(
        "implementing",
        ("gan generator", "evaluator feedback", "iterate until quality"),
    ),
    "gan-planner": _route(
        "planning",
        ("gan planner", "product specification", "sprints", "evaluation criteria"),
    ),
    "go-build-resolver": _route(
        "debugging implementing native-build",
        ("go build", "go vet", "golang build", "go compile"),
    ),
    "go-reviewer": _route("reviewing", ("golang", "goroutine", "idiomatic go")),
    "harmonyos-app-resolver": _route(
        "implementing reviewing",
        ("harmonyos", "openharmony", "arkts", "arkui"),
    ),
    "harness-optimizer": _route(
        "optimizing",
        ("harness configuration", "pass@k", "eval-driven", "harness cost", "agent harness"),
    ),
    "healthcare-reviewer": _route(
        "reviewing",
        ("healthcare", "clinical", "phi", "ehr", "emr", "cdss", "medical data"),
    ),
    "homelab-architect": _route(
        "planning",
        ("homelab", "home lab", "home network", "lab network"),
    ),
    "java-build-resolver": _route(
        "debugging implementing native-build",
        ("java build", "maven", "gradle error", "java compiler"),
    ),
    "java-reviewer": _route("reviewing", ("java", "spring boot", "quarkus", "jpa")),
    "kotlin-build-resolver": _route(
        "debugging implementing native-build",
        ("kotlin build", "kotlin compiler", "gradle kotlin"),
    ),
    "kotlin-reviewer": _route("reviewing", ("kotlin", "android", "jetpack compose", "kmp")),
    "loop-operator": _route(
        "implementing",
        ("agent loop", "loop stalled", "autonomous loop", "monitor progress", "intervene safely"),
    ),
    "marketing-agent": _route(
        "planning",
        (
            "marketing",
            "campaign",
            "copywriting",
            "landing page copy",
            "email sequence",
            "social posts",
            "ad copy",
            "content calendar",
        ),
    ),
    "mle-reviewer": _route(
        "reviewing machine-learning",
        (
            "mlops",
            "feature pipeline",
            "model serving",
            "training reproducibility",
            "inference monitoring",
            "machine learning review",
            "model training",
        ),
    ),
    "network-architect": _route(
        "planning",
        (
            "network architecture",
            "multi-site network",
            "enterprise network",
            "network design",
            "network",
        ),
    ),
    "network-config-reviewer": _route(
        "reviewing",
        ("router config", "switch config", "network config", "firewall config"),
    ),
    "network-troubleshooter": _route(
        "debugging",
        (
            "network connectivity",
            "connectivity",
            "dns",
            "routing issue",
            "interface down",
            "packet loss",
            "network troubleshooting",
        ),
    ),
    "opensource-forker": _route(
        "implementing",
        (
            "open source fork",
            "sanitize fork",
            "strip secrets",
            "clean git history",
            "fork for open source",
        ),
    ),
    "opensource-packager": _route(
        "implementing",
        (
            "open source packaging",
            "license",
            "contributing",
            "issue templates",
            "package for open source",
        ),
    ),
    "opensource-sanitizer": _route(
        "securing reviewing",
        (
            "sanitize",
            "leaked secrets",
            "pii",
            "public release",
            "open source audit",
            "credential scan",
        ),
    ),
    "performance-optimizer": _route(
        "optimizing",
        (
            "performance",
            "bottleneck",
            "slow",
            "faster",
            "latency",
            "memory leak",
            "bundle size",
            "profiling",
            "profile",
        ),
    ),
    "php-reviewer": _route("reviewing", ("php", "laravel", "eloquent", "psr-12")),
    "planner": _route(
        "planning",
        ("plan", "complex feature", "refactor plan", "implementation plan"),
    ),
    "pr-test-analyzer": _route(
        "testing reviewing",
        ("test coverage", "pull request tests", "behavioral coverage", "pr tests"),
    ),
    "python-reviewer": _route(
        "reviewing",
        ("python", "pep 8", "pythonic", "python type hints"),
    ),
    "pytorch-build-resolver": _route(
        "debugging implementing machine-learning",
        ("pytorch", "cuda", "tensor shape", "dataloader", "mixed precision", "gradient"),
    ),
    "rag-pipeline-reviewer": _route(
        "reviewing machine-learning",
        ("rag", "retrieval", "chunking", "embedding", "vector store", "retrieval accuracy"),
    ),
    "react-build-resolver": _route(
        "debugging implementing native-build",
        (
            "react build",
            "build error",
            "build failure",
            "vite build",
            "webpack",
            "next.js build",
            "hydration mismatch",
            "jsx compile",
            "react compile",
        ),
    ),
    "react-reviewer": _route(
        "reviewing",
        ("react", "jsx", "tsx", "react hooks", "server component", "react component"),
    ),
    "refactor-cleaner": _route(
        "implementing",
        ("dead code", "unused code", "duplicate code", "knip", "depcheck", "ts-prune", "cleanup"),
    ),
    "ruby-reviewer": _route("reviewing", ("ruby", "rails", "active record", "rspec")),
    "rust-build-resolver": _route(
        "debugging implementing native-build",
        ("rust build", "cargo build", "borrow checker", "cargo.toml"),
    ),
    "rust-reviewer": _route("reviewing", ("rust", "ownership", "lifetimes", "unsafe rust")),
    "security-reviewer": _route(
        "securing reviewing",
        ("security", "vulnerability", "owasp", "injection", "ssrf", "secrets", "crypto"),
    ),
    "seo-specialist": _route(
        "implementing reviewing optimizing",
        (
            "seo",
            "meta tags",
            "structured data",
            "sitemap",
            "robots.txt",
            "core web vitals",
            "keyword mapping",
        ),
    ),
    "silent-failure-hunter": _route(
        "reviewing debugging",
        ("silent failure", "swallowed error", "bad fallback", "error propagation"),
    ),
    "spec-miner": _route(
        "documenting planning",
        ("extract spec", "behavioral spec", "brownfield", "openspec spec", "spec from code"),
    ),
    "swift-build-resolver": _route(
        "debugging implementing native-build",
        ("swift build", "xcode", "spm", "code signing"),
    ),
    "swift-reviewer": _route(
        "reviewing",
        ("swift", "arc", "protocol-oriented", "swift concurrency"),
    ),
    "tdd-guide": _route(
        "testing implementing",
        ("tdd", "test-first", "write tests first", "tests", "test", "coverage"),
    ),
    "type-design-analyzer": _route(
        "reviewing planning",
        ("type design", "invariant", "encapsulation", "type system design"),
    ),
    "typescript-reviewer": _route(
        "reviewing",
        ("typescript", "javascript", "type safety", "async correctness", "node security"),
    ),
    "vue-reviewer": _route(
        "reviewing",
        ("vue", "composition api", "pinia", "nuxt", "reactivity"),
    ),
    # Core roles also get trigger vocabulary; their AgentDef families remain
    # the primary signal, so generic tasks still prefer them.
    "researcher": _route(
        "researching reviewing",
        ("research", "compare", "investigate", "survey", "literature", "sources"),
    ),
    "spec-planner": _route(
        "planning",
        ("openspec", "proposal", "delta spec", "ordered tasks", "change proposal"),
    ),
}


def _matcher(phrase: str) -> re.Pattern[str] | None:
    if " " in phrase:
        return None
    return re.compile(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])")


#: Compile the single-token trigger regexes once; multi-word triggers stay
#: literal substring checks. Warm routing must not recompile 500 patterns.
_TRIGGER_MATCHERS: dict[str, tuple[tuple[str, re.Pattern[str] | None], ...]] = {
    name: tuple((phrase, _matcher(phrase)) for phrase in route.triggers)
    for name, route in AGENT_ROUTES.items()
}


def _trigger_score(name: str, folded_task: str) -> int:
    return min(
        18,
        sum(
            6
            for phrase, matcher in _TRIGGER_MATCHERS.get(name, ())
            if (phrase in folded_task if matcher is None else matcher.search(folded_task))
        ),
    )


def score_agent(
    task: str,
    inferred_families: frozenset[str],
    name: str,
    declared_families: tuple[str, ...] | list[str] = (),
    *,
    folded_task: str | None = None,
) -> tuple[int, int, int, int]:
    """Return ``(total, family_hits, trigger_score, core_tiebreak)``.

    ``core_tiebreak`` is 1 for the core router roles and 0 for specialists,
    so a specialist must beat a core role outright; ties stay core.
    """
    route = AGENT_ROUTES.get(name)
    families = route.families if route is not None else frozenset()
    if declared_families:
        families = families | frozenset(declared_families)
    family_hits = len(families & inferred_families)
    folded = folded_task if folded_task is not None else " ".join(task.casefold().split())
    trigger_score = _trigger_score(name, folded)
    total = family_hits * 10 + trigger_score
    return total, family_hits, trigger_score, 1 if name in CORE_ROUTER_AGENTS else 0
