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

### Requirement: Qualify shared Harness defaults offline
The Harness evaluation workflow SHALL assess shared defaults using verifier results and usage from matched benchmark trials.

#### Scenario: A candidate improves on separate training and holdout tasks
- WHEN a candidate preserves verifier success and lowers input usage within the cost and time criteria on both task sets
- THEN the workflow can propose a typed setting for release review
- AND regular users need no benchmark runs to receive the reviewed default

#### Scenario: A candidate fails to transfer
- WHEN holdout quality, usage, cost, or time fails the comparison
- THEN the workflow produces comparison evidence without a release recommendation

### Requirement: Limit model-assisted discovery spend
The Harness SHALL reserve against a 50,000-token discovery budget per session for model-assisted improvement reviews.

#### Scenario: Concurrent reviews approach the discovery limit
- WHEN another discovery call would take recorded or reserved usage over 50,000 tokens
- THEN the provider call does not run
- AND applying a reviewed change uses the ordinary usage policy

### Requirement: Recall exact evidence outside the active history
The Harness SHALL offer bounded, same-session recall over the durable transcript and archive when older dialogue has been folded out of the request.

#### Scenario: Relevant dialogue precedes the continuity boundary
- WHEN a retained turn begins after relevant earlier dialogue in the same session
- THEN the retrieval path can surface the original earlier excerpt in the next request
- AND the outgoing request remains within its configured provider window
- AND other sessions are outside the automatic recall scope

#### Scenario: A document passage continues below a named section
- WHEN a Markdown passage follows the heading in a separate chunk
- THEN keyword search can locate it by the section path
- AND its returned excerpt preserves the original text
