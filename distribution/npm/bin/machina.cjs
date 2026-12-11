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

const terminal = process.stdout.isTTY && process.env.TERM !== "dumb";
const color = terminal && process.env.NO_COLOR === undefined;
const accent = (text) => color ? `\x1b[1;38;2;170;178;255m${text}\x1b[0m` : text;
const reducedMotion = (process.env.MACHINA_UI_REDUCED_MOTION?.trim()
  || process.env.AH_UI_REDUCED_MOTION?.trim() || "").toLowerCase();

async function setupProgress(label, action) {
  if (!terminal || process.env.CI || ["1", "true"].includes(reducedMotion)) {
    console.log(`  ·  ${label}`);
    return action();
  }
  const frames = ["⣀", "⣤", "⣶", "⣿"];
  let frame = 0;
  const paint = () => process.stdout.write(`\r\x1b[2K  ${accent(frames[frame++ % frames.length])}  ${label}`);
  paint();
  const timer = setInterval(paint, 200);
  try {
    const result = await action();
    process.stdout.write(`\r\x1b[2K  ${accent("✓")}  ${label}\n`);
    return result;
  } catch (error) {
    process.stdout.write("\r\x1b[2K");
    throw error;
  } finally {
    clearInterval(timer);
  }
}

function guidedArgs(args) {
  if (process.stdin.isTTY && !args.some((arg) => ["--non-interactive", "--wizard", "--legacy"].includes(arg))) {
    args.push("--wizard");
  }
  return args;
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

async function acquireSetupLock(lock) {
  const take = async () => {
    await fs.mkdir(lock);
    await fs.writeFile(join(lock, "pid"), String(process.pid), { mode: 0o600 });
  };
  try {
    await take();
    return;
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
  }
  let stale = false;
  try {
    const pid = Number((await fs.readFile(join(lock, "pid"), "utf8")).trim());
    if (Number.isInteger(pid) && pid > 0) {
      try {
        process.kill(pid, 0);
      } catch (error) {
        stale = error.code === "ESRCH";
      }
    }
  } catch {
    // Older launchers wrote an empty lock directory with no pid file.
    try {
      const age = Date.now() - (await fs.stat(lock)).mtimeMs;
      stale = age > 30 * 60 * 1000;
    } catch {
      stale = true;
    }
  }
  if (!stale) {
    throw new Error(
      `Setup is already running and holds ${lock}. Wait for it to finish, or remove that directory if this process is gone.`,
    );
  }
  await fs.rm(lock, { recursive: true, force: true });
  await take();
}

function runtimeExecutable(checkout) {
  return process.platform === "win32"
    ? join(checkout, ".venv", "Scripts", "machina.exe")
    : join(checkout, ".venv", "bin", "machina");
}

async function findRuntimeForUninstall(runtime, checkout) {
  if (existsSync(runtimeExecutable(checkout))) return checkout;
  let entries;
  try {
    entries = await fs.readdir(runtime, { withFileTypes: true });
  } catch (error) {
    if (error.code === "ENOENT") return null;
    throw error;
  }
  const versions = entries
    .filter((entry) => entry.isDirectory() && /^\d+\.\d+\.\d+(?:-[\w.-]+)?$/.test(entry.name))
    .map((entry) => entry.name)
    .sort((a, b) => b.localeCompare(a, "en", { numeric: true }));
  return versions.map((name) => join(runtime, name)).find((dir) => existsSync(runtimeExecutable(dir))) ?? null;
}

async function main(args) {
  if (args[0] === "--version" || args[0] === "-V") {
    console.log(`Machina ${version}`);
    return 0;
  }
  const explicitInstall = args[0] === "install";
  if (explicitInstall) args = ["setup", ...args.slice(1)];
  const explicitSetup = args[0] === "setup";
  const commandHelp = args.slice(1).some((arg) => arg === "--help" || arg === "-h");
  const launchAfterInstall = explicitInstall && process.stdin.isTTY && process.stdout.isTTY
    && !commandHelp && !args.includes("--skip-init") && !args.includes("--non-interactive");
  const windows = process.platform === "win32";
  const root = resolve(process.env.MACHINA_HOME || join(homedir(), ".machina"));
  const runtime = join(root, "package-install");
  const checkout = join(runtime, version);
  const executable = runtimeExecutable(checkout);
  const ready = join(checkout, ".package-setup-complete");
  const pending = join(checkout, ".package-setup-pending");
  const isInstalled = () => existsSync(ready) && existsSync(executable);
  const installed = isInstalled();

  const envFor = (dir) => ({
    ...process.env,
    MACHINA_HOME: root,
    MACHINA_ENV_FILE: resolve(process.env.MACHINA_ENV_FILE || join(root, ".env")),
    MACHINA_UI_DIR: join(dir, "ui"),
    MACHINA_AUTO_UPDATE: "0",
    MACHINA_INSTALL_DIR: dir,
  });

  // Removal may run against a previous version or an interrupted setup.
  // It must never download or provision a runtime.
  if (args[0] === "uninstall") {
    const removable = await findRuntimeForUninstall(runtime, checkout);
    if (removable) return run(runtimeExecutable(removable), args, { env: envFor(removable) });
    console.log(commandHelp ? "Usage: machina uninstall" : "Machina has no installed runtime to uninstall.");
    return 0;
  }
  if (!installed && ["--help", "-h"].includes(args[0])) {
    console.log(`Machina ${version}\nRun machina install to open Setup and launch the workbench.\nRun machina uninstall to review removals.`);
    return 0;
  }
  if (!installed && explicitSetup && commandHelp) {
    console.log(`Usage: machina ${explicitInstall ? "install" : "setup"} [--non-interactive] [--db-backend MODE] [--provider NAME] [--model ID] [--skip-init]`);
    return 0;
  }
  if (!installed && args.length > 0 && !explicitSetup && args[0] !== "doctor") {
    console.error("Machina needs first-run setup. Run machina install, then retry.");
    return 1;
  }

  const env = envFor(checkout);
  const setupEnv = args.length && !launchAfterInstall ? env : { ...env, MACHINA_SETUP_CONTINUES: "1" };
  async function runInstalled() {
    const status = await run(executable, explicitSetup ? guidedArgs(args) : args, {
      env: explicitSetup ? setupEnv : env,
    });
    return launchAfterInstall && status === 0 ? run(executable, [], { env }) : status;
  }

  if (!installed) {
    if (!process.stdin.isTTY && !args.includes("--non-interactive")) {
      console.error("Run machina install in a terminal to connect a model provider.");
      return 1;
    }
    await fs.mkdir(runtime, { recursive: true, mode: 0o700 });
    const lock = join(runtime, `.${version}.setup`);
    await acquireSetupLock(lock);
    try {
      if (isInstalled()) return runInstalled();
      const pendingState = existsSync(pending) ? await fs.readFile(pending, "utf8") : null;
      if (args[0] === "doctor" && pendingState !== null) {
        console.error("Setup is pending. Run machina to resume.");
        return 1;
      }
      const hadConfig = existsSync(env.MACHINA_ENV_FILE) && pendingState === null;
      const skipProvisionedInit = !hadConfig && args[0] !== "doctor";
      const title = pendingState !== null ? "Resume setup" : hadConfig ? "Update" : "First launch";
      console.log(`\n  ${accent("MACHINA")}  ·  ${title}  v${version}\n`);
      if (!existsSync(checkout)) {
        await setupProgress("Verify release", () => unpackRelease(runtime, checkout));
      }
      if (pendingState !== "runtime-ready" || !existsSync(executable)) {
        if (skipProvisionedInit) await fs.writeFile(pending, "");
        const provisionEnv = {
          ...env,
          GIT_CEILING_DIRECTORIES: runtime,
          MACHINA_INTEROP: "none",
          MACHINA_PACKAGE_INSTALL: "1",
          ...(skipProvisionedInit ? { MACHINA_SKIP_INIT: "1" } : {}),
        };
        delete provisionEnv.GIT_DIR;
        delete provisionEnv.GIT_WORK_TREE;
        const options = { cwd: checkout, env: provisionEnv };
        const installArgs = ["install.sh", "--yes", "--no-shell-rc", "--interop", "none"];
        if (skipProvisionedInit) installArgs.push("--skip-init");
        const provisioned = windows
          ? await run("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "install.ps1"], options)
          : await run("bash", installArgs, options);
        if (provisioned !== 0) return provisioned;
        if (skipProvisionedInit) await fs.writeFile(pending, "runtime-ready");
      }
      // First launch opens the guided wizard. An upgrade reuses the existing
      // .env and schema, so it must not interrupt the user with setup prompts.
      let setupArgs = null;
      if (explicitSetup) {
        setupArgs = [...args];
      } else if (!hadConfig && args[0] !== "doctor") {
        setupArgs = ["setup"];
      }
      if (setupArgs) {
        const setup = await run(executable, guidedArgs(setupArgs), { env: setupEnv });
        if (setup !== 0) return setup;
      }
      if (!args.includes("--skip-init")) {
        await fs.writeFile(ready, "");
        await fs.rm(pending, { force: true });
      }
      if (explicitSetup && !launchAfterInstall) return 0;
      if (launchAfterInstall || !args.length) console.log(`\n  ${accent("›")}  Opening the workbench\n`);
    } finally {
      await fs.rm(lock, { recursive: true, force: true });
    }
  }

  if (installed) return runInstalled();
  return run(executable, launchAfterInstall ? [] : args, { env });
}

main(process.argv.slice(2)).then(
  (status) => { process.exitCode = status; },
  (error) => {
    console.error(`Machina Setup: ${error.message}`);
    process.exitCode = 1;
  },
);
