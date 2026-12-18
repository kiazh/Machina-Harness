## Tasks

- [x] Add the deterministic initiative decision function with bounded candidates and recorded evidence.
- [x] Keep approvals on the existing permission-card path and classify long-gap continuations as grounded revisits instead of dead constructors.
- [x] Persist share-now and deferred decisions in `resident_events` with idempotent references and durable boundaries.
- [x] Offer one grounded initiative after a completed personal artifact, and stay silent for rest or abandon.
- [x] Offer one grounded initiative after a completed commitment worker result.
- [x] Respect quiet hours, cooldown, recent interruptions, and dismissal, and exclude deferred items from the wake queue until their boundary passes.
- [x] Surface pending, deferred, and delivered initiative items in resident life status and the resident context block.
- [x] Deliver one ready item as a local `resident.initiative` gateway card with claim recovery and no duplicate after delivery.
- [x] Add the local `resident.initiative.resolve` share/dismiss/defer action.
- [x] Cover meaningful share, low-value silence, quiet deferral, delivery, cooldown, dismissal, restart recovery, grounded evidence, approval, and commitment candidates.
- [x] Verify the focused resident life, initiative, commitment, protocol, and config suites with ruff.
