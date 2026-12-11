# Machina 2.8.1

OpenCode Go reasoning-effort and routing fixes.

## Ember reasoning efforts

Muse Ember models on OpenCode Go expose the full effort ladder:
`minimal`, `low`, `medium`, `high`, `xhigh`, and `max`. Machina now sends
`reasoning_effort` for Ember routes, so `MACHINA_REASONING_EFFORT` and the
saved setting reach the model instead of being ignored.

The DeepSeek routes keep their existing `thinking` toggle and do not receive
the Ember effort field.

## Stable OpenCode Go sessions

OpenCode Go routes requests by conversation. Machina now forwards its session
id in `x-opencode-session` on each inference request, keeping one conversation
on a stable route instead of falling back to the provider-level placeholder.

## npm publishing

Nightly and stable npm publishes now use OIDC trusted publishing from GitHub
Actions. The nightly tarball path is passed explicitly, so `npm publish` no
longer interprets it as a GitHub shorthand.

## Verification

- Backend: 2065 passed, 125 skipped.
- Architecture ratchet clean.
- Ruff check and format clean.
- Reproducible launcher and setup-source builds verified.

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
