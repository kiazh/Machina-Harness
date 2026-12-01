## Decision

An MCP call may carry a stable receipt key for a logical external action. Bind the key to the approved connector, tool, arguments, and permission digest. Reserve it durably under the root session immediately before dispatch. Keep only operational status and identifiers in the receipt. A repeat returns the existing receipt and never dispatches again. Unknown outcomes require checking the service's own history.

After connector and OAuth waits, revalidate the exact approved workspace, the claimed approval or current permission grant, and inherited full-mode authority. Use a fresh grant read at dispatch so a separate gateway's revocation takes effect. A claimed resident approval is valid for its already allocated action while the grant is live.

Expose a connector action target bound to the configured connector and authorization identity. An operator may explicitly extend an exact target grant to the resident's own workers. Check direct ownership from the durable delegation record when applying the grant and check the same scope again while charging its action budget.

The broker can apply this exact standing grant to a worker of the active resident without prompting. It creates and claims the same auditable approval used for operator decisions. A paused resident, a missing worker relationship, or a revoked grant prevents dispatch.
