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

const registryBase = (process.env.MACHINA_UPDATE_REGISTRY_URL || "https://registry.npmjs.org").replace(/\/+$/, "");
const packageName = "machina-harness";

function parseVersion(value) {
  const match = /^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/.exec(String(value).trim());
  if (!match) return null;
  return {
    major: Number(match[1]),
    minor: Number(match[2]),
    patch: Number(match[3]),
    prerelease: match[4] ? match[4].split(".") : [],
  };
}

function compareVersions(left, right) {
  const a = typeof left === "string" ? parseVersion(left) : left;
  const b = typeof right === "string" ? parseVersion(right) : right;
  if (!a || !b) return 0;
  for (const part of ["major", "minor", "patch"]) {
    if (a[part] !== b[part]) return a[part] > b[part] ? 1 : -1;
  }
  if (a.prerelease.length === 0 && b.prerelease.length === 0) return 0;
  if (a.prerelease.length === 0) return 1;
  if (b.prerelease.length === 0) return -1;
  const length = Math.max(a.prerelease.length, b.prerelease.length);
  for (let index = 0; index < length; index++) {
    const x = a.prerelease[index];
    const y = b.prerelease[index];
    if (x === undefined) return -1;
    if (y === undefined) return 1;
    if (x === y) continue;
    const xNumeric = /^\d+$/.test(x);
    const yNumeric = /^\d+$/.test(y);
    if (xNumeric && yNumeric) return Number(x) > Number(y) ? 1 : -1;
    if (xNumeric) return -1;
    if (yNumeric) return 1;
    return x > y ? 1 : -1;
  }
  return 0;
}

async function resolveActiveVersion(runtime, installedVersion) {
  let entries;
  try {
    entries = await fs.readdir(runtime, { withFileTypes: true });
  } catch (error) {
    if (error.code === "ENOENT") return installedVersion;
    throw error;
  }
  const versions = entries
    .filter((entry) => entry.isDirectory() && parseVersion(entry.name))
    .map((entry) => entry.name)
    .sort((left, right) => compareVersions(right, left));
  for (const candidate of versions) {
    if (compareVersions(candidate, installedVersion) <= 0) break;
    const dir = join(runtime, candidate);
    if (
      existsSync(join(dir, ".package-setup-complete"))
      && existsSync(runtimeExecutable(dir))
    ) {
      return candidate;
    }
  }
  return installedVersion;
}

async function pruneInactiveRuntimes(runtime, activeDir) {
  // Superseded installs cost ~400 MB each and accumulated forever. Once the
  // active runtime has launched successfully, delete the other version
  // directories. Best-effort only: a failed removal must never block a launch.
  // Set MACHINA_KEEP_OLD_VERSIONS=1 to opt out (e.g. to keep a rollback copy).
  if (["1", "true", "yes"].includes((process.env.MACHINA_KEEP_OLD_VERSIONS || "").trim().toLowerCase())) {
    return 0;
  }
  let entries;
  try {
    entries = await fs.readdir(runtime, { withFileTypes: true });
  } catch {
    return 0;
  }
  const keep = resolve(activeDir);
  let removed = 0;
  for (const entry of entries) {
    if (!entry.isDirectory() || !parseVersion(entry.name)) continue;
    const dir = join(runtime, entry.name);
    if (resolve(dir) === keep) continue;
    // Never delete a runtime another launcher process is setting up/updating,
    // or one whose setup never finished.
    if (existsSync(join(runtime, `.${entry.name}.setup`))) continue;
    if (existsSync(join(runtime, `.${entry.name}.update`))) continue;
    if (existsSync(join(dir, ".package-setup-pending"))) continue;
    try {
      await fs.rm(dir, { recursive: true, force: true });
      removed += 1;
    } catch {
      // Best effort: a later launch retries.
    }
  }
  return removed;
}

function capture(command, args, options = {}) {
  return new Promise((done, fail) => {
    const child = spawn(command, args, { ...options, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => { stdout += chunk; });
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk) => { stderr += chunk; });
    child.once("error", fail);
    child.once("exit", (code, signal) => done({
      code: code ?? (signal === "SIGINT" ? 130 : 1),
      stdout,
      stderr,
    }));
  });
}

