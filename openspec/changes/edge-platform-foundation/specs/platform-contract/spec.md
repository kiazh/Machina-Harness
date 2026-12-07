# platform-contract

## ADDED Requirements
### Requirement: Canonical platform events

Every surface SHALL emit and accept the live protocol events defined in
`machina/protocol/events.json`. The platform contract SHALL report the same
event vocabulary and event contract version; it SHALL NOT maintain a second
event model.

#### Scenario: A valid event crosses a surface

- **WHEN** a surface serializes `message.delta` with a session id, turn id, and text
- **THEN** the event validates against the live protocol schema
- **AND** every other surface can consume the same event

#### Scenario: An unknown event is rejected

- **WHEN** a publisher emits an event type outside the live schema, omits the session id, or sends an undeclared field
- **THEN** protocol validation rejects it before it reaches a client

### Requirement: Explicit deployment profiles

The platform SHALL expose `local` and `server` profiles with an explicit
capability matrix, and SHALL fail closed when a caller requests a guarantee the
active profile does not provide.

#### Scenario: Local profile refuses multi-worker durability

- **WHEN** a local-profile caller requires multi-worker execution or OIDC
- **THEN** the platform returns a typed capability error naming the server profile
- **AND** it does not silently degrade to best-effort behavior

#### Scenario: Both profiles keep the durable store

- **WHEN** either profile is active
- **THEN** vector search and fenced claims are reported available from the
  shared PostgreSQL store

#### Scenario: Server profile provides durable capabilities

- **WHEN** the server profile is active
- **THEN** sessions, events, approvals, grants, artifacts, jobs, memory, usage, audit, vector search, fenced claims, multi-worker execution, and OIDC are reported available

### Requirement: Ordered policy intent

The platform SHALL evaluate ordered `action`/`resource`/`effect` rules with
`allow`, `ask`, and `deny`, where the last matching rule wins per resource and
any deny across resources wins.

#### Scenario: A specific allow overrides a broad deny

- **WHEN** a broad `shell:*` deny is followed by `shell:git status *` allow
- **THEN** `git status --short` evaluates to allow
- **AND** other shell commands still evaluate to deny

#### Scenario: No rule leaves the risk decision unchanged

- **WHEN** no policy rule matches an action and resource
- **THEN** the broker keeps its existing risk decision instead of defaulting to allow

### Requirement: Capability-scoped plugin manifests

The platform SHALL accept only versioned plugin manifests with a lowercase slug,
semantic version, relative non-traversing entrypoint, matching API version, and
declared capabilities from the supported set.

#### Scenario: A plugin declares tools and hooks

- **WHEN** a manifest declares `tools` and `hooks`
- **THEN** the host may grant those capabilities
- **AND** undeclared capabilities such as network remain unavailable

#### Scenario: An unsafe plugin manifest is rejected

- **WHEN** a manifest uses a traversing entrypoint, unknown capability, malformed id or version, or wrong API version
- **THEN** manifest validation fails closed
