import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { spawn, spawnSync } from "node:child_process";
import { app, root, dependencies, python } from "./dependencies.mjs";
const modules = dependencies();
const ruff = path.join(
  root,
  ".venv",
  process.platform === "win32" ? "Scripts/ruff.exe" : "bin/ruff",
);
const tsgolint = path.join(
  modules,
  `@oxlint-tsgolint/${process.platform}-${process.arch}`,
  process.platform === "win32" ? "tsgolint.exe" : "tsgolint",
);
const node = (script, args, options = {}) => ({
  command: process.execPath,
  args: [path.join(modules, script), ...args],
  ...options,
});
// A plain run formats the checkout first, so an author's build never fails on
// formatting alone; --check, for CI, landings and releases, only reports it and
// changes no file it checks.
const check = process.argv.includes("--check");
const checks = [
  {
    command: process.execPath,
    args: ["scripts/format.mjs", ...(check ? ["--check"] : [])],
  },
  { command: process.execPath, args: ["scripts/contracts.mjs", "--check"] },
  { command: process.execPath, args: ["scripts/styles.mjs"] },
  { command: process.execPath, args: ["scripts/paths.mjs"] },
  { command: process.execPath, args: ["scripts/docs.mjs"] },
  node(
    "oxlint/bin/oxlint",
    [
      "--type-aware",
      "app/src",
      "app/electron",
      "app/vite.config.ts",
      "scripts",
    ],
    { env: { OXLINT_TSGOLINT_PATH: tsgolint } },
  ),
  { command: ruff, args: ["check", "--quiet", "."] },
  // Text files name their encoding; PLW1514 is a preview rule (pyproject.toml).
  {
    command: ruff,
    args: ["check", "--quiet", "--preview", "--select", "PLW1514", "."],
  },
  // Path.replace and Path.rename, which TID251 cannot see.
  { command: python, args: ["-I", "-B", "scripts/platform_calls.py", ruff] },
  node("pyright/index.js", []),
  node("typescript/bin/tsc", ["-p", "app/electron"]),
  node("typescript/bin/tsc", ["--noEmit"], { cwd: app }),
];
function run(steps) {
  for (const step of steps) {
    const result = spawnSync(step.command, step.args, {
      cwd: step.cwd || root,
      env: { ...process.env, ...step.env },
      stdio: "inherit",
    });
    if (result.status !== 0)
      throw new Error("The build could not finish. Check the output above.");
  }
}
// Pyright checks for the system it runs on, and CI checks Windows only after
// a landing, on Linux, has passed: four landings from 2026-11-28 to 12-31
// turned dev's CI red with a call Windows' type check does not know, such as
// fcntl.flock. So a build anywhere else also checks the types for Windows,
// beside the other checks since it takes as long as the first.
function windowsTypes() {
  if (process.platform === "win32") return null;
  const step = node("pyright/index.js", ["--pythonplatform", "Windows"]);
  const child = spawn(step.command, step.args, {
    cwd: root,
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  for (const stream of [child.stdout, child.stderr])
    stream.setEncoding("utf8").on("data", (text) => (output += text));
  /** @type {Promise<void>} */
  const done = new Promise((resolve, reject) => {
    child.on("error", reject);
    child.on("close", (status) => {
      if (status === 0) return resolve();
      process.stderr.write(output);
      reject(
        new Error(
          "The type check for Windows failed. Check the output above: a call Windows lacks goes behind an os.name or sys.platform test, which the check reads.",
        ),
      );
    });
  });
  // A failure of another check is reported alone.
  done.catch(() => {});
  return { done, stop: () => child.kill() };
}
// What the renderer build reads. Its digest, not file times, decides whether a
// build is current: a ZIP unpacked over an install keeps the archive's older
// timestamps, and clocks can move backwards.
const rendererInputs = [
  "app/src/**",
  "app/index.html",
  "app/package-lock.json",
  "app/tsconfig.json",
  "app/vite.config.ts",
  "backend/dazedtl/api/protocol.json",
];
const stamp = path.join(app, "dist/.inputs");
function rendererDigest() {
  const hash = crypto.createHash("sha256");
  const files = fs
    .globSync(rendererInputs, { cwd: root })
    .filter((file) => fs.statSync(path.join(root, file)).isFile())
    .map((file) => file.replaceAll("\\", "/"))
    .sort();
  for (const file of files)
    hash
      .update(file)
      .update("\0")
      .update(fs.readFileSync(path.join(root, file)))
      .update("\0");
  return hash.digest("hex");
}
/** Whether the built renderer was made from other inputs than the current ones. */
export function rendererStale() {
  try {
    return fs.readFileSync(stamp, "utf8") !== rendererDigest();
  } catch {
    return true;
  }
}
/** Builds the renderer; launching uses this without the development checks. */
export function buildRenderer() {
  const digest = rendererDigest();
  run([node("vite/bin/vite.js", ["build"], { cwd: app })]);
  fs.writeFileSync(stamp, digest);
}
if (import.meta.main) {
  const windows = windowsTypes();
  try {
    run(checks);
    await windows?.done;
    buildRenderer();
  } catch (error) {
    windows?.stop();
    console.error(error instanceof Error ? error.message : error);
    process.exitCode = 1;
  }
}
