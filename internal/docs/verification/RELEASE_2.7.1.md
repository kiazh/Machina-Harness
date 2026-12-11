# Machina 2.7.1

Repository cleanup release. No runtime behavior changes.

## Cleanup

- Removed roughly 112 MB of dead documentation and media: one-off QA
  screenshots, trailer/Remotion projects, unused README media, historical
  proof archives, old release notes, and stale handoff documents.
- Kept the user-facing docs, current release notes, OAuth certification
  evidence, architecture, setup, MCP, and operational guides.
- Fixed the remaining MCP interop reference to point at the test suite instead
  of a deleted proof archive.

The npm package is unchanged in scope: five files, about 5.4 KB. Documentation
was never part of the npm tarball or the installed setup source; this release
only makes the repository and source checkout lighter.

## Verification

- Backend: 2050 passed, 125 skipped.
- Ruff check and format clean.
- Reproducible launcher and setup-source builds verified.
- Wheel/sdist artifact checks pass.

## Install

```bash
npm install -g machina-harness
machina
```

Existing installs keep their database, `.env`, OAuth grants, memory, and
sessions.
