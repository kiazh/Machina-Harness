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

`machina/platform/profiles.py` defines `local` and `server`. Both use the
canonical PostgreSQL schema. The local profile is single-process and manages a
loopback PostgreSQL automatically; it keeps vector search, fenced claims,
sessions, events, approvals, grants, artifacts, jobs, memory, usage, and audit,
but not multi-worker execution or OIDC. The server profile points at an
external database and adds those two.

The active profile is derived from the configured database host, with
`MACHINA_PROFILE` as an explicit override. A caller that needs an unavailable
guarantee gets a typed failure that names the server profile. It never gets a
silent downgrade.

## Policy rules

`machina/platform/rules.py` evaluates ordered `action`/`resource`/`effect`
rules with whole-value `*` and `?` wildcards. The last matching rule wins each
action/resource pair; across every identity any deny wins, then any ask, then
allow. No match leaves the existing risk decision unchanged.

The broker layers rules after its normal risk decision. `deny` is a hard block,
`ask` forces review, and `allow` only upgrades a pending action: irreversible
sends, full-mode activation, backend changes, and derived risk capabilities are
never skipped implicitly. This is intent. The existing digest-bound approval,
TTL, grant, and execution claim remain the authorization boundary.

## Plugins

`machina/platform/plugins.py` defines a versioned manifest: id, version,
relative entrypoint, API version, description, and declared capabilities
(agents, commands, filesystem, hooks, network, providers, storage, tools, UI).

Unknown capabilities, path traversal, non-slug ids, non-semver versions, and
wrong API versions fail closed. The host runs plugins outside the core process
over line-delimited JSON-RPC (`initialize`, `tools/call`, `shutdown`), passes an
allowlisted environment with no provider keys or OAuth tokens, validates the
tools and capabilities a plugin returns, and bounds responses and call time.
The `plugin_call` agent tool declares `exec`/`net` effects, so every call enters
the digest-bound approval and claim boundary. This is a capability envelope,
not an OS sandbox; installed code runs as the user.
