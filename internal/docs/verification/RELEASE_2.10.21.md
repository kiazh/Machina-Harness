# Machina 2.10.21

Replace the legacy desktop UI with the Rust/Tauri Maki app.

## What changed

- Setup provisions `Maki.app` from bundled `maki/` sources and launches it; `/agent start` opens Maki. The legacy `MachinaNotch.app` is terminated and removed from `~/Applications`.
- Maki always retires the legacy notch process; `MAKI_KEEP_LEGACY` is gone.
- Release source archives include `maki/` (excluding build output and benchmark fixtures) and `web/`.
- Auto-update remains enabled by default for interactive launches, `machina update`, and the managed background service.

## Verification

- Local Maki.app provisioning, launch, and `/agent start` exercised on macOS with the Rust/Tauri build.
- Existing Python resident/update tests and hosted web client checks pass on the release commit.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.21.tgz`: `a0c817d149a20f863fc0a63b43cabc98d1e82da049b2ed2c9650ba1667467bed`
- `machina-setup-source-2.10.21.tar.gz`: `c9bb560b6ca81686464ccf818c40728cf5aea35b6b9874c75858e5cd0518bd65`
