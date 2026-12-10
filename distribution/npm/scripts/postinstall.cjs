#!/usr/bin/env node
"use strict";

// Finish the install in the same terminal when npm has a TTY. Package
// installers must stay silent and successful in CI/headless installs, so a
// missing TTY prints the one follow-up command instead of hanging.
const { spawnSync } = require("node:child_process");
const { join } = require("node:path");

if (process.env.MACHINA_SKIP_POSTINSTALL) process.exit(0);

if (!process.stdin.isTTY) {
  console.log("Machina installed. Run `machina` in a terminal to finish Setup.");
  process.exit(0);
}

console.log("Machina installed. Starting Setup...");
const result = spawnSync(process.execPath, [join(__dirname, "..", "bin", "machina.cjs"), "setup", "--wizard"], {
  stdio: "inherit",
});
if (result.error || result.status !== 0) {
  console.log("Machina installed, but Setup did not finish. Run `machina` to retry.");
  process.exit(0);
}
