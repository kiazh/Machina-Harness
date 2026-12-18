## Why

Finished workers are visible in Work, but the pending Talk reply lives inside the gateway process. A restart or a long conversation can drop the follow-up.

## Scope

- Record that Talk is owed a reply in the same update that records the worker outcome.
- Recover pending replies after a restart and acknowledge them only after a matching reply is saved.
- Use the existing resident session, turn claim, and reply history.
