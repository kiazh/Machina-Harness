## Tasks

- [x] Persist notification state atomically with worker settlement. Verify that a new gateway can see a worker’s result and scheduled commitments keep their own reporting.
- [x] Reserve reporting through the coordinator claim, reconcile the saved reply, and retry interrupted delivery. Verify the busy, restart, and competing-gateway paths on disposable PostgreSQL.
- [x] Verify a report can summarize stored results without tools and the existing companion and Harness regressions still pass.
