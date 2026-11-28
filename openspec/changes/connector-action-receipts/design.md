## Decision

An MCP call may carry a stable receipt key for a logical external action. Bind the key to the approved connector, tool, arguments, and permission digest. Reserve it durably under the root session immediately before dispatch. Keep only operational status and identifiers in the receipt. A repeat returns the existing receipt and never dispatches again. Unknown outcomes require checking the service's own history.
