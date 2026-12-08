# Echo (Node/TypeScript)

A working sample plugin for the Machina Node/TypeScript SDK. It exposes one
`echo` tool and logs `session.start` / `session.end` hook payloads to stderr.

Install the sample together with its sibling SDK directory:

```sh
mkdir -p ~/.machina/plugins
cp -R examples/plugins/sdk examples/plugins/echo-ts ~/.machina/plugins/
```

The gateway discovers `example.echo-ts` on its next launch. `plugin_list` and
`plugin_call` work through the normal approval-gated agent tools; the hook
subscriptions are observational and never grant tool or approval authority.

Run the SDK's own tests from the repository:

```sh
node --test examples/plugins/sdk/typescript/test/*.test.mjs
```