function parseIntegrity(value) {
  if (typeof value !== "string") return [];
  return value.trim().split(/\s+/).map((token) => {
    const index = token.indexOf("-");
    return index > 0 ? { algorithm: token.slice(0, index), digest: token.slice(index + 1) } : null;
  }).filter(Boolean);
}

function verifyPackageIntegrity(buffer, dist) {
  const hashes = parseIntegrity(dist.integrity);
  const order = ["sha256", "sha384", "sha512"];
  const strongest = hashes
    .filter((entry) => order.includes(entry.algorithm))
    .sort((left, right) => order.indexOf(right.algorithm) - order.indexOf(left.algorithm))[0];
  if (strongest) {
    const actual = createHash(strongest.algorithm).update(buffer).digest("base64");
    if (actual !== strongest.digest) throw new Error("Launcher package checksum mismatch");
    return;
  }
  if (typeof dist.shasum === "string" && /^[0-9a-f]{40}$/i.test(dist.shasum)) {
    const actual = createHash("sha1").update(buffer).digest("hex");
    if (actual !== dist.shasum.toLowerCase()) throw new Error("Launcher package checksum mismatch");
    return;
  }
  throw new Error("Registry metadata has no verifiable checksum");
}

async function fetchLatestRelease(timeoutMs) {
  const response = await fetch(`${registryBase}/${packageName}/latest`, {
    signal: AbortSignal.timeout(timeoutMs),
    headers: { accept: "application/json" },
  });
  if (!response.ok) throw new Error(`update registry returned HTTP ${response.status}`);
  const data = await response.json();
  const latest = typeof data.version === "string" ? data.version.trim() : "";
  if (!parseVersion(latest)) throw new Error("update registry returned an invalid version");
  const dist = data.dist && typeof data.dist === "object" ? data.dist : {};
  return { version: latest, dist };
}

async function fetchReleaseBytes(url, timeoutMs) {
  const response = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
  if (!response.ok || !response.body) {
    throw new Error(`Release download failed (HTTP ${response.status})`);
  }
  return Buffer.from(await response.arrayBuffer());
}

