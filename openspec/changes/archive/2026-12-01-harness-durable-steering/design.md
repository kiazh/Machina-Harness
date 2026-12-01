Store each accepted steering message with its session, position, and owning turn. The normal turn boundary records delivery and retires the entry in one transaction. A restarted session can show undelivered messages from a prior turn in Activity.

Sending a retained message starts a normal, user-directed turn. Leave a message in the queue until the new turn writes its initial transcript entry. This keeps a crash before that write recoverable. The operator can review or remove old follow-ups before continuing. Keep the existing server and client turn controls.
