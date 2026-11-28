## Tasks

- [x] Submit a static public form exactly once through the broker with same-origin validation and a service receipt.

The isolated transport fixture covers a confirmed submission, a same-site receipt redirect, a site change, a cancelled approval, an off-site redirect, and an ambiguous response. It records one submission even when the caller retries.

A changed hidden listing ID invalidates the review. Recognized anti-CSRF token fields may rotate without changing the reviewed destination.
