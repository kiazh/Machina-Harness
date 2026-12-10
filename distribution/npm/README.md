# Machina Harness launcher

Machina is a self-hosted terminal workbench and agent runtime.

```sh
npm install -g machina-harness
machina
```

Run `machina` after installing. On first launch it verifies the pinned source
archive, installs into a versioned directory under `MACHINA_HOME`, and starts
Machina Setup. Provider authorization happens during Setup.

The launcher requires Node.js 22.19 or newer. Bun can install the same package.
Package upgrades select a new runtime version and reuse the existing Machina
state directory.

[Source and installation options](https://github.com/kiazh/Machina-Harness)
