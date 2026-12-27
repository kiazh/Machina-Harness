# Machina 2.10.21

Replace the legacy desktop UI with the Rust/Tauri Maki app.

## What changed

- Setup provisions `Maki.app` from bundled `maki/` sources and launches it; `/agent start` opens Maki. The legacy `MachinaNotch.app` is terminated and removed from `~/Applications`.
- Maki always retires the legacy notch process; `MAKI_KEEP_LEGACY` is gone.
- Release source archives include `maki/` (excluding build output and benchmark fixtures) and `web/`.
- Auto-update remains enabled by default for interactive launches, `machina update`, and the managed background service.

## Audit hardening (same release)

- Fail-closed secret redaction in harness job progress, JSON log extras, and restart reasons.
- Team-mode pairing fails closed if the team owner lookup fails; Docker preflight runs off the event loop; plugin replacement awaits old-process shutdown; `Database.close()` detaches first; DB identifiers reject trailing newlines.
- Optional lifespan cleanup imports catch only `ImportError`; missing Maki residents skip ownership lookup; stderr pipe close drains before closing its read fd.
- Regression tests added for the audit findings and weak assertions removed from existing tests.

## Verification

- Local Maki.app provisioning, launch, and `/agent start` exercised on macOS with the Rust/Tauri build.
- Existing Python resident/update tests and hosted web client checks pass on the release commit.

## Install / update

```bash
npm install -g machina-harness@latest
machina update
```

## Artifact hashes

- `machina-harness-2.10.21.tgz`: `11526909dcf8a6f828f470660858dc7504918cb21ae9e8b395cc05eccaf32066`
- `machina-setup-source-2.10.21.tar.gz`: `99541abe24889c2a45f7b183969ff51e780b7381bcaec99f7901b36dbf7877a7`
