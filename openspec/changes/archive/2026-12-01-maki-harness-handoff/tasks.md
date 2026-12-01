## Tasks

- [x] Fence delegated approval decisions and verify concurrent requests cannot exceed a grant.
- [x] Let the resident inspect and direct an explicitly granted Harness project through its owning gateway.
- [x] Verify that cross-gateway steering reaches only the owning turn and honors grant revocation.
- [x] Verify that a restarted gateway resumes a due handoff and stops after control returns.
- [x] Verify the coding-project benchmark through real gateways with a scripted agent and disposable project.
- [x] Verify the live Harness model can direct the original disposable project to write and test a Python artifact.

The disposable database tests use the existing gateway steering queue, check that operator guidance stays ahead of resident guidance, and exercise grant revocation and approval scope. The terminal command grants access to its current project and returns a handoff receipt.

The isolated benchmark used a running turn, the permission broker, an open worker approval, a written and tested Python artifact, and a replacement gateway. The live model exposed a scope leak on submission of an idle turn. After fixing the leak, the live model started the same project, wrote a pytest file, and ran the test. A live-model handoff in the operator's own project remains an acceptance check.
