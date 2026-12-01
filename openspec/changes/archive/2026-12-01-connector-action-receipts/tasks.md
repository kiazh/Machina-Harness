## Tasks

- [x] Add a durable, scope-bound MCP receipt and verify concurrency and uncertainty with an application fixture.
- [x] Discover a local test mailbox over the real MCP transport, search as a read-only worker, and archive a specific message through a separate brokered action.
- [x] Apply an exact connector action grant across future owned workers and reject foreign workers or changed connector authorization.
- [x] Apply standing connector permission without a repeated prompt. Verify one archive and require operator approval when the grant's action budget is exhausted.
- [x] Run the live model against a disposable job account. Verify discovery, a single submission, one charged action and a confirmed receipt.

The live model test used the configured DeepSeek route and an isolated local MCP service. The service recorded one application using its fixture profile and returned receipt `FIXTURE-904`. The test did not contact an employer.
