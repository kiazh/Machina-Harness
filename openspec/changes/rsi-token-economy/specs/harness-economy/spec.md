# Harness economy

## ADDED Requirements

### Requirement: Reuse verified execution evidence
The Harness SHALL use scoped RSI evidence from prior sessions to provide bounded test invocation guidance, defer unused optional schemas, and adapt its edit-loop prompts.

#### Scenario: A later session uses earlier evidence
- WHEN repeated executions in separate sessions establish which test runner works
- THEN a later turn in the same workspace can receive a short factual hint
- AND available tools remain discoverable within the existing permission policy
- AND another workspace receives no hint from that evidence

### Requirement: Preserve terminal output during reduction
The Harness SHALL retain original terminal output before sending a reduced view.

#### Scenario: A supported command produces routine progress
- WHEN the command succeeds and its routine output can be reduced
- THEN the model receives a smaller view with a link to the original
- AND the command and its exit status remain unchanged
- AND artifact failure preserves the existing output behavior
