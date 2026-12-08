# Machina Harness launcher

Machina is a self-hosted terminal workbench and agent runtime.

Install from the release tarball until the registry package is available:

```sh
npm install -g https://github.com/kiazh/Machina-Harness/releases/download/v2.5.1/machina-harness-2.5.1.tgz
machina
```

The registry package will be `machina-harness` (the name `machina` is taken). to open Setup and start the workbench. It verifies the pinned source archive, installs into a versioned directory under `MACHINA_HOME`, and delegates configuration and database checks to Machina Setup. Provider authorization happens during Setup.

The launcher requires Node.js 22.19 or newer. Bun can install the same package. Package upgrades select a new runtime version and reuse the existing Machina state directory.

[Source and installation options](https://github.com/kiazh/Machina-Harness)
