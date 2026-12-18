# Design

Inspect static HTTPS forms with the existing pinned outbound transport. The approved submit request binds the exact same-origin action, field values, form revision, confirmation text and receipt key. Re-fetch the form before proceeding and reserve one durable dispatch receipt. Treat unsupported controls and ambiguous confirmations as handoffs to the operator. Dynamic authenticated pages and uploads need their own browser and file authorization.
