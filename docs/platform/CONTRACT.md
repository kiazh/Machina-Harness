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
`session.create|get|list|prompt|interrupt|compact|delete`, `approval.list|reply`,
`agent.list`, `model.list`, `provider.list`, `plugin.list`, `skill.list`,
`tool.list`, `config.get|set`.

Designed but not callable yet: `agent.get`, `approval.get`,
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
| vector search | yes | yes |
| fenced claims | yes | yes |
| multi-worker execution | no | yes |
| OIDC | no | yes |

A caller that requires a missing capability receives a typed error naming the
server profile. Silent degradation is forbidden.

Both profiles use the canonical PostgreSQL store. The `local` profile is a
single-process install whose database is managed automatically on loopback; the
`server` profile points at an external database and adds multi-worker execution
and OIDC. The active profile is derived from the configured database host and
can be selected explicitly with `MACHINA_PROFILE=local|server`.

## Policy pipeline

1. The existing risk decision runs first (routine project work, grants, full
   mode, sensitive capabilities, and approval boundaries).
2. Ordered `action`/`resource`/`effect` rules are layered on top. Each rule
   matches a canonical operation (or an alias such as `shell`/`edit`), the
   concrete tool name, or a risk capability.
3. The last matching rule wins each action/resource pair; the strictest effect
   across every identity wins overall.
4. `deny` is a hard block, including over an existing full grant. `ask` forces
   review even when the risk decision would allow.
5. `allow` only upgrades a pending action. It cannot skip an irreversible send,
   desktop control, full-mode activation, or a backend change, and a derived
   risk capability needs a rule whose action names that capability exactly.
6. No match leaves the existing risk decision unchanged. An approval still
   binds the exact digest and execution claim; a rule alone never authorizes
   an execution.

## Plugins

A manifest declares `apiVersion`, `id`, `version`, `entrypoint`, and
capabilities from: `agents`, `commands`, `filesystem`, `hooks`, `network`,
`providers`, `storage`, `tools`, `ui`.

Unknown capabilities, traversing entrypoints, malformed ids/versions, and
mismatched API versions fail closed. Discovery is live through
`platform.plugins`; execution is live through the `plugin_call` agent tool,
which starts the plugin out of process and is approval-gated by the broker
(`exec`/`net` effects, exact arguments in the digest). The host never passes
provider keys or OAuth tokens to a plugin and accepts only `initialize`,
`tools/call`, and `shutdown`. See `docs/platform/PLUGINS.md`.
