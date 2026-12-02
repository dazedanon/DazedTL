// The release check: the live test and the upgrade test on this machine, side
// by side, each in a private display of its own, as CI's release run does on
// Windows. Prints one table of what passed and failed, with each one's log,
// and exits 1 when any failed. Every release runs it first (release.mjs); run
// alone, it checks a commit without releasing. See "CI" in
// docs/development.md.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { root, requireNode } from "./dependencies.mjs";
import { withRetry } from "./testkit/retry.mjs";
import { readOptions } from "./testkit/options.mjs";

requireNode();
const { option } = readOptions(
  "Usage: node scripts/release-check.mjs [--work <empty folder>]",
  { "--work": "value" },
);
const work = path.resolve(
  option("--work") ||
    fs.mkdtempSync(path.join(os.tmpdir(), "dazedtl-release-check-")),
);
fs.mkdirSync(work, { recursive: true });
if (fs.readdirSync(work).length)
  throw new Error(`Choose an empty work folder; ${work} has files.`);

const results = [];
/** A file or folder name for the check `name`. */
const slug = (name) => name.replace(/[^\w.-]+/g, "_");
const folder = (name) => path.join(work, slug(name));

/** Runs `args` with Node once, its output in `log`; resolves whether it passed. */
function attempt(args, log) {
  const output = fs.openSync(log, "w");
  return new Promise((resolve) => {
    const child = spawn(process.execPath, args, {
      cwd: root,
      stdio: ["ignore", output, output],
    });
    const finish = (passed) => {
      fs.closeSync(output);
      resolve(passed);
    };
    child.on("error", () => finish(false));
    child.on("close", (code) => finish(code === 0));
  });
}

/**
 * Copies the logs folders a failed first attempt left in `kept`, its own and
 * an upgrade's previous release's, to `<work>/<name>.first`, so a flake's
 * app logs stay readable after its files are cleared.
 */
function keepLogs(name, kept) {
  for (const folder of ["logs", "previous/logs"]) {
    const logs = path.join(kept, folder);
    if (fs.existsSync(logs))
      fs.cpSync(logs, path.join(work, `${slug(name)}.first`, folder), {
        recursive: true,
      });
  }
}

/**
 * Runs the live test with `options`, its output in `<work>/<name>.log` and its
 * files in its folder. A failed run gets one more, its output in
 * `<name>.retry.log` and its files cleared first but its logs folders kept in
 * `<name>.first`; one that passes then is a flake.
 */
async function run(name, options) {
  const kept = folder(name);
  const first = path.join(work, `${slug(name)}.log`);
  const result = {
    name,
    passed: false,
    flaky: false,
    seconds: 0,
    log: first,
    first,
  };
  results.push(result);
  const args = [
    path.join(root, "scripts", "scenario.mjs"),
    "live",
    ...options,
    "--work",
    kept,
  ];
  const started = Date.now();
  const outcome = await withRetry(
    async (number) => {
      if (number === 2) {
        console.log(`failed  ${name}; running it once more`);
        result.log = path.join(work, `${slug(name)}.retry.log`);
      }
      return attempt(args, result.log);
    },
    () => {
      try {
        keepLogs(name, kept);
      } catch (error) {
        console.log(
          `Could not keep ${name}'s first logs: ${error instanceof Error ? error.message : String(error)}`,
        );
      }
      fs.rmSync(kept, { recursive: true, force: true });
    },
  );
  Object.assign(result, outcome, { seconds: (Date.now() - started) / 1000 });
  // A check that passed leaves only its log, since the installs take
  // gigabytes; its app has exited, so nothing writes there any more.
  if (outcome.passed) fs.rmSync(kept, { recursive: true, force: true });
  console.log(
    `${outcome.flaky ? "flaky " : outcome.passed ? "passed" : "FAILED"}  ${name} (${result.seconds.toFixed(0)} s)`,
  );
}

const started = Date.now();
console.log(`Release check in ${work}.`);
await Promise.all([
  run("live test", []),
  run("upgrade test", ["--upgrade-from", "previous"]),
]);

const width = Math.max(...results.map((result) => result.name.length));
console.log(`\n${"Check".padEnd(width)}  Result  Time   Log`);
for (const result of results)
  console.log(
    `${result.name.padEnd(width)}  ${result.flaky ? "flaky " : result.passed ? "passed" : "FAILED"}  ${`${result.seconds.toFixed(0)} s`.padEnd(5)}  ${result.log}`,
  );
const failed = results.filter((result) => !result.passed);
const flaky = results.filter((result) => result.flaky);
console.log(
  `\n${failed.length ? `${failed.length} of ${results.length} failed; their folders stay beside the logs` : `All ${results.length} passed`}${flaky.length ? ` (flaky, passed on retry: ${flaky.map((result) => `${result.name}, first log ${result.first}, its logs folders in ${path.join(work, `${slug(result.name)}.first`)}`).join("; ")})` : ""} in ${((Date.now() - started) / 1000).toFixed(0)} s.`,
);
process.exitCode = failed.length ? 1 : 0;
