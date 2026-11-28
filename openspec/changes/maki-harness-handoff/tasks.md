## Tasks

- [x] Fence delegated approval decisions and verify concurrent requests cannot exceed a grant.
- [x] Let the resident inspect and direct an explicitly granted Harness project through its owning gateway.
- [x] Verify that cross-gateway steering reaches only the owning turn and honors grant revocation.
- [ ] Verify unattended continuation and operator takeover after a restart.

The disposable database tests use the existing gateway steering queue, check that operator guidance stays ahead of resident guidance, and exercise grant revocation and approval scope. The terminal command grants access to its current project and returns a handoff receipt.