async function downloadUpdateSource(targetVersion, manifest, runtime, target) {
  const tarball = manifest.dist && typeof manifest.dist.tarball === "string" ? manifest.dist.tarball : "";
  if (!/^https?:\/\//i.test(tarball)) throw new Error("Registry metadata has no package tarball");
  const launcherBytes = await fetchReleaseBytes(tarball, 60_000);
  verifyPackageIntegrity(launcherBytes, manifest.dist);
  const temp = await fs.mkdtemp(join(runtime, ".update-"));
  try {
    const archive = join(temp, "package.tgz");
    await fs.writeFile(archive, launcherBytes);
    const metadata = await capture("tar", ["-xzf", archive, "-O", "package/source.json"]);
    if (metadata.code !== 0) throw new Error("Could not read the verified launcher metadata");
    let source;
    try {
      source = JSON.parse(metadata.stdout.trim());
    } catch {
      throw new Error("Verified launcher metadata is invalid");
    }
    if (
      !source
      || typeof source.url !== "string"
      || !/^https?:\/\//i.test(source.url)
      || typeof source.sha256 !== "string"
      || !/^[0-9a-f]{64}$/i.test(source.sha256)
    ) {
      throw new Error("Verified launcher metadata is invalid");
    }
    const sourceBytes = await fetchReleaseBytes(source.url, 120_000);
    if (createHash("sha256").update(sourceBytes).digest("hex") !== source.sha256.toLowerCase()) {
      throw new Error("Release checksum mismatch");
    }
    const sourceArchive = join(temp, "source.tar.gz");
    await fs.writeFile(sourceArchive, sourceBytes);
    const extracted = join(temp, "checkout");
    await fs.mkdir(extracted);
    const unpack = await capture("tar", [
      "-xzf", sourceArchive, "--strip-components=1", "-C", extracted,
    ]);
    if (unpack.code !== 0) throw new Error("Could not unpack the verified release");
    await fs.rm(target, { recursive: true, force: true });
    await fs.rename(extracted, target);
  } finally {
    await fs.rm(temp, { recursive: true, force: true });
  }
}

async function provisionUpdateRuntime(target, context) {
  const ready = join(target, ".package-setup-complete");
  const pending = join(target, ".package-setup-pending");
  const executable = runtimeExecutable(target);
  if (existsSync(ready) && existsSync(executable)) return target;
  const provisionEnv = {
    ...process.env,
    MACHINA_HOME: context.root,
    MACHINA_ENV_FILE: context.envFile,
    MACHINA_UI_DIR: join(target, "ui"),
    MACHINA_AUTO_UPDATE: "0",
    MACHINA_INSTALL_DIR: target,
    GIT_CEILING_DIRECTORIES: context.runtime,
    MACHINA_INTEROP: "none",
    MACHINA_PACKAGE_INSTALL: "1",
  };
  delete provisionEnv.GIT_DIR;
  delete provisionEnv.GIT_WORK_TREE;
  const options = { cwd: target, env: provisionEnv };
  const installArgs = ["install.sh", "--yes", "--no-shell-rc", "--interop", "none"];
  const status = context.windows
    ? await run("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "install.ps1"], options)
    : await run("bash", installArgs, options);
  if (status !== 0) throw new Error(`Runtime setup failed (exit ${status})`);
  if (!existsSync(executable)) throw new Error("Runtime setup did not produce a machina executable");
  await fs.writeFile(ready, "");
  await fs.rm(pending, { force: true });
  return target;
}

async function updateToLatest(context) {
  const latest = context.manifest || await fetchLatestRelease(context.timeoutMs);
  if (compareVersions(latest.version, context.runtimeVersion) <= 0) {
    return { updated: false, version: context.runtimeVersion };
  }
  const targetVersion = latest.version;
  if (!existsSync(context.envFile)) {
    throw new Error("Run machina to finish setup before updating.");
  }
  const target = join(context.runtime, targetVersion);
  const ready = join(target, ".package-setup-complete");
  const executable = runtimeExecutable(target);
  console.log(`\n  ${accent("MACHINA")}  ·  Update  v${context.runtimeVersion} -> v${targetVersion}\n`);
  if (existsSync(ready) && existsSync(executable)) {
    return { updated: true, version: targetVersion };
  }
  await fs.mkdir(context.runtime, { recursive: true, mode: 0o700 });
  const lock = join(context.runtime, `.${targetVersion}.update`);
  await acquireSetupLock(lock);
  try {
    if (!(existsSync(ready) && existsSync(executable))) {
      await setupProgress("Verify release", () => downloadUpdateSource(
        targetVersion, latest, context.runtime, target,
      ));
      await provisionUpdateRuntime(target, context);
    }
  } catch (error) {
    await fs.rm(target, { recursive: true, force: true });
    throw error;
  } finally {
    await fs.rm(lock, { recursive: true, force: true });
  }
  return { updated: true, version: targetVersion };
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
  const windows = process.platform === "win32";
  const root = resolve(process.env.MACHINA_HOME || join(homedir(), ".machina"));
  const runtime = join(root, "package-install");
  const activeVersion = async () => {
    try {
      return await resolveActiveVersion(runtime, version);
    } catch {
      return version;
    }
  };
  if (args[0] === "--version" || args[0] === "-V") {
    console.log(`Machina ${await activeVersion()}`);
    return 0;
  }
  const explicitInstall = args[0] === "install";
  if (explicitInstall) args = ["setup", ...args.slice(1)];
  const explicitSetup = args[0] === "setup";
  const explicitUpdate = args[0] === "update" || args[0] === "upgrade";
  const commandHelp = args.slice(1).some((arg) => arg === "--help" || arg === "-h");
  if (explicitUpdate && args.length === 2 && (args[1] === "--help" || args[1] === "-h")) {
    console.log(`Usage: machina ${args[0]}\nUpdate Machina to the latest release.`);
    return 0;
  }
  const launchAfterInstall = explicitInstall && process.stdin.isTTY && process.stdout.isTTY
    && !commandHelp && !args.includes("--skip-init") && !args.includes("--non-interactive");
  let runtimeVersion = await activeVersion();
  let checkout = join(runtime, runtimeVersion);
  let executable = runtimeExecutable(checkout);
  let ready = join(checkout, ".package-setup-complete");
  let pending = join(checkout, ".package-setup-pending");
  const isInstalled = () => existsSync(ready) && existsSync(executable);
  let installed = isInstalled();

  const envFor = (dir) => ({
    ...process.env,
    MACHINA_HOME: root,
    MACHINA_ENV_FILE: resolve(process.env.MACHINA_ENV_FILE || join(root, ".env")),
    MACHINA_UI_DIR: join(dir, "ui"),
    MACHINA_AUTO_UPDATE: "0",
    MACHINA_SERVICE_AUTO_UPDATE: ["0", "false", "no", "off"].includes(
      (process.env.MACHINA_AUTO_UPDATE || "").trim().toLowerCase(),
    ) ? "0" : "1",
    MACHINA_LAUNCHER: __filename,
    MACHINA_NODE: process.execPath,
    MACHINA_INSTALL_DIR: dir,
  });
  const envFile = resolve(process.env.MACHINA_ENV_FILE || join(root, ".env"));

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

  if (installed && explicitUpdate && args.length === 1) {
    try {
      const result = await updateToLatest({
        runtime,
        runtimeVersion,
        envFile,
        root,
        windows,
        timeoutMs: 15_000,
      });
      if (result.updated) {
        console.log(`Updated Machina v${runtimeVersion} -> v${result.version}. Run machina to use it.`);
      } else {
        console.log(`Machina is up to date (v${runtimeVersion}).`);
      }
      return 0;
    } catch (error) {
      console.error(`Machina update failed: ${error.message}`);
      return 1;
    }
  }

  let env = envFor(checkout);
  let setupEnv = args.length && !launchAfterInstall ? env : { ...env, MACHINA_SETUP_CONTINUES: "1" };
  async function runInstalled() {
    const status = await run(executable, explicitSetup ? guidedArgs(args) : args, {
      env: explicitSetup ? setupEnv : env,
    });
    return launchAfterInstall && status === 0 ? run(executable, [], { env }) : status;
  }
  async function maybeAutoUpdate() {
    const launchable = args.length === 0 || (
      args[0].startsWith("-")
      && !args.some((arg) => ["--help", "-h", "--version", "-V"].includes(arg))
    );
    if (explicitSetup || !launchable) return;
    if (!process.stdin.isTTY || !process.stdout.isTTY) return;
    if (process.env.CI) return;
    const setting = (process.env.MACHINA_AUTO_UPDATE || "").trim().toLowerCase();
    if (["0", "false", "no", "off"].includes(setting)) return;
    try {
      const manifest = await fetchLatestRelease(3000);
      if (compareVersions(manifest.version, runtimeVersion) <= 0) return;
      const result = await updateToLatest({
        manifest,
        runtime,
        runtimeVersion,
        envFile,
        root,
        windows,
        timeoutMs: 3000,
      });
      if (!result.updated) return;
      runtimeVersion = result.version;
      checkout = join(runtime, runtimeVersion);
      executable = runtimeExecutable(checkout);
      ready = join(checkout, ".package-setup-complete");
      pending = join(checkout, ".package-setup-pending");
      installed = isInstalled();
      env = envFor(checkout);
      setupEnv = args.length && !launchAfterInstall ? env : { ...env, MACHINA_SETUP_CONTINUES: "1" };
      console.log(`  ›  Updated to Machina ${runtimeVersion}`);
    } catch (error) {
      console.error(`Machina update skipped: ${error.message}`);
    }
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

  if (installed) {
    await maybeAutoUpdate();
    // The active runtime just proved it launches; reclaim superseded installs
    // in the background so launch latency stays flat. Explicit
    // `machina update` deliberately keeps the previous version for rollback
    // until the new one has run.
    void pruneInactiveRuntimes(runtime, checkout).catch(() => {});
    return runInstalled();
  }
  if (isInstalled()) void pruneInactiveRuntimes(runtime, checkout).catch(() => {});
  return run(executable, launchAfterInstall ? [] : args, { env });
}

main(process.argv.slice(2)).then(
  (status) => { process.exitCode = status; },
  (error) => {
    console.error(`Machina Setup: ${error.message}`);
    process.exitCode = 1;
  },
);
