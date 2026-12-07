# Design

## Contract

`machina/platform/contract.py` is the single source for the contract version,
canonical resource kinds, core operations, the canonical-operation to live
gateway-method map, event types, and error bodies. Event names and validation
come from the live protocol schema in `machina/protocol/events.json`; there is
no second event model.

Transports keep their framing but must translate to these shapes. Adding a
domain operation means adding it here first, with a live method and a test
that proves the method exists.

## Profiles

`machina/platform/profiles.py` defines `local` and `server`. The local profile
is single-process: sessions, events, approvals, grants, artifacts, jobs,
memory, usage, and audit, but no fenced claims, multi-worker execution, vector
search, or OIDC. The server profile adds all of them.

A caller that needs an unavailable guarantee gets a typed failure that names
the server profile. It never gets a silent downgrade.

## Policy rules

`machina/platform/rules.py` evaluates ordered `action`/`resource`/`effect`
rules with whole-value `*` and `?` wildcards. The last matching rule wins per
resource; across multiple resources any deny wins, then any ask, then allow.
No match defaults to ask.

This is intent. The existing digest-bound approval, TTL, grant, and execution
claim remain the authorization boundary.

## Plugins

`machina/platform/plugins.py` defines a versioned manifest: id, version,
relative entrypoint, API version, description, and declared capabilities
(agents, commands, filesystem, hooks, network, providers, storage, tools, UI).

Unknown capabilities, path traversal, non-slug ids, non-semver versions, and
wrong API versions fail closed. The host grants only declared capabilities;
third-party plugins are expected to run outside the core process.
