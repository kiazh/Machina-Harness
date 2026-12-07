# Platform contract

Version: `1.0` (`machina/platform/contract.py`)

Every surface adapts to this contract; transports do not own domain logic.

## Resources

`agent`, `approval`, `artifact`, `event`, `grant`, `job`, `memory`, `message`,
`model`, `permission`, `plugin`, `provider`, `session`, `skill`, `tool`, `turn`,
`workspace`.

## Core operations

Callable through the gateway under their canonical names; `platform.contract`
reports the exact method each resolves to (`coreOperationMethods`):
`session.create|get|list|prompt|interrupt|delete`, `approval.list|reply`,
`agent.list`, `model.list`, `provider.list`, `plugin.list`, `skill.list`,
`tool.list`, `config.get|set`.

Designed but not callable yet: `session.compact`, `agent.get`, `approval.get`,
`artifact.get|list`, `permission.evaluate`, `workspace.get`. They are reported
as `plannedOperations`, never as core.

Transport-native method names keep working; the gateway resolves canonical
names at dispatch. An unknown name still fails with `METHOD_NOT_FOUND`.

## Events

The event vocabulary is the live protocol schema in
`machina/protocol/events.json`; `platform.contract` reports the same names and
the protocol version, so it cannot advertise an event the SSE stream does not
emit. Events carry `protocolVersion`, `type`, `sessionId`, `turnId`, and the
fields declared for that type. Unknown types, missing session or turn identity,
and undeclared fields are rejected by the protocol validator.

## Profiles

| Capability | local | server |
|---|---:|---:|
| sessions, events, approvals, grants, artifacts, jobs, memory, usage, audit | yes | yes |
| vector search | no | yes |
| fenced claims | no | yes |
| multi-worker execution | no | yes |
| OIDC | no | yes |

A caller that requires a missing capability receives a typed error naming the
server profile. Silent degradation is forbidden. The `local` profile is a
target; until its storage adapter is wired, every running gateway reports
`server`.

## Policy pipeline

1. Ordered `action`/`resource`/`effect` rules produce `allow`, `ask`, or `deny`.
2. The last matching rule wins per resource.
3. Across resources, any deny wins, then any ask, then allow.
4. No match defaults to ask.
5. An ask becomes the existing digest-bound approval and durable execution
   claim. A rule alone never authorizes execution.

## Plugins

A manifest declares `apiVersion`, `id`, `version`, `entrypoint`, and
capabilities from: `agents`, `commands`, `filesystem`, `hooks`, `network`,
`providers`, `storage`, `tools`, `ui`.

Unknown capabilities, traversing entrypoints, malformed ids/versions, and
mismatched API versions fail closed. Third-party plugins run outside the core
process and receive only declared capabilities.
