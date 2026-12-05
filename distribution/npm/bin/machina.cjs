#!/usr/bin/env node
"use strict";

const { spawn } = require("node:child_process");
const { createHash } = require("node:crypto");
const { createReadStream, createWriteStream, existsSync } = require("node:fs");
const fs = require("node:fs/promises");
const { homedir } = require("node:os");
const { join, resolve } = require("node:path");
const { pipeline } = require("node:stream/promises");
const { version } = require("../package.json");
const source = require("../source.json");

function run(command, args, options) {
  return new Promise((done, fail) => {
    const child = spawn(command, args, { stdio: "inherit", ...options });
    child.once("error", fail);
    child.once("exit", (code, signal) => done(code ?? (signal === "SIGINT" ? 130 : 1)));
  });
}

async function unpackRelease(parent, checkout) {
  const temp = await fs.mkdtemp(join(parent, ".download-"));
  try {
    const archive = join(temp, "source.tar.gz");
    const response = await fetch(source.url, { signal: AbortSignal.timeout(120_000) });
    if (!response.ok || !response.body) {
      throw new Error(`Release download failed (HTTP ${response.status})`);
    }
    await pipeline(response.body, createWriteStream(archive));
    const hash = createHash("sha256");
    for await (const chunk of createReadStream(archive)) hash.update(chunk);
    if (hash.digest("hex") !== source.sha256) {
      throw new Error("Release checksum mismatch");
    }
    const extracted = join(temp, "checkout");
    await fs.mkdir(extracted);
    const status = await run("tar", ["-xzf", archive, "--strip-components=1", "-C", extracted]);
    if (status !== 0) throw new Error("Could not unpack the verified release");
    await fs.rename(extracted, checkout);
  } finally {
    await fs.rm(temp, { recursive: true, force: true });
  }
}

async function main(args) {
  if (args[0] === "--version" || args[0] === "-V") {
    console.log(`Machina ${version}`);
    return 0;
  }
  const windows = process.platform === "win32";
  const root = resolve(process.env.MACHINA_HOME || join(homedir(), ".machina"));
  const runtime = join(root, "package-install");
  const checkout = join(runtime, version);
  const executable = windows
    ? join(checkout, ".venv", "Scripts", "machina.exe")
    : join(checkout, ".venv", "bin", "machina");
  const ready = join(checkout, ".package-setup-complete");
  const installed = existsSync(ready) && existsSync(executable);
  const explicitSetup = args[0] === "setup";
  if (!installed && ["--help", "-h"].includes(args[0])) {
    console.log(`Machina ${version}\nRun machina to open Setup and launch the workbench.`);
    return 0;
  }
  if (!installed && args.length > 0 && !explicitSetup && args[0] !== "doctor") {
    console.error("Machina needs first-run Setup. Run machina setup, then retry.");
    return 1;
  }

  const env = {
    ...process.env,
    MACHINA_HOME: root,
    MACHINA_ENV_FILE: resolve(process.env.MACHINA_ENV_FILE || join(root, ".env")),
    MACHINA_UI_DIR: join(checkout, "ui"),
    MACHINA_AUTO_UPDATE: "0",
    MACHINA_INSTALL_DIR: checkout,
  };

  if (!installed) {
    if (!process.stdin.isTTY && !args.includes("--non-interactive")) {
      console.error("Run machina setup in a terminal to connect a model provider.");
      return 1;
    }
    await fs.mkdir(runtime, { recursive: true, mode: 0o700 });
    const lock = join(runtime, `.${version}.setup`);
    try {
      await fs.mkdir(lock);
    } catch (error) {
      if (error.code !== "EEXIST") throw error;
      throw new Error(`Setup already holds ${lock}. If a previous Setup was killed, remove that empty lock directory and retry.`);
    }
    try {
      if (!existsSync(checkout)) await unpackRelease(runtime, checkout);
      const provisionEnv = {
        ...env,
        GIT_CEILING_DIRECTORIES: runtime,
        MACHINA_INTEROP: "none",
      };
      delete provisionEnv.GIT_DIR;
      delete provisionEnv.GIT_WORK_TREE;
      const options = { cwd: checkout, env: provisionEnv };
      const provisioned = windows
        ? await run("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "install.ps1"], options)
        : await run("bash", ["install.sh", "--yes", "--no-shell-rc", "--interop", "none"], options);
      if (provisioned !== 0) return provisioned;
      const setup = await run(executable, explicitSetup ? args : ["setup"], { env });
      if (setup !== 0) return setup;
      if (!args.includes("--skip-init")) await fs.writeFile(ready, "");
      if (explicitSetup) return 0;
    } finally {
      await fs.rmdir(lock);
    }
  }

  return run(executable, args, { env });
}

main(process.argv.slice(2)).then(
  (status) => { process.exitCode = status; },
  (error) => {
    console.error(`Machina Setup: ${error.message}`);
    process.exitCode = 1;
  },
);
