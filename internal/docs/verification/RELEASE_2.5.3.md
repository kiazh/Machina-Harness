# Machina 2.5.3

Patch release for the first-launch setup path.

## Install

```bash
npm install -g machina-harness
machina
```

## Fix

npm 11 blocks package lifecycle scripts unless the user opts in with
`--allow-scripts`. The 2.5.2 postinstall therefore printed a warning and did
not run on a default install.

2.5.3 removes the npm postinstall entirely. `npm install` installs the launcher;
the first `machina` launch verifies the pinned release, installs the runtime,
and starts the guided Setup. There is no lifecycle warning and no extra flag.

Homebrew, Bun, and the release tarball behave the same way: run `machina` once.

## Upgrade

Existing installs keep their `.env`, database, memory, and sessions. Replace
the launcher with 2.5.3 and run `machina`.

## Notes

- The 2.5.2 GitHub release remains available.
- Docker remains optional.
- The launcher requires Node.js 22.19 or newer.
