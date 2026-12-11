# Machina 2.7.2

Windows uninstall safety fix.

## Windows uninstall requires an Administrator terminal

`machina uninstall` on Windows now refuses to start unless the terminal is
elevated. It prints a clear message and exits before removing PATH entries,
files, the virtualenv, Docker resources, or the database. Nothing is changed.

This prevents the previous failure mode where a non-elevated uninstall could
partially remove files, hit locked executables, or leave a broken PATH/shim
behind.

- Non-Windows behavior is unchanged.
- If elevation cannot be determined, the uninstall fails closed.
- `machina uninstall --help` still works without elevation.

## Also included

The repository cleanup from 2.7.1: removed roughly 112 MB of dead QA evidence,
trailer/Remotion projects, unused media, historical proof archives, and stale
handoff documents. The npm package remains five files and about 5.4 KB.

## Verification

- Backend: 2054 passed, 125 skipped.
- Windows uninstall guard covered by four tests (non-Windows, elevated,
  non-elevated refusal, and exit-before-removal).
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
