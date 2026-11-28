# Design
Identify Maki by its durable profile session. Restrict that session's
foreground model to coordination tools. Reuse the existing fenced worker
sessions, concurrency limits, peer inbox and durable delegation history.
Treat worker approvals as child-owned and scope notch access to the Maki
session family. Queue messages in the native client while a short
coordinator turn is already running.

The coordinator's visible tools restrict what it can invoke directly.
Workers inherit the operator's actual permission mode and any explicit
authority caps, then apply their own tool definitions. The worker family
uses the coordinator's effective Harness provider and model, including
when resuming a worker that previously picked a different route.

A detached worker's blocking question uses the existing delegation mailbox.
Bind it to the live worker claim and show it to Maki until answered. The
coordinator can send one exact reply, which the worker can read in its inbox.
An answer supplies context and carries no permission. Completed, expired,
or replaced workers leave their history without keeping a pending question.
