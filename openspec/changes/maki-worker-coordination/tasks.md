## Tasks

- [x] Enforce resident-only coordinator tools and detachable worker execution.
- [x] Expose worker status, results, and approvals to the notch.
- [x] Verify background execution and Harness inline delegation compatibility.
- [x] Verify the live model delegates an actual file write through its worker without switching provider.
- [x] Keep finished worker transcripts available under the same resident family policy.
- [x] Verify sibling messages, parent answers, and deduplicated off-turn questions within one delegation family.
- [x] Let Maki reply to a live worker's queued question and verify delivery to the owning turn.
- [ ] Exercise native message queuing with physical input.

The disposable database tests verify resident-only tool selection, two
background receipts, worker approval ownership, and unchanged ordinary
Harness inline delegation. The signed native build is installed and running.
The live resident returned two distinct worker results and accepted a new
chat turn. Native queue and shortcut behavior still need a physical-input check.
