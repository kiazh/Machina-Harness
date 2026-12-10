---
name: design-review
description: Review a screen, flow, or UI change for accessibility, layout, writing, typography, color, polish, and motion. Returns evidence-ranked findings and a verdict.
triggers:
- design review
- ui
- ux
- ui review
- ux review
- interface review
- accessibility
- a11y
- responsive
- layout
- typography
- contrast
- motion
- animation
- button
- screen
- component
version: 1.0.0
schema_version: 2
skill_id: design-review
task_families:
- design-review
- frontend-review
capabilities:
- accessibility
- layout
- responsive-ui
- visual-audit
- design-taste
aliases:
- interface-review
- ui-audit
- accessibility-review
stack:
  languages:
  - html
  - css
  - javascript
  - typescript
  frameworks: []
  independent: true
preconditions:
- A screen, flow, or changed UI to review
- Access to the rendered page, or a stated limitation
required_tools: []
exclusions:
- Backend-only changes with no user-facing surface
- Copy-only review with no labels, errors, or interface text
- Visual design from scratch with no existing screen to inspect
sections:
- id: scope-and-evidence
  heading: Scope and Evidence
  stage: plan
  requires_sections: []
- id: domain-review
  heading: Domain Review
  stage: review
  requires_sections:
  - scope-and-evidence
- id: verify
  heading: Verify and Report
  stage: verify
  requires_sections:
  - domain-review
---

# Design review

Review the interface, not your taste. A finding needs evidence: a source line,
a rendered state, or a measured value. A style you merely dislike is not a
finding.

## Scope and evidence

Resolve one screen, flow, or changed surface. Include empty, loading, error,
disabled, and 320px states. State what you did not inspect. For a diff, review
the surfaces the changed files render, not just the files.

Read the project's framework, tokens, component library, breakpoints, and
written conventions before judging. Write fixes in the project's own idiom.
Cite `path:line` for source findings. For visual claims, inspect the rendered
page at the project's widths; otherwise mark the claim `Not verified`.

## Hard triggers

These are HIGH on sight, regardless of the style guide:

- An interactive control with no accessible name.
- A keyboard-reachable control with no visible focus indicator.
- A pointer-only path with no keyboard equivalent.
- Motion or autoplay that ignores `prefers-reduced-motion`.
- Content or a control clipped, overlapped, or unreachable at 320px or 200% zoom.
- Text that fails its required contrast ratio on the rendered background.
- Meaning carried by color alone.
- A destructive action with no confirmation or undo.
- Truncated content with no way to reach the full value.
- An error that names no recovery.

## Domain review

Review in this order so foundational failures are not hidden by polish:

1. **Accessibility.** Names, roles, keyboard order, focus, forms, announcements, zoom, reduced motion.
2. **Layout.** Grouping, alignment, reading order, resize, translation, overflow, 320px reflow.
3. **Writing.** Labels and actions say what happens. Errors name the fix. Empty states say the next step.
4. **Typography.** Scale, line length, wrapping, truncation, numeric alignment, punctuation.
5. **Color.** Semantic tokens, one meaning per color, measured contrast, dark mode.
6. **Surface and icon polish.** Radius follows nesting, shadows for elevation, borders for structure, icons use `currentColor`, one library per surface.
7. **Motion.** Purpose, duration, easing, reduced motion, no meaning carried by motion alone.

## Prefer the cheaper fix

Take the earliest fix that works:

1. Delete the element, animation, or redundant ARIA.
2. Use the native element or the browser's own focus ring.
3. Reuse an existing token, spacing step, component, or motion curve.
4. Correct the value to the project's system.
5. Add a token, wrapper, or attribute only when the first four cannot work.

## Optional stacks

- **Astryx** projects: use the project's `astryx docs` and `astryx component`
  output, its components and tokens. Do not guess props or restyle around the
  system.
- **UI SDK** projects: use `@ui-sdk/*` behavior primitives for focus, keyboard,
  selection, popup, and drag. Do not hand-roll the ARIA they own.

## Verify

Run the project's type check, lint, and build. Render at 320px, each project
breakpoint and 1px below it, and a wide desktop. For local pages use
`web_verify` or `browser_verify`; for a public reference use `web_browse` or
`design_extract`. Re-run after fixes. A check you cannot run is `Not verified`,
never a pass.

## Report

Return one table ranked by severity, then reach. Separate blockers from nits.
One root cause is one finding, with every confirmed location. End with a
verdict: `Approve`, `Approve with findings`, or `Block`. State coverage and
what was not inspected.
