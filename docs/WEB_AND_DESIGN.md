# Design and web work: workflows, routing, and optional backends

This page covers the two surfaces that were previously a pile of tools without
one workflow: interface work and web/computer work. Both now have a compact
deterministic playbook, a skill when domain detail is needed, and an explicit
fallback policy.

## Design and UI/UX

### What existed

- `design_extract` reads a public site's rendered tokens and derives deterministic taste principles.
- `design_rules` turns measured values into if/then principles.
- `design-taste` is a compact first-party skill for extracting a visual system.
- `web-frontend` covers semantic HTML, layout, responsive design, accessibility, forms, SEO, and browser checks.
- `web_verify` and `browser_verify` run local browser checks.
- `computer` can drive native apps and a private browser.

The gap was orchestration: nothing told the model to resolve scope, review in
the right order, separate hard accessibility failures from taste, verify at
the project's widths, and report evidence.

### What now exists

`machina/core/playbooks.py` adds a **design and UI** playbook (259 tokens,
only injected for design tasks). It requires:

1. Scope, including empty/loading/error/disabled/320px states.
2. Recon of framework, tokens, components, breakpoints, and written conventions.
3. Review order: accessibility, layout, writing, typography, color, surface/icon polish, motion.
4. Hard triggers that are HIGH regardless of style.
5. Evidence: `file:line` for source, rendered state for visual claims, `Not verified` otherwise.
6. The cheaper-fix ladder: delete, native element, existing token, correct value, add last.
7. Verification at 320px, each breakpoint, and a wide viewport.
8. One ranked findings table and a verdict.

`skills/design-review/SKILL.md` (713 body tokens, read on demand) holds the
domain detail behind that playbook. It is first-party, not a copied bundle.

### What the referenced projects changed

**[jakubkrehel/skills](https://github.com/jakubkrehel/skills)** is the best
public source for interface review rules. Its `better-*` skills cover
accessibility, layout, writing, typography, colors, surfaces, and motion, plus
`build-design`, `interface-review`, and `viewport-audit`. We distilled the
workflow and hard triggers into `design-review` and the design playbook rather
than vendoring 17 skills and their large reference trees. The originals remain
installable for teams that want the full manuals.

**[meta/astryx](https://github.com/meta/astryx)** is a React 19 + StyleX design
system with 150+ components, themes, templates, and a CLI built for people and
agents. It is an **optional stack**, not a Machina dependency.

**[vercel-labs/ui](https://github.com/vercel-labs/ui)** is a behavior SDK for
keyboard, focus, selection, popup, and drag, with React/Vue/Svelte/Solid/Web
Component/Angular adapters. It is also optional.

Optional stack guidance lives in the modular registry
`machina/core/ui_stacks.py`, not in the base playbook or skill. Each entry owns
its prompt pattern, package names, and compact guidance. For a design task,
guidance is appended only when the prompt names the stack (`astryx`, `@ui-sdk`,
`UI SDK`) or the workspace's `package.json` / `packages/*/package.json` /
`apps/*/package.json` manifests declare `astryx`/`@astryx/*` or `@ui-sdk/*`.
Ordinary design tasks stay byte-identical to the base playbook, and each
matched stack adds ~34-35 tokens. Manifest detection is read-only, bounded
(25 files, 256 KB each, stat-cached), and malformed or oversized manifests are
ignored. `design-review` lists `astryx`, `ui-sdk`, and `@ui-sdk` as triggers
so mentioning either stack selects the review skill explicitly.

## Web, scraping, and computer use

### Routing table

| Task | First route | Escalate to | Do not |
|---|---|---|---|
| Public static page, API, JSON, PDF | `web_extract` | `web_browse` if the result is an app shell | open a browser first |
| JS-rendered public page, read-only | `web_browse` | `computer` private browser if it times out or needs interaction | retry the same URL unchanged |
| Multi-page crawl | `web_crawl` | `web_research` for search-first discovery | crawl an authenticated area |
| Public search | `web_search` | open the actual pages; `web_research` to index | cite snippets as evidence |
| Clicks, typing, login, download, real session | `computer` (private browser or OpenCLI) | Skyvern if configured for a complex vision workflow | ask for credentials in chat |
| Local app or HTML artifact | `browser_verify` / `web_verify` | fix the failed assertion, then rerun | claim a pass without rendered evidence |
| Learn a site's visual system | `design_extract` | inspect the returned tokens and principles | copy values from a screenshot |

`machina/core/playbooks.py` adds a **web task** playbook (224 tokens, only
injected for web tasks). It enforces the order, one-level escalation, no
repeated identical calls, URL/route evidence, and a two-failure stop with the
exact failure and the next backend.

### Skyvern and Lightpanda

**[Skyvern](https://github.com/Skyvern-AI/skyvern)** is a vision-driven browser
automation service and Playwright SDK for workflows on sites the harness has
never seen. It is a good **last-resort** backend for complex multi-step
flows where DOM selectors are unreliable. It is not the default: it needs a
local server or cloud account, an LLM, and a heavier runtime. Machina's
`computer` private browser and `web_browse` cover the common cases first.

**[Lightpanda](https://github.com/lightpanda-io/browser)** is a Zig headless
browser built for agents, with CDP and `fetch --dump markdown`. It is a good
**fast path** for text-only JavaScript pages and crawling. It does not replace
Chromium for screenshots, visual review, or rich interaction. Use it when it
is installed, and fall back to Chromium on any failure.

`machina/core/web_backends.py` reports availability without launching anything
or printing credentials. `harness_status` includes a `web_backends` section:

- `lightpanda.installed` and `binary`
- `skyvern.configured` and `base_url`

Operators enable them with `MACHINA_LIGHTPANDA_BIN` or
`SKYVERN_BASE_URL` + `SKYVERN_API_KEY`. They are optional adapters, not bundled
dependencies, so a default install stays one-click and fast.

## Token policy

- No new always-on prompt text. The design and web playbooks appear only when
  the task classifier selects them.
- `design-review` is 713 body tokens and loads only through `skill_read`.
- Optional UI stack guidance (`machina/core/ui_stacks.py`) is injected only on
  a prompt or workspace-manifest match; no stack is mentioned always-on.
- Optional backend detection is a local PATH/env check and appears only in
  `harness_status` output.
- The web playbook forbids repeating the same failing call. That is both a
  quality rule and a token rule: retries are billed.
